"""An MCP server over your collection, for AI agents.

Run it with `bluray-collection-mcp [--data-dir DIR]`; it talks MCP over stdin/stdout. It reads the
same data folder as the REST API, and keeps what an agent adds in `<data>/local/` (see local.py).
Nothing here contacts blu-ray.com.
"""

from __future__ import annotations

import argparse
import logging
import os
from datetime import date
from typing import Annotated, Literal

from pydantic import Field

from . import __version__
from .deals import DealFinder, PriceCheck, Wanted, finder_from_env
from .local import LOCAL_SOURCE, WishlistItem
from .models import MediaFormat, Movie
from .normalize import alnum, format_from_name, normalize_upc, parse_asin
from .store import CollectionStore, SortField

try:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations
except ImportError as exc:  # pragma: no cover - depends on the install
    raise SystemExit(
        'The MCP server needs the "mcp" package: pip install -e ".[mcp]"'
    ) from exc

FORMAT_NAMES = "4k, blu-ray, 3d, hd-dvd, dvd, digital"

INSTRUCTIONS = f"""
Tools for the user's physical-media collection, exported from blu-ray.com.

- The collection comes from the user's own blu-ray.com exports. This server can't read from or
  write to blu-ray.com: the site has no API and blocks automated clients.
- `add_to_collection` records a purchase in a list kept on this computer. Tell the user it
  isn't on blu-ray.com until they add it there themselves. Once a fresh export includes it (same
  barcode), the two merge into one movie and the local entry can be removed.
- The wishlist is local too. Prices are as the user entered them; the currency isn't known.
- Search before adding, so you don't record a movie the user already owns. Owning two editions
  of a film (e.g. Blu-ray and 4K) is normal, so a title match alone isn't a duplicate.
- Formats: {FORMAT_NAMES}.
- Deals: check_prices, find_wishlist_deals and find_upgrades read public prices from stores
  (price_sources lists them). They never buy anything. A `match` of barcode or asin is the exact
  release; title and title_partial are by name only, so say the edition needs checking. Store
  prices are in the store's currency; don't compare them with what the user paid as if equal.
"""

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
PRICES = ToolAnnotations(read_only_hint=True, open_world_hint=True)
ADD = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
REMOVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)

Barcode = Annotated[str | None, Field(description="UPC (12 digits) or EAN (13 digits).")]
Asin = Annotated[str | None, Field(description="Amazon product id, 10 characters.")]
FormatName = Annotated[str | None, Field(description=f"One of: {FORMAT_NAMES}.")]


