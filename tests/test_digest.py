"""Issue #8: the daily Telegram digest. One test per acceptance criterion."""

import dataclasses
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from conftest import mcp_client
from test_locations import call

from frond.app import create_app


async def run_digest(app):
    """Run the scheduled daily job, as the JobQueue would at FROND_NOTIFY_TIME."""
    [job] = app.telegram.job_queue.jobs()
    await job.run(app.telegram)


async def plant(mcp, name, location=None):
    if location and not [loc for loc in await call(mcp, "list_locations") if loc["name"] == location]:
        await call(mcp, "create_location", name=location)
    await call(mcp, "create_plant", name=name, **({"location": location} if location else {}))


async def schedule(mcp, plant, action="water", **args):
    return await call(mcp, "create_schedule", plant=plant, action=action, every_days=args.pop("every_days", 10), **args)


def lines(message):
    return message["text"].split("\n")


def buttons(message):
    return [[b["callback_data"] for b in row] for row in message["reply_markup"]["inline_keyboard"]]


async def test_nothing_due(app, mcp, bot):
    await plant(mcp, "Dragon")
    await schedule(mcp, "Dragon", next_due="2026-12-13")

    await run_digest(app)

    assert bot.sent == []


async def test_due_today(app, mcp, bot, config):
    await plant(mcp, "Dragon", "Living room shelf")
    id = (await schedule(mcp, "Dragon", next_due="2026-12-12"))["id"]

    await run_digest(app)

    [message] = bot.sent
    assert message["chat_id"] == config.telegram_chat_id
    assert message["parse_mode"] == "HTML"
    assert lines(message) == ["🌿 Living room shelf", "💧 Water Dragon"]
    assert buttons(message) == [[f"d:{id}:20261212", f"s:{id}:20261212"]]
    assert [b["text"] for b in message["reply_markup"]["inline_keyboard"][0]] == ["✅ 💧 Dragon", "⏭"]


async def test_overdue(app, mcp, bot):
    await plant(mcp, "Fern", "Bathroom")
    await schedule(mcp, "Fern", "mist", next_due="2026-12-09")

    await run_digest(app)

    assert lines(bot.sent[0])[1] == "🌫️ Mist Fern (3 days late)"


async def test_grouping_and_order(app, mcp, bot):
    await plant(mcp, "Ivy")
    await plant(mcp, "Dragon", "Shelf")
    await plant(mcp, "Aloe", "Shelf")
    await plant(mcp, "Fern", "Bathroom")
    ids = {}
    for name, action in [("Ivy", "inspect"), ("Dragon", "water"), ("Aloe", "water"), ("Fern", "mist"), ("Aloe", "rotate")]:
        ids[name, action] = (await schedule(mcp, name, action))["id"]

    await run_digest(app)

    [message] = bot.sent
    assert message["text"] == (
        "🌿 Bathroom\n🌫️ Mist Fern\n\n"
        "🌿 Shelf\n🔄 Rotate Aloe\n💧 Water Aloe\n💧 Water Dragon\n\n"
        "🌿 No location\n🔍 Inspect Ivy"
    )
    order = [("Fern", "mist"), ("Aloe", "rotate"), ("Aloe", "water"), ("Dragon", "water"), ("Ivy", "inspect")]
    assert [row[0] for row in buttons(message)] == [f"d:{ids[key]}:20261212" for key in order]


async def test_not_due_ended_or_deleted_is_left_out(app, mcp, bot, clock):
    for name in ["Later", "Ended", "Deleted schedule", "Deleted plant"]:
        await plant(mcp, name)
    await schedule(mcp, "Later", next_due="2026-12-13")
    clock.at = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    await schedule(mcp, "Ended", next_due="2026-11-20", ends_on="2026-11-30")
    clock.at = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    await call(mcp, "delete_schedule", id=(await schedule(mcp, "Deleted schedule"))["id"])
    await schedule(mcp, "Deleted plant")
    await call(mcp, "delete_plant", name="Deleted plant")

    await run_digest(app)

    assert bot.sent == []


async def test_names_are_escaped(app, mcp, bot):
    await plant(mcp, "<b>Tom & Jerry</b>", "Kids' <room>")
    await schedule(mcp, "<b>Tom & Jerry</b>")

    await run_digest(app)

    assert lines(bot.sent[0]) == ["🌿 Kids' &lt;room&gt;", "💧 Water &lt;b&gt;Tom &amp; Jerry&lt;/b&gt;"]


async def test_scheduled_daily_at_notify_time_in_frond_tz(app, config):
    assert (config.notify_time, config.tz) == (time(18, 0), ZoneInfo("Europe/Tallinn"))

    await app.telegram.start()
    try:
        [job] = app.telegram.job_queue.jobs()
        assert job.name == "digest"
        assert str(job.trigger) == "cron[day_of_week='sun,mon,tue,wed,thu,fri,sat', hour='18', minute='0', second='0']"
        assert job.trigger.timezone == ZoneInfo("Europe/Tallinn")
        assert job.next_t.astimezone(ZoneInfo("Europe/Tallinn")).time() == time(18, 0)
    finally:
        await app.telegram.stop()


async def test_today_is_in_frond_tz(db, config, clock, bot):
    config = dataclasses.replace(config, tz=ZoneInfo("Pacific/Kiritimati"))  # UTC+14
    clock.at = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)  # 02:00 on 13 Dec in Kiritimati

    async with create_app(config, clock, bot) as app:
        async with mcp_client(app) as mcp:
            await plant(mcp, "Dragon")
            await schedule(mcp, "Dragon", next_due="2026-12-13")

        await run_digest(app)

    assert lines(bot.sent[0]) == ["🌿 No location", "💧 Water Dragon"]
