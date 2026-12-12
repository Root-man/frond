"""Issue #2: locations over MCP. One test per acceptance criterion."""

import pytest


async def call(mcp, tool, **args):
    result = await mcp.call_tool(tool, args)
    assert not result.is_error, result.content[0].text
    data = result.structured_content
    return data["result"] if list(data) == ["result"] else data


async def error(mcp, tool, **args) -> str:
    result = await mcp.call_tool(tool, args)
    assert result.is_error
    return result.content[0].text


async def names(mcp):
    return [loc["name"] for loc in await call(mcp, "list_locations")]


async def test_create_location(mcp):
    created = await call(mcp, "create_location", name="Living room shelf", light="lamp 07–23", humidity="40–60%")

    expected = {"name": "Living room shelf", "light": "lamp 07–23", "humidity": "40–60%", "notes": ""}
    assert created == expected
    assert await call(mcp, "list_locations") == [expected]


async def test_name_must_not_be_blank(mcp):
    assert "blank" in await error(mcp, "create_location", name="  ")

    assert await names(mcp) == []


async def test_duplicate_name_ignoring_case(mcp):
    await call(mcp, "create_location", name="Living room shelf")

    assert '"Living room shelf" already exists' in await error(mcp, "create_location", name="living room SHELF ")

    assert await names(mcp) == ["Living room shelf"]


async def test_list_is_sorted_and_excludes_deleted(mcp):
    for name in ["Bathroom", "Attic", "Cellar"]:
        await call(mcp, "create_location", name=name)
    await call(mcp, "delete_location", name="Cellar")

    assert await names(mcp) == ["Attic", "Bathroom"]


async def test_get_by_name(mcp):
    await call(mcp, "create_location", name="Living room shelf", light="lamp", humidity="50%", notes="cozy")

    assert await call(mcp, "get_location", name="living room shelf") == {
        "name": "Living room shelf",
        "light": "lamp",
        "humidity": "50%",
        "notes": "cozy",
    }


async def test_unknown_name(mcp):
    await call(mcp, "create_location", name="Attic")
    await call(mcp, "create_location", name="Bathroom")

    assert 'No location named "Kitchen". Existing: Attic, Bathroom.' in await error(mcp, "get_location", name="Kitchen")


async def test_partial_update(mcp):
    await call(mcp, "create_location", name="Attic", light="north window", humidity="dry")

    updated = await call(mcp, "update_location", name="Attic", humidity="50%")

    assert (updated["light"], updated["humidity"]) == ("north window", "50%")


async def test_clear_a_field(mcp):
    await call(mcp, "create_location", name="Attic", notes="drafty in winter")

    assert (await call(mcp, "update_location", name="Attic", notes=""))["notes"] == ""


async def test_rename(mcp):
    await call(mcp, "create_location", name="Shelf", light="lamp")

    await call(mcp, "update_location", name="Shelf", new_name="Living room shelf")

    assert (await call(mcp, "get_location", name="Living room shelf"))["light"] == "lamp"
    assert "No location named" in await error(mcp, "get_location", name="Shelf")


async def test_rename_onto_an_existing_name(mcp):
    attic = await call(mcp, "create_location", name="Attic", light="dark")
    bathroom = await call(mcp, "create_location", name="Bathroom", light="bright")

    assert '"Bathroom" already exists' in await error(mcp, "update_location", name="Attic", new_name="bathroom")

    assert await call(mcp, "list_locations") == [attic, bathroom]


async def test_soft_delete(mcp, db):
    await call(mcp, "create_location", name="Attic")

    deleted = await call(mcp, "delete_location", name="Attic")

    assert deleted["name"] == "Attic"
    assert await names(mcp) == []
    assert "No location named" in await error(mcp, "get_location", name="Attic")
    assert await db.fetchval("SELECT deleted_at IS NOT NULL FROM location WHERE name = 'Attic'")


async def test_name_reusable_after_delete(mcp, db):
    await call(mcp, "create_location", name="Attic")
    await call(mcp, "delete_location", name="Attic")

    await call(mcp, "create_location", name="Attic")

    assert await names(mcp) == ["Attic"]
    assert await db.fetchval("SELECT count(*) FROM location WHERE name = 'Attic'") == 2


@pytest.mark.parametrize("tool", ["update_location", "delete_location"])
async def test_unknown_name_on_update_and_delete(mcp, tool):
    assert "There are no locations yet." in await error(mcp, tool, name="Kitchen")


async def test_delete_waits_for_a_plant_being_moved_in(app, mcp, db):
    """A plant placed in the location while delete_location runs must make the delete refuse, not be orphaned."""
    import asyncio
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon")
    moving = db.transaction()
    await moving.start()
    # What update_plant does inside its transaction: lock the location (plants.location_id), then move the plant in.
    shelf = await db.fetchval("SELECT id FROM location WHERE name = 'Shelf' FOR SHARE")

    delete = asyncio.create_task(mcp.call_tool("delete_location", {"name": "Shelf"}))
    await asyncio.sleep(0.3)
    assert not delete.done()  # waiting for the lock
    await db.execute("UPDATE plant SET location_id = $1", shelf)
    await moving.commit()
    result = await delete

    assert result.is_error and "still has plants: Dragon" in result.content[0].text
    assert await names(mcp) == ["Shelf"]
