"""Lists kept on this computer only: movies you added here, and a wishlist.

blu-ray.com can't be written to (see the README), so an agent or you can record a new purchase
here until it shows up in your next export. Both lists live in `<data>/local/` as JSON. That
folder isn't an export file, so imports never archive or replace it.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from .models import MediaFormat

LOCAL_DIR = "local"
LOCAL_SOURCE = "local additions"


class LocalAddition(BaseModel):
    id: str = Field(description="This list's own id, e.g. 'add-1a2b3c4d'.")
    title: str | None = None
    format: MediaFormat | None = None
    year: int | None = None
    studio: str | None = None
    upc: str | None = None
    ean: str | None = None
    asin: str | None = None
    casing: str | None = None
    retailer: str | None = None
    price: float | None = None
    comment: str | None = None
    watched: bool | None = None
    added_date: date = Field(default_factory=date.today)


class WishlistItem(BaseModel):
    id: str = Field(description="This list's own id, e.g. 'wish-1a2b3c4d'.")
    title: str | None = None
    format: MediaFormat | None = None
    year: int | None = None
    upc: str | None = None
    ean: str | None = None
    asin: str | None = None
    max_price: float | None = Field(None, description="The most you'd pay; the currency isn't recorded.")
    note: str | None = None
    added_date: date = Field(default_factory=date.today)


class LocalLists:
    """The two lists, each in one JSON file, written atomically."""

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self._lock = threading.Lock()

    # --- additions -------------------------------------------------------------------------

    def additions(self) -> list[LocalAddition]:
        return [LocalAddition.model_validate(entry) for entry in self._read("additions.json")]

    def add_addition(self, **fields: object) -> LocalAddition:
        with self._lock:
            entries = self.additions()
            entry = LocalAddition(id=_new_id("add", {e.id for e in entries}), **fields)
            self._save("additions.json", [*entries, entry])
        return entry

    def update_addition(
        self, entry_id: str, changes: dict[str, object], clear: set[str] = frozenset()
    ) -> LocalAddition | None:
        """Set the given fields and empty the ones in `clear`; the id and date added stay."""
        with self._lock:
            entries = self.additions()
            for index, entry in enumerate(entries):
                if entry.id == entry_id:
                    data = entry.model_dump() | changes | {name: None for name in clear}
                    entries[index] = LocalAddition.model_validate(data | {"id": entry.id})
                    self._save("additions.json", entries)
                    return entries[index]
        return None

    def remove_addition(self, entry_id: str) -> LocalAddition | None:
        with self._lock:
            entries = self.additions()
            kept = [e for e in entries if e.id != entry_id]
            if len(kept) == len(entries):
                return None
            self._save("additions.json", kept)
        return next(e for e in entries if e.id == entry_id)

    # --- wishlist --------------------------------------------------------------------------

    def wishlist(self) -> list[WishlistItem]:
        return [WishlistItem.model_validate(entry) for entry in self._read("wishlist.json")]

    def add_wish(self, **fields: object) -> WishlistItem:
        with self._lock:
            entries = self.wishlist()
            entry = WishlistItem(id=_new_id("wish", {e.id for e in entries}), **fields)
            self._save("wishlist.json", [*entries, entry])
        return entry

    def remove_wish(self, entry_id: str) -> WishlistItem | None:
        with self._lock:
            entries = self.wishlist()
            kept = [e for e in entries if e.id != entry_id]
            if len(kept) == len(entries):
                return None
            self._save("wishlist.json", kept)
        return next(e for e in entries if e.id == entry_id)

    # --- files -----------------------------------------------------------------------------

    def _read(self, name: str) -> list[dict]:
        path = self.folder / name
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []

    def _save(self, name: str, entries: list[BaseModel]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        temporary = self.folder / f".{name}.tmp"
        payload = [entry.model_dump(mode="json", exclude_none=True) for entry in entries]
        temporary.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, self.folder / name)


def _new_id(prefix: str, taken: set[str]) -> str:
    while True:
        candidate = f"{prefix}-{secrets.token_hex(4)}"
        if candidate not in taken:
            return candidate
