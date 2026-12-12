"""Checks that the shared test harness itself works: later issues rely on it."""

from conftest import mcp_client
from telegram.ext import CallbackQueryHandler


async def test_mcp_client_calls_tools_through_the_asgi_app(app):
    @app.mcp.tool()
    def ping() -> str:
        return "pong"

    async with mcp_client(app) as client:
        result = await client.call_tool("ping", {})

    assert result.content[0].text == "pong"


async def test_fake_bot_records_messages_and_delivers_button_presses(app, bot, config):
    async def on_press(update, context):
        await update.callback_query.edit_message_text(f"pressed {update.callback_query.data} by {update.effective_user.first_name}")

    app.telegram.add_handler(CallbackQueryHandler(on_press))
    message = await app.telegram.bot.send_message(config.telegram_chat_id, "hello")

    await bot.press(app.telegram, config.telegram_chat_id, message.message_id, "done:1", user="Ilia")

    assert [m["text"] for m in bot.sent] == ["hello"]
    assert [(m["message_id"], m["text"]) for m in bot.edited] == [(message.message_id, "pressed done:1 by Ilia")]
