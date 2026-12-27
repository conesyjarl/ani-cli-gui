"""Keeps the installed app up to date from its own GitHub releases."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import github

VERSION = "3.2"
REPO = "conesyjarl/ani-cli-gui"
WINDOWS = sys.platform == "win32"
# Waits for the app to end, then swaps the whole bundle; if that fails, the old one goes back.
MAC_INSTALL = """
while kill -0 "$1" 2>/dev/null; do sleep 0.2; done
mount=$(mktemp -d)
rm -rf "$3.new" "$3.old"
if hdiutil attach "$2" -nobrowse -readonly -mountpoint "$mount" && ditto "$mount/ani-cli.app" "$3.new" && mv "$3" "$3.old"; then
    mv "$3.new" "$3" && rm -rf "$3.old" || mv "$3.old" "$3"
fi
rm -rf "$3.new"
hdiutil detach "$mount"
[ "$4" = 1 ] && open "$3"
"""


def number(version):
    return [int(part) for part in version.lstrip("v").split(".")]


def installed():
    """Where the app is installed, or None when it runs from source or from a place we cannot replace."""
    if not getattr(sys, "frozen", False):
        return None
    program = Path(sys.executable)
    if WINDOWS:
        return program.parent if (program.parent / "unins000.exe").exists() else None
    app = program.parents[2]
    moved = str(app).startswith("/Volumes/") or "/AppTranslocation/" in str(app)
    return app if app.suffix == ".app" and not moved and os.access(app.parent, os.W_OK) else None


def fetch(folder):
    """Download a newer version into folder. Returns (version, file), or None if there is none."""
    tag, asset = github.newest(REPO, "ani-cli-setup.exe" if WINDOWS else "ani-cli.dmg")
    file = folder / f"{tag}-{asset['name']}"
    newer = number(tag) > number(VERSION)
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        if old != file or not newer:
            old.unlink()
    if not newer:
        return None
    if not file.exists() or "sha256:" + hashlib.sha256(file.read_bytes()).hexdigest() != asset["digest"]:
        github.save(asset, file)
    return tag.lstrip("v"), file


def install(file, app, relaunch):
    """Start the installation, which waits for this process to end."""
    pid, again = str(os.getpid()), str(int(relaunch))
    # Without this, a packaged app started by us would take over our own settings.
    env = os.environ | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}
    if WINDOWS:
        command = [str(file), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/WAITPID={pid}", f"/RELAUNCH={again}"]
        options = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        command = ["/bin/bash", "-c", MAC_INSTALL, "ani-cli", pid, str(file), str(app), again]
        options = {"start_new_session": True}
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    return subprocess.Popen(command, cwd=file.parent, env=env, **quiet, **options)
