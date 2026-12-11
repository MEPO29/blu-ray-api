"""The collection in memory: every export file in the data directory, merged."""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
import shutil
import threading
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from .local import LOCAL_DIR, LOCAL_SOURCE, LocalAddition, LocalLists, WishlistItem
from .models import CollectionStatus, Film, MediaFormat, Movie, SourceReport, Stats
from .normalize import alnum, deslugify, fold, gtin_key, normalize_upc, sort_title, split_title
from .parsers import Item, UnsupportedFileError, parse_export

SUPPORTED_SUFFIXES = (".csv", ".tsv", ".txt", ".html", ".htm")
ARCHIVE_DIR = "archive"
# Item fields that Movie has under the same name (`ref` becomes `bluray_id` and `url`).
_PLAIN_FIELDS = [f.name for f in dataclasses.fields(Item) if f.name not in ("ref", "edition_ref", "extra")]


class EmptyExportError(ValueError):
    def __init__(self, file: str, warnings: list[str]):
        super().__init__(f"No movies found in {file}.")
        self.file = file
        self.warnings = warnings


class ImportMode(str, Enum):
    replace = "replace"
    append = "append"


class SortField(str, Enum):
    title = "title"
    added_date = "added_date"
    release_date = "release_date"
    studio = "studio"
    format = "format"
    year = "year"
    runtime = "runtime"
    rating = "rating"


@dataclass(eq=False)
class _Entry:
    item: Item
    sources: list[str] = field(default_factory=list)
    films: list[Item] = field(default_factory=list)


@dataclass(frozen=True)
class _Snapshot:
    movies: tuple[Movie, ...] = ()
    by_id: dict[str, Movie] = field(default_factory=dict)
    titles: dict[str, tuple[str, str]] = field(default_factory=dict)  # id -> folded, alphanumerics
    barcodes: dict[str, set[str]] = field(default_factory=dict)  # id -> GTIN-14 keys
    sources: tuple[SourceReport, ...] = ()
    loaded_at: datetime | None = None


