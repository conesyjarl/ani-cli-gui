"""Drives the real window and the bundled ani-cli, with canned web pages and a fake player."""

import os
import shutil
import tempfile
import time
import tkinter as tk
from pathlib import Path

import ani_cli_gui as gui

# ani-cli prefers curl_firefox135 over curl, so a stub with that name takes over its requests.
CURL = r"""#!/bin/sh
case "$*" in
    */search*) printf '%s\n' 'items:[{id:"aa",external_ids:{anilist:["1"],mal:["11"]},title:{english:"First Show"},format:"TV"},{id:"bb",external_ids:{anilist:["2"],mal:["22"]},title:{english:"Zweite Schöne"},format:"TV"}],entityItems:' ;;
    */watch/bb/*) printf '%s\n' '{number:1,x:1},{number:2,x:1},{number:3,x:1}' 'tracks:[{track:"sub",providers:[{provider:"p",servers:[{server:"s",streams:[{url:"https://example.invalid/v.mp4",format:"mp4",quality:"1080p"}]}]}]}],config:' ;;
esac
printf ' 200'
"""
PLAYER = '#!/bin/sh\necho "$*" >>"$FAKE_PLAYER_LOG"\n'


def main():
    tmp = Path(tempfile.mkdtemp())
    for name, body in (("curl_firefox135", CURL), ("fakeplayer", PLAYER)):
        (tmp / name).write_text(body, encoding="utf-8", newline="\n")
        (tmp / name).chmod(0o755)
    log = tmp / "played"
    os.environ |= {
        "PATH": str(tmp) + os.pathsep + os.environ["PATH"],
        "ANI_CLI_PLAYER": "fakeplayer",
        "ANI_CLI_HIST_DIR": (tmp / "history").as_posix(),
        "FAKE_PLAYER_LOG": log.as_posix(),
    }
    gui.SCRIPT = tmp / "copy" / "ani-cli"

    root = tk.Tk()
    app = gui.App(root, gui.find_bash())

    def wait(done):
        end = time.time() + 60
        while not done():
            assert time.time() < end, f"timed out: {app.prompt.get()!r} / {app.status.get()!r}"
            root.update()
            time.sleep(0.02)

    def pick(*rows):
        app.list.selection_clear(0, "end")
        for row in rows:
            app.list.selection_set(row)
        app.choose()
        wait(lambda: not app.busy)

    def search(text):
        app.query.set(text)
        app.search()
        wait(lambda: not app.busy)

    def played():
        return log.read_text().count("example.invalid/v.mp4") if log.exists() else 0

    search("-D it's a * test")  # must not be read as "delete history"
    assert app.options == ["1 First Show", "2 Zweite Schöne"], (app.options, app.status.get())

    pick(1)
    assert app.options == ["1", "2", "3"], (app.options, app.status.get())
    assert app.list["selectmode"] == "extended"

    pick(0, 1)  # a range plays every episode in it
    assert app.prompt.get().startswith("Playing episode 2 of Zweite Sch"), app.prompt.get()
    wait(lambda: played() == 2)

    pick(app.options.index("next"))
    assert app.prompt.get().startswith("Playing episode 3"), app.prompt.get()
    wait(lambda: played() == 3)
    history = (tmp / "history/ani-hsts").read_text(encoding="utf-8")
    assert history == "3\tal:2\tZweite Schöne\n", history

    pick(app.options.index("next"))  # there is no episode 4
    assert app.status.get() == "Failed: Out of range", app.status.get()

    # Stop must take down what ani-cli started, not only the shell.
    (tmp / "curl_firefox135").write_text('#!/bin/sh\nsleep 5\n: >"$FAKE_PLAYER_LOG.late"\n', newline="\n")
    app.query.set("slow")
    app.search()
    session = app.session
    wait(lambda: session.pid)
    time.sleep(1.5)
    app.stop()
    session.proc.wait(10)
    time.sleep(5)
    assert not Path(f"{log}.late").exists(), "a child outlived Stop"

    app.quit()
    shutil.rmtree(tmp, ignore_errors=True)
    print("ok")


if __name__ == "__main__":
    main()
