import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from telegram import Bot
from telegram.ext import Application, CallbackQueryHandler, MessageHandler, filters

from frond import digest, locations, oauth, passkeys, photos, plants, schedules
from frond.config import Config

SCHEMA = (Path(__file__).parent / "schema.sql").read_text()
HOST = "0.0.0.0"
PORT = 8000

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Frond:
    config: Config
    clock: Clock
    pool: asyncpg.Pool
    mcp: MCPServer
    oauth: oauth.Provider
    http: Starlette
    telegram: Application


@asynccontextmanager
async def create_app(config: Config, clock: Clock = utc_now, bot: Bot | None = None):
    """Open the pool, create the schema, build the MCP app and initialize the bot (no polling)."""
    async with asyncpg.create_pool(config.database_url) as pool:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(SCHEMA)
        provider = oauth.Provider(pool, clock)
        mcp = MCPServer("frond", auth_server_provider=provider, auth=oauth.auth_settings(config))
        locations.register(mcp, pool, clock)
        plants.register(mcp, pool, clock, config.tz)
        schedules.register(mcp, pool, clock, config.tz)
        photos.register(mcp, pool)
        passkeys.register(mcp, pool, clock, config)
        oauth.register(mcp, provider, pool, config)
        # Binding to all interfaces turns off the SDK's localhost-only Host check.
        http = mcp.streamable_http_app(host=HOST)
        builder = Application.builder()
        telegram = (builder.bot(bot) if bot else builder.token(config.telegram_token)).build()
        async def daily(context):
            for job in (digest.send, digest.notice):  # one failing must not cost the other its message
                try:
                    await job(context.bot, pool, config, clock)
                except Exception:
                    logging.exception("daily %s failed", job.__name__)

        telegram.job_queue.run_daily(
            daily,
            config.notify_time.replace(tzinfo=config.tz), name="digest",
        )
        telegram.add_handler(CallbackQueryHandler(
            lambda update, context: digest.press(update, pool, config, clock), pattern=r"^[ds]:\d+:\d{8}$",
        ))
        telegram.add_handler(MessageHandler(
            filters.UpdateType.MESSAGE & filters.Chat(config.telegram_chat_id) & filters.PHOTO,
            lambda update, context: photos.ask(update, pool),
        ))
        saved = set()
        telegram.add_handler(CallbackQueryHandler(
            lambda update, context: photos.save(update, pool, config, clock, saved), pattern=r"^p:\d+$",
        ))
        async with telegram:
            yield Frond(config, clock, pool, mcp, provider, http, telegram)
