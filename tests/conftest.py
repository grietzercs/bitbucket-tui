import os
import subprocess

import pytest

from bbtui import redact
from bbtui.api import BearerTokenAuth, BitbucketClient
from bbtui.testing.fake_server import DEMO_TOKEN, DEMO_URL, FakeBitbucket


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    # Never touch the user's real config dir or env credentials during tests.
    monkeypatch.setenv("BBTUI_CONFIG_DIR", str(tmp_path / "config"))
    for k in list(os.environ):
        if k.startswith("BITBUCKET_"):
            monkeypatch.delenv(k, raising=False)
    redact.clear_secrets()
    yield
    redact.clear_secrets()


@pytest.fixture
def fake():
    return FakeBitbucket(n_bulk_projects=120, n_bulk_repos=130)


@pytest.fixture
async def client(fake):
    c = BitbucketClient(DEMO_URL, BearerTokenAuth(DEMO_TOKEN), transport=fake.transport(), backoff=0)
    yield c
    await c.aclose()


def run(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def work(tmp_path):
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    run("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    run("init", "-q", "-b", "main", str(work), cwd=tmp_path)
    for k, v in (("user.name", "Test"), ("user.email", "test@example.test"), ("commit.gpgsign", "false")):
        run("config", k, v, cwd=work)
    run("remote", "add", "origin", str(remote), cwd=work)
    for name in ("a.txt", "b.txt", "old.txt"):
        (work / name).write_text(name)
    run("add", ".", cwd=work)
    run("commit", "-q", "-m", "init", cwd=work)
    return work
