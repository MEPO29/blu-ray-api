"""The HTTP API. Run with `bluray-collection-api` or `uvicorn bluray_collection.api:create_app --factory`."""

from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from . import __version__
from .bookmarklet import install_page
from .models import CollectionStatus, MediaFormat, Movie, MovieList, Stats
from .normalize import format_from_name
from .parsers import UnsupportedFileError, extract_exporter_csv, is_bluray_com_export
from .store import CollectionStore, EmptyExportError, ImportMode, SortField
from .watcher import DownloadsWatcher

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
FORMAT_NAMES = "4k, blu-ray, 3d, hd-dvd, dvd, digital"

DESCRIPTION = """
Your blu-ray.com movie collection as a REST API.

blu-ray.com has no public API and asks automated clients to stay away from collection pages,
so this API reads what you export or save from the site yourself: the CSV from your
collection's **Export** page, or your collection page saved as HTML. Upload files with
`POST /import`, or put them in the data folder and call `POST /import/reload`.
"""


# Pages the bookmarklet runs on, which may send exports to this API from your browser.
BLURAY_COM_ORIGINS = ["https://www.blu-ray.com", "https://blu-ray.com"]


def create_app(
    data_dir: str | Path | None = None,
    api_key: str | None = None,
    watch_dir: str | Path | None = None,
) -> FastAPI:
    """Build the app. Settings default to $BLURAY_DATA_DIR (else ./data), $BLURAY_API_KEY and
    $BLURAY_WATCH_DIR (a folder to import new blu-ray.com exports from; none by default)."""
    data_dir = data_dir or os.environ.get("BLURAY_DATA_DIR") or "data"
    if api_key is None:
        api_key = os.environ.get("BLURAY_API_KEY") or None
    watch_dir = watch_dir or os.environ.get("BLURAY_WATCH_DIR") or None
    store = CollectionStore(data_dir)
    store.reload()
    watcher = DownloadsWatcher(store, watch_dir) if watch_dir else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if watcher:
            watcher.start()
        yield
        if watcher:
            watcher.stop()

    app = FastAPI(
        title="blu-ray.com Collection API", version=__version__, description=DESCRIPTION, lifespan=lifespan
    )
    app.state.store = store
    app.state.watcher = watcher

    app.add_middleware(
        CORSMiddleware,
        allow_origins=BLURAY_COM_ORIGINS,
        allow_methods=["POST"],
        allow_headers=["Content-Type", "X-API-Key"],
        # Chrome asks before a public site (blu-ray.com) may call a server on your computer.
        allow_private_network=True,
    )

    def require_api_key(
        x_api_key: str | None = Header(None, description="Needed when the server sets BLURAY_API_KEY."),
    ) -> None:
        if api_key and not secrets.compare_digest((x_api_key or "").encode(), api_key.encode()):
            raise HTTPException(401, "Missing or wrong X-API-Key header.")

    api = APIRouter(dependencies=[Depends(require_api_key)])

    @app.get("/health", tags=["meta"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @api.get("/movies", response_model=MovieList, tags=["movies"])
    def list_movies(
        q: str | None = Query(
            None,
            description="Text in the title (case, accents and punctuation ignored), or a UPC, EAN or ASIN.",
        ),
        formats: list[str] | None = Query(
            None, alias="format", description=f"Repeatable or comma-separated: {FORMAT_NAMES}."
        ),
        studio: str | None = Query(None, description="Text in the studio, e.g. 'criterion'."),
        casing: str | None = Query(None, description="Text in the packaging, e.g. 'steelbook'."),
        watched: bool | None = Query(None, description="true or false; movies not marked either way never match."),
        year: int | None = Query(None, description="Exact year."),
        year_from: int | None = Query(None, description="Earliest year, inclusive."),
        year_to: int | None = Query(None, description="Latest year, inclusive."),
        sort: SortField = SortField.title,
        order: Literal["asc", "desc"] = "asc",
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> MovieList:
        total, items = store.query(
            q=q,
            formats=_parse_formats(formats),
            studio=studio,
            casing=casing,
            watched=watched,
            year=year,
            year_from=year_from,
            year_to=year_to,
            sort=sort,
            descending=order == "desc",
            limit=limit,
            offset=offset,
        )
        return MovieList(total=total, limit=limit, offset=offset, items=items)

    @api.get("/movies/{movie_id}", response_model=Movie, tags=["movies"])
    def get_movie(movie_id: str) -> Movie:
        movie = store.get(movie_id)
        if movie is None:
            raise HTTPException(404, f"No movie with id {movie_id!r}.")
        return movie

    @api.get("/stats", response_model=Stats, tags=["movies"])
    def stats() -> Stats:
        return store.stats()

    @api.get("/import/status", response_model=CollectionStatus, tags=["import"])
    def import_status() -> CollectionStatus:
        """What was read from each file: column mapping, counts and warnings."""
        return store.status()

    @api.post("/import", response_model=CollectionStatus, tags=["import"])
    async def import_exports(
        files: list[UploadFile] = File(
            ..., description="blu-ray.com CSV export(s) and/or saved collection page(s)."
        ),
        mode: ImportMode = Query(
            ImportMode.replace,
            description=(
                "replace: these files become your collection (older files move to "
                "<data>/archive/). append: add them to the files already there."
            ),
        ),
    ) -> CollectionStatus:
        uploads = []
        for upload in files:
            data = await upload.read(MAX_UPLOAD_BYTES + 1)
            if len(data) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, f"{upload.filename} is larger than {MAX_UPLOAD_BYTES >> 20} MB.")
            uploads.append((upload.filename or "export", data))
        try:
            return await run_in_threadpool(store.import_files, uploads, mode)
        except UnsupportedFileError as exc:
            raise HTTPException(415, str(exc)) from exc
        except EmptyExportError as exc:
            raise HTTPException(
                422, {"message": str(exc), "file": exc.file, "warnings": exc.warnings}
            ) from exc

    @api.post("/import/bluray-com", tags=["import"])
    async def import_from_bookmarklet(
        request: Request,
        category: str = Query(..., pattern=r"^\d{1,6}$", description="The export's categoryid."),
    ) -> dict:
        """Receives a blu-ray.com CSV export, as sent by the bookmarklet (see /bookmarklet).
        It replaces the earlier export of the same list, or is added as a new file."""
        data = await request.body()
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"The export is larger than {MAX_UPLOAD_BYTES >> 20} MB.")
        data = extract_exporter_csv(data) or data  # the site prints the CSV inside a page
        if not is_bluray_com_export(data):
            raise HTTPException(
                422,
                {"message": "That isn't a blu-ray.com collection export. Are you signed in to blu-ray.com?",
                 "file": None, "warnings": []},
            )
        try:
            name, status = await run_in_threadpool(
                store.import_export, data, f"bluray-com-category-{category}.csv"
            )
        except (UnsupportedFileError, EmptyExportError) as exc:
            raise HTTPException(422, {"message": str(exc), "file": None, "warnings": []}) from exc
        return {"file": name, "total": status.total}

    @app.get("/bookmarklet", response_class=HTMLResponse, tags=["import"])
    def bookmarklet(request: Request, key: str | None = Query(None, description="Your API key, if set.")) -> str:
        """A page to install the one-click import bookmarklet from."""
        if api_key and not secrets.compare_digest((key or "").encode(), api_key.encode()):
            raise HTTPException(401, "Add ?key=<your API key> to this address.")
        return install_page(str(request.base_url), api_key)

    @api.post("/import/reload", response_model=CollectionStatus, tags=["import"])
    def reload() -> CollectionStatus:
        """Read the data folder again, after you changed the files in it."""
        return store.reload()

    app.include_router(api)
    return app


def _parse_formats(values: list[str] | None) -> set[MediaFormat] | None:
    if not values:
        return None
    wanted = set()
    for value in values:
        for name in filter(None, (part.strip() for part in value.split(","))):
            fmt = format_from_name(name)
            if fmt is None:
                raise HTTPException(422, f"Unknown format {name!r}. Use one of: {FORMAT_NAMES}.")
            wanted.add(fmt)
    return wanted or None
