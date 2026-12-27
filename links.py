"""Finds an episode's video links for ani-cli, asking all servers at once.

ani-cli asks them one by one and starts dozens of programs for each, which takes 10 to 25 seconds on
Windows. speed_up() makes a copy of the script ask us first; whenever we find nothing, for example
because the site changed, the script goes on with its own search.
"""

import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urljoin

HOOKS = {
    # A show the app has already looked up does not have to be searched again.
    "miruro_search": """
    [ -n "$ANI_GUI_SHOW" ] && { printf '%s' "$ANI_GUI_SHOW"; return 0; }""",
    "miruro_episodes": """
    [ -n "$ANI_GUI_EPISODES" ] && { printf '%s' "$ANI_GUI_EPISODES"; return 0; }""",
    # Runs in ani-cli's main shell, so "exit" ends it: when only listing, the episode's number is enough.
    "miruro_media": """
    [ -n "$ANI_GUI_LISTING" ] && { printf '@@EPISODE %s\\n' "$1" >&4; exit 0; }
    _gui="$ANI_GUI_SHIMS/links-$$"
    printf '@@LINKS %s %s %s %s\\n' "$$" "$anime_id" "$1" "$2" >&4
    while [ ! -e "$_gui" ]; do
        [ -d "$ANI_GUI_SHIMS" ] || exit 1
        sleep 0.1
    done
    links=$(cat "$_gui")
    rm -f "$_gui"
    [ -n "$links" ] && { mal_id="${anime_id##*:}"; return 0; }""",
}


def speed_up(script):
    """The script with our hooks, or None if a new version no longer has the functions they go into."""
    for name, code in HOOKS.items():
        start = f"\n{name}() {{"
        if script.count(start) != 1:
            return None
        script = script.replace(start, start + code)
    return script


def get(url, *headers, seconds=4):
    # curl, because that is what the site lets ani-cli in with.
    command = ["curl", "-fsSL", "-m", str(seconds), "-A", AGENT, *(x for h in headers for x in ("-H", h)), url]
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(command, capture_output=True, creationflags=flags).stdout.decode("utf-8", "replace")


AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


def last(pattern, text):
    found = re.findall(pattern, text)
    return found[-1] if found else ""


def subtitle(entries):
    """The English subtitles: the ones marked as default, else the first."""
    english = [e for e in entries if re.search(r'language:"en(-[^"]+|g)?"|language:"[Ee]nglish"|label:"[Ee]nglish', e)]
    chosen = [e for e in english if re.search(r"[,{]default:true[,}]", e)][-1:] or english[:1]
    return last(r'file:"([^"]*)"', chosen[0]) if chosen else ""


def servers(page, dub):
    """Every stream on a watch page: [{name, url, hls, quality, referer, origin, subtitle}]"""
    line = next((x for x in page.splitlines() if "tracks:[" in x), "")
    shared, _, _ = line.partition("tracks:[")
    tracks = line.rpartition("tracks:[")[2].partition("],config:")[0].split('{track:"')
    streams = []
    for kind in ["dub"] if dub else ["ssub", "sub"]:
        track = next((t for t in tracks if t.startswith(f'{kind}"')), "")
        for provider in track.split('{provider:"')[1:]:
            sub = subtitle(re.sub(r"\} *, *\{", "}\n{", provider).splitlines())
            if not sub and (name := re.search(r"subtitles:([a-z])[,}]", provider)):
                sub = subtitle(re.findall(name[1] + r'\[[0-9]*\]=\{language:"en[^;]*', shared))
            for server in provider.split('{server:"')[1:]:
                referer = last(r'Referer:"([^"]*)"', server)
                origin = last(r'Origin:"([^"]*)"', server) or "".join(re.findall(r"^https?://[^/]+", referer))
                listed = re.search(r"streams:\[([^\]]*)\]", server)
                for stream in re.split(r'(?<=\}),(?=\{url:")', listed[1]) if listed else []:
                    if url := last(r'url:"([^"]+)"', stream):
                        streams.append(
                            {
                                "name": server.partition('"')[0],
                                "url": url,
                                "hls": "hls" in last(r'format:"([^"]+)"', stream),
                                "quality": last(r'quality:"([^"]+)"', stream) or "default",
                                "referer": referer,
                                "origin": origin,
                                "subtitle": sub,
                            }
                        )
        if streams:
            break
    return streams


def variants(playlist, url):
    """([(quality, address)], address of separate sound) from an HLS playlist, or None if it is not one."""
    if "#EXTM3U" not in playlist:
        return None
    lines = [x.strip() for x in playlist.splitlines()]
    sound = [x for x in lines if x.startswith("#EXT-X-MEDIA:") and "TYPE=AUDIO" in x]
    sound = ([x for x in sound if "DEFAULT=YES" in x] or sound)[:1]
    audio = last(r'URI="([^"]*)"', sound[0]) if sound else ""
    found = []
    for info, address in zip(lines, lines[1:]):
        if info.startswith("#EXT-X-STREAM-INF:") and address and address[0] != "#":
            height = re.search(r"RESOLUTION=\d+x(\d+)", info)
            found.append((f"{height[1]}p" if height else "default", urljoin(url, address)))
    return found or [("default", url)], urljoin(url, audio) if audio else ""


def resolve(script, show, episode, dub):
    """ani-cli's own list of links, best first: "1080p server >address|referer|origin|hls|sound|subtitles"."""
    base = re.search(r'^miruro_base="([^"]+)"', script, re.M)
    page = get(f"{base[1]}/watch/{show.split(':')[1]}/x?ep={episode}", seconds=10)
    streams = servers(page, dub)

    def ask(s):
        if not s["hls"]:
            return [(s["quality"], s["url"])], ""
        headers = [f"{name}: {s[key]}" for name, key in (("Origin", "origin"), ("Referer", "referer")) if s[key]]
        return variants(get(s["url"], *headers), s["url"])

    pool = ThreadPoolExecutor(16)
    answers = [pool.submit(ask, s) for s in streams]
    wait(answers, timeout=4.5)  # a dead server must not hold up the others
    pool.shutdown(wait=False, cancel_futures=True)
    rows = []
    for s, answer in zip(streams, answers):
        if answer.done() and not answer.cancelled() and not answer.exception() and answer.result():
            found, audio = answer.result()
            for quality, url in found:
                parts = [f"{quality} {s['name']} >{url}", s["referer"], s["origin"], str(int(s["hls"])), audio, s["subtitle"]]
                rows.append("|".join(parts))
    height = lambda row: int(n[0]) if (n := re.match(r"\d+", row)) else 0
    return "\n".join(sorted(rows, key=height, reverse=True))
