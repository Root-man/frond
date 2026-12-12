"""Runs the real process entry point with FakeBot, so subprocess tests never contact Telegram."""

import asyncio

from fakes import FakeBot

from frond.__main__ import serve
from frond.config import load_config

asyncio.run(serve(load_config(), bot=FakeBot()))
