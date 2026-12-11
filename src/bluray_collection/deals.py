"""Prices for releases you own or want, from stores that allow automated lookups.

Sources:
- Shopify stores (Gruv, Deep Discount, boutique labels): their public storefront search. No key
  needed. Each store's robots.txt is read first and honored.
- eBay: the Browse API, new fixed-price listings. Needs a free developer key.
- Keepa: Amazon prices and their 90-day history, by ASIN or barcode. Needs a paid key.

Nothing here buys anything or touches an account: it only reads public prices.
"""

from __future__ import annotations

import base64
import os
import re
import threading
import time
import urllib.robotparser
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx

from . import __version__
from .models import MediaFormat
from .normalize import alnum

USER_AGENT = f"bluray-collection-api/{__version__} (personal collection tool)"
DEFAULT_STORES = "www.gruv.com,www.deepdiscount.com"
CACHE_SECONDS = 3600
TIMEOUT = 15.0


@dataclass(frozen=True)
class Wanted:
    """What to look for: a release, by barcode and/or ASIN and/or title and format."""

    title: str | None = None
    format: MediaFormat | None = None
    upc: str | None = None
    ean: str | None = None
    asin: str | None = None

    def barcodes(self) -> set[str]:
        """Both forms of each barcode: UPC-A 12 digits and EAN-13 with the leading zero."""
        codes = set()
        for code in (self.upc, self.ean):
            if code:
                codes.add(code)
                if len(code) == 12:
                    codes.add("0" + code)
                elif len(code) == 13 and code.startswith("0"):
                    codes.add(code[1:])
        return codes

    def upc12(self) -> str | None:
        return next((c for c in sorted(self.barcodes()) if len(c) == 12), None)


@dataclass
class Offer:
    source: str
    title: str
    url: str
    price: float
    currency: str = "USD"
    shipping: float | None = None
    was_price: float | None = None
    format: MediaFormat | None = None
    in_stock: bool | None = None
    condition: str | None = None
    match: str = "title"  # barcode, asin, title or title_partial
    note: str | None = None

    @property
    def total(self) -> float:
        return round(self.price + (self.shipping or 0), 2)

    def as_dict(self) -> dict:
        data = {
            "source": self.source, "title": self.title, "price": self.price, "currency": self.currency,
            "total": self.total, "url": self.url, "match": self.match,
            "format": self.format.value if self.format else None,
            "shipping": self.shipping, "was_price": self.was_price, "in_stock": self.in_stock,
            "condition": self.condition, "note": self.note,
        }
        return {k: v for k, v in data.items() if v is not None}


class SourceError(Exception):
    """A source couldn't answer; reported next to the other sources' offers."""


# --- matching -----------------------------------------------------------------------------------

_BRACKETS = re.compile(r"\s*[\[(][^\])]*[\])]")


def format_in(text: str) -> MediaFormat | None:
    """The disc format named in a store's title or address, if any."""
    lowered = text.lower()
    if re.search(r"\b(4k|uhd)\b", lowered):
        return MediaFormat.UHD_4K
    if re.search(r"\b3d\b", lowered):
        return MediaFormat.BLURAY_3D
    if re.search(r"blu-?ray", lowered):
        return MediaFormat.BLURAY
    if re.search(r"\bdvd\b", lowered):
        return MediaFormat.DVD
    return None


def title_match(wanted: str, candidate: str) -> str | None:
    """'title' when the store's title is the same once bracketed notes ('[Blu-ray]',
    '(Collector's Edition)') are dropped; 'title_partial' when it only contains it."""
    want = alnum(wanted)
    if len(want) < 2:
        return None
    core = _BRACKETS.sub("", candidate)
    head, dash, tail = core.rpartition(" - ")
    if dash and format_in(tail):  # 'Memories Of Murder - All-Region UHD'
        core = head
    if alnum(core) == want:
        return "title"
    if len(want) >= 4 and want in alnum(candidate):
        return "title_partial"
    return None


def _keep(wanted: Wanted, offer: Offer) -> bool:
    """Drop offers in another format than the one wanted (unknown formats stay)."""
    if offer.match in ("barcode", "asin"):
        return True
    return wanted.format is None or offer.format is None or offer.format == wanted.format


# --- sources ------------------------------------------------------------------------------------


class _Polite:
    """At most one request per `interval` seconds to one host."""

    def __init__(self, interval: float):
        self.interval = interval
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            delay = self._last + self.interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


