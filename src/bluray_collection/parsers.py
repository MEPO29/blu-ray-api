"""Reading what blu-ray.com gives you: the CSV export, pasted tables and saved web pages.

Tables are read by header name (see HEADER_SYNONYMS) or, with no header row, by what the
values look like. Columns this module does not interpret are kept verbatim in `Item.extra`.
"""

from __future__ import annotations

import codecs
import csv
import html
import io
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from bs4 import BeautifulSoup, NavigableString, Tag

from .models import MediaFormat
from .normalize import (
    RUNTIME_WITH_UNIT,
    SITE,
    ProductRef,
    alnum,
    clean_text,
    deslugify,
    fold,
    format_from_name,
    format_from_ref,
    format_from_text,
    is_scientific_notation,
    normalize_upc,
    parse_asin,
    parse_count,
    parse_date,
    parse_flag,
    parse_price,
    parse_product_url,
    parse_runtime,
    parse_year,
    split_title,
    standalone_year,
)


class UnsupportedFileError(ValueError):
    """The file is not something this API can read, e.g. an Excel workbook."""


@dataclass
class Item:
    """One movie as read from one file, before duplicates across files are merged."""

    title: str | None = None
    format: MediaFormat | None = None
    year: int | None = None
    studio: str | None = None
    country: str | None = None
    release_date: date | None = None
    added_date: date | None = None
    upc: str | None = None
    ean: str | None = None
    asin: str | None = None
    casing: str | None = None
    slipcover: bool | None = None
    memorabilia: bool | None = None
    digital_copy: bool | None = None
    bluray_discs: int | None = None
    dvd_discs: int | None = None
    watched: bool | None = None
    retailer: str | None = None
    price: float | None = None
    price_comment: str | None = None
    comment: str | None = None
    runtime_minutes: int | None = None
    ref: ProductRef | None = None
    cover_url: str | None = None
    rating: float | None = None
    poster_url: str | None = None
    movie_url: str | None = None
    edition_ref: ProductRef | None = None  # the release shown beside a movie; never merges movies
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class ParseResult:
    kind: str
    items: list[Item]
    columns: dict[str, str | None] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def parse_export(data: bytes) -> ParseResult:
    """Read one export file, deciding by its content what kind of file it is."""
    if data.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
        raise UnsupportedFileError(
            "This is an Excel workbook. Use blu-ray.com's 'Export as CSV' instead, "
            "or save the sheet as CSV."
        )
    text = decode_text(data)
    if "\x00" in text:
        raise UnsupportedFileError("This is a binary file, not a CSV export or a saved web page.")
    if text.strip() == "error42":
        raise UnsupportedFileError(
            "This is blu-ray.com's 'error42' page, which it serves to automated clients instead "
            "of the content. Download the export in your browser while signed in."
        )
    stripped = text.lstrip()
    if stripped.startswith("<") and _HTML_TAG.search(stripped[:8192]):
        csv_text = extract_exporter_csv(data)
        if csv_text is not None:
            return parse_delimited(csv_text.decode("utf-8"))
        return parse_html(data)
    return parse_delimited(text)


_EXPORTER_HEADER = re.compile(r"<b>\s*(Title,\s*Studio,[^<]*?)\s*</b>\s*<br\s*/?>", re.IGNORECASE)
_NOT_A_LINE_BREAK = re.compile(r"<(?!br\b)", re.IGNORECASE)


def extract_exporter_csv(data: bytes) -> bytes | None:
    """blu-ray.com's "export as CSV" link does not download a file: it opens a page called
    "Very simple CSV exporter" that prints the CSV as text, one row per line. Returns that CSV,
    or None when `data` is not such a page."""
    text = decode_text(data)
    match = _EXPORTER_HEADER.search(text)
    if not match:
        return None
    body = text[match.end():]
    if end := _NOT_A_LINE_BREAK.search(body):  # the rows end where the page's markup resumes
        body = body[: end.start()]
    rows = [line.strip() for line in html.unescape(re.sub(r"<br\s*/?>", "\n", body, flags=re.I)).split("\n")]
    return "\n".join([match.group(1), *filter(None, rows)]).encode("utf-8")


