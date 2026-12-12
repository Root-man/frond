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
