"""Graphical front end for ani-cli: runs the real script and answers its fzf menus from a window."""

import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

WINDOWS = sys.platform == "win32"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if WINDOWS else 0
BUNDLED = Path(__file__).resolve().with_name("ani-cli")
# A private copy, because "ani-cli -U" patches the script in place.
SCRIPT = Path.home() / ".local/share/ani-cli-gui/ani-cli"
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
        "/Applications/mpv.app/Contents/MacOS",
        "/Applications/VLC.app/Contents/MacOS",
    ]

# shortcut: ani-cli prefers rofi/dmenu over fzf without a terminal, add shims if someone has those installed
FZF_SHIM = r"""#!/bin/sh
# Stands in for fzf: sends the menu to the GUI on stderr and reads the choice from fd 3.
multi=0
while [ $# -gt 0 ]; do
    case "$1" in
        --prompt) prompt=$2; shift ;;
        -m) multi=1 ;;
    esac
    shift
done
{ printf '@@MENU %s %s\n' "$multi" "$prompt"; cat; printf '\n@@END\n'; } >&2
IFS= read -r reply <&3 && [ -n "$reply" ] && printf '%s\n' "$reply" | tr '\t' '\n'
"""

# The query travels in the environment because Git Bash would expand wildcards in an argument.
LAUNCH = (
    'exec 3<&0 </dev/null; echo "@@PID $$"; PATH="$PWD:$PATH"; '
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


class Session:
    """One ani-cli run. Puts (session, kind, data) on the queue: menu, output or exit."""

    def __init__(self, bash, workdir, events, args, query="", download_dir=""):
        self.bash, self.events, self.pid = bash, events, None
        path = os.pathsep.join([os.environ.get("PATH", ""), *EXTRA_PATHS])
        env = os.environ | {
            "PATH": path,
            "TERM": "dumb",
            "ANI_CLI_MENU": "fzf",
            "ANI_CLI_DOWNLOAD_DIR": Path(download_dir).as_posix(),
            "ANI_GUI_SCRIPT": SCRIPT.as_posix(),
            "ANI_GUI_QUERY": query.lstrip("- "),  # "-D" would be an option, and erase the history
        }
        # On Windows ani-cli only looks for mpv; on macOS it already falls back to VLC itself.
        if (
            WINDOWS
            and "ANI_CLI_PLAYER" not in env
            and not shutil.which("mpv.exe", path=path)
            and shutil.which("vlc.exe", path=path)
        ):
            args = ["-v", *args]  # first, so that -d still wins
        self.proc = subprocess.Popen(
            [bash, "-c", LAUNCH, "ani-cli", *args],
            cwd=workdir,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            creationflags=NO_WINDOW,
            start_new_session=True,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        menu = None
        for line in self.proc.stdout:
            line = ANSI.sub("", line).rstrip("\n")
            if line.startswith("@@PID "):
                self.pid = line[6:]
            elif line.startswith("@@MENU "):
                _, multi, prompt = line.split(" ", 2)
                menu = (prompt, multi == "1", [])
            elif line == "@@END" and menu:
                self.events.put((self, "menu", menu))
                menu = None
            elif line.strip():
                if menu:
                    menu[2].append(line)
                else:
                    self.events.put((self, "output", line.strip()))
        self.events.put((self, "exit", self.proc.wait()))

    def reply(self, choices):
        # Bytes, because text mode would send \r\n on Windows.
        try:
            self.proc.stdin.buffer.write(("\t".join(choices) + "\n").encode())
            self.proc.stdin.buffer.flush()
        except OSError:
            pass  # ani-cli is gone; the exit event reports why

    def close(self):
        """End ani-cli at its current menu and leave a running player alone."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    def kill(self):
        """End ani-cli and everything it started."""
        if self.pid:
            subprocess.run([self.bash, "-c", 'kill -- -"$0"', self.pid], creationflags=NO_WINDOW)
        self.close()


class App:
    def __init__(self, root, bash):
        self.root, self.bash = root, bash
        self.events = queue.Queue()
        self.session = None
        self.busy = False
        self.options = []
        self.last_output = ""
        self.tmp = tempfile.TemporaryDirectory(prefix="ani-cli-gui-", ignore_cleanup_errors=True)
        shim = Path(self.tmp.name, "fzf")
        shim.write_text(FZF_SHIM, encoding="utf-8", newline="\n")
        shim.chmod(0o755)
        if not SCRIPT.exists():
            SCRIPT.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BUNDLED, SCRIPT)

        self.query = tk.StringVar()
        self.quality = tk.StringVar(value="best")
        self.dub = tk.BooleanVar()
        self.download = tk.BooleanVar()
        self.folder = tk.StringVar(value=str(Path.home() / "Downloads"))
        self.prompt = tk.StringVar(value="Search for an anime to begin")
        self.status = tk.StringVar(value="Ready")
        self._build()
        self._set_busy(False)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.poll()

    def _build(self):
        self.root.title("ani-cli")
        self.root.geometry("760x560")
        self.root.minsize(620, 380)
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(3, weight=1)

        top = ttk.Frame(main)
        top.grid(sticky="ew")
        top.columnconfigure(1, weight=1)
        ttk.Label(top, text="Anime:").grid(row=0, column=0, padx=(0, 6))
        self.entry = ttk.Entry(top, textvariable=self.query)
        self.entry.grid(row=0, column=1, sticky="ew")
        self.entry.bind("<Return>", lambda _: self.search())
        self.entry.focus()
        search = ttk.Button(top, text="Search", command=self.search)
        search.grid(row=0, column=2, padx=6)
        resume = ttk.Button(top, text="Continue watching", command=lambda: self.start(["-c"]))
        resume.grid(row=0, column=3)

        opts = ttk.Frame(main)
        opts.grid(sticky="ew", pady=10)
        opts.columnconfigure(4, weight=1)
        ttk.Label(opts, text="Quality:").grid(row=0, column=0, padx=(0, 6))
        ttk.Combobox(
            opts,
            textvariable=self.quality,
            state="readonly",
            width=7,
            values=("best", "1080", "720", "480", "360", "worst"),
        ).grid(row=0, column=1)
        ttk.Checkbutton(opts, text="Dub", variable=self.dub).grid(row=0, column=2, padx=12)
        ttk.Checkbutton(opts, text="Download to:", variable=self.download).grid(row=0, column=3)
        ttk.Entry(opts, textvariable=self.folder, state="readonly").grid(row=0, column=4, sticky="ew", padx=6)
        ttk.Button(opts, text="Folder…", command=self.pick_folder).grid(row=0, column=5)

        ttk.Label(main, textvariable=self.prompt).grid(sticky="w", pady=(0, 4))

        middle = ttk.Frame(main)
        middle.grid(sticky="nsew")
        middle.columnconfigure(0, weight=1)
        middle.rowconfigure(0, weight=1)
        self.list = tk.Listbox(middle, activestyle="dotbox", exportselection=False, font="TkTextFont")
        self.list.grid(sticky="nsew")
        bar = ttk.Scrollbar(middle, command=self.list.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.list.configure(yscrollcommand=bar.set)
        self.list.bind("<Return>", lambda _: self.choose())
        self.list.bind("<Double-Button-1>", lambda _: self.choose())

        bottom = ttk.Frame(main)
        bottom.grid(sticky="ew", pady=(10, 0))
        bottom.columnconfigure(0, weight=1)
        status = ttk.Label(bottom, textvariable=self.status, wraplength=380)
        status.grid(row=0, column=0, sticky="ew")
        update = ttk.Button(bottom, text="Update ani-cli", command=lambda: self.start(["-U"]))
        update.grid(row=0, column=1, padx=6)
        self.stop_button = ttk.Button(bottom, text="Stop", command=self.stop)
        self.stop_button.grid(row=0, column=2)
        self.select_button = ttk.Button(bottom, text="Select", command=self.choose)
        self.select_button.grid(row=0, column=3, padx=(6, 0))
        self.start_buttons = (search, resume, update)

    def _set_busy(self, busy):
        self.busy = busy
        for button in self.start_buttons:
            button["state"] = "disabled" if busy else "normal"
        self.stop_button["state"] = "normal" if busy else "disabled"
        self.select_button["state"] = "normal" if self.options and not busy else "disabled"

    def _show(self, prompt, options=(), multi=False):
        self.options = list(options)
        self.prompt.set(prompt)
        self.list.configure(selectmode="extended" if multi else "browse")
        self.list.delete(0, "end")
        self.list.insert("end", *(o.replace("change_quality", "change quality") for o in self.options))
        if self.options:
            self.list.selection_set(0)
            self.list.activate(0)
            self.list.focus()

    def pick_folder(self):
        folder = filedialog.askdirectory(initialdir=self.folder.get())
        if folder:
            self.folder.set(folder)

    def search(self):
        if self.query.get().strip("- "):
            self.start([], self.query.get())

    def start(self, args, query=""):
        if self.busy:
            return
        if self.session:
            self.session.close()
        if args != ["-U"]:
            args = [*args, "-q", self.quality.get()]
            args += ["--dub"] * self.dub.get() + ["-d"] * self.download.get()
        self.last_output = ""
        self._show("")
        self._set_busy(True)
        self.status.set("Working…")
        self.session = Session(self.bash, self.tmp.name, self.events, args, query, self.folder.get())

    def choose(self):
        picked = [self.options[i] for i in self.list.curselection()]
        if picked and not self.busy:
            self._set_busy(True)
            self.status.set("Working… (if an episode is open, close its player to go on)")
            self.session.reply(picked)

    def stop(self):
        self.session.kill()
        self.session = None
        self._show("Search for an anime to begin")
        self._set_busy(False)
        self.status.set("Stopped")

    def poll(self):
        while not self.events.empty():
            session, kind, data = self.events.get()
            if session is self.session:
                self.handle(kind, data)
        self.root.after(100, self.poll)

    def handle(self, kind, data):
        if kind == "output":
            self.last_output = data
            self.status.set(data)
        elif kind == "menu":
            prompt, multi, options = data
            hint = " (Shift-click for a range)" if multi else ""
            self._show(prompt.rstrip(": .") + hint, options, multi)
            self._set_busy(False)
            self.status.set("Ready")
        else:
            self.session = None
            self._show("Search for an anime to begin")
            self._set_busy(False)
            # ani-cli exits 0 even when a download failed, so always show its last words.
            self.status.set(f"{'Failed' if data else 'Finished'}: {self.last_output or 'no output'}")

    def quit(self):
        if self.busy:
            if not messagebox.askokcancel("ani-cli", "ani-cli is still working. Stop it and quit?"):
                return
            if self.session:  # it may have finished while the question was open
                self.session.kill()
        elif self.session:
            self.session.close()
        self.root.destroy()
        self.tmp.cleanup()


def main():
    if WINDOWS:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # otherwise the window is blurry when scaled
    root = tk.Tk()
    bash = find_bash()
    if not bash:
        root.withdraw()
        messagebox.showerror("ani-cli", "ani-cli needs Git for Windows.\n\nInstall it from https://git-scm.com and start again.")
        return
    App(root, bash)
    root.mainloop()


if __name__ == "__main__":
    main()
