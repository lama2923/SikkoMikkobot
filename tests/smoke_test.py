from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from storage import Database, DuplicateEntry
from i18n import I18n
from proposals.storage import ProposalStore, VOTE_YES, VOTE_NO, PROPOSAL_OPEN, PROPOSAL_PASSED, PROPOSAL_FAILED


async def main() -> int:
    failures: list[str] = []

    def check(label: str, condition: bool):
        mark = "OK" if condition else "FAIL"
        print(f"[{mark}] {label}")
        if not condition:
            failures.append(label)

    with tempfile.TemporaryDirectory(prefix="sikkodb-") as tmp:
        db = Database(Path(tmp) / "rooms.sqlite3")
        await db.open()

        check("schema_version yazildi", await db.get_meta("schema_version") == "2")
        check("meta default yok", await db.get_meta("hayalci") is None)
        await db.set_meta("hayalci", "evet")
        check("meta kv upsert", await db.get_meta("hayalci") == "evet")

        await db.set_meta("locale:42", "tr")
        entries = await db.meta_entries()
        check("meta_entries lists kv", ("locale:42", "tr") in entries and ("schema_version", "2") in entries)

        room = await db.create_room(1, 100, 10, "merhaba", 5)
        check("oda olustu", room.owner_id == 10 and room.name == "merhaba")
        check("kilitsiz dogum", room.locked is False)

        got = await db.room_by_owner(1, 10)
        check("sahibinden okundu", got is not None and got.channel_id == 100)
        check("kanaldan okundu", (await db.room_by_channel(100)) is not None)
        check("yanlis sahibe bos", await db.room_by_owner(1, 11) is None)
        check("yanlis sunucuda bos", await db.room_by_owner(2, 10) is None)

        try:
            await db.create_room(1, 101, 10, "ikinci", None)
            check("ayni kisiye ikinci oda engelli", False)
        except DuplicateEntry:
            check("ayni kisiye ikinci oda engelli", True)

        try:
            await db.create_room(1, 100, 20, "ayni kanal", None)
            check("ayni kanala ikinci kayit engelli", False)
        except DuplicateEntry:
            check("ayni kanala ikinci kayit engelli", True)

        check("kilit acildi", await db.set_locked(100, True))
        check("kilit okundu", (await db.room_by_channel(100)).locked is True)
        check("ad degisti", await db.set_name(100, "yeni-ad"))
        check("ad okundu", (await db.room_by_channel(100)).name == "yeni-ad")
        check("limit degisti", await db.set_user_limit(100, 12))
        check("limit okundu", (await db.room_by_channel(100)).user_limit == 12)

        check("sahiplik devri", await db.set_owner(100, 30))
        check("devren okundu", (await db.room_by_channel(100)).owner_id == 30)
        check("eski sahibin kaydi yok", await db.room_by_owner(1, 10) is None)

        check("silindi", await db.delete_room(100) is True)
        check("tekrar silinmez", await db.delete_room(100) is False)
        check("gercekten yok", await db.room_by_channel(100) is None)

        store = ProposalStore(db)
        proposal = await store.create(1, 10, "Test proposal", "Body text", "code", "2099-01-01T00:00:00+00:00")
        check("proposal created", proposal.id > 0 and proposal.status == PROPOSAL_OPEN)
        check("proposal kind stored", proposal.kind == "code")
        fetched = await store.get(proposal.id)
        check("proposal fetched", fetched is not None and fetched.title == "Test proposal")
        yes, no, changed = await store.record_vote(proposal.id, 20, VOTE_YES)
        check("vote recorded", yes == 1 and no == 0 and changed is True)
        yes, no, changed = await store.record_vote(proposal.id, 21, VOTE_NO)
        check("second vote recorded", yes == 1 and no == 1 and changed is True)
        yes, no, changed = await store.record_vote(proposal.id, 20, VOTE_NO)
        check("vote changed", yes == 0 and no == 2 and changed is True)
        _, _, changed = await store.record_vote(proposal.id, 21, VOTE_NO)
        check("same vote ignored", changed is False)
        listed = await store.list_by_guild(1, PROPOSAL_OPEN)
        check("proposal listed", len(listed) == 1 and listed[0].id == proposal.id)
        await store.set_status(proposal.id, PROPOSAL_PASSED)
        passed_list = await store.list_status(PROPOSAL_PASSED)
        check("status filter works", len(passed_list) == 1)
        await store.finalize(proposal.id, PROPOSAL_FAILED, {"reason": "test"})
        finalized = await store.get(proposal.id)
        check("finalize sets result", finalized is not None and finalized.status == PROPOSAL_FAILED and finalized.result == {"reason": "test"})
        expired = await store.expired_open("2099-01-01T00:00:00+00:00")
        check("expired_open empty when none", len(expired) == 0)

        await db.close()

    i18n = I18n(ROOT / "locales", "en")
    check("catalogs loaded", set(i18n.available) >= {"en", "tr"})
    check("english literal", i18n.translate("en", "room.renamed", name="X") == "Room renamed to X.")
    check("turkish literal", i18n.translate("tr", "room.renamed", name="X") == "Oda adı X olarak değiştirildi.")
    check("unknown locale falls back", i18n.translate("xx", "room.renamed", name="Y") == "Room renamed to Y.")
    check("missing key echoes", i18n.translate("en", "ghost.key") == "ghost.key")
    check("nested lookup", i18n.translate("tr", "state.unlimited") == "sınırsız")
    check("guild key roundtrip", I18n.guild_id_of(i18n.guild_key(42)) == 42)
    check("case normalization", i18n.has("TR"))
    with tempfile.TemporaryDirectory(prefix="empty-locales-") as empty:
        try:
            I18n(Path(empty), "en")
            check("missing catalog directory aborts", False)
        except RuntimeError:
            check("missing catalog directory aborts", True)

    if failures:
        print(f"\n{len(failures)} test gecti-gemedi: {failures}")
        return 1
    print("\ntumu temiz")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
