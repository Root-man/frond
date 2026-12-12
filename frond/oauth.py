import hashlib
import secrets
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from html import escape
from urllib.parse import urlsplit

import asyncpg
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from webauthn import generate_authentication_options, verify_authentication_response
from webauthn.helpers import options_to_json_dict, parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

from frond.config import Config
from frond.passkeys import CHALLENGE_TTL

CODE_TTL = timedelta(minutes=5)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=90)
# Registration and /authorize are open to anyone: these bound what a stranger can make frond keep.
MAX_CLIENT_INFO = 8192  # bytes of registered metadata per client
MAX_UNUSED_CLIENTS = 50  # clients holding no code or token; the oldest beyond this are dropped
MAX_PENDING = 100  # sign-ins in progress; the oldest beyond this are dropped
LOOPBACK = {"localhost", "127.0.0.1", "::1"}

LOGIN_PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>frond: sign in</title>
<h1>Sign in to frond</h1>
<p><strong>{client}</strong> asks for full access to your plants, locations and schedules.
After you sign in, you are sent back to <strong>{redirect}</strong>.
Sign in only if you started this from that app just now.</p>
<button type="button" id="login">Sign in with a passkey</button>
<form method="post" id="verify" hidden><input type="hidden" name="credential"></form>
<p id="result" aria-live="polite"></p>
<script>
const result = document.getElementById("result");
document.getElementById("login").onclick = async () => {
  result.textContent = "Waiting for the passkey…";
  try {
    const options = await fetch("/login/options" + location.search, {method: "POST"});
    if (!options.ok) throw new Error(await options.text());
    const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(await options.json());
    const credential = await navigator.credentials.get({publicKey});
    // A form post, not fetch, so the browser follows the redirect back to Claude.
    const form = document.getElementById("verify");
    form.action = "/login/verify" + location.search;
    form.credential.value = JSON.stringify(credential.toJSON());
    form.submit();
  } catch (e) {
    result.textContent = `Sign-in failed: ${e.message}`;
  }
};
</script>
</html>
"""


def digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


def auth_settings(config: Config) -> AuthSettings:
    return AuthSettings(
        issuer_url=config.public_url,
        resource_server_url=config.public_url.rstrip("/") + "/mcp",
        validate_token_resource=False,  # one resource: every token frond issues is for /mcp
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=True),
    )


class Provider:
    """The SDK's OAuthAuthorizationServerProvider, with clients, codes and tokens in Postgres.

    Pending authorizations (between /authorize and a passkey login) are kept in memory.
    """

    def __init__(self, pool: asyncpg.Pool, clock: Callable[[], datetime]):
        self.pool = pool
        self.clock = clock
        # shortcut: in memory, so a restart loses sign-ins in progress; Claude just starts again.
        self.pending: dict[str, dict] = {}

    def epoch(self, at: datetime) -> int:
        # The SDK checks expiry against time.time(); frond decides it in SQL with its own clock.
        return int(time.time() + (at - self.clock()).total_seconds())

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = await self.pool.fetchval("SELECT info FROM oauth_client WHERE client_id = $1", client_id)
        return OAuthClientInformationFull.model_validate_json(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            # Only where a code cannot be read by a third party: HTTPS, or plain HTTP to this machine (native apps).
            if not (uri.scheme == "https" or (uri.scheme == "http" and uri.host.strip("[]") in LOOPBACK)):
                raise RegistrationError("invalid_redirect_uri", f"{uri} is not https:// or http:// to localhost.")
        info = client_info.model_dump_json()
        if len(info) > MAX_CLIENT_INFO:
            raise RegistrationError("invalid_client_metadata", f"Client metadata over {MAX_CLIENT_INFO} bytes.")
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO oauth_client (client_id, info, created_at) VALUES ($1, $2::jsonb, $3)",
                client_info.client_id, info, self.clock(),
            )
            await conn.execute(
                """DELETE FROM oauth_client WHERE client_id IN (
                    SELECT client_id FROM oauth_client c
                    WHERE NOT EXISTS (SELECT 1 FROM oauth_token t WHERE t.client_id = c.client_id)
                    AND NOT EXISTS (SELECT 1 FROM oauth_code o WHERE o.client_id = c.client_id)
                    ORDER BY created_at DESC, client_id OFFSET $1
                )""",
                MAX_UNUSED_CLIENTS,
            )

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        now = self.clock()
        for req, entry in list(self.pending.items()):
            if now - entry["at"] > CHALLENGE_TTL or len(self.pending) >= MAX_PENDING:  # oldest first
                del self.pending[req]
        req = secrets.token_urlsafe(16)
        self.pending[req] = {"client_id": client.client_id, "params": params, "at": now}
        return f"/login?req={req}"

    async def create_code(self, client_id: str, params: AuthorizationParams) -> str:
        code = secrets.token_urlsafe(32)
        await self.pool.execute("DELETE FROM oauth_code WHERE expires_at <= $1", self.clock())
        await self.pool.execute(
            """INSERT INTO oauth_code (code_hash, client_id, redirect_uri, redirect_uri_provided_explicitly,
                                       code_challenge, scopes, expires_at)
               VALUES ($1, $2, $3, $4, $5, $6, $7)""",
            digest(code),
            client_id,
            str(params.redirect_uri),
            params.redirect_uri_provided_explicitly,
            params.code_challenge,
            params.scopes or [],
            self.clock() + CODE_TTL,
        )
        return code

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        row = await self.pool.fetchrow(
            "SELECT * FROM oauth_code WHERE code_hash = $1 AND client_id = $2 AND expires_at > $3",
            digest(authorization_code),
            client.client_id,
            self.clock(),
        )
        if not row:
            return None
        return AuthorizationCode(
            code=authorization_code,
            scopes=row["scopes"],
            expires_at=self.epoch(row["expires_at"]),
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=row["redirect_uri"],
            redirect_uri_provided_explicitly=row["redirect_uri_provided_explicitly"],
        )

    async def issue_tokens(self, client_id: str, scopes: list[str], db=None) -> OAuthToken:
        access, refresh, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), self.clock()
        await (db or self.pool).execute("DELETE FROM oauth_token WHERE refresh_expires_at <= $1", now)
        await (db or self.pool).execute(
            """INSERT INTO oauth_token (access_hash, refresh_hash, client_id, scopes, access_expires_at, refresh_expires_at)
               VALUES ($1, $2, $3, $4, $5, $6)""",
            digest(access),
            digest(refresh),
            client_id,
            scopes,
            now + ACCESS_TTL,
            now + REFRESH_TTL,
        )
        return OAuthToken(
            access_token=access,
            expires_in=int(ACCESS_TTL.total_seconds()),
            scope=" ".join(scopes) or None,
            refresh_token=refresh,
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode):
        async with self.pool.acquire() as conn, conn.transaction():
            # Deleting is what makes a code single-use, also against two exchanges racing.
            if not await conn.fetchval(
                "DELETE FROM oauth_code WHERE code_hash = $1 RETURNING 1", digest(authorization_code.code)
            ):
                raise TokenError("invalid_grant", "authorization code does not exist")
            return await self.issue_tokens(client.client_id, authorization_code.scopes, conn)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        row = await self.pool.fetchrow(
            "SELECT * FROM oauth_token WHERE refresh_hash = $1 AND client_id = $2 AND refresh_expires_at > $3",
            digest(refresh_token),
            client.client_id,
            self.clock(),
        )
        if not row:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=row["client_id"],
            scopes=row["scopes"],
            expires_at=self.epoch(row["refresh_expires_at"]),
        )

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes):
        async with self.pool.acquire() as conn, conn.transaction():
            if not await conn.fetchval(
                "DELETE FROM oauth_token WHERE refresh_hash = $1 RETURNING 1", digest(refresh_token.token)
            ):
                raise TokenError("invalid_grant", "refresh token does not exist")
            return await self.issue_tokens(client.client_id, scopes, conn)

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM oauth_token WHERE access_hash = $1 AND access_expires_at > $2", digest(token), self.clock()
        )
        if not row:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=row["scopes"],
            expires_at=self.epoch(row["access_expires_at"]),
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        hashed = digest(token.token)
        await self.pool.execute("DELETE FROM oauth_token WHERE access_hash = $1 OR refresh_hash = $1", hashed)


def register(mcp: MCPServer, provider: Provider, pool: asyncpg.Pool, config: Config) -> None:
    """Add /login: a passkey sign-in that turns a pending authorization into a code for the client."""
    url = urlsplit(config.public_url)
    rp_id, origin = url.hostname, f"{url.scheme}://{url.netloc}"

    def pending(request: Request) -> dict | None:
        entry = provider.pending.get(request.query_params.get("req", ""))
        if entry and provider.clock() - entry["at"] <= CHALLENGE_TTL:
            return entry
        return None

    def bad(reason: str) -> Response:
        return PlainTextResponse(f"Sign-in failed: {reason}", status_code=400)

    @mcp.custom_route("/login", methods=["GET"])
    async def login_page(request: Request) -> Response:
        if not (entry := pending(request)):
            return bad("unknown or expired sign-in request. Start again from Claude.")
        client = await provider.get_client(entry["client_id"])
        redirect = urlsplit(str(entry["params"].redirect_uri))
        # The redirect first: the client's name is chosen by whoever registered it and may contain "{redirect}".
        return HTMLResponse(
            LOGIN_PAGE.replace("{redirect}", escape(f"{redirect.scheme}://{redirect.netloc}"))
            .replace("{client}", escape(client.client_name or "An unnamed app") if client else "A removed app")
        )

    @mcp.custom_route("/login/options", methods=["POST"])
    async def login_options(request: Request) -> Response:
        if not (entry := pending(request)):
            return bad("unknown or expired sign-in request. Start again from Claude.")
        existing = await pool.fetch("SELECT credential_id FROM passkey")
        options = generate_authentication_options(
            rp_id=rp_id,
            allow_credentials=[PublicKeyCredentialDescriptor(id=r["credential_id"]) for r in existing],
            user_verification=UserVerificationRequirement.REQUIRED,  # see passkeys.py
        )
        entry["challenge"] = options.challenge
        return JSONResponse(options_to_json_dict(options))

    @mcp.custom_route("/login/verify", methods=["POST"])
    async def login_verify(request: Request) -> Response:
        if not (entry := pending(request)):
            return bad("unknown or expired sign-in request. Start again from Claude.")
        challenge = entry.pop("challenge", None)  # single use: a failed attempt needs new options
        if challenge is None:
            return bad("no challenge was issued. Press the button again.")
        try:
            credential = parse_authentication_credential_json(str((await request.form()).get("credential", "")))
            passkey = await pool.fetchrow(
                "SELECT public_key, sign_count FROM passkey WHERE credential_id = $1", credential.raw_id
            )
            if not passkey:
                return bad("this passkey is not registered.")
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=rp_id,
                expected_origin=origin,
                credential_public_key=passkey["public_key"],
                credential_current_sign_count=passkey["sign_count"],
                require_user_verification=True,
            )
        except (WebAuthnException, ValueError) as e:  # ValueError: malformed JSON or base64url
            return bad(str(e))
        await pool.execute(
            "UPDATE passkey SET sign_count = $1 WHERE credential_id = $2", verified.new_sign_count, credential.raw_id
        )
        provider.pending.pop(request.query_params["req"], None)  # may have been dropped meanwhile (MAX_PENDING)
        params: AuthorizationParams = entry["params"]
        code = await provider.create_code(entry["client_id"], params)
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), 303)
