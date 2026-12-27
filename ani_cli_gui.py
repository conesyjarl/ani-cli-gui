"""A desktop window for ani-cli: runs the real script and answers its menus from an HTML interface."""

import base64
import html
import itertools
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import webview

WINDOWS = sys.platform == "win32"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
HERE = Path(__file__).resolve().parent
DATA = Path.home() / ".local/share/ani-cli-gui"
DEFAULTS = {"quality": "best", "dub": False, "folder": str(Path.home() / "Downloads")}
MAL_CHARTS = {"popular": "bypopularity", "airing": "airing", "top": ""}
MAL_ROW = re.compile(r'id="#area(\d+)"[^>]*class="hoverinfo_trigger">([^<]+)</a></h3>')
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Apps started from Finder or Explorer do not see everything a terminal does.
if WINDOWS:
    EXTRA_PATHS = [
        str(Path.home() / "scoop/shims"),
        os.path.expandvars(r"%ProgramFiles%\MPV Player"),
        os.path.expandvars(r"%ProgramFiles%\VideoLAN\VLC"),
    ]
else:
    EXTRA_PATHS = [
        "/opt/homebrew/bin",
        "/opt/local/bin",
        "/usr/local/bin",
        "/Applications/IINA.app/Contents/MacOS",
        "/Applications/mpv.app/Contents/MacOS",
        "/Applications/VLC.app/Contents/MacOS",
    ]

SHIMS = {
    # Stands in for fzf: sends the menu to us on stderr and reads the choice from fd 3.
    # shortcut: ani-cli prefers rofi/dmenu over fzf without a terminal, add shims if someone has those installed
    "fzf": r"""#!/bin/sh
while [ $# -gt 0 ]; do
    [ "$1" = --prompt ] && prompt=$2
    shift
done
{ printf '@@MENU %s\n' "$prompt"; cat; printf '\n@@END\n'; } >&2
IFS= read -r reply <&3 && [ -n "$reply" ] && printf '%s\n' "$reply"
""",
    # ani-cli numbers its search results with nl; this is the only place their AniList and MAL ids show up.
    "nl": r"""#!/bin/sh
list=$(cat)
printf '@@LIST\n%s\n@@END\n' "$list" >&2
printf '%s\n' "$list" | /usr/bin/nl "$@"
""",
}

# The query travels in the environment because Git Bash would expand wildcards in an argument.
LAUNCH = (
    'exec 3<&0 </dev/null; echo "@@PID $$"; PATH="$ANI_GUI_SHIMS:$PATH"; '
    'exec sh "$ANI_GUI_SCRIPT" "$@" "$ANI_GUI_QUERY"'
)


def find_bash():
    if not WINDOWS:
        return "/bin/bash"
    # Never the bash on PATH: on Windows that is usually WSL's.
    git = shutil.which("git")
    roots = list(Path(git).resolve().parents) if git else []
    roots += [
        Path(os.path.expandvars(r"%ProgramFiles%\Git")),
        Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git")),
        Path.home() / "scoop/apps/git/current",
    ]
    return next((str(r / "bin/bash.exe") for r in roots if (r / "bin/bash.exe").is_file()), None)


def tool_path():
    return os.pathsep.join([os.environ.get("PATH", ""), *EXTRA_PATHS])


def find_player():
    if os.environ.get("ANI_CLI_PLAYER"):
        return os.environ["ANI_CLI_PLAYER"]
    names = ("mpv.exe", "vlc.exe") if WINDOWS else ("iina-cli", "mpv", "vlc")
    return next((n for n in names if shutil.which(n, path=tool_path())), None)


def fetch(url):
    # curl ships with both systems and, unlike a packaged Python on macOS, knows the certificate authorities.
    done = subprocess.run(["curl", "-fsSL", "-m", "20", url], capture_output=True, creationflags=NO_WINDOW)
    if done.returncode:
        raise RuntimeError(done.stderr.decode(errors="replace").strip() or "Could not reach MyAnimeList")
    return done.stdout.decode("utf-8", "replace")


def history_file():
    state = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state"
    return Path(os.environ.get("ANI_CLI_HIST_DIR") or Path(state, "ani-cli"), "ani-hsts")


