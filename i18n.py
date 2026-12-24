from __future__ import annotations

import logging
import tomllib
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger(__name__)


class I18n:
    LOCALE_KEY_PREFIX = "locale:"

    def __init__(self, directory: Path, default: str):
        self._default = self.normalize(default)
        self._catalogs = self._load_catalogs(directory)
        if self._default not in self._catalogs:
            raise RuntimeError(
                f"Default locale '{self._default}' has no catalog in {directory}"
            )

    def _load_catalogs(self, directory: Path) -> dict[str, dict[str, Any]]:
        catalogs: dict[str, dict[str, Any]] = {}
        if not directory.is_dir():
            raise RuntimeError(f"Locales directory not found: {directory}")
        for path in sorted(directory.glob("*.toml")):
            catalogs[self.normalize(path.stem)] = tomllib.loads(
                path.read_text(encoding="utf-8")
            )
        return catalogs

    @staticmethod
    def normalize(locale: str) -> str:
        return locale.strip().lower().replace("-", "_")

    @property
    def default(self) -> str:
        return self._default

    @property
    def available(self) -> tuple[str, ...]:
        return tuple(sorted(self._catalogs))

    def has(self, locale: str) -> bool:
        return self.normalize(locale) in self._catalogs

    def guild_key(self, guild_id: int) -> str:
        return f"{self.LOCALE_KEY_PREFIX}{guild_id}"

    @staticmethod
    def guild_id_of(key: str) -> int | None:
        if not key.startswith(I18n.LOCALE_KEY_PREFIX):
            return None
        suffix = key[len(I18n.LOCALE_KEY_PREFIX):]
        return int(suffix) if suffix.isdigit() else None

    def translate(self, locale: str | None, key: str, **kwargs: Any) -> str:
        normalized = self.normalize(locale) if locale else self._default
        for candidate in self._chain(normalized):
            text = self._lookup(candidate, key)
            if text is not None:
                return text.format(**kwargs) if kwargs else text
        return key

    def _chain(self, locale: str) -> Iterator[str]:
        if locale in self._catalogs:
            yield locale
        if locale != self._default:
            yield self._default

    def _lookup(self, locale: str, key: str) -> str | None:
        node: Any = self._catalogs.get(locale)
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return None
            node = node[part]
        return node if isinstance(node, str) else None
