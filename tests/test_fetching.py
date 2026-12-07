"""The two ways to bring a new export in without uploading it: the Downloads-folder watcher and
the bookmarklet's POST /import/bluray-com. Neither contacts blu-ray.com."""

import json
import os
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from bluray_collection.api import create_app
from bluray_collection.bookmarklet import bookmarklet_url
from bluray_collection.parsers import is_bluray_com_export
from bluray_collection.store import CollectionStore
from bluray_collection.watcher import STATE_FILE, DownloadsWatcher

HEADER_LEN = 1
# A row for a release not in the fixture, with no barcode (so it's keyed by title).
EXTRA_ROW = '"Ben-Hur 4K","Warner Bros.",US,,,,,-1,Standard Blu-ray case,-1,1,0,-1,,-1,,,,\n'
ERROR42 = b"<html><body>error42</body></html>"


def rows(export: str) -> list[str]:
    return export.splitlines(keepends=True)[HEADER_LEN:]


def header(export: str) -> str:
    return export.splitlines(keepends=True)[0]


@pytest.fixture
def store(tmp_path, bluray_com_export):
    data = tmp_path / "data"
    data.mkdir()
    (data / "bluray-com-category-7.csv").write_text(bluray_com_export, encoding="utf-8")
    store = CollectionStore(data)
    store.reload()
    return store


# --- recognising an export -------------------------------------------------------------------


def test_recognises_bluray_com_export(bluray_com_export):
    assert is_bluray_com_export(bluray_com_export.encode())
    assert is_bluray_com_export(b"\xef\xbb\xbf" + bluray_com_export.encode())  # with a BOM


@pytest.mark.parametrize(
    "data",
    [b"", ERROR42, b"Title,Format,Year\nAlien,Blu-ray,1979\n", b"Date,Amount\n2026-01-01,4.50\n"],
)
def test_rejects_other_files(data):
    assert not is_bluray_com_export(data)


# --- the store ------------------------------------------------------------------------------


def test_import_export_replaces_the_same_list(store, bluray_com_export):
    newer = bluray_com_export + EXTRA_ROW
    name, status = store.import_export(newer.encode(), "whatever.csv")
    assert name == "bluray-com-category-7.csv"
    assert status.total == len(rows(bluray_com_export)) + 1
    assert [p.name for p in store.export_files()] == ["bluray-com-category-7.csv"]
    archived = list((store.data_dir / "archive").rglob("*.csv"))
    assert len(archived) == 1 and archived[0].read_text(encoding="utf-8") == bluray_com_export


def test_import_export_adds_a_different_list(store, bluray_com_export):
    other = header(bluray_com_export) + EXTRA_ROW
    name, status = store.import_export(other.encode(), "bluray-com-category-12.csv")
    assert name == "bluray-com-category-12.csv"
    assert status.total == len(rows(bluray_com_export)) + 1
    assert len(store.export_files()) == 2


# --- the Downloads watcher ------------------------------------------------------------------


def make_watcher(store, folder):
    folder.mkdir(exist_ok=True)
    watcher = DownloadsWatcher(store, folder, interval=0.01)
    watcher.cutoff = 0.0  # count every file in the folder as new
    return watcher


def test_watcher_imports_a_finished_download(store, tmp_path, bluray_com_export):
    downloads = tmp_path / "Downloads"
    watcher = make_watcher(store, downloads)
    (downloads / "collection.csv").write_text(bluray_com_export + EXTRA_ROW, encoding="utf-8")

    assert watcher.scan_once() == []  # first sight: wait until the size settles
    assert watcher.scan_once() == ["bluray-com-category-7.csv"]
    assert store.status().total == len(rows(bluray_com_export)) + 1
    assert (downloads / "collection.csv").exists()  # the download is left where it was
    state = json.loads((store.data_dir / STATE_FILE).read_text())
    assert state["cutoff"] == (downloads / "collection.csv").stat().st_mtime

    assert watcher.scan_once() == []  # not imported twice
    assert DownloadsWatcher(store, downloads).cutoff == state["cutoff"]  # remembered


def test_watcher_waits_while_the_file_grows(store, tmp_path, bluray_com_export):
    downloads = tmp_path / "Downloads"
    watcher = make_watcher(store, downloads)
    path = downloads / "collection.csv"
    path.write_text(bluray_com_export[:40], encoding="utf-8")
    assert watcher.scan_once() == []
    path.write_text(bluray_com_export + EXTRA_ROW, encoding="utf-8")
    assert watcher.scan_once() == []
    assert watcher.scan_once() == ["bluray-com-category-7.csv"]


