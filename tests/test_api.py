import pytest
from fastapi.testclient import TestClient

from bluray_collection.api import create_app

SAMPLE = """Title,Format,Year,Runtime,UPC,URL
Ben-Hur,4K Blu-ray,1959,212,,https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/
The Dark Knight,Blu-ray,2008,152,883929000011,
Amélie,DVD,2001,122,,
Verity,,,,,https://www.blu-ray.com/digital/Verity-Digital/79108/
"""


NONE_UNLESS_SET = (
    "title", "format", "year", "studio", "country", "release_date", "added_date", "upc", "ean", "asin",
    "casing", "slipcover", "memorabilia", "digital_copy", "bluray_discs", "dvd_discs", "watched",
    "retailer", "price", "price_comment", "comment", "runtime_minutes", "bluray_id", "url", "cover_url",
    "rating", "poster_url", "movie_url",
)


@pytest.fixture
def data_dir(tmp_path):
    (tmp_path / "collection.csv").write_text(SAMPLE, encoding="utf-8")
    return tmp_path


@pytest.fixture
def client(data_dir):
    return TestClient(create_app(data_dir=data_dir, api_key=""))


def titles(response):
    assert response.status_code == 200, response.text
    return [movie["title"] for movie in response.json()["items"]]


def upload(client, *files, mode="replace"):
    return client.post(
        f"/import?mode={mode}",
        files=[("files", (name, content, "application/octet-stream")) for name, content in files],
    )


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_lists_movies_sorted_by_title_ignoring_articles(client):
    body = client.get("/movies").json()
    assert body["total"] == 4
    assert [m["title"] for m in body["items"]] == ["Amélie", "Ben-Hur", "The Dark Knight", "Verity"]
    ben_hur = body["items"][1]
    assert ben_hur == {
        **dict.fromkeys(NONE_UNLESS_SET),
        "id": "movies-400505",
        "title": "Ben-Hur",
        "format": "4K Ultra HD",
        "year": 1959,
        "runtime_minutes": 212,
        "bluray_id": 400505,
        "url": "https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/",
        "extra": {},
        "films": [],
        "sources": ["collection.csv"],
    }


def test_search_ignores_case_and_accents_and_finds_barcodes(client):
    assert titles(client.get("/movies", params={"q": "AMELIE"})) == ["Amélie"]
    assert titles(client.get("/movies", params={"q": "883929000011"})) == ["The Dark Knight"]


def test_filter_by_format(client):
    assert titles(client.get("/movies?format=4k")) == ["Ben-Hur"]
    assert titles(client.get("/movies?format=dvd,digital")) == ["Amélie", "Verity"]
    assert titles(client.get("/movies?format=Blu-ray&format=uhd")) == ["Ben-Hur", "The Dark Knight"]
    response = client.get("/movies?format=betamax")
    assert response.status_code == 422 and "betamax" in response.json()["detail"]


def test_filter_by_year_and_sort(client):
    assert titles(client.get("/movies?year_from=2000")) == ["Amélie", "The Dark Knight"]
    assert titles(client.get("/movies?year=1959")) == ["Ben-Hur"]
    # Movies without a year go last, in either direction.
    assert titles(client.get("/movies?sort=year&order=desc")) == ["The Dark Knight", "Amélie", "Ben-Hur", "Verity"]
    assert titles(client.get("/movies?sort=runtime")) == ["Amélie", "The Dark Knight", "Ben-Hur", "Verity"]


def test_pagination(client):
    body = client.get("/movies?limit=2&offset=1").json()
    assert (body["total"], body["limit"], body["offset"]) == (4, 2, 1)
    assert [m["title"] for m in body["items"]] == ["Ben-Hur", "The Dark Knight"]
    assert client.get("/movies?limit=0").status_code == 422


def test_get_movie(client):
    assert client.get("/movies/movies-400505").json()["title"] == "Ben-Hur"
    assert client.get("/movies/upc-883929000011").json()["title"] == "The Dark Knight"
    assert client.get("/movies/digital-79108").json()["format"] == "Digital"
    assert client.get("/movies/nope").status_code == 404


def test_stats(client):
    assert client.get("/stats").json() == {
        "total": 4,
        "by_format": {"4K Ultra HD": 1, "Blu-ray": 1, "DVD": 1, "Digital": 1},
        "by_studio": {"Unknown": 4},
        "by_casing": {"Unknown": 4},
        "by_decade": {"1950s": 1, "2000s": 2, "Unknown": 1},
        "discs": {"blu-ray": 0, "dvd": 0},
        "watched": 0,
        "without_title": 0,
        "total_runtime_minutes": 486,
    }


# --- blu-ray.com's CSV export (see conftest.py) ------------------------------------------


@pytest.fixture
def export_client(tmp_path, bluray_com_export):
    (tmp_path / "collection.csv").write_text(bluray_com_export, encoding="utf-8")
    return TestClient(create_app(data_dir=tmp_path, api_key=""))


