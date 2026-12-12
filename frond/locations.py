from collections.abc import Callable
from datetime import datetime
from typing import TypedDict

import asyncpg
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError


class Location(TypedDict):
    name: str
    light: str
    humidity: str
    notes: str


COLUMNS = "name, light, humidity, notes"
ALIVE = "deleted_at IS NULL"


def clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ToolError("A location name must not be blank.")
    return name


async def not_found(conn, name: str) -> ToolError:
    names = await conn.fetchval(f"SELECT string_agg(name, ', ' ORDER BY lower(name)) FROM location WHERE {ALIVE}")
    existing = f"Existing: {names}." if names else "There are no locations yet."
    return ToolError(f'No location named "{name}". {existing}')


async def name_taken(conn, name: str) -> ToolError:
    existing = await conn.fetchval(f"SELECT name FROM location WHERE lower(name) = lower($1) AND {ALIVE}", name)
    return ToolError(f'A location named "{existing}" already exists.')


def register(mcp: MCPServer, pool: asyncpg.Pool, clock: Callable[[], datetime]) -> None:
    @mcp.tool()
    async def list_locations() -> list[Location]:
        """List all locations, sorted by name."""
        rows = await pool.fetch(f"SELECT {COLUMNS} FROM location WHERE {ALIVE} ORDER BY lower(name)")
        return [dict(r) for r in rows]

    @mcp.tool()
    async def get_location(name: str) -> Location:
        """Get a location by name (case-insensitive)."""
        name = clean_name(name)
        async with pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {COLUMNS} FROM location WHERE lower(name) = lower($1) AND {ALIVE}", name)
            if not row:
                raise await not_found(conn, name)
        return dict(row)

    @mcp.tool()
    async def create_location(name: str, light: str = "", humidity: str = "", notes: str = "") -> Location:
        """Create a location. light, humidity and notes are free text."""
        name = clean_name(name)
        async with pool.acquire() as conn:
            try:
                row = await conn.fetchrow(
                    f"INSERT INTO location (name, light, humidity, notes) VALUES ($1, $2, $3, $4) RETURNING {COLUMNS}",
                    name, light, humidity, notes,
                )
            except asyncpg.UniqueViolationError:
                raise await name_taken(conn, name) from None
        return dict(row)

    @mcp.tool()
    async def update_location(
        name: str,
        new_name: str | None = None,
        light: str | None = None,
        humidity: str | None = None,
        notes: str | None = None,
    ) -> Location:
        """Update a location found by name. Only the given fields change; "" clears a free-text field."""
        name = clean_name(name)
        if new_name is not None:
            new_name = clean_name(new_name)
        async with pool.acquire() as conn:
            try:
                row = await conn.fetchrow(
                    f"""UPDATE location SET name = coalesce($2, name), light = coalesce($3, light),
                        humidity = coalesce($4, humidity), notes = coalesce($5, notes)
                    WHERE lower(name) = lower($1) AND {ALIVE} RETURNING {COLUMNS}""",
                    name, new_name, light, humidity, notes,
                )
            except asyncpg.UniqueViolationError:
                raise await name_taken(conn, new_name) from None
            if not row:
                raise await not_found(conn, name)
        return dict(row)

    @mcp.tool()
    async def delete_location(name: str) -> Location:
        """Delete a location found by name. Its name can then be reused."""
        name = clean_name(name)
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE location SET deleted_at = $2 WHERE lower(name) = lower($1) AND {ALIVE} RETURNING {COLUMNS}",
                name, clock(),
            )
            if not row:
                raise await not_found(conn, name)
        return dict(row)
