from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Annotated, Literal, TypedDict
from zoneinfo import ZoneInfo

import asyncpg
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from frond.locations import ALIVE, clean_name, not_found, tool

# Keep in step with the check constraint on schedule.action in schema.sql.
Action = Literal["water", "mist", "clean", "fertilize", "repot", "prune", "rotate", "inspect", "other"]
EveryDays = Annotated[int, Field(ge=1, le=366)]
# Far enough from Python's year 9999 that next_due + every_days and the season end always fit in a date.
Day = Annotated[date, Field(lt=date(9000, 1, 1))]
Id = Annotated[int, Field(ge=1, le=2**63 - 1)]


class Schedule(TypedDict):
    id: int
    plant: str
    location: str | None
    action: Action
    every_days: int
    next_due: date
    ends_on: date
    notes: str
    active: bool


def select(source: str = "schedule") -> str:
    """Schedules from `source` (the table or a CTE of changed rows), with plant and location names. $1 is today."""
    return f"""SELECT s.id, p.name AS plant, l.name AS location, s.action, s.every_days, s.next_due, s.ends_on,
            s.notes, $1::date <= s.ends_on AS active
        FROM {source} s JOIN plant p ON p.id = s.plant_id LEFT JOIN location l ON l.id = p.location_id"""


class LogEntry(TypedDict):
    at: datetime
    skipped: bool
    by: str


class ListedSchedule(Schedule):
    log: list[LogEntry]  # the last 5 presses, newest first


ORDER = "ORDER BY lower(p.name), s.action, s.id"


def season_end(day: date) -> date:
    """The last day of the meteorological season (Dec–Feb, Mar–May, Jun–Aug, Sep–Nov) that contains `day`."""
    last_month = day.month // 3 * 3 + 2  # 14 means February of the next year
    year, month = day.year + last_month // 13, (last_month - 1) % 12 + 1
    return date(year, month + 1, 1) - timedelta(days=1)


def check(today: date, next_due: date | None, ends_on: date | None, schedule_ends_on: date) -> None:
    """Check the dates the caller gave. A press may move next_due past ends_on: that is the season's last task done."""
    if ends_on is not None and ends_on < today:
        raise ToolError(f"ends_on ({ends_on}) must not be before today ({today}).")
    if next_due is not None and next_due > schedule_ends_on:
        raise ToolError(f"next_due ({next_due}) must not be after ends_on ({schedule_ends_on}).")


def register(mcp: MCPServer, pool: asyncpg.Pool, clock: Callable[[], datetime], tz: ZoneInfo) -> None:
    def today() -> date:
        return clock().astimezone(tz).date()

    def gone(id: int) -> ToolError:
        return ToolError(f"No schedule with id {id}.")

    @tool(mcp)
    async def list_schedules(plant: str | None = None, include_ended: bool = False) -> list[ListedSchedule]:
        """List the schedules of one plant, or of all plants, sorted by plant name, then action, each with its last
        5 care log entries (✅ done or ⏭ skipped on Telegram), newest first.
        Ended schedules (today after ends_on) are left out unless `include_ended`."""
        async with pool.acquire() as conn:
            if plant is not None:
                plant = clean_name(plant, "plant")
                if not await conn.fetchval(f"SELECT 1 FROM plant WHERE lower(name) = lower($1) AND {ALIVE}", plant):
                    raise await not_found(conn, plant, "plant")
            rows = await conn.fetch(
                f"""{select()} WHERE s.{ALIVE} AND p.{ALIVE} AND ($2 OR lower(p.name) = lower($3))
                AND ($4 OR $1 <= s.ends_on) {ORDER}""",
                today(), plant is None, plant, include_ended,
            )
            logs = await conn.fetch(
                """SELECT schedule_id, at, skipped, "by" FROM (
                    SELECT *, row_number() OVER (PARTITION BY schedule_id ORDER BY at DESC, id DESC) AS n
                    FROM care_log WHERE schedule_id = any($1)
                ) c WHERE n <= 5 ORDER BY at DESC, id DESC""",
                [r["id"] for r in rows],
            )
        log = defaultdict(list)
        for entry in logs:
            log[entry["schedule_id"]].append({"at": entry["at"], "skipped": entry["skipped"], "by": entry["by"]})
        return [dict(r) | {"log": log[r["id"]]} for r in rows]

    @tool(mcp)
    async def create_schedule(
        plant: str,
        action: Action,
        every_days: EveryDays,
        next_due: Day | None = None,
        ends_on: Day | None = None,
        notes: str = "",
    ) -> Schedule:
        """Create a schedule: do `action` for `plant` every `every_days` days, counted from the last time it was done.
        next_due defaults to today; ends_on defaults to the end of the meteorological season that contains next_due."""
        plant = clean_name(plant, "plant")
        now = today()
        next_due = next_due or now
        ends_on = ends_on or season_end(next_due)
        check(now, next_due, ends_on, ends_on)
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""WITH changed AS (
                    INSERT INTO schedule (plant_id, action, every_days, next_due, ends_on, notes)
                    SELECT id, $2, $3, $4, $5, $6 FROM plant WHERE lower(name) = lower($7) AND {ALIVE} RETURNING *
                ) {select("changed")}""",
                now, action, every_days, next_due, ends_on, notes, plant,
            )
            if not row:
                raise await not_found(conn, plant, "plant")
        return dict(row)

    @tool(mcp)
    async def update_schedule(
        id: Id,
        action: Action | None = None,
        every_days: EveryDays | None = None,
        next_due: Day | None = None,
        ends_on: Day | None = None,
        notes: str | None = None,
    ) -> Schedule:
        """Update a schedule by id. Only the given fields change. A changed every_days counts from the last press:
        next_due becomes that day + every_days (unless next_due is given), or stays as it is if it was never pressed.
        If that falls after ends_on, nothing more is due this season. An ended schedule is revived by a later ends_on."""
        now = today()
        async with pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                f"""WITH changed AS (
                    UPDATE schedule SET action = coalesce($3, action), every_days = coalesce($4, every_days),
                        next_due = coalesce($5, CASE WHEN $4 <> every_days THEN (
                            SELECT (max(at) AT TIME ZONE $8)::date + $4 FROM care_log WHERE schedule_id = schedule.id
                        ) END, next_due),
                        ends_on = coalesce($6, ends_on), notes = coalesce($7, notes)
                    WHERE id = $2 AND {ALIVE} AND plant_id IN (SELECT id FROM plant WHERE {ALIVE}) RETURNING *
                ) {select("changed")}""",
                now, id, action, every_days, next_due, ends_on, notes, tz.key,
            )
            if not row:
                raise gone(id)
            check(now, next_due, ends_on, row["ends_on"])  # raising rolls the update back
        return dict(row)

    @tool(mcp)
    async def delete_schedule(id: Id) -> Schedule:
        """Delete a schedule by id. Its care log stays."""
        row = await pool.fetchrow(
            f"""WITH changed AS (
                UPDATE schedule SET deleted_at = $3
                WHERE id = $2 AND {ALIVE} AND plant_id IN (SELECT id FROM plant WHERE {ALIVE}) RETURNING *
            ) {select("changed")}""",
            today(), id, clock(),
        )
        if not row:
            raise gone(id)
        return dict(row)