def test_watcher_ignores_other_and_older_files(store, tmp_path, bluray_com_export):
    downloads = tmp_path / "Downloads"
    watcher = make_watcher(store, downloads)
    (downloads / "bank.csv").write_text("Date,Amount\n2026-01-01,4.50\n")
    (downloads / "empty.csv").write_text("")
    (downloads / "notes.txt").write_text(bluray_com_export)
    old = downloads / "old-export.csv"
    old.write_text(bluray_com_export + EXTRA_ROW, encoding="utf-8")
    os.utime(old, (1_000_000, 1_000_000))
    watcher.cutoff = 2_000_000

    for _ in range(3):
        assert watcher.scan_once() == []
    assert store.status().total == len(rows(bluray_com_export))
    assert [p.name for p in store.export_files()] == ["bluray-com-category-7.csv"]


def test_watcher_starts_after_the_newest_data_file(store, tmp_path):
    newest = max(p.stat().st_mtime for p in store.export_files())
    assert DownloadsWatcher(store, tmp_path).cutoff == newest


def test_missing_folder_is_not_an_error(store, tmp_path):
    watcher = DownloadsWatcher(store, tmp_path / "nowhere")
    assert watcher.scan_once() == []
    watcher.start()
    watcher.stop()


# --- the bookmarklet endpoint ---------------------------------------------------------------


@pytest.fixture
def client(store):
    return TestClient(create_app(data_dir=store.data_dir, api_key=""))


def post_export(client, body, category="7", **headers):
    return client.post(
        f"/import/bluray-com?category={category}", content=body, headers={"Content-Type": "text/plain", **headers}
    )


def test_bookmarklet_import(client, bluray_com_export):
    response = post_export(client, (bluray_com_export + EXTRA_ROW).encode())
    assert response.status_code == 200, response.text
    assert response.json() == {"file": "bluray-com-category-7.csv", "total": len(rows(bluray_com_export)) + 1}
    assert client.get("/movies?q=ben-hur").json()["total"] == 1


@pytest.mark.parametrize("body", [ERROR42, b"Title,Format\nAlien,Blu-ray\n", b""])
def test_bookmarklet_import_rejects_other_pages(client, body, bluray_com_export):
    response = post_export(client, body)
    assert response.status_code == 422
    assert "signed in" in response.json()["detail"]["message"]
    assert client.get("/movies").json()["total"] == len(rows(bluray_com_export))


@pytest.mark.parametrize("category", ["", "abc", "7%26u%3D1", "1234567"])
def test_bookmarklet_import_checks_the_category(client, bluray_com_export, category):
    assert post_export(client, bluray_com_export.encode(), category=category).status_code == 422


def test_bookmarklet_import_needs_the_key(tmp_path, bluray_com_export):
    client = TestClient(create_app(data_dir=tmp_path, api_key="s3cret"))
    assert post_export(client, bluray_com_export.encode()).status_code == 401
    assert post_export(client, bluray_com_export.encode(), **{"X-API-Key": "s3cret"}).status_code == 200


def preflight(client, origin):
    return client.options(
        "/import/bluray-com?category=7",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-api-key",
            "Access-Control-Request-Private-Network": "true",
        },
    )


def test_blu_ray_com_may_call_the_api(client):
    response = preflight(client, "https://www.blu-ray.com")
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://www.blu-ray.com"
    assert response.headers["access-control-allow-private-network"] == "true"


def test_other_sites_may_not(client):
    response = preflight(client, "https://evil.example")
    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers
    simple = client.get("/movies", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in simple.headers


# --- the install page -----------------------------------------------------------------------


def test_bookmarklet_page(client):
    response = client.get("/bookmarklet")
    assert response.status_code == 200
    assert 'href="javascript:' in response.text
    assert "http://testserver" in unquote(response.text)


def test_bookmarklet_page_needs_the_key(tmp_path):
    client = TestClient(create_app(data_dir=tmp_path, api_key="s3cret"))
    assert client.get("/bookmarklet").status_code == 401
    assert client.get("/bookmarklet?key=wrong").status_code == 401
    page = client.get("/bookmarklet?key=s3cret")
    assert page.status_code == 200 and "s3cret" in unquote(page.text)


def test_bookmarklet_script_embeds_settings_safely():
    script = unquote(bookmarklet_url("http://127.0.0.1:8000/", 'a"b</script>'))
    assert script.startswith("javascript:(async () => {")
    assert 'const api = "http://127.0.0.1:8000", key = "a\\"b</script>";' in script
