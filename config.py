from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True, slots=True)
class RoomsConfig:
    guild_id: int
    category_id: int
    category_name: str
    default_user_limit: int


@dataclass(frozen=True, slots=True)
class AppConfig:
    token: str
    log_level: str
    locale: str
    locales_dir: Path
    database_path: Path
    rooms: RoomsConfig


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def load_config(root: Path = ROOT) -> AppConfig:
    config_file = root / "config.toml"
    raw: dict = tomllib.loads(config_file.read_text(encoding="utf-8")) if config_file.exists() else {}

    token = (os.environ.get("DISCORD_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "DISCORD_TOKEN is missing. Copy .env.example to .env and set "
            "your bot token under DISCORD_TOKEN."
        )

    bot_raw = raw.get("bot", {})
    rooms_raw = raw.get("rooms", {})

    rooms = RoomsConfig(
        guild_id=int(rooms_raw.get("guild_id", 0)),
        category_id=int(rooms_raw.get("category_id", 0)),
        category_name=str(rooms_raw.get("category_name", "Odalar")),
        default_user_limit=_clamp(int(rooms_raw.get("default_user_limit", 5)), 1, 99),
    )

    return AppConfig(
        token=token,
        log_level=str(bot_raw.get("log_level", "INFO")).upper(),
        locale=str(bot_raw.get("locale", "en")),
        locales_dir=(root / str(raw.get("locales_dir", "locales"))).resolve(),
        database_path=(root / str(raw.get("database_path", "data/rooms.sqlite3"))).resolve(),
        rooms=rooms,
    )
