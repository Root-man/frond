"""Issue #3: plants over MCP. One test per acceptance criterion."""

from test_locations import call, error


async def names(mcp, **args):
    return [plant["name"] for plant in await call(mcp, "list_plants", **args)]


async def test_create_plant_in_a_location(mcp):
    await call(mcp, "create_location", name="Living room shelf")

    created = await call(
        mcp, "create_plant", name="Dragon", location="living room shelf", species="Dracaena 'Magenta'",
        pot="30 cm, no drainage hole", size="50 cm", health="excellent",
    )

    assert created == {
        "name": "Dragon",
        "location": "Living room shelf",
        "species": "Dracaena 'Magenta'",
        "pot": "30 cm, no drainage hole",
        "size": "50 cm",
        "health": "excellent",
        "notes": "",
        "photo_id": None,
    }


async def test_create_plant_without_a_location(mcp):
    created = await call(mcp, "create_plant", name="Fern")

    assert created["location"] is None


async def test_unknown_location(mcp):
    await call(mcp, "create_location", name="Attic")

    assert 'No location named "Kitchen". Existing: Attic.' in await error(mcp, "create_plant", name="Fern", location="Kitchen")

    assert await names(mcp) == []


async def test_duplicate_name_ignoring_case(mcp):
    await call(mcp, "create_plant", name="Dragon")

    assert 'A plant named "Dragon" already exists' in await error(mcp, "create_plant", name="dragon")

    assert await names(mcp) == ["Dragon"]


async def test_list_all_plants(mcp):
    for name in ["Fern", "Dragon", "Cactus"]:
        await call(mcp, "create_plant", name=name)
    await call(mcp, "delete_plant", name="Cactus")

    assert await names(mcp) == ["Dragon", "Fern"]


async def test_list_by_location(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_location", name="Bathroom")
    await call(mcp, "create_plant", name="Dragon", location="Shelf")
    await call(mcp, "create_plant", name="Fern", location="Bathroom")
    await call(mcp, "create_plant", name="Ivy")

    assert await names(mcp, location="Shelf") == ["Dragon"]


async def test_list_by_unknown_location(mcp):
    assert 'No location named "Kitchen"' in await error(mcp, "list_plants", location="Kitchen")


async def test_get_by_name(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon", location="Shelf", species="Dracaena", pot="30 cm", size="50 cm",
               health="excellent", notes="likes the lamp")

    assert await call(mcp, "get_plant", name="DRAGON") == {
        "name": "Dragon",
        "location": "Shelf",
        "species": "Dracaena",
        "pot": "30 cm",
        "size": "50 cm",
        "health": "excellent",
        "notes": "likes the lamp",
        "photo_id": None,
        "journal": [],
        "schedules": [],
    }


async def test_move_to_another_location(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_location", name="Bathroom")
    before = await call(mcp, "create_plant", name="Dragon", location="Shelf", species="Dracaena", health="excellent")

    moved = await call(mcp, "update_plant", name="Dragon", location="Bathroom")

    assert moved == before | {"location": "Bathroom"}
    assert await call(mcp, "get_plant", name="Dragon") == moved | {"journal": [], "schedules": []}


async def test_unassign_location(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon", location="Shelf")

    await call(mcp, "update_plant", name="Dragon", location="")

    assert (await call(mcp, "get_plant", name="Dragon"))["location"] is None


async def test_rename_onto_an_existing_name(mcp):
    dragon = await call(mcp, "create_plant", name="Dragon", species="Dracaena")
    fern = await call(mcp, "create_plant", name="Fern", species="Nephrolepis")

    assert '"Dragon" already exists' in await error(mcp, "update_plant", name="Fern", new_name="Dragon")

    assert await call(mcp, "list_plants") == [dragon, fern]


async def test_soft_delete(mcp, db):
    await call(mcp, "create_plant", name="Dragon")

    assert (await call(mcp, "delete_plant", name="Dragon"))["name"] == "Dragon"

    assert await names(mcp) == []
    assert 'No plant named "Dragon". There are no plants yet.' in await error(mcp, "get_plant", name="Dragon")
    assert await db.fetchval("SELECT deleted_at IS NOT NULL FROM plant WHERE name = 'Dragon'")
    await call(mcp, "create_plant", name="Dragon")
    assert await names(mcp) == ["Dragon"]


async def test_location_with_plants_cannot_be_deleted(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon", location="Shelf")

    assert "Dragon" in await error(mcp, "delete_location", name="Shelf")

    assert (await call(mcp, "get_location", name="Shelf"))["name"] == "Shelf"


async def test_location_with_only_deleted_plants_can_be_deleted(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon", location="Shelf")
    await call(mcp, "delete_plant", name="Dragon")

    await call(mcp, "delete_location", name="Shelf")

    assert await call(mcp, "list_locations") == []


async def test_names_without_control_characters_and_short(mcp):
    await call(mcp, "create_location", name="Shelf")

    assert "line breaks" in await error(mcp, "create_plant", name="Evil\nname")
    assert "line breaks" in await error(mcp, "create_location", name="Tab\there")
    assert "line breaks" in await error(mcp, "update_location", name="Shelf", new_name="A\rB")
    assert "at most 50 characters" in await error(mcp, "create_plant", name="A" * 51)
    assert await call(mcp, "create_plant", name="👩‍🌾 " + "A" * 46)  # emoji joiners are not control characters
    assert await names(mcp) == ["👩‍🌾 " + "A" * 46]


async def test_duplicate_name_in_a_location(mcp):
    """create_plant and update_plant run in a transaction now; the duplicate-name answer must survive its abort."""
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon", location="Shelf")
    await call(mcp, "create_plant", name="Fern", location="Shelf")

    assert 'A plant named "Dragon" already exists.' in await error(mcp, "create_plant", name="dragon", location="Shelf")
    assert 'A plant named "Dragon" already exists.' in await error(mcp, "update_plant", name="Fern", new_name="DRAGON")
