"""Issue #5: schedules over MCP. One test per acceptance criterion."""

from datetime import UTC, datetime

import pytest
from test_locations import call, error


async def water(mcp, plant="Dragon", **args):
    return await call(mcp, "create_schedule", plant=plant, action=args.pop("action", "water"),
                      every_days=args.pop("every_days", 10), **args)


def listed(*schedules):
    """Schedules as list_schedules returns them when they have never been pressed."""
    return [s | {"log": []} for s in schedules]


async def count(db):
    return await db.fetchval("SELECT count(*) FROM schedule")


@pytest.fixture
async def dragon(mcp):
    await call(mcp, "create_location", name="Shelf")
    await call(mcp, "create_plant", name="Dragon", location="Shelf")


async def test_create_with_defaults(mcp, clock, dragon):
    clock.at = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)  # 10:00 in Tallinn

    created = await call(mcp, "create_schedule", plant="Dragon", action="water", every_days=10)

    assert created == {
        "id": 1, "plant": "Dragon", "location": "Shelf", "action": "water", "every_days": 10,
        "next_due": "2026-12-12", "ends_on": "2027-02-28", "notes": "", "active": True,
    }


@pytest.mark.parametrize("next_due, ends_on", [
    ("2026-12-20", "2027-02-28"),
    ("2027-03-01", "2027-05-31"),
    ("2027-06-15", "2027-08-31"),
    ("2027-09-01", "2027-11-30"),
])
async def test_default_ends_on_follows_the_season_of_next_due(mcp, dragon, next_due, ends_on):
    assert (await water(mcp, next_due=next_due))["ends_on"] == ends_on


async def test_leap_year(mcp, clock, dragon):
    clock.at = datetime(2028, 1, 10, 12, 0, tzinfo=UTC)

    assert (await water(mcp))["ends_on"] == "2028-02-29"


async def test_today_is_in_frond_tz(mcp, clock, dragon):
    clock.at = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)  # 00:30 on 13 Dec in Tallinn

    assert (await water(mcp))["next_due"] == "2026-12-13"


async def test_explicit_dates(mcp, dragon):
    created = await call(mcp, "create_schedule", plant="Dragon", action="mist", every_days=3,
                         next_due="2026-12-15", ends_on="2027-01-31", notes="morning")

    assert created | {"id": None} == {
        "id": None, "plant": "Dragon", "location": "Shelf", "action": "mist", "every_days": 3,
        "next_due": "2026-12-15", "ends_on": "2027-01-31", "notes": "morning", "active": True,
    }


@pytest.mark.parametrize("every_days", [0, -3])
async def test_invalid_every_days(mcp, db, dragon, every_days):
    assert "greater than or equal to 1" in await error(mcp, "create_schedule", plant="Dragon", action="water",
                                                       every_days=every_days)

    assert await count(db) == 0


async def test_unknown_action(mcp, db, dragon):
    message = await error(mcp, "create_schedule", plant="Dragon", action="sing", every_days=3)

    for action in ["water", "mist", "clean", "fertilize", "repot", "prune", "rotate", "inspect", "other"]:
        assert f"'{action}'" in message
    assert await count(db) == 0


@pytest.mark.parametrize("dates, message", [
    ({"ends_on": "2026-12-11"}, "must not be before today"),
    ({"next_due": "2027-01-10", "ends_on": "2027-01-05"}, "must not be after ends_on"),
])
async def test_invalid_dates(mcp, db, dragon, dates, message):
    assert message in await error(mcp, "create_schedule", plant="Dragon", action="water", every_days=3, **dates)

    assert await count(db) == 0


async def test_unknown_or_deleted_plant(mcp, db):
    await call(mcp, "create_plant", name="Ivy")
    await call(mcp, "delete_plant", name="Ivy")

    assert 'No plant named "Cactus"' in await error(mcp, "create_schedule", plant="Cactus", action="water", every_days=3)
    assert 'No plant named "Ivy"' in await error(mcp, "create_schedule", plant="Ivy", action="water", every_days=3)
    assert await count(db) == 0


async def test_list_by_plant_and_all(mcp, dragon):
    await call(mcp, "create_plant", name="Fern")
    fern_water = await water(mcp, "Fern")
    fern_mist = await water(mcp, "Fern", action="mist")
    dragon_water = await water(mcp, "Dragon")

    assert await call(mcp, "list_schedules", plant="fern") == listed(fern_mist, fern_water)
    assert await call(mcp, "list_schedules") == listed(dragon_water, fern_mist, fern_water)


async def test_ended_schedules_hidden_by_default(mcp, clock, dragon):
    ended = await water(mcp, ends_on="2026-12-12")
    running = await water(mcp, ends_on="2027-01-13")
    clock.at = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

    assert await call(mcp, "list_schedules") == listed(running)
    assert await call(mcp, "list_schedules", include_ended=True) == listed(ended | {"active": False}, running)


