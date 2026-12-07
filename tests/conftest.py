import pytest

# blu-ray.com's CSV export format: its exact header line, and rows of real releases. The
# personal columns (date added, watched, comment, retailer, price) are made up.
BLURAY_COM_EXPORT = (
    "Title, Studio, Country code, UPC, EAN, ASIN, Release date, Slipcover, Casing, Memorabilia, "
    "Blu-ray discs, DVD discs, Digital copy, Date added, Watched, Comment, Retailer, Price, Price comment\n"
    '"007: The Daniel Craig 5-Film Collection 4K","Warner Bros.",US,883929790036,0883929790036,'
    "B09Q6F7LC8,March 1 2022,0,Standard Blu-ray case,0,10,0,1,January 3 2026,0,,,,\n"
    '"Christopher Nolan Collection 4K","Warner Bros.",US,883929594399,0883929594399,'
    "B077MYFX8K,December 19 2017,-1,Standard Blu-ray case,-1,21,0,-1,January 1 2026,0,,,,\n"
    '"Fantastic Mr. Fox","Criterion",US,715515225717,9781681435459,'
    "1681435454,April 2 2019,0,DigiPack,0,1,0,0,January 2 2026,0,,,,\n"
    '"The Hunger Games: Complete 4-Film Collection 4K","Lionsgate Films",US,031398341031,0031398341031,'
    "B0CN1JKSQ1,November 7 2023,1,SteelBook,0,8,0,1,January 4 2026,0,,,,\n"
    '"Paris, Texas 4K","Criterion",US,715515306010,0715515306010,'
    'B0DH8MLQHK,December 3 2024,0,Standard Blu-ray case,0,2,0,0,January 5 2026,1,Great transfer,'
    'Barnes & Noble,"$24.99",50% off sale\n'
    '"WALL•E 4K","Criterion",US,715515279413,0715515279413,'
    "B0BDMTDSHK,November 22 2022,0,DigiPack,0,3,0,0,January 6 2026,-1,,,,\n"
)


@pytest.fixture
def bluray_com_export() -> str:
    return BLURAY_COM_EXPORT
