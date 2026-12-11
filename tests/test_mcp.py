"""The MCP server, called through an in-process MCP client."""

import json

import anyio
import pytest
from mcp import Client

from bluray_collection.mcp_server import create_server


@pytest.fixture
def data_dir(tmp_path, bluray_com_export):
    (tmp_path / "collection.csv").write_text(bluray_com_export, encoding="utf-8")
    return tmp_path


@pytest.fixture
def call(data_dir):
    server = create_server(data_dir)

    def call(tool: str, **arguments):
        async def run():
            async with Client(server) as client:
                return await client.call_tool(tool, arguments)

        result = anyio.run(run)
        text = result.content[0].text if result.content else ""
        if result.is_error:
            raise AssertionError(text) if not text else ToolFailed(text)
        return json.loads(text)

    return call


class ToolFailed(Exception):
    pass


def test_lists_tools(data_dir):
    async def run():
        async with Client(create_server(data_dir)) as client:
            return {tool.name: tool for tool in (await client.list_tools()).tools}

    tools = anyio.run(run)
    assert set(tools) == {
        "search_collection", "get_movie", "collection_stats", "reload_collection",
        "add_to_collection", "list_local_additions", "update_local_addition", "remove_local_addition",
        "add_to_wishlist", "list_wishlist", "remove_from_wishlist",
        "price_sources", "check_prices", "find_wishlist_deals", "find_upgrades",
    }
    assert tools["search_collection"].annotations.read_only_hint is True
    assert tools["remove_from_wishlist"].annotations.destructive_hint is True
    assert tools["check_prices"].annotations.open_world_hint is True


def test_search_and_get(call):
    found = call("search_collection", query="wall-e")
    assert found["total"] == 1
    movie = found["movies"][0]
    assert movie["title"] == "WALL•E" and movie["format"] == "4K Ultra HD"

    criterion_4k = call("search_collection", studio="criterion", formats=["4k"])
    assert [m["title"] for m in criterion_4k["movies"]] == ["Paris, Texas", "WALL•E"]

    full = call("get_movie", movie_id=movie["id"])
    assert full["asin"] == "B0BDMTDSHK" and full["sources"] == ["collection.csv"]


def test_unknown_movie_and_format_are_tool_errors(call):
    with pytest.raises(ToolFailed, match="No movie with id"):
        call("get_movie", movie_id="nope")
    with pytest.raises(ToolFailed, match="Unknown format"):
        call("search_collection", formats=["laserdisc"])


def test_stats(call):
    stats = call("collection_stats")
    assert stats["total"] == 6 and stats["by_studio"]["Criterion"] == 3


def test_add_search_and_remove_local(call, data_dir):
    added = call(
        "add_to_collection", title="Aliens", format="4k", barcode="786936904839", price=19.99,
        retailer="Target",
    )
    entry = added["added"]
    assert entry["upc"] == "786936904839" and entry["ean"] == "0786936904839"
    assert added["movie_id"] == "upc-786936904839"
    assert (data_dir / "local" / "additions.json").exists()

    found = call("search_collection", query="aliens")["movies"]
    assert found == [
        {"id": "upc-786936904839", "title": "Aliens", "format": "4K Ultra HD", "upc": "786936904839",
         "ean": "0786936904839", "price": 19.99, "added_date": entry["added_date"], "added_locally": True}
    ]
    assert call("collection_stats")["total"] == 7

    listed = call("list_local_additions")["additions"]
    assert [a["id"] for a in listed] == [entry["id"]] and listed[0]["also_in_export"] is False

    call("remove_local_addition", addition_id=entry["id"])
    assert call("search_collection", query="aliens")["total"] == 0
    with pytest.raises(ToolFailed, match="No local addition"):
        call("remove_local_addition", addition_id=entry["id"])


def test_add_refuses_a_barcode_already_owned(call):
    # Paris, Texas is in the export with UPC 715515306010; its EAN form must match too.
    with pytest.raises(ToolFailed, match="already in the collection as 'Paris, Texas'"):
        call("add_to_collection", title="Paris, Texas", barcode="0715515306010")
    added = call("add_to_collection", title="Paris, Texas", barcode="715515306010", allow_same_barcode=True)
    # Same barcode: it merges into the exported movie rather than appearing twice.
    assert added["movie_id"] == "upc-715515306010"
    assert call("collection_stats")["total"] == 6


