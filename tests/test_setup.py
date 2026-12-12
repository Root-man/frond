"""Issue #6: passkey registration on /setup. One test per acceptance criterion."""

import os
from datetime import timedelta

import httpx2
import pytest
from fakes import SoftAuthenticator, b64url

from frond.app import create_app
from frond.config import load_config

ORIGIN = "https://frond.example.com"
ENDPOINTS = [("GET", "/setup"), ("POST", "/setup/options"), ("POST", "/setup/verify")]


@pytest.fixture
def env(env):
    return {**env, "FROND_PUBLIC_URL": ORIGIN, "FROND_SETUP_TOKEN": "s3cret"}


async def options(http):
    response = await http.post("/setup/options", params={"token": "s3cret"})
    assert response.status_code == 200, response.text
    return response.json()


async def verify(http, credential):
    return await http.post("/setup/verify", params={"token": "s3cret"}, json=credential)


async def register(http, authenticator):
    response = await verify(http, authenticator.create(await options(http), ORIGIN))
    assert response.status_code == 200, response.text


async def stored(db):
    return [r["credential_id"] for r in await db.fetch("SELECT credential_id FROM passkey ORDER BY id")]


async def test_setup_closed(db, env, clock, bot):
    del env["FROND_SETUP_TOKEN"]

    async with create_app(load_config(env), clock, bot) as app:
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app.http), base_url="http://frond") as http:
            for method, path in ENDPOINTS:
                assert (await http.request(method, path, params={"token": "s3cret"})).status_code == 404, path


@pytest.mark.parametrize("token", ["wrong", None])
async def test_wrong_or_missing_token(http, db, token):
    credential = SoftAuthenticator().create(await options(http), ORIGIN)
    params = {"token": token} if token else {}

    for method, path in ENDPOINTS:
        assert (await http.request(method, path, params=params, json=credential)).status_code == 403, path

    assert await stored(db) == []


async def test_page_served(http):
    response = await http.get("/setup", params={"token": "s3cret"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert '<button type="button" id="register">Register passkey</button>' in response.text
    assert 'aria-live="polite"' in response.text


async def test_registration_options(http):
    existing = SoftAuthenticator()
    await register(http, existing)

    first, second = await options(http), await options(http)

    assert first["challenge"] != second["challenge"]
    assert second["rp"]["id"] == "frond.example.com"
    assert [c["id"] for c in second["excludeCredentials"]] == [b64url(existing.credential_id)]


async def test_successful_registration(http, db):
    authenticator = SoftAuthenticator()

    response = await verify(http, authenticator.create(await options(http), ORIGIN))

    assert response.status_code == 200
    assert response.text == "Passkey registered. You can close this page."
    assert await stored(db) == [authenticator.credential_id]


async def test_second_passkey(http, db):
    phone, laptop = SoftAuthenticator(), SoftAuthenticator()
    await register(http, phone)

    await register(http, laptop)

    assert await stored(db) == [phone.credential_id, laptop.credential_id]


async def test_wrong_origin(http, db):
    response = await verify(http, SoftAuthenticator().create(await options(http), "https://evil.example.com"))

    assert response.status_code == 400
    assert await stored(db) == []


async def test_reused_challenge(http, db):
    authenticator = SoftAuthenticator()
    credential = authenticator.create(await options(http), ORIGIN)
    assert (await verify(http, credential)).status_code == 200
    await db.execute("DELETE FROM passkey")  # so only the challenge, not the duplicate credential, can reject it

    response = await verify(http, credential)

    assert response.status_code == 400
    assert "challenge" in response.text
    assert await stored(db) == []


async def test_unknown_challenge(http, db):
    never_issued = {**await options(http), "challenge": b64url(os.urandom(64))}

    response = await verify(http, SoftAuthenticator().create(never_issued, ORIGIN))

    assert response.status_code == 400
    assert await stored(db) == []


async def test_expired_challenge(http, db, clock):
    credential = SoftAuthenticator().create(await options(http), ORIGIN)
    clock.at += timedelta(minutes=6)

    response = await verify(http, credential)

    assert response.status_code == 400
    assert await stored(db) == []