def decode_text(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")  # what Excel on Windows writes


# --- delimited text (CSV, TSV, pasted tables) --------------------------------------------

_DELIMITERS = ("\t", ",", ";", "|")


def parse_delimited(text: str) -> ParseResult:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line for line in text.split("\n") if line.strip()]
    delimiter = None
    if lines and (hint := re.fullmatch(r"\s*sep=(.)\s*", lines[0])):  # Excel's "sep=;" line
        delimiter = hint.group(1)
        text = text.replace(lines[0], "", 1)
        lines = lines[1:]
    delimiter = delimiter or _guess_delimiter(lines[:50])
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error as exc:
        raise UnsupportedFileError(f"Could not read this as CSV: {exc}") from exc
    return items_from_rows(rows, kind="csv")


def _guess_delimiter(lines: list[str]) -> str:
    """The delimiter that splits the most lines into the same number of columns (>1).
    With none, the file is one column (e.g. a list of titles, some with commas in them)."""
    best, best_score = "\x1f", (0.0, 1)
    for delimiter in _DELIMITERS:
        widths = [len(row) for row in csv.reader(lines, delimiter=delimiter)]
        if not widths:
            continue
        common = max(set(widths), key=widths.count)
        score = (widths.count(common) / len(widths), common)
        if common > 1 and score > best_score:
            best, best_score = delimiter, score
    return best


# --- tables -------------------------------------------------------------------------------

# Header names per field, compared ignoring case, accents and punctuation. When two columns
# name the same field, the earlier synonym wins. The first name of each field down to
# price_comment is the header blu-ray.com's export uses ("Title, Studio, Country code, ...").
HEADER_SYNONYMS: dict[str, tuple[str, ...]] = {
    "title": ("title", "movie title", "movie", "film", "name", "product title", "product name",
              "product", "item"),
    "studio": ("studio", "label", "distributor", "publisher"),
    "country": ("country code", "country"),
    "upc": ("upc", "upc code", "upc/ean", "ean/upc", "barcode", "bar code", "gtin"),
    "ean": ("ean", "ean code", "ean-13"),
    "asin": ("asin", "amazon asin"),
    "release_date": ("release date", "released", "street date"),
    "slipcover": ("slipcover", "slip cover"),
    "casing": ("casing", "case", "case type", "packaging"),
    "memorabilia": ("memorabilia",),
    "bluray_discs": ("blu-ray discs", "bluray discs", "blu-ray disc count"),
    "dvd_discs": ("dvd discs", "dvd disc count"),
    "digital_copy": ("digital copy", "digital code"),
    "added_date": ("date added", "added", "added on", "added date"),
    "watched": ("watched", "seen"),
    "comment": ("comment", "comments", "notes", "note"),
    "retailer": ("retailer", "store", "shop", "bought at"),
    "price": ("price", "price paid", "paid", "cost", "purchase price"),
    "price_comment": ("price comment", "price note"),
    "format": ("format", "media format", "media type", "disc format", "media", "medium", "type",
               "category"),
    "year": ("year", "movie year", "production year", "release year"),
    "url": ("url", "link", "blu-ray.com url", "blu-ray.com link", "product url", "product link",
            "web page", "webpage", "page"),
    "runtime_minutes": ("runtime", "run time", "running time", "length", "duration", "minutes"),
}

# How each field's text is read; None means unreadable, and the text then stays in `extra`.
PARSERS: dict[str, Callable[[str], object]] = {
    "title": clean_text,
    "studio": clean_text,
    "country": clean_text,
    "upc": normalize_upc,
    "ean": normalize_upc,
    "asin": parse_asin,
    "release_date": parse_date,
    "slipcover": parse_flag,
    "casing": clean_text,
    "memorabilia": parse_flag,
    "bluray_discs": parse_count,
    "dvd_discs": parse_count,
    "digital_copy": parse_flag,
    "added_date": parse_date,
    "watched": parse_flag,
    "comment": clean_text,
    "retailer": clean_text,
    "price": parse_price,
    "price_comment": clean_text,
    "format": format_from_text,
    "year": parse_year,
    "url": parse_product_url,
    "runtime_minutes": parse_runtime,
}

# blu-ray.com's export writes -1 for "not set" in its yes/no and disc-count columns.
_NOT_SET = "-1"
_MAY_BE_NOT_SET = {"slipcover", "memorabilia", "digital_copy", "watched", "bluray_discs", "dvd_discs"}


