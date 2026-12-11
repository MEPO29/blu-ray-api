"""Response models for the API."""

from __future__ import annotations

from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, Field


class MediaFormat(str, Enum):
    UHD_4K = "4K Ultra HD"
    BLURAY_3D = "Blu-ray 3D"
    BLURAY = "Blu-ray"
    HD_DVD = "HD DVD"
    DVD = "DVD"
    DIGITAL = "Digital"


class Film(BaseModel):
    """One film inside a release, from your collection page (a box set holds several)."""

    title: str
    year: int | None = None
    runtime_minutes: int | None = None
    rating: float | None = Field(None, description="blu-ray.com's rating of the film, 0-10.")
    poster_url: str | None = None
    movie_url: str | None = Field(None, description="The film's page on blu-ray.com.")


class Movie(BaseModel):
    id: str = Field(
        description=(
            "Stable id in this API: '<section>-<blu-ray.com id>' (e.g. 'movies-400505') when the "
            "blu-ray.com product is known, otherwise 'upc-<code>' or 'ean-<code>', otherwise 't-<hash>'."
        )
    )
    title: str | None = Field(None, description="Without the format blu-ray.com appends, e.g. ' 4K'.")
    format: MediaFormat | None = None
    year: int | None = Field(None, description="The film's year. blu-ray.com's CSV export doesn't include it.")
    studio: str | None = None
    country: str | None = Field(None, description="Country code of the release, e.g. 'US'.")
    release_date: date | None = Field(None, description="When this release came out (not the film).")
    added_date: date | None = Field(None, description="When you added it to your collection.")
    upc: str | None = Field(None, description="Barcode, digits only.")
    ean: str | None = Field(None, description="Barcode, digits only (sometimes an ISBN).")
    asin: str | None = Field(None, description="Amazon product id.")
    casing: str | None = Field(None, description="Packaging, e.g. 'Standard Blu-ray case', 'SteelBook'.")
    slipcover: bool | None = None
    memorabilia: bool | None = None
    digital_copy: bool | None = None
    bluray_discs: int | None = Field(None, description="Blu-ray discs, 4K discs included.")
    dvd_discs: int | None = None
    watched: bool | None = None
    retailer: str | None = None
    price: float | None = Field(None, description="As you entered it; the currency is not known.")
    price_comment: str | None = None
    comment: str | None = None
    runtime_minutes: int | None = None
    bluray_id: int | None = Field(None, description="The product's id on blu-ray.com.")
    url: str | None = Field(None, description="The product's page on blu-ray.com.")
    cover_url: str | None = Field(None, description="Cover of the release you own.")
    rating: float | None = Field(
        None, description="blu-ray.com's rating of the film, 0-10 (collection page only)."
    )
    poster_url: str | None = Field(None, description="The film's poster (collection page only).")
    movie_url: str | None = Field(None, description="The film's page on blu-ray.com (collection page only).")
    films: list[Film] = Field(
        default_factory=list,
        description=(
            "The films on this release, when your collection page is imported too. For a release "
            "with several, `year` is the earliest film's, `runtime_minutes` the total and `rating` "
            "the average."
        ),
    )
    extra: dict[str, str] = Field(
        default_factory=dict,
        description="Columns from your export that this API does not interpret, verbatim.",
    )
    sources: list[str] = Field(
        default_factory=list, description="The export files this movie was read from."
    )


class MovieList(BaseModel):
    total: int = Field(description="Number of movies matching the filters.")
    limit: int
    offset: int
    items: list[Movie]


class SourceReport(BaseModel):
    file: str
    kind: str = Field(
        description="How the file was read: csv, html-hybrid, html-links, html-table, local (movies added on this computer) or unsupported."
    )
    items: int = Field(description="Movies read from this file, before merging duplicates.")
    columns: dict[str, str | None] = Field(
        default_factory=dict,
        description="For tables: each column and the field it was read into (null = kept in `extra`).",
    )
    warnings: list[str] = Field(default_factory=list)


class CollectionStatus(BaseModel):
    loaded_at: datetime | None = None
    total: int
    sources: list[SourceReport]


class Stats(BaseModel):
    total: int
    by_format: dict[str, int]
    by_studio: dict[str, int]
    by_casing: dict[str, int]
    by_decade: dict[str, int] = Field(description="By the film's year, where known.")
    discs: dict[str, int] = Field(description="Total Blu-ray (4K included) and DVD discs.")
    watched: int
    without_title: int = Field(description="Movies with no title, e.g. from a barcode-only file.")
    total_runtime_minutes: int = Field(description="Sum over the movies whose runtime is known.")
