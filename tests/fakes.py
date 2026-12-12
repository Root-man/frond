import asyncio
import itertools
from datetime import datetime

from telegram import Bot, Update
from telegram.ext import Application


class FakeClock:
    """Injected as `clock`: tests move time by assigning `clock.at`."""

    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class FakeBot(Bot):
    """A bot that records every Bot API call instead of sending it to Telegram."""

    def __init__(self):
        super().__init__("123:fake")
        with self._unfrozen():
            self.calls: list[tuple[str, dict]] = []
            self._ids = itertools.count(1)

    @property
    def sent(self) -> list[dict]:
        return [data for endpoint, data in self.calls if endpoint == "sendMessage"]

    @property
    def edited(self) -> list[dict]:
        return [data for endpoint, data in self.calls if endpoint.startswith("editMessage")]

    async def _do_post(self, endpoint, data, **_):
        self.calls.append((endpoint, data))
        match endpoint:
            case "getMe":
                return {"id": 123, "is_bot": True, "first_name": "frond", "username": "frond_bot"}
            case "getUpdates":
                await asyncio.sleep(0.1)
                return []
            case "sendMessage":
                return {
                    "message_id": next(self._ids),
                    "date": 0,
                    "chat": {"id": data["chat_id"], "type": "private"},
                    "text": data["text"],
                }
            case _:
                return True

    async def press(self, app: Application, chat_id: int, message_id: int, data: str, user: str = "Tester"):
        """Deliver a callback query, as if `user` pressed the button carrying `data`."""
        update = Update.de_json(
            {
                "update_id": next(self._ids),
                "callback_query": {
                    "id": str(next(self._ids)),
                    "from": {"id": 1, "is_bot": False, "first_name": user},
                    "chat_instance": "1",
                    "data": data,
                    "message": {"message_id": message_id, "date": 0, "chat": {"id": chat_id, "type": "private"}},
                },
            },
            self,
        )
        await app.process_update(update)