def _norm_header(text: str) -> str:
    text = re.sub(r"\(.*?\)", " ", fold(text))  # "Runtime (min)" -> "runtime"
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def map_header(header: list[str]) -> dict[int, str]:
    """Column index -> field, for the header cells this module recognizes."""
    normalized = [_norm_header(cell) for cell in header]
    mapping: dict[int, str] = {}
    for field_name, names in HEADER_SYNONYMS.items():
        for name in names:
            key = _norm_header(name)
            if key in normalized and normalized.index(key) not in mapping:
                mapping[normalized.index(key)] = field_name
                break
    return mapping


def _looks_like_data(row: list[str]) -> bool:
    return any(
        normalize_upc(cell) or parse_product_url(cell) or standalone_year(cell) for cell in row
    )


def _infer_columns(rows: list[list[str]]) -> dict[int, str]:
    """For tables without a header row: guess each column's field from its values."""
    width = max(len(row) for row in rows)
    sample = rows[:200]

    def share(index: int, test) -> float:
        values = [row[index] for row in sample if index < len(row) and row[index]]
        return sum(1 for value in values if test(value)) / len(values) if values else 0.0

    tests = [
        ("url", lambda v: parse_product_url(v) is not None),
        ("upc", lambda v: normalize_upc(v) is not None or is_scientific_notation(v)),
        ("year", lambda v: standalone_year(v) is not None),
        ("runtime_minutes", lambda v: RUNTIME_WITH_UNIT.fullmatch(v) is not None),
        ("format", lambda v: format_from_name(v) is not None),
    ]
    mapping: dict[int, str] = {}
    for field_name, test in tests:
        free = [i for i in range(width) if i not in mapping]
        best = max(free, key=lambda i: share(i, test), default=None)
        if best is not None and share(best, test) >= 0.8:
            mapping[best] = field_name

    def has_letters(value: str) -> bool:
        return re.search(r"[^\W\d_]", value) is not None

    def average_length(index: int) -> float:  # over all rows, so sparse columns rank low
        return sum(len(row[index]) for row in sample if index < len(row)) / len(sample)

    candidates = [i for i in range(width) if i not in mapping and share(i, has_letters) >= 0.5]
    if candidates:
        mapping[max(candidates, key=average_length)] = "title"
    return mapping


def _unique_names(names: list[str]) -> list[str]:
    seen: Counter[str] = Counter()
    unique = []
    for name in names:
        seen[name] += 1
        unique.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return unique


def items_from_rows(rows: list[list[str]], kind: str) -> ParseResult:
    rows = [[clean_text(cell) or "" for cell in row] for row in rows]
    rows = [row for row in rows if any(row)]
    if not rows:
        return ParseResult(kind, [], {}, ["The file has no rows."])

    header = rows[0]
    mapping = map_header(header)
    if mapping and not _looks_like_data(header):
        names = _unique_names([cell or f"column {i + 1}" for i, cell in enumerate(header)])
        body = rows[1:]
    else:
        mapping = _infer_columns(rows)
        names = []
        body = rows

    def name(index: int) -> str:
        return names[index] if index < len(names) else f"column {index + 1}"

    width = max(len(row) for row in rows)
    columns = {name(i): mapping.get(i) for i in range(width)}
    column_of = {field_name: name(i) for i, field_name in mapping.items()}

    items: list[Item] = []
    skipped = scientific = 0
    for row in body:
        values = {f: row[i] for i, f in mapping.items() if i < len(row) and row[i]}
        extra = {name(i): value for i, value in enumerate(row) if value and i not in mapping}
        scientific += is_scientific_notation(values.get("upc")) or is_scientific_notation(values.get("ean"))
        item = _item_from_values(values, extra, column_of)
        if item is None:
            skipped += 1
        else:
            items.append(item)

    warnings = []
    if "title" not in mapping.values():
        warnings.append("No title column found, so these movies have no titles.")
    if scientific:
        warnings.append(
            f"{scientific} barcode(s) look like 8.83929E+11: a spreadsheet app converted them and "
            "their digits are lost. Re-export, and import without opening the file in a spreadsheet."
        )
    if skipped:
        warnings.append(f"Skipped {skipped} row(s) with no title, barcode or blu-ray.com link.")
    return ParseResult(kind, items, columns, warnings)


