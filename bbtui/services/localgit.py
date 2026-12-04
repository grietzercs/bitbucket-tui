"""Status, diff, commit and push for a local working copy, through the git CLI."""

from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from typing import List, Tuple

from ..api.models import DiffHunk, DiffLine, DiffResult, FileDiff
from ..redact import redact

GROUPS = ("Conflict", "Staged", "Unstaged", "Untracked")
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)")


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

    @property
    def type(self) -> str:
        """Change type as the diff screen names it."""
        if self.group == "Conflict":
            return "UNKNOWN"
        code = self.index + self.worktree
        if "D" in code:
            return "DELETE"
        return {"?": "ADD", "A": "ADD", "R": "MOVE", "C": "COPY"}.get(code.strip()[0], "MODIFY")

    @property
    def src_path(self) -> str:
        return self.orig_path


async def git(repo_dir: str, *args: str, timeout: float = 30, ok: Tuple[int, ...] = (0,)) -> str:
    """Run git in ``repo_dir`` without prompts; return stdout or raise :class:`GitError` with stderr."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=15")
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", "--literal-pathspecs", "-C", repo_dir, *args,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env,
        )
    except FileNotFoundError:
        raise GitError("git was not found on PATH") from None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise GitError(f"git {args[0]} timed out after {timeout:.0f}s") from None
    except asyncio.CancelledError:
        proc.kill()
        raise
    if proc.returncode not in ok:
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


async def diff(repo_dir: str, change: Change, context_lines: int) -> DiffResult:
    """Diff of one file against HEAD (staged and unstaged together), which is what committing it would record."""
    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", f"-U{context_lines}"]
    if change.group == "Untracked":
        # --no-index exits 1 when the files differ.
        out = await git(repo_dir, *args, "--no-index", "--", "/dev/null", change.path, ok=(0, 1))
    else:
        try:
            base = (await git(repo_dir, "rev-parse", "--verify", "HEAD")).strip()
        except GitError:  # no commits yet: compare with the empty tree
            base = (await git(repo_dir, "hash-object", "-t", "tree", "/dev/null")).strip()
        out = await git(repo_dir, *args, "-M", base, "--", *[p for p in (change.path, change.orig_path) if p])
    hunks: List[DiffHunk] = []
    in_hunk = binary = False
    source = destination = 0
    for line in out.split("\n"):
        header = HUNK.match(line)
        if header:
            source, destination = int(header[1]), int(header[3])
            hunks.append(DiffHunk(source, int(header[2] or 1), destination, int(header[4] or 1), [], header[5]))
            in_hunk = True
        elif line.startswith("diff "):
            in_hunk = False
        elif not in_hunk:
            binary = binary or line.startswith("Binary files ")
        elif line.startswith("+"):
            hunks[-1].lines.append(DiffLine("ADDED", line[1:].rstrip("\r"), destination=destination))
            destination += 1
        elif line.startswith("-"):
            hunks[-1].lines.append(DiffLine("REMOVED", line[1:].rstrip("\r"), source=source))
            source += 1
        elif line.startswith(" "):
            hunks[-1].lines.append(DiffLine("CONTEXT", line[1:].rstrip("\r"), source, destination))
            source += 1
            destination += 1
    return DiffResult([FileDiff(
        "" if change.type == "ADD" else change.orig_path or change.path,
        "" if change.type == "DELETE" else change.path,
        hunks, binary,
    )])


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
