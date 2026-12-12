import hmac
from collections.abc import Callable
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import asyncpg
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from webauthn import generate_registration_options, verify_registration_response
from webauthn.helpers import options_to_json_dict, parse_client_data_json, parse_registration_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    UserVerificationRequirement,
)

from frond.config import Config

CHALLENGE_TTL = timedelta(minutes=5)
USER_ID = b"frond"  # the single user's handle: every passkey belongs to it

SETUP_PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>frond: register a passkey</title>
<h1>Register a passkey</h1>
<button type="button" id="register">Register passkey</button>
<p id="result" aria-live="polite"></p>
<script>
const result = document.getElementById("result");
// The token is in the fragment (/setup#token=…), which the browser never sends, so it stays out of access logs.
const headers = {"X-Setup-Token": new URLSearchParams(location.hash.slice(1)).get("token") || ""};
document.getElementById("register").onclick = async () => {
  result.textContent = "Waiting for the passkey…";
  try {
    const options = await fetch("/setup/options", {method: "POST", headers});
    if (!options.ok) throw new Error(await options.text());
    const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(await options.json());
    const credential = await navigator.credentials.create({publicKey});
    const verify = await fetch("/setup/verify", {
      method: "POST",
      headers: {...headers, "Content-Type": "application/json"},
      body: JSON.stringify(credential.toJSON()),
    });
    result.textContent = await verify.text();
  } catch (e) {
    result.textContent = `Registration failed: ${e.message}`;
  }
};
</script>
</html>
"""


def register(mcp: MCPServer, pool: asyncpg.Pool, clock: Callable[[], datetime], config: Config) -> None:
    """Add the /setup routes, only while FROND_SETUP_TOKEN is set: otherwise they 404 like any unknown path."""
    if not config.setup_token:
        return
    url = urlsplit(config.public_url)
    rp_id, origin = url.hostname, f"{url.scheme}://{url.netloc}"
    # shortcut: in memory, so a restart loses pending registrations; fine for one process (see the issue).
    challenges: dict[bytes, datetime] = {}

    def forbidden(request: Request) -> Response | None:
        token = request.headers.get("x-setup-token", "")
        if not hmac.compare_digest(token.encode(), config.setup_token.encode()):
            return PlainTextResponse("Wrong or missing setup token.", status_code=403)
        return None

    @mcp.custom_route("/setup", methods=["GET"])
    async def setup_page(request: Request) -> Response:
        return HTMLResponse(SETUP_PAGE)  # holds no secret; the token is checked on the two POSTs

    @mcp.custom_route("/setup/options", methods=["POST"])
    async def setup_options(request: Request) -> Response:
        if denied := forbidden(request):
            return denied
        existing = await pool.fetch("SELECT credential_id FROM passkey")
        options = generate_registration_options(
            rp_id=rp_id,
            rp_name="frond",
            user_id=USER_ID,
            user_name="frond",
            exclude_credentials=[PublicKeyCredentialDescriptor(id=r["credential_id"]) for r in existing],
            # A passkey is the only factor, so it must check who holds it (PIN or biometrics), not only a touch.
            authenticator_selection=AuthenticatorSelectionCriteria(user_verification=UserVerificationRequirement.REQUIRED),
        )
        now = clock()
        for challenge, issued_at in list(challenges.items()):
            if now - issued_at > CHALLENGE_TTL:
                del challenges[challenge]
        challenges[options.challenge] = now
        return JSONResponse(options_to_json_dict(options))

    @mcp.custom_route("/setup/verify", methods=["POST"])
    async def setup_verify(request: Request) -> Response:
        if denied := forbidden(request):
            return denied
        try:
            credential = parse_registration_credential_json((await request.body()).decode(errors="replace"))
            challenge = parse_client_data_json(credential.response.client_data_json).challenge
            issued_at = challenges.pop(challenge, None)
            if issued_at is None or clock() - issued_at > CHALLENGE_TTL:
                raise WebAuthnException("Unknown, used or expired challenge. Press the button again.")
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=rp_id,
                expected_origin=origin,
                require_user_verification=True,
            )
        except (WebAuthnException, ValueError) as e:  # ValueError: malformed base64url
            return PlainTextResponse(f"Registration failed: {e}", status_code=400)
        try:
            await pool.execute(
                "INSERT INTO passkey (credential_id, public_key, sign_count, created_at) VALUES ($1, $2, $3, $4)",
                verified.credential_id,
                verified.credential_public_key,
                verified.sign_count,
                clock(),
            )
        except asyncpg.UniqueViolationError:
            return PlainTextResponse("Registration failed: this passkey is already registered.", status_code=400)
        return PlainTextResponse("Passkey registered. You can close this page.")
