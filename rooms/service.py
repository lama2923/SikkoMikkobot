from __future__ import annotations

import logging

import discord

from config import RoomsConfig
from storage import Database, DuplicateEntry, Room

log = logging.getLogger(__name__)

MAX_USER_LIMIT = 99


class RoomError(Exception):
    def __init__(self, key: str, **params):
        self.key = key
        self.params = params
        super().__init__(key)


class HasRoom(RoomError):
    pass


class TargetHasRoom(RoomError):
    pass


def owner_overwrite() -> discord.PermissionOverwrite:
    return discord.PermissionOverwrite(
        view_channel=True,
        connect=True,
        speak=True,
        stream=True,
        priority_speaker=True,
        move_members=True,
        mute_members=True,
        deafen_members=True,
        manage_permissions=True,
    )


def everyone_overwrite() -> discord.PermissionOverwrite:
    return discord.PermissionOverwrite(view_channel=True)


class RoomService:
    def __init__(self, db: Database, config: RoomsConfig):
        self._db = db
        self._config = config

    async def ensure_category(self, guild: discord.Guild) -> discord.CategoryChannel:
        category = discord.utils.get(guild.categories, id=self._config.category_id)
        if category is None:
            category = discord.utils.get(guild.categories, name=self._config.category_name)
        if category is None:
            category = await guild.create_category(self._config.category_name)
            log.info("missing category created: %s", category.name)
        return category

    async def active_room(
        self, guild: discord.Guild, owner: discord.Member
    ) -> tuple[Room, discord.VoiceChannel] | None:
        room = await self._db.room_by_owner(guild.id, owner.id)
        if room is None:
            return None
        channel = guild.get_channel(room.channel_id)
        if not isinstance(channel, discord.VoiceChannel):
            await self._db.delete_room(room.channel_id)
            log.info("stale room record purged: %s", room.channel_id)
            return None
        return room, channel

    async def create(
        self, guild: discord.Guild, owner: discord.Member, name: str | None
    ) -> Room:
        if await self.active_room(guild, owner) is not None:
            raise HasRoom("errors.exists")

        clean_name = (name or owner.display_name).strip()[:100]
        if not clean_name:
            raise RoomError("errors.empty_name")

        category = await self.ensure_category(guild)
        overwrites = {
            guild.default_role: everyone_overwrite(),
            owner: owner_overwrite(),
        }
        kwargs: dict = {"overwrites": overwrites}
        limit = self._config.default_user_limit
        if limit:
            kwargs["user_limit"] = limit

        channel = await category.create_voice_channel(clean_name, **kwargs)
        try:
            return await self._db.create_room(
                guild_id=guild.id,
                channel_id=channel.id,
                owner_id=owner.id,
                name=clean_name,
                user_limit=limit or None,
            )
        except DuplicateEntry:
            await channel.delete(reason="ownership constraint violation")
            raise HasRoom("errors.exists") from None

    async def destroy(self, room: Room, channel: discord.VoiceChannel) -> None:
        await channel.delete(reason="dismantled by owner")
        await self._db.delete_room(room.channel_id)

    async def rename(self, room: Room, channel: discord.VoiceChannel, name: str) -> str:
        clean = name.strip()[:100]
        if not clean:
            raise RoomError("errors.empty_name")
        await channel.edit(name=clean, reason="renamed by owner")
        await self._db.set_name(room.channel_id, clean)
        return clean

    async def change_limit(self, room: Room, channel: discord.VoiceChannel, limit: int) -> int:
        limit = max(1, min(MAX_USER_LIMIT, limit))
        await channel.edit(user_limit=limit, reason="changed by owner")
        await self._db.set_user_limit(room.channel_id, limit)
        return limit

    async def toggle_lock(self, room: Room, channel: discord.VoiceChannel) -> bool:
        new_state = not room.locked
        await channel.set_permissions(
            channel.guild.default_role,
            connect=False if new_state else None,
        )
        await self._db.set_locked(room.channel_id, new_state)
        return new_state

    async def grant(self, channel: discord.VoiceChannel, member: discord.Member) -> None:
        await channel.set_permissions(member, view_channel=True, connect=True)

    async def ban(self, channel: discord.VoiceChannel, member: discord.Member) -> None:
        await channel.set_permissions(member, connect=False)
        if member.voice is not None and member.voice.channel.id == channel.id:
            await member.move_to(None, reason="evicted by owner")

    async def revoke(self, channel: discord.VoiceChannel, member: discord.Member) -> None:
        await channel.set_permissions(member, overwrite=None)

    async def transfer(
        self,
        room: Room,
        channel: discord.VoiceChannel,
        old_owner: discord.Member,
        new_owner: discord.Member,
    ) -> Room:
        if await self._db.room_by_owner(channel.guild.id, new_owner.id) is not None:
            raise TargetHasRoom("errors.target_exists", member=new_owner.mention)
        await channel.set_permissions(old_owner, overwrite=None)
        await channel.set_permissions(new_owner, owner_overwrite())
        await self._db.set_owner(room.channel_id, new_owner.id)
        updated = await self._db.room_by_channel(room.channel_id)
        return updated if updated else room
