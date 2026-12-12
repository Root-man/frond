from collections.abc import Callable
from datetime import datetime, timedelta
from html import escape
from itertools import groupby

import asyncpg
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode

from frond.config import Config
from frond.locations import ALIVE
from frond.schedules import season_end, select

EMOJI = {
    "water": "💧", "mist": "🌫️", "clean": "🧽", "fertilize": "🧪", "repot": "🪴",
    "prune": "✂️", "rotate": "🔄", "inspect": "🔍", "other": "📝",
}
SEASONS = {2: "Winter", 5: "Spring", 8: "Summer", 11: "Autumn"}  # by the month of the season's last day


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


async def notice(bot: Bot, pool: asyncpg.Pool, config: Config, clock: Callable[[], datetime]) -> None:
    """Send one plain message naming the plants and actions whose schedules ended yesterday, if any.
    A schedule already followed by one for the same plant and action (made ahead of the season) is left out."""
    yesterday = clock().astimezone(config.tz).date() - timedelta(days=1)
    rows = await pool.fetch(
        f"""SELECT p.name, string_agg(DISTINCT s.action, ', ' ORDER BY s.action) AS actions
        FROM schedule s JOIN plant p ON p.id = s.plant_id WHERE s.{ALIVE} AND p.{ALIVE} AND s.ends_on = $1
        AND NOT EXISTS (
            SELECT 1 FROM schedule n WHERE n.plant_id = s.plant_id AND n.action = s.action AND n.{ALIVE} AND n.ends_on > $1
        )
        GROUP BY p.id ORDER BY lower(p.name)""",
        yesterday,
    )
    if not rows:
        return
    heading = f"{SEASONS[yesterday.month]} schedules" if season_end(yesterday) == yesterday else "Schedules"
    plants = ", ".join(f"{r['name']} ({r['actions']})" for r in rows)
    await bot.send_message(config.telegram_chat_id, f"{heading} ended: {plants}. Ask Claude for new ones.")


async def press(update: Update, pool: asyncpg.Pool, config: Config, clock: Callable[[], datetime]) -> None:
    """Handle ✅ (d:<schedule_id>:<YYYYMMDD next_due>) or ⏭ (s:…): log it, move the schedule, strike the line through.
    Only the press whose next_due still matches moves the schedule, so repeated or concurrent presses log once.
    A line that no longer matches (pressed in another digest, or rescheduled) is struck too, answered "no longer due"."""
    query = update.callback_query
    if update.effective_chat is None or update.effective_chat.id != config.telegram_chat_id:
        return await query.answer()
    kind, id, due = query.data.split(":")
    now = clock()
    async with pool.acquire() as conn:
        logged = await conn.fetchval(
            f"""WITH moved AS (
                UPDATE schedule s SET next_due = $3::date + s.every_days FROM plant p
                WHERE s.id = $1 AND s.next_due = $2 AND p.id = s.plant_id AND s.{ALIVE} AND p.{ALIVE} RETURNING s.id
            ) INSERT INTO care_log (schedule_id, at, skipped, "by") SELECT id, $4, $5, $6 FROM moved RETURNING id""",
            int(id), datetime.strptime(due, "%Y%m%d").date(), now.astimezone(config.tz).date(), now, kind == "s",
            query.from_user.full_name or f"@{query.from_user.username}",
        )
        gone = not logged and not await conn.fetchval(
            f"SELECT 1 FROM schedule s JOIN plant p ON p.id = s.plant_id WHERE s.id = $1 AND s.{ALIVE} AND p.{ALIVE}",
            int(id),
        )
    await query.answer(None if logged else "gone" if gone else "no longer due")
    await strike(query)


async def strike(query) -> None:
    """Strike the pressed task's line through and remove its keyboard row. Struck lines are left out of the count,
    so the line of keyboard row i is the i-th task line not struck through yet; gone lines are struck too, to keep that."""
    message = query.message
    keyboard = message.reply_markup.inline_keyboard if message.reply_markup else ()
    row = next((i for i, r in enumerate(keyboard) if query.data in (b.callback_data for b in r)), None)
    if row is None:  # a stale client's press on a line already struck
        return
    lines = message.text_html.split("\n")
    open_lines = [i for i, line in enumerate(lines) if line and not line.startswith(("🌿", "<s>"))]
    lines[open_lines[row]] = f"<s>{lines[open_lines[row]]}</s>"
    # shortcut: two lines pressed at the same instant each edit from the message before both presses, so one strike
    # can be lost (both presses are still logged); keep digests in the database if this is ever seen.
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(keyboard[:row] + keyboard[row + 1:]),
    )
