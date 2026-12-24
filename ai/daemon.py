from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import discord

from ai.chutes import ChutesClient, ChutesError
from ai.github import GitHubClient
from ai.prompts import CLASSIFY_SYSTEM, CODEGEN_SYSTEM, REVIEW_SYSTEM
from ai.worktree import WorktreeManager
from config import AiConfig, ProposalsConfig
from proposals import render
from proposals.storage import (
    KIND_ACTION,
    KIND_CODE,
    PROPOSAL_ERRORED,
    PROPOSAL_EXECUTED,
    PROPOSAL_MERGED,
    PROPOSAL_PASSED,
    PROPOSAL_PROCESSING,
    Proposal,
    ProposalStore,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ActionDescriptor:
    action_type: str
    target: str | None
    reason: str
    duration_seconds: int | None
    name: str | None = None
    user_limit: int | None = None


_HEAVY_MARKERS = (
    "database", "migration", "refactor", "rewrite", "permission",
    "cog", "system", "economy", "security", "encrypt", "intent",
    "scheduler", "daemon", "worker", "cache", "rate limit", "ratelimit",
    "storage", "schema", "oauth", "webhook",
    "çekirdek", "veritabanı", "güvenlik", "sistem", "yetki", "zamanla",
)


def estimate_complexity(proposal: Proposal) -> str:
    combined = f"{proposal.title} {proposal.body}".lower()
    marker_hits = sum(1 for marker in _HEAVY_MARKERS if marker in combined)
    body_chars = len(proposal.body)
    length_score = 2 if body_chars > 600 else 1 if body_chars > 250 else 0
    return "heavy" if marker_hits * 2 + length_score >= 3 else "light"


class AiDaemon:
    def __init__(
        self,
        bot: discord.Client,
        config: AiConfig,
        proposals_config: ProposalsConfig,
        store: ProposalStore,
        announce_channel_id: int,
        venv_python: str,
    ):
        self._bot = bot
        self._config = config
        self._proposals_config = proposals_config
        self._store = store
        self._announce_channel_id = announce_channel_id
        self._venv_python = venv_python
        self._chutes = ChutesClient(config.api_key, config.base_url, config.routing.heavy_code)
        self._worktree = WorktreeManager(config.worktree_root, config.repo_remote, config.unstable_branch)
        self._github = GitHubClient(repo_path=str(Path(__file__).resolve().parent.parent))
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if not self._config.enabled:
            log.info("ai daemon disabled by config")
            return
        if not self._chutes.available:
            log.warning("ai daemon enabled but CHUTES_API_KEY missing; daemon sleeps")
        self._task = self._bot.loop.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        await self._bot.wait_until_ready()
        while True:
            try:
                await self._drain()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("ai daemon loop error")
            await asyncio.sleep(self._config.poll_interval)

    async def _drain(self) -> None:
        passed = await self._store.list_status(PROPOSAL_PASSED, limit=5)
        for proposal in passed:
            await self._process(proposal)

    async def _process(self, proposal: Proposal) -> None:
        await self._store.set_status(proposal.id, PROPOSAL_PROCESSING)
        await self._refresh_card(proposal.id)
        await self._announce_proposal_transition(proposal, PROPOSAL_PROCESSING)
        try:
            classification = await self._classify(proposal)
        except ChutesError as exc:
            log.error("classification failed for #%s: %s", proposal.id, exc)
            await self._store.set_status(
                proposal.id, PROPOSAL_ERRORED, {"stage": "classify", "error": str(exc)}
            )
            await self._refresh_card(proposal.id)
            await self._announce_error(proposal, str(exc))
            return

        kind = classification.get("kind", KIND_CODE)
        if kind == KIND_ACTION:
            await self._execute_action(proposal, classification)
        else:
            await self._generate_code(proposal)

    async def _classify(self, proposal: Proposal) -> dict[str, Any]:
        if not self._chutes.available:
            return {
                "kind": KIND_CODE,
                "confidence": 0.0,
                "action": None,
                "rationale": "chutes unavailable, defaulting to code",
            }
        allow = ", ".join(self._config.allow_actions) or "none"
        user = (
            f"Allowlist of permitted action types: {allow}\n"
            f"Proposal title: {proposal.title}\n"
            f"Proposal body:\n{proposal.body}\n"
        )
        return await self._chutes.complete_json(
            CLASSIFY_SYSTEM,
            user,
            model=self._config.routing.light_classify,
            temperature=0.0,
            max_tokens=4096,
        )

    async def _execute_action(self, proposal: Proposal, classification: dict[str, Any]) -> None:
        action_raw = classification.get("action") or {}
        action_type = str(action_raw.get("type", "")).strip().lower()
        if action_type not in self._config.allow_actions:
            await self._store.set_status(
                proposal.id, PROPOSAL_ERRORED,
                {"stage": "action", "error": f"action type '{action_type}' not allowlisted"},
            )
            await self._refresh_card(proposal.id)
            await self._announce_error(proposal, f"action type '{action_type}' not allowlisted")
            return
        descriptor = ActionDescriptor(
            action_type=action_type,
            target=action_raw.get("target"),
            reason=str(action_raw.get("reason", proposal.title))[:512],
            duration_seconds=action_raw.get("duration_seconds"),
            name=action_raw.get("name"),
            user_limit=action_raw.get("user_limit"),
        )
        guild = self._bot.get_guild(proposal.guild_id)
        if guild is None:
            await self._store.set_status(proposal.id, PROPOSAL_ERRORED, {"stage": "action", "error": "guild missing"})
            await self._refresh_card(proposal.id)
            return
        try:
            await self._apply_action(guild, descriptor)
        except (discord.Forbidden, discord.HTTPException) as exc:
            await self._store.set_status(proposal.id, PROPOSAL_ERRORED, {"stage": "action", "error": str(exc)})
            await self._refresh_card(proposal.id)
            await self._announce_error(proposal, str(exc))
            return
        await self._store.set_status(
            proposal.id, PROPOSAL_EXECUTED,
            {"action": descriptor.action_type, "target": descriptor.target, "reason": descriptor.reason},
        )
        await self._refresh_card(proposal.id)
        await self._announce_proposal_transition(proposal, PROPOSAL_EXECUTED)

    async def _apply_action(self, guild: discord.Guild, descriptor: ActionDescriptor) -> None:
        if descriptor.action_type == "announce":
            channel = guild.get_channel(self._announce_channel_id)
            if isinstance(channel, discord.TextChannel):
                await channel.send(content=descriptor.reason)
            return
        if descriptor.action_type == "create_voice_channel":
            await self._create_voice_channel(guild, descriptor)
            return
        if descriptor.target is None:
            raise discord.HTTPException("missing target")
        member = guild.get_member(int(descriptor.target))
        if member is None:
            member = await guild.fetch_member(int(descriptor.target))
        if descriptor.action_type == "ban":
            await guild.ban(member, reason=descriptor.reason)
        elif descriptor.action_type == "kick":
            await member.kick(reason=descriptor.reason)
        elif descriptor.action_type == "timeout":
            duration = descriptor.duration_seconds or 3600
            until = discord.utils.utcnow() + _seconds_to_timedelta(duration)
            await member.timeout(until, reason=descriptor.reason)

    async def _create_voice_channel(self, guild: discord.Guild, descriptor: ActionDescriptor) -> None:
        name = (descriptor.name or descriptor.reason or "assembly-room").strip()[:100]
        category = None
        config = getattr(self._bot, "config", None)
        rooms_cfg = getattr(config, "rooms", None)
        if rooms_cfg is not None and rooms_cfg.category_id:
            category = guild.get_channel(rooms_cfg.category_id)
        kwargs: dict[str, Any] = {}
        if category is not None:
            kwargs["category"] = category
        if descriptor.user_limit:
            kwargs["user_limit"] = max(1, min(99, int(descriptor.user_limit)))
        channel = await guild.create_voice_channel(name, reason=descriptor.reason, **kwargs)
        log.info("assembly-created voice channel %s (%s)", channel.name, channel.id)

    async def _generate_code(self, proposal: Proposal) -> None:
        if not self._chutes.available:
            await self._store.set_status(
                proposal.id, PROPOSAL_ERRORED,
                {"stage": "codegen", "error": "chutes unavailable"},
            )
            await self._refresh_card(proposal.id)
            await self._announce_error(proposal, "chutes unavailable, codegen skipped")
            return
        complexity = estimate_complexity(proposal)
        code_model = (
            self._config.routing.heavy_code
            if complexity == "heavy"
            else self._config.routing.light_action
        )
        review_model = (
            self._config.routing.heavy_review
            if complexity == "heavy"
            else self._config.routing.light_classify
        )
        log.info("proposal #%s routed as %s (code=%s, review=%s)", proposal.id, complexity, code_model, review_model)
        try:
            worktree = await self._worktree.prepare(proposal.id)
        except RuntimeError as exc:
            await self._store.set_status(proposal.id, PROPOSAL_ERRORED, {"stage": "worktree", "error": str(exc)})
            await self._refresh_card(proposal.id)
            await self._announce_error(proposal, str(exc))
            return
        try:
            plan = await self._chutes.complete_json(
                CODEGEN_SYSTEM,
                _codegen_user_prompt(proposal),
                model=code_model,
                temperature=0.2,
                max_tokens=8192,
            )
            await _apply_plan(worktree.path, plan)
            tests_ok = await self._worktree.run_tests(worktree, self._venv_python)
            if not tests_ok:
                await self._store.set_status(
                    proposal.id, PROPOSAL_ERRORED,
                    {"stage": "tests", "error": "smoke tests failed in worktree"},
                )
                await self._refresh_card(proposal.id)
                await self._announce_error(proposal, "tests failed in worktree")
                return
            review = await self._review(plan, review_model)
            if not review.get("approved", False):
                await self._store.set_status(
                    proposal.id, PROPOSAL_ERRORED,
                    {"stage": "review", "error": "; ".join(review.get("issues", []))},
                )
                await self._refresh_card(proposal.id)
                await self._announce_error(proposal, "review rejected the diff")
                return
            branch = await self._worktree.commit_and_push(
                worktree,
                f"Proposal #{proposal.id}: {proposal.title}\n\nApproved by assembly. Auto-generated diff.",
            )
            pr = await self._github.open_pr(
                head_branch=branch,
                base_branch=self._config.unstable_branch,
                title=f"Proposal #{proposal.id}: {proposal.title}",
                body=_pr_body(proposal, plan, review),
                draft=True,
            )
            await self._store.set_status(
                proposal.id, PROPOSAL_MERGED,
                {"branch": branch, "pr_url": pr.url, "pr_number": pr.number},
            )
            await self._refresh_card(proposal.id)
            await self._announce_pr(proposal, pr)
        except (RuntimeError, ChutesError) as exc:
            await self._store.set_status(proposal.id, PROPOSAL_ERRORED, {"error": str(exc)})
            await self._refresh_card(proposal.id)
            await self._announce_error(proposal, str(exc))
        finally:
            await self._worktree.cleanup(worktree)

    async def _refresh_card(self, proposal_id: int) -> None:
        proposal = await self._store.get(proposal_id)
        if proposal is None or proposal.message_id is None or proposal.channel_id is None:
            return
        guild = self._bot.get_guild(proposal.guild_id)
        if guild is None:
            return
        channel = guild.get_channel(proposal.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            message = await channel.fetch_message(proposal.message_id)
        except (discord.NotFound, discord.Forbidden):
            return
        embed = render.build_card(
            self._bot.i18n,
            self._bot.i18n.default,
            self._proposals_config,
            guild,
            proposal,
        )
        try:
            await message.edit(embed=embed)
        except discord.HTTPException as exc:
            log.warning("card refresh failed for #%s: %s", proposal_id, exc)

    async def _review(self, plan: dict[str, Any], review_model: str) -> dict[str, Any]:
        if not self._chutes.available:
            return {"approved": True, "issues": [], "verdict": "reviewer offline, auto-approve"}
        return await self._chutes.complete_json(
            REVIEW_SYSTEM,
            json.dumps(plan, ensure_ascii=False)[:6000],
            model=review_model,
            temperature=0.0,
            max_tokens=2048,
        )

    async def _announce_proposal_transition(self, proposal: Proposal, status: str) -> None:
        channel = self._bot.get_channel(self._announce_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        embed = discord.Embed(
            title=f"Proposal #{proposal.id}",
            description=f"Status moved to **{status}**.\n{proposal.title}",
            color=0xFEE75C,
        )
        await channel.send(embed=embed)

    async def _announce_pr(self, proposal: Proposal, pr) -> None:
        channel = self._bot.get_channel(self._announce_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        embed = discord.Embed(
            title=f"Proposal #{proposal.id}: draft pull request opened",
            description=f"{pr.url}\nReview and merge on approval.",
            color=0x57F287,
        )
        await channel.send(embed=embed)

    async def _announce_error(self, proposal: Proposal, message: str) -> None:
        channel = self._bot.get_channel(self._announce_channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        embed = discord.Embed(
            title=f"Proposal #{proposal.id}: processing error",
            description=f"```\n{message[:1500]}\n```",
            color=0xED4245,
        )
        await channel.send(embed=embed)


def _codegen_user_prompt(proposal: Proposal) -> str:
    return (
        f"Approved proposal #{proposal.id}\n"
        f"Title: {proposal.title}\n"
        f"Body:\n{proposal.body}\n"
        "Repository layout: bot.py, config.py, storage.py, i18n.py, "
        "locales/*.toml, rooms/, proposals/, tests/smoke_test.py. "
        "Implement only what the proposal asks. "
    )


def _pr_body(proposal: Proposal, plan: dict[str, Any], review: dict[str, Any]) -> str:
    files = plan.get("files", [])
    summary = plan.get("summary", "")
    notes = plan.get("notes", "")
    verdict = review.get("verdict", "")
    body = [
        f"Proposal #{proposal.id}: {proposal.title}",
        "",
        f"Summary: {summary}",
        "",
        f"Files changed: {len(files)}",
        f"Reviewer verdict: {verdict}",
        f"Notes: {notes}",
        "",
        "Opened automatically by the assembly-driven maintainer daemon.",
    ]
    return "\n".join(body)


async def _apply_plan(worktree_path: Path, plan: dict[str, Any]) -> None:
    files = plan.get("files", [])
    if not isinstance(files, list):
        raise RuntimeError("plan missing files array")
    for entry in files:
        path_str = entry.get("path")
        op = entry.get("op")
        if not path_str or not op:
            raise RuntimeError(f"malformed plan entry: {entry}")
        target = (worktree_path / path_str).resolve()
        if not str(target).startswith(str(worktree_path.resolve())):
            raise RuntimeError(f"path escapes worktree: {path_str}")
        if op == "delete":
            if target.exists():
                target.unlink()
        elif op in ("create", "overwrite"):
            content = entry.get("content", "")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        else:
            raise RuntimeError(f"unknown op '{op}' for {path_str}")


def _seconds_to_timedelta(seconds: int):
    return __import__("datetime").timedelta(seconds=seconds)
