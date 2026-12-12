import asyncio
import logging
import signal
import sys

import uvicorn
from telegram import Bot

from frond.app import HOST, PORT, create_app
from frond.config import Config, ConfigError, load_config


async def serve(config: Config, bot: Bot | None = None) -> None:
    async with create_app(config, bot=bot) as app:
        server = uvicorn.Server(uvicorn.Config(app.http, host=HOST, port=PORT))
        # Our own handlers: uvicorn's re-raise SIGTERM after serving, which kills the process before cleanup.
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, server.handle_exit)
        await app.telegram.start()
        await app.telegram.updater.start_polling()
        try:
            await server.serve()
        finally:
            await app.telegram.updater.stop()
            await app.telegram.stop()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its request log lines contain the bot token
    try:
        config = load_config()
    except ConfigError as e:
        sys.exit(f"frond: {e}")
    asyncio.run(serve(config))


if __name__ == "__main__":
    main()
