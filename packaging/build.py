"""Test, build and package the standalone executable for this platform.

Writes ``dist/bbtui[.exe]`` and the release file ``dist/bbtui-<system>-<processor>.{dmg,AppImage,exe}``.

Run with ``uv run --no-project packaging/build.py``; uv supplies Python and every dependency.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
VENV = ROOT / "build" / "venv"
PYTHON = VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")
EXE = ROOT / "dist" / ("bbtui.exe" if WINDOWS else "bbtui")
ARCH = {"amd64": "x86_64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())

# https://github.com/AppImage: file name -> (URL, SHA-256), by platform.machine()
APPIMAGE_DOWNLOADS = {
    "x86_64": {
        "appimagetool": ("appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage",
                         "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"),
        "runtime": ("type2-runtime/releases/download/20251108/runtime-x86_64",
                    "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"),
    },
    "aarch64": {
        "appimagetool": ("appimagetool/releases/download/1.9.1/appimagetool-aarch64.AppImage",
                         "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158"),
        "runtime": ("type2-runtime/releases/download/20251108/runtime-aarch64",
                    "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444"),
    },
}


def run(*args, **kwargs):
    print("+", *args, flush=True)
    return subprocess.run([str(a) for a in args], cwd=ROOT, check=True, **kwargs)


# uv's own Python builds run on older systems than the one building; a system Python may not.
# Python 3.13 and later reject internal CAs that are not strictly RFC 5280 compliant.
run("uv", "venv", "-q", "--clear", "--managed-python", "--python", "3.12", VENV)
run("uv", "pip", "install", "-q", "--python", PYTHON, "-r", "pyproject.toml", "--extra", "dev", "--extra", "build")

if not WINDOWS:  # the tests use POSIX file modes and file names
    run(PYTHON, "-m", "pytest", "-q")

run(
    PYTHON, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN", "--onefile", "--name", "bbtui",
    "--paths", ROOT, "--specpath", "build",
    "--collect-submodules", "textual",  # widgets are imported by computed name
    "packaging/entry.py",
)

run(EXE, "--version")
# Exits with 1 when a dependency is missing on the build machine, which is not a build failure.
json.loads(subprocess.run([EXE, "--check", "--json"], stdout=subprocess.PIPE, timeout=60).stdout)
# Walk the demo server without a terminal: project, repository, pull requests, pull request, diff, quit.
run(
    EXE, "--demo", timeout=120,
    env={
        **os.environ,
        "TEXTUAL_DRIVER": "textual.drivers.headless_driver:HeadlessDriver",
        "TEXTUAL_PRESS": ",wait:1500,".join(["wait:3000", "enter", "enter", "p", "enter", "d", "ctrl+q"]),
    },
)

if WINDOWS:
    package = ROOT / "dist" / f"bbtui-windows-{ARCH}.exe"
    shutil.copy(EXE, package)
elif sys.platform == "darwin":
    package = ROOT / "dist" / f"bbtui-macos-{ARCH}.dmg"
    volume = ROOT / "build" / "dmg"
    shutil.rmtree(volume, ignore_errors=True)
    volume.mkdir()
    shutil.copy(EXE, volume)
    shutil.copy(ROOT / "install.sh", volume)
    installer = volume / "Install bbtui.command"  # opens in Terminal when double-clicked
    installer.write_text('#!/bin/sh\ncd "$(dirname "$0")" && exec sh install.sh bbtui\n')
    installer.chmod(0o755)
    run("hdiutil", "create", "-quiet", "-ov", "-volname", "bbtui", "-srcfolder", volume, "-format", "UDZO", package)
else:
    package = ROOT / "dist" / f"bbtui-linux-{ARCH}.AppImage"
    tools = ROOT / "build" / "appimage"
    tools.mkdir(exist_ok=True)
    for name, (url, sha256) in APPIMAGE_DOWNLOADS[platform.machine()].items():
        with urllib.request.urlopen(f"https://github.com/AppImage/{url}", timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != sha256:
            sys.exit(f"checksum mismatch for {url}")
        (tools / name).write_bytes(data)
        (tools / name).chmod(0o755)
    appdir = ROOT / "build" / "AppDir"
    shutil.rmtree(appdir, ignore_errors=True)
    shutil.copytree(ROOT / "packaging" / "linux", appdir)
    (appdir / "usr" / "bin").mkdir(parents=True)
    shutil.copy(EXE, appdir / "usr" / "bin")
    (appdir / "AppRun").symlink_to("usr/bin/bbtui")
    # Unpack instead of mounting, so that neither AppImage needs FUSE here.
    env = {**os.environ, "APPIMAGE_EXTRACT_AND_RUN": "1", "ARCH": platform.machine()}
    run(tools / "appimagetool", "--no-appstream", "--runtime-file", tools / "runtime", appdir, package, env=env)
    run(package, "--version", env=env)
print(f"Built {package}")
