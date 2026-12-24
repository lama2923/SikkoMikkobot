from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

from config import AppConfig, ProposalsConfig
from i18n import I18n
from proposals import render
from proposals.render import (
    GREEN,
    RED,
    BLUE,
    GREY,
)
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
    ProposalStore,
    VOTE_NO,
    VOTE_YES,
)

log = logging.getLogger(__name__)

KIND_LABEL = {
    KIND_CODE: "proposals.kind_code",
    KIND_ACTION: "proposals.kind_action",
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


class ProposalModal(discord.ui.Modal):
    def __init__(self, cog: "ProposalCog", locale: str):
        self.cog = cog
        self._locale = locale
        super().__init__(
            title=cog.i18n.translate(locale, "proposals.create"),
            timeout=600,
        )
        self.title_input = discord.ui.TextInput(
            label=cog.i18n.translate(locale, "proposals.title_label"),
            placeholder=cog.i18n.translate(locale, "proposals.title_placeholder"),
            max_length=200,
            required=True,
        )
        self.body_input = discord.ui.TextInput(
            label=cog.i18n.translate(locale, "proposals.body_label"),
            placeholder=cog.i18n.translate(locale, "proposals.body_placeholder"),
            style=discord.TextStyle.paragraph,
            max_length=1900,
            required=True,
        )
        self.kind_input = discord.ui.TextInput(
            label=cog.i18n.translate(locale, "proposals.kind_label"),
            placeholder=cog.i18n.translate(locale, "proposals.kind_placeholder"),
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
    def __init__(self, cog: "ProposalCog", proposal_id: int, locale: str):
        self.cog = cog
        self.proposal_id = proposal_id
        super().__init__(timeout=None)
        self.yes_button = discord.ui.Button(
            label=cog.i18n.translate(locale, "proposals.vote_yes"),
            style=discord.ButtonStyle.success,
            custom_id=_custom_id("yes", proposal_id),
        )
        self.no_button = discord.ui.Button(
            label=cog.i18n.translate(locale, "proposals.vote_no"),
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
        return render.eligible_count(self.config, guild)

    def _threshold_count(self, guild: discord.Guild) -> int:
        return render.threshold_count(self.config, guild)

    async def _build_embed(
        self,
        interaction: discord.Interaction,
        proposal: Proposal,
        with_viewer: bool = False,
    ) -> discord.Embed:
        viewer_choice = None
        if with_viewer:
            viewer_choice = await self.store.vote_of(proposal.id, interaction.user.id)
        return render.build_card(
            self.i18n,
            self._locale(interaction),
            self.config,
            interaction.guild,
            proposal,
            viewer_id=interaction.user.id if with_viewer else None,
            viewer_choice=viewer_choice,
        )

    async def submit_proposal(
        self, interaction: discord.Interaction, title: str, body: str, kind: str
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        deadline_at = (_utc_now() + timedelta(days=self.config.deadline_days)).isoformat(timespec="seconds")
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
        embed = await self._build_embed(interaction, proposal)
        view = ProposalView(self, proposal.id, self._locale(interaction))
        try:
            message = await channel.send(embed=embed, view=view)
        except discord.HTTPException as exc:
            await self.store.finalize(proposal.id, PROPOSAL_ERRORED, {"stage": "post", "error": str(exc)})
            await interaction.followup.send(
                embed=discord.Embed(description=f"post failed: {exc}", color=RED),
                ephemeral=True,
            )
            return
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
        updated = await self.store.get(proposal_id)
        need = self._threshold_count(interaction.guild)
        extra_parts = [self._tr(
            interaction,
            "proposals.tally",
            yes=updated.yes_count,
            no=updated.no_count,
            threshold=need,
        )]
        remaining = max(0, need - updated.yes_count)
        if updated.status == PROPOSAL_OPEN and remaining:
            extra_parts.append(self._tr(interaction, "card.remaining", remaining=remaining))
        elif updated.status != PROPOSAL_OPEN:
            extra_parts.append(self._tr(interaction, "proposals.reached_threshold"))
        await interaction.response.send_message(
            embed=discord.Embed(
                description="\n".join([
                    self._tr(interaction, key),
                    *extra_parts,
                ]),
                color=GREEN if choice == VOTE_YES else RED,
            ),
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
        embed = await self._build_embed(interaction, proposal)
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
        await interaction.response.send_modal(ProposalModal(self, self._locale(interaction)))

    @propose.command(
        name=app_commands.locale_str("vote", tr="oyla"),
        description=app_commands.locale_str(
            "Vote on an open proposal from anywhere.", tr="Açık bir öneriye her yerden oy ver."
        ),
    )
    @app_commands.describe(
        proposal_id=app_commands.locale_str("Proposal identifier", tr="Öneri numarası"),
        choice=app_commands.locale_str("aye or nay", tr="evet veya hayır"),
    )
    @app_commands.rename(
        proposal_id=app_commands.locale_str("proposal_id", tr="numara"),
        choice=app_commands.locale_str("choice", tr="tercih"),
    )
    @app_commands.choices(
        choice=[
            app_commands.Choice(name=app_commands.locale_str("Aye", tr="Evet"), value="yes"),
            app_commands.Choice(name=app_commands.locale_str("Nay", tr="Hayır"), value="no"),
        ]
    )
    async def propose_vote(
        self,
        interaction: discord.Interaction,
        proposal_id: int,
        choice: app_commands.Choice[str],
    ):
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
        if proposal.status != PROPOSAL_OPEN:
            await interaction.followup.send(
                embed=discord.Embed(
                    description=self._tr(interaction, "proposals.not_open", id=proposal_id),
                    color=RED,
                ),
                ephemeral=True,
            )
            return
        chosen = choice.value
        _, _, changed = await self.store.record_vote(proposal_id, interaction.user.id, chosen)
        key = {
            VOTE_YES: "proposals.voted_yes",
            VOTE_NO: "proposals.voted_no",
        }[chosen]
        if not changed:
            key = "proposals.voted_same"
        updated = await self.store.get(proposal_id)
        threshold = self._threshold_count(interaction.guild)
        tally_line = self._tr(
            interaction,
            "proposals.tally",
            yes=updated.yes_count,
            no=updated.no_count,
            threshold=threshold,
        )
        await interaction.followup.send(
            embed=discord.Embed(
                description=f"{self._tr(interaction, key)}\n{tally_line}",
                color=GREEN if chosen == VOTE_YES else RED,
            ),
            ephemeral=True,
        )
        await self._refresh_message(interaction, proposal_id)
        await self._maybe_mark_passed(updated)

    async def _maybe_mark_passed(self, proposal: Proposal) -> None:
        if proposal is None or proposal.status != PROPOSAL_OPEN:
            return
        guild = self.bot.get_guild(proposal.guild_id)
        if guild is None:
            return
        threshold = self._threshold_count(guild)
        if proposal.yes_count < threshold:
            return
        await self.store.set_status(proposal.id, PROPOSAL_PASSED)
        log.info("proposal #%s passed via command vote", proposal.id)

    @propose.command(
        name=app_commands.locale_str("list", tr="liste"),
        description=app_commands.locale_str(
            "Browse proposals by status.", tr="Önerileri duruma göre tara."
        ),
    )
    @app_commands.describe(
        status=app_commands.locale_str(
            "Filter by lifecycle stage", tr="Yaşam döngüsü aşamasına göre süz"
        )
    )
    @app_commands.choices(
        status=[
            app_commands.Choice(name=app_commands.locale_str("Open", tr="Açık"), value="open"),
            app_commands.Choice(name=app_commands.locale_str("Passed", tr="Kabul edildi"), value="passed"),
            app_commands.Choice(name=app_commands.locale_str("Failed", tr="Reddedildi"), value="failed"),
            app_commands.Choice(name=app_commands.locale_str("Processing", tr="İşleniyor"), value="processing"),
            app_commands.Choice(name=app_commands.locale_str("Merged", tr="Birleştirildi"), value="merged"),
            app_commands.Choice(name=app_commands.locale_str("Executed", tr="Uygulandı"), value="executed"),
            app_commands.Choice(name=app_commands.locale_str("Errored", tr="Hata"), value="errored"),
            app_commands.Choice(name=app_commands.locale_str("All", tr="Tümü"), value="all"),
        ]
    )
    async def propose_list(
        self, interaction: discord.Interaction, status: str = "open"
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        status_map = {
            "open": PROPOSAL_OPEN,
            "passed": PROPOSAL_PASSED,
            "failed": PROPOSAL_FAILED,
            "processing": PROPOSAL_PROCESSING,
            "merged": PROPOSAL_MERGED,
            "executed": PROPOSAL_EXECUTED,
            "errored": PROPOSAL_ERRORED,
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
        from datetime import datetime
        for proposal in proposals[:25]:
            label = self._status_label(interaction, proposal.status)
            kind_marker = "⚙" if proposal.kind == KIND_CODE else "⚡"
            try:
                stamp = f"· <t:{int(datetime.fromisoformat(proposal.deadline_at).timestamp())}:R>"
            except ValueError:
                stamp = ""
            embed.add_field(
                name=f"{kind_marker} #{proposal.id} — {proposal.title[:100]}",
                value=f"{label} · 👍 {proposal.yes_count} / 👎 {proposal.no_count} {stamp}",
                inline=False,
            )
        embed.set_footer(text=f"{len(proposals)} · id {min(p.id for p in proposals)}-{max(p.id for p in proposals)}")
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
        embed = await self._build_embed(interaction, proposal, with_viewer=True)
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
        else:
            await self.store.finalize(proposal.id, PROPOSAL_FAILED, {"reason": "expired"})
        refreshed = await self.store.get(proposal.id)
        if refreshed is None:
            return
        if refreshed.message_id and refreshed.channel_id:
            channel = guild.get_channel(refreshed.channel_id)
            if isinstance(channel, discord.TextChannel):
                try:
                    message = await channel.fetch_message(refreshed.message_id)
                    locale = self._guild_locales.get(guild.id, self.i18n.default)
                    embed = render.build_card(self.i18n, locale, self.config, guild, refreshed)
                    await message.edit(embed=embed, view=None)
                except (discord.NotFound, discord.Forbidden):
                    pass
        if refreshed.status == PROPOSAL_PASSED:
            channel = self._resolve_channel(guild, None)
            if isinstance(channel, discord.TextChannel):
                await channel.send(
                    embed=discord.Embed(
                        description=self.i18n.translate(
                            self._guild_locales.get(guild.id, self.i18n.default),
                            "proposals.passed",
                            id=refreshed.id,
                            yes=refreshed.yes_count,
                            no=refreshed.no_count,
                        ),
                        color=GREEN,
                    )
                )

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
