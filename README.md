# blu-ray.com Collection API

A small REST API for your blu-ray.com movie collection: list, search, filter and count your
movies as JSON.

blu-ray.com has no public API. Its `robots.txt` asks automated clients to stay off collection
pages, and it answers scripted requests with a block page ("error42"). So this API does not log
in or scrape. It reads the CSV export that **you** download from the site in your browser, and
serves that.

## Quick start

```bash
cd bluray-collection-api
python3 -m venv .venv && . .venv/bin/activate
pip install -e .

mkdir -p data && cp examples/sample-collection.csv data/   # a sample; use your own export
bluray-collection-api                                      # http://127.0.0.1:8000
```

Open <http://127.0.0.1:8000/docs> for interactive documentation, or:

```bash
curl 'http://127.0.0.1:8000/movies?sort=added_date&order=desc&limit=5'   # recently added
```

## Getting your collection out of blu-ray.com

Sign in to blu-ray.com in your browser, open your collection, and export it as CSV. The export
link looks like this:

```
https://www.blu-ray.com/community/collection.php?u=<your user id>&categoryid=<category>&action=exportcsv
```

Each export covers one category of your collection (the `categoryid`). Export every category
you want and import the files together. A release that shows up in two exports is counted once.

Don't open the CSV in a spreadsheet app and re-save it before importing: spreadsheets turn
barcodes into numbers like `8.83929E+11` and drop leading zeros.

If the export link doesn't download anything for you, use the collection page itself. The
"hybrid" view (`collection.php?u=<your id>&action=hybrid`) lists one row per *movie* with its
year, runtime, poster, the cover of the release you own and a rating. Save it with *Save Page As…
→ Webpage, HTML only* (the list is paged at 40, so save each page) and import the files. Each
row stays its own movie, even when several movies share one box set, and gets `rating`,
`poster_url` and `movie_url`. `url`/`bluray_id` point to the release you own.

**Use it together with the CSV.** Keep the CSV export and the saved hybrid pages in the data
folder: each film is put on the release it came in (matched by the release's name), so your
releases keep their barcodes, studio and casing and gain `year`, `runtime_minutes`, `rating` and a
`films` list. A release with several films (a box set) gets the earliest year, the total runtime
and the average rating, and each film is listed under `films`. Films whose release isn't in your
CSV stay movies of their own (`/import/status` says so).

Other than that, a collection page saved from your browser (*Save Page As… → Webpage,
HTML only*) can be imported too. Don't import both for the same movies, though. The CSV carries
no blu-ray.com product ids and a saved page carries no barcodes, so nothing would match them up
and each movie would appear twice.

## Importing

Either put the files in the data folder (`./data` by default) and restart the server or call
`POST /import/reload`, or upload them:

```bash
# These files become your collection; files already there move to data/archive/<time>/.
curl -F "files=@collection.csv" http://127.0.0.1:8000/import

# Several files at once, e.g. one export per category.
curl -F "files=@blu-ray.csv" -F "files=@dvd.csv" http://127.0.0.1:8000/import

# Add to what is already loaded instead of replacing it.
curl -F "files=@more.csv" "http://127.0.0.1:8000/import?mode=append"
```

An upload that can't be read is rejected (415 for Excel workbooks, 422 when no movies are found)
and the current collection is left untouched.

`GET /import/status` lists each file, how each column was read, and any warnings.

## Bringing a fresh export in with less clicking

blu-ray.com doesn't let scripts download the export (see [Limitations](#limitations)), so the
download always happens in your own signed-in browser. Two helpers take care of the rest.
Neither one contacts blu-ray.com on its own.

### Watch your Downloads folder

```bash
bluray-collection-api --watch-dir ~/Downloads
```

Download the export from blu-ray.com as usual. Within a few seconds the server imports it:

- **Which files.** Only `.csv` files that start with blu-ray.com's export header, and only once
  they have finished downloading. Other files are ignored, and nothing in the folder is moved or
  deleted.
- **Only new downloads.** A file is new if it was saved after the last one imported, so exports
  already sitting in the folder are not imported again. The first time, "new" means newer than
  the files in your data folder. The last import time is kept in `data/.watch-state.json`.
- **Replace or add.** A new export replaces the earlier export of the same list. Two files are
  treated as the same list when at least half of the movies match. Otherwise it is added as a
  new file, so exporting each category in turn builds up the whole collection. Replaced files
  move to `data/archive/<time>/`.

### One-click bookmarklet

1. With the server running, open <http://127.0.0.1:8000/bookmarklet> (add `?key=<your key>` if
   you set `BLURAY_API_KEY`) and drag the button to your bookmarks bar.
