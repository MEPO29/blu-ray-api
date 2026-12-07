from datetime import date

import pytest

from bluray_collection.models import MediaFormat as F
from bluray_collection.normalize import (
    format_from_ref,
    format_from_text,
    gtin_key,
    normalize_upc,
    parse_asin,
    parse_count,
    parse_date,
    parse_flag,
    parse_price,
    parse_product_url,
    parse_runtime,
    sort_title,
    split_title,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Ben-Hur 4K Blu-ray (1959)", ("Ben-Hur", F.UHD_4K, 1959)),
        ("Verity Digital (4K Ultra HD)", ("Verity", F.DIGITAL, None)),
        ("Tron: Legacy 3D Blu-ray", ("Tron: Legacy", F.BLURAY_3D, None)),
        ("Some Film (Blu-ray + DVD)", ("Some Film", F.BLURAY, None)),
        ("Some Film - Blu-ray", ("Some Film", F.BLURAY, None)),
        ("Dune: Part Two 4K", ("Dune: Part Two", F.UHD_4K, None)),
        ("Alien (1979)", ("Alien", None, 1979)),
        ("1917 (2019)", ("1917", None, 2019)),
        ("Blade Runner 2049", ("Blade Runner 2049", None, None)),
        ("The Matrix (Collector's Edition)", ("The Matrix (Collector's Edition)", None, None)),
        ("Digital", ("Digital", None, None)),
        ("  Airplane!  ", ("Airplane!", None, None)),
    ],
)
def test_split_title(raw, expected):
    assert split_title(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4K Ultra HD + Blu-ray + Digital", F.UHD_4K),
        ("Blu-ray + DVD", F.BLURAY),
        ("Blu-ray 3D", F.BLURAY_3D),
        ("3D Blu-ray", F.BLURAY_3D),
        ("HD DVD", F.HD_DVD),
        ("DVD", F.DVD),
        ("UHD", F.UHD_4K),
        ("bd", F.BLURAY),
        ("Digital (4K Ultra HD)", F.DIGITAL),
        ("Digital 4K", F.DIGITAL),
        ("Movie", None),
        ("", None),
        (None, None),
    ],
)
def test_format_from_text(text, expected):
    assert format_from_text(text) == expected


@pytest.mark.parametrize(
    ("url", "key", "fmt"),
    [
        ("https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/", "movies-400505", F.UHD_4K),
        ("/movies/The-Dark-Knight-Blu-ray/2124/", "movies-2124", F.BLURAY),
        ("//www.blu-ray.com/movies/Us-4K-Blu-ray/238780/#Review", "movies-238780", F.UHD_4K),
        ("www.blu-ray.com/movies/Avatar-3D-Blu-ray/9/", "movies-9", F.BLURAY_3D),
        ("https://blu-ray.com/digital/Verity-Digital/79108", "digital-79108", F.DIGITAL),
    ],
)
def test_product_urls(url, key, fmt):
    ref = parse_product_url(url)
    assert ref is not None and ref.key == key
    assert ref.url.startswith("https://www.blu-ray.com/") and ref.url.endswith(f"/{ref.id}/")
    assert format_from_ref(ref) == fmt


@pytest.mark.parametrize(
    "url",
    [
        "https://www.blu-ray.com/movies/movies.php?studioid=1542",
        "https://forum.blu-ray.com/movies/Film-Blu-ray/1/",
        "https://example.com/movies/Film-Blu-ray/1/",
        "https://www.blu-ray.com/community/collection.php?u=1",
        "",
        None,
    ],
)
def test_other_urls_are_not_products(url):
    assert parse_product_url(url) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("883929000011", "883929000011"),
        ("0-43396-00000-2", "043396000002"),
        ("83929000011", "083929000011"),  # leading zero dropped by a spreadsheet
        ("5051892000001", "5051892000001"),
        ("8.83929E+11", None),
        ("12345", None),
        ("abc", None),
        ("", None),
    ],
)
def test_normalize_upc(value, expected):
    assert normalize_upc(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("212", 212), ("212 min", 212), ("3h 32m", 212), ("3:32", 212), ("1:58:00", 118), ("abc", None), ("0", None)],
)
def test_parse_runtime(value, expected):
    assert parse_runtime(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("March 1 2022", date(2022, 3, 1)),  # blu-ray.com's export
        ("November 24 2026", date(2026, 11, 24)),
        ("Mar 1, 2022", date(2022, 3, 1)),
        ("2022-03-01", date(2022, 3, 1)),
        ("1 March 2022", date(2022, 3, 1)),
        ("03/01/2022", None),  # month or day first? Not guessed.
        ("soon", None),
    ],
)
def test_parse_date(value, expected):
    assert parse_date(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("24.99", 24.99), ("$24.99", 24.99), ("24,99 €", 24.99), ("1,299.00", 1299.0), ("1.299,50", 1299.5),
     ("1,299", 1299.0), ("free", None), ("", None)],
)
def test_parse_price(value, expected):
    assert parse_price(value) == expected


def test_flags_counts_asins_and_barcode_keys():
    assert [parse_flag(v) for v in ("1", "0", "yes", "No", "-1", "")] == [True, False, True, False, None, None]
    assert [parse_count(v) for v in ("10", "0", "-1", "two")] == [10, 0, None, None]
    assert [parse_asin(v) for v in ("B09Q6F7LC8", "1681435454", "b09q6f7lc8", "B09")] == [
        "B09Q6F7LC8", "1681435454", "B09Q6F7LC8", None,
    ]
    assert gtin_key("883929790036") == gtin_key("0883929790036")


def test_sort_title_ignores_articles_case_and_accents():
    assert sort_title("The Matrix") == "matrix"
    assert sort_title("A Quiet Place") == "quiet place"
    assert sort_title("Amélie") == "amelie"
