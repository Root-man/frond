import asyncio
import base64
import hashlib
import itertools
import json
import os
from datetime import datetime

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


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SoftAuthenticator:
    """A software passkey: one P-256 credential, producing real WebAuthn responses as a browser would send them."""

    def __init__(self):
        self.credential_id = os.urandom(16)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.sign_count = 0

    def create(self, options: dict, origin: str) -> dict:
        """navigator.credentials.create(): a registration credential (attestation "none") for JSON `options`."""
        client_data = json.dumps({"type": "webauthn.create", "challenge": options["challenge"], "origin": origin}).encode()
        numbers = self.key.public_key().public_numbers()
        cose_key = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32), -3: numbers.y.to_bytes(32)})
        auth_data = (
            hashlib.sha256(options["rp"]["id"].encode()).digest()
            + bytes([0x45])  # user present, user verified, attested credential data included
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
            + bytes([0x05])  # user present, user verified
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
