from collections.abc import Callable
from datetime import datetime
from html import escape
from itertools import groupby

import asyncpg
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from frond.config import Config
from frond.locations import ALIVE
from frond.schedules import select

EMOJI = {
    "water": "💧", "mist": "🌫️", "clean": "🧽", "fertilize": "🧪", "repot": "🪴",
    "prune": "✂️", "rotate": "🔄", "inspect": "🔍", "other": "📝",
}


async def send(bot: Bot, pool: asyncpg.Pool, config: Config, clock: Callable[[], datetime]) -> None:
    """Send one message listing every task due today or overdue, grouped by location, with ✅/⏭ per task.
    shortcut: one message holds about 50 tasks (4096 characters, ~100 buttons); split by location if that is reached."""
    today = clock().astimezone(config.tz).date()
    rows = await pool.fetch(
        f"""{select()} WHERE s.{ALIVE} AND p.{ALIVE} AND s.next_due <= $1 AND $1 <= s.ends_on
        ORDER BY lower(l.name) NULLS LAST, lower(p.name), s.action, s.id""",
        today,
    )
    if not rows:
        return
    groups, keyboard = [], []
    for location, tasks in groupby(rows, lambda r: r["location"]):
        lines = [f"🌿 {escape(location or 'No location', quote=False)}"]
        for r in tasks:
            emoji, late = EMOJI[r["action"]], (today - r["next_due"]).days
            line = f"{emoji} {r['action'].capitalize()} {escape(r['plant'], quote=False)}"
            lines.append(line + (f" ({late} day{'s' * (late > 1)} late)" if late else ""))
            due = f"{r['id']}:{r['next_due']:%Y%m%d}"
            keyboard.append([
                InlineKeyboardButton(f"✅ {emoji} {r['plant']}", callback_data=f"d:{due}"),
                InlineKeyboardButton("⏭", callback_data=f"s:{due}"),
            ])
        groups.append("\n".join(lines))
    await bot.send_message(
        config.telegram_chat_id, "\n\n".join(groups), parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