def test_export_movie(export_client):
    assert export_client.get("/movies/upc-883929790036").json() == {
        **dict.fromkeys(NONE_UNLESS_SET),
        "id": "upc-883929790036",
        "title": "007: The Daniel Craig 5-Film Collection",
        "format": "4K Ultra HD",
        "studio": "Warner Bros.",
        "country": "US",
        "release_date": "2022-03-01",
        "added_date": "2026-01-03",
        "upc": "883929790036",
        "ean": "0883929790036",
        "asin": "B09Q6F7LC8",
        "casing": "Standard Blu-ray case",
        "slipcover": False,
        "memorabilia": False,
        "digital_copy": True,
        "bluray_discs": 10,
        "dvd_discs": 0,
        "watched": False,
        "extra": {},
        "films": [],
        "sources": ["collection.csv"],
    }


def test_export_filters_and_sorting(export_client):
    def get(query):
        return titles(export_client.get(f"/movies?{query}"))

    assert get("studio=criterion") == ["Fantastic Mr. Fox", "Paris, Texas", "WALL•E"]
    assert get("casing=steelbook") == ["The Hunger Games: Complete 4-Film Collection"]
    assert get("format=blu-ray") == ["Fantastic Mr. Fox"]
    assert get("watched=true") == ["Paris, Texas"]
    assert get("watched=false") == [  # WALL•E is marked neither way
        "007: The Daniel Craig 5-Film Collection",
        "Christopher Nolan Collection",
        "Fantastic Mr. Fox",
        "The Hunger Games: Complete 4-Film Collection",
    ]
    assert get("sort=added_date&order=desc&limit=2") == ["WALL•E", "Paris, Texas"]
    assert get("sort=release_date&limit=1") == ["Christopher Nolan Collection"]


def test_export_search(export_client):
    def get(q):
        return titles(export_client.get("/movies", params={"q": q}))

    assert get("wall-e") == ["WALL•E"]  # punctuation ignored
    assert get("883929790036") == get("0883929790036") == ["007: The Daniel Craig 5-Film Collection"]
    assert get("9781681435459") == ["Fantastic Mr. Fox"]  # an ISBN in the EAN column
    assert get("b0cn1jksq1") == ["The Hunger Games: Complete 4-Film Collection"]  # ASIN


def test_export_stats(export_client):
    assert export_client.get("/stats").json() == {
        "total": 6,
        "by_format": {"4K Ultra HD": 5, "Blu-ray": 1},
        "by_studio": {"Criterion": 3, "Warner Bros.": 2, "Lionsgate Films": 1},
        "by_casing": {"Standard Blu-ray case": 3, "DigiPack": 2, "SteelBook": 1},
        "by_decade": {"Unknown": 6},
        "discs": {"blu-ray": 45, "dvd": 0},
        "watched": 1,
        "without_title": 0,
        "total_runtime_minutes": 0,
    }


def test_category_exports_merge_by_barcode(export_client, bluray_com_export):
    # The same release in two exports (e.g. two categories) counts once.
    header, first_row = bluray_com_export.splitlines()[:2]
    response = upload(export_client, ("other.csv", f"{header}\n{first_row}\n".encode()), mode="append")
    assert response.json()["total"] == 6
    assert export_client.get("/movies/upc-883929790036").json()["sources"] == ["collection.csv", "other.csv"]


def test_import_status(client):
    status = client.get("/import/status").json()
    assert status["total"] == 4
    (source,) = status["sources"]
    assert source["file"] == "collection.csv" and source["kind"] == "csv" and source["items"] == 4
    assert source["columns"]["URL"] == "url"


def test_import_replace_moves_older_files_to_the_archive(client, data_dir):
    status = upload(client, ("new export.csv", b"Title,Year\nAlien,1979\n")).json()
    assert status["total"] == 1
    assert titles(client.get("/movies")) == ["Alien"]
    assert sorted(p.name for p in data_dir.iterdir() if p.is_file()) == ["new_export.csv"]
    assert [p.name for p in (data_dir / "archive").rglob("*.csv")] == ["collection.csv"]


def test_import_append_merges_the_same_movie(client):
    page = b"""<html><body><ul>
      <li><a href="/movies/Ben-Hur-4K-Blu-ray/400505/"><img src="https://img.example.test/1.jpg"></a>
          <a href="/movies/Ben-Hur-4K-Blu-ray/400505/">Ben-Hur 4K</a></li>
      <li><a href="/movies/Heat-Blu-ray/333333/">Heat</a> (1995)</li>
    </ul></body></html>"""
    barcodes = b"883929000011\n"  # The Dark Knight again, by barcode only
    status = upload(client, ("page.html", page), ("barcodes.csv", barcodes), mode="append").json()
    assert status["total"] == 5
    ben_hur = client.get("/movies/movies-400505").json()
    assert ben_hur["sources"] == ["collection.csv", "page.html"]
    assert ben_hur["cover_url"] == "https://img.example.test/1.jpg"
    assert client.get("/movies/upc-883929000011").json()["sources"] == ["barcodes.csv", "collection.csv"]
    assert client.get("/movies/movies-333333").json()["year"] == 1995


