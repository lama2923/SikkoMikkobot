from __future__ import annotations

from datetime import datetime

import discord

from config import ProposalsConfig
from i18n import I18n
from proposals.storage import (
    KIND_ACTION,
    KIND_CODE,
    PROPOSAL_ERRORED,
    PROPOSAL_EXECUTED,
    PROPOSAL_FAILED,
    PROPOSAL_MERGED,
    PROPOSAL_OPEN,
    PROPOSAL_PASSED,
    PROPOSAL_PROCESSING,
    Proposal,
)

GREEN = 0x57F287
RED = 0xED4245
BLUE = 0x5865F2
AMBER = 0xFEE75C
GREY = 0x94949A

STATUS_COLOR = {
    PROPOSAL_OPEN: BLUE,
    PROPOSAL_PASSED: GREEN,
    PROPOSAL_FAILED: RED,
    PROPOSAL_PROCESSING: AMBER,
    PROPOSAL_MERGED: GREEN,
    PROPOSAL_EXECUTED: GREEN,
    PROPOSAL_ERRORED: RED,
}

STATUS_KEY = {
    PROPOSAL_OPEN: "proposals.status_open",
    PROPOSAL_PASSED: "proposals.status_passed",
    PROPOSAL_FAILED: "proposals.status_failed",
    PROPOSAL_PROCESSING: "proposals.status_processing",
    PROPOSAL_MERGED: "proposals.status_merged",
    PROPOSAL_EXECUTED: "proposals.status_executed",
    PROPOSAL_ERRORED: "proposals.status_errored",
}

KIND_KEY = {
    KIND_CODE: "proposals.kind_code",
    KIND_ACTION: "proposals.kind_action",
}


def _epoch(iso: str) -> int:
    try:
        return int(datetime.fromisoformat(iso).timestamp())
    except ValueError:
        return 0


def _bar(value: int, target: int, width: int = 12) -> str:
    if target <= 0:
        return "░" * width
    filled = min(width, round(width * value / target))
    return "█" * filled + "░" * (width - filled)


def eligible_count(config: ProposalsConfig, guild: discord.Guild) -> int:
    return max(config.eligible_min, sum(1 for m in guild.members if not m.bot))


def threshold_count(config: ProposalsConfig, guild: discord.Guild) -> int:
    return max(1, round(eligible_count(config, guild) * config.threshold))


def _next_step(tr, config: ProposalsConfig, guild: discord.Guild, proposal: Proposal) -> str:
    if proposal.status == PROPOSAL_OPEN:
        need = threshold_count(config, guild)
        return tr(
            "card.next_open",
            need=need,
            expires=f"<t:{_epoch(proposal.deadline_at)}:R>",
        )
    if proposal.status == PROPOSAL_PASSED:
        if proposal.kind == KIND_ACTION:
            return tr("card.next_passed_action")
        return tr("card.next_passed_code")
    if proposal.status == PROPOSAL_PROCESSING:
        return tr("card.next_processing")
    if proposal.status == PROPOSAL_MERGED:
        url = (proposal.result or {}).get("pr_url", "")
        return tr("card.next_merged", url=url)
    if proposal.status == PROPOSAL_EXECUTED:
        return tr("card.next_executed")
    if proposal.status == PROPOSAL_ERRORED:
        result = proposal.result or {}
        reason = result.get("error") or result.get("stage") or "unknown"
        return tr("card.next_errored", reason=str(reason)[:300])
    result = proposal.result or {}
    reason = result.get("reason", "threshold not met")
    return tr("card.next_failed", reason=str(reason)[:300])


def build_card(
    i18n: I18n,
    locale: str,
    config: ProposalsConfig,
    guild: discord.Guild,
    proposal: Proposal,
    viewer_id: int | None = None,
    viewer_choice: str | None = None,
) -> discord.Embed:
    def tr(key: str, **kwargs) -> str:
        return i18n.translate(locale, key, **kwargs)

    need = threshold_count(config, guild)
    eligible = eligible_count(config, guild)
    status_label = tr(STATUS_KEY.get(proposal.status, "proposals.status_open"))
    kind_label = tr(KIND_KEY.get(proposal.kind, "proposals.kind_code"))
    color = STATUS_COLOR.get(proposal.status, BLUE)
    stamp = _epoch(proposal.deadline_at)
    cast = proposal.yes_count + proposal.no_count

    lines = []
    if viewer_id is not None:
        if viewer_choice:
            value = tr("proposals.vote_yes") if viewer_choice == "yes" else tr("proposals.vote_no")
        else:
            value = tr("card.not_cast")
        lines.append(f"{tr('card.your_vote')}: {value}")
    lines += [
        f"{tr('proposals.vote_yes')} {proposal.yes_count} · {tr('proposals.vote_no')} {proposal.no_count}",
        f"{_bar(proposal.yes_count, need)} {proposal.yes_count}/{need} {tr('card.required_word')}",
        tr("card.cast", cast=cast),
    ]

    embed = discord.Embed(
        title=tr("card.title", id=proposal.id),
        description=f"**{proposal.title}**\n{proposal.body}",
        color=color,
    )
    embed.add_field(name=tr("proposals.detail_author"), value=f"<@{proposal.author_id}>", inline=True)
    embed.add_field(name=tr("proposals.detail_kind"), value=kind_label, inline=True)
    embed.add_field(name=tr("proposals.detail_status"), value=status_label, inline=True)
    embed.add_field(name=tr("proposals.detail_tally"), value="\n".join(lines), inline=False)
    embed.add_field(name=tr("card.next_title"), value=_next_step(tr, config, guild, proposal), inline=False)
    embed.add_field(name=tr("proposals.detail_deadline"), value=f"<t:{stamp}:F> (<t:{stamp}:R>)", inline=True)
    embed.set_footer(text=tr("card.footer", need=need, eligible=eligible, id=proposal.id))
    return embed