def create_server(
    data_dir: str | os.PathLike[str] | None = None, finder: DealFinder | None = None
) -> MCPServer:
    store = CollectionStore(data_dir or os.environ.get("BLURAY_DATA_DIR") or "data")
    store.reload()
    deals: list[DealFinder] = [finder] if finder else []

    def finder_() -> DealFinder:
        if not deals:  # built on first use, so the server starts without touching the network
            deals.append(finder_from_env())
        return deals[0]
    server = MCPServer(
        name="bluray-collection",
        title="Blu-ray collection",
        version=__version__,
        instructions=INSTRUCTIONS.strip(),
    )

    # --- reading -------------------------------------------------------------------------

    @server.tool(annotations=READ)
    def search_collection(
        query: Annotated[str | None, Field(
            description="Text in the title (case, accents and punctuation ignored), or a UPC, EAN or ASIN."
        )] = None,
        formats: Annotated[list[str] | None, Field(description=f"Any of: {FORMAT_NAMES}.")] = None,
        studio: Annotated[str | None, Field(description="Text in the studio or label, e.g. 'criterion'.")] = None,
        casing: Annotated[str | None, Field(description="Text in the packaging, e.g. 'steelbook'.")] = None,
        watched: bool | None = None,
        year_from: Annotated[int | None, Field(description="The film's year, where known.")] = None,
        year_to: int | None = None,
        sort: Literal["title", "added_date", "release_date", "studio", "format", "year", "runtime", "rating"] = "title",
        descending: bool = False,
        limit: Annotated[int, Field(ge=1, le=200)] = 25,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict:
        """Search the user's collection. Returns a short summary of each movie; use get_movie for
        everything known about one. With no arguments it lists the collection by title."""
        total, movies = store.query(
            q=query,
            formats=_formats(formats),
            studio=studio,
            casing=casing,
            watched=watched,
            year_from=year_from,
            year_to=year_to,
            sort=SortField(sort),
            descending=descending,
            limit=limit,
            offset=offset,
        )
        return {"total": total, "offset": offset, "movies": [_summary(m) for m in movies]}

    @server.tool(annotations=READ)
    def get_movie(movie_id: Annotated[str, Field(description="An id from search_collection.")]) -> dict:
        """Everything known about one movie in the collection."""
        movie = store.get(movie_id)
        if movie is None:
            raise ToolError(f"No movie with id {movie_id!r}. Use search_collection to find ids.")
        return movie.model_dump(mode="json", exclude_none=True, exclude_defaults=True) | {"id": movie.id}

    @server.tool(annotations=READ)
    def collection_stats() -> dict:
        """Counts by format, studio, packaging and decade, disc totals, and how many are watched."""
        return store.stats().model_dump(mode="json")

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                             idempotent_hint=True, open_world_hint=False))
    def reload_collection() -> dict:
        """Read the data folder again, e.g. after the user imported a fresh blu-ray.com export.
        Returns each file read, its movie count and any warnings."""
        status = store.reload()
        return {
            "total": status.total,
            "files": [
                {"file": s.file, "kind": s.kind, "items": s.items, **({"warnings": s.warnings} if s.warnings else {})}
                for s in status.sources
            ],
        }

    # --- local additions -----------------------------------------------------------------

    @server.tool(annotations=ADD)
    def add_to_collection(
        title: Annotated[str, Field(min_length=1, description="The release's title, without the format.")],
        format: FormatName = None,
        barcode: Barcode = None,
        asin: Asin = None,
        year: Annotated[int | None, Field(ge=1880, le=2100, description="The film's year.")] = None,
        studio: Annotated[str | None, Field(description="Studio or label, e.g. 'Criterion'.")] = None,
        casing: Annotated[str | None, Field(description="Packaging, e.g. 'SteelBook'.")] = None,
        retailer: str | None = None,
        price: Annotated[float | None, Field(ge=0)] = None,
        comment: str | None = None,
        watched: bool | None = None,
        allow_same_barcode: Annotated[bool, Field(
            description="Add it even though a movie with this barcode or ASIN is already in the collection."
        )] = False,
    ) -> dict:
        """Record a movie the user just got, in a list kept on this computer (not on blu-ray.com).
        Refuses a barcode or ASIN already in the collection unless allow_same_barcode is set."""
        fmt = _format(format)
        upc, ean = _barcode(barcode)
        asin_code = _asin(asin)
        if not allow_same_barcode:
            for code in (ean or upc, asin_code):
                if code:
                    _, owned = store.query(q=code, limit=1)
                    if owned:
                        raise ToolError(
                            f"{code} is already in the collection as {owned[0].title!r} "
                            f"(id {owned[0].id}). Pass allow_same_barcode=true to add a second copy."
                        )
        _, similar = store.query(q=title, limit=5)
        entry, movie = store.add_local(
            title=title.strip(), format=fmt, year=year, studio=studio, upc=upc, ean=ean, asin=asin_code,
            casing=casing, retailer=retailer, price=price, comment=comment, watched=watched,
            added_date=date.today(),
        )
        return {
            "added": entry.model_dump(mode="json", exclude_none=True),
            "movie_id": movie.id if movie else None,
            "similar_titles_already_owned": [_summary(m) for m in similar],
            "note": "Saved on this computer only. Add it on blu-ray.com too to keep your account in step.",
        }

    @server.tool(annotations=READ)
    def list_local_additions() -> dict:
        """Movies added on this computer, and whether each has since turned up in an export
        (then the local entry is no longer needed)."""
        items = []
        for entry in store.local.additions():
            movie = store.movie_for_addition(entry.id)
            in_export = bool(movie and any(source != LOCAL_SOURCE for source in movie.sources))
            items.append(
                entry.model_dump(mode="json", exclude_none=True)
                | {"movie_id": movie.id if movie else None, "also_in_export": in_export}
            )
        return {"total": len(items), "additions": items}

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                             idempotent_hint=True, open_world_hint=False))
    def update_local_addition(
        addition_id: Annotated[str, Field(description="An id from list_local_additions, e.g. 'add-1a2b3c4d'.")],
        title: Annotated[str | None, Field(min_length=1)] = None,
        format: FormatName = None,
        barcode: Barcode = None,
        asin: Asin = None,
        year: Annotated[int | None, Field(ge=1880, le=2100)] = None,
        studio: str | None = None,
        casing: str | None = None,
        retailer: str | None = None,
        price: Annotated[float | None, Field(ge=0)] = None,
        comment: str | None = None,
        watched: bool | None = None,
        clear: Annotated[list[Literal[
            "format", "barcode", "asin", "year", "studio", "casing", "retailer", "price", "comment", "watched"
        ]] | None, Field(description="Fields to empty.")] = None,
    ) -> dict:
        """Correct a movie in the local additions list: only the fields given change. Movies from
        blu-ray.com exports can't be edited here; the user edits those on blu-ray.com."""
        changes: dict[str, object] = {
            name: value for name, value in {
                "title": title.strip() if title else None, "format": _format(format), "asin": _asin(asin),
                "year": year, "studio": studio, "casing": casing, "retailer": retailer, "price": price,
                "comment": comment, "watched": watched,
            }.items() if value is not None
        }
        if barcode:
            changes["upc"], changes["ean"] = _barcode(barcode)
        emptied = set(clear or [])
        if "barcode" in emptied:
            emptied = (emptied - {"barcode"}) | {"upc", "ean"}
        if not changes and not emptied:
            raise ToolError("Nothing to change: give at least one field, or fields to clear.")
        if emptied & {"upc", "ean"} and barcode:
            raise ToolError("Give a barcode or clear it, not both.")
        entry = store.update_local(addition_id, changes, emptied)
        if entry is None:
            raise ToolError(f"No local addition with id {addition_id!r}. See list_local_additions.")
        movie = store.movie_for_addition(entry.id)
        return {"updated": entry.model_dump(mode="json", exclude_none=True), "movie_id": movie.id if movie else None}

    @server.tool(annotations=REMOVE)
    def remove_local_addition(
        addition_id: Annotated[str, Field(description="An id from list_local_additions, e.g. 'add-1a2b3c4d'.")],
    ) -> dict:
        """Remove a movie from the local additions list. Movies from blu-ray.com exports can't be
        removed here; the user removes those on blu-ray.com and exports again."""
        entry = store.remove_local(addition_id)
        if entry is None:
            raise ToolError(f"No local addition with id {addition_id!r}. See list_local_additions.")
        return {"removed": entry.model_dump(mode="json", exclude_none=True)}

    # --- wishlist ------------------------------------------------------------------------

    @server.tool(annotations=ADD)
    def add_to_wishlist(
        title: Annotated[str, Field(min_length=1)],
        format: FormatName = None,
        barcode: Barcode = None,
        asin: Asin = None,
        year: Annotated[int | None, Field(ge=1880, le=2100)] = None,
        max_price: Annotated[float | None, Field(ge=0, description="The most the user would pay.")] = None,
        note: str | None = None,
    ) -> dict:
        """Add a release the user wants to the wishlist (kept on this computer)."""
        upc, ean = _barcode(barcode)
        wish = store.local.add_wish(
            title=title.strip(), format=_format(format), year=year, upc=upc, ean=ean, asin=_asin(asin),
            max_price=max_price, note=note, added_date=date.today(),
        )
        return _wish(store, wish)

    @server.tool(annotations=READ)
    def list_wishlist() -> dict:
        """The wishlist, each item with any movie already owned that has the same barcode or ASIN."""
        items = [_wish(store, wish) for wish in store.local.wishlist()]
        return {"total": len(items), "wishlist": items}

    @server.tool(annotations=REMOVE)
    def remove_from_wishlist(
        item_id: Annotated[str, Field(description="An id from list_wishlist, e.g. 'wish-1a2b3c4d'.")],
    ) -> dict:
        """Remove an item from the wishlist, e.g. once the user bought it."""
        wish = store.local.remove_wish(item_id)
        if wish is None:
            raise ToolError(f"No wishlist item with id {item_id!r}. See list_wishlist.")
        return {"removed": wish.model_dump(mode="json", exclude_none=True)}

    # --- deals ---------------------------------------------------------------------------

    @server.tool(annotations=READ)
    def price_sources() -> dict:
        """The stores prices come from, and how to enable the ones not set up."""
        return {"sources": finder_().describe()}

    @server.tool(annotations=PRICES)
    def check_prices(
        movie_id: Annotated[str | None, Field(description="A movie in the collection, from search_collection.")] = None,
        wishlist_id: Annotated[str | None, Field(description="A wishlist item, from list_wishlist.")] = None,
        title: str | None = None,
        format: FormatName = None,
        barcode: Barcode = None,
        asin: Asin = None,
        sources: Annotated[list[str] | None, Field(description="Only these, by name from price_sources.")] = None,
    ) -> dict:
        """Current prices for one release, cheapest first. Give a movie_id or wishlist_id, or
        describe the release; a barcode or ASIN finds the exact edition."""
        if movie_id:
            movie = store.get(movie_id)
            if movie is None:
                raise ToolError(f"No movie with id {movie_id!r}.")
            wanted = Wanted(movie.title, movie.format, movie.upc, movie.ean, movie.asin)
        elif wishlist_id:
            wish = next((w for w in store.local.wishlist() if w.id == wishlist_id), None)
            if wish is None:
                raise ToolError(f"No wishlist item with id {wishlist_id!r}.")
            wanted = _wanted(wish)
        else:
            upc, ean = _barcode(barcode)
            wanted = Wanted(title.strip() if title else None, _format(format), upc, ean, _asin(asin))
        if not (wanted.title or wanted.barcodes() or wanted.asin):
            raise ToolError("Give a movie_id, a wishlist_id, a title, a barcode or an ASIN.")
        return _check(wanted, finder_().check(wanted, set(sources) if sources else None))

    @server.tool(annotations=PRICES)
    def find_wishlist_deals(
        limit: Annotated[int, Field(ge=1, le=50, description="Wishlist items to check.")] = 25,
    ) -> dict:
        """Prices for each wishlist item. Items whose best price is at or under their max_price
        come first, marked under_max_price."""
        results, problems = [], set()
        for wish in store.local.wishlist()[:limit]:
            check = finder_().check(_wanted(wish))
            problems.update(check.problems)
            best = check.best
            results.append({
                "wishlist_id": wish.id, "title": wish.title,
                "format": wish.format.value if wish.format else None, "max_price": wish.max_price,
                "under_max_price": bool(best and wish.max_price is not None and best.total <= wish.max_price),
                "best": best.as_dict() if best else None,
                "other_offers": [o.as_dict() for o in check.offers if o is not best][:3],
            })
        results.sort(key=lambda r: (not r["under_max_price"], r["best"] is None,
                                    r["best"]["total"] if r["best"] else 0))
        return {"checked": len(results), "items": results, "problems": sorted(problems)}

    @server.tool(annotations=PRICES)
    def find_upgrades(
        query: Annotated[str | None, Field(description="Only owned titles matching this.")] = None,
        studio: str | None = None,
        limit: Annotated[int, Field(ge=1, le=40, description="Owned movies to check.")] = 10,
        offset: Annotated[int, Field(ge=0, description="Skip this many candidates, to go through the rest.")] = 0,
    ) -> dict:
        """4K editions of movies the user owns only on Blu-ray or DVD, cheapest first. Matches are
        by title, so check each edition before suggesting it."""
        owned_4k = {alnum(m.title) for m in store.query(formats={MediaFormat.UHD_4K}, limit=100_000)[1] if m.title}
        _, older = store.query(q=query, studio=studio, formats={MediaFormat.BLURAY, MediaFormat.DVD}, limit=100_000)
        candidates = [m for m in older if m.title and alnum(m.title) not in owned_4k]
        results, problems = [], set()
        for movie in candidates[offset : offset + limit]:
            check = finder_().check(Wanted(movie.title, MediaFormat.UHD_4K))
            problems.update(check.problems)
            offers = [o for o in check.offers if o.format is MediaFormat.UHD_4K]
            if offers:
                best = min(offers, key=lambda o: o.total)
                results.append({
                    "owned": _summary(movie), "best_4k": best.as_dict(),
                    "other_offers": [o.as_dict() for o in offers if o is not best][:2],
                })
        results.sort(key=lambda r: r["best_4k"]["total"])
        return {
            "candidates": len(candidates), "checked": len(candidates[offset : offset + limit]),
            "next_offset": offset + limit if offset + limit < len(candidates) else None,
            "upgrades": results, "problems": sorted(problems),
        }

    return server


