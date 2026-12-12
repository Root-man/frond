"""Issue #7: OAuth 2.1 for /mcp with a passkey /login. One test per acceptance criterion."""

import base64
import hashlib
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from conftest import mcp_client
from fakes import SoftAuthenticator, b64url

from frond import oauth
from frond.app import create_app

ISSUER = "https://frond.example.com"
REDIRECT = "https://claude.example.com/callback"
VERIFIER = secrets.token_urlsafe(32)
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
}


@pytest.fixture
def env(env):
    return {**env, "FROND_PUBLIC_URL": ISSUER}


@asynccontextmanager
async def asgi(app):
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app.http), base_url="http://frond") as client:
        yield client


async def register_client(http) -> dict:
    response = await http.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "Claude"})
    assert response.status_code == 201, response.text
    return response.json()


async def authorize(http, client, **overrides):
    params = {
        "client_id": client["client_id"],
        "redirect_uri": REDIRECT,
        "response_type": "code",
        "code_challenge": CHALLENGE,
        "code_challenge_method": "S256",
        "state": "xyz",
    }
    return await http.get("/authorize", params=params | overrides)


async def pending_login(http, client) -> str:
    """Start an authorization and return the /login request id."""
    response = await authorize(http, client)
    assert response.status_code == 302, response.text
    return parse_qs(urlsplit(response.headers["location"]).query)["req"][0]


async def register_passkey(http, authenticator):
    options = (await http.post("/setup/options", headers={"X-Setup-Token": "setup-secret"})).json()
    response = await http.post("/setup/verify", headers={"X-Setup-Token": "setup-secret"}, json=authenticator.create(options, ISSUER))
    assert response.status_code == 200, response.text


async def login_options(http, req) -> dict:
    response = await http.post("/login/options", params={"req": req})
    assert response.status_code == 200, response.text
    return response.json()


async def login_verify(http, req, assertion):
    return await http.post("/login/verify", params={"req": req}, data={"credential": json.dumps(assertion)})


async def sign_in(http, client, authenticator) -> str:
    """Authorize and log in with the passkey; return the authorization code."""
    req = await pending_login(http, client)
    response = await login_verify(http, req, authenticator.get(await login_options(http, req), ISSUER))
    assert response.status_code == 303, response.text
    return parse_qs(urlsplit(response.headers["location"]).query)["code"][0]


async def token(http, client, **form):
    return await http.post(
        "/token", data={"client_id": client["client_id"], "client_secret": client["client_secret"], **form}
    )


async def exchange(http, client, code, verifier=VERIFIER):
    return await token(
        http, client, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, code_verifier=verifier
    )


async def tokens_for(http) -> tuple[dict, dict]:
    """Register a client and a passkey, sign in and exchange the code: (client, token response)."""
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    response = await exchange(http, client, await sign_in(http, client, authenticator))
    assert response.status_code == 200, response.text
    return client, response.json()


async def initialize(http, access_token=None):
    headers = {"Accept": "application/json, text/event-stream"}
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return await http.post("/mcp", json=INITIALIZE, headers=headers)


async def assert_mcp_works(app, access_token):
    async with mcp_client(app, access_token) as mcp:
        assert mcp.server_info.name == "frond"
        result = await mcp.call_tool("list_locations", {})
        assert not result.is_error


async def codes(db):
    return await db.fetchval("SELECT count(*) FROM oauth_code")


@pytest.mark.parametrize("access_token", [None, "garbage"])
async def test_mcp_requires_token(http, access_token):
    response = await initialize(http, access_token)

    assert response.status_code == 401
    assert f'resource_metadata="{ISSUER}/.well-known/oauth-protected-resource/mcp"' in response.headers["www-authenticate"]


async def test_metadata(http):
    server = await http.get("/.well-known/oauth-authorization-server")
    resource = await http.get("/.well-known/oauth-protected-resource/mcp")

    assert server.status_code == resource.status_code == 200
    server, resource = server.json(), resource.json()
    assert server["issuer"] == ISSUER
    for endpoint in ["authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"]:
        assert server[endpoint].startswith(ISSUER + "/"), endpoint
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert resource["resource"] == f"{ISSUER}/mcp"
    assert resource["authorization_servers"] == [ISSUER]


