"""Status, commit and push for a local working copy, through the git CLI."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import List, Tuple

from ..redact import redact

GROUPS = ("Conflict", "Staged", "Unstaged", "Untracked")


class GitError(Exception):
    def describe(self) -> str:
        return str(self)


@dataclass(frozen=True)
class Change:
    path: str
    orig_path: str  # source of a rename or copy, else ""
    index: str  # porcelain X column
    worktree: str  # porcelain Y column

    @property
    def group(self) -> str:
        code = self.index + self.worktree
        if "U" in code or code in ("AA", "DD"):
            return "Conflict"
        if code == "??":
            return "Untracked"
        return "Staged" if self.index != " " else "Unstaged"

    @property
    def staged(self) -> bool:
        return self.group == "Staged"


async def git(repo_dir: str, *args: str, timeout: float = 30) -> str:
    """Run git in ``repo_dir`` without prompts; return stdout or raise :class:`GitError` with stderr."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=15")
    proc = await asyncio.create_subprocess_exec(
        "git", "--literal-pathspecs", "-C", repo_dir, *args,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise GitError(f"git {args[0]} timed out after {timeout:.0f}s") from None
    except asyncio.CancelledError:
        proc.kill()
        raise
    if proc.returncode:
        text = (err or out).decode(errors="replace").strip()
        raise GitError(redact(text) or f"git {args[0]} failed with exit code {proc.returncode}")
    return out.decode(errors="replace")


async def toplevel(path: str) -> str:
    path = os.path.abspath(os.path.expanduser(path.strip()))
    if not os.path.isdir(path):
        raise GitError(f"{path} does not exist")
    return (await git(path, "rev-parse", "--show-toplevel")).strip()


async def status(repo_dir: str) -> Tuple[str, List[Change]]:
    """Branch line (e.g. ``main...origin/main [ahead 1]``) and changed files, grouped and sorted."""
    out = await git(repo_dir, "status", "--porcelain=v1", "-z", "--branch", "--untracked-files=all")
    entries = iter(out.split("\0"))
    branch = next(entries)[3:]
    changes = [Change(e[3:], next(entries) if e[0] in "RC" else "", e[0], e[1]) for e in entries if e]
    return branch, sorted(changes, key=lambda c: (GROUPS.index(c.group), c.path))


async def commit(repo_dir: str, changes: List[Change], message: str) -> None:
    """Commit exactly ``changes`` (whatever else is staged stays staged)."""
    await git(repo_dir, "add", "-A", "--", *[c.path for c in changes])
    # A staged rename's source path must be in the pathspec too, or its deletion is left out.
    await git(repo_dir, "commit", "-q", "-m", message, "--", *[p for c in changes for p in (c.path, c.orig_path) if p])


async def push(repo_dir: str) -> None:
    """Push the current branch; set ``origin/<branch>`` as upstream when it has none."""
    try:
        await git(repo_dir, "rev-parse", "--abbrev-ref", "@{upstream}")
    except GitError:
        await git(repo_dir, "push", "-u", "origin", "HEAD", timeout=120)
        return
    await git(repo_dir, "push", timeout=120)
