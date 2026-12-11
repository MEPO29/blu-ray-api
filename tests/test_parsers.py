"""Parsing tests. Apart from the blu-ray.com export sample in conftest.py, the inputs are made
up to mirror the site's URL patterns."""

from datetime import date

import pytest

from bluray_collection.models import MediaFormat as F
from bluray_collection.parsers import HEADER_SYNONYMS, PARSERS, UnsupportedFileError, parse_export


def titles(result):
    return [item.title for item in result.items]


# --- blu-ray.com's CSV export -------------------------------------------------------------


def test_bluray_com_export(bluray_com_export):
    result = parse_export(bluray_com_export.encode())

    assert result.kind == "csv"
    assert result.warnings == []
    assert result.columns == {
        "Title": "title", "Studio": "studio", "Country code": "country", "UPC": "upc", "EAN": "ean",
        "ASIN": "asin", "Release date": "release_date", "Slipcover": "slipcover", "Casing": "casing",
        "Memorabilia": "memorabilia", "Blu-ray discs": "bluray_discs", "DVD discs": "dvd_discs",
        "Digital copy": "digital_copy", "Date added": "added_date", "Watched": "watched",
        "Comment": "comment", "Retailer": "retailer", "Price": "price", "Price comment": "price_comment",
    }
    bond, nolan, fox, hunger_games, paris_texas, wall_e = result.items

    assert bond.title == "007: The Daniel Craig 5-Film Collection"
    assert (bond.format, bond.studio, bond.country) == (F.UHD_4K, "Warner Bros.", "US")
    assert (bond.upc, bond.ean, bond.asin) == ("883929790036", "0883929790036", "B09Q6F7LC8")
    assert (bond.release_date, bond.added_date) == (date(2022, 3, 1), date(2026, 1, 3))
    assert (bond.casing, bond.slipcover, bond.memorabilia, bond.digital_copy) == (
        "Standard Blu-ray case", False, False, True,
    )
    assert (bond.bluray_discs, bond.dvd_discs, bond.watched, bond.extra) == (10, 0, False, {})

    # -1 means "not set".
    assert (nolan.slipcover, nolan.memorabilia, nolan.digital_copy) == (None, None, None)
    assert wall_e.watched is None and wall_e.title == "WALL•E"
    # No " 4K" in the title: a Blu-ray, going by its disc count. Its EAN is an ISBN.
    assert (fox.title, fox.format, fox.ean, fox.asin) == ("Fantastic Mr. Fox", F.BLURAY, "9781681435459", "1681435454")
    assert (hunger_games.upc, hunger_games.casing) == ("031398341031", "SteelBook")
    assert paris_texas.title == "Paris, Texas"
    assert (paris_texas.watched, paris_texas.comment, paris_texas.retailer) == (True, "Great transfer", "Barnes & Noble")
    assert (paris_texas.price, paris_texas.price_comment) == (24.99, "50% off sale")


def test_disc_counts_give_the_format_when_the_title_does_not():
    header = "Title,Blu-ray discs,DVD discs,Digital copy\n"
    result = parse_export((header + "A,1,1,0\nB,0,1,0\nC,0,0,1\nD,-1,-1,1\n").encode())
    assert [item.format for item in result.items] == [F.BLURAY, F.DVD, F.DIGITAL, None]


def test_every_field_has_a_parser():
    assert HEADER_SYNONYMS.keys() == PARSERS.keys()


# --- other CSV and delimited text ---------------------------------------------------------


def test_csv_with_header_reads_known_columns_and_keeps_the_rest():
    data = (
        "Title,Format,Year,UPC,URL,Shelf\n"
        "Ben-Hur,4K Blu-ray,1959,,https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/,A3\n"
        '"Crouching Tiger, Hidden Dragon",Blu-ray,2000,0-43396-00000-2,,\n'
    ).encode()
    result = parse_export(data)

    assert result.kind == "csv"
    assert result.columns == {
        "Title": "title", "Format": "format", "Year": "year", "UPC": "upc", "URL": "url", "Shelf": None,
    }
    ben_hur, tiger = result.items
    assert (ben_hur.title, ben_hur.format, ben_hur.year) == ("Ben-Hur", F.UHD_4K, 1959)
    assert ben_hur.ref.key == "movies-400505"
    assert ben_hur.extra == {"Shelf": "A3"}
    assert (tiger.title, tiger.upc, tiger.ref) == ("Crouching Tiger, Hidden Dragon", "043396000002", None)
    assert result.warnings == []


