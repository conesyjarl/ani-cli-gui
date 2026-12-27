"""Drives the real window and the bundled ani-cli, with canned web pages, a fake player and a fake yt-dlp."""

import os
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

import webview

import ani_cli_gui as gui

# ani-cli prefers curl_firefox135 over curl, so a stub with that name takes over its requests.
SHOW = 'external_ids:{anilist:["%s"],mal:["%s"]},title:{english:"%s"},format:"TV"}'
STREAM = 'tracks:[{track:"sub",providers:[{provider:"p",servers:[{server:"s",streams:[{url:"https://example.invalid/v.mp4",format:"mp4",quality:"1080p"}]}]}]}],config:'
STUBS = {
    "curl_firefox135": f"""#!/bin/sh
case "$*" in
    *q=slow*) sleep 4; : >"$TEST_DIR/late" ;;
    *q=film*) printf '%s\\n' 'items:[{{id:"cc",{SHOW % (3, 33, "A Film")}],entityItems:' ;;
    */search*) printf '%s\\n' 'items:[{{id:"aa",{SHOW % (1, 11, "First Show")},{{id:"bb",{SHOW % (2, 22, "Zweite: Schöne")}],entityItems:' ;;
    */watch/cc/*) printf '%s\\n' '{{number:1,x:1}}' '{STREAM}' ;;
    */watch/*) printf '%s\\n' '{{number:1,x:1}},{{number:2,x:1}},{{number:3,x:1}}' '{STREAM}' ;;
esac
printf ' 200'
""",
    "fakeplayer": '#!/bin/sh\necho "$*" >>"$TEST_DIR/played"\n',
    "ffmpeg": "#!/bin/sh\nexit 1\n",
    "yt-dlp": """#!/bin/sh
[ -e "$TEST_DIR/broken" ] && exit 1
while [ $# -gt 0 ]; do
    case "$1" in -P) case "$2" in temp:*) ;; *) dir=$2 ;; esac ;; -o) name=$2 ;; esac
    shift
done
: >"$dir/$name"
""",
}
CHART = "".join(
    f'<a href="x" id="#area{i}" rel="#info{i}" class="hoverinfo_trigger">{t}</a></h3>'
    for i, t in ((22, "Zweite &amp; &lt;Schöne&gt;"), (33, "film"))
)


def wait(done, what, seconds=40):
    end = time.time() + seconds
    while not (result := done()):
        assert time.time() < end, f"timed out: {what}"
        time.sleep(0.05)
    return result


def check_api(api, tmp):
    history = tmp / "history/ani-hsts"
    history.parent.mkdir()
    history.write_text("4\tal:1\tFirst Show\n7\tReooPAxPMsHM4KPMY\tOld id\n", encoding="utf-8")
    assert api.history() == [{"episode": "4", "anilist": 1, "title": "First Show"}]

    shows = api.search("-D it's a * test")  # must not be read as "delete history"
    assert [(s["anilist"], s["mal"], s["title"]) for s in shows] == [(1, 11, "First Show"), (2, 22, "Zweite: Schöne")]

    show = api.show(["whatever"], 0, 22)
    assert (show["index"], show["episodes"]) == (2, ["1", "2", "3"]), show

    film = api.show(["film"], 3, 0)
    assert film["episodes"] == ["1"], film
    try:
        api.show(["film"], 99, 0)
        raise AssertionError("found a show that is not there")
    except RuntimeError as e:
        assert "does not have this show" in str(e)
    assert not (tmp / "played").exists(), "looking at a film started it"
    assert len(api.history()) == 1, "looking at a film changed the history"

    played = lambda: (tmp / "played").read_text().count("example.invalid/v.mp4") if (tmp / "played").exists() else 0
    menu = lambda ep: lambda: next((j for j in api.jobs() if j["state"] == "menu" and j["about"] == f"Episode {ep}"), None)
    api.play(show, "1", "2", False)
    job = wait(menu(2), "menu after a range")
    wait(lambda: played() == 2, "two episodes played")
    api.reply(job["id"], "next")
    wait(menu(3), "menu after next")
    wait(lambda: played() == 3, "third episode played")
    assert api.history()[0] == {"episode": "3", "anilist": 2, "title": "Zweite: Schöne"}, api.history()
    api.stop(job["id"])
    assert api.jobs() == []

    api.save({"folder": str(tmp), "unknown": 1})
    assert "unknown" not in api.settings()
    for broken, state in ((False, "done"), (True, "failed")):
        if broken:
            (tmp / "Zweite_ Schöne Episode 1.mp4").unlink()
            (tmp / "broken").touch()
        api.play(show, "1", "1", True)
        job = wait(lambda: next((j for j in api.jobs() if j["state"] in ("done", "failed")), None), "download")
        assert job["state"] == state, job
        api.stop(job["id"])

    # Stop must take down what ani-cli started, not only the shell.
    api.play(show | {"query": "slow"}, "1", "1", False)
    wait(lambda: api._jobs and list(api._jobs.values())[0]["_session"].pid, "start")
    time.sleep(1)
    api.stop(api.jobs()[0]["id"])
    time.sleep(4)
    assert not (tmp / "late").exists(), "a child outlived Stop"


def check_window(window, tmp):
    js = window.evaluate_js
    text = lambda selector: js(f"document.querySelector('{selector}')?.innerText || ''")
    wait(lambda: js("document.querySelectorAll('.card').length") == 2, "popular shows")
    assert js("[...document.querySelectorAll('.card')].every(c => c.innerText.trim())")
    before = (tmp / "played").read_text().count("\n")
    js("document.querySelector('.card').click()")
    wait(lambda: js("document.querySelectorAll('.episode').length") == 3, "episodes")
    js("document.querySelectorAll('.episode .open')[1].click()")
    wait(lambda: "Episode 2" in text(".job"), "the player bar")
    wait(lambda: (tmp / "played").read_text().count("\n") == before + 1, "episode 2 played")


def main():
    tmp = Path(tempfile.mkdtemp())
    for name, body in STUBS.items():
        (tmp / name).write_text(body, encoding="utf-8", newline="\n")
        (tmp / name).chmod(0o755)
    os.environ |= {
        "PATH": str(tmp) + os.pathsep + os.environ["PATH"],
        "ANI_CLI_PLAYER": "fakeplayer",
        "ANI_CLI_HIST_DIR": (tmp / "history").as_posix(),
        "TEST_DIR": tmp.as_posix(),
    }
    gui.DATA = tmp / "data"
    gui.fetch = lambda url: CHART
    api = gui.Api()
    window = gui.create_window(api)
    result = []

    def run():
        try:
            assert api.chart("popular", 0)[0] == {"mal": 22, "title": "Zweite & <Schöne>"}
            check_api(api, tmp)
            check_window(window, tmp)
            result.append("ok")
        except BaseException:
            traceback.print_exc()
        window.destroy()

    threading.Timer(150, os._exit, [2]).start()  # a window that never opens must not hang the build
    webview.start(run)
    print(*result or ["FAILED"], flush=True)
    os._exit(0 if result else 1)


if __name__ == "__main__":
    main()
