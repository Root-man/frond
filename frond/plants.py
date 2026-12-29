from collections.abc import Callable
from datetime import datetime
from typing import TypedDict
from zoneinfo import ZoneInfo

import asyncpg
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from frond import schedules
from frond.locations import ALIVE, clean_name, name_taken, not_found, tool


class Plant(TypedDict):
    name: str
    location: str | None
    species: str
    pot: str
    size: str
    health: str
    notes: str
    photo_id: int | None


class JournalEntry(TypedDict):
    written_at: datetime
    text: str
    photo_id: int | None


class PlantWithJournal(Plant):
    journal: list[JournalEntry]
    schedules: list[schedules.Schedule]


def select(source: str = "plant") -> str:
    """Plants from `source` (the table or a CTE of changed rows), with their location's name and newest photo."""
    return f"""SELECT p.name, l.name AS location, p.species, p.pot, p.size, p.health, p.notes,
            (SELECT max(ph.journal_id) FROM photo ph JOIN journal j ON j.id = ph.journal_id WHERE j.plant_id = p.id) AS photo_id
        FROM {source} p LEFT JOIN location l ON l.id = p.location_id"""


async def location_id(conn, location: str) -> int | None:
    """The id of a location by name; "" means no location. Inside a transaction, the location stays undeleted until it
    ends (FOR SHARE waits for, and blocks, delete_location's FOR UPDATE)."""
    location = location.strip()
    if not location:
        return None
    found = await conn.fetchval(
        f"SELECT id FROM location WHERE lower(name) = lower($1) AND {ALIVE} FOR SHARE", location
    )
    if found is None:
        raise await not_found(conn, location)
    return found


def register(mcp: MCPServer, pool: asyncpg.Pool, clock: Callable[[], datetime], tz: ZoneInfo) -> None:
    @tool(mcp)
    async def list_plants(location: str | None = None) -> list[Plant]:
        """List all plants, sorted by name; with `location`, only the plants there ("" for plants with no location).
        photo_id is a plant's newest photo, for get_photo."""
        async with pool.acquire() as conn:
            loc = await location_id(conn, location) if location is not None else None
            rows = await conn.fetch(
                f"{select()} WHERE p.{ALIVE} AND ($1 OR p.location_id IS NOT DISTINCT FROM $2) ORDER BY lower(p.name)",
                location is None, loc,
            )
        return [dict(r) for r in rows]

    @tool(mcp)
    async def get_plant(name: str) -> PlantWithJournal:
        """Get a plant by name (case-insensitive), with its journal, newest entry first, and its active schedules.
        A journal entry with a photo_id has a photo, and photo_id on the plant is the newest one: see them with get_photo."""
        name = clean_name(name, "plant")
        async with pool.acquire() as conn:
            row = await conn.fetchrow(f"{select()} WHERE lower(p.name) = lower($1) AND p.{ALIVE}", name)
            if not row:
                raise await not_found(conn, name, "plant")
            journal = await conn.fetch(
                f"""SELECT j.written_at, j.text, ph.journal_id AS photo_id
                FROM journal j JOIN plant p ON p.id = j.plant_id LEFT JOIN photo ph ON ph.journal_id = j.id
                WHERE lower(p.name) = lower($1) AND p.{ALIVE} ORDER BY j.written_at DESC, j.id DESC""",
                name,
            )
            active = await conn.fetch(
                f"""{schedules.select()} WHERE lower(p.name) = lower($2) AND p.{ALIVE} AND s.{ALIVE} AND $1 <= s.ends_on
                {schedules.ORDER}""",
                clock().astimezone(tz).date(), name,
            )
        return dict(row) | {"journal": [dict(r) for r in journal], "schedules": [dict(r) for r in active]}

    @tool(mcp)
    async def add_journal_entry(plant: str, text: str) -> JournalEntry:
        """Add a dated note to a plant's journal. Entries cannot be edited or deleted: correct one with a new entry."""
        plant = clean_name(plant, "plant")
        text = text.strip()
        if not text:
            raise ToolError("A journal entry must not be blank.")
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""INSERT INTO journal (plant_id, written_at, text)
                SELECT id, $2, $3 FROM plant WHERE lower(name) = lower($1) AND {ALIVE}
                RETURNING written_at, text, NULL::bigint AS photo_id""",
                plant, clock(), text,
            )
            if not row:
                raise await not_found(conn, plant, "plant")
        return dict(row)

    @tool(mcp)
    async def create_plant(
        name: str,
        location: str = "",
        species: str = "",
        pot: str = "",
        size: str = "",
        health: str = "",
        notes: str = "",
    ) -> Plant:
        """Create a plant, optionally in a location (by name). species, pot, size, health and notes are free text."""
        name = clean_name(name, "plant")
        try:
            async with pool.acquire() as conn, conn.transaction():
                loc = await location_id(conn, location)
                row = await conn.fetchrow(
                    f"""WITH changed AS (
                        INSERT INTO plant (name, location_id, species, pot, size, health, notes)
                        VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *
                    ) {select("changed")}""",
                    name, loc, species, pot, size, health, notes,
                )
        except asyncpg.UniqueViolationError:  # outside the transaction, which the violation aborted
            raise await name_taken(pool, name, "plant") from None
        return dict(row)

    @tool(mcp)
    async def update_plant(
        name: str,
        new_name: str | None = None,
        location: str | None = None,
        species: str | None = None,
        pot: str | None = None,
        size: str | None = None,
        health: str | None = None,
        notes: str | None = None,
    ) -> Plant:
        """Update a plant found by name. Only the given fields change; "" clears a free-text field or the location."""
        name = clean_name(name, "plant")
        if new_name is not None:
            new_name = clean_name(new_name, "plant")
        try:
            async with pool.acquire() as conn, conn.transaction():
                loc = await location_id(conn, location) if location is not None else None
                row = await conn.fetchrow(
                    f"""WITH changed AS (
                        UPDATE plant SET name = coalesce($2, name),
                            location_id = CASE WHEN $3 THEN $4 ELSE location_id END,
                            species = coalesce($5, species), pot = coalesce($6, pot), size = coalesce($7, size),
                            health = coalesce($8, health), notes = coalesce($9, notes)
                        WHERE lower(name) = lower($1) AND {ALIVE} RETURNING *
                    ) {select("changed")}""",
                    name, new_name, location is not None, loc, species, pot, size, health, notes,
                )
                if not row:
                    raise await not_found(conn, name, "plant")
        except asyncpg.UniqueViolationError:  # outside the transaction, which the violation aborted
            raise await name_taken(pool, new_name, "plant") from None
        return dict(row)

    @tool(mcp)
    async def delete_plant(name: str) -> Plant:
        """Delete a plant found by name. Its history stays; its name can then be reused."""
        name = clean_name(name, "plant")
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""WITH changed AS (
                    UPDATE plant SET deleted_at = $2 WHERE lower(name) = lower($1) AND {ALIVE} RETURNING *
                ) {select("changed")}""",
                name, clock(),
            )
            if not row:
                raise await not_found(conn, name, "plant")
        return dict(row)