2. Open your collection on blu-ray.com, signed in, with the category you want showing.
3. Click the bookmark.

It finds your category from the page's own *Export* link, requests the CSV export in that tab,
and sends it to `POST /import/bluray-com?category=<id>`. That endpoint follows the same
replace-or-add rule as the watcher. An alert then shows the new total, or the error.

Caveats:

- **The site shows the CSV, it doesn't download it.** blu-ray.com's "Export as CSV" link opens a
  page that prints the CSV as text, so nothing lands in your Downloads folder. The API reads the CSV
  out of that page. Saving it as HTML only from the browser works too.
- **Checked against the live site** for the page and the extraction; the final step (the browser
  calling your local server) needs the local-network permission below.
- **Browser prompts.** Chrome and Edge may ask whether blu-ray.com may connect to devices on
  your local network. Allow it, or the import fails with "Could not reach your collection API".
- **Possible blocking.** If blu-ray.com sets a strict Content Security Policy, the browser
  blocks the call to your server; again, use the folder watcher.
- **CORS is limited.** The server accepts cross-site calls only from `https://www.blu-ray.com`
  and `https://blu-ray.com`, and only to `POST` imports.
- **Your API key goes into the bookmark.** If you set one, keep the bookmark to yourself.

## Endpoints

| Method | Path             | What it does                                                   |
|--------|------------------|----------------------------------------------------------------|
| GET    | `/movies`        | List movies: search, filter, sort, paginate                    |
| GET    | `/movies/{id}`   | One movie                                                      |
| GET    | `/stats`         | Counts by format, studio, packaging and decade; disc totals    |
| GET    | `/import/status` | Files read, column mapping, warnings                           |
| POST   | `/import`        | Upload export files (`mode=replace`, the default, or `append`) |
| POST   | `/import/reload` | Re-read the data folder                                        |
| POST   | `/import/bluray-com?category=<id>` | Raw CSV export in the body (used by the bookmarklet); replaces the same list or adds a new one |
| GET    | `/bookmarklet`   | Page to install the bookmarklet from (`?key=` when a key is set) |
| GET    | `/health`        | Liveness check (never needs the API key)                       |

`GET /movies` query parameters:

| Parameter              | Meaning                                                                                       |
|------------------------|-----------------------------------------------------------------------------------------------|
| `q`                    | Text in the title, ignoring case, accents and punctuation (`wall-e` finds *WALL•E*); or a UPC, EAN or ASIN |
| `format`               | `4k`, `blu-ray`, `3d`, `hd-dvd`, `dvd`, `digital`; repeat it or separate with commas          |
| `studio`               | Text in the studio, e.g. `criterion`                                                          |
| `casing`               | Text in the packaging, e.g. `steelbook` or `digipack`                                          |
| `watched`              | `true` or `false` (movies marked neither way match neither)                                   |
| `year`, `year_from`, `year_to` | The film's year, where known (the CSV export doesn't include it)                      |
| `sort`                 | `title` (default, ignores a leading "The/A/An"), `added_date`, `release_date`, `studio`, `format`, `year`, `runtime`, `rating` |
| `order`                | `asc` (default) or `desc`; movies missing the sort value always come last                      |
| `limit`, `offset`      | Paging: `limit` is 1–1000 (default 100)                                                        |

```bash
curl 'http://127.0.0.1:8000/movies?studio=criterion&format=4k'
curl 'http://127.0.0.1:8000/movies?casing=steelbook'
curl 'http://127.0.0.1:8000/movies?q=0715515306010'
curl 'http://127.0.0.1:8000/stats'
```

The response is `{"total": …, "limit": …, "offset": …, "items": [movie, …]}`, where `total`
counts every match. A movie looks like this (from `examples/sample-collection.csv`):

```json
{
  "id": "upc-715515306010",
  "title": "Paris, Texas",
  "format": "4K Ultra HD",
  "year": null,
  "studio": "Criterion",
  "country": "US",
  "release_date": "2024-12-03",
  "added_date": "2026-01-05",
  "upc": "715515306010",
  "ean": "0715515306010",
  "asin": "B0DH8MLQHK",
  "casing": "Standard Blu-ray case",
  "slipcover": false,
  "memorabilia": false,
  "digital_copy": false,
  "bluray_discs": 2,
  "dvd_discs": 0,
  "watched": true,
  "retailer": "Barnes & Noble",
  "price": 24.99,
  "price_comment": "50% off sale",
  "comment": "Great transfer",
  "runtime_minutes": null,
  "bluray_id": null,
  "url": null,
  "cover_url": null,
  "extra": {},
  "sources": ["sample-collection.csv"]
}
```