def _item_from_values(
    values: dict[str, str], extra: dict[str, str], column_of: dict[str, str]
) -> Item | None:
    parsed: dict[str, object] = {}
    for name, raw in values.items():
        if name in _MAY_BE_NOT_SET and raw == _NOT_SET:
            continue
        value = PARSERS[name](raw)
        if value is None:  # a value in a recognized column that could not be read stays visible
            extra[column_of[name]] = raw
        else:
            parsed[name] = value
    title, title_format, title_year = split_title(parsed.pop("title", None))
    ref = parsed.pop("url", None)
    if not (title or ref or parsed.get("upc") or parsed.get("ean")):
        return None
    item = Item(title=title, ref=ref, extra=extra, **parsed)
    item.year = item.year or title_year
    item.format = (
        item.format or (format_from_ref(ref) if ref else None) or title_format or _format_from_discs(item)
    )
    return item


def _format_from_discs(item: Item) -> MediaFormat | None:
    """blu-ray.com's export has no format column. 4K titles end in ' 4K' (see split_title);
    for the rest, the disc counts tell a Blu-ray from a DVD."""
    if item.bluray_discs:
        return MediaFormat.BLURAY
    if item.dvd_discs:
        return MediaFormat.DVD
    if item.digital_copy and item.bluray_discs == 0 and item.dvd_discs == 0:
        return MediaFormat.DIGITAL
    return None


# --- saved web pages ----------------------------------------------------------------------

_HTML_TAG = re.compile(r"<\s*(?:!doctype\s+html|html|head|body|table|div|a)\b", re.I)
_CHROME_TAGS = {"nav", "header", "footer", "aside"}
_CHROME_WORDS = re.compile(
    r"(?:^|[\s_-])(?:sidebar|navbar|nav|navigation|menu|header|footer|deals?|ads?|advert\w*|banner"
    r"|promo\w*|sponsor\w*|related|recommend\w*|popular|trending|newsletter|breadcrumbs?)(?:$|[\s_-])",
    re.I,
)
_ROW_TAGS = {"tr", "td", "th", "li", "dt", "dd"}
_PAREN_YEAR = re.compile(r"\((1[89]\d\d|20\d\d)\)")
_LONG_NUMBER = re.compile(r"(?<!\d)(\d{12,13})(?!\d)")


def parse_html(data: bytes) -> ParseResult:
    soup = BeautifulSoup(data, "lxml")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    hybrid = _items_from_hybrid(soup)
    if hybrid.items:
        return hybrid
    result = _items_from_product_links(soup)
    if result.items:
        return result
    rows = _largest_table_rows(soup)
    if rows:
        table = items_from_rows(rows, kind="html-table")
        if table.items:
            return table
    return ParseResult(
        "html",
        [],
        {},
        result.warnings
        + [
            "Found no blu-ray.com movie links or movie table in this page. If it is a saved page, "
            "make sure you were signed in and the page shows your collection."
        ],
    )


_RATING_TEXT = re.compile(r"\d{1,2}\.\d")
_YEAR_RUNTIME = re.compile(r"\b(1[89]\d\d|20\d\d)\b\s*\|\s*(\d{1,3})\s*min", re.I)


def _absolute(url: str | None) -> str | None:
    url = (url or "").strip()
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("/"):
        return SITE + url
    return url or None


