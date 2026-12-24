from __future__ import annotations

import asyncio
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Worktree:
    path: Path
    branch: str


class WorktreeManager:
    def __init__(self, root: Path, repo_remote: str, unstable_branch: str):
        self._root = root
        self._remote = repo_remote
        self._unstable = unstable_branch

    async def prepare(self, proposal_id: int) -> Worktree:
        self._root.mkdir(parents=True, exist_ok=True)
        branch = f"proposal-{proposal_id}"
        work_path = self._root / branch
        if work_path.exists():
            shutil.rmtree(work_path)
        repo_root = Path.cwd()
        try:
            process = await asyncio.create_subprocess_exec(
                "git",
                "worktree",
                "add",
                "-b",
                branch,
                str(work_path),
                f"{self._remote}/{self._unstable}",
                cwd=repo_root,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await process.communicate()
            if process.returncode != 0:
                raise RuntimeError(stderr.decode().strip() or "git worktree add failed")
        except FileNotFoundError as exc:
            raise RuntimeError("git executable not found") from exc
        return Worktree(path=work_path, branch=branch)

    async def commit_and_push(self, worktree: Worktree, message: str) -> str:
        try:
            await self._run(worktree.path, "git", "add", "-A")
            await self._run(worktree.path, "git", "commit", "-m", message)
            await self._run(
                worktree.path,
                "git",
                "push",
                "-u",
                self._remote,
                worktree.branch,
            )
        except RuntimeError:
            raise
        return worktree.branch

    async def run_tests(self, worktree: Worktree, venv_python: str) -> bool:
        try:
            process = await asyncio.create_subprocess_exec(
                venv_python,
                "tests/smoke_test.py",
                cwd=worktree.path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            if process.returncode != 0:
                log.warning(
                    "tests failed in %s: %s",
                    worktree.branch,
                    (stderr or stdout).decode()[:800],
                )
                return False
            return True
        except FileNotFoundError:
            log.error("python executable missing for test run: %s", venv_python)
            return False

    async def cleanup(self, worktree: Worktree) -> None:
        try:
            process = await asyncio.create_subprocess_exec(
                "git",
                "worktree",
                "remove",
                "--force",
                str(worktree.path),
                cwd=Path.cwd(),
            )
            await process.communicate()
        except Exception:
            pass
        if worktree.path.exists():
            shutil.rmtree(worktree.path, ignore_errors=True)

    async def _run(self, cwd: Path, *args: str) -> str:
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            raise RuntimeError(stderr.decode().strip() or stdout.decode().strip())
        return stdout.decode()
