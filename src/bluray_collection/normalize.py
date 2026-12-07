"""Turning loosely formatted export values into clean fields."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime

from .models import MediaFormat

SITE = "https://www.blu-ray.com"

# Product pages look like /movies/Ben-Hur-4K-Blu-ray/400505/ or /digital/Verity-Digital/79108/,
# written absolute, protocol-relative or relative.
_PRODUCT_URL = re.compile(
    r"^(?:(?:https?:)?(?://)?(?:www\.)?blu-ray\.com)?"
    r"/(?P<section>movies|dvd|digital)/(?P<slug>[^/?#\s]+)/(?P<id>\d+)(?:[/?#]|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ProductRef:
    """A product on blu-ray.com: its section, URL slug and numeric id."""

    section: str
    slug: str
    id: int

    @property
    def key(self) -> str:
        return f"{self.section}-{self.id}"

    @property
    def url(self) -> str:
        return f"{SITE}/{self.section}/{self.slug}/{self.id}/"


def parse_product_url(value: str | None) -> ProductRef | None:
    if not value:
        return None
    match = _PRODUCT_URL.match(value.strip())
    if not match:
        return None
    return ProductRef(match["section"].lower(), match["slug"], int(match["id"]))


# --- text ---------------------------------------------------------------------------------


def clean_text(value: object) -> str | None:
    """Collapse whitespace; empty becomes None."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def fold(text: str) -> str:
    """Case- and accent-insensitive form of `text`, for searching and sorting."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(stripped.casefold().split())


def alnum(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", fold(text))


_LEADING_ARTICLE = re.compile(r"^(?:the|a|an)\s+")


def sort_title(title: str) -> str:
    """'The Matrix' sorts as 'matrix', the way collection lists usually do."""
    return _LEADING_ARTICLE.sub("", fold(title))


def deslugify(slug: str) -> str:
    return " ".join(slug.replace("-", " ").replace("_", " ").split())


# --- formats ------------------------------------------------------------------------------

# In priority order: "4K Ultra HD + Blu-ray + Digital" is a 4K release, "Blu-ray + DVD" a Blu-ray.
_FORMAT_PATTERNS: list[tuple[MediaFormat, re.Pattern[str]]] = [
    (MediaFormat.UHD_4K, re.compile(r"\b4k\b|\bultra[\s-]*hd\b|\buhd\b|\b2160p\b", re.I)),
    (MediaFormat.BLURAY_3D, re.compile(r"\b3-?d\b", re.I)),
    (MediaFormat.HD_DVD, re.compile(r"\bhd[\s-]*dvd\b", re.I)),
    (MediaFormat.BLURAY, re.compile(r"\bblu[\s-]*ray\b", re.I)),
    (MediaFormat.DVD, re.compile(r"\bdvd\b", re.I)),
    (MediaFormat.DIGITAL, re.compile(r"\bdigital\b", re.I)),
]


def _alias_key(text: str) -> str:
    return alnum(text)


_FORMAT_ALIASES: dict[str, MediaFormat] = {
    **dict.fromkeys(
        ("4k", "uhd", "4kuhd", "4kultrahd", "ultrahd", "4kbluray", "uhdbluray", "4kultrahdbluray",
         "ultrahdbluray", "2160p"),
        MediaFormat.UHD_4K,
    ),
    **dict.fromkeys(("3d", "bluray3d", "3dbluray"), MediaFormat.BLURAY_3D),
    **dict.fromkeys(("bluray", "bd"), MediaFormat.BLURAY),
    **dict.fromkeys(("hddvd",), MediaFormat.HD_DVD),
    **dict.fromkeys(("dvd",), MediaFormat.DVD),
    **dict.fromkeys(("digital", "digitalhd", "digital4k", "digitalsd", "digitalcopy"), MediaFormat.DIGITAL),
}


def format_from_name(value: str) -> MediaFormat | None:
    """Exact names only: '4k', 'UHD', 'blu-ray', 'Blu-ray 3D', 'hd-dvd', 'digital', ..."""
    return _FORMAT_ALIASES.get(_alias_key(value))


def format_from_text(text: str | None) -> MediaFormat | None:
    """The format named in free text such as 'Blu-ray + DVD' or '4K Ultra HD + Digital 4K'."""
    if not text or not text.strip():
        return None
    exact = format_from_name(text)
    if exact:
        return exact
    hits = [(m.start(), fmt) for fmt, pattern in _FORMAT_PATTERNS if (m := pattern.search(text))]
    if not hits:
        return None
    # "Digital (4K Ultra HD)" is a digital release in 4K, while "4K Ultra HD + Digital" is a disc.
    if min(hits, key=lambda hit: hit[0])[1] is MediaFormat.DIGITAL:
        return MediaFormat.DIGITAL
    return hits[0][1]


def format_from_ref(ref: ProductRef) -> MediaFormat | None:
    """blu-ray.com puts the format at the end of the slug: Ben-Hur-4K-Blu-ray, Verity-Digital."""
    if ref.section == "digital":
        return MediaFormat.DIGITAL
    if ref.section == "dvd":
        return MediaFormat.DVD
    return split_title(deslugify(ref.slug))[1]


# --- titles -------------------------------------------------------------------------------

_FMT_WORD = (
    r"(?:4K(?:[\s-]*Ultra[\s-]*HD)?|Ultra[\s-]*HD|UHD|3-?D|Blu[\s-]*ray|HD[\s-]*DVD|DVD"
    r"|Digital(?:[\s-]*(?:HD|4K|Copy))?)"
)
_TRAILING_FORMAT = re.compile(
    rf"\s[(\[]?\s*({_FMT_WORD}(?:(?:\s*[/+&]\s*|\s+){_FMT_WORD})*)\s*[)\]]?\s*$", re.IGNORECASE
)
_TRAILING_PAREN = re.compile(r"\s*[(\[]([^()\[\]]*)[)\]]\s*$")
_TRAILING_YEAR = re.compile(r"\s*\((1[89]\d\d|20\d\d)\)\s*$")


def split_title(raw: str | None) -> tuple[str | None, MediaFormat | None, int | None]:
    """Split listing text into title, format and year.

    'Ben-Hur 4K Blu-ray (1959)' -> ('Ben-Hur', 4K Ultra HD, 1959)
    'Verity Digital (4K Ultra HD)' -> ('Verity', Digital, None)
    """
    title = clean_text(raw)
    if not title or len(title) > 300:
        return title, None, None
    fmt: MediaFormat | None = None
    year: int | None = None
    for _ in range(4):  # a few passes, for "Title 4K Blu-ray (1959)" and the like
        before = title
        if (m := _TRAILING_YEAR.search(title)) and m.start() > 0:
            year = year or int(m.group(1))
            title = title[: m.start()]
        if (m := _TRAILING_PAREN.search(title)) and m.start() > 0:
            if found := format_from_text(m.group(1)):
                fmt, title = found, title[: m.start()]
        if (m := _TRAILING_FORMAT.search(title)) and m.start() > 0:
            # Leftmost wins: in "Verity Digital (4K Ultra HD)" the product is Digital.
            fmt, title = format_from_text(m.group(1)) or fmt, title[: m.start()]
        if title == before:
            break
        title = title.rstrip(" -–—:,")
    return title or clean_text(raw), fmt, year


def title_matches_slug(candidate: str, slug: str) -> bool:
    """True when `candidate` is the start of the product's slug, i.e. looks like its title."""
    key = alnum(candidate)
    return bool(key) and alnum(slug).startswith(key)


