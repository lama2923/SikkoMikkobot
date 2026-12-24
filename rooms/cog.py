from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from config import AppConfig
from i18n import I18n
from rooms.service import RoomError, RoomService, TargetHasRoom
from storage import Database, Room

log = logging.getLogger(__name__)

GREEN = 0x57F287
RED = 0xED4245
BLUE = 0x5865F2


def _loc(english: str, turkish: str) -> app_commands.locale_str:
    return app_commands.locale_str(english, tr=turkish)


def _embed(color: int, message: str) -> discord.Embed:
    return discord.Embed(description=message, color=color)


class OdaCog(commands.Cog):
    room = app_commands.Group(
        name=_loc("room", "oda"),
        description=_loc("Personal voice room operations", "Kişisel ses odası işlemleri"),
        guild_only=True,
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        config: AppConfig = bot.config
        self.db: Database = bot.database
        self.i18n: I18n = bot.i18n
        self._guild_locales: dict[int, str] = {}
        self.service = RoomService(self.db, config.rooms)

    async def cog_load(self) -> None:
        for key, value in await self.db.meta_entries():
            guild_id = I18n.guild_id_of(key)
            if guild_id is not None and self.i18n.has(value):
                self._guild_locales[guild_id] = value
        log.info("guild locale overrides hydrated: %d", len(self._guild_locales))

    def _locale(self, interaction: discord.Interaction) -> str:
        return self._guild_locales.get(interaction.guild_id, self.i18n.default)

    def _tr(self, interaction: discord.Interaction, key: str, **kwargs) -> str:
        return self.i18n.translate(self._locale(interaction), key, **kwargs)

    def _reject(self, interaction: discord.Interaction, error: RoomError) -> None:
        message = self.i18n.translate(self._locale(interaction), error.key, **error.params)
        if message == error.key:
            message = self.i18n.translate(self.i18n.default, error.key, **error.params)
        self.bot.loop.create_task(
            interaction.followup.send(embed=_embed(RED, message))
        )

    async def _owned(
        self, interaction: discord.Interaction
    ) -> tuple[Room, discord.VoiceChannel] | None:
        pair = await self.service.active_room(interaction.guild, interaction.user)
        if pair is None:
            await interaction.followup.send(
                embed=_embed(RED, self._tr(interaction, "errors.no_room"))
            )
        return pair

    @room.command(
        name=_loc("create", "kur"),
        description=_loc("Establish your personal voice room.", "Kendi kişisel ses odanı kur."),
    )
    @app_commands.describe(
        name=_loc("Room name (defaults to your display name)", "Oda adı (boş bırakılırsa görünen adınız)")
    )
    @app_commands.rename(name=_loc("name", "isim"))
    async def room_create(self, interaction: discord.Interaction, name: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            created = await self.service.create(interaction.guild, interaction.user, name)
        except RoomError as exc:
            await self._reject(interaction, exc)
            return
        except discord.Forbidden:
            await interaction.followup.send(
                embed=_embed(RED, self._tr(interaction, "errors.forbidden"))
            )
            return
        await interaction.followup.send(
            embed=_embed(
                GREEN, self._tr(interaction, "room.created", channel=f"<#{created.channel_id}>")
            )
        )

    @room.command(
        name=_loc("delete", "sil"),
        description=_loc("Remove your personal voice room.", "Kişisel ses odanı kaldır."),
    )
    async def room_delete(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        room, channel = pair
        await self.service.destroy(room, channel)
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "room.destroyed", name=room.name))
        )

    @room.command(
        name=_loc("rename", "ad"),
        description=_loc("Change the name of your room.", "Odanın adını değiştir."),
    )
    @app_commands.describe(
        name=_loc("New room name (1-100 characters)", "Yeni oda adı (1-100 karakter)")
    )
    @app_commands.rename(name=_loc("name", "yeni_ad"))
    async def room_rename(
        self, interaction: discord.Interaction, name: app_commands.Range[str, 1, 100]
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        room, channel = pair
        try:
            clean = await self.service.rename(room, channel, name)
        except RoomError as exc:
            await self._reject(interaction, exc)
            return
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "room.renamed", name=clean))
        )

    @room.command(
        name=_loc("limit", "limit"),
        description=_loc("Set the occupancy ceiling of your room.", "Oda kapasitesinin üst sınırını belirle."),
    )
    @app_commands.describe(
        limit=_loc("Maximum number of members (1-99)", "Azami üye sayısı (1-99)")
    )
    async def room_limit(self, interaction: discord.Interaction, limit: app_commands.Range[int, 1, 99]):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        room, channel = pair
        capped = await self.service.change_limit(room, channel, limit)
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "room.capped", limit=capped))
        )

    @room.command(
        name=_loc("lock", "kilit"),
        description=_loc("Toggle the entrance lock of your room.", "Oda giriş kilidini aç ya da kapat."),
    )
    async def room_lock(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        room, channel = pair
        locked = await self.service.toggle_lock(room, channel)
        key = "room.locked" if locked else "room.unlocked"
        await interaction.followup.send(embed=_embed(GREEN, self._tr(interaction, key)))

    @room.command(
        name=_loc("permit", "izin"),
        description=_loc("Grant a member entry to your room.", "Bir üyeye odaya giriş izni ver."),
    )
    @app_commands.describe(
        member=_loc("Member to admit", "İzin verilecek üye")
    )
    @app_commands.rename(member=_loc("member", "uye"))
    async def room_permit(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        _, channel = pair
        await self.service.grant(channel, member)
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "room.permitted", member=member.mention))
        )

    @room.command(
        name=_loc("evict", "yasak"),
        description=_loc("Remove a member from your room and deny reentry.", "Bir üyeyi odadan çıkar ve girişini engelle."),
    )
    @app_commands.describe(
        member=_loc("Member to bar", "Men edilecek üye")
    )
    @app_commands.rename(member=_loc("member", "uye"))
    async def room_evict(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        _, channel = pair
        if member.id == interaction.user.id:
            await interaction.followup.send(
                embed=_embed(RED, self._tr(interaction, "errors.self_ban"))
            )
            return
        await self.service.ban(channel, member)
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "room.evicted", member=member.mention))
        )

    @room.command(
        name=_loc("revoke", "cikar"),
        description=_loc("Withdraw a member's entry grant.", "Bir üyenin giriş iznini kaldır."),
    )
    @app_commands.describe(
        member=_loc("Member whose grant is withdrawn", "İzni kaldırılacak üye")
    )
    @app_commands.rename(member=_loc("member", "uye"))
    async def room_revoke(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        _, channel = pair
        await self.service.revoke(channel, member)
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "room.revoked_access", member=member.mention))
        )

    @room.command(
        name=_loc("transfer", "devret"),
        description=_loc("Hand over room ownership to another member.", "Oda sahipliğini başka bir üyeye devret."),
    )
    @app_commands.describe(
        member=_loc("Recipient of ownership", "Sahipliği devralacak üye")
    )
    @app_commands.rename(member=_loc("member", "uye"))
    async def room_transfer(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        room, channel = pair
        if member.id == interaction.user.id:
            await interaction.followup.send(
                embed=_embed(RED, self._tr(interaction, "errors.self_transfer"))
            )
            return
        if member.bot:
            await interaction.followup.send(
                embed=_embed(RED, self._tr(interaction, "errors.bots_excluded"))
            )
            return
        try:
            updated = await self.service.transfer(room, channel, interaction.user, member)
        except TargetHasRoom as exc:
            await self._reject(interaction, exc)
            return
        await interaction.followup.send(
            embed=_embed(
                GREEN,
                self._tr(
                    interaction,
                    "room.transferred",
                    channel=f"<#{updated.channel_id}>",
                    member=member.mention,
                ),
            )
        )

    @room.command(
        name=_loc("status", "bilgi"),
        description=_loc("Show the current state of your room.", "Odanın mevcut durumunu göster."),
    )
    async def room_status(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        pair = await self._owned(interaction)
        if pair is None:
            return
        room, channel = pair
        embed = discord.Embed(title=room.name, color=BLUE)
        embed.add_field(
            name=self._tr(interaction, "fields.channel"),
            value=f"<#{room.channel_id}>",
        )
        embed.add_field(
            name=self._tr(interaction, "fields.connected"),
            value=str(sum(1 for member in channel.members if not member.bot)),
        )
        embed.add_field(
            name=self._tr(interaction, "fields.capacity"),
            value=(
                str(channel.user_limit)
                if channel.user_limit
                else self._tr(interaction, "state.unlimited")
            ),
        )
        embed.add_field(
            name=self._tr(interaction, "fields.lock"),
            value=self._tr(interaction, "state.locked" if room.locked else "state.open"),
        )
        embed.add_field(
            name=self._tr(interaction, "fields.created"),
            value=room.created_at[:10],
        )
        await interaction.followup.send(embed=embed)

    @room.command(
        name=_loc("locale", "dil"),
        description=_loc("Set the interface language of this guild.", "Bu sunucu için arayüz dilini seç."),
    )
    @app_commands.describe(
        locale=_loc(
            "Supported locale code (omit to display current)",
            "Desteklenen dil kodu (boş bırakılırsa mevcut değer)",
        )
    )
    async def room_locale(self, interaction: discord.Interaction, locale: str | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        current = self._locale(interaction)
        if locale is None:
            await interaction.followup.send(
                embed=_embed(BLUE, self._tr(interaction, "locale.current", locale=current))
            )
            return
        normalized = self.i18n.normalize(locale)
        if not self.i18n.has(normalized):
            await interaction.followup.send(
                embed=_embed(
                    RED,
                    self._tr(
                        interaction,
                        "locale.unknown",
                        locale=normalized,
                        available=", ".join(self.i18n.available),
                    ),
                )
            )
            return
        if normalized == current:
            await interaction.followup.send(
                embed=_embed(BLUE, self._tr(interaction, "locale.current", locale=current))
            )
            return
        await self.db.set_meta(self.i18n.guild_key(interaction.guild_id), normalized)
        self._guild_locales[interaction.guild_id] = normalized
        await interaction.followup.send(
            embed=_embed(GREEN, self._tr(interaction, "locale.set", locale=normalized))
        )

    @room_locale.autocomplete("locale")
    async def locale_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        needle = self.i18n.normalize(current)
        return [
            app_commands.Choice(name=locale, value=locale)
            for locale in self.i18n.available
            if needle in locale
        ][:25]

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        record = await self.db.room_by_channel(channel.id)
        if record is not None:
            await self.db.delete_room(record.channel_id)
            log.info("record of manually deleted room purged: %s", channel.id)


async def setup(bot: commands.Bot):
    await bot.add_cog(OdaCog(bot))
