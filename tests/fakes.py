import asyncio
import base64
import hashlib
import itertools
import json
import os
from datetime import datetime
from types import SimpleNamespace
from html.parser import HTMLParser

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from telegram import Bot, Update
from telegram.ext import Application


class FakeClock:
    """Injected as `clock`: tests move time by assigning `clock.at`."""

    def __init__(self, at: datetime):
        self.at = at

    def __call__(self) -> datetime:
        return self.at


class TelegramHtml(HTMLParser):
    """Turns HTML into text and entities, as Telegram does with parse_mode HTML. Only <s> is used so far."""

    def __init__(self, html: str):
        super().__init__()
        self.text, self.entities, self.open = "", [], []
        self.feed(html)
        self.close()

    def position(self) -> int:
        return len(self.text.encode("utf-16-le")) // 2  # Telegram counts in UTF-16 code units

    def handle_starttag(self, tag, attrs):
        self.open.append(self.position())

    def handle_endtag(self, tag):
        start = self.open.pop()
        self.entities.append({"type": {"s": "strikethrough"}[tag], "offset": start, "length": self.position() - start})

    def handle_data(self, data):
        self.text += data


class FakeBot(Bot):
    """A bot that records every Bot API call instead of sending it to Telegram."""

    def __init__(self):
        super().__init__("123:fake")
        with self._unfrozen():
            self.calls: list[tuple[str, dict]] = []
            self.messages: dict[int, dict] = {}  # message_id -> text, entities and reply_markup, as Telegram holds them
            self.photos: dict[int, dict] = {}  # message_id -> a message with a photo, sent by a user
            self._ids = itertools.count(1)

    @property
    def request(self):
        """Serves file downloads: the content is the end of the URL, i.e. the file_id (see getFile)."""
        async def retrieve(url, **_):
            return url.rsplit("/", 1)[1].encode()
        return SimpleNamespace(retrieve=retrieve)

    @property
    def answered(self) -> list[dict]:
        return [data for endpoint, data in self.calls if endpoint == "answerCallbackQuery"]

    def store(self, message_id: int, data: dict) -> None:
        html = TelegramHtml(data["text"]) if data.get("parse_mode") == "HTML" else None
        self.messages[message_id] = {
            "text": html.text if html else data["text"],
            "entities": html.entities if html else [],
            # An edit keeps the message a reply to the same one.
            **{k: v for k, v in self.messages.get(message_id, {}).items() if k == "reply_to_message"},
            **({"reply_to_message": self.photos[data["reply_parameters"].message_id]} if data.get("reply_parameters") else {}),
            **({"reply_markup": data["reply_markup"].to_dict()} if data.get("reply_markup") else {}),
        }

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
                message_id = next(self._ids)
                self.store(message_id, data)
                chat = {"id": data["chat_id"], "type": "private"}
                return {"message_id": message_id, "date": 0, "chat": chat} | self.messages[message_id]
            case "getFile":
                return {"file_id": data["file_id"], "file_unique_id": "u", "file_path": f"photos/{data['file_id']}"}
            case "editMessageText":
                self.store(data["message_id"], data)
                return True
            case _:
                return True

    async def photo(self, app: Application, chat_id: int, caption: str | None = None, sizes=((90, 2_000), (1280, 200_000))):
        """Deliver a photo sent to the chat, in `sizes` of (width, bytes), each with the file_id "w<width>"."""
        message_id = next(self._ids)
        self.photos[message_id] = {
            "message_id": message_id,
            "date": 0,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": 1, "is_bot": False, "first_name": "Tester"},
            "photo": [
                {"file_id": f"w{w}", "file_unique_id": f"w{w}", "width": w, "height": w, "file_size": size} for w, size in sizes
            ],
            **({"caption": caption} if caption else {}),
        }
        await app.process_update(Update.de_json({"update_id": next(self._ids), "message": self.photos[message_id]}, self))

    async def press(self, app: Application, chat_id: int, message_id: int, data: str, user: str = "Tester", **sender):
        """Deliver a callback query, as if `user` pressed the button carrying `data` on the message as it is now.
        `sender` overrides fields of the presser, e.g. last_name or username."""
        update = Update.de_json(
            {
                "update_id": next(self._ids),
                "callback_query": {
                    "id": str(next(self._ids)),
                    "from": {"id": 1, "is_bot": False, "first_name": user} | sender,
                    "chat_instance": "1",
                    "data": data,
                    "message": {"message_id": message_id, "date": 0, "chat": {"id": chat_id, "type": "private"}}
                    | self.messages.get(message_id, {}),
                },
            },
            self,
        )
        await app.process_update(update)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SoftAuthenticator:
    """A software passkey: one P-256 credential, producing real WebAuthn responses as a browser would send them."""

    def __init__(self):
        self.credential_id = os.urandom(16)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.sign_count = 0
        self.verified = True  # False: a key that only checks presence (a touch), not who holds it

    def create(self, options: dict, origin: str) -> dict:
        """navigator.credentials.create(): a registration credential (attestation "none") for JSON `options`."""
        client_data = json.dumps({"type": "webauthn.create", "challenge": options["challenge"], "origin": origin}).encode()
        numbers = self.key.public_key().public_numbers()
        cose_key = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32), -3: numbers.y.to_bytes(32)})
        auth_data = (
            hashlib.sha256(options["rp"]["id"].encode()).digest()
            + bytes([0x45 if self.verified else 0x41])  # user present, (user verified,) attested credential data
            + self.sign_count.to_bytes(4)
            + bytes(16)  # AAGUID
            + len(self.credential_id).to_bytes(2)
            + self.credential_id
            + cose_key
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {
            "id": b64url(self.credential_id),
            "rawId": b64url(self.credential_id),
            "type": "public-key",
            "response": {"clientDataJSON": b64url(client_data), "attestationObject": b64url(attestation)},
        }

    def get(self, options: dict, origin: str) -> dict:
        """navigator.credentials.get(): an assertion for JSON `options`, counting one more use of the credential."""
        self.sign_count += 1
        client_data = json.dumps({"type": "webauthn.get", "challenge": options["challenge"], "origin": origin}).encode()
        auth_data = (
            hashlib.sha256(options["rpId"].encode()).digest()
            + bytes([0x05 if self.verified else 0x01])  # user present, (user verified)
            + self.sign_count.to_bytes(4)
        )
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            "id": b64url(self.credential_id),
            "rawId": b64url(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64url(client_data),
                "authenticatorData": b64url(auth_data),
                "signature": b64url(signature),
            },
        }
