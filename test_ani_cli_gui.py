"""Drives the real window and the bundled ani-cli, with canned web pages and fake players and downloads."""

import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import webview

import ani_cli_gui as gui
import links
import soia
import updater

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
    "fakesoia": '#!/bin/sh\necho "$1" >>"$TEST_DIR/soia"\nsleep 60 &\ntrap "kill $!" TERM\nwait\n',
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

    # Without our links ani-cli has to find them itself, and without room for our shortcuts it runs as it is.
    fast, speed_up = links.get, links.speed_up
    for name, broken in (("get", lambda *_, **__: "a page from a changed site"), ("speed_up", lambda _: None)):
        setattr(links, name, broken)
        before = played()
        api.play(show, "2", "2", False)
        job = wait(menu(2), f"menu without {name}")
        wait(lambda: played() == before + 1, f"an episode without {name}")
        api.stop(job["id"])
        links.get, links.speed_up = fast, speed_up

    # Stop must take down what ani-cli started, not only the shell.
    links.speed_up = lambda _: None  # so that it searches
    api.play(show | {"query": "slow"}, "1", "1", False)
    wait(lambda: api._jobs and list(api._jobs.values())[0]["_session"].pid, "start")
    time.sleep(1)
    api.stop(api.jobs()[0]["id"])
    time.sleep(4)
    assert not (tmp / "late").exists(), "a child outlived Stop"
    links.speed_up = speed_up


