from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite


@dataclass(frozen=True, slots=True)
class Room:
    guild_id: int
    channel_id: int
    owner_id: int
    name: str
    locked: bool
    user_limit: int | None
    created_at: str


_SCHEMA_VERSION = "2"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    guild_id    INTEGER NOT NULL,
    channel_id  INTEGER NOT NULL,
    owner_id    INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    locked      INTEGER NOT NULL DEFAULT 0,
    user_limit  INTEGER,
    created_at  TEXT    NOT NULL,
    UNIQUE (guild_id, owner_id),
    UNIQUE (guild_id, channel_id)
);

CREATE INDEX IF NOT EXISTS idx_rooms_owner ON rooms (guild_id, owner_id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proposals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id     INTEGER NOT NULL,
    author_id    INTEGER NOT NULL,
    title        TEXT    NOT NULL,
    body         TEXT    NOT NULL,
    kind         TEXT    NOT NULL DEFAULT 'code',
    status       TEXT    NOT NULL DEFAULT 'open',
    created_at   TEXT    NOT NULL,
    deadline_at  TEXT    NOT NULL,
    finalized_at TEXT,
    message_id   INTEGER,
    channel_id   INTEGER,
    yes_count    INTEGER NOT NULL DEFAULT 0,
    no_count     INTEGER NOT NULL DEFAULT 0,
    result       TEXT
);

CREATE INDEX IF NOT EXISTS idx_proposals_guild_status ON proposals (guild_id, status);

CREATE TABLE IF NOT EXISTS votes (
    proposal_id  INTEGER NOT NULL,
    voter_id    INTEGER NOT NULL,
    choice      TEXT    NOT NULL,
    voted_at    TEXT    NOT NULL,
    PRIMARY KEY (proposal_id, voter_id)
);

CREATE INDEX IF NOT EXISTS idx_votes_proposal ON votes (proposal_id);
"""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DuplicateEntry(LookupError):
    pass


class Database:
    def __init__(self, path: Path):
        self._path = path
        self._db: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Database.open() cagrilmadi")
        return self._db

    async def open(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.execute("PRAGMA synchronous=NORMAL")
        await self.conn.executescript(_SCHEMA)
        await self.set_meta("schema_version", _SCHEMA_VERSION)
        await self.conn.commit()

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def execute(self, sql: str, params: tuple = ()) -> int:
        cursor = await self.conn.execute(sql, params)
        await self.conn.commit()
        return cursor.rowcount

    async def fetch_one(self, sql: str, params: tuple = ()) -> aiosqlite.Row | None:
        cursor = await self.conn.execute(sql, params)
        row = await cursor.fetchone()
        await cursor.close()
        return row

    async def fetch_all(self, sql: str, params: tuple = ()) -> list[aiosqlite.Row]:
        cursor = await self.conn.execute(sql, params)
        rows = await cursor.fetchall()
        await cursor.close()
        return rows

    async def set_meta(self, key: str, value: Any) -> None:
        await self.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    async def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = await self.fetch_one("SELECT value FROM meta WHERE key=?", (key,))
        return row["value"] if row else default

    async def meta_entries(self) -> list[tuple[str, str]]:
        cursor = await self.conn.execute("SELECT key, value FROM meta ORDER BY key")
        rows = await cursor.fetchall()
        await cursor.close()
        return [(row["key"], row["value"]) for row in rows]

    @staticmethod
    def _to_room(row: aiosqlite.Row) -> Room:
        return Room(
            guild_id=row["guild_id"],
            channel_id=row["channel_id"],
            owner_id=row["owner_id"],
            name=row["name"],
            locked=bool(row["locked"]),
            user_limit=row["user_limit"],
            created_at=row["created_at"],
        )

    async def room_by_owner(self, guild_id: int, owner_id: int) -> Room | None:
        row = await self.fetch_one(
            "SELECT * FROM rooms WHERE guild_id=? AND owner_id=?", (guild_id, owner_id)
        )
        return self._to_room(row) if row else None

    async def room_by_channel(self, channel_id: int) -> Room | None:
        row = await self.fetch_one(
            "SELECT * FROM rooms WHERE channel_id=?", (channel_id,)
        )
        return self._to_room(row) if row else None

    async def create_room(
        self,
        guild_id: int,
        channel_id: int,
        owner_id: int,
        name: str,
        user_limit: int | None,
    ) -> Room:
        try:
            cursor = await self.conn.execute(
                "INSERT INTO rooms (guild_id, channel_id, owner_id, name, locked, user_limit, created_at) "
                "VALUES (?, ?, ?, ?, 0, ?, ?)",
                (guild_id, channel_id, owner_id, name, user_limit, _utc_now()),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateEntry(str(exc)) from exc
        await self.conn.commit()
        await cursor.close()
        return Room(
            guild_id=guild_id,
            channel_id=channel_id,
            owner_id=owner_id,
            name=name,
            locked=False,
            user_limit=user_limit,
            created_at=_utc_now(),
        )

    async def delete_room(self, channel_id: int) -> bool:
        count = await self.execute("DELETE FROM rooms WHERE channel_id=?", (channel_id,))
        return count > 0

    async def set_locked(self, channel_id: int, locked: bool) -> bool:
        count = await self.execute(
            "UPDATE rooms SET locked=? WHERE channel_id=?", (int(locked), channel_id)
        )
        return count > 0

    async def set_name(self, channel_id: int, name: str) -> bool:
        count = await self.execute(
            "UPDATE rooms SET name=? WHERE channel_id=?", (name, channel_id)
        )
        return count > 0

    async def set_user_limit(self, channel_id: int, user_limit: int) -> bool:
        count = await self.execute(
            "UPDATE rooms SET user_limit=? WHERE channel_id=?", (user_limit, channel_id)
        )
        return count > 0

    async def set_owner(self, channel_id: int, owner_id: int) -> bool:
        count = await self.execute(
            "UPDATE rooms SET owner_id=? WHERE channel_id=?", (owner_id, channel_id)
        )
        return count > 0
