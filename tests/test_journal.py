"""Issue #4: the plant journal over MCP. One test per acceptance criterion."""

from datetime import UTC, datetime

from test_locations import call, error


async def journal(mcp, plant):
    return (await call(mcp, "get_plant", name=plant))["journal"]


async def test_add_an_entry(mcp, clock):
    await call(mcp, "create_plant", name="Dragon")
    clock.at = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)

    entry = await call(mcp, "add_journal_entry", plant="dragon", text="Two yellow leaves at the bottom")

    assert entry == {"written_at": "2026-12-12T10:00:00Z", "text": "Two yellow leaves at the bottom", "photo_id": None}


async def test_journal_in_get_plant_newest_first(mcp, clock):
    await call(mcp, "create_plant", name="Dragon")
    clock.at = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
    await call(mcp, "add_journal_entry", plant="Dragon", text="A")
    clock.at = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)
    await call(mcp, "add_journal_entry", plant="Dragon", text="B")

    assert await journal(mcp, "Dragon") == [
        {"written_at": "2026-12-05T09:00:00Z", "text": "B", "photo_id": None},
        {"written_at": "2026-12-01T09:00:00Z", "text": "A", "photo_id": None},
    ]


async def test_empty_journal(mcp):
    await call(mcp, "create_plant", name="Fern")

    assert await journal(mcp, "Fern") == []


async def test_unknown_plant(mcp, db):
    assert 'No plant named "Cactus"' in await error(mcp, "add_journal_entry", plant="Cactus", text="New shoot")

    assert await db.fetchval("SELECT count(*) FROM journal") == 0


async def test_deleted_plant(mcp, db):
    await call(mcp, "create_plant", name="Ivy")
    await call(mcp, "delete_plant", name="Ivy")

    assert 'No plant named "Ivy"' in await error(mcp, "add_journal_entry", plant="Ivy", text="New shoot")

    assert await db.fetchval("SELECT count(*) FROM journal") == 0


async def test_blank_text(mcp):
    await call(mcp, "create_plant", name="Dragon")

    assert "blank" in await error(mcp, "add_journal_entry", plant="Dragon", text="   ")

    assert await journal(mcp, "Dragon") == []


async def test_journal_is_per_plant(mcp):
    await call(mcp, "create_plant", name="Dragon")
    await call(mcp, "create_plant", name="Fern")
    await call(mcp, "add_journal_entry", plant="Dragon", text="New shoot")

    assert await journal(mcp, "Fern") == []
    assert len(await journal(mcp, "Dragon")) == 1
