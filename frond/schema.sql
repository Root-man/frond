-- Runs at every startup in one transaction: only idempotent statements.

CREATE TABLE IF NOT EXISTS location (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name       text NOT NULL,
    light      text NOT NULL DEFAULT '',
    humidity   text NOT NULL DEFAULT '',
    notes      text NOT NULL DEFAULT '',
    deleted_at timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS location_name_key ON location (lower(name)) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS plant (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text NOT NULL,
    location_id bigint REFERENCES location,
    species     text NOT NULL DEFAULT '',
    pot         text NOT NULL DEFAULT '',
    size        text NOT NULL DEFAULT '',
    health      text NOT NULL DEFAULT '',
    notes       text NOT NULL DEFAULT '',
    deleted_at  timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS plant_name_key ON plant (lower(name)) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS journal (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plant_id   bigint NOT NULL REFERENCES plant,
    written_at timestamptz NOT NULL,
    text       text NOT NULL
);

-- A photo is a journal entry with a picture; the entry's text is the photo's caption.
CREATE TABLE IF NOT EXISTS photo (
    journal_id bigint PRIMARY KEY REFERENCES journal,
    jpeg       bytea NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plant_id   bigint NOT NULL REFERENCES plant,
    action     text NOT NULL CHECK (action IN ('water', 'mist', 'clean', 'fertilize', 'repot', 'prune', 'rotate', 'inspect', 'other')),
    every_days integer NOT NULL CHECK (every_days > 0),
    next_due   date NOT NULL,
    ends_on    date NOT NULL,
    notes      text NOT NULL DEFAULT '',
    deleted_at timestamptz
);

-- One row per ✅ (skipped false) or ⏭ (skipped true) press. "by" is the presser's Telegram name.
CREATE TABLE IF NOT EXISTS care_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    schedule_id bigint NOT NULL REFERENCES schedule,
    at          timestamptz NOT NULL,
    skipped     boolean NOT NULL,
    "by"        text NOT NULL
);
CREATE INDEX IF NOT EXISTS care_log_schedule_id ON care_log (schedule_id, at);

CREATE TABLE IF NOT EXISTS passkey (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    credential_id bytea NOT NULL UNIQUE,
    public_key    bytea NOT NULL,
    sign_count    bigint NOT NULL,
    created_at    timestamptz NOT NULL
);

-- OAuth for /mcp. Codes and tokens are stored only as SHA-256 hashes.
CREATE TABLE IF NOT EXISTS oauth_client (
    client_id  text PRIMARY KEY,
    info       jsonb NOT NULL,  -- the SDK's OAuthClientInformationFull, as registered
    created_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_code (
    code_hash                        bytea PRIMARY KEY,
    client_id                        text NOT NULL REFERENCES oauth_client,
    redirect_uri                     text NOT NULL,
    redirect_uri_provided_explicitly boolean NOT NULL,
    code_challenge                   text NOT NULL,
    scopes                           text[] NOT NULL,
    expires_at                       timestamptz NOT NULL
);

-- One row per issued pair: refreshing or revoking deletes the row, so both tokens stop working.
CREATE TABLE IF NOT EXISTS oauth_token (
    access_hash        bytea PRIMARY KEY,
    refresh_hash       bytea NOT NULL UNIQUE,
    client_id          text NOT NULL REFERENCES oauth_client,
    scopes             text[] NOT NULL,
    access_expires_at  timestamptz NOT NULL,
    refresh_expires_at timestamptz NOT NULL
);