`id` is stable across reloads: `upc-<barcode>` for CSV imports. Imports without barcodes get
`<section>-<blu-ray.com id>` (saved pages) or a hash of title, year and format.

## What the export's columns become

| Export column                                   | JSON field(s)                                      | Notes                                                                 |
|-------------------------------------------------|----------------------------------------------------|-----------------------------------------------------------------------|
| Title                                           | `title`, `format`                                  | A trailing ` 4K` or ` 3D` is removed from the title and sets `format` |
| Studio, Country code, Casing                    | `studio`, `country`, `casing`                      |                                                                       |
| UPC, EAN, ASIN                                  | `upc`, `ean`, `asin`                               | Digits kept as text, leading zeros included. Search matches a UPC in either form |
| Release date, Date added                        | `release_date`, `added_date`                       | ISO dates; the release date is the disc's, not the film's             |
| Slipcover, Memorabilia, Digital copy, Watched   | `slipcover`, `memorabilia`, `digital_copy`, `watched` | `true`/`false`; the export's `-1` ("not set") becomes `null`       |
| Blu-ray discs, DVD discs                        | `bluray_discs`, `dvd_discs`                        | Blu-ray counts include 4K discs. When the title has no ` 4K`/` 3D`, these decide `format` (Blu-ray, else DVD) |
| Comment, Retailer, Price, Price comment         | `comment`, `retailer`, `price`, `price_comment`    | `price` is a number; the currency isn't recorded                      |

The export has no film year, runtime, blu-ray.com link or cover, so `year`, `runtime_minutes`,
`bluray_id`, `url` and `cover_url` stay `null` for CSV imports. Any column the API doesn't know
ends up in `extra`, verbatim and under its own name.

## Using it from an AI agent (MCP)

`bluray-collection-mcp` serves the same collection to AI agents (Claude Code, Claude Desktop or
any other MCP client) over stdio. It reads the same data folder as the REST API, and the REST API
doesn't need to be running.

```bash
pip install -e ".[mcp]"
claude mcp add bluray-collection -- "$PWD/.venv/bin/bluray-collection-mcp" --data-dir "$PWD/data"
```

For Claude Desktop, add it under `mcpServers` in `claude_desktop_config.json`, with absolute
paths:

```json
{
  "mcpServers": {
    "bluray-collection": {
      "command": "/path/to/bluray-collection-api/.venv/bin/bluray-collection-mcp",
      "args": ["--data-dir", "/path/to/bluray-collection-api/data"]
    }
  }
}
```

| Tool                    | What it does                                                                 |
|-------------------------|------------------------------------------------------------------------------|
| `search_collection`     | Same filters and sorting as `GET /movies`; returns a short summary per movie |
| `get_movie`             | Everything known about one movie                                             |
| `collection_stats`      | Same as `GET /stats`                                                         |
| `reload_collection`     | Re-read the data folder after a fresh export                                 |
| `add_to_collection`     | Record a new purchase locally (see below)                                    |
| `list_local_additions`, `update_local_addition`, `remove_local_addition` | The locally added movies: list, correct (only the fields given change; `clear` empties fields) or remove |
| `add_to_wishlist`, `list_wishlist`, `remove_from_wishlist` | A wishlist, with what you already own matched by barcode or ASIN |

**Additions stay on this computer.** blu-ray.com can't be written to, so `add_to_collection`
saves the movie in `data/local/additions.json`. From then on it's part of your collection here
(in the MCP tools and in `/movies`, with `"local additions"` in `sources`) until you remove it.
Add it on blu-ray.com yourself to keep your account in step. Once a fresh export has it under
the same barcode, the two merge into one movie, and `list_local_additions` shows
`also_in_export: true` so you know the local entry can go. An addition without a barcode can't be
matched up, so it would show twice.

Adding refuses a barcode or ASIN you already own (unless `allow_same_barcode` is set), and lists
owned titles that look similar. Owning a film on Blu-ray and 4K is normal, so a similar title
doesn't stop it.

The wishlist is `data/local/wishlist.json`. Neither file is an export, so imports never archive
or replace them.

If the REST API is running too, call `POST /import/reload` to have it pick up additions made
through MCP.

### Deals

| Tool                  | What it does                                                                    |
|-----------------------|---------------------------------------------------------------------------------|
| `price_sources`       | Which stores are set up, and how to add the others                              |
| `check_prices`        | Prices for one release (a movie you own, a wishlist item, or any title/barcode/ASIN), cheapest first |
| `find_wishlist_deals` | Prices for your wishlist; items at or under their `max_price` come first         |
| `find_upgrades`       | 4K editions of movies you own only on Blu-ray or DVD (`limit`/`offset` to go through them all) |

