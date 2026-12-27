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
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path

import webview

import links
import soia
import updater

WINDOWS = sys.platform == "win32"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
HERE = Path(__file__).resolve().parent
DATA = Path.home() / ".local/share/ani-cli-gui"
DEFAULTS = {"quality": "best", "dub": False, "player": "soia-mpv", "mal": "", "folder": str(Path.home() / "Downloads")}
MAL_CHARTS = {"popular": "bypopularity", "airing": "airing"}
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

PLAYERS = {"soia-mpv": "Soia", "mpv.exe": "mpv", "vlc.exe": "VLC", "iina-cli": "IINA", "mpv": "mpv", "vlc": "VLC"}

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
    # Stands in for mpv: leaves its options in a file, waits for an address Soia can open, and runs Soia.
    # It only sends single short lines on fd 4, because ani-cli may be sending a menu at the same time.
    "soia-mpv": r"""#!/bin/sh
file="$ANI_GUI_SHIMS/play-$$"
printf '%s\n' "$@" >"$file.args"
printf '@@PLAY %s\n' "$$" >&4
while [ ! -e "$file" ]; do
    [ -d "$ANI_GUI_SHIMS" ] || exit 1
    sleep 0.1
done
address=$(cat "$file")
rm -f "$file" "$file.args"
export MSYS2_ARG_CONV_EXCL='*' # or Git Bash rewrites the address as a list of paths
"$ANI_GUI_SOIA" "$address" 3<&- 4>&- &
player=$!
# A second Soia hangs while the first is closing, and on Windows a gentler signal takes seconds.
trap 'kill -9 "$player"; wait "$player"; exit' TERM
wait "$player"
printf '@@CLOSED\n' >&4
""",
}

