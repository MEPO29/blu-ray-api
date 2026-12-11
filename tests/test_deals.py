"""Price sources, against canned answers shaped like each service's (no network)."""

import json

import anyio
import httpx
import pytest
from mcp import Client

from bluray_collection.deals import (
    DealFinder, EbaySource, KeepaSource, Offer, ShopifyStore, SourceError, Wanted, format_in, title_match,
)
from bluray_collection.mcp_server import create_server
from bluray_collection.models import MediaFormat

ROBOTS_OK = "User-agent: *\nAllow: /\nDisallow: /cart\n"


def http_for(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def suggest(*products) -> dict:
    return {"resources": {"results": {"products": list(products)}}}


def product(title, handle, price, was=None, available=True):
    return {"title": title, "handle": handle, "price": str(price), "compare_at_price_max": str(was or price),
            "available": available, "url": f"/products/{handle}?_pos=1"}


# --- matching ---------------------------------------------------------------------------------


def test_format_in_store_titles():
    assert format_in("Fargo [Collector's Edition] [UHD]") is MediaFormat.UHD_4K
    assert format_in("Paris, Texas (4K Ultra HD + Blu-ray)") is MediaFormat.UHD_4K
    assert format_in("Fargo [Blu-ray]") is MediaFormat.BLURAY
    assert format_in("fargo-bluray-123") is MediaFormat.BLURAY
    assert format_in("Fargo (Collector's Edition)") is None


def test_title_match():
    assert title_match("Fargo", "Fargo [Collector's Edition] [UHD]") == "title"
    assert title_match("WALL•E", "Wall-E (4K Ultra HD)") == "title"
    assert title_match("Memories of Murder", "Memories Of Murder - All-Region UHD (Steelbook)") == "title"
    assert title_match("Mission: Impossible - Fallout", "Mission: Impossible - Fallout [UHD]") == "title"
    assert title_match("Fargo", "Fargo: Season Two [Blu-ray]") == "title_partial"
    assert title_match("Fargo", "Midnight, Texas [Blu-ray]") is None
    assert title_match("Up", "Pick Up the Pieces") is None  # too short for a partial match


# --- Shopify stores ---------------------------------------------------------------------------


def test_shopify_barcode_in_handle_is_an_exact_match():
    seen = []

    def handler(request):
        seen.append(request.url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        return httpx.Response(200, json=suggest(
            product("Fargo (Collector's Edition)", "fargo-collector-s-edition-826663223750", 26.74, 36.98),
            product("Fargo", "fargo-027616884152", 9.28),
        ))

    store = ShopifyStore("https://www.deepdiscount.com/", http_for(handler), interval=0)
    offers = store.lookup(Wanted("Fargo", MediaFormat.UHD_4K, upc="826663223750"))
    assert [(o.match, o.price, o.was_price) for o in offers] == [("barcode", 26.74, 36.98)]
    assert offers[0].url == "https://www.deepdiscount.com/products/fargo-collector-s-edition-826663223750"
    assert offers[0].source == "deepdiscount.com"
    assert seen[1].params["q"] == "826663223750"


def test_shopify_title_search_keeps_the_wanted_format():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=ROBOTS_OK)
        return httpx.Response(200, json=suggest(
            product("Fargo [Collector's Edition] [UHD]", "fargo-collectors-edition-uhd-_1000814929", 22.99),
            product("Fargo [Blu-ray]", "fargo-blu-ray-_1986502128", 12.99),
            product("Midnight, Texas: Season Two [Blu-ray]", "midnight-texas", 49.99),
        ))

    store = ShopifyStore("www.gruv.com", http_for(handler), interval=0)
    offers = store.lookup(Wanted("Fargo", MediaFormat.UHD_4K))
    assert [(o.title, o.match, o.format) for o in offers] == [
        ("Fargo [Collector's Edition] [UHD]", "title", MediaFormat.UHD_4K)
    ]


def test_shopify_honors_robots_txt():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /search\n")
        raise AssertionError("searched despite robots.txt")

    with pytest.raises(SourceError, match="robots.txt"):
        ShopifyStore("shop.example", http_for(handler), interval=0).lookup(Wanted("Fargo"))


def test_shopify_store_that_is_not_shopify():
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html>nope</html>")

    with pytest.raises(SourceError, match="Shopify product search"):
        ShopifyStore("shop.example", http_for(handler), interval=0).lookup(Wanted("Fargo"))


# --- eBay -------------------------------------------------------------------------------------


def test_ebay_token_then_gtin_search():
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path == "/identity/v1/oauth2/token":
            assert request.headers["Authorization"].startswith("Basic ")
            assert b"grant_type=client_credentials" in request.content
            return httpx.Response(200, json={"access_token": "T", "expires_in": 7200})
        assert request.headers["Authorization"] == "Bearer T"
        assert request.url.params["gtin"] == "715515306010"
        assert request.url.params["filter"] == "buyingOptions:{FIXED_PRICE},conditions:{NEW}"
        return httpx.Response(200, json={"total": 1, "itemSummaries": [{
            "itemId": "v1|1|0", "title": "Paris, Texas 4K UHD Criterion NEW",
            "price": {"value": "21.50", "currency": "USD"}, "itemWebUrl": "https://www.ebay.com/itm/1",
            "condition": "New", "seller": {"username": "discs4u"},
            "shippingOptions": [{"shippingCost": {"value": "4.00", "currency": "USD"}}],
        }]})

    ebay = EbaySource("id", "secret", http_for(handler))
    wanted = Wanted("Paris, Texas", MediaFormat.UHD_4K, ean="0715515306010")
    offer = ebay.lookup(wanted)[0]
    assert (offer.price, offer.shipping, offer.total, offer.match) == (21.5, 4.0, 25.5, "barcode")
    assert offer.note == "seller discs4u"
    ebay.lookup(wanted)
    assert sum(c.url.path.endswith("/token") for c in calls) == 1  # token reused


def test_ebay_bad_key():
    ebay = EbaySource("id", "wrong", http_for(lambda request: httpx.Response(401, json={})))
    with pytest.raises(SourceError, match="refused the key"):
        ebay.lookup(Wanted("Fargo"))


# --- Keepa ------------------------------------------------------------------------------------


def keepa_product(current_amazon=1999, avg=2499, low=1899):
    current = [current_amazon, 2150] + [-1] * 8
    return {"asin": "B0DH8MLQHK", "title": "Paris, Texas (Criterion Collection) [4K UHD]",
            "stats": {"current": current, "avg90": [avg, 2300] + [-1] * 8,
                      "minInInterval": [[7000000, low], [7000000, 2000]] + [None] * 8}}


def test_keepa_current_price_with_history():
    def handler(request):
        assert request.url.params["asin"] == "B0DH8MLQHK" and request.url.params["domain"] == "1"
        assert request.url.params["stats"] == "90"
        return httpx.Response(200, json={"products": [keepa_product()], "tokensLeft": 50})

    offer = KeepaSource("k", http_for(handler)).lookup(Wanted(asin="B0DH8MLQHK"))[0]
    assert (offer.price, offer.match, offer.url) == (19.99, "asin", "https://www.amazon.com/dp/B0DH8MLQHK")
    assert offer.note == "sold by Amazon; 90-day average 24.99; 90-day low 18.99"


def test_keepa_falls_back_to_other_sellers_and_flags_a_low():
    def handler(request):
        assert request.url.params["code"] == "715515306010"
        return httpx.Response(200, json={"products": [keepa_product(current_amazon=-1)]})

    offer = KeepaSource("k", http_for(handler)).lookup(Wanted(upc="715515306010"))[0]
    assert offer.price == 21.5 and offer.note.startswith("new, other sellers")
    assert KeepaSource("k", http_for(handler)).lookup(Wanted(title="Paris, Texas")) == []


def test_keepa_out_of_tokens():
    keepa = KeepaSource("k", http_for(lambda request: httpx.Response(429, json={})))
    with pytest.raises(SourceError, match="out of tokens"):
        keepa.lookup(Wanted(asin="B0DH8MLQHK"))


# --- finder and MCP tools ---------------------------------------------------------------------


class FakeSource:
    def __init__(self, name, prices, fail=False):
        self.name, self.prices, self.fail, self.calls = name, prices, fail, 0

    def describe(self):
        return {"source": self.name, "ready": True}

    def lookup(self, wanted):
        self.calls += 1
        if self.fail:
            raise SourceError("down for maintenance")
        price = self.prices.get(wanted.title)
        if price is None:
            return []
        return [Offer(self.name, f"{wanted.title} [UHD]", f"https://{self.name}/x", price,
                      format=MediaFormat.UHD_4K, match="title")]


def test_finder_reports_failures_and_caches():
    good = FakeSource("good", {"Fargo": 20.0})
    finder = DealFinder([good, FakeSource("bad", {}, fail=True)])
    check = finder.check(Wanted("Fargo"))
    assert [o.price for o in check.offers] == [20.0]
    assert check.problems == ["bad: down for maintenance"]
    finder.check(Wanted("Fargo"))
    assert good.calls == 1


@pytest.fixture
def call(tmp_path, bluray_com_export):
    (tmp_path / "collection.csv").write_text(bluray_com_export, encoding="utf-8")
    finder = DealFinder(
        [FakeSource("gruv.com", {"Fantastic Mr. Fox": 24.0, "Seven Samurai": 28.0, "Paris, Texas": 19.0}),
         FakeSource("ebay", {"Fantastic Mr. Fox": 21.0, "Stalker": 45.0})],
        missing=[{"source": "amazon", "ready": False, "setup": "..."}],
    )
    server = create_server(tmp_path, finder=finder)

    def call(tool, **arguments):
        async def run():
            async with Client(server) as client:
                return await client.call_tool(tool, arguments)

        result = anyio.run(run)
        assert not result.is_error, result.content[0].text
        return json.loads(result.content[0].text)

    return call


def test_price_sources(call):
    assert [s["source"] for s in call("price_sources")["sources"]] == ["gruv.com", "ebay", "amazon"]


def test_check_prices_for_an_owned_movie(call):
    movie_id = call("search_collection", query="paris")["movies"][0]["id"]
    result = call("check_prices", movie_id=movie_id)
    assert result["looked_for"]["upc"] == "715515306010"
    assert [(o["source"], o["total"]) for o in result["offers"]] == [("gruv.com", 19.0)]


def test_find_upgrades_skips_titles_already_owned_in_4k(call):
    result = call("find_upgrades")
    # Fantastic Mr. Fox is the only release owned on Blu-ray and not in 4K.
    assert result["candidates"] == 1 and result["next_offset"] is None
    upgrade = result["upgrades"][0]
    assert upgrade["owned"]["title"] == "Fantastic Mr. Fox"
    assert (upgrade["best_4k"]["source"], upgrade["best_4k"]["total"]) == ("ebay", 21.0)
    assert [o["source"] for o in upgrade["other_offers"]] == ["gruv.com"]


def test_find_wishlist_deals_puts_items_under_max_price_first(call):
    call("add_to_wishlist", title="Stalker", format="4k", max_price=40)
    call("add_to_wishlist", title="Seven Samurai", format="4k", max_price=30)
    call("add_to_wishlist", title="Nowhere To Be Found", format="4k", max_price=10)
    items = call("find_wishlist_deals")["items"]
    assert [(i["title"], i["under_max_price"]) for i in items] == [
        ("Seven Samurai", True), ("Stalker", False), ("Nowhere To Be Found", False)
    ]
    assert items[0]["best"]["total"] == 28.0 and items[2]["best"] is None