# --- helpers ----------------------------------------------------------------------------------

_SUMMARY_FIELDS = (
    "title", "format", "year", "studio", "casing", "upc", "ean", "asin", "watched", "price", "added_date",
)


def _summary(movie: Movie) -> dict:
    data = movie.model_dump(mode="json", include=set(_SUMMARY_FIELDS), exclude_none=True)
    if len(movie.films) > 1:
        data["films"] = len(movie.films)
    if LOCAL_SOURCE in movie.sources:
        data["added_locally"] = True
    return {"id": movie.id, **data}


def _wish(store: CollectionStore, wish: WishlistItem) -> dict:
    owned = store.owned_matches(wish)
    return wish.model_dump(mode="json", exclude_none=True) | {"owned": [_summary(m) for m in owned]}


def _wanted(wish: WishlistItem) -> Wanted:
    return Wanted(wish.title, wish.format, wish.upc, wish.ean, wish.asin)


def _check(wanted: Wanted, check: PriceCheck) -> dict:
    return {
        "looked_for": {k: v for k, v in {
            "title": wanted.title, "format": wanted.format.value if wanted.format else None,
            "upc": wanted.upc, "ean": wanted.ean, "asin": wanted.asin}.items() if v},
        "offers": [o.as_dict() for o in check.offers],
        "problems": check.problems,
    }