class CollectionStore:
    """Holds the merged collection; reloads it from `data_dir` on demand.

    Readers take the current snapshot without locking; reloads and imports build a new
    snapshot and swap it in under a lock.
    """

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._snapshot = _Snapshot()
        self.local = LocalLists(self.data_dir / LOCAL_DIR)

    # --- loading ---------------------------------------------------------------------------

    def export_files(self) -> list[Path]:
        return sorted(
            path
            for path in self.data_dir.iterdir()
            if path.is_file()
            and not path.name.startswith(".")
            and path.suffix.lower() in SUPPORTED_SUFFIXES
        )

    def _load_all(self) -> _Snapshot:
        try:
            additions, problem = self.local.additions(), None
        except Exception as exc:  # a hand-edited, broken file must not hide the exports
            additions, problem = [], f"Could not read it: {exc}"
        return _load(self.export_files(), additions, problem)

    def reload(self) -> CollectionStatus:
        with self._lock:
            self._snapshot = self._load_all()
        return self.status()

    def import_files(
        self, uploads: list[tuple[str, bytes]], mode: ImportMode = ImportMode.replace
    ) -> CollectionStatus:
        """Check every upload first, so a bad file leaves the collection as it was."""
        mode = ImportMode(mode)
        checked = []
        for filename, data in uploads:
            try:
                result = parse_export(data)
            except UnsupportedFileError as exc:
                raise UnsupportedFileError(f"{filename}: {exc}") from exc
            if not result.items:
                raise EmptyExportError(filename, result.warnings)
            checked.append((filename, result.kind, data))
        with self._lock:
            if mode is ImportMode.replace:
                self._archive(self.export_files())
            for filename, kind, data in checked:
                self._write(self._safe_name(filename, kind), data)
            self._snapshot = self._load_all()
        return self.status()

    def import_export(self, data: bytes, name: str) -> tuple[str, CollectionStatus]:
        """Import one fresh export: it replaces the stored file sharing most of its movies
        (the older export of the same list), or is added as `name` when none does.

        Returns the stored file name and the new status.
        """
        result = parse_export(data)
        if not result.items:
            raise EmptyExportError(name, result.warnings)
        keys = _item_keys(result.items)
        with self._lock:
            target = self._overlapping_file(keys)
            if target is not None:
                self._archive([target])
                filename = target.name
            else:
                filename = self._safe_name(name, result.kind)
            self._write(filename, data)
            self._snapshot = self._load_all()
        return filename, self.status()

    def _overlapping_file(self, keys: set[str]) -> Path | None:
        """The stored file at least half of whose movies are in `keys`, the most overlapping."""
        best, best_share = None, 0.5
        for path in self.export_files():
            try:
                existing = _item_keys(parse_export(path.read_bytes()).items)
            except Exception:
                continue
            if existing:
                share = len(existing & keys) / len(existing)
                if share >= best_share:
                    best, best_share = path, share
        return best

    def _archive(self, files: list[Path]) -> None:
        """Move files aside instead of deleting them: data/archive/<UTC time>/."""
        if not files:
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target, n = self.data_dir / ARCHIVE_DIR / stamp, 1
        while target.exists():
            n += 1
            target = self.data_dir / ARCHIVE_DIR / f"{stamp}-{n}"
        target.mkdir(parents=True)
        for path in files:
            shutil.move(str(path), target / path.name)

    def _safe_name(self, filename: str, kind: str) -> str:
        base = Path(filename.replace("\\", "/")).name
        stem, suffix = os.path.splitext(base)
        if suffix.lower() not in SUPPORTED_SUFFIXES:
            suffix = ".csv" if kind == "csv" else ".html"
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:80] or "export"
        name, n = f"{stem}{suffix.lower()}", 1
        while (self.data_dir / name).exists():
            n += 1
            name = f"{stem}-{n}{suffix.lower()}"
        return name

    def _write(self, name: str, data: bytes) -> None:
        temporary = self.data_dir / f".{name}.tmp"
        temporary.write_bytes(data)
        os.replace(temporary, self.data_dir / name)

    # --- local additions -------------------------------------------------------------------

    def add_local(self, **fields: object) -> tuple[LocalAddition, Movie | None]:
        """Record a movie in the local additions list; returns it and the movie it became."""
        entry = self.local.add_addition(**fields)
        with self._lock:
            self._snapshot = self._load_all()
        return entry, self.movie_for_addition(entry.id)

    def update_local(
        self, entry_id: str, changes: dict[str, object], clear: set[str] = frozenset()
    ) -> LocalAddition | None:
        entry = self.local.update_addition(entry_id, changes, clear)
        if entry is not None:
            with self._lock:
                self._snapshot = self._load_all()
        return entry

    def remove_local(self, entry_id: str) -> LocalAddition | None:
        entry = self.local.remove_addition(entry_id)
        if entry is not None:
            with self._lock:
                self._snapshot = self._load_all()
        return entry

    def movie_for_addition(self, entry_id: str) -> Movie | None:
        """The collection movie a local addition is part of (possibly merged with an export)."""
        return next(
            (m for m in self._snapshot.movies if m.extra.get(LOCAL_ID_KEY) == entry_id), None
        )

    def owned_matches(self, wish: WishlistItem) -> list[Movie]:
        """Movies you own with the same barcode or ASIN as a wishlist item."""
        codes = {gtin_key(code) for code in (wish.upc, wish.ean) if code}
        return [
            m for m in self._snapshot.movies
            if (codes and codes & self._snapshot.barcodes.get(m.id, set()))
            or (wish.asin and m.asin == wish.asin)
        ]

    # --- reading ---------------------------------------------------------------------------

    def status(self) -> CollectionStatus:
        snapshot = self._snapshot
        return CollectionStatus(
            loaded_at=snapshot.loaded_at, total=len(snapshot.movies), sources=list(snapshot.sources)
        )

    def get(self, movie_id: str) -> Movie | None:
        return self._snapshot.by_id.get(movie_id)

    def query(
        self,
        *,
        q: str | None = None,
        formats: set[MediaFormat] | None = None,
        studio: str | None = None,
        casing: str | None = None,
        watched: bool | None = None,
        year: int | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        sort: SortField = SortField.title,
        descending: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[int, list[Movie]]:
        snapshot = self._snapshot
        movies: Iterable[Movie] = snapshot.movies
        if q and q.strip():
            movies = filter(_matcher(snapshot, q), movies)
        if formats:
            movies = (m for m in movies if m.format in formats)
        if studio:
            movies = (m for m in movies if _contains(m.studio, studio))
        if casing:
            movies = (m for m in movies if _contains(m.casing, casing))
        if watched is not None:
            movies = (m for m in movies if m.watched is watched)
        if year is not None:
            movies = (m for m in movies if m.year == year)
        if year_from is not None:
            movies = (m for m in movies if m.year is not None and m.year >= year_from)
        if year_to is not None:
            movies = (m for m in movies if m.year is not None and m.year <= year_to)
        ordered = _sorted(list(movies), sort, descending)
        return len(ordered), ordered[offset : offset + limit]

    def stats(self) -> Stats:
        movies = self._snapshot.movies

        def count(values: Iterable[str]) -> dict[str, int]:
            return dict(Counter(values).most_common())

        by_decade = Counter(f"{m.year // 10 * 10}s" if m.year else "Unknown" for m in movies)
        return Stats(
            total=len(movies),
            by_format=count(m.format.value if m.format else "Unknown" for m in movies),
            by_studio=count(m.studio or "Unknown" for m in movies),
            by_casing=count(m.casing or "Unknown" for m in movies),
            by_decade=dict(sorted(by_decade.items(), key=lambda kv: (kv[0] == "Unknown", kv[0]))),
            discs={
                "blu-ray": sum(m.bluray_discs or 0 for m in movies),
                "dvd": sum(m.dvd_discs or 0 for m in movies),
            },
            watched=sum(1 for m in movies if m.watched),
            without_title=sum(1 for m in movies if not m.title),
            total_runtime_minutes=sum(m.runtime_minutes or 0 for m in movies),
        )


def _contains(value: str | None, needle: str) -> bool:
    return value is not None and fold(needle) in fold(value)


def _matcher(snapshot: _Snapshot, q: str) -> Callable[[Movie], bool]:
    """Title text ignoring case and accents ('amelie'), or ignoring punctuation too
    ('wall-e' finds 'WALL•E'); or an exact UPC/EAN (either form) or ASIN."""
    needle, squashed, asin = fold(q), alnum(q), q.strip().upper()
    barcode = normalize_upc(q)
    gtin = gtin_key(barcode) if barcode else None

    def matches(movie: Movie) -> bool:
        folded, title_squashed = snapshot.titles.get(movie.id, ("", ""))
        return bool(
            (needle and needle in folded)
            or (len(squashed) >= 2 and squashed in title_squashed)
            or (gtin and gtin in snapshot.barcodes.get(movie.id, ()))
            or (movie.asin and movie.asin == asin)
        )

    return matches


LOCAL_ID_KEY = "local_addition_id"


def _load(
    files: list[Path], additions: Iterable[LocalAddition] = (), additions_problem: str | None = None
) -> _Snapshot:
    merger = _Merger()
    films: list[tuple[Item, str]] = []
    reports = []
    for path in files:
        try:
            result = parse_export(path.read_bytes())
        except UnsupportedFileError as exc:
            reports.append(SourceReport(file=path.name, kind="unsupported", items=0, warnings=[str(exc)]))
            continue
        except Exception as exc:  # one bad file must not take the whole collection down
            reports.append(
                SourceReport(file=path.name, kind="unreadable", items=0, warnings=[f"Could not read it: {exc}"])
            )
            continue
        if result.kind == "html-hybrid":
            films.extend((item, path.name) for item in result.items)
        else:
            for item in result.items:
                merger.add(item, path.name)
        reports.append(
            SourceReport(
                file=path.name,
                kind=result.kind,
                items=len(result.items),
                columns=result.columns,
                warnings=result.warnings,
            )
        )
    additions = list(additions)
    for addition in additions:
        merger.add(_addition_item(addition), LOCAL_SOURCE)
    if additions or additions_problem:
        reports.append(
            SourceReport(
                file=f"{LOCAL_DIR}/additions.json", kind="local", items=len(additions),
                warnings=[additions_problem] if additions_problem else [],
            )
        )
    unmatched = _attach_films(merger, films)
    if unmatched:
        for report in reports:
            if report.kind == "html-hybrid":
                report.warnings.append(
                    f"{len(unmatched)} film(s) belong to no release in your CSV export and are listed "
                    f"as movies of their own, e.g. {unmatched[0]!r}."
                )
    movies = tuple(_to_movies(merger.entries))
    return _Snapshot(
        movies=movies,
        by_id={m.id: m for m in movies},
        titles={m.id: (fold(m.title), alnum(m.title)) for m in movies if m.title},
        barcodes={m.id: {gtin_key(code) for code in (m.upc, m.ean) if code} for m in movies},
        sources=tuple(reports),
        loaded_at=datetime.now(timezone.utc),
    )


def _addition_item(addition: LocalAddition) -> Item:
    fields = addition.model_dump(exclude={"id"})
    return Item(**fields, extra={LOCAL_ID_KEY: addition.id})


def _attach_films(merger: "_Merger", films: list[tuple[Item, str]]) -> list[str]:
    """Put each film of the collection page on the release it came in (found by the release's
    name, which blu-ray.com puts in the film's link). Films whose release is not among the
    other files stay movies of their own. Returns the titles of those."""
    releases: dict[str, list[_Entry]] = {}
    for entry in merger.entries:
        releases.setdefault(alnum(split_title(entry.item.title)[0] or ""), []).append(entry)
    unmatched = []
    for film, source in films:
        target = None
        if film.edition_ref is not None:
            title, fmt, _ = split_title(deslugify(film.edition_ref.slug))
            candidates = releases.get(alnum(title or ""), [])
            narrowed = [e for e in candidates if fmt is None or e.item.format in (None, fmt)]
            target = (narrowed or candidates or [None])[0]
        if target is None:
            merger.add(film, source)
            unmatched.append(film.title)
            continue
        target.films.append(film)
        if source not in target.sources:
            target.sources.append(source)
    return unmatched


def _item_keys(items: list[Item]) -> set[str]:
    """What identifies the movies of a file: barcodes, else products, else titles."""
    keys = set()
    for item in items:
        codes = _barcodes(item)
        if codes:
            keys.add(codes[0])
        elif item.ref:
            keys.add(item.ref.key)
        elif item.title:
            keys.add("title:" + fold(item.title))
    return keys


def _barcodes(item: Item) -> list[str]:
    return [gtin_key(code) for code in (item.upc, item.ean) if code]


class _Merger:
    """Merges one release seen in several files, or twice in one: by blu-ray.com product,
    then by barcode (UPC or EAN). Never by title, since you may own two editions of a film."""

    def __init__(self) -> None:
        self.entries: list[_Entry] = []
        self._by_ref: dict[str, _Entry] = {}
        self._by_barcode: dict[str, list[_Entry]] = {}

    def add(self, item: Item, source: str) -> None:
        entry = self._match(item)
        if entry is None:
            entry = _Entry(replace(item, extra=dict(item.extra)))
            self.entries.append(entry)
        else:
            _fill(entry.item, item)
        if source not in entry.sources:
            entry.sources.append(source)
        if entry.item.ref:
            self._by_ref[entry.item.ref.key] = entry
        for code in _barcodes(entry.item):
            bucket = self._by_barcode.setdefault(code, [])
            if not any(other is entry for other in bucket):
                bucket.append(entry)

    def _match(self, item: Item) -> _Entry | None:
        if item.ref and item.ref.key in self._by_ref:
            return self._by_ref[item.ref.key]
        for code in _barcodes(item):
            for entry in self._by_barcode.get(code, []):
                # One barcode on two different blu-ray.com products: keep them apart.
                if entry.item.ref is None or item.ref is None:
                    return entry
        return None


def _fill(target: Item, other: Item) -> None:
    for name in _PLAIN_FIELDS + ["ref"]:
        if getattr(target, name) is None and getattr(other, name) is not None:
            setattr(target, name, getattr(other, name))
    for key, value in other.extra.items():
        target.extra.setdefault(key, value)


def _to_movies(entries: list[_Entry]) -> list[Movie]:
    seen: Counter[str] = Counter()
    movies = []
    for entry in entries:
        item = entry.item
        if item.ref:
            base = item.ref.key
        elif item.upc:
            base = f"upc-{item.upc}"
        elif item.ean:
            base = f"ean-{item.ean}"
        else:
            fingerprint = f"{fold(item.title or '')}|{item.year or ''}|{item.format.value if item.format else ''}"
            base = "t-" + hashlib.sha1(fingerprint.encode()).hexdigest()[:10]
        seen[base] += 1
        ref = item.ref or item.edition_ref
        film_models = [
            Film(
                title=f.title or "", year=f.year, runtime_minutes=f.runtime_minutes, rating=f.rating,
                poster_url=f.poster_url, movie_url=f.movie_url,
            )
            for f in sorted(entry.films, key=lambda f: (f.year or 0, f.title or ""))
        ]
        fills = _from_films(entry.films)
        movies.append(
            Movie(
                id=base if seen[base] == 1 else f"{base}-{seen[base]}",
                **{name: getattr(item, name) if getattr(item, name) is not None else fills.get(name)
                   for name in _PLAIN_FIELDS},
                films=film_models,
                bluray_id=ref.id if ref else None,
                url=ref.url if ref else None,
                extra=item.extra,
                sources=list(entry.sources),
            )
        )
    return movies


def _from_films(films: list[Item]) -> dict[str, object]:
    """What a release gets from its films: with one film, that film's year, runtime, rating,
    poster and page; with several, the earliest year, the total runtime and the average rating."""
    if not films:
        return {}
    years = [f.year for f in films if f.year]
    runtimes = [f.runtime_minutes for f in films]
    ratings = [f.rating for f in films if f.rating is not None]
    fills: dict[str, object] = {
        "year": min(years) if years else None,
        "runtime_minutes": sum(runtimes) if all(runtimes) else None,
        "rating": round(sum(ratings) / len(ratings), 1) if ratings else None,
    }
    if len(films) == 1:
        fills.update(poster_url=films[0].poster_url, movie_url=films[0].movie_url)
    return fills


_FORMAT_ORDER = {fmt: index for index, fmt in enumerate(MediaFormat)}


def _sorted(movies: list[Movie], sort: SortField, descending: bool) -> list[Movie]:
    """Sort by `sort`; movies missing that value go last either way. Ties stay by title."""
    by_title = sorted(movies, key=lambda m: (m.title is None, sort_title(m.title or ""), m.year or 0))
    keys: dict[SortField, Callable[[Movie], object]] = {
        SortField.title: lambda m: sort_title(m.title) if m.title else None,
        SortField.added_date: lambda m: m.added_date,
        SortField.release_date: lambda m: m.release_date,
        SortField.studio: lambda m: fold(m.studio) if m.studio else None,
        SortField.format: lambda m: _FORMAT_ORDER[m.format] if m.format else None,
        SortField.year: lambda m: m.year,
        SortField.runtime: lambda m: m.runtime_minutes,
        SortField.rating: lambda m: m.rating,
    }
    key = keys[sort]
    present = [m for m in by_title if key(m) is not None]
    missing = [m for m in by_title if key(m) is None]
    present.sort(key=key, reverse=descending)
    return present + missing