class ShopifyStore:
    """A Shopify storefront's public product search (`/search/suggest.json`)."""

    def __init__(self, host: str, http: httpx.Client, *, interval: float = 1.0, currency: str = "USD"):
        self.host = host.strip().lower().removeprefix("https://").removeprefix("http://").strip("/")
        self.name = self.host.removeprefix("www.")
        self.http = http
        self.currency = currency
        self._polite = _Polite(interval)
        self._robots: urllib.robotparser.RobotFileParser | None = None

    def describe(self) -> dict:
        return {"source": self.name, "kind": "store", "ready": True}

    def lookup(self, wanted: Wanted) -> list[Offer]:
        offers: list[Offer] = []
        codes = wanted.barcodes()
        if codes:
            # Some stores (Deep Discount) end each product's address with its barcode.
            for product in self._search(wanted.upc12() or next(iter(codes))):
                handle_code = re.search(r"(\d{12,13})$", product.get("handle", ""))
                if handle_code and handle_code.group(1) in codes:
                    offers.append(self._offer(product, "barcode"))
        if not offers and wanted.title:
            query = wanted.title
            if wanted.format in (MediaFormat.UHD_4K, MediaFormat.BLURAY_3D):
                query += " 4k" if wanted.format is MediaFormat.UHD_4K else " 3d"
            for product in self._search(query):
                match = title_match(wanted.title, product.get("title", ""))
                if match:
                    offers.append(self._offer(product, match))
        return [o for o in offers if _keep(wanted, o)]

    def _search(self, query: str) -> list[dict]:
        path = "/search/suggest.json"
        if not self._allowed(path):
            raise SourceError(f"{self.host}'s robots.txt doesn't allow its search to be used.")
        self._polite.wait()
        try:
            response = self.http.get(
                f"https://{self.host}{path}",
                params={"q": query, "resources[type]": "product", "resources[limit]": "10"},
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"Could not reach {self.host}: {exc}") from exc
        if response.status_code != 200:
            raise SourceError(f"{self.host} answered {response.status_code} to a search.")
        try:
            return response.json()["resources"]["results"]["products"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SourceError(f"{self.host} doesn't offer a Shopify product search.") from exc

    def _allowed(self, path: str) -> bool:
        if self._robots is None:
            robots = urllib.robotparser.RobotFileParser()
            try:
                response = self.http.get(f"https://{self.host}/robots.txt")
                lines = response.text.splitlines() if response.status_code == 200 else []
            except httpx.HTTPError:
                lines = []
            robots.parse(lines)
            self._robots = robots
        return self._robots.can_fetch(USER_AGENT, f"https://{self.host}{path}")

    def _offer(self, product: dict, match: str) -> Offer:
        title = product.get("title", "")
        price = float(product.get("price") or product.get("price_min") or 0)
        was = _float(product.get("compare_at_price_max"))
        url = (product.get("url") or f"/products/{product.get('handle', '')}").split("?")[0]
        return Offer(
            source=self.name,
            title=title,
            url=f"https://{self.host}{url}",
            price=price,
            currency=self.currency,
            was_price=was if was and was > price else None,
            format=format_in(f"{title} {product.get('handle', '')}"),
            in_stock=product.get("available"),
            condition="new",
            match=match,
        )


class EbaySource:
    """eBay's Browse API: new, buy-it-now listings, cheapest (price plus shipping) first."""

    name = "ebay"
    API = "https://api.ebay.com"

    def __init__(self, client_id: str, client_secret: str, http: httpx.Client, marketplace: str = "EBAY_US"):
        self.client_id = client_id
        self.client_secret = client_secret
        self.http = http
        self.marketplace = marketplace
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()

    def describe(self) -> dict:
        return {"source": self.name, "kind": "marketplace", "ready": True, "marketplace": self.marketplace}

    def lookup(self, wanted: Wanted) -> list[Offer]:
        params = {"filter": "buyingOptions:{FIXED_PRICE},conditions:{NEW}", "sort": "price", "limit": "10"}
        code = wanted.upc12() or next(iter(sorted(wanted.barcodes())), None)
        offers: list[Offer] = []
        if code:
            offers = [self._offer(item, "barcode") for item in self._search(params | {"gtin": code})]
        if not offers and wanted.title:
            words = {MediaFormat.UHD_4K: " 4K", MediaFormat.BLURAY: " Blu-ray", MediaFormat.DVD: " DVD",
                     MediaFormat.BLURAY_3D: " 3D Blu-ray"}
            query = wanted.title + words.get(wanted.format, "")
            for item in self._search(params | {"q": query}):
                match = title_match(wanted.title, item.get("title", ""))
                if match:
                    offers.append(self._offer(item, match))
        return [o for o in offers if _keep(wanted, o)][:5]

    def _search(self, params: dict) -> list[dict]:
        try:
            response = self.http.get(
                f"{self.API}/buy/browse/v1/item_summary/search",
                params=params,
                headers={"Authorization": f"Bearer {self._access_token()}",
                         "X-EBAY-C-MARKETPLACE-ID": self.marketplace},
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"Could not reach eBay: {exc}") from exc
        if response.status_code != 200:
            raise SourceError(f"eBay answered {response.status_code}: {response.text[:200]}")
        return response.json().get("itemSummaries", [])

    def _access_token(self) -> str:
        with self._lock:
            if self._token and self._token[1] > time.monotonic() + 60:
                return self._token[0]
            basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
            try:
                response = self.http.post(
                    f"{self.API}/identity/v1/oauth2/token",
                    headers={"Authorization": f"Basic {basic}",
                             "Content-Type": "application/x-www-form-urlencoded"},
                    data={"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"},
                )
            except httpx.HTTPError as exc:
                raise SourceError(f"Could not reach eBay: {exc}") from exc
            if response.status_code != 200:
                raise SourceError(
                    f"eBay refused the key ({response.status_code}); check EBAY_CLIENT_ID and EBAY_CLIENT_SECRET."
                )
            body = response.json()
            self._token = (body["access_token"], time.monotonic() + float(body.get("expires_in", 7200)))
            return self._token[0]

    @staticmethod
    def _offer(item: dict, match: str) -> Offer:
        price = item.get("price") or {}
        shipping = None
        for option in item.get("shippingOptions") or []:
            cost = (option.get("shippingCost") or {}).get("value")
            if cost is not None:
                shipping = float(cost)
                break
        title = item.get("title", "")
        seller = (item.get("seller") or {}).get("username")
        return Offer(
            source="ebay",
            title=title,
            url=item.get("itemWebUrl", ""),
            price=float(price.get("value") or 0),
            currency=price.get("currency") or "USD",
            shipping=shipping,
            format=format_in(title),
            in_stock=True,
            condition=(item.get("condition") or "").lower() or None,
            match=match,
            note=f"seller {seller}" if seller else None,
        )


_KEEPA_DOMAINS = {1: "amazon.com", 2: "amazon.co.uk", 3: "amazon.de", 4: "amazon.fr", 6: "amazon.ca",
                  8: "amazon.it", 9: "amazon.es"}
_KEEPA_CURRENCY = {1: "USD", 2: "GBP", 3: "EUR", 4: "EUR", 6: "CAD", 8: "EUR", 9: "EUR"}
_AMAZON, _NEW = 0, 1  # indexes into Keepa's price arrays


class KeepaSource:
    """Amazon prices via Keepa: the current price and the 90-day average and low."""

    name = "amazon"
    API = "https://api.keepa.com/product"

    def __init__(self, key: str, http: httpx.Client, domain: int = 1):
        if domain not in _KEEPA_DOMAINS:
            raise ValueError(f"Unsupported Keepa domain {domain}.")
        self.key = key
        self.http = http
        self.domain = domain

    def describe(self) -> dict:
        return {"source": self.name, "kind": "price history (Keepa)", "ready": True,
                "store": _KEEPA_DOMAINS[self.domain]}

    def lookup(self, wanted: Wanted) -> list[Offer]:
        if wanted.asin:
            params, match = {"asin": wanted.asin}, "asin"
        elif wanted.barcodes():
            params, match = {"code": wanted.upc12() or sorted(wanted.barcodes())[0]}, "barcode"
        else:
            return []  # Keepa looks products up by code only
        try:
            response = self.http.get(
                self.API, params={"key": self.key, "domain": str(self.domain), "stats": "90", **params}
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"Could not reach Keepa: {exc}") from exc
        if response.status_code == 429:
            raise SourceError("Keepa is out of tokens for now; they refill over time.")
        if response.status_code != 200:
            raise SourceError(f"Keepa answered {response.status_code}: {response.text[:200]}")
        offers = []
        for product in response.json().get("products") or []:
            offer = self._offer(product, match)
            if offer:
                offers.append(offer)
        return offers[:1]

    def _offer(self, product: dict, match: str) -> Offer | None:
        stats = product.get("stats") or {}
        current = stats.get("current") or []
        # Amazon itself, else the cheapest new offer from another seller.
        for index, seller in ((_AMAZON, "sold by Amazon"), (_NEW, "new, other sellers")):
            cents = _cents(current, index)
            if cents is not None:
                break
        else:
            return None
        notes = [seller]
        average = _cents(stats.get("avg90") or stats.get("avg") or [], index)
        low = stats.get("minInInterval") or []
        low_cents = low[index][1] if index < len(low) and isinstance(low[index], list) and low[index][1] >= 0 else None
        if average is not None:
            notes.append(f"90-day average {average / 100:.2f}")
        if low_cents is not None:
            notes.append(f"90-day low {low_cents / 100:.2f}")
            if cents <= low_cents:
                notes.append("at its 90-day low")
        title = product.get("title") or ""
        return Offer(
            source=self.name,
            title=title,
            url=f"https://www.{_KEEPA_DOMAINS[self.domain]}/dp/{product.get('asin', '')}",
            price=cents / 100,
            currency=_KEEPA_CURRENCY[self.domain],
            format=format_in(title),
            in_stock=True,
            condition="new",
            match=match,
            note="; ".join(notes),
        )


def _cents(values: list, index: int) -> int | None:
    value = values[index] if index < len(values) else None
    return value if isinstance(value, int) and value >= 0 else None


def _float(value: object) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


# --- the finder ---------------------------------------------------------------------------------


@dataclass
class PriceCheck:
    offers: list[Offer] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def best(self) -> Offer | None:
        in_stock = [o for o in self.offers if o.in_stock is not False]
        return min(in_stock, key=lambda o: o.total) if in_stock else None


class DealFinder:
    """Asks every source at once and caches answers for an hour."""

    def __init__(self, sources: Iterable, missing: list[dict] | None = None, cache_seconds: float = CACHE_SECONDS):
        self.sources = list(sources)
        self.missing = missing or []
        self.cache_seconds = cache_seconds
        self._cache: dict[tuple[str, Wanted], tuple[float, list[Offer]]] = {}

    def describe(self) -> list[dict]:
        return [source.describe() for source in self.sources] + self.missing

    def check(self, wanted: Wanted, only: set[str] | None = None) -> PriceCheck:
        sources = [s for s in self.sources if not only or s.name in only]
        result = PriceCheck()
        with ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:
            answers = list(pool.map(lambda source: self._ask(source, wanted), sources))
        for source, answer in zip(sources, answers):
            if isinstance(answer, SourceError):
                result.problems.append(f"{source.name}: {answer}")
            else:
                result.offers.extend(answer)
        result.offers.sort(key=lambda o: (o.match.startswith("title_partial"), o.total))
        return result

    def _ask(self, source, wanted: Wanted) -> list[Offer] | SourceError:
        key = (source.name, wanted)
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            offers = source.lookup(wanted)
        except SourceError as exc:
            return exc
        except Exception as exc:  # one broken source must not hide the others
            return SourceError(f"unexpected answer ({type(exc).__name__}: {exc})")
        self._cache[key] = (time.monotonic() + self.cache_seconds, offers)
        return offers


def finder_from_env(http: httpx.Client | None = None) -> DealFinder:
    """Sources from the environment: BLURAY_STORES (Shopify hosts, comma-separated; 'none' for
    none), EBAY_CLIENT_ID + EBAY_CLIENT_SECRET (+ EBAY_MARKETPLACE), KEEPA_API_KEY (+ KEEPA_DOMAIN)."""
    http = http or httpx.Client(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
    sources: list = []
    missing: list[dict] = []
    stores = os.environ.get("BLURAY_STORES", DEFAULT_STORES)
    if stores.strip().lower() != "none":
        sources += [ShopifyStore(host, http) for host in stores.split(",") if host.strip()]
    ebay_id, ebay_secret = os.environ.get("EBAY_CLIENT_ID"), os.environ.get("EBAY_CLIENT_SECRET")
    if ebay_id and ebay_secret:
        sources.append(EbaySource(ebay_id, ebay_secret, http, os.environ.get("EBAY_MARKETPLACE", "EBAY_US")))
    else:
        missing.append({"source": "ebay", "ready": False,
                        "setup": "Free key at developer.ebay.com; set EBAY_CLIENT_ID and EBAY_CLIENT_SECRET."})
    keepa_key = os.environ.get("KEEPA_API_KEY")
    if keepa_key:
        sources.append(KeepaSource(keepa_key, http, int(os.environ.get("KEEPA_DOMAIN", "1"))))
    else:
        missing.append({"source": "amazon", "ready": False,
                        "setup": "Paid key at keepa.com (API access); set KEEPA_API_KEY."})
    return DealFinder(sources, missing)