def _format(name: str | None) -> MediaFormat | None:
    if not name or not name.strip():
        return None
    fmt = format_from_name(name)
    if fmt is None:
        raise ToolError(f"Unknown format {name!r}. Use one of: {FORMAT_NAMES}.")
    return fmt


def _formats(names: list[str] | None) -> set[MediaFormat] | None:
    wanted = {_format(part) for name in names or [] for part in name.split(",") if part.strip()}
    return {fmt for fmt in wanted if fmt} or None


def _barcode(value: str | None) -> tuple[str | None, str | None]:
    """(upc, ean): a 12-digit UPC also gets its EAN-13 form and the reverse, as in the export."""
    if not value or not value.strip():
        return None, None
    digits = normalize_upc(value)
    if digits is None:
        raise ToolError(f"{value!r} isn't a barcode: give the 12-digit UPC or 13-digit EAN.")
    if len(digits) == 12:
        return digits, "0" + digits
    if len(digits) == 13 and digits.startswith("0"):
        return digits[1:], digits
    return None, digits


def _asin(value: str | None) -> str | None:
    if not value or not value.strip():
        return None
    asin = parse_asin(value)
    if asin is None:
        raise ToolError(f"{value!r} isn't an ASIN (10 letters and digits).")
    return asin


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="bluray-collection-mcp",
        description="Serve your blu-ray.com collection to AI agents over MCP (stdio).",
    )
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("BLURAY_DATA_DIR", "data"),
        help="Folder holding your export files (default: $BLURAY_DATA_DIR, else ./data).",
    )
    args = parser.parse_args(argv)
    # stdout carries the protocol; anything else goes to stderr.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    create_server(args.data_dir).run("stdio")


if __name__ == "__main__":
    main()