# The query travels in the environment because Git Bash would expand wildcards in an argument.
LAUNCH = (
    'exec 3<&0 4>&1 </dev/null; echo "@@PID $$"; PATH="$ANI_GUI_SHIMS:$PATH"; '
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


def find_players():
    """The players on this computer, by their names in PLAYERS."""
    names = ("mpv.exe", "vlc.exe") if WINDOWS else ("iina-cli", "mpv", "vlc")
    found = [n for n in names if shutil.which(n, path=tool_path())]
    return ["soia-mpv", *found] if soia.find(DATA / "soia") else found


def find_player():
    """The chosen player, or another one while that is missing."""
    if os.environ.get("ANI_CLI_PLAYER"):
        return os.environ["ANI_CLI_PLAYER"]
    found, wanted = find_players(), read_settings()["player"]
    return wanted if wanted in found else next(iter(found), None)


def read_settings():
    try:
        return DEFAULTS | json.loads((DATA / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return dict(DEFAULTS)


def script_version(file):
    found = re.search(r'^version_number="([\d.]+)"', file.read_text(encoding="utf-8"), re.M) if file.exists() else None
    return updater.number(found[1]) if found else []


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
    """One ani-cli run. Iterating gives (kind, data): list, episode, links, menu, play, closed, output, and finally exit."""

    def __init__(self, workdir, args, query="", script=None, **env):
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
                "ANI_GUI_SCRIPT": (script or DATA / "ani-cli").as_posix(),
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
            elif line.startswith(("@@PLAY ", "@@EPISODE ", "@@LINKS ")):
                kind, _, about = line[2:].partition(" ")
                self.events.put((kind.lower(), about))
            elif line == "@@CLOSED":
                self.events.put(("closed", None))
            elif line == "@@END" and block:
                kind, about, lines = block
                self.events.put((kind, lines if kind == "list" else (about, lines)))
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

    def signal(self, target, name="TERM"):
        subprocess.run([self.bash, "-c", 'kill -s "$1" -- "$0"', target, name], capture_output=True, creationflags=NO_WINDOW)

    def kill(self):
        """End ani-cli and everything it started."""
        if self.pid and self.proc.poll() is None:
            self.signal(f"-{self.pid}", "KILL")  # with TERM, Windows leaves Soia open for seconds
        self.close()


class Cancel(threading.Event):
    """Stands where a job keeps its Session, for a job that is not one."""

    kill = close = threading.Event.set


class Api:
    """Everything the page can call. Each call runs in its own thread."""

    # Names start with "_" because pywebview exposes every public attribute to the page.
    def __init__(self):
        self._window = None
        self._jobs = {}
        self._ids = itertools.count(1)
        self._relay = soia.Relay()
        self._update, self._relaunch = None, False
        self._list_lock = threading.Lock()
        self._ending, self._ended = threading.Lock(), False
        self._tmp = tempfile.TemporaryDirectory(prefix="ani-cli-gui-", ignore_cleanup_errors=True)
        for name, body in SHIMS.items():
            shim = Path(self._tmp.name, name)
            shim.write_text(body, encoding="utf-8", newline="\n")
            shim.chmod(0o755)
        # A private copy, because "ani-cli -U" patches the script in place.
        if script_version(DATA / "ani-cli") < script_version(HERE / "bundled/ani-cli"):
            DATA.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / "bundled/ani-cli", DATA / "ani-cli")

    # Browsing

    def tools(self):
        path, player, found = soia.find(DATA / "soia"), find_player(), find_players()
        return {
            "version": updater.VERSION,
            "players": [{"id": p, "name": PLAYERS[p], "found": p in found} for p in dict.fromkeys(["soia-mpv", *found])],
            "git": bool(find_bash()),
            "soia": bool(path),
            "updatable": bool(path) and Path(path).is_relative_to(DATA),
            "player": PLAYERS.get(player, player),
        }

    def chart(self, name, offset):
        page = fetch(f"https://myanimelist.net/topanime.php?type={MAL_CHARTS[name]}&limit={int(offset)}")
        rows = [{"mal": int(i), "title": html.unescape(t)} for i, t in MAL_ROW.findall(page)]
        if not rows and not offset:
            raise RuntimeError("MyAnimeList sent a page without a ranking")
        return rows

    def history(self):
        return read_history(history_file())

    def watchlist(self):
        try:
            return json.loads((DATA / "watchlist.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []

    def keep(self, show, wanted):
        """Put a show on the app's own watchlist, or take it off. Returns the new list."""
        show = {"anilist": int(show.get("anilist") or 0), "mal": int(show.get("mal") or 0), "title": str(show["title"])}
        with self._list_lock:
            same = lambda s: any(show[key] and show[key] == s[key] for key in ("anilist", "mal"))
            shows = [show] * bool(wanted) + [s for s in self.watchlist() if not same(s)]
            new = DATA / "watchlist.new"
            new.write_text(json.dumps(shows), encoding="utf-8")
            new.replace(DATA / "watchlist.json")  # never half written
        return shows

    def connect_mal(self, name):
        """Remember whose MyAnimeList list to show, given as a name or a link to the profile."""
        found = re.fullmatch(r"(?:.*myanimelist\.net/(?:profile|animelist)/)?([\w-]{2,16})/?", name.strip(), re.A)
        if not found:
            raise RuntimeError("That is not a MyAnimeList username")
        self.mal_list(1, found[1])
        return self.save({"mal": found[1]})

    def mal_list(self, status, user=None):
        """Everything with this status on a public MyAnimeList list, last changed first."""
        user, rows, page = user or self.settings()["mal"], [], None
        while page is None or len(page) == 300:  # a full page, so there may be more
            try:
                page = json.loads(fetch(f"https://myanimelist.net/animelist/{user}/load.json?status={int(status)}&offset={len(rows)}&order=5"))
            except RuntimeError as error:
                if re.search(r"error: 40[0-4]", str(error)):
                    raise RuntimeError(f"MyAnimeList shows no public list for “{user}”. Check the name, and that the list is public") from None
                raise
            # MyAnimeList sends a title such as "86" as a number.
            rows += [
                {"mal": r["anime_id"], "title": str(r["anime_title"]), "seen": r["num_watched_episodes"], "of": r["anime_num_episodes"]}
                for r in page
            ]
        return rows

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
                item = items[index - 1]
                return {"query": title, "index": index, "name": item["title"], "line": item["line"], "episodes": episodes}
        raise error

    def cached(self, name):
        """What the page remembered under this name, or None."""
        try:
            return json.loads(self._cache_file(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def remember(self, name, data):
        file = self._cache_file(name)
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(data), encoding="utf-8")

    @staticmethod
    def _cache_file(name):
        if not re.fullmatch(r"[a-z0-9-]+", name):
            raise ValueError("not a cache name")
        return DATA / "cache" / f"{name}.json"

    def _script(self):
        """The ani-cli to run: with our shortcuts, or as it is if a new version does not have room for them."""
        text = (DATA / "ani-cli").read_text(encoding="utf-8")
        fast, file = links.speed_up(text), Path(self._tmp.name, "ani-cli")
        if fast and not (file.exists() and file.read_text(encoding="utf-8") == fast):
            file.write_text(fast, encoding="utf-8", newline="\n")
        return text, file if fast else None

    def _answer(self, name, text):
        file = Path(self._tmp.name, name)
        file.with_suffix(".new").write_text(text, encoding="utf-8", newline="\n")
        file.with_suffix(".new").rename(file)  # complete from the moment the script sees it

    def _list(self, query, anilist=None, mal=None):
        """Run ani-cli as far as its menus. Returns (shows, index of the wanted one, its episodes)."""
        items, index, last = [], None, ""
        with tempfile.TemporaryDirectory(dir=self._tmp.name, ignore_cleanup_errors=True) as hist:
            # The debug player only prints links, so a film with a single episode does not start playing.
            env = {"ANI_CLI_PLAYER": "debug", "ANI_CLI_HIST_DIR": Path(hist).as_posix(), "ANI_GUI_LISTING": "1"}
            session = Session(self._tmp.name, [], query, self._script()[1], **env)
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
                    elif kind == "episode":  # there is only one, so ani-cli did not ask
                        return items, index, [data]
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
        return {"anilist": int(anilist or 0), "mal": int(mal or 0), "title": title, "line": line}

    # Playing and downloading

    def play(self, show, first, last, download):
        settings = self.settings()
        args = ["-S", str(show["index"]), "-e", first if first == last else f"{first}-{last}", "-q", settings["quality"]]
        args += ["--dub"] * settings["dub"] + ["-d"] * download
        saved = None
        if download:
            name = re.sub(r'[<>:"/\\|?*]', "_", f"{show['name']} Episode {last}")  # as ani-cli names it
            saved = Path(settings["folder"], f"{name}.mp4")
        else:
            for job in [j for j in self._jobs.values() if j["kind"] == "play"]:
                self.stop(job["id"])
        episodes = f"Episode {first}" if first == last else f"Episodes {first}–{last}"
        self._start("download" if download else "play", show["name"], episodes, saved, args, show)

    def update(self):
        self._start("update", "ani-cli", "Checking for a new version…", None, ["-U"])

    def get_soia(self):
        if any(j["kind"] == "soia" and j["state"] == "busy" for j in self._jobs.values()):
            return
        cancel = Cancel()
        job = self._add("soia", "Soia", "", cancel)

        def run():
            try:
                soia.download(DATA / "soia", lambda text: job.update(text=text), cancel.is_set)
                job.update(text="Ready. Videos now open in Soia", state="done")
            except (OSError, RuntimeError, tarfile.TarError, zipfile.BadZipFile) as e:
                job.update(text=str(e), state="failed")

        threading.Thread(target=run, daemon=True).start()

    def check_update(self):
        """Download a newer version of this app. It is installed when the app closes."""
        if not updater.installed() or self._update:
            return
        try:
            found = updater.fetch(DATA / "update")
        except (OSError, RuntimeError, ValueError):
            return  # the next start tries again
        if found:
            version, self._update = found
            job = self._add("app", f"ani-cli {version}", "", Cancel())
            job.update(text="Installs when you close the app", menu=["install"], state="menu")

    def install_update(self):
        self._relaunch = True
        self._window.destroy()

    def _add(self, kind, title, about, session):
        job = {"id": next(self._ids), "kind": kind, "title": title, "about": about, "text": "Starting…", "menu": [], "state": "busy"}
        self._jobs[job["id"]] = job | {"_session": session, "_player": None}
        return self._jobs[job["id"]]

    def _start(self, kind, title, about, saved, args, show=None):
        env, script = {"ANI_CLI_DOWNLOAD_DIR": Path(self.settings()["folder"]).as_posix()}, None
        if player := find_player():
            env["ANI_CLI_PLAYER"] = player
        if player == "soia-mpv":
            env["ANI_GUI_SOIA"] = Path(soia.find(DATA / "soia")).as_posix()
        if show and (script := self._script()[1]):
            env |= {"ANI_GUI_SHOW": show["line"], "ANI_GUI_EPISODES": "\n".join(show["episodes"])}
            args = ["-S", "1", *args[2:]]  # the only one in that list
        session = Session(self._tmp.name, args, show["query"] if show else "", script, **env)
        job = self._add(kind, title, about, session)
        threading.Thread(target=self._follow, args=(job, session, saved), daemon=True).start()

    def _follow(self, job, session, saved):
        for kind, data in session:
            if kind == "output":
                job["text"] = data
            elif kind == "play":
                job["_player"] = data
                args = Path(self._tmp.name, f"play-{data}.args").read_text(encoding="utf-8").splitlines()
                self._answer(f"play-{data}", soia.address(self._relay, args))
            elif kind == "links":
                pid, show, episode, mode = data.split(" ")
                try:
                    found = links.resolve(self._script()[0], show, episode, mode == "dub")
                except Exception:  # whatever the site sends must not stop ani-cli, which then looks for itself
                    found = ""
                self._answer(f"links-{pid}", found)
            elif kind == "closed":
                job["_player"] = None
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
        self._window.confirm_close = any(
            j["_player"] or j["kind"] in ("download", "soia") and j["state"] == "busy" for j in self._jobs.values()
        )
        return [{k: v for k, v in job.items() if k[0] != "_"} for job in list(self._jobs.values())]

    def reply(self, job_id, choice):
        job = self._jobs[job_id]
        if choice in job["menu"]:
            if job["_player"] and choice != "change_quality":  # that one only opens the list of qualities
                job["_session"].signal(job["_player"])  # ani-cli waits for the player to close
                job["_player"] = None
            job |= {"menu": [], "text": "Loading…" if find_player() == "soia-mpv" else "Close the player to go on", "state": "busy"}
            job["_session"].reply(choice)

    def stop(self, job_id):
        if job := self._jobs.pop(job_id, None):
            job["_session"].kill()

    def _quit(self):
        """Stop everything and install a waiting update. Closing calls this more than once, from several threads."""
        with self._ending:
            if not self._ended:
                self._ended = True
                self._clean_up()
                if self._update:
                    updater.install(self._update, updater.installed(), self._relaunch)

    def _clean_up(self):
        for job in self._jobs.values():
            if job["state"] == "menu" and not job["_player"]:  # Soia cannot go on without our relay
                job["_session"].close()
            else:
                job["_session"].kill()
        self._tmp.cleanup()

    # Settings

    def settings(self):
        return read_settings()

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
        .replace("<html", "<html" if WINDOWS else '<html class="mac"')
        .replace('<link rel="stylesheet" href="style.css">', f"<style>{read('style.css')}</style>")
        .replace('src="logo.svg"', f'src="{logo}"')
        .replace('<script src="app.js"></script>', f"<script>{read('app.js')}</script>")
    )


def mac_window(window):
    """Let the page fill the whole window, and let it use the system's own Liquid Glass."""
    import AppKit
    from webview.platforms.cocoa import BrowserView

    native = window.native
    native.setTitlebarAppearsTransparent_(True)
    native.setTitleVisibility_(AppKit.NSWindowTitleHidden)
    native.setStyleMask_(native.styleMask() | AppKit.NSWindowStyleMaskFullSizeContentView)
    native.setAppearance_(AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua))
    # An empty toolbar makes the title bar as tall as ours, which centres the window buttons in it.
    native.setToolbar_(AppKit.NSToolbar.alloc().init())
    native.setToolbarStyle_(AppKit.NSWindowToolbarStyleUnified)
    # pywebview paints the title bar in the system's window colour.
    native.contentView().superview().subviews().lastObject().setBackgroundColor_(AppKit.NSColor.clearColor())
    view = BrowserView.instances[window.uid].webview
    # Private, and what makes WebKit accept -apple-visual-effect; style.css has a fallback.
    if view.respondsToSelector_("_setUseSystemAppearance:"):
        view._setUseSystemAppearance_(True)


def mac_quit(api):
    """Make every way of closing the app end it, after _quit."""
    import AppKit
    from PyObjCTools import AppHelper

    # Cmd+Q ends the process without closing the window first.
    AppKit.NSNotificationCenter.defaultCenter().addObserverForName_object_queue_usingBlock_(
        AppKit.NSApplicationWillTerminateNotification, None, None, lambda _: api._quit()
    )
    # A window closed by our own code would leave the app running until the next mouse move.
    api._window.events.closed += lambda: AppHelper.callAfter(AppKit.NSApplication.sharedApplication().terminate_, None)


def create_window(api):
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True  # the bar moves the window, its buttons do not
    api._window = webview.create_window(
        "ani-cli",
        html=page(),
        js_api=api,
        width=1200,
        height=800,
        min_size=(860, 560),
        background_color="#0d0819",
        text_select=False,
        localization={"global.quitConfirmation": "An episode is still playing or downloading. Stop it and quit?"},
    )
    api._window.events.closed += api._quit
    if not WINDOWS:
        api._window.events.before_show += lambda: mac_window(api._window)
    return api._window


if __name__ == "__main__":
    api = Api()
    create_window(api)
    if not WINDOWS:
        mac_quit(api)
    webview.start()
    api._quit()
    # A call from the page that was still running waits for the closed window forever, and Python would wait for it.
    os._exit(0)