def _items_from_hybrid(soup: BeautifulSoup) -> ParseResult:
    """The collection's "hybrid" view: one row per *movie* (poster, title, year | runtime, a
    star rating) with the release you own beside it. Several movies can share one release
    (a box set), so rows are never merged by the release link."""

    def is_row(tr: Tag) -> bool:
        return bool(tr.select_one("div.product_rating") and tr.select_one("a.noline h3"))

    rows = [tr for tr in soup.find_all("tr") if is_row(tr) and not any(is_row(t) for t in tr.find_all("tr"))]
    items = []
    for tr in rows:
        raw_title = clean_text(tr.select_one("a.noline h3").get_text(" ", strip=True))
        if not raw_title:
            continue
        title, _, _ = split_title(raw_title)
        info = _YEAR_RUNTIME.search(" ".join(tr.get_text(" ", strip=True).split()))
        edition = next(
            ((a, ref) for a in tr.find_all("a", href=True) if (ref := parse_product_url(a["href"]))), None
        )
        rating = next(
            (
                float(text)
                for el in tr.select("div.product_rating, div.product_rating *")
                if not el.find(True) and _RATING_TEXT.fullmatch(text := el.get_text(strip=True))
            ),
            None,
        )
        # the rating number sits beside the stars, not always inside the rating div
        if rating is None:
            rating = next(
                (float(t) for s in tr.find_all(string=True) if _RATING_TEXT.fullmatch(t := s.strip())), None
            )
        poster = tr.select_one("div.figure img")
        cover = edition[0].find("img") if edition else None
        link = tr.select_one("a.noline")
        items.append(
            Item(
                title=title or raw_title,
                year=int(info.group(1)) if info else None,
                runtime_minutes=int(info.group(2)) if info else None,
                format=format_from_ref(edition[1]) if edition else None,
                rating=rating,
                poster_url=_absolute(poster.get("src")) if poster else None,
                movie_url=_absolute(link.get("href")),
                cover_url=_absolute(cover.get("src")) if cover else None,
                edition_ref=edition[1] if edition else None,
            )
        )
    return ParseResult("html-hybrid", items, {}, [])


def _items_from_product_links(soup: BeautifulSoup) -> ParseResult:
    anchors = [(a, ref) for a in soup.find_all("a", href=True) if (ref := parse_product_url(a["href"]))]
    cards = [(card, ref, links, _item_from_card(card, ref, links)) for card, ref, links in _cards(anchors)]

    warnings = []
    kept, chrome = [], []
    for card in cards:
        (chrome if _in_page_chrome(card[0]) else kept).append(card)
    if chrome:
        warnings.append(
            f"Ignored {len(chrome)} movie link(s) in the page's navigation, sidebars or ads, "
            f"e.g. {_describe(chrome)}."
        )
    if not kept:
        return ParseResult("html-links", [], {}, warnings)

    # The collection is the biggest set of links laid out the same way.
    groups: dict[tuple, list] = defaultdict(list)
    for card in kept:
        groups[_signature(card[0])].append(card)
    ordered = sorted(groups.values(), key=len, reverse=True)
    main, others = ordered[0], [card for group in ordered[1:] for card in group]
    if others:
        warnings.append(
            f"Read the {len(main)} movies of the page's main list and ignored {len(others)} other "
            f"movie link(s) laid out differently, e.g. {_describe(others)}. If those belong to "
            "your collection, this page's layout was not recognized: use the CSV export instead."
        )
    return ParseResult("html-links", [card[3] for card in main], {}, warnings)


def _describe(cards: list) -> str:
    titles = [repr(card[3].title or card[1].url) for card in cards[:3]]
    return ", ".join(titles) + (", ..." if len(cards) > 3 else "")


def _cards(anchors: list[tuple[Tag, ProductRef]]) -> list[tuple[Tag, ProductRef, list[Tag]]]:
    """Group product links into cards: the largest element around a link that shows no
    other product, e.g. a table row or a <div> holding cover, title and year."""
    refs_under: dict[int, set[str]] = defaultdict(set)
    for a, ref in anchors:
        refs_under[id(a)].add(ref.key)
        for parent in a.parents:
            refs_under[id(parent)].add(ref.key)
    cards: dict[int, tuple[Tag, ProductRef, list[Tag]]] = {}
    for a, ref in anchors:
        card = a
        for parent in a.parents:
            if parent.name in ("html", "body", "[document]") or refs_under[id(parent)] != {ref.key}:
                break
            card = parent
        cards.setdefault(id(card), (card, ref, []))[2].append(a)
    return list(cards.values())


def _signature(card: Tag) -> tuple:
    """Tag names and classes from the card up. Classes of rows and cells are left out, since
    lists often alternate them (odd/even), and so are ids, which are often unique per item."""
    parts: list[tuple[str, str]] = [(card.name, "")]
    for ancestor in card.parents:
        if ancestor.name in ("html", "[document]"):
            break
        classes = "" if ancestor.name in _ROW_TAGS else " ".join(sorted(ancestor.get("class") or []))
        parts.append((ancestor.name, classes))
    return tuple(parts)


