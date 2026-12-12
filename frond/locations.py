import functools
import unicodedata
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
MAX_NAME = 50  # names are lines and button labels in the digest, which Telegram caps at 4096 characters


def tool(mcp: MCPServer):
    """mcp.tool(), with input that only Postgres rejects (a NUL byte, a number out of range) answered as a ToolError
    instead of the SDK's bare "Error executing tool"."""
    def decorate(fn):
        @functools.wraps(fn)
        async def wrapped(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except asyncpg.DataError as e:
                raise ToolError(f"Invalid input: {e}") from None
        return mcp.tool()(wrapped)
    return decorate


# `table` is "location" or "plant": both are addressed by a unique, case-insensitive name.
def clean_name(name: str, table: str = "location") -> str:
    name = name.strip()
    if not name:
        raise ToolError(f"A {table} name must not be blank.")
    if len(name) > MAX_NAME:
        raise ToolError(f"A {table} name must be at most {MAX_NAME} characters.")
    # A line break would split the name over two digest lines and the ✅ would strike the wrong one.
    if any(unicodedata.category(c) == "Cc" for c in name):
        raise ToolError(f"A {table} name must not contain line breaks, tabs or other control characters.")
    return name


async def not_found(conn, name: str, table: str = "location") -> ToolError:
    names = await conn.fetchval(f"SELECT string_agg(name, ', ' ORDER BY lower(name)) FROM {table} WHERE {ALIVE}")
    existing = f"Existing: {names}." if names else f"There are no {table}s yet."
    return ToolError(f'No {table} named "{name}". {existing}')


async def name_taken(conn, name: str, table: str = "location") -> ToolError:
    existing = await conn.fetchval(f"SELECT name FROM {table} WHERE lower(name) = lower($1) AND {ALIVE}", name)
    return ToolError(f'A {table} named "{existing}" already exists.')


def register(mcp: MCPServer, pool: asyncpg.Pool, clock: Callable[[], datetime]) -> None:
    @tool(mcp)
    async def list_locations() -> list[Location]:
        """List all locations, sorted by name."""
        rows = await pool.fetch(f"SELECT {COLUMNS} FROM location WHERE {ALIVE} ORDER BY lower(name)")
        return [dict(r) for r in rows]

    @tool(mcp)
    async def get_location(name: str) -> Location:
        """Get a location by name (case-insensitive)."""
        name = clean_name(name)
        async with pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {COLUMNS} FROM location WHERE lower(name) = lower($1) AND {ALIVE}", name)
            if not row:
                raise await not_found(conn, name)
        return dict(row)

    @tool(mcp)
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

    @tool(mcp)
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

    @tool(mcp)
    async def delete_location(name: str) -> Location:
        """Delete a location found by name. Its name can then be reused. Refused while it has plants."""
        name = clean_name(name)
        async with pool.acquire() as conn, conn.transaction():
            # Locked so that a plant cannot be moved in between the check and the delete (plants.location_id).
            await conn.execute(f"SELECT 1 FROM location WHERE lower(name) = lower($1) AND {ALIVE} FOR UPDATE", name)
            plants = await conn.fetchval(
                f"""SELECT string_agg(p.name, ', ' ORDER BY lower(p.name)) FROM plant p JOIN location l ON l.id = p.location_id
                WHERE lower(l.name) = lower($1) AND l.{ALIVE} AND p.{ALIVE}""",
                name,
            )
            if plants:
                raise ToolError(f'Location "{name}" still has plants: {plants}. Move or delete them first.')
            row = await conn.fetchrow(
                f"UPDATE location SET deleted_at = $2 WHERE lower(name) = lower($1) AND {ALIVE} RETURNING {COLUMNS}",
                name, clock(),
            )
            if not row:
                raise await not_found(conn, name)
        return dict(row)
