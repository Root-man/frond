"""Photos: sent in Telegram, stored as journal entries, read over MCP."""

import base64

import pytest
from test_locations import call, error


@pytest.fixture
async def send(app, mcp, bot, config):
    """Sends a photo to the chat with two plants, Dragon (id 1) and Fern (id 2); returns the bot's question, if any."""
    await call(mcp, "create_plant", name="Dragon")
    await call(mcp, "create_plant", name="Fern")

    async def send(caption=None, chat_id=config.telegram_chat_id, **kwargs):
        before = set(bot.messages)
        await bot.photo(app.telegram, chat_id, caption, **kwargs)
        return next(iter(set(bot.messages) - before), None)
    return send


@pytest.fixture
def press(app, bot, config):
    async def press(question, data, chat_id=config.telegram_chat_id):
        await bot.press(app.telegram, chat_id, question, data)
    return press


async def content(mcp, photo_id):
    result = await mcp.call_tool("get_photo", {"photo_id": photo_id})
    assert not result.is_error
    assert result.structured_content is None  # a second copy there would reach Claude as text
    [image] = result.content
    assert (image.type, image.mime_type) == ("image", "image/jpeg")
    return base64.b64decode(image.data)


async def count(db):
    return await db.fetchval("SELECT count(*) FROM journal"), await db.fetchval("SELECT count(*) FROM photo")


async def test_photo_is_saved_to_the_pressed_plant(send, press, mcp, bot):
    question = await send("two yellow leaves")

    [asked] = bot.sent
    assert asked["text"] == "Which plant?"
    keyboard = asked["reply_markup"].inline_keyboard
    assert [[(b.text, b.callback_data) for b in row] for row in keyboard] == [[("Dragon", "p:1"), ("Fern", "p:2")]]

    await press(question, "p:1")

    [edit] = bot.edited
    assert edit["text"] == "📷 Saved to Dragon"
    assert not edit.get("reply_markup")
    dragon = await call(mcp, "get_plant", name="Dragon")
    assert dragon["journal"] == [{"written_at": "2026-12-12T12:00:00Z", "text": "two yellow leaves", "photo_id": 1}]
    assert dragon["photo_id"] == 1
    assert await content(mcp, 1) == b"w1280"


async def test_photo_id_is_the_newest_photo(send, press, mcp):
    await press(await send(), "p:1")
    await press(await send(), "p:1")
    await call(mcp, "add_journal_entry", plant="Dragon", text="New shoot")

    assert [(e["text"], e["photo_id"]) for e in (await call(mcp, "get_plant", name="Dragon"))["journal"]] == [
        ("New shoot", None), ("", 2), ("", 1),
    ]
    assert [(p["name"], p["photo_id"]) for p in await call(mcp, "list_plants")] == [("Dragon", 2), ("Fern", None)]


async def test_largest_size_that_claude_can_receive(send, press, mcp):
    await press(await send(sizes=((90, 2_000), (1280, 700_000), (2560, 700_001))), "p:1")

    assert await content(mcp, 1) == b"w1280"


async def test_double_tap_saves_once(send, press, db, bot):
    question = await send()
    await press(question, "p:1")
    await press(question, "p:2")

    assert await count(db) == (1, 1)
    assert [a.get("text") for a in bot.answered] == [None, "already saved"]


async def test_deleted_plant(send, press, mcp, db, bot):
    question = await send()
    await call(mcp, "delete_plant", name="Dragon")

    await press(question, "p:1")
    assert [a["text"] for a in bot.answered] == ["gone"]
    assert await count(db) == (0, 0)

    await press(question, "p:2")  # the photo can still go to another plant
    assert await count(db) == (1, 1)


async def test_deleted_photo_message(send, press, db, bot):
    question = await send()
    del bot.messages[question]["reply_to_message"]

    await press(question, "p:1")

    assert [a["text"] for a in bot.answered] == ["photo is gone"]
    assert await count(db) == (0, 0)


async def test_other_chat(send, press, db, bot):
    assert await send(chat_id=999) is None

    await press(await send(), "p:1", chat_id=999)

    assert await count(db) == (0, 0)
    assert [a.get("text") for a in bot.answered] == [None]


async def test_no_plants(app, bot, config):
    await bot.photo(app.telegram, config.telegram_chat_id)

    [reply] = bot.sent
    assert "no plants yet" in reply["text"]


async def test_unknown_photo_or_photo_of_a_deleted_plant(send, press, mcp):
    await press(await send(), "p:1")
    await call(mcp, "delete_plant", name="Dragon")

    assert "No photo with id 1." in await error(mcp, "get_photo", photo_id=1)
    assert "No photo with id 7." in await error(mcp, "get_photo", photo_id=7)
    assert "Invalid input" in await error(mcp, "get_photo", photo_id=2**63)