def _in_page_chrome(card: Tag) -> bool:
    for element in (card, *card.parents):
        if element.name in _CHROME_TAGS:
            return True
        label = " ".join([element.get("id") or "", *(element.get("class") or [])])
        if label.strip() and _CHROME_WORDS.search(label):
            return True
    return False


def _item_from_card(card: Tag, ref: ProductRef, links: list[Tag]) -> Item:
    raw_title = _best_title(ref, links)
    title, title_format, title_year = split_title(raw_title)

    link_ids = {id(a) for a in links}
    outside = [  # visible text in the card that is not inside the product links themselves
        str(s) for s in card.find_all(string=True)
        if type(s) is NavigableString  # not comments and the like
        and not ((parent := s.find_parent("a")) is not None and id(parent) in link_ids)
    ]
    outside_text = " ".join(" ".join(outside).split())

    year = next((y for s in outside if (y := standalone_year(s))), None)
    if year is None and (m := _PAREN_YEAR.search(outside_text)):
        year = int(m.group(1))
    runtime = int(m.group(1)) if (m := RUNTIME_WITH_UNIT.search(outside_text)) else None
    numbers = set(_LONG_NUMBER.findall(outside_text))
    upc = normalize_upc(numbers.pop()) if len(numbers) == 1 else None

    return Item(
        title=title,
        year=year or title_year,
        format=format_from_ref(ref) or title_format,
        runtime_minutes=runtime,
        upc=upc,
        ref=ref,
        cover_url=_cover_url(links),
    )


def _best_title(ref: ProductRef, links: list[Tag]) -> str:
    """The link text that best matches the slug (Ben-Hur-4K-Blu-ray), so that a "Review"
    or "Edit" link on the same card is not mistaken for the title."""
    candidates = []
    for a in links:
        candidates += [a.get_text(" ", strip=True), a.get("title") or ""]
        candidates += [img.get("alt") or "" for img in a.find_all("img")]
    candidates = [c for c in (clean_text(c) for c in candidates) if c]
    slug_key = alnum(ref.slug)

    def score(candidate: str) -> tuple[bool, int, int]:
        key = alnum(split_title(candidate)[0] or candidate)
        prefix = 0
        for x, y in zip(key, slug_key):
            if x != y:
                break
            prefix += 1
        return (bool(key) and slug_key.startswith(key), prefix, len(candidate))

    best = max(candidates, key=score, default=None)
    if best and (score(best)[0] or score(best)[1] >= 3):
        return best
    return deslugify(ref.slug)


def _cover_url(links: list[Tag]) -> str | None:
    for a in links:
        for img in a.find_all("img"):
            for attr in ("src", "data-src", "data-original"):
                src = (img.get(attr) or "").strip()
                if src.startswith("//"):
                    src = "https:" + src
                if src.startswith(("http://", "https://")):
                    return src
    return None


def _largest_table_rows(soup: BeautifulSoup) -> list[list[str]]:
    rows_by_table: dict[int, list[Tag]] = defaultdict(list)
    for tr in soup.find_all("tr"):
        table = tr.find_parent("table")
        if table is not None:
            rows_by_table[id(table)].append(tr)
    rows = []
    for tr in max(rows_by_table.values(), key=len, default=[]):
        cells = tr.find_all(["td", "th"], recursive=False)
        if len(cells) == 1 and _colspan(cells[0]) > 1:
            continue  # a caption or section heading across the table
        rows.append([cell.get_text(" ", strip=True) for cell in cells])
    return rows


def _colspan(cell: Tag) -> int:
    try:
        return int(str(cell.get("colspan") or "1"))
    except ValueError:
        return 1


_BLURAY_COM_HEADER = ["title", "studio", "country code", "upc"]


def is_bluray_com_export(data: bytes) -> bool:
    """True for blu-ray.com's collection CSV ("Title, Studio, Country code, UPC, ...")."""
    text = decode_text(data[:4096]).lstrip()
    first_line = text.split("\n", 1)[0]
    cells = [cell.strip().strip('"').lower() for cell in first_line.split(",")]
    return cells[: len(_BLURAY_COM_HEADER)] == _BLURAY_COM_HEADER