def read_history(path):
    """Newest first: [{episode, anilist, title}]"""
    if not path.exists():
        return []
    rows = [line.split("\t") for line in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    return [
        {"episode": r[0], "anilist": int(m[1]), "title": r[2]}
        for r in reversed(rows)
        if len(r) >= 3 and (m := re.match(r"(?:al:)?(\d+)(?::|$)", r[1]))  # skips ids from ani-cli 4
    ]


class Session:
    """One ani-cli run. Iterating gives (kind, data): list, menu, output and finally exit."""

    def __init__(self, workdir, args, query="", **env):
        self.bash, self.pid, self.events = find_bash(), None, queue.Queue()
        if not self.bash:
            raise RuntimeError("Git for Windows is not installed")
        self.proc = subprocess.Popen(
            [self.bash, "-c", LAUNCH, "ani-cli", *args],
            cwd=workdir,
            env=os.environ
            | {
                "PATH": tool_path(),
                "TERM": "dumb",
                "ANI_CLI_MENU": "fzf",
                "ANI_GUI_SHIMS": self._sh_path(workdir),
                "ANI_GUI_SCRIPT": (DATA / "ani-cli").as_posix(),
                "ANI_GUI_QUERY": query.lstrip("- "),  # "-D" would be an option, and erase the history
            }
            | env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            start_new_session=True,
        )
        threading.Thread(target=self._read, daemon=True).start()

    @staticmethod
    def _sh_path(path):
        path = Path(path).as_posix()
        return f"/{path[0]}{path[2:]}" if WINDOWS else path  # C:/x would split PATH at the colon

    def _read(self):
        block = None
        for line in self.proc.stdout:
            line = ANSI.sub("", line).rstrip("\n")
            if line.startswith("@@PID "):
                self.pid = line[6:]
            elif line == "@@LIST":
                block = ("list", None, [])
            elif line.startswith("@@MENU "):
                block = ("menu", line[7:], [])
            elif line == "@@END" and block:
                kind, prompt, lines = block
                self.events.put((kind, (prompt, lines) if kind == "menu" else lines))
                block = None
            elif line.strip():
                if block:
                    block[2].append(line)
                else:
                    self.events.put(("output", line.strip()))
        self.events.put(("exit", self.proc.wait()))

    def __iter__(self):
        while True:
            event = self.events.get()
            yield event
            if event[0] == "exit":
                return

    def reply(self, choice):
        # Bytes, because text mode would send \r\n on Windows.
        try:
            self.proc.stdin.buffer.write((choice + "\n").encode())
            self.proc.stdin.buffer.flush()
        except (OSError, ValueError):
            pass  # ani-cli is gone; its exit event reports why

    def close(self):
        """End ani-cli at its current menu and leave a running player alone."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    def kill(self):
        """End ani-cli and everything it started."""
        if self.pid and self.proc.poll() is None:
            subprocess.run([self.bash, "-c", 'kill -- -"$0"', self.pid], creationflags=NO_WINDOW)
        self.close()


class Api:
    """Everything the page can call. Each call runs in its own thread."""

    # Names start with "_" because pywebview exposes every public attribute to the page.
    def __init__(self):
        self._window = None
        self._jobs = {}
        self._ids = itertools.count(1)
        self._tmp = tempfile.TemporaryDirectory(prefix="ani-cli-gui-", ignore_cleanup_errors=True)
        for name, body in SHIMS.items():
            shim = Path(self._tmp.name, name)
            shim.write_text(body, encoding="utf-8", newline="\n")
            shim.chmod(0o755)
        # A private copy, because "ani-cli -U" patches the script in place.
        if not (DATA / "ani-cli").exists():
            DATA.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / "bundled/ani-cli", DATA / "ani-cli")

    # Browsing

    def missing(self):
        return {"windows": WINDOWS, "git": not find_bash(), "player": not find_player()}

    def chart(self, name, offset):
        page = fetch(f"https://myanimelist.net/topanime.php?type={MAL_CHARTS[name]}&limit={int(offset)}")
        rows = [{"mal": int(i), "title": html.unescape(t)} for i, t in MAL_ROW.findall(page)]
        if not rows and not offset:
            raise RuntimeError("MyAnimeList sent a page without a ranking")
        return rows

    def history(self):
        return read_history(history_file())

    def search(self, query):
        return self._list(query)[0]

    def show(self, titles, anilist, mal):
        """Find a show by id under any of its titles; the result says how to ask ani-cli for it."""
        error = RuntimeError("ani-cli's source does not have this show")
        for title in dict.fromkeys(t for t in titles if t):
            try:
                items, index, episodes = self._list(title, anilist, mal)
            except RuntimeError as e:
                error = e
                continue
            if episodes:
                return {"query": title, "index": index, "name": items[index - 1]["title"], "episodes": episodes}
        raise error

    def _list(self, query, anilist=None, mal=None):
        """Run ani-cli as far as its menus. Returns (shows, index of the wanted one, its episodes)."""
        items, index, last = [], None, ""
        with tempfile.TemporaryDirectory(dir=self._tmp.name, ignore_cleanup_errors=True) as hist:
            # The debug player only prints links, so a film with a single episode does not start playing.
            env = {"ANI_CLI_PLAYER": "debug", "ANI_CLI_HIST_DIR": Path(hist).as_posix()}
            session = Session(self._tmp.name, [], query, **env)
            try:
                for kind, data in session:
                    if kind == "output":
                        last = data
                    elif kind == "list":
                        items = [self._item(line) for line in data]
                        index = next(
                            (n for n, i in enumerate(items, 1) if anilist and i["anilist"] == anilist or mal and i["mal"] == mal),
                            None,
                        )
                        if not index:
                            return items, None, []
                    elif kind == "menu" and data[0].startswith("Select anime"):
                        session.reply(data[1][index - 1])
                    elif kind == "menu":
                        return items, index, data[1]
                    elif data:
                        raise RuntimeError(last or "ani-cli stopped without a message")
                # No episode menu: there was only one, and the throwaway history says which.
                return items, index, [row["episode"] for row in read_history(Path(hist, "ani-hsts"))]
            finally:
                session.kill()

    @staticmethod
    def _item(line):
        ids, _, title = line.partition("\t")
        anilist, _, mal = (ids + "::").split(":")[:3]
        return {"anilist": int(anilist or 0), "mal": int(mal or 0), "title": title}

    # Playing and downloading

    def play(self, show, first, last, download):
        settings = self.settings()
        args = ["-S", str(show["index"]), "-e", first if first == last else f"{first}-{last}", "-q", settings["quality"]]
        if find_player() == "vlc.exe" and "ANI_CLI_PLAYER" not in os.environ:
            args.insert(0, "-v")  # on Windows ani-cli only looks for mpv; first, so that -d still wins
        args += ["--dub"] * settings["dub"] + ["-d"] * download
        saved = None
        if download:
            name = re.sub(r'[<>:"/\\|?*]', "_", f"{show['name']} Episode {last}")  # as ani-cli names it
            saved = Path(settings["folder"], f"{name}.mp4")
        else:
            for job in [j for j in self._jobs.values() if j["kind"] == "play"]:
                self.stop(job["id"])
        episodes = f"Episode {first}" if first == last else f"Episodes {first}–{last}"
        self._start("download" if download else "play", show["name"], episodes, saved, args, show["query"])

    def update(self):
        self._start("update", "ani-cli", "Checking for a new version…", None, ["-U"])

    def _start(self, kind, title, text, saved, args, query=""):
        env = {"ANI_CLI_DOWNLOAD_DIR": Path(self.settings()["folder"]).as_posix()}
        session = Session(self._tmp.name, args, query, **env)
        job = {"id": next(self._ids), "kind": kind, "title": title, "about": text, "text": "Starting…", "menu": [], "state": "busy"}
        self._jobs[job["id"]] = job | {"_session": session}
        threading.Thread(target=self._follow, args=(self._jobs[job["id"]], session, saved), daemon=True).start()

    def _follow(self, job, session, saved):
        for kind, data in session:
            if kind == "output":
                job["text"] = data
            elif kind == "menu":
                prompt, options = data
                if m := re.match(r"Playing episode (\S+) of", prompt):
                    job["about"] = f"Episode {m[1]}"
                job |= {"menu": options, "text": prompt.rstrip(": ."), "state": "menu"}
            elif kind == "exit":
                # ani-cli exits 0 even when a download failed, so look for the file.
                failed = data or (saved and not saved.exists())
                job |= {"menu": [], "state": "failed" if failed else "done"}

    def jobs(self):
        self._window.confirm_close = any(j["kind"] == "download" and j["state"] == "busy" for j in self._jobs.values())
        return [{k: v for k, v in job.items() if k[0] != "_"} for job in list(self._jobs.values())]

    def reply(self, job_id, choice):
        job = self._jobs[job_id]
        if choice in job["menu"]:
            job |= {"menu": [], "text": "Close the player to go on", "state": "busy"}
            job["_session"].reply(choice)

    def stop(self, job_id):
        if job := self._jobs.pop(job_id, None):
            job["_session"].kill()

    def _quit(self):
        for job in self._jobs.values():
            if job["state"] == "menu":
                job["_session"].close()
            else:
                job["_session"].kill()
        self._tmp.cleanup()

    # Settings

    def settings(self):
        try:
            return DEFAULTS | json.loads((DATA / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return dict(DEFAULTS)

    def save(self, changes):
        settings = self.settings() | {k: v for k, v in changes.items() if k in DEFAULTS}
        (DATA / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        return settings

    def pick_folder(self):
        folder = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=self.settings()["folder"])
        return self.save({"folder": folder[0]} if folder else {})


def page():
    """The interface as one document. Loaded from files, pywebview would serve it from a local web
    server, and macOS holds that back behind an "allow to find devices on local networks" prompt."""
    read = lambda name: (HERE / "ui" / name).read_text(encoding="utf-8")
    logo = "data:image/svg+xml;base64," + base64.b64encode(read("logo.svg").encode()).decode()
    return (
        read("index.html")
        .replace('<link rel="stylesheet" href="style.css">', f"<style>{read('style.css')}</style>")
        .replace('src="logo.svg"', f'src="{logo}"')
        .replace('<script src="app.js"></script>', f"<script>{read('app.js')}</script>")
    )


def create_window(api):
    api._window = webview.create_window(
        "ani-cli",
        html=page(),
        js_api=api,
        width=1240,
        height=800,
        min_size=(860, 560),
        background_color="#0d0819",
        text_select=False,
        localization={"global.quitConfirmation": "A download is still running. Stop it and quit?"},
    )
    api._window.events.closed += api._quit
    return api._window


if __name__ == "__main__":
    create_window(Api())
    webview.start()
