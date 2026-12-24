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
class ProposalsConfig:
    threshold: float
    deadline_days: int
    channel_id: int
    eligible_min: int


@dataclass(frozen=True, slots=True)
class ModelRouting:
    heavy_code: str
    heavy_review: str
    light_classify: str
    light_action: str


_DEFAULT_ROUTING = ModelRouting(
    heavy_code="zai-org/GLM-5.3",
    heavy_review="zai-org/GLM-5.2-Fast",
    light_classify="deepseek-ai/DeepSeek-V4.1-Flash-1017",
    light_action="Qwen/Qwen3.8-27B-TEE",
)


def _resolve_routing(raw: dict) -> ModelRouting:
    if not isinstance(raw, dict):
        return _DEFAULT_ROUTING
    return ModelRouting(
        heavy_code=str(raw.get("heavy_code", _DEFAULT_ROUTING.heavy_code)),
        heavy_review=str(raw.get("heavy_review", _DEFAULT_ROUTING.heavy_review)),
        light_classify=str(raw.get("light_classify", _DEFAULT_ROUTING.light_classify)),
        light_action=str(raw.get("light_action", _DEFAULT_ROUTING.light_action)),
    )


@dataclass(frozen=True, slots=True)
class AiConfig:
    enabled: bool
    api_key: str
    base_url: str
    routing: ModelRouting
    poll_interval: int
    worktree_root: Path
    repo_remote: str
    unstable_branch: str
    allow_actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AppConfig:
    token: str
    log_level: str
    locale: str
    locales_dir: Path
    database_path: Path
    rooms: RoomsConfig
    proposals: ProposalsConfig
    ai: AiConfig


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _clamp_float(value: float, low: float, high: float) -> float:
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
    proposals_raw = raw.get("proposals", {})
    ai_raw = raw.get("ai", {})

    rooms = RoomsConfig(
        guild_id=int(rooms_raw.get("guild_id", 0)),
        category_id=int(rooms_raw.get("category_id", 0)),
        category_name=str(rooms_raw.get("category_name", "Odalar")),
        default_user_limit=_clamp(int(rooms_raw.get("default_user_limit", 5)), 1, 99),
    )

    proposals = ProposalsConfig(
        threshold=_clamp_float(float(proposals_raw.get("threshold", 0.667)), 0.01, 1.0),
        deadline_days=_clamp(int(proposals_raw.get("deadline_days", 3)), 1, 60),
        channel_id=int(proposals_raw.get("channel_id", 0)),
        eligible_min=_clamp(int(proposals_raw.get("eligible_min", 1)), 1, 100000),
    )

    ai_key = (os.environ.get("CHUTES_API_KEY") or str(ai_raw.get("api_key", ""))).strip()
    ai = AiConfig(
        enabled=bool(ai_raw.get("enabled", False)),
        api_key=ai_key,
        base_url=str(ai_raw.get("base_url", "https://llm.chutes.ai/v1")),
        routing=_resolve_routing(ai_raw.get("routing")),
        poll_interval=_clamp(int(ai_raw.get("poll_interval", 60)), 5, 3600),
        worktree_root=(root / str(ai_raw.get("worktree_root", "../sikkobot-worktrees"))).resolve(),
        repo_remote=str(ai_raw.get("repo_remote", "origin")),
        unstable_branch=str(ai_raw.get("unstable_branch", "unstable")),
        allow_actions=tuple(ai_raw.get("allow_actions", ["ban", "kick", "timeout", "announce"])),
    )

    return AppConfig(
        token=token,
        log_level=str(bot_raw.get("log_level", "INFO")).upper(),
        locale=str(bot_raw.get("locale", "en")),
        locales_dir=(root / str(raw.get("locales_dir", "locales"))).resolve(),
        database_path=(root / str(raw.get("database_path", "data/rooms.sqlite3"))).resolve(),
        rooms=rooms,
        proposals=proposals,
        ai=ai,
    )