async def test_registration_persists(db, config, clock, bot):
    async with create_app(config, clock, bot) as app, asgi(app) as http:
        client = await register_client(http)

    async with create_app(config, clock, bot) as app, asgi(app) as http:
        response = await authorize(http, client)

    assert response.status_code == 302
    assert response.headers["location"].startswith("/login?req=")


async def test_authorize_redirects_to_login(http):
    client = await register_client(http)

    response = await authorize(http, client)

    assert response.status_code == 302
    assert urlsplit(response.headers["location"]).path == "/login"
    assert parse_qs(urlsplit(response.headers["location"]).query)["req"][0]
    assert (await http.get(response.headers["location"])).status_code == 200


@pytest.mark.parametrize(
    "override", [{"client_id": "unknown"}, {"redirect_uri": "https://evil.example.com/callback"}], ids=["client", "uri"]
)
async def test_unknown_client_or_redirect_uri(http, override):
    client = await register_client(http)

    response = await authorize(http, client, **override)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"
    assert "location" not in response.headers


async def test_passkey_login_issues_code(http, db):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    req = await pending_login(http, client)

    response = await login_verify(http, req, authenticator.get(await login_options(http, req), ISSUER))

    assert response.status_code == 303
    location = urlsplit(response.headers["location"])
    query = parse_qs(location.query)
    assert f"{location.scheme}://{location.netloc}{location.path}" == REDIRECT
    assert query["state"] == ["xyz"]
    assert query["code"][0]
    assert await db.fetchval("SELECT sign_count FROM passkey") == 1


def unregistered(authenticator, options):
    return SoftAuthenticator().get(options, ISSUER)


def bad_signature(authenticator, options):
    impostor = SoftAuthenticator()
    impostor.credential_id = authenticator.credential_id
    return impostor.get(options, ISSUER)


def challenge_not_issued(authenticator, options):
    return authenticator.get({**options, "challenge": b64url(os.urandom(64))}, ISSUER)


def evil_origin(authenticator, options):
    return authenticator.get(options, "https://evil.example.com")


@pytest.mark.parametrize("assertion", [unregistered, bad_signature, challenge_not_issued, evil_origin])
async def test_bad_assertion(http, db, assertion):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    req = await pending_login(http, client)

    response = await login_verify(http, req, assertion(authenticator, await login_options(http, req)))

    assert response.status_code == 400
    assert "location" not in response.headers
    assert await codes(db) == 0


async def test_cloned_authenticator(http, db):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    await db.execute("UPDATE passkey SET sign_count = 10")
    authenticator.sign_count = 4  # the next assertion carries 5
    req = await pending_login(http, client)

    response = await login_verify(http, req, authenticator.get(await login_options(http, req), ISSUER))

    assert response.status_code == 400
    assert await codes(db) == 0
    assert await db.fetchval("SELECT sign_count FROM passkey") == 10


async def test_token_exchange(app, http):
    _, tokens = await tokens_for(http)

    assert tokens["access_token"] and tokens["refresh_token"]
    assert tokens["token_type"] == "Bearer"
    assert tokens["expires_in"] == 3600
    await assert_mcp_works(app, tokens["access_token"])


async def test_wrong_verifier(http):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    code = await sign_in(http, client, authenticator)

    response = await exchange(http, client, code, verifier=secrets.token_urlsafe(32))

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


async def test_reused_code(http):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    code = await sign_in(http, client, authenticator)
    assert (await exchange(http, client, code)).status_code == 200

    response = await exchange(http, client, code)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


async def test_expired_code(http, clock):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    code = await sign_in(http, client, authenticator)
    clock.at += timedelta(minutes=6)

    response = await exchange(http, client, code)

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


async def test_expired_access_token(http, clock):
    clock.at = clock.at.replace(hour=10, minute=0)
    _, tokens = await tokens_for(http)
    clock.at = clock.at.replace(hour=11, minute=1)

    response = await initialize(http, tokens["access_token"])

    assert response.status_code == 401


async def test_refresh_rotates(app, http):
    client, old = await tokens_for(http)

    response = await token(http, client, grant_type="refresh_token", refresh_token=old["refresh_token"])

    assert response.status_code == 200, response.text
    new = response.json()
    assert new["access_token"] != old["access_token"] and new["refresh_token"] != old["refresh_token"]
    await assert_mcp_works(app, new["access_token"])
    again = await token(http, client, grant_type="refresh_token", refresh_token=old["refresh_token"])
    assert again.status_code == 400
    assert again.json()["error"] == "invalid_grant"


