"""Issue #10: the season-end notice on Telegram. One test per acceptance criterion."""

from datetime import UTC, date, datetime

from test_digest import plant, run_digest, schedule
from test_locations import call


def on(clock, day):
    clock.at = datetime.combine(date.fromisoformat(day), datetime.min.time(), UTC).replace(hour=12)


async def ending(mcp, clock, plant, action, ends_on):
    """A schedule ending on `ends_on`, created that day, since ends_on must not be in the past."""
    on(clock, ends_on)
    return await schedule(mcp, plant, action, ends_on=ends_on)


async def test_season_end(app, mcp, bot, clock):
    await plant(mcp, "Fern")
    await plant(mcp, "Dragon")
    for name, action in [("Dragon", "water"), ("Fern", "water"), ("Fern", "mist")]:
        await ending(mcp, clock, name, action, "2027-02-28")
    on(clock, "2027-03-01")

    await run_digest(app)

    [message] = bot.sent
    assert message["text"] == "Winter schedules ended: Dragon (water), Fern (mist, water). Ask Claude for new ones."


async def test_season_names(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    headings = []
    for ends_on, today in [("2027-05-31", "2027-06-01"), ("2027-08-31", "2027-09-01"),
                           ("2027-11-30", "2027-12-01"), ("2028-02-29", "2028-03-01")]:
        await ending(mcp, clock, "Dragon", "water", ends_on)
        on(clock, today)
        await run_digest(app)
        headings.append(bot.sent[-1]["text"].split(" ")[0])

    assert headings == ["Spring", "Summer", "Autumn", "Winter"]


async def test_custom_end_date(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await ending(mcp, clock, "Dragon", "water", "2026-12-15")
    on(clock, "2026-12-16")

    await run_digest(app)

    assert bot.sent[0]["text"] == "Schedules ended: Dragon (water). Ask Claude for new ones."


async def test_nothing_ended(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    on(clock, "2027-02-27")
    await schedule(mcp, "Dragon", next_due="2027-02-28", ends_on="2027-02-28")
    on(clock, "2027-02-28")  # ends today: due, not ended

    await run_digest(app)

    [digest] = bot.sent
    assert digest["text"] == "🌿 No location\n💧 Water Dragon"


async def test_only_yesterday(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await ending(mcp, clock, "Dragon", "water", "2027-02-28")
    on(clock, "2027-03-02")

    await run_digest(app)

    assert bot.sent == []


async def test_deleted_excluded(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await plant(mcp, "Fern")
    id = (await ending(mcp, clock, "Dragon", "water", "2027-02-28"))["id"]
    await call(mcp, "delete_schedule", id=id)
    await ending(mcp, clock, "Fern", "water", "2027-02-28")
    await call(mcp, "delete_plant", name="Fern")
    on(clock, "2027-03-01")

    await run_digest(app)

    assert bot.sent == []


async def test_separate_from_the_digest_after_it(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await plant(mcp, "Fern")
    await ending(mcp, clock, "Dragon", "water", "2027-02-28")
    on(clock, "2027-03-01")
    await schedule(mcp, "Fern", "mist")

    await run_digest(app)

    digest, notice = bot.sent
    assert digest["text"] == "🌿 No location\n🌫️ Mist Fern"
    assert notice["text"] == "Winter schedules ended: Dragon (water). Ask Claude for new ones."
    assert "reply_markup" not in notice


async def test_duplicate_actions(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await ending(mcp, clock, "Dragon", "water", "2027-02-28")
    await ending(mcp, clock, "Dragon", "water", "2027-02-28")
    on(clock, "2027-03-01")

    await run_digest(app)

    assert bot.sent[0]["text"] == "Winter schedules ended: Dragon (water). Ask Claude for new ones."


async def test_left_out_when_already_replaced(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await plant(mcp, "Fern")
    for name in ("Dragon", "Fern"):
        await ending(mcp, clock, name, "water", "2027-02-28")
    await schedule(mcp, "Dragon", "water", next_due="2027-03-01")  # spring, made ahead in February
    await schedule(mcp, "Fern", "mist", next_due="2027-03-01")  # a different action replaces nothing
    on(clock, "2027-03-01")

    await run_digest(app)

    assert [m["text"] for m in bot.sent if "ended" in m["text"]] == [
        "Winter schedules ended: Fern (water). Ask Claude for new ones."
    ]


async def test_sent_when_the_digest_fails(app, mcp, bot, clock):
    await plant(mcp, "Dragon")
    await ending(mcp, clock, "Dragon", "water", "2027-02-28")
    await schedule(mcp, "Dragon", "mist", next_due="2027-02-28", ends_on="2027-03-31")  # due: the digest has a task
    on(clock, "2027-03-01")
    send = bot._do_post

    async def digest_rejected(endpoint, data, **kwargs):
        if endpoint == "sendMessage" and data.get("reply_markup"):
            raise RuntimeError("Bad Request: message is too long")
        return await send(endpoint, data, **kwargs)

    with bot._unfrozen():
        bot._do_post = digest_rejected
    await run_digest(app)

    assert [m["text"] for m in bot.sent] == ["Winter schedules ended: Dragon (water). Ask Claude for new ones."]