def test_barcode_only_export_without_header():
    result = parse_export(b"883929000011\n883929000028\r\n\n083929000035\n")
    assert [item.upc for item in result.items] == ["883929000011", "883929000028", "083929000035"]
    assert titles(result) == [None, None, None]
    assert any("No title column" in w for w in result.warnings)


def test_barcode_only_export_with_header():
    result = parse_export(b"UPC\n883929000011\n")
    assert result.columns == {"UPC": "upc"}
    assert result.items[0].upc == "883929000011"


def test_plain_list_of_titles_with_commas_in_some():
    result = parse_export(b'Alien\nCrouching Tiger, Hidden Dragon\nHeat\n"Lock, Stock and Two Smoking Barrels"\n')
    assert titles(result) == ["Alien", "Crouching Tiger, Hidden Dragon", "Heat", "Lock, Stock and Two Smoking Barrels"]


def test_tab_separated_text_pasted_from_a_web_page():
    result = parse_export("Title\tYear\tRuntime (min)\nAmélie\t2001\t122\n".encode())
    item = result.items[0]
    assert (item.title, item.year, item.runtime_minutes) == ("Amélie", 2001, 122)


def test_semicolons_byte_order_mark_and_windows_encoding():
    assert titles(parse_export("﻿Title;Year\nAmélie;2001\n".encode("utf-8"))) == ["Amélie"]
    assert titles(parse_export("Title;Year\nAmélie;2001\n".encode("cp1252"))) == ["Amélie"]
    assert titles(parse_export("Title,Year\nAmélie,2001\n".encode("utf-16"))) == ["Amélie"]


def test_old_mac_line_endings():
    assert titles(parse_export(b"Title,Year\rAlien,1979\rHeat,1995\r")) == ["Alien", "Heat"]


def test_excel_separator_hint():
    result = parse_export(b"sep=;\nTitle;Year\nAlien;1979\n")
    assert (result.items[0].title, result.items[0].year) == ("Alien", 1979)


def test_titles_carrying_their_format_are_split():
    result = parse_export(b"Title\nBen-Hur 4K Blu-ray (1959)\n")
    item = result.items[0]
    assert (item.title, item.format, item.year) == ("Ben-Hur", F.UHD_4K, 1959)


def test_values_that_cannot_be_read_stay_visible():
    result = parse_export(b"Title,UPC,Year\nAlien,8.83929E+11,unknown\n")
    item = result.items[0]
    assert item.upc is None and item.year is None
    assert item.extra == {"UPC": "8.83929E+11", "Year": "unknown"}
    assert any("8.83929E+11" in w for w in result.warnings)


def test_rows_without_anything_usable_are_skipped():
    result = parse_export(b"Title,Notes\n,just a note\nAlien,\n")
    assert titles(result) == ["Alien"]
    assert any("Skipped 1 row" in w for w in result.warnings)


def test_repeated_header_names_are_kept_apart():
    result = parse_export(b"Title,Shelf,Shelf\nAlien,a,b\n")
    assert result.items[0].extra == {"Shelf": "a", "Shelf (2)": "b"}


def test_workbooks_binaries_and_block_pages_are_rejected():
    with pytest.raises(UnsupportedFileError, match="Excel"):
        parse_export(b"PK\x03\x04 rest of a zip file")
    with pytest.raises(UnsupportedFileError, match="binary"):
        parse_export(b"\x00\x01\x02 not text")
    with pytest.raises(UnsupportedFileError, match="error42"):
        parse_export(b"error42")


# --- saved web pages ----------------------------------------------------------------------

