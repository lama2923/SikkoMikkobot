from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

from storage import Database


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


PROPOSAL_OPEN = "open"
PROPOSAL_PASSED = "passed"
PROPOSAL_FAILED = "failed"
PROPOSAL_PROCESSING = "processing"
PROPOSAL_MERGED = "merged"
PROPOSAL_REJECTED = "rejected"
PROPOSAL_EXECUTED = "executed"
PROPOSAL_ERRORED = "errored"

KIND_CODE = "code"
KIND_ACTION = "action"

VOTE_YES = "yes"
VOTE_NO = "no"


@dataclass(frozen=True, slots=True)
class Proposal:
    id: int
    guild_id: int
    author_id: int
    title: str
    body: str
    kind: str
    status: str
    created_at: str
    deadline_at: str
    finalized_at: str | None
    message_id: int | None
    channel_id: int | None
    yes_count: int
    no_count: int
    result: dict | None


@dataclass(frozen=True, slots=True)
class Vote:
    proposal_id: int
    voter_id: int
    choice: str
    voted_at: str


class ProposalStore:
    def __init__(self, db: Database):
        self._db = db

    @staticmethod
    def _to_proposal(row) -> Proposal:
        result_raw = row["result"]
        result = json.loads(result_raw) if result_raw else None
        return Proposal(
            id=row["id"],
            guild_id=row["guild_id"],
            author_id=row["author_id"],
            title=row["title"],
            body=row["body"],
            kind=row["kind"],
            status=row["status"],
            created_at=row["created_at"],
            deadline_at=row["deadline_at"],
            finalized_at=row["finalized_at"],
            message_id=row["message_id"],
            channel_id=row["channel_id"],
            yes_count=row["yes_count"],
            no_count=row["no_count"],
            result=result,
        )

    async def create(
        self,
        guild_id: int,
        author_id: int,
        title: str,
        body: str,
        kind: str,
        deadline_at: str,
    ) -> Proposal:
        cursor = await self._db.conn.execute(
            "INSERT INTO proposals (guild_id, author_id, title, body, kind, status, created_at, deadline_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (guild_id, author_id, title, body, kind, PROPOSAL_OPEN, _utc_now(), deadline_at),
        )
        await self._db.conn.commit()
        proposal_id = cursor.lastrowid
        await cursor.close()
        return await self.get(proposal_id)

    async def get(self, proposal_id: int) -> Proposal | None:
        row = await self._db.fetch_one(
            "SELECT * FROM proposals WHERE id=?", (proposal_id,)
        )
        return self._to_proposal(row) if row else None

    async def by_message(self, message_id: int) -> Proposal | None:
        row = await self._db.fetch_one(
            "SELECT * FROM proposals WHERE message_id=?", (message_id,)
        )
        return self._to_proposal(row) if row else None

    async def vote_of(self, proposal_id: int, voter_id: int) -> str | None:
        row = await self._db.fetch_one(
            "SELECT choice FROM votes WHERE proposal_id=? AND voter_id=?",
            (proposal_id, voter_id),
        )
        return row["choice"] if row else None

    async def list_by_guild(self, guild_id: int, status: str | None = None) -> list[Proposal]:
        if status is None:
            rows = await self._db.fetch_all(
                "SELECT * FROM proposals WHERE guild_id=? ORDER BY id DESC", (guild_id,)
            )
        else:
            rows = await self._db.fetch_all(
                "SELECT * FROM proposals WHERE guild_id=? AND status=? ORDER BY id DESC",
                (guild_id, status),
            )
        return [self._to_proposal(r) for r in rows]

    async def list_status(self, status: str, limit: int = 50) -> list[Proposal]:
        rows = await self._db.fetch_all(
            "SELECT * FROM proposals WHERE status=? ORDER BY id ASC LIMIT ?",
            (status, limit),
        )
        return [self._to_proposal(r) for r in rows]

    async def set_message(self, proposal_id: int, channel_id: int, message_id: int) -> None:
        await self._db.execute(
            "UPDATE proposals SET channel_id=?, message_id=? WHERE id=?",
            (channel_id, message_id, proposal_id),
        )

    async def record_vote(self, proposal_id: int, voter_id: int, choice: str) -> tuple[int, int, bool]:
        previous = await self._db.fetch_one(
            "SELECT choice FROM votes WHERE proposal_id=? AND voter_id=?",
            (proposal_id, voter_id),
        )
        if previous is not None:
            if previous["choice"] == choice:
                yes, no = await self._tally(proposal_id)
                return yes, no, False
            await self._db.conn.execute(
                "UPDATE votes SET choice=?, voted_at=? WHERE proposal_id=? AND voter_id=?",
                (choice, _utc_now(), proposal_id, voter_id),
            )
        else:
            await self._db.conn.execute(
                "INSERT INTO votes (proposal_id, voter_id, choice, voted_at) VALUES (?, ?, ?, ?)",
                (proposal_id, voter_id, choice, _utc_now()),
            )
        await self._db.conn.commit()
        await self._sync_counts(proposal_id)
        yes, no = await self._tally(proposal_id)
        return yes, no, True

    async def _sync_counts(self, proposal_id: int) -> None:
        yes = await self._db.fetch_one(
            "SELECT COUNT(*) AS c FROM votes WHERE proposal_id=? AND choice=?",
            (proposal_id, VOTE_YES),
        )
        no = await self._db.fetch_one(
            "SELECT COUNT(*) AS c FROM votes WHERE proposal_id=? AND choice=?",
            (proposal_id, VOTE_NO),
        )
        await self._db.execute(
            "UPDATE proposals SET yes_count=?, no_count=? WHERE id=?",
            (yes["c"] if yes else 0, no["c"] if no else 0, proposal_id),
        )

    async def _tally(self, proposal_id: int) -> tuple[int, int]:
        yes = await self._db.fetch_one(
            "SELECT COUNT(*) AS c FROM votes WHERE proposal_id=? AND choice=?",
            (proposal_id, VOTE_YES),
        )
        no = await self._db.fetch_one(
            "SELECT COUNT(*) AS c FROM votes WHERE proposal_id=? AND choice=?",
            (proposal_id, VOTE_NO),
        )
        return (yes["c"] if yes else 0, no["c"] if no else 0)

    async def finalize(self, proposal_id: int, status: str, result: dict | None = None) -> None:
        await self._db.execute(
            "UPDATE proposals SET status=?, finalized_at=?, result=? WHERE id=?",
            (status, _utc_now(), json.dumps(result, ensure_ascii=False) if result else None, proposal_id),
        )

    async def set_status(self, proposal_id: int, status: str, result: dict | None = None) -> None:
        await self._db.execute(
            "UPDATE proposals SET status=?, result=? WHERE id=?",
            (status, json.dumps(result, ensure_ascii=False) if result else None, proposal_id),
        )

    async def revive(
        self, proposal_id: int, deadline_at: str, status: str = PROPOSAL_OPEN
    ) -> None:
        await self._db.execute(
            "UPDATE proposals SET status=?, finalized_at=NULL, result=NULL, deadline_at=? WHERE id=?",
            (status, deadline_at, proposal_id),
        )

    async def expired_open(self, now_iso: str) -> list[Proposal]:
        rows = await self._db.fetch_all(
            "SELECT * FROM proposals WHERE status=? AND deadline_at <= ? ORDER BY id ASC",
            (PROPOSAL_OPEN, now_iso),
        )
        return [self._to_proposal(r) for r in rows]
