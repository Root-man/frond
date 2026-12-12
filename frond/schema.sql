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

CREATE TABLE IF NOT EXISTS passkey (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    credential_id bytea NOT NULL UNIQUE,
    public_key    bytea NOT NULL,
    sign_count    bigint NOT NULL,
    created_at    timestamptz NOT NULL
);