COLLECTION_PAGE = """<!DOCTYPE html>
<html><head><title>My collection</title><script>var x = "<a href='/movies/X-Blu-ray/9/'>";</script></head>
<body>
<div id="header"><a href="/movies/Oppenheimer-4K-Blu-ray/111111/">Oppenheimer 4K</a></div>
<table class="layout"><tr>
<td class="content">
  <table class="collection">
    <tr class="odd">
      <td><a href="https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/"><img
            src="https://images.example.test/400505_front.jpg" alt="Ben-Hur"></a></td>
      <td><a href="https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/">Ben-Hur 4K</a>
          <a href="https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/#Review">Review</a></td>
      <td>1959</td><td>212 min</td>
    </tr>
    <tr class="even">
      <td><a href="/movies/Us-4K-Blu-ray/238780/"><img src="//images.example.test/238780_front.jpg"></a></td>
      <td><a href="/movies/Us-4K-Blu-ray/238780/">Us 4K</a></td>
      <td>2019</td><td>116 min</td>
    </tr>
    <tr class="odd">
      <td></td><td><a href="/digital/Verity-Digital/79108/">Verity</a></td><td></td><td></td>
    </tr>
    <tr class="even">
      <td></td><td><a href="/movies/Alien-Blu-ray/12345/">Alien (1979)</a></td><td></td><td>117 min</td>
    </tr>
  </table>
</td>
<td class="rightcol">
  <div class="sidebar"><a href="/movies/Barbie-4K-Blu-ray/222222/">Barbie 4K</a></div>
  <div class="box"><p>Friends also own</p><ul>
    <li><a href="/movies/Heat-Blu-ray/333333/">Heat</a></li>
    <li><a href="/movies/Jaws-Blu-ray/444444/">Jaws</a></li>
  </ul></div>
</td>
</tr></table>
</body></html>
"""


def test_collection_page_reads_the_main_list_only():
    result = parse_export(COLLECTION_PAGE.encode())
    assert result.kind == "html-links"
    assert titles(result) == ["Ben-Hur", "Us", "Verity", "Alien"]

    ben_hur, us, verity, alien = result.items
    assert (ben_hur.format, ben_hur.year, ben_hur.runtime_minutes) == (F.UHD_4K, 1959, 212)
    assert ben_hur.ref.url == "https://www.blu-ray.com/movies/Ben-Hur-4K-Blu-ray/400505/"
    assert ben_hur.cover_url == "https://images.example.test/400505_front.jpg"
    assert us.cover_url == "https://images.example.test/238780_front.jpg"
    assert (verity.format, verity.year, verity.cover_url) == (F.DIGITAL, None, None)
    assert (alien.format, alien.year, alien.runtime_minutes) == (F.BLURAY, 1979, 117)

    chrome, others = result.warnings
    assert "Ignored 2 movie link(s)" in chrome and "Oppenheimer" in chrome and "Barbie" in chrome
    assert "ignored 2 other movie link(s)" in others and "Heat" in others


def test_comments_are_not_read_as_years():
    page = b"""<html><body><ul>
      <li><a href="/movies/Heat-Blu-ray/333333/">Heat</a><!-- 2019 --></li>
      <li><a href="/movies/Jaws-Blu-ray/444444/">Jaws</a> <span>1975</span></li>
    </ul></body></html>"""
    assert [item.year for item in parse_export(page).items] == [None, 1975]


def test_page_with_a_table_and_no_links():
    page = b"""<html><body><h1>Collection</h1><table>
      <tr><td colspan="5">My collection: 3 movies</td></tr>
      <tr><td><img src="flag-us.png"></td><td>NEW</td><td>Ben-Hur</td><td>1959</td><td>212 min</td></tr>
      <tr><td><img src="flag-us.png"></td><td></td><td>The Dark Knight</td><td>2008</td><td>152 min</td></tr>
      <tr><td><img src="flag-fr.png"></td><td></td><td>Am\xc3\xa9lie</td><td>2001</td><td>122 min</td></tr>
    </table></body></html>"""
    result = parse_export(page)
    assert result.kind == "html-table"
    assert titles(result) == ["Ben-Hur", "The Dark Knight", "Amélie"]
    assert [item.year for item in result.items] == [1959, 2008, 2001]
    assert [item.runtime_minutes for item in result.items] == [212, 152, 122]
    assert result.items[0].extra == {"column 2": "NEW"}


def test_page_with_a_header_row():
    page = b"""<html><body><table>
      <tr><th>Title</th><th>Format</th><th>UPC</th></tr>
      <tr><td>Alien</td><td>Blu-ray</td><td>883929000011</td></tr>
    </table></body></html>"""
    item = parse_export(page).items[0]
    assert (item.title, item.format, item.upc) == ("Alien", F.BLURAY, "883929000011")


def test_page_without_a_collection():
    result = parse_export(b"<html><body><p>Please sign in.</p></body></html>")
    assert result.items == []
    assert any("signed in" in w for w in result.warnings)


