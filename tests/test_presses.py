"""Issue #9: ✅/⏭ presses on the digest. One test per acceptance criterion."""

import asyncio
from datetime import UTC, datetime

import pytest
from test_digest import buttons, plant, run_digest, schedule
from test_locations import call

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)


@pytest.fixture
async def digest(app, mcp, bot):
    """A digest with Dragon (water, every 10 days, due today) and Fern (mist); returns press(data, user, **sender)."""
    await plant(mcp, "Dragon", "Shelf")
    await plant(mcp, "Fern", "Shelf")
    await schedule(mcp, "Dragon", every_days=10, next_due="2026-12-12")
    await schedule(mcp, "Fern", "mist", every_days=3, next_due="2026-12-12")
    await run_digest(app)
    [message_id] = bot.messages

    async def press(data, user="Ann", chat_id=app.config.telegram_chat_id, **sender):
        await bot.press(app.telegram, chat_id, message_id, data, user, **sender)

    return press


async def log(db):
    return [dict(r) for r in await db.fetch('SELECT schedule_id, at, skipped, "by" FROM care_log ORDER BY id')]


async def next_due(db, id=1):
    return str(await db.fetchval("SELECT next_due FROM schedule WHERE id = $1", id))


async def test_done(digest, db, bot):
    await digest("d:1:20261212", "Ann", last_name="Lee")

    assert await log(db) == [{"schedule_id": 1, "at": NOW, "skipped": False, "by": "Ann Lee"}]
    assert await next_due(db) == "2026-12-22"
    [edit] = bot.edited
    assert edit["parse_mode"] == "HTML"
    assert edit["text"] == "🌿 Shelf\n<s>💧 Water Dragon</s>\n🌫️ Mist Fern"
    assert buttons(edit) == [["d:2:20261212", "s:2:20261212"]]
    assert [a.get("text") for a in bot.answered] == [None]


async def test_skip(digest, db):
    await digest("s:1:20261212")

    assert [e["skipped"] for e in await log(db)] == [True]
    assert await next_due(db) == "2026-12-22"


async def test_late_press_counts_from_the_press_date(app, mcp, bot, db):
    await plant(mcp, "Dragon")
    await schedule(mcp, "Dragon", every_days=10, next_due="2026-12-09")
    await run_digest(app)

    [message_id] = bot.messages

    await bot.press(app.telegram, app.config.telegram_chat_id, message_id, "d:1:20261209")

    assert await next_due(db) == "2026-12-22"


async def test_press_date_is_in_frond_tz(digest, db, clock):
    clock.at = datetime(2026, 12, 12, 22, 30, tzinfo=UTC)  # 00:30 on 13 Dec in Tallinn

    await digest("d:1:20261212")

    assert await next_due(db) == "2026-12-23"


@pytest.mark.parametrize("again", ["d:1:20261212", "s:1:20261212"])
async def test_second_press_changes_nothing(digest, db, bot, again):
    await digest("d:1:20261212")

    await digest(again, "Bob")

    assert len(await log(db)) == 1
    assert await next_due(db) == "2026-12-22"
    assert len(bot.edited) == 1
    assert [a.get("text") for a in bot.answered] == [None, "no longer due"]


async def test_concurrent_presses(digest, db):
    await asyncio.gather(digest("d:1:20261212", "Ann"), digest("s:1:20261212", "Bob"))

    assert len(await log(db)) == 1
    assert await next_due(db) == "2026-12-22"


@pytest.mark.parametrize("delete", [
    lambda mcp: call(mcp, "delete_schedule", id=1),
    lambda mcp: call(mcp, "delete_plant", name="Dragon"),
])
async def test_deleted_schedule_or_plant(digest, mcp, db, bot, delete):
    await delete(mcp)

    await digest("d:1:20261212")

    assert [a["text"] for a in bot.answered] == ["gone"]
    assert await log(db) == []
    [edit] = bot.edited
    assert buttons(edit) == [["d:2:20261212", "s:2:20261212"]]
    # The gone line is struck through too, so later presses still find their lines.
    assert edit["text"] == "🌿 Shelf\n<s>💧 Water Dragon</s>\n🌫️ Mist Fern"

    await digest("d:2:20261212")

    assert bot.edited[-1]["text"] == "🌿 Shelf\n<s>💧 Water Dragon</s>\n<s>🌫️ Mist Fern</s>"


async def test_other_chat(digest, db, bot):
    await digest("d:1:20261212", chat_id=999)

    assert await log(db) == []
    assert await next_due(db) == "2026-12-12"
    assert bot.edited == []
    assert [a.get("text") for a in bot.answered] == [None]


async def test_username_fallback(digest, db):
    await digest("d:1:20261212", "", username="ann_l")

    assert [e["by"] for e in await log(db)] == ["@ann_l"]


async def test_log_in_list_schedules(digest, mcp, clock):
    for day in range(12, 19):
        clock.at = datetime(2026, 12, day, 12, 0, tzinfo=UTC)
        await digest(f"{'ds'[day % 2]}:2:202612{day}", f"User {day}")
        await call(mcp, "update_schedule", id=2, next_due=f"2026-12-{day + 1}")  # due again for the next press

    [dragon, fern] = await call(mcp, "list_schedules")

    assert dragon["log"] == []
    assert fern["log"] == [
        {"at": f"2026-12-{day}T12:00:00Z", "skipped": day % 2 == 1, "by": f"User {day}"} for day in range(18, 13, -1)
    ]


async def test_every_days_changes_from_the_last_press(digest, mcp, clock):
    clock.at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    await digest("d:1:20261212")  # pressed on 2026-12-10: next_due 2026-12-20
    clock.at = NOW

    assert (await call(mcp, "update_schedule", id=1, every_days=5))["next_due"] == "2026-12-15"


async def test_every_days_change_without_a_press(digest, mcp):
    assert (await call(mcp, "update_schedule", id=1, every_days=5))["next_due"] == "2026-12-12"


async def test_explicit_next_due_wins(digest, mcp, clock):
    clock.at = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    await digest("d:1:20261212")
    clock.at = NOW

    assert (await call(mcp, "update_schedule", id=1, every_days=5, next_due="2026-12-30"))["next_due"] == "2026-12-30"


async def test_overdue_line_pressed_in_another_digest(app, mcp, bot, db, clock):
    """An overdue task is in every day's digest; done from one, its line in the other is struck on press."""
    from datetime import timedelta
    await plant(mcp, "Dragon")
    await schedule(mcp, "Dragon", every_days=10, next_due="2026-12-12")
    await run_digest(app)
    clock.at += timedelta(days=1)
    await run_digest(app)
    yesterday, today = bot.messages
    chat = app.config.telegram_chat_id

    await bot.press(app.telegram, chat, yesterday, "d:1:20261212", "Ann")
    await bot.press(app.telegram, chat, today, "d:1:20261212", "Bob")

    assert [e["by"] for e in await log(db)] == ["Ann"]
    assert [a.get("text") for a in bot.answered] == [None, "no longer due"]
    assert bot.edited[-1]["text"] == "🌿 No location\n<s>💧 Water Dragon (1 day late)</s>"
    assert buttons(bot.edited[-1]) == []
