from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    url: str
    head_branch: str


class GitHubClient:
    def __init__(self, repo_path: str):
        self._repo_path = repo_path

    async def open_pr(
        self,
        head_branch: str,
        base_branch: str,
        title: str,
        body: str,
        draft: bool = True,
    ) -> PullRequest:
        args = [
            "gh",
            "pr",
            "create",
            "--head",
            head_branch,
            "--base",
            base_branch,
            "--title",
            title,
            "--body",
            body,
        ]
        if draft:
            args.append("--draft")
        try:
            process = await asyncio.create_subprocess_exec(
                *args,
                cwd=self._repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            if process.returncode != 0:
                raise RuntimeError(stderr.decode().strip() or "gh pr create failed")
            url = stdout.decode().strip().splitlines()[-1]
            number = _parse_pr_number(url)
            return PullRequest(number=number, url=url, head_branch=head_branch)
        except FileNotFoundError as exc:
            raise RuntimeError("gh CLI not found") from exc


def _parse_pr_number(url: str) -> int:
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return 0