# --- numbers ------------------------------------------------------------------------------

_YEAR = re.compile(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)")
_STANDALONE_YEAR = re.compile(r"\(?(1[89]\d\d|20\d\d)\)?")


def parse_year(value: object) -> int | None:
    """The first plausible year in a value: '1959', '1959-11-18', '11/18/1959'."""
    text = clean_text(value)
    if not text:
        return None
    match = _YEAR.search(text)
    return int(match.group(1)) if match else None


def standalone_year(value: object) -> int | None:
    """A year only when it is the whole value: '1959' or '(1959)'."""
    text = clean_text(value)
    match = _STANDALONE_YEAR.fullmatch(text) if text else None
    return int(match.group(1)) if match else None


_RUNTIME_HM = re.compile(r"(\d+)\s*h(?:ours?|rs?)?\.?\s*(?:(\d+)\s*m(?:in(?:ute)?s?)?\.?)?", re.I)
_RUNTIME_COLON = re.compile(r"(\d+):(\d{2})(?::\d{2})?")
_RUNTIME_MIN = re.compile(r"(\d+)\s*(?:m|mins?|minutes?)?\.?", re.I)
RUNTIME_WITH_UNIT = re.compile(r"(?<!\d)(\d{1,3})\s*min(?:s|utes)?\b", re.I)


