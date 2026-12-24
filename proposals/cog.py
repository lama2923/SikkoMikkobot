from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

from config import AppConfig, ProposalsConfig
from i18n import I18n
from proposals.storage import (
    KIND_ACTION,
    KIND_CODE,
    PROPOSAL_ERRORED,
    PROPOSAL_FAILED,
    PROPOSAL_OPEN,
    PROPOSAL_PASSED,
    PROPOSAL_PROCESSING,
    Proposal,
    ProposalStore,
    VOTE_NO,
    VOTE_YES,
)

log = logging.getLogger(__name__)

GREEN = 0x57F287
RED = 0xED4245
BLUE = 0x5865F2
AMBER = 0xFEE75C
GREY = 0x94949A

KIND_LABEL = {
    KIND_CODE: "proposals.kind_code",
    KIND_ACTION: "proposals.kind_action",
}

STATUS_COLOR = {
    PROPOSAL_OPEN: BLUE,
    PROPOSAL_PASSED: GREEN,
    PROPOSAL_FAILED: RED,
    PROPOSAL_PROCESSING: AMBER,
    PROPOSAL_ERRORED: RED,
}

STATUS_LABEL = {
    PROPOSAL_OPEN: "proposals.status_open",
    PROPOSAL_PASSED: "proposals.status_passed",
    PROPOSAL_FAILED: "proposals.status_failed",
    PROPOSAL_PROCESSING: "proposals.status_processing",
    PROPOSAL_ERRORED: "proposals.status_errored",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso() -> str:
    return _utc_now().isoformat(timespec="seconds")


def _custom_id(kind: str, proposal_id: int) -> str:
    return f"prop:{kind}:{proposal_id}"


def _parse_custom_id(custom_id: str) -> tuple[str, int] | None:
    parts = custom_id.split(":")
    if len(parts) != 3 or parts[0] != "prop":
        return None
    try:
        return parts[1], int(parts[2])
    except ValueError:
        return None


def _bar(value: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "░" * width
    filled = round(width * value / total)
    return "█" * filled + "░" * (width - filled)


class ProposalModal(discord.ui.Modal):
    def __init__(self, cog: "ProposalCog"):
        self.cog = cog
        super().__init__(
            title=app_commands.locale_str("Open a proposal", tr="Öneri aç"),
            timeout=600,
        )
        self.title_input = discord.ui.TextInput(
            label=app_commands.locale_str("Title", tr="Başlık"),
            placeholder=app_commands.locale_str(
                "Short summary of the proposal", tr="Önerinin kısa özeti"
            ),
            max_length=200,
            required=True,
        )
        self.body_input = discord.ui.TextInput(
            label=app_commands.locale_str("Body", tr="Metin"),
            placeholder=app_commands.locale_str(
                "Full text placed before the assembly", tr="Meclise sunulan tam metin"
            ),
            style=discord.TextStyle.paragraph,
            max_length=1900,
            required=True,
        )
        self.kind_input = discord.ui.TextInput(
            label=app_commands.locale_str("Kind", tr="Tür"),
            placeholder=app_commands.locale_str("code or action", tr="kod veya eylem"),
            default="code",
            max_length=12,
            required=True,
        )
        self.add_item(self.title_input)
        self.add_item(self.body_input)
        self.add_item(self.kind_input)

    async def on_submit(self, interaction: discord.Interaction):
        kind_raw = self.kind_input.value.strip().lower()
        kind = KIND_CODE if kind_raw.startswith("code") else KIND_ACTION
        await self.cog.submit_proposal(interaction, self.title_input.value, self.body_input.value, kind)


class ProposalView(discord.ui.View):
    def __init__(self, cog: "ProposalCog", proposal_id: int):
        self.cog = cog
        self.proposal_id = proposal_id
        super().__init__(timeout=None)
        yes_label = app_commands.locale_str("Aye", tr="Evet")
        no_label = app_commands.locale_str("Nay", tr="Hayır")
        self.yes_button = discord.ui.Button(
            label=yes_label,
            style=discord.ButtonStyle.success,
            custom_id=_custom_id("yes", proposal_id),
        )
        self.no_button = discord.ui.Button(
            label=no_label,
            style=discord.ButtonStyle.danger,
            custom_id=_custom_id("no", proposal_id),
        )
        self.add_item(self.yes_button)
        self.add_item(self.no_button)


class ProposalCog(commands.Cog):
    propose = app_commands.Group(
        name=app_commands.locale_str("propose", tr="oner"),
        description=app_commands.locale_str(
            "Open and vote on guild proposals", tr="Öneri aç ve oyla"
        ),
        guild_only=True,
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        config: AppConfig = bot.config
        self.db = bot.database
        self.i18n: I18n = bot.i18n
        self.store = ProposalStore(self.db)
        self.config: ProposalsConfig = config.proposals
        self._guild_locales: dict[int, str] = {}
        self._finalizer_task: asyncio.Task | None = None

    async def cog_load(self) -> None:
        for key, value in await self.db.meta_entries():
            guild_id = I18n.guild_id_of(key)
            if guild_id is not None and self.i18n.has(value):
                self._guild_locales[guild_id] = value
        self.bot.add_view(ProposalView(self, 0))
        self._finalizer_task = self.bot.loop.create_task(self._finalizer_loop())
        log.info("proposal finalizer started")

    async def cog_unload(self) -> None:
        if self._finalizer_task is not None:
            self._finalizer_task.cancel()

    def _locale(self, interaction: discord.Interaction) -> str:
        return self._guild_locales.get(interaction.guild_id, self.i18n.default)

    def _tr(self, interaction: discord.Interaction, key: str, **kwargs) -> str:
        return self.i18n.translate(self._locale(interaction), key, **kwargs)

    def _status_label(self, interaction: discord.Interaction, status: str) -> str:
        key = STATUS_LABEL.get(status, "proposals.status_open")
        return self._tr(interaction, key)

    def _kind_label(self, interaction: discord.Interaction, kind: str) -> str:
        key = KIND_LABEL.get(kind, "proposals.kind_code")
        return self._tr(interaction, key)

    def _eligible_count(self, guild: discord.Guild) -> int:
        count = sum(1 for member in guild.members if not member.bot)
        return max(self.config.eligible_min, count)

    def _threshold_count(self, guild: discord.Guild) -> int:
        return max(1, round(self._eligible_count(guild) * self.config.threshold))

    def _build_embed(self, interaction: discord.Interaction, proposal: Proposal) -> discord.Embed:
        guild = interaction.guild
        threshold = self._threshold_count(guild)
        status = self._status_label(interaction, proposal.status)
        color = STATUS_COLOR.get(proposal.status, BLUE)
        deadline = proposal.deadline_at.replace("T", " ")[:16] + " UTC"
        kind = self._kind_label(interaction, proposal.kind)
        total_votes = proposal.yes_count + proposal.no_count
        bar = _bar(proposal.yes_count, max(threshold, total_votes, 1))
        embed = discord.Embed(
            title=app_commands.locale_str(
                f"Proposal #{proposal.id}", tr=f"Öneri #{proposal.id}"
            ),
            color=color,
        )
        embed.description = f"**{proposal.title}**\n{proposal.body}"
        embed.add_field(
            name=self._tr(interaction, "proposals.detail_author"),
            value=f"<@{proposal.author_id}>",
            inline=True,
        )
        embed.add_field(
            name=self._tr(interaction, "proposals.detail_kind"),
            value=kind,
            inline=True,
        )
        embed.add_field(
            name=self._tr(interaction, "proposals.detail_status"),
            value=status,
            inline=True,
        )
        embed.add_field(
            name=self._tr(interaction, "proposals.detail_tally"),
            value=f"{self._tr(interaction, 'proposals.vote_yes')}: {proposal.yes_count}\n"
            f"{self._tr(interaction, 'proposals.vote_no')}: {proposal.no_count}\n"
            f"{bar} {proposal.yes_count}/{threshold}",
            inline=False,
        )
        embed.add_field(
            name=self._tr(interaction, "proposals.detail_deadline"),
            value=deadline,
            inline=False,
        )
        embed.set_footer(text=f"id: {proposal.id}")
        return embed

    async def submit_proposal(
        self, interaction: discord.Interaction, title: str, body: str, kind: str
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        deadline_at = (_utc_now() + timedelta(hours=self.config.deadline_hours)).isoformat(timespec="seconds")
        proposal = await self.store.create(guild.id, interaction.user.id, title, body, kind, deadline_at)
        channel = self._resolve_channel(guild, interaction.channel)
        if channel is None:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.unknown_proposal"),
                    color=RED,
                )
            )
            return
        embed = self._build_embed(interaction, proposal)
        view = ProposalView(self, proposal.id)
        message = await channel.send(embed=embed, view=view)
        await self.store.set_message(proposal.id, channel.id, message.id)
        await interaction.followup.send(
            embed=discord.Embed(
                description=self._tr(
                    interaction,
                    "proposals.posted",
                    id=proposal.id,
                    author=interaction.user.mention,
                    title=title,
                    body=body,
                    kind=self._kind_label(interaction, kind),
                    deadline=deadline_at.replace("T", " ")[:16] + " UTC",
                ),
                color=GREEN,
            ),
            ephemeral=True,
        )

    def _resolve_channel(
        self, guild: discord.Guild, fallback: discord.abc.Messageable | None
    ):
        if self.config.channel_id:
            channel = guild.get_channel(self.config.channel_id)
            if isinstance(channel, discord.TextChannel):
                return channel
        if isinstance(fallback, discord.TextChannel):
            return fallback
        return None

    async def _handle_vote(self, interaction: discord.Interaction, choice: str):
        parsed = _parse_custom_id(interaction.data.get("custom_id", ""))
        if parsed is None:
            return
        _, proposal_id = parsed
        proposal = await self.store.get(proposal_id)
        if proposal is None or proposal.status != PROPOSAL_OPEN:
            await interaction.response.send_message(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.not_open", id=proposal_id),
                    color=RED,
                ),
                ephemeral=True,
            )
            return
        (_, _, changed) = await self.store.record_vote(proposal_id, interaction.user.id, choice)
        key = {
            VOTE_YES: "proposals.voted_yes",
            VOTE_NO: "proposals.voted_no",
        }[choice]
        if not changed:
            key = "proposals.voted_same"
        await interaction.response.send_message(
            embed=discord.Embed(description=self._tr(interaction, key), color=BLUE),
            ephemeral=True,
        )
        await self._refresh_message(interaction, proposal_id)
        await self._check_threshold(interaction, proposal_id)

    async def _refresh_message(self, interaction: discord.Interaction, proposal_id: int):
        proposal = await self.store.get(proposal_id)
        if proposal is None or proposal.message_id is None or proposal.channel_id is None:
            return
        channel = interaction.guild.get_channel(proposal.channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            message = await channel.fetch_message(proposal.message_id)
        except (discord.NotFound, discord.Forbidden):
            return
        embed = self._build_embed(interaction, proposal)
        await message.edit(embed=embed)

    async def _check_threshold(self, interaction: discord.Interaction, proposal_id: int):
        proposal = await self.store.get(proposal_id)
        if proposal is None or proposal.status != PROPOSAL_OPEN:
            return
        threshold = self._threshold_count(interaction.guild)
        if proposal.yes_count >= threshold:
            await self.store.set_status(proposal_id, PROPOSAL_PASSED)
            await self._refresh_message(interaction, proposal_id)
            await interaction.channel.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.reached_threshold"),
                    color=GREEN,
                )
            )

    @propose.command(
        name=app_commands.locale_str("open", tr="ac"),
        description=app_commands.locale_str(
            "Open a new proposal for the assembly.", tr="Meclis için yeni öneri aç."
        ),
    )
    async def propose_open(self, interaction: discord.Interaction):
        await interaction.response.send_modal(ProposalModal(self))

    @propose.command(
        name=app_commands.locale_str("list", tr="liste"),
        description=app_commands.locale_str(
            "Browse proposals by status.", tr="Önerileri duruma göre tara."
        ),
    )
    @app_commands.describe(
        status=app_commands.locale_str(
            "open, passed, failed or all", tr="açık, kabul, reddedildi veya tümü"
        )
    )
    async def propose_list(
        self, interaction: discord.Interaction, status: str = "open"
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        status_map = {
            "open": PROPOSAL_OPEN,
            "passed": PROPOSAL_PASSED,
            "failed": PROPOSAL_FAILED,
            "all": None,
        }
        normalized = status.strip().lower()
        if normalized not in status_map:
            normalized = "open"
        filter_status = status_map[normalized]
        proposals = await self.store.list_by_guild(interaction.guild_id, filter_status)
        if not proposals:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.list_empty"),
                    color=GREY,
                ),
                ephemeral=True,
            )
            return
        embed = discord.Embed(
            title=self._tr(interaction, "proposals.list_title"),
            color=BLUE,
        )
        for proposal in proposals[:25]:
            label = self._status_label(interaction, proposal.status)
            embed.add_field(
                name=f"#{proposal.id} — {proposal.title}",
                value=f"{label} · {self._tr(interaction, 'proposals.vote_yes')} {proposal.yes_count} / "
                f"{self._tr(interaction, 'proposals.vote_no')} {proposal.no_count}",
                inline=False,
            )
        embed.set_footer(text=f"{len(proposals)} proposals")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @propose.command(
        name=app_commands.locale_str("show", tr="goster"),
        description=app_commands.locale_str(
            "Display a single proposal.", tr="Tek bir öneriyi göster."
        ),
    )
    @app_commands.describe(
        proposal_id=app_commands.locale_str("Proposal identifier", tr="Öneri numarası")
    )
    @app_commands.rename(proposal_id=app_commands.locale_str("proposal_id", tr="numara"))
    async def propose_show(self, interaction: discord.Interaction, proposal_id: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        proposal = await self.store.get(proposal_id)
        if proposal is None or proposal.guild_id != interaction.guild_id:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.unknown_proposal"),
                    color=RED,
                ),
                ephemeral=True,
            )
            return
        embed = self._build_embed(interaction, proposal)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @propose.command(
        name=app_commands.locale_str("close", tr="kapat"),
        description=app_commands.locale_str(
            "Close your own proposal early.", tr="Kendi önerini erken kapat."
        ),
    )
    @app_commands.describe(
        proposal_id=app_commands.locale_str("Proposal identifier", tr="Öneri numarası")
    )
    @app_commands.rename(proposal_id=app_commands.locale_str("proposal_id", tr="numara"))
    async def propose_close(self, interaction: discord.Interaction, proposal_id: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        proposal = await self.store.get(proposal_id)
        if proposal is None or proposal.guild_id != interaction.guild_id:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.unknown_proposal"),
                    color=RED,
                ),
                ephemeral=True,
            )
            return
        if proposal.author_id != interaction.user.id:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.no_permission"),
                    color=RED,
                ),
                ephemeral=True,
            )
            return
        await self.store.finalize(proposal_id, PROPOSAL_FAILED, {"reason": "closed_by_author"})
        await self._refresh_message(interaction, proposal_id)
        await interaction.followup.send(
            embed=discord.Embed(
                description=self._tr(interaction, "proposals.closed", id=proposal_id),
                color=GREEN,
            ),
            ephemeral=True,
        )

    async def _finalizer_loop(self):
        await self.bot.wait_until_ready()
        while True:
            try:
                now = _utc_iso()
                expired = await self.store.expired_open(now)
                for proposal in expired:
                    await self._finalize_expired(proposal)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("finalizer loop error")
            await asyncio.sleep(30)

    async def _finalize_expired(self, proposal: Proposal):
        guild = self.bot.get_guild(proposal.guild_id)
        if guild is None:
            await self.store.finalize(proposal.id, PROPOSAL_FAILED, {"reason": "guild_missing"})
            return
        threshold = self._threshold_count(guild)
        if proposal.yes_count >= threshold:
            await self.store.set_status(proposal.id, PROPOSAL_PASSED)
            status_key = "proposals.passed"
        else:
            await self.store.finalize(proposal.id, PROPOSAL_FAILED, {"reason": "expired"})
            status_key = "proposals.expired"
        if proposal.message_id and proposal.channel_id:
            channel = guild.get_channel(proposal.channel_id)
            if isinstance(channel, discord.TextChannel):
                try:
                    message = await channel.fetch_message(proposal.message_id)
                    locale = self._guild_locales.get(guild.id, self.i18n.default)
                    label_yes = self.i18n.translate(locale, "proposals.vote_yes")
                    label_no = self.i18n.translate(locale, "proposals.vote_no")
                    result = self.i18n.translate(
                        locale,
                        status_key,
                        id=proposal.id,
                        yes=proposal.yes_count,
                        no=proposal.no_count,
                    )
                    embed = discord.Embed(description=result, color=GREEN if status_key == "proposals.passed" else RED)
                    embed.add_field(
                        name=self.i18n.translate(locale, "proposals.detail_tally"),
                        value=f"{label_yes}: {proposal.yes_count}\n{label_no}: {proposal.no_count}",
                    )
                    await message.edit(embed=embed, view=None)
                except (discord.NotFound, discord.Forbidden):
                    pass

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id", "") if isinstance(interaction.data, dict) else ""
        parsed = _parse_custom_id(custom_id)
        if parsed is None:
            return
        choice, _ = parsed
        if choice not in (VOTE_YES, VOTE_NO):
            return
        await self._handle_vote(interaction, choice)


async def setup(bot: commands.Bot):
    await bot.add_cog(ProposalCog(bot))