async def test_tokens_survive_restart(db, config, clock, bot):
    async with create_app(config, clock, bot) as app, asgi(app) as http:
        _, tokens = await tokens_for(http)

    async with create_app(config, clock, bot) as app:
        await assert_mcp_works(app, tokens["access_token"])


async def test_tokens_stored_hashed(http, db):
    _, tokens = await tokens_for(http)

    rows = [r["t"] for r in await db.fetch("SELECT t::text FROM oauth_token t")]

    assert len(rows) == 1
    assert tokens["access_token"] not in rows[0]
    assert tokens["refresh_token"] not in rows[0]


async def test_revoke(http):
    client, tokens = await tokens_for(http)

    revoked = await http.post(
        "/revoke",
        data={"client_id": client["client_id"], "client_secret": client["client_secret"], "token": tokens["refresh_token"]},
    )

    assert revoked.status_code == 200
    response = await token(http, client, grant_type="refresh_token", refresh_token=tokens["refresh_token"])
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_grant"


# Review fixes: consent on /login, redirect URIs, limits on what strangers can make frond keep, user verification.


async def test_login_page_names_client_and_redirect(http):
    client = (await http.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "<b>Claude</b>"})).json()
    location = (await authorize(http, client)).headers["location"]

    page = (await http.get(location)).text

    assert "<strong>&lt;b&gt;Claude&lt;/b&gt;</strong> asks for full access" in page
    assert "sent back to <strong>https://claude.example.com</strong>" in page
    assert (await http.get("/login")).status_code == 400
    assert (await http.get("/login", params={"req": "made-up"})).status_code == 400


@pytest.mark.parametrize("uri, ok", [
    ("https://claude.ai/api/mcp/auth_callback", True),
    ("http://localhost:6274/callback", True),
    ("http://127.0.0.1/cb", True),
    ("http://[::1]:8080/cb", True),
    ("http://evil.example.com/cb", False),
    ("javascript:alert(1)", False),
    ("data:text/html,hi", False),
    ("evil-app://cb", False),
])
async def test_redirect_uri_must_be_https_or_loopback(http, db, uri, ok):
    response = await http.post("/register", json={"redirect_uris": [uri]})

    assert response.status_code == (201 if ok else 400), response.text
    if not ok:
        assert response.json()["error"] == "invalid_redirect_uri"
    assert await db.fetchval("SELECT count(*) FROM oauth_client") == ok


async def test_oversized_client_metadata(http, db):
    response = await http.post("/register", json={"redirect_uris": [REDIRECT], "client_name": "A" * 10_000})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_client_metadata"
    assert await db.fetchval("SELECT count(*) FROM oauth_client") == 0


async def test_unused_clients_are_capped(app, http, db, clock):
    used, _ = await tokens_for(http)
    unused = []
    for _ in range(oauth.MAX_UNUSED_CLIENTS + 3):
        clock.at += timedelta(seconds=1)
        unused.append((await register_client(http))["client_id"])

    kept = {r["client_id"] for r in await db.fetch("SELECT client_id FROM oauth_client")}

    assert kept == {used["client_id"], *unused[3:]}  # the 3 oldest unused ones dropped, the signed-in one kept


async def test_pending_sign_ins_are_capped(app, http):
    client = await register_client(http)
    first = await pending_login(http, client)
    for _ in range(oauth.MAX_PENDING):
        await pending_login(http, client)

    assert len(app.oauth.pending) == oauth.MAX_PENDING
    assert first not in app.oauth.pending


async def test_expired_tokens_are_pruned(app, http, db, clock):
    await tokens_for(http)
    clock.at += oauth.REFRESH_TTL + timedelta(seconds=1)

    await tokens_for(http)

    assert await db.fetchval("SELECT count(*) FROM oauth_token") == 1


async def test_login_requires_user_verification(http, db):
    client, authenticator = await register_client(http), SoftAuthenticator()
    await register_passkey(http, authenticator)
    req = await pending_login(http, client)
    options = await login_options(http, req)
    authenticator.verified = False  # a security key that was only touched

    response = await login_verify(http, req, authenticator.get(options, ISSUER))

    assert options["userVerification"] == "required"
    assert response.status_code == 400
    assert await codes(db) == 0
