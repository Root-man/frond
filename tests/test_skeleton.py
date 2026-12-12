import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import asyncpg
import pytest
from conftest import mcp_client

from frond.app import SCHEMA, create_app
from frond.config import load_config

TESTS = Path(__file__).parent


def run(env, *args, **kwargs):
    """Run a command with only `env` (and PATH) in its environment."""
    return subprocess.Popen(
        [sys.executable, *args],
        env={"PATH": "/usr/bin:/bin", **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        **kwargs,
    )


def start_frond(env):
    proc = run(env, "-m", "frond")
    out, _ = proc.communicate(timeout=30)
    return proc.returncode, out


async def test_schema_is_created_on_first_start(db, config, clock, bot):
    await db.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")

    async with create_app(config, clock, bot) as app, mcp_client(app) as client:
        assert client.server_info.name == "frond"

    tables = {r["tablename"] for r in await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    expected = set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", SCHEMA))
    assert expected and expected <= tables


async def test_restart_keeps_data(db, config, clock, bot):
    async with create_app(config, clock, bot):
        pass
    await db.execute("INSERT INTO location (name) VALUES ('Living room shelf')")

    async with create_app(config, clock, bot):
        pass

    assert await db.fetchval("SELECT name FROM location") == "Living room shelf"


@pytest.mark.parametrize(
    "name",
    ["DATABASE_URL", "FROND_PUBLIC_URL", "FROND_TELEGRAM_TOKEN", "FROND_TELEGRAM_CHAT_ID", "FROND_NOTIFY_TIME", "FROND_TZ"],
)
def test_missing_required_variable(env, name):
    del env[name]

    code, out = start_frond(env)

    assert code != 0
    assert name in out


def test_invalid_time_zone(env):
    env["FROND_TZ"] = "Mars/Olympus"

    code, out = start_frond(env)

    assert code != 0
    assert "FROND_TZ" in out


@pytest.mark.parametrize("value", ["25:00", "6pm"])
def test_invalid_notify_time(env, value):
    env["FROND_NOTIFY_TIME"] = value

    code, out = start_frond(env)

    assert code != 0
    assert "FROND_NOTIFY_TIME" in out


async def test_setup_token_is_optional(db, env, clock, bot):
    del env["FROND_SETUP_TOKEN"]

    async with create_app(load_config(env), clock, bot) as app, mcp_client(app) as client:
        assert client.server_info.name == "frond"


def test_clean_shutdown(env):
    proc = run(env, TESTS / "serve_with_fake_bot.py", cwd=TESTS)
    try:
        deadline = time.monotonic() + 30
        while True:
            assert proc.poll() is None, proc.communicate()[0]
            try:
                socket.create_connection(("127.0.0.1", 8000), timeout=1).close()
                break
            except OSError:
                assert time.monotonic() < deadline, "app did not start listening"
                time.sleep(0.2)

        proc.send_signal(signal.SIGTERM)

        assert proc.wait(timeout=10) == 0, proc.communicate()[0]
    finally:
        proc.kill()