These only read public prices. Nothing is bought, and no account is used. Where prices come
from:

| Source | Setup | How it matches |
|--------|-------|----------------|
| **Gruv**, **Deep Discount** (on by default) | None | The store's own product search. Deep Discount puts the barcode in each product's address, so a release you own matches exactly; Gruv matches by title |
| Other Shopify stores, e.g. `vinegarsyndrome.com`, `severinfilms.com` | Add them to `BLURAY_STORES` | By title |
| **eBay** (new, buy-it-now listings; the total includes shipping) | Free key from [developer.ebay.com](https://developer.ebay.com): `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET` (`EBAY_MARKETPLACE`, default `EBAY_US`) | By barcode, else by title |
| **Amazon**, through [Keepa](https://keepa.com) (current price, 90-day average and low) | Paid Keepa API key: `KEEPA_API_KEY` (`KEEPA_DOMAIN`, default `1` = amazon.com) | By ASIN or barcode |

Each offer says how it was matched. `barcode` and `asin` matches are the exact release. A
`title` match only has the same name, so check the edition (and region). `title_partial` is
weaker still (e.g. a TV season). Stores' formats are read from their titles.

`BLURAY_STORES` is a comma-separated list of store hosts (default
`www.gruv.com,www.deepdiscount.com`), or `none`. A store has to be on Shopify. Each store's
`robots.txt` is read first and obeyed, searches go one per second per store, and answers are
reused for an hour. Prices are in the store's currency (US dollars for the defaults).

Pass the keys when registering the server:

```bash
claude mcp add bluray-collection -e EBAY_CLIENT_ID=… -e EBAY_CLIENT_SECRET=… -e KEEPA_API_KEY=… \
  -- "$PWD/.venv/bin/bluray-collection-mcp" --data-dir "$PWD/data"
```

Not covered: Best Buy stopped selling discs in 2024. Amazon's own product API needs an
Associates account with recent sales, and scraping Amazon is against its terms, so Amazon goes
through Keepa. Walmart and Target have no API open to individuals. Criterion, Kino Lorber and
Shout! Factory aren't on Shopify's public search.

## Configuration

| Setting     | Flag         | Environment variable | Default     |
|-------------|--------------|----------------------|-------------|
| Data folder | `--data-dir` | `BLURAY_DATA_DIR`    | `./data`    |
| API key     | –            | `BLURAY_API_KEY`     | none        |
| Watch folder | `--watch-dir` | `BLURAY_WATCH_DIR` | none (off)  |
| Address     | `--host`     | –                    | `127.0.0.1` |
| Port        | `--port`     | –                    | `8000`      |

The server only listens on your own computer by default. If you expose it with
`--host 0.0.0.0` (for a home dashboard, say), set `BLURAY_API_KEY`. Every request except
`/health` then needs an `X-API-Key` header with that value.

You can also run the server with uvicorn directly:
`uvicorn bluray_collection.api:create_app --factory`.

## How files are read

- **File type** is decided by content, not by extension: CSV (or tab- or semicolon-separated
  text) or a saved HTML page. Excel workbooks are refused with a hint to use the CSV export.
- **Columns** are matched by header name, ignoring case and punctuation. blu-ray.com's own
  headers are known; other common names work too (`Barcode`, `Notes`, `Packaging`…). See
  `HEADER_SYNONYMS` in `src/bluray_collection/parsers.py`.
- **Duplicates** across files, or within one, are merged when they share a barcode (UPC or EAN)
  or a blu-ray.com product. Titles alone are never used to merge, because you may own two
  editions of a film.
- **Saved pages** are read from their links to blu-ray.com product pages. Links in navigation,
  sidebars and ads are skipped, and the skips are reported in `/import/status`. This reading is a
  heuristic, tested only on hand-made pages, so the CSV export is the dependable route.

## Limitations

- Nothing fetches from blu-ray.com by itself. That's deliberate: the export link sits under a
  path blu-ray.com asks automated clients not to fetch, and the site blocks scripted requests.
  Download a fresh export in your browser whenever your collection changes. The folder watcher
  or the bookmarklet then imports it for you.
- The CSV export lacks the film's year, so `/stats` decades show "Unknown" and the year filters
  match nothing for CSV imports.
- `format` is inferred, because the export has no format column (see the table above).

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT. See [LICENSE](LICENSE).
