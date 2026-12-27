from collections.abc import Callable
from datetime import datetime

import asyncpg
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update

from frond.config import Config
from frond.locations import ALIVE, tool

MAX_BYTES = 700_000  # Claude apps are reported to cap a tool result at about 1 MB, and base64 adds a third


async def ask(update: Update, pool: asyncpg.Pool) -> None:
    """Answer a photo with "Which plant?" and a button per plant. The photo stays in Telegram until one is pressed.
    shortcut: Telegram allows about 100 buttons per message; ask by location first if there are ever that many plants."""
    plants = await pool.fetch(f"SELECT id, name FROM plant WHERE {ALIVE} ORDER BY lower(name)")
    if not plants:
        await update.message.reply_text("There are no plants yet. Ask Claude to add one.", do_quote=True)
        return
    buttons = [InlineKeyboardButton(p["name"], callback_data=f"p:{p['id']}") for p in plants]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    # The quote is what leads a press back to the photo, so it is needed in private chats too.
    await update.message.reply_text("Which plant?", reply_markup=InlineKeyboardMarkup(rows), do_quote=True)


async def save(
    update: Update, pool: asyncpg.Pool, config: Config, clock: Callable[[], datetime], saved: set[int],
) -> None:
    """Handle a plant's button (p:<plant_id>): add the photo to its journal, with the caption as the text.
    `saved` holds the questions already answered: a double tap must not add a second entry, as entries are permanent.
    Updates are processed one at a time, so checking it before the download is enough."""
    query = update.callback_query
    if update.effective_chat is None or update.effective_chat.id != config.telegram_chat_id:
        return await query.answer()
    question = query.message
    if question.message_id in saved:
        return await query.answer("already saved")
    message = getattr(question, "reply_to_message", None)  # absent too when the question is too old for the bot to read
    if message is None or not message.photo:
        return await query.answer("photo is gone")
    size = max((p for p in message.photo if (p.file_size or 0) <= MAX_BYTES), key=lambda p: p.width)
    jpeg = bytes(await (await size.get_file()).download_as_bytearray())
    name = await pool.fetchval(
        f"""WITH entry AS (
            INSERT INTO journal (plant_id, written_at, text)
            SELECT id, $2, $3 FROM plant WHERE id = $1 AND {ALIVE} RETURNING id, plant_id
        ), stored AS (INSERT INTO photo (journal_id, jpeg) SELECT id, $4 FROM entry)
        SELECT p.name FROM entry JOIN plant p ON p.id = entry.plant_id""",
        int(query.data.removeprefix("p:")), clock(), message.caption or "", jpeg,
    )
    if name is None:
        return await query.answer("gone")
    saved.add(question.message_id)
    await query.answer()
    await query.edit_message_text(f"📷 Saved to {name}")


def register(mcp: MCPServer, pool: asyncpg.Pool) -> None:
    @tool(mcp)
    async def get_photo(photo_id: int) -> Image:
        """Get one photo of a plant, by a photo_id from get_plant or list_plants. Photos are added in Telegram, not here."""
        jpeg = await pool.fetchval(
            f"""SELECT ph.jpeg FROM photo ph JOIN journal j ON j.id = ph.journal_id JOIN plant p ON p.id = j.plant_id
            WHERE ph.journal_id = $1 AND p.{ALIVE}""",
            photo_id,
        )
        if jpeg is None:
            raise ToolError(f"No photo with id {photo_id}.")
        return Image(data=jpeg, format="jpeg")