async def test_deleted_plants_schedules_hidden(mcp, dragon):
    await water(mcp)
    await call(mcp, "delete_plant", name="Dragon")

    assert await call(mcp, "list_schedules", include_ended=True) == []


async def test_get_plant_includes_active_schedules(mcp, clock, dragon):
    await water(mcp, ends_on="2026-12-12")
    running = await water(mcp, ends_on="2027-01-13")
    clock.at = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)

    assert (await call(mcp, "get_plant", name="Dragon"))["schedules"] == [running]


async def test_update(mcp, dragon):
    before = await water(mcp, every_days=10, notes="")

    updated = await call(mcp, "update_schedule", id=before["id"], notes="let top 3 cm dry", ends_on="2027-01-31")

    assert updated == before | {"notes": "let top 3 cm dry", "ends_on": "2027-01-31"}
    assert await call(mcp, "list_schedules") == listed(updated)


async def test_update_with_invalid_values(mcp, dragon):
    before = await water(mcp, next_due="2027-01-10")

    assert "must not be after ends_on" in await error(mcp, "update_schedule", id=before["id"], next_due="2027-03-01")
    assert "must not be before today" in await error(mcp, "update_schedule", id=before["id"], ends_on="2026-12-11")

    assert await call(mcp, "list_schedules") == listed(before)


async def test_delete(mcp, db, dragon):
    schedule = await water(mcp)

    assert await call(mcp, "delete_schedule", id=schedule["id"]) == schedule

    assert await call(mcp, "list_schedules", include_ended=True) == []
    assert "No schedule with id" in await error(mcp, "update_schedule", id=schedule["id"], every_days=5)
    assert "No schedule with id" in await error(mcp, "delete_schedule", id=schedule["id"])
    assert await db.fetchval("SELECT deleted_at IS NOT NULL FROM schedule")


async def test_unknown_id(mcp):
    assert "No schedule with id 999." in await error(mcp, "update_schedule", id=999, every_days=5)


# Review fixes: bounded values, dates checked only where given, schedules of deleted plants.


@pytest.mark.parametrize("args, message", [
    ({"every_days": 367}, "less than or equal to 366"),
    ({"every_days": 2_000_000_000}, "less than or equal to 366"),
    ({"next_due": "9999-12-31"}, "should be less than 9000-01-01"),
    ({"ends_on": "9000-01-01"}, "should be less than 9000-01-01"),
])
async def test_out_of_range_values(mcp, db, dragon, args, message):
    assert message in await error(mcp, "create_schedule", plant="Dragon", action="water", **{"every_days": 10} | args)
    assert await count(db) == 0


@pytest.mark.parametrize("tool", ["update_schedule", "delete_schedule"])
async def test_id_out_of_range(mcp, dragon, tool):
    assert "less than or equal to 9223372036854775807" in await error(mcp, tool, id=2**63)


async def test_nul_byte_is_answered_as_invalid_input(mcp, db, dragon):
    assert "Invalid input" in await error(mcp, "create_schedule", plant="Dragon", action="water", every_days=3,
                                          notes="a\x00b")
    assert await count(db) == 0


async def test_new_every_days_may_land_after_ends_on(mcp, db, dragon):
    schedule = await water(mcp, every_days=3, next_due="2026-12-12", ends_on="2026-12-20")
    await db.execute("INSERT INTO care_log (schedule_id, at, skipped, \"by\") VALUES (1, '2026-12-12 10:00Z', false, 'Ann')")

    updated = await call(mcp, "update_schedule", id=schedule["id"], every_days=30)

    assert (updated["next_due"], updated["ends_on"]) == ("2027-01-11", "2026-12-20")


async def test_ended_schedule_can_be_edited(mcp, clock, dragon):
    schedule = await water(mcp, next_due="2026-12-12", ends_on="2026-12-13")
    clock.at = datetime(2026, 12, 20, 12, tzinfo=UTC)

    updated = await call(mcp, "update_schedule", id=schedule["id"], notes="was too often")
    revived = await call(mcp, "update_schedule", id=schedule["id"], ends_on="2027-02-28")

    assert (updated["notes"], updated["active"]) == ("was too often", False)
    assert revived["active"]


async def test_schedules_of_deleted_plants_are_gone(mcp, dragon):
    schedule = await water(mcp)
    await call(mcp, "delete_plant", name="Dragon")

    assert "No schedule with id" in await error(mcp, "update_schedule", id=schedule["id"], every_days=5)
    assert "No schedule with id" in await error(mcp, "delete_schedule", id=schedule["id"])