def test_rejected_imports_leave_the_collection_alone(client, data_dir):
    response = upload(client, ("book.xlsx", b"PK\x03\x04 a workbook"))
    assert response.status_code == 415 and "Excel" in response.json()["detail"]
    response = upload(client, ("ok.csv", b"Title\nAlien\n"), ("login.html", b"<html><body>Sign in</body></html>"))
    assert response.status_code == 422
    assert response.json()["detail"]["file"] == "login.html"
    assert client.get("/movies").json()["total"] == 4
    assert sorted(p.name for p in data_dir.iterdir()) == ["collection.csv"]


def test_uploaded_file_names_are_made_safe(client, data_dir):
    upload(client, ("../../x/evil name!.csv", b"Title\nAlien\n"), mode="append")
    assert (data_dir / "evil_name.csv").is_file()
    upload(client, ("C:\\Users\\me\\export", b"Title\nHeat\n"), mode="append")
    assert (data_dir / "export.csv").is_file()


def test_reload_reads_files_added_to_the_folder(client, data_dir):
    (data_dir / "more.csv").write_text("Title\nAlien\n", encoding="utf-8")
    assert client.get("/movies").json()["total"] == 4
    assert client.post("/import/reload").json()["total"] == 5
    assert client.get("/movies?q=alien").json()["total"] == 1


def test_unreadable_files_in_the_folder_are_reported(data_dir):
    (data_dir / "old.csv").write_bytes(b"PK\x03\x04 workbook saved as .csv")
    client = TestClient(create_app(data_dir=data_dir, api_key=""))
    sources = {s["file"]: s for s in client.get("/import/status").json()["sources"]}
    assert sources["old.csv"]["kind"] == "unsupported"
    assert client.get("/movies").json()["total"] == 4


def test_settings_from_environment(data_dir, monkeypatch):
    monkeypatch.setenv("BLURAY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BLURAY_API_KEY", "from-env")
    client = TestClient(create_app())
    assert client.get("/movies").status_code == 401
    assert client.get("/movies", headers={"X-API-Key": "from-env"}).json()["total"] == 4


def test_api_key(data_dir):
    client = TestClient(create_app(data_dir=data_dir, api_key="s3cret"))
    assert client.get("/movies").status_code == 401
    assert client.get("/movies", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/movies", headers={"X-API-Key": "s3cret"}).status_code == 200
    assert client.post("/import/reload").status_code == 401
    assert client.get("/health").status_code == 200


def test_hybrid_page_import_keeps_every_movie_and_sorts_by_rating(tmp_path):
    from tests.test_parsers import HYBRID_PAGE
    (tmp_path / "collection-hybrid.html").write_text(HYBRID_PAGE, encoding="utf-8")
    with TestClient(create_app(data_dir=tmp_path)) as client:
        body = client.get("/movies?sort=rating&order=desc").json()
        assert body["total"] == 3
        assert [m["title"] for m in body["items"]] == ["The Shining", "Fantastic Mr. Fox", "Lolita"]
        assert body["items"][0]["bluray_id"] == 414989


def test_bookmarklet_endpoint_accepts_the_exporter_page(tmp_path):
    from tests.test_parsers import EXPORTER_PAGE
    with TestClient(create_app(data_dir=tmp_path, api_key="")) as client:
        reply = client.post("/import/bluray-com?category=7", content=EXPORTER_PAGE.encode())
        assert reply.status_code == 200 and reply.json()["total"] == 2
        assert (tmp_path / reply.json()["file"]).read_text().startswith("Title, Studio")


def test_films_from_the_collection_page_are_merged_into_their_release(tmp_path):
    from tests.test_parsers import HYBRID_PAGE
    csv = (
        "Title, Studio, Country code, UPC, EAN, ASIN, Release date, Slipcover, Casing, Memorabilia, "
        "Blu-ray discs, DVD discs, Digital copy, Date added, Watched, Comment, Retailer, Price, Price comment\n"
        '"The Complete Kubrick 4K","Warner Bros.",US,715515337717,0715515337717,B0X,March 1 2022,0,'
        "Standard Blu-ray case,0,10,0,1,January 3 2026,0,,,,\n"
        '"Fantastic Mr. Fox","Criterion",US,715515225717,9781681435459,1681435454,April 2 2019,0,'
        "DigiPack,0,1,0,0,January 2 2026,0,,,,\n"
    )
    (tmp_path / "export.csv").write_text(csv, encoding="utf-8")
    (tmp_path / "page.html").write_text(HYBRID_PAGE, encoding="utf-8")  # Lolita + Shining (Kubrick), Mr. Fox
    with TestClient(create_app(data_dir=tmp_path, api_key="")) as client:
        body = client.get("/movies?sort=title").json()
        assert body["total"] == 2  # two releases, not three films
        kubrick, fox = body["items"]
        assert kubrick["title"] == "The Complete Kubrick" and kubrick["upc"] == "715515337717"
        assert [f["title"] for f in kubrick["films"]] == ["Lolita", "The Shining"]
        assert (kubrick["year"], kubrick["runtime_minutes"], kubrick["rating"]) == (1962, 296, 8.1)
        assert (fox["year"], fox["runtime_minutes"], fox["rating"]) == (2009, 87, 8.2)
        assert fox["poster_url"] and fox["studio"] == "Criterion"
