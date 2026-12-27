# frond

A small self-hosted service for looking after houseplants, similar to [Planta](https://getplanta.com)
but run by an agent instead of a phone app. You manage plants, locations and care schedules by
talking to Claude, which uses frond's **MCP server**. A **Telegram bot** sends one reminder a day
listing what is due, with buttons to mark each task done or skipped. That is the whole interface.

It keeps its data in Postgres. It is a personal project: when something breaks, a digest is missed
and nobody is paged.

## Example

1. *"Add a location: living room shelf, dedicated lamp on 07:00–23:00, humidity kept at 40–60%."*
   Claude calls `create_location`.
2. *"Add a plant there: Dragon tree 'Magenta', call it Dragon. Pot 30 cm wide, no drainage hole,
   50 cm tall, excellent condition."* Claude calls `create_plant`.
3. Claude proposes a winter schedule from those conditions, e.g. water every 10 days and no
   fertilizing, and calls `create_schedule`. The schedule ends with the season (28 February).
4. On the due day at 18:00 the bot sends *"🌿 Living room shelf: 💧 Water Dragon"* with ✅ and ⏭.
5. Water the plant and press ✅. The next watering is due 10 days after the press.
6. On 1 March the bot says the winter schedules have ended, and you ask Claude for spring ones.

## Features (MVP)

- **Locations:** CRUD over MCP. Name, light, humidity, notes. Soft-deleted.
- **Plants:** CRUD over MCP. Name, species, location, pot, size, health, notes. Soft-deleted. A
  dated **journal** of notes records how the plant changes over time.
- **Schedules:** each plant has its own list, empty by default. A schedule is an action (water,
  mist, clean, fertilize, repot, prune, rotate, inspect, other) repeating every N days until the
  end of a season.
- **Care log:** every ✅ and ⏭ is recorded with a timestamp and who pressed it, so Claude can look
  at the history before it proposes new schedules.
- **Daily digest on Telegram:** one message at a configured time listing everything due today or
  overdue, grouped by location, with ✅ (done) and ⏭ (skip) per task.
- **Season-end notice:** a separate Telegram message when schedules reach their end date.
- **Photos:** send one to the Telegram chat and pick the plant; it becomes a journal entry with the
  caption as its text. Claude can look at every photo, so *"check Dragon"* compares the newest one
  with the older ones. A plant's picture is its newest photo.

Not in the MVP: an admin UI for the data (Claude is the UI), user accounts, vacation mode,
marking tasks done over MCP or for another day, plant identification, weather, built-in care
recommendations (Claude decides these), missed-digest catch-up, alerting.

## Architecture

```
 Claude (custom connector)                     Telegram (your chat or a group)
          │ HTTPS                                        ▲ │ long polling, outbound only
          ▼                                              │ ▼
 HTTPS proxy ───────► frond (one pod, one process) ──────┘
                       ├ /mcp            MCP, streamable HTTP, needs a bearer token
                       ├ OAuth endpoints  /authorize /token /register /.well-known/*
                       ├ /login, /setup   passkey pages (the only web UI)
                       ├ Telegram bot     ✅ / ⏭ callbacks, photos
                       └ daily job        digest + season-end notice at FROND_NOTIFY_TIME
                              │
                              ▼
                       Postgres: database "frond", role "frond"
```

One process, one container, **one replica** (`Recreate`): two pods would mean two Telegram
pollers and two digests a day.

### Stack

| Piece | Choice | Why |
|---|---|---|
| Language | Python 3.13+ | The best ecosystem for the three hard parts below. |
| MCP + OAuth | official `mcp` SDK (FastMCP) | Comes with the OAuth 2.1 authorization-server endpoints that remote MCP connectors expect (metadata, dynamic client registration, PKCE). frond only provides storage and the login step. |
| Passkeys | `webauthn` (py_webauthn) | Verifies WebAuthn registration and assertion server-side. |
| Telegram | `python-telegram-bot` with JobQueue | Long polling (no inbound webhook), inline buttons, daily job in the same event loop. |
| Database | Postgres through `asyncpg`, plain SQL | A handful of small tables needs no ORM. |
| Server | `uvicorn` | Runs the Starlette app FastMCP builds, alongside the bot in one `asyncio` loop. |

## MCP tools

CRUD for three things, plus `get_photo`. Each CRUD tool returns the records it touched.

| Location | Plant | Schedule |
|---|---|---|
| `list_locations` | `list_plants` (optionally by location) | `list_schedules` (by plant, or all; with the last log entries) |
| `get_location` | `get_plant` (with schedules and journal) | `create_schedule` |
| `create_location` | `create_plant` | `update_schedule` |
| `update_location` | `update_plant` | `delete_schedule` |
| `delete_location` | `delete_plant` | |
| | `add_journal_entry` | |
| | `get_photo` (one image, by the `photo_id` in plants and journal entries) | |

Plants and locations are addressed by **name**. Nothing marks a task done over MCP: that is
Telegram's job.

## Data model

Most plant attributes have no fixed format: "bright indirect, lamp 07–23", "40–60%, humidifier",
"two yellow leaves at the bottom, otherwise fine". They are **free text** written and read by the
agent. Only what the code acts on is structured.

| Table | Structured | Free text |
|---|---|---|
| `location` | `id`, `name`, `deleted_at` | `light`, `humidity`, `notes` |
| `plant` | `id`, `name`, `location_id` (nullable), `deleted_at` | `species`, `pot`, `size`, `health`, `notes` |
| `journal` | `id`, `plant_id`, `written_at` | `text` |
| `photo` | `journal_id`, `jpeg` (the picture itself) | — |
| `schedule` | `id`, `plant_id`, `action` (fixed list), `every_days` (1–366), `next_due` (date), `ends_on` (date), `deleted_at` | `notes` (e.g. "until runoff, let top 3 cm dry") |
| `care_log` | `id`, `schedule_id`, `at` (timestamp), `skipped` (bool), `by` (Telegram name) | — |

Plus the auth tables: passkey credentials, OAuth clients and tokens.

- **Soft delete.** Deleting a plant or location sets `deleted_at`; it disappears from lists and
  the digest, and its history stays. A location cannot be deleted while it has a plant that is
  not deleted.
- **Unique names.** `name` is unique among the plants that are not deleted, and the same for
  locations (partial unique indexes), so Claude can refer to them by name. Names are at most 50
  characters with no line breaks or other control characters, since each is one line of the digest.
- **Health** holds the current state; the **journal** holds how it got there.

## Schedules

Like Planta, a schedule is an **interval since the last time the task was done**, not a calendar
rule. Unlike Planta, it is **seasonal**: a watering rhythm that suits July drowns a plant in
January, so every schedule ends and is replaced by a new one that Claude proposes.

- A schedule has `every_days`, `next_due` and `ends_on`. Creating one sets `next_due` to a given
  date or today, and `ends_on` to a given date or by default the last day of the meteorological
  season that contains `next_due` (end of February, May, August or November), so a spring
  schedule can be created in February.
- ✅ or ⏭ at time T sets `next_due = date(T) + every_days` and writes a `care_log` row. "Today" and
  `date(T)` are in `FROND_TZ`. ⏭ is for when the task is not needed (the soil is still wet), so it
  moves the schedule without pretending it was done.
- A task that is neither done nor skipped stays due: it is listed as overdue, with how many days
  late, in every digest until it is pressed. So doing it late moves every later occurrence.
- Changing `every_days` takes effect from the last press. If that lands after `ends_on`, nothing
  more is due this season; a press can do the same, which is how a season's last task ends.
- An ended schedule can still be edited; a later `ends_on` revives it.
- A schedule is active while `today <= ends_on`. What is due is
  `next_due <= today <= ends_on`.

A schedule therefore never builds up missed occurrences, and there is nothing to generate ahead
of time.

## Telegram

The bot reads only one chat, `FROND_TELEGRAM_CHAT_ID`. It can be a private chat or a group (so a
partner can press buttons too); updates from any other chat are ignored. It does not take commands.

In a group, turn off the bot's privacy mode (@BotFather, `/setprivacy`), then remove the bot from the
group and add it back. With privacy mode on it only sees photos sent as replies to its own messages.

- **Digest**, once a day at `FROND_NOTIFY_TIME`: tasks due today or overdue, grouped by location,
  each with ✅ and ⏭. If nothing is due, nothing is sent.
- **Pressing a button** records the press with the current timestamp and the presser's name, then
  edits the message: the line is struck through and its buttons removed. A press on a line that is
  no longer due (the same overdue task was pressed in another day's digest, or Claude rescheduled
  it) logs nothing, answers "no longer due" and strikes the line. A button for a schedule that was
  deleted in the meantime answers "gone".
- **Season-end notice:** schedules whose `ends_on` was yesterday are listed in one separate
  message, e.g. *"Winter schedules ended: Dragon (water), Fern (mist, water). Ask Claude for new
  ones."* A schedule already followed by a later one for the same plant and action is left out. The
  notice is sent even if the digest fails.
- **Photo:** the bot answers a photo with "Which plant?" and a button per plant. A press saves the
  photo and its caption to that plant's journal, in the largest size Telegram offers up to 700 KB.
  Each photo of an album is asked about separately. Images sent as files are ignored. An entry
  cannot be moved or deleted, so a photo saved to the wrong plant stays there.

If the pod is down at the digest time, that day's digest and notice are not sent. Overdue tasks
appear again the next day.

## Authentication

- **MCP** is protected by OAuth 2.1, as remote MCP connectors require. When you add frond as a
  custom connector in Claude, Claude registers itself (dynamic client registration) and sends
  you to frond's `/login` page, which names the app asking and the site the sign-in returns to:
  sign in only when that is Claude and you just started it, since anyone can register an app and
  send you a link. You sign in with a **passkey**, and Claude gets an access token
  plus a refresh token. Clients and tokens are stored in Postgres, so a restart does not
  disconnect Claude. To revoke access, remove the connector in Claude. Registered redirect URIs
  must be `https://`, or `http://` to localhost. Registration is open to anyone, so frond keeps
  at most 50 clients that never signed in (dropping the oldest) and 100 sign-ins in progress.
- **No passwords, one user.** `/setup#token=<FROND_SETUP_TOKEN>` registers a passkey while the
  token is set; every use adds one more passkey. The token is in the fragment, which the browser
  does not send, so it stays out of access logs. Unset the token to close setup. Passkeys must
  verify who holds them (PIN or biometrics), since the passkey is the only factor.
  If you lose your passkey, set a new token and register another.

Passkeys are bound to the hostname (`FROND_PUBLIC_URL`). Changing the hostname means registering
a new passkey.

## Configuration

All from environment variables:

| Variable | Example | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://frond:…@db:5432/frond` | Postgres connection string |
| `FROND_PUBLIC_URL` | `https://frond.example.com` | Public base URL: OAuth issuer and passkey origin |
| `FROND_SETUP_TOKEN` | random string | Enables `/setup` for registering passkeys; unset to close it |
| `FROND_TELEGRAM_TOKEN` | from @BotFather | Bot token |
| `FROND_TELEGRAM_CHAT_ID` | `123456789` | Your chat id, or a group's (negative) |
| `FROND_NOTIFY_TIME` | `18:00` | When the digest and notices are sent |
| `FROND_TZ` | `Europe/Tallinn` | Time zone for the send time, "today" and season boundaries |

## Local development

```sh
docker compose up -d          # Postgres 17 on localhost:5432, user/password/db: frond
python -m venv .venv && .venv/bin/pip install -e '.[test]'
export DATABASE_URL=postgresql://frond:frond@localhost:5432/frond
export FROND_PUBLIC_URL=http://localhost:8000   # browsers allow passkeys on http://localhost
.venv/bin/python -m frond
.venv/bin/pytest              # uses a separate frond_test database on the same Postgres
```

The schema is created at startup (`CREATE TABLE IF NOT EXISTS`). There is no migration tool until
the first change to an existing table needs one.

## Deployment

- **Image:** `ghcr.io/<owner>/frond:<version>`, built and pushed by GitHub Actions on a tag `v*`
  (`v0.1.0` → `0.1.0`), after the tests pass and the image is checked to run as non-root.
- **One replica**, replaced rather than rolled (see Architecture).
- **Database:** any Postgres; frond needs one database and a role that owns it, passed as
  `DATABASE_URL`. It does not care whether the server is shared with other apps. Backups are the
  host's job; `pg_dump` of the database is everything frond stores.
- **Exposure:** a public HTTPS hostname. The whole hostname must be routed, not only `/mcp`,
  because Claude must also reach the OAuth endpoints and your browser the login page. Everything
  except `/login`, `/setup` and the OAuth metadata needs a token.
- **Network:** outbound to Postgres and to Telegram's API (long polling, no inbound webhook).

## Decisions

- **Build it, don't adopt one.** Commercial apps (Planta, Greg, Blossom, Plant Parent) have no MCP
  or self-hosting. The closest open-source project, [HortusFox](https://github.com/danielbrendel/hortusfox-web),
  has community MCP servers, but it needs MariaDB, has no Telegram bot, and its reminders do not
  work like interval-since-last-done.
- **Claude is the UI.** No CRUD admin. The only web pages are passkey setup and login for OAuth.
- **MCP plans, Telegram executes.** Claude manages plants, locations and schedules; only Telegram
  marks tasks done or skipped.
- **Free text over schemas** for plant and location attributes. The agent writes them and reads
  them; the code never needs to.
- **Seasonal interval schedules** (`every_days` from the last press, ending with the season), not
  calendar rules. The season end is when Claude revisits them, since frond does not adjust
  schedules itself.
- **Soft delete** for plants and locations, so the care history survives.
- **Passkey only**, single user; a Telegram group is how a second person helps.
- **One process** for MCP, the bot and the daily job; one replica.
- **Personal-project reliability:** no catch-up for missed digests, no alerting, no backups of its
  own.
- **Photos come in through Telegram and are read over MCP.** Claude cannot pass on a picture attached
  to its chat: it would have to write the file out as base64 text.
- **Photos are stored in Postgres**, not on a volume or as Telegram file ids, so `pg_dump` is still
  everything and the pod stays stateless.

## Prior art

- [Planta](https://getplanta.com): the model for the schedules.
- [HortusFox](https://github.com/danielbrendel/hortusfox-web), self-hosted, PHP + MariaDB, with
  community MCP servers.
- [OpenPlantbook MCP](https://lobehub.com/mcp/rmrfslashbin-openplantbook-mcp): care requirements by
  species. A useful second connector for the agent when it sets up schedules.

## Status

The MVP is complete: app skeleton (#1), location tools (#2), plant tools (#3), plant journal (#4),
schedule tools (#5), passkey `/setup` (#6), OAuth 2.1 for `/mcp` with passkey `/login` (#7), the
daily digest (#8), button presses and the care log (#9), the season-end notice (#10), and the
container image released by GitHub Actions (#11). Photos came after it (#13). The test harness lives in `tests/`.