# --- the collection's "hybrid" view: one row per movie, box sets share one release ---------

def _hybrid_row(title, path, year, minutes, edition, rating):
    return (
        f'<tr><td><div class="figure"><a href="https://www.blu-ray.com/{path}/">'
        f'<img src="https://images.static-bluray.com/products/20/1_1_small.jpg"></a></div></td>'
        f'<td><table><tr><td><a class="noline" href="https://www.blu-ray.com/{path}/"><h3>{title}</h3></a>'
        f'</td></tr></table><small>{year} | {minutes} min</small></td>'
        f'<td><a href="https://www.blu-ray.com/movies/{edition}/"><img src="//images.static-bluray.com/movies/covers/9_small.jpg">'
        f'</a></td><td><table><tr><td><div class="product_rating"><div class="average_rating"></div></div></td>'
        f'<td>{rating}</td></tr></table></td></tr>'
    )


HYBRID_PAGE = (
    "<html><body><table>"
    + _hybrid_row("Lolita", "Lolita/22062", 1962, 152, "The-Complete-Kubrick-4K-Blu-ray/414989", "7.4")
    + _hybrid_row("The Shining", "The-Shining/18398", 1980, 144, "The-Complete-Kubrick-4K-Blu-ray/414989", "8.8")
    + _hybrid_row("Fantastic Mr. Fox", "Fantastic-Mr-Fox/20870", 2009, 87, "Fantastic-Mr-Fox-Blu-ray/239073", "8.2")
    + "</table></body></html>"
)


def test_hybrid_page_has_one_movie_per_row_even_when_a_box_set_is_shared():
    result = parse_export(HYBRID_PAGE.encode())
    assert result.kind == "html-hybrid"
    assert [i.title for i in result.items] == ["Lolita", "The Shining", "Fantastic Mr. Fox"]
    lolita = result.items[0]
    assert (lolita.year, lolita.runtime_minutes, lolita.rating) == (1962, 152, 7.4)
    assert lolita.format is F.UHD_4K and result.items[2].format is F.BLURAY
    assert lolita.movie_url == "https://www.blu-ray.com/Lolita/22062/"
    assert lolita.cover_url == "https://images.static-bluray.com/movies/covers/9_small.jpg"
    assert lolita.edition_ref.id == 414989 and lolita.ref is None  # so the two Kubrick rows stay apart


# --- blu-ray.com's "CSV exporter" prints the CSV inside a web page -----------------------

EXPORTER_PAGE = (
    "<!DOCTYPE html><html><body><h2>Very simple CSV exporter</h2><br>\n"
    "Successfully exported a comma separated CSV list of 2. 0 couldn't be exported.<br><br>\n"
    "<b>Title, Studio, Country code, UPC, EAN, ASIN, Release date, Slipcover, Casing, Memorabilia, "
    "Blu-ray discs, DVD discs, Digital copy, Date added, Watched, Comment, Retailer, Price, Price comment</b><br>"
    '"Amadeus 4K","Warner Bros.",US,883929794430,0883929794430,B0DQQG27VR,February 25 2025,1,'
    "Standard Blu-ray case,0,1,0,1,November 24 2026,0,,,,<br>\n"
    '"Paris, Texas 4K","Criterion",US,715515306010,0715515306010,B0DH8MLQHK,December 3 2024,0,'
    "DigiPack,0,2,0,0,January 5 2026,1,Great transfer,Barnes &amp; Noble,$24.99,50% off<br>\n"
    '<div style="height: 20px"></div><table><tr><td>menu</td></tr></table></body></html>'
)


def test_csv_printed_inside_the_exporter_page():
    from bluray_collection.parsers import extract_exporter_csv, is_bluray_com_export

    csv_bytes = extract_exporter_csv(EXPORTER_PAGE.encode())
    assert is_bluray_com_export(csv_bytes)
    result = parse_export(EXPORTER_PAGE.encode())
    assert [(i.title, i.format) for i in result.items] == [("Amadeus", F.UHD_4K), ("Paris, Texas", F.UHD_4K)]
    assert result.items[1].retailer == "Barnes & Noble" and result.items[1].upc == "715515306010"
    assert extract_exporter_csv(b"<html><body>not an export</body></html>") is None
