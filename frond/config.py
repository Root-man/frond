import os
from dataclasses import dataclass, field
from datetime import datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    database_url: str = field(repr=False)
    public_url: str
    telegram_token: str = field(repr=False)
    telegram_chat_id: int
    notify_time: time
    tz: ZoneInfo
    setup_token: str | None = field(default=None, repr=False)


def load_config(env=os.environ) -> Config:
    def required(name):
        if not env.get(name):
            raise ConfigError(f"{name} is not set")
        return env[name]

    chat_id = required("FROND_TELEGRAM_CHAT_ID")
    try:
        chat_id = int(chat_id)
    except ValueError:
        raise ConfigError(f"FROND_TELEGRAM_CHAT_ID must be an integer, got {chat_id!r}") from None

    notify_time = required("FROND_NOTIFY_TIME")
    try:
        notify_time = datetime.strptime(notify_time, "%H:%M").time()
    except ValueError:
        raise ConfigError(f"FROND_NOTIFY_TIME must be HH:MM, got {notify_time!r}") from None

    tz = required("FROND_TZ")
    try:
        tz = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"FROND_TZ must be an IANA time zone, got {tz!r}") from None

    return Config(
        database_url=required("DATABASE_URL"),
        public_url=required("FROND_PUBLIC_URL"),
        telegram_token=required("FROND_TELEGRAM_TOKEN"),
        telegram_chat_id=chat_id,
        notify_time=notify_time,
        tz=tz,
        setup_token=env.get("FROND_SETUP_TOKEN") or None,
    )
