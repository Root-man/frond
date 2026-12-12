from collections.abc import Callable
from datetime import datetime
from typing import TypedDict

import asyncpg
from mcp.server.mcpserver import MCPServer

from frond.locations import ALIVE, clean_name, name_taken, not_found


class Plant(TypedDict):
    name: str
    location: str | None
    species: str
    pot: str
    size: str
    health: str
    notes: str


def select(source: str = "plant") -> str:
    """Plants from `source` (the table or a CTE of changed rows), with their location's name."""
    return f"""SELECT p.name, l.name AS location, p.species, p.pot, p.size, p.health, p.notes
        FROM {source} p LEFT JOIN location l ON l.id = p.location_id"""


async def location_id(conn, location: str) -> int | None:
    """The id of a location by name; "" means no location."""
    location = location.strip()
    if not location:
        return None
    found = await conn.fetchval(f"SELECT id FROM location WHERE lower(name) = lower($1) AND {ALIVE}", location)
    if found is None:
        raise await not_found(conn, location)
    return found


def register(mcp: MCPServer, pool: asyncpg.Pool, clock: Callable[[], datetime]) -> None:
    @mcp.tool()
    async def list_plants(location: str | None = None) -> list[Plant]:
        """List all plants, sorted by name; with `location`, only the plants there ("" for plants with no location)."""
        async with pool.acquire() as conn:
            loc = await location_id(conn, location) if location is not None else None
            rows = await conn.fetch(
                f"{select()} WHERE p.{ALIVE} AND ($1 OR p.location_id IS NOT DISTINCT FROM $2) ORDER BY lower(p.name)",
                location is None, loc,
            )
        return [dict(r) for r in rows]

    @mcp.tool()
    async def get_plant(name: str) -> Plant:
        """Get a plant by name (case-insensitive)."""
        name = clean_name(name, "plant")
        async with pool.acquire() as conn:
            row = await conn.fetchrow(f"{select()} WHERE lower(p.name) = lower($1) AND p.{ALIVE}", name)
            if not row:
                raise await not_found(conn, name, "plant")
        return dict(row)

    @mcp.tool()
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
        async with pool.acquire() as conn:
            loc = await location_id(conn, location)
            try:
                row = await conn.fetchrow(
                    f"""WITH changed AS (
                        INSERT INTO plant (name, location_id, species, pot, size, health, notes)
                        VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *
                    ) {select("changed")}""",
                    name, loc, species, pot, size, health, notes,
                )
            except asyncpg.UniqueViolationError:
                raise await name_taken(conn, name, "plant") from None
        return dict(row)

    @mcp.tool()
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
        async with pool.acquire() as conn:
            loc = await location_id(conn, location) if location is not None else None
            try:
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
            except asyncpg.UniqueViolationError:
                raise await name_taken(conn, new_name, "plant") from None
            if not row:
                raise await not_found(conn, name, "plant")
        return dict(row)

    @mcp.tool()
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
