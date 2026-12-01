import shutil

import pytest

from bbtui.services import localgit
from conftest import run

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


async def test_status_groups_and_renames(work):
    (work / "a.txt").write_text("changed")
    run("add", "a.txt", cwd=work)
    (work / "b.txt").write_text("changed")
    run("mv", "old.txt", "new.txt", cwd=work)
    (work / ":odd name.txt").write_text("x")
    branch, changes = await localgit.status(str(work))
    assert branch == "main"
    assert [(c.group, c.path, c.orig_path) for c in changes] == [
        ("Staged", "a.txt", ""),
        ("Staged", "new.txt", "old.txt"),
        ("Unstaged", "b.txt", ""),
        ("Untracked", ":odd name.txt", ""),
    ]


async def test_commit_only_checked_files_then_push(work):
    (work / "a.txt").write_text("changed")
    run("add", "a.txt", cwd=work)
    (work / "b.txt").write_text("changed")
    run("mv", "old.txt", "new.txt", cwd=work)
    (work / ":odd name.txt").write_text("x")
    _, changes = await localgit.status(str(work))
    picked = [c for c in changes if c.path in ("new.txt", "b.txt", ":odd name.txt")]
    await localgit.commit(str(work), picked, "Pick some\n\nBody")
    assert run("log", "-1", "--format=%B", cwd=work).strip() == "Pick some\n\nBody"
    committed = run("show", "--name-status", "--format=", "HEAD", cwd=work).splitlines()
    assert sorted(committed) == ["A\t:odd name.txt", "M\tb.txt", "R100\told.txt\tnew.txt"]
    _, left = await localgit.status(str(work))
    assert [(c.group, c.path) for c in left] == [("Staged", "a.txt")]  # unchecked staged file stays staged

    await localgit.push(str(work))  # no upstream yet: sets origin/main
    assert run("rev-parse", "--abbrev-ref", "@{upstream}", cwd=work).strip() == "origin/main"
    assert run("rev-parse", "origin/main", cwd=work) == run("rev-parse", "HEAD", cwd=work)


async def test_toplevel_and_errors(work, tmp_path):
    (work / "sub").mkdir()
    assert await localgit.toplevel(str(work / "sub")) == str(work.resolve())
    with pytest.raises(localgit.GitError, match="does not exist"):
        await localgit.toplevel(str(tmp_path / "missing"))
    with pytest.raises(localgit.GitError, match="not a git repository"):
        await localgit.toplevel(str(tmp_path))
