from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import discord
from discord.ext import commands
from dotenv import load_dotenv

from ai.daemon import AiDaemon
from config import AppConfig, load_config
from i18n import I18n
from proposals.storage import ProposalStore
from storage import Database

ROOT = Path(__file__).resolve().parent

log = logging.getLogger("sikkobot")


class SikkoBot(commands.Bot):
    def __init__(self, config: AppConfig):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.members = True
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            activity=discord.Activity(type=discord.ActivityType.listening, name="/propose"),
        )
        self.config = config
        self.database = Database(config.database_path)
        self.i18n = I18n(config.locales_dir, config.locale)
        self.proposal_store = ProposalStore(self.database)
        self.ai_daemon: AiDaemon | None = None

    async def setup_hook(self):
        await self.database.open()
        version = await self.database.get_meta("schema_version")
        log.info("database online (schema=%s, %s)", version, self.config.database_path)

        await self.load_extension("rooms.cog")
        await self.load_extension("proposals.cog")

        announce_channel = self.config.proposals.channel_id or self.config.rooms.category_id
        venv_python = str(ROOT / ".venv" / "bin" / "python")
        if sys.platform == "win32":
            venv_python = str(ROOT / ".venv" / "Scripts" / "python.exe")
        self.ai_daemon = AiDaemon(
            bot=self,
            config=self.config.ai,
            proposals_config=self.config.proposals,
            store=self.proposal_store,
            announce_channel_id=announce_channel,
            venv_python=venv_python,
        )
        self.ai_daemon.start()

        guild = discord.Object(id=self.config.rooms.guild_id)
        self.tree.copy_global_to(guild=guild)
        synced = await self.tree.sync(guild=guild)
        log.info("%d slash commands synced to guild %s", len(synced), guild.id)

    async def close(self):
        if self.ai_daemon is not None:
            await self.ai_daemon.stop()
        await self.database.close()
        await super().close()

    async def on_ready(self):
        log.info("connected: %s | %d guild(s)", self.user, len(self.guilds))


async def main() -> int:
    load_dotenv(ROOT / ".env")

    try:
        config = load_config()
    except (FileNotFoundError, RuntimeError) as exc:
        logging.basicConfig(level=logging.ERROR)
        logging.getLogger("sikkobot").error("%s", exc)
        return 1

    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    bot = SikkoBot(config)
    try:
        async with bot:
            await bot.start(config.token)
    except discord.LoginFailure:
        logging.getLogger("sikkobot").error(
            "Token rejected. Check DISCORD_TOKEN in .env."
        )
        return 1
    except asyncio.CancelledError:
        pass
    finally:
        logging.shutdown()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        pass
