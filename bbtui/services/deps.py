"""Check for the external programs bbtui runs."""

from __future__ import annotations

import shutil
from typing import Dict, List

from .clone import MIN_GIT_FOR_ENV_CONFIG, git_version


async def check_dependencies() -> List[Dict[str, str]]:
    """One entry per program; ``status`` is ``ok``, ``outdated`` or ``missing``."""
    version = await git_version()
    return [
        {
            "name": "git",
            "status": "missing" if version is None else "outdated" if version < MIN_GIT_FOR_ENV_CONFIG else "ok",
            "found": "" if version is None else ".".join(map(str, version)),
            "needs": "git {}.{} or later, for cloning and the Local changes tab".format(*MIN_GIT_FOR_ENV_CONFIG),
        },
        {
            "name": "ssh",
            "status": "ok" if shutil.which("ssh") else "missing",
            "found": shutil.which("ssh") or "",
            "needs": "an OpenSSH client, for cloning and pushing over SSH",
        },
    ]
