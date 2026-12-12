import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import asyncpg
import httpx2
import pytest
from fakes import FakeBot, FakeClock
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull

from frond.app import create_app
from frond.config import load_config

TEST_DATABASE_URL = os.environ.get("FROND_TEST_DATABASE_URL", "postgresql://frond:frond@localhost:5432/frond_test")


def pytest_sessionstart(session):
    async def create_test_database():
        base, name = TEST_DATABASE_URL.rsplit("/", 1)
        conn = await asyncpg.connect(f"{base}/postgres")
        try:
            if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
                await conn.execute(f'CREATE DATABASE "{name}"')
        finally:
            await conn.close()

    asyncio.run(create_test_database())


@pytest.fixture
def env():
    return {
        "DATABASE_URL": TEST_DATABASE_URL,
        "FROND_PUBLIC_URL": "http://localhost:8000",
        "FROND_SETUP_TOKEN": "setup-secret",
        "FROND_TELEGRAM_TOKEN": "123:fake",
        "FROND_TELEGRAM_CHAT_ID": "4242",
        "FROND_NOTIFY_TIME": "18:00",
        "FROND_TZ": "Europe/Tallinn",
    }


@pytest.fixture
def config(env):
    return load_config(env)


@pytest.fixture
def clock():
    return FakeClock(datetime(2026, 12, 12, 12, 0, tzinfo=UTC))


@pytest.fixture
def bot():
    return FakeBot()


@pytest.fixture
async def db():
    """A connection to the test database, with every table truncated."""
    conn = await asyncpg.connect(TEST_DATABASE_URL)
    tables = await conn.fetchval("SELECT string_agg(quote_ident(tablename), ', ') FROM pg_tables WHERE schemaname = 'public'")
    if tables:
        await conn.execute(f"TRUNCATE {tables} RESTART IDENTITY CASCADE")
    yield conn
    await conn.close()


@pytest.fixture
async def app(db, config, clock, bot):
    async with create_app(config, clock, bot) as app:
        yield app


@pytest.fixture
async def http(app):
    """An HTTP client for the app's ASGI endpoint, in-process."""
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app.http), base_url="http://frond") as client:
        yield client


async def access_token(app) -> str:
    """An access token for a new client, issued directly (test_oauth.py covers the sign-in that leads to one).
    It never expires, so tests can move the clock."""
    client = OAuthClientInformationFull(client_id=str(uuid.uuid4()), redirect_uris=["https://client.example.com/cb"])
    await app.oauth.register_client(client)
    token = (await app.oauth.issue_tokens(client.client_id, [])).access_token
    await app.pool.execute("UPDATE oauth_token SET access_expires_at = '9999-01-01' WHERE client_id = $1", client.client_id)
    return token


@asynccontextmanager
async def mcp_client(app, token: str | None = None):
    """An MCP client talking to the app's ASGI endpoint in-process, with no network, signed in with `token`."""
    headers = {"Authorization": f"Bearer {token or await access_token(app)}"}
    async with app.http.router.lifespan_context(app.http):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app.http), headers=headers) as http:
            async with Client(streamable_http_client("http://frond/mcp", http_client=http)) as client:
                yield client


@pytest.fixture
async def mcp(app):
    # The client's cancel scopes must be entered and exited in one task, but pytest-asyncio runs fixture setup
    # and teardown in different tasks, so the client lives in a task of its own.
    opened, close = asyncio.Future(), asyncio.Event()

    async def hold():
        async with mcp_client(app) as client:
            opened.set_result(client)
            await close.wait()

    task = asyncio.create_task(hold())
    await asyncio.wait([opened, task], return_when=asyncio.FIRST_COMPLETED)
    if not opened.done():
        task.result()  # raises the error that stopped the client from opening
    yield opened.result()
    close.set()
    await task