def test_add_reports_similar_titles_and_checks_input(call):
    added = call("add_to_collection", title="Paris, Texas", format="blu-ray")
    assert [m["title"] for m in added["similar_titles_already_owned"]] == ["Paris, Texas"]
    with pytest.raises(ToolFailed, match="isn't a barcode"):
        call("add_to_collection", title="X", barcode="12345")
    with pytest.raises(ToolFailed, match="isn't an ASIN"):
        call("add_to_collection", title="X", asin="short")


def test_local_addition_that_reaches_an_export(call, data_dir, bluray_com_export):
    added = call("add_to_collection", title="Aliens", format="4k", barcode="786936904839")
    export = bluray_com_export + (
        '"Aliens 4K","20th Century Studios",US,786936904839,0786936904839,'
        "B0CFR9KDLT,March 19 2024,0,Standard Blu-ray case,0,1,0,1,January 8 2026,0,,,,\n"
    )
    (data_dir / "collection.csv").write_text(export, encoding="utf-8")
    reloaded = call("reload_collection")
    assert reloaded["total"] == 7
    assert {f["kind"] for f in reloaded["files"]} == {"csv", "local"}

    listed = call("list_local_additions")["additions"]
    assert listed[0]["also_in_export"] is True and listed[0]["movie_id"] == added["movie_id"]
    assert call("get_movie", movie_id=added["movie_id"])["studio"] == "20th Century Studios"


def test_wishlist(call):
    wish = call("add_to_wishlist", title="Paris, Texas", format="4k", barcode="715515306010", max_price=20)
    assert [m["title"] for m in wish["owned"]] == ["Paris, Texas"]
    other = call("add_to_wishlist", title="Seven Samurai", format="4k", max_price=30, note="Criterion")
    assert other["owned"] == []

    listed = call("list_wishlist")
    assert listed["total"] == 2
    call("remove_from_wishlist", item_id=wish["id"])
    assert [w["title"] for w in call("list_wishlist")["wishlist"]] == ["Seven Samurai"]
    with pytest.raises(ToolFailed, match="No wishlist item"):
        call("remove_from_wishlist", item_id=wish["id"])


def test_rest_api_sees_local_additions(data_dir, call):
    from fastapi.testclient import TestClient

    from bluray_collection.api import create_app

    call("add_to_collection", title="Aliens", barcode="786936904839")
    client = TestClient(create_app(data_dir=data_dir, api_key=""))
    movies = client.get("/movies", params={"q": "aliens"}).json()["items"]
    assert [m["sources"] for m in movies] == [["local additions"]]


def test_broken_additions_file_does_not_hide_exports(data_dir):
    (data_dir / "local").mkdir()
    (data_dir / "local" / "additions.json").write_text("{not json", encoding="utf-8")
    from bluray_collection.store import CollectionStore

    status = CollectionStore(data_dir).reload()
    assert status.total == 6
    assert status.sources[-1].kind == "local" and "Could not read it" in status.sources[-1].warnings[0]


def test_update_local_addition(call):
    entry = call("add_to_collection", title="Citizen Kane", studio="Criterion", comment="format not checked")["added"]
    updated = call("update_local_addition", addition_id=entry["id"], format="4k", barcode="715515298612",
                   clear=["comment"])
    assert updated["updated"] == {
        "id": entry["id"], "title": "Citizen Kane", "format": "4K Ultra HD", "studio": "Criterion",
        "upc": "715515298612", "ean": "0715515298612", "added_date": entry["added_date"],
    }
    assert updated["movie_id"] == "upc-715515298612"
    assert call("search_collection", query="citizen kane", formats=["4k"])["total"] == 1

    cleared = call("update_local_addition", addition_id=entry["id"], clear=["barcode", "studio"])["updated"]
    assert "upc" not in cleared and "ean" not in cleared and "studio" not in cleared

    with pytest.raises(ToolFailed, match="Nothing to change"):
        call("update_local_addition", addition_id=entry["id"])
    with pytest.raises(ToolFailed, match="No local addition"):
        call("update_local_addition", addition_id="add-nope", title="X")
    with pytest.raises(ToolFailed, match="Unknown format"):
        call("update_local_addition", addition_id=entry["id"], format="vhs")