def parse_runtime(value: object) -> int | None:
    """Minutes from '212', '212 min', '3h 32m' or '3:32'."""
    text = clean_text(value)
    if not text:
        return None
    if m := _RUNTIME_HM.fullmatch(text):
        minutes = int(m.group(1)) * 60 + int(m.group(2) or 0)
    elif m := _RUNTIME_COLON.fullmatch(text):
        minutes = int(m.group(1)) * 60 + int(m.group(2))
    elif m := _RUNTIME_MIN.fullmatch(text):
        minutes = int(m.group(1))
    else:
        return None
    return minutes if 0 < minutes < 2000 else None


_SCIENTIFIC = re.compile(r"\d(?:[.,]\d+)?e\+?\d+", re.I)


def normalize_upc(value: object) -> str | None:
    """Digits of a UPC/EAN (8, 12, 13 or 14 long), or None."""
    text = clean_text(value)
    if not text:
        return None
    digits = re.sub(r"[\s-]", "", text)
    if not re.fullmatch(r"[0-9]+", digits):
        return None
    if len(digits) == 11:  # a UPC-A whose leading zero a spreadsheet dropped
        digits = "0" + digits
    return digits if len(digits) in (8, 12, 13, 14) else None


def is_scientific_notation(value: object) -> bool:
    """'8.83929E+11': a barcode a spreadsheet turned into a float, digits lost."""
    text = clean_text(value)
    return bool(text and _SCIENTIFIC.fullmatch(text))


def gtin_key(barcode: str) -> str:
    """UPC-A 883929790036 and EAN-13 0883929790036 are the same code; compare as GTIN-14."""
    return barcode.zfill(14)


def parse_asin(value: object) -> str | None:
    text = (clean_text(value) or "").upper()
    return text if re.fullmatch(r"[A-Z0-9]{10}", text) else None


_DATE_FORMATS = ("%B %d %Y", "%B %d, %Y", "%b %d %Y", "%b %d, %Y", "%Y-%m-%d", "%d %B %Y", "%d %b %Y")


def parse_date(value: object) -> date | None:
    """'March 1 2022' (as blu-ray.com exports it), 'Mar 1, 2022' or '2022-03-01'."""
    text = clean_text(value)
    if not text:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


_TRUE = {"1", "yes", "y", "true", "x"}
_FALSE = {"0", "no", "n", "false"}


def parse_flag(value: object) -> bool | None:
    text = fold(clean_text(value) or "")
    return True if text in _TRUE else False if text in _FALSE else None


def parse_count(value: object) -> int | None:
    text = clean_text(value)
    return int(text) if text and re.fullmatch(r"[0-9]+", text) else None


def parse_price(value: object) -> float | None:
    """'24.99', '$24.99', '24,99 €' or '1,299.00'. The currency is not kept."""
    text = re.sub(r"[^\d.,]", "", clean_text(value) or "")
    if not re.search(r"\d", text):
        return None
    if "," in text and "." in text:  # the later one separates the decimals
        text = text.replace(".", "").replace(",", ".") if text.rfind(",") > text.rfind(".") else text.replace(",", "")
    elif "," in text:
        head, _, tail = text.rpartition(",")
        text = f"{head.replace(',', '')}.{tail}" if len(tail) in (1, 2) else text.replace(",", "")
    try:
        return round(float(text), 2)
    except ValueError:
        return None
