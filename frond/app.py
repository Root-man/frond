from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from telegram import Bot
from telegram.ext import Application

from frond import locations, passkeys, plants, schedules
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
    http: Starlette
    telegram: Application


@asynccontextmanager
async def create_app(config: Config, clock: Clock = utc_now, bot: Bot | None = None):
    """Open the pool, create the schema, build the MCP app and initialize the bot (no polling)."""
    async with asyncpg.create_pool(config.database_url) as pool:
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(SCHEMA)
        mcp = MCPServer("frond")
        locations.register(mcp, pool, clock)
        plants.register(mcp, pool, clock, config.tz)
        schedules.register(mcp, pool, clock, config.tz)
        passkeys.register(mcp, pool, clock, config)
        # Binding to all interfaces turns off the SDK's localhost-only Host check.
        http = mcp.streamable_http_app(host=HOST)
        builder = Application.builder()
        telegram = (builder.bot(bot) if bot else builder.token(config.telegram_token)).build()
        async with telegram:
            yield Frond(config, clock, pool, mcp, http, telegram)
