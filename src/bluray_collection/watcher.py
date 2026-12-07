"""Import blu-ray.com exports as they land in a folder, e.g. your browser's Downloads.

Nothing here contacts blu-ray.com: you download the export in your browser as usual, and this
picks the file up. Other files in the folder are left alone; downloaded files are never moved
or deleted.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from .parsers import UnsupportedFileError, is_bluray_com_export
from .store import CollectionStore, EmptyExportError

log = logging.getLogger("bluray_collection.watcher")
STATE_FILE = ".watch-state.json"


class DownloadsWatcher:
    """Polls `folder` for new blu-ray.com CSV exports and imports each one.

    A file counts as new when it was modified after the last one imported (on the first run,
    after the newest file in the data folder), and it is read once its size has stopped
    changing between two polls, so half-finished downloads are skipped.
    """

    def __init__(self, store: CollectionStore, folder: str | Path, interval: float = 3.0):
        self.store = store
        self.folder = Path(folder).expanduser()
        self.interval = interval
        self._state_path = store.data_dir / STATE_FILE
        self._sizes: dict[Path, int] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.cutoff = self._load_cutoff()

    def _load_cutoff(self) -> float:
        try:
            return float(json.loads(self._state_path.read_text())["cutoff"])
        except (OSError, ValueError, KeyError, TypeError):
            return max((p.stat().st_mtime for p in self.store.export_files()), default=0.0)

    def _save_cutoff(self) -> None:
        self._state_path.write_text(json.dumps({"cutoff": self.cutoff}))

    def scan_once(self) -> list[str]:
        """Import what is ready; returns the data-folder names of the files written."""
        if not self.folder.is_dir():
            return []
        imported = []
        candidates = sorted(
            (p for p in self.folder.glob("*.csv") if p.is_file() and p.stat().st_mtime > self.cutoff),
            key=lambda p: p.stat().st_mtime,
        )
        for path in candidates:
            stat = path.stat()
            if stat.st_size == 0:
                continue  # a download that hasn't started writing; its mtime moves when it does
            if self._sizes.get(path) != stat.st_size:
                self._sizes[path] = stat.st_size  # still downloading? Look again next time.
                break  # keep oldest-first order; later files wait for this one
            self._sizes.pop(path, None)
            data = path.read_bytes()
            if is_bluray_com_export(data):
                try:
                    name, status = self.store.import_export(data, f"bluray-com-{path.stem}.csv")
                    imported.append(name)
                    log.info("Imported %s as %s: %d movies in the collection", path.name, name, status.total)
                except (UnsupportedFileError, EmptyExportError) as exc:
                    log.warning("Could not import %s: %s", path.name, exc)
            self.cutoff = stat.st_mtime
            self._save_cutoff()
        return imported

    def start(self) -> None:
        if not self.folder.is_dir():
            log.warning("Not watching %s: no such folder", self.folder)
            return
        log.info("Watching %s for blu-ray.com exports", self.folder)
        self._thread = threading.Thread(target=self._run, name="downloads-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.interval + 1)

    def _run(self) -> None:
        while True:
            try:
                self.scan_once()
            except Exception:  # keep watching whatever one file did
                log.exception("Error while checking %s", self.folder)
            if self._stop.wait(self.interval):
                return