def serve(answer):
    """A local web server; answer(path, headers) gives (status, body)."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = answer(self.path, self.headers)
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = soia.Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def check_relay():
    files = {
        "/a/master.m3u8": b'#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,URI="sound.m3u8"\n#EXT-X-STREAM-INF:BANDWIDTH=1\n../b/video.html\n',
        "/b/video.html": b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="/key"\n#EXTINF:4,\nseg1.jpg?x=1\n',
        "/b/seg1.jpg?x=1": b"segment",
    }
    allowed = lambda headers: headers["Referer"] == "https://ref.example/" and headers["Origin"] == "https://ref.example"
    site = serve(lambda path, headers: (200, files[path]) if allowed(headers) and path in files else (403, b""))
    get = lambda url: urllib.request.urlopen(url, timeout=10).read().decode()
    relay = soia.Relay()
    address = soia.address(
        relay,
        ["--referrer=https://ref.example/", "--http-header-fields=Origin: https://ref.example", "--sub-file=https://x/s.vtt"]
        + ["--force-media-title=Schön; 100% Episode 1", f"{site}/a/master.m3u8"],
    )
    assert address.startswith("edl://!global_tags,title=%22%Schön; 100% Episode 1;"), address
    assert "flags=default" in address
    master = get("http://" + address.split("http://")[1].split(";")[0]).splitlines()
    assert master[1].startswith('#EXT-X-MEDIA:TYPE=AUDIO,URI="http://127.0.0.1:') and master[1].endswith('.m3u8"'), master
    video = get(master[3]).splitlines()
    assert video[1].endswith('.key"') and video[3].endswith(".ts"), video
    assert get(video[3]) == "segment"
    try:
        get(video[3].replace("/", "/x", 3).replace("http:/x/x", "http://"))
        raise AssertionError("the relay answered without its key")
    except urllib.error.HTTPError as e:
        assert e.code == 404


def check_links():
    server = lambda name, url, form: (
        f'{{server:"{name}",headers:{{Referer:"https://r.example/x",}},streams:[{{url:"{url}",format:"{form}",quality:"480p"}}]}}'
    )
    page = (
        'a=1;c[0]={language:"en",file:"https://s/shared.vtt"};tracks:[{track:"sub",providers:['
        '{provider:"p",subtitles:[{language:"de",file:"https://s/de.vtt"},{language:"en",file:"https://s/1.vtt"},'
        '{language:"en-US",file:"https://s/2.vtt",default:true}],servers:['
        + ",".join([server("dead", "https://v/dead.m3u8", "hls"), server("one", "https://v/x/m.m3u8?t=1", "hls")])
        + ']},{provider:"q",subtitles:c,servers:[' + server("two", "https://v/2.mp4", "mp4") + "]}]}],config:{}"
    )
    playlist = '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,URI="/a.m3u8"\n#EXT-X-STREAM-INF:RESOLUTION=640x360\nlow.m3u8\n'
    playlist += "#EXT-X-STREAM-INF:RESOLUTION=1920x1080\nhttps://w/high.m3u8\n"
    asked, old = [], links.get

    def get(url, *headers, **_):
        asked.append((url, headers))
        return page if "/watch/" in url else playlist if "m.m3u8" in url else ""

    links.get = get
    found = links.resolve('x\nmiruro_base="https://site"\n', "1:abc:2", "7", False).splitlines()
    assert found == [
        "1080p one >https://w/high.m3u8|https://r.example/x|https://r.example|1|https://v/a.m3u8|https://s/2.vtt",
        "480p two >https://v/2.mp4|https://r.example/x|https://r.example|0||https://s/shared.vtt",
        "360p one >https://v/x/low.m3u8|https://r.example/x|https://r.example|1|https://v/a.m3u8|https://s/2.vtt",
    ], found
    assert asked[0][0] == "https://site/watch/abc/x?ep=7"
    assert ("https://v/x/m.m3u8?t=1", ("Origin: https://r.example", "Referer: https://r.example/x")) in asked
    assert links.resolve('\nmiruro_base="https://site"\n', "1:abc:2", "7", True) == ""
    links.get = old


def check_updater(tmp):
    data, folder = b"installer", tmp / "update"
    asset = {
        "name": "setup",
        "browser_download_url": serve(lambda *_: (200, data)) + "/setup",
        "size": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }
    old, updater.github.newest = updater.github.newest, lambda *_: (tag, asset)
    tag = "v" + updater.VERSION
    assert updater.fetch(folder) is None
    tag = "v10.0"  # newer than 9.9 only when compared as numbers
    version, file = updater.fetch(folder)
    assert version == "10.0" and file.read_bytes() == data
    file.write_bytes(b"half")
    assert updater.fetch(folder)[1].read_bytes() == data, "kept a damaged download"
    tag = "v0.1"
    assert updater.fetch(folder) is None and not list(folder.iterdir()), "an old installer was left behind"
    updater.github.newest = old


def check_watchlist(api):
    a, b = {"anilist": 1, "mal": 11, "title": "A <b>"}, {"anilist": 0, "mal": 22, "title": "B"}
    assert api.watchlist() == []
    api.keep(a, True)
    assert api.keep(b, True) == [b, a] == api.watchlist()
    assert api.keep({"anilist": 1, "title": "A"}, True) == [{"anilist": 1, "mal": 0, "title": "A"}, b], "the same show twice"
    assert api.keep({"anilist": 5, "mal": 22, "title": "B"}, False) == [{"anilist": 1, "mal": 0, "title": "A"}]
    assert api.keep({"anilist": 1, "title": "A"}, False) == []

    def fetch(url):
        asked.append(url)
        if "nobody" in url:
            raise RuntimeError("curl: (22) The requested URL returned error: 400")
        offset = int(re.search(r"offset=(\d+)", url)[1])
        row = {"anime_title": 86, "num_watched_episodes": 3, "anime_num_episodes": 11}
        return json.dumps([row | {"anime_id": n} for n in range(offset, min(offset + 300, 301))])

    asked, old, gui.fetch = [], gui.fetch, fetch
    for wrong in ("", "a", "no spaces", "../../etc", "https://example.com/profile/x?y"):
        try:
            api.connect_mal(wrong)
        except RuntimeError:
            continue
        raise AssertionError(f"accepted {wrong!r}")
    assert not asked
    try:
        api.connect_mal("nobody")
        raise AssertionError("connected to a list that is not there")
    except RuntimeError as error:
        assert "nobody" in str(error)
    assert api.settings()["mal"] == ""
    assert api.connect_mal(" https://myanimelist.net/profile/Some_one ")["mal"] == "Some_one"
    rows = api.mal_list(6)
    assert len(rows) == 301 and rows[300] == {"mal": 300, "title": "86", "seen": 3, "of": 11}
    assert "/animelist/Some_one/load.json?status=6&offset=300" in asked[-1]
    api.save({"mal": ""})
    gui.fetch = old


def check_players(api):
    del os.environ["ANI_CLI_PLAYER"]
    old, gui.find_players = gui.find_players, lambda: found
    found = ["soia-mpv", "vlc"]
    assert gui.find_player() == "soia-mpv"
    api.save({"player": "vlc"})
    assert gui.find_player() == "vlc"
    found = ["mpv"]
    assert gui.find_player() == "mpv", "no other player while the chosen one is missing"
    found = []
    assert gui.find_player() is None
    api.save({"player": "soia-mpv"})
    gui.find_players = old
    os.environ["ANI_CLI_PLAYER"] = "fakeplayer"


def check_download(tmp):
    program = "soia.exe" if gui.WINDOWS else "Soia.app/Contents/MacOS/soia"
    packed = io.BytesIO()
    if gui.WINDOWS:
        with zipfile.ZipFile(packed, "w") as z:
            z.writestr(program, "new")
    else:
        with tarfile.open(fileobj=packed, mode="w:gz") as t:
            entry = tarfile.TarInfo(program)
            entry.size, entry.mode = 3, 0o755
            t.addfile(entry, io.BytesIO(b"new"))
    data = packed.getvalue()
    asset = {
        "name": "soia.zip" if gui.WINDOWS else "soia.tar.gz",
        "browser_download_url": serve(lambda *_: (200, data)) + "/soia",
        "size": len(data),
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }
    folder = tmp / "programs/soia"
    old, soia.newest = soia.newest, lambda: asset
    soia.download(folder, lambda _: None, lambda: False)
    assert Path(soia.find(folder)).read_text() == "new"
    asset["digest"] = "sha256:0"
    try:
        soia.download(folder, lambda _: None, lambda: False)
        raise AssertionError("took a damaged download")
    except RuntimeError as e:
        assert "damaged" in str(e)
    assert Path(soia.find(folder)).read_text() == "new", "a failed update removed the old one"
    assert not folder.with_name("soia.new").exists()
    soia.newest = old


def check_soia(api, tmp):
    """Soia gets one address per episode, and "next" replaces it without anyone closing a window."""
    del os.environ["ANI_CLI_PLAYER"]
    find, soia.find = soia.find, lambda _: str(tmp / "fakesoia")
    opened = lambda: (tmp / "soia").read_text(encoding="utf-8").splitlines() if (tmp / "soia").exists() else []
    show = api.show(["whatever"], 0, 22)
    api.play(show, "1", "1", False)
    wait(lambda: len(opened()) == 1, "Soia to open")
    job = wait(lambda: next((j for j in api.jobs() if j["state"] == "menu"), None), "menu while Soia plays")
    assert api._window.confirm_close
    api.reply(job["id"], "next")
    wait(lambda: len(opened()) == 2, "the next episode")
    assert "title=%25%Zweite: Schöne Episode 2;" in opened()[1], opened()
    wait(lambda: api._jobs[job["id"]]["state"] == "menu", "menu for episode 2")
    api._jobs[job["id"]]["_session"].signal(api._jobs[job["id"]]["_player"])  # as if Soia were closed
    api.stop(job["id"])
    assert not api.jobs() and not api._window.confirm_close
    soia.find = find
    os.environ["ANI_CLI_PLAYER"] = "fakeplayer"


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

    # 1 -> 2 (a film) -> 3 -> 4 (not out yet), plus an OVA and a manga that are not seasons
    js("""
      window.node = (id, format, more) => ({ id, idMal: id, type: "ANIME", format, status: "FINISHED", episodes: 12,
        title: { english: "Part " + id }, startDate: { year: 2000 + id }, coverImage: {}, ...more });
      const to = (...links) => ({ relations: { edges: links.map(([relationType, node]) => ({ relationType, node })) } });
      anilist = async (query, { ids }) => ids.map((id) => ({
        1: node(1, "TV", to(["SEQUEL", node(2, "MOVIE")], ["PREQUEL", node(9, "OVA")], ["PREQUEL", node(8, "MANGA", { type: "MANGA" })])),
        2: node(2, "MOVIE", to(["SEQUEL", node(3, "TV")], ["PREQUEL", node(1, "TV")])),
        3: node(3, "TV", to(["SEQUEL", node(4, "TV", { status: "NOT_YET_RELEASED" })])),
      })[id]).filter(Boolean);
      show({ anilist: 1, mal: 11, title: "First Show" });
    """)
    wait(lambda: js("document.querySelectorAll('.season option').length") == 3, "seasons")
    names = js("[...document.querySelectorAll('.season option')].map((o) => o.textContent)")
    assert names == ["Part 1 · 2001", "Part 2 · film · 2002", "Part 3 · 2003"], names
    js("const s = document.querySelector('.season select'); s.selectedIndex = 2; s.dispatchEvent(new Event('change'))")
    wait(lambda: text(".about h1") == "Part 3", "the third season")
    assert js("document.querySelector('.season select')?.selectedIndex ?? 2") == 2

    # The banner: only shows with a picture, changes by itself, and stops when told to
    js("""
      for (const [id, bannerImage] of [[1, "https://x.invalid/1.jpg"], [2, null], [3, "https://x.invalid/3.jpg"]])
        learn(node(id, "TV", { bannerImage, genres: ["Drama"], coverImage: { color: "#ff0000" } }));
      charts.airing = [1, 2, 3].map((anilist) => ({ anilist, title: "" }));
      open_("airing");
      document.head.append(h("style", {}, ".dot::before { animation-duration: .5s !important }"));
    """)
    on = lambda: text(".slide.on h1")
    awake = lambda check: js("document.body.classList.remove('asleep')") or check()  # another window may be in front
    wait(lambda: js("document.querySelectorAll('.slide').length") == 2, "the banner")
    assert on() == "Part 1"
    if js("matchMedia('(prefers-reduced-motion: reduce)').matches"):  # so on GitHub's machines
        print("Reduced motion: the banner has to stand still")
        assert js("getComputedStyle(document.querySelector('.pause')).display") == "none"
    else:
        wait(lambda: awake(lambda: on() == "Part 3"), "the second banner")
        wait(lambda: awake(lambda: on() == "Part 1"), "the first banner again")
        js("document.querySelector('.pause').click()")
    before = on()
    time.sleep(1.2)
    awake(lambda: None)
    assert on() == before, "the banner did not stand still"
    js("document.querySelector('.dot:not([aria-current])').click()")
    wait(lambda: on() != before, "the banner of the dot")
    before = on()

    js("document.querySelector('.slide.on .keep').click()")
    wait(lambda: "✓" in text(".slide.on .keep"), "the show to be kept")
    js("document.querySelector('nav [data-view=list]').click()")
    wait(lambda: text(".card b") == before and js("!!document.querySelector('form.need')"), "my list")
    assert js("document.querySelector('nav [data-view=mal]').hidden")
    old, gui.fetch = gui.fetch, lambda _: json.dumps(
        [{"anime_id": 22, "anime_title": "x", "num_watched_episodes": 2, "anime_num_episodes": 3}]
    )
    js("document.querySelector('form.need input').value = 'someone'; document.querySelector('form.need').requestSubmit()")
    wait(lambda: text(".card small") == "Episode 2 of 3", "the MyAnimeList tab")
    assert js("document.querySelector('nav button').innerText") == "MyAnimeList" and not js("document.querySelector('nav button').hidden")
    js("document.querySelector('.card').click()")
    wait(lambda: "Continue with episode 3" in text(".about .primary"), "progress from MyAnimeList")
    js("document.querySelector('#connect').click()")
    wait(lambda: js("document.querySelector('nav [data-view=mal]').hidden"), "the tab to go away")
    gui.fetch = old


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
    links.get = lambda url, *_, **__: STREAM
    api = gui.Api()
    window = gui.create_window(api)
    result = []

    def run():
        try:
            assert api.chart("popular", 0)[0] == {"mal": 22, "title": "Zweite & <Schöne>"}
            check_relay()
            check_links()
            check_updater(tmp)
            check_players(api)
            check_watchlist(api)
            check_download(tmp)
            check_api(api, tmp)
            check_soia(api, tmp)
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
