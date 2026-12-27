"""Soia (github.com/FengZeng/soia) as the player: finding it, downloading it and feeding it streams.

Soia opens a file or an address and nothing more, while most streams need a Referer header and bring
their sound and subtitles separately. So a stream becomes one mpv edl:// address that joins the parts,
and every part of it points at a relay in this process that adds the headers.
"""

import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socketserver
import ssl
import sys
import tarfile
import threading
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import certifi

LATEST = "https://api.github.com/repos/FengZeng/soia/releases/latest"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
# A packaged Python on macOS does not know where the system keeps its certificate authorities.
TLS = ssl.create_default_context(cafile=certifi.where())
MEDIA = {".ts", ".aac", ".m4s", ".m4a", ".mp4", ".mp3", ".vtt", ".m3u8"}


def find(folder):
    """The Soia program: our own download first, then a normal installation."""
    if sys.platform == "win32":
        places = [folder, Path(os.path.expandvars(r"%LOCALAPPDATA%\Soia")), Path(os.path.expandvars(r"%ProgramFiles%\Soia"))]
        names = ["soia.exe", "*/soia.exe"]
    else:
        places = [folder, Path("/Applications"), Path.home() / "Applications"]
        names = ["Soia.app/Contents/MacOS/soia"]
    return next((str(p) for place in places for name in names for p in place.glob(name)), None)


def newest():
    """The name, address, size and SHA-256 of the latest build for this computer."""
    arm = platform.machine().lower() in ("arm64", "aarch64")
    ending = f"Windows-{'arm64' if arm else 'x64'}-portable.zip" if sys.platform == "win32" else "macOS-arm64.app.tar.gz"
    with urllib.request.urlopen(LATEST, timeout=20, context=TLS) as answer:
        release = json.load(answer)
    asset = next((a for a in release["assets"] if a["name"].endswith(ending)), None)
    if not asset or not str(asset.get("digest")).startswith("sha256:"):
        raise RuntimeError("Soia has no build for this computer")
    return asset


def download(folder, progress, cancelled):
    """Put the latest Soia in folder. progress gets a text; cancelled() ends the download."""
    asset = newest()
    new = folder.with_name("soia.new")
    shutil.rmtree(new, ignore_errors=True)
    new.mkdir(parents=True)
    try:
        archive, digest, done = new / asset["name"], hashlib.sha256(), 0
        request = urllib.request.urlopen(asset["browser_download_url"], timeout=30, context=TLS)
        with request as answer, archive.open("wb") as file:
            while block := answer.read(1 << 18):
                if cancelled():
                    raise RuntimeError("Cancelled")
                file.write(block)
                digest.update(block)
                done += len(block)
                progress(f"{done / asset['size']:.0%} of {asset['size'] / 1e6:.0f} MB")
        if "sha256:" + digest.hexdigest() != asset["digest"]:
            raise RuntimeError("The download was damaged. Try again")
        progress("Unpacking…")
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(new)
        else:
            with tarfile.open(archive) as t:
                t.extractall(new, filter="data")
        archive.unlink()
        if not find(new):
            raise RuntimeError("The download does not contain Soia")
        try:
            if folder.exists():
                shutil.rmtree(folder)
            new.rename(folder)
        except OSError:
            raise RuntimeError("Close Soia, then try again") from None
    finally:
        shutil.rmtree(new, ignore_errors=True)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self):
        # HTTPServer also looks up its own name, for which macOS asks the user about "local networks".
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def handle_error(self, *_):
        pass  # players hang up whenever they like


class Relay:
    """Fetches streams for the player on 127.0.0.1, with the headers their server wants."""

    def __init__(self):
        self.streams = {}  # unguessable key -> headers, so no web page can use the relay
        relay = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                relay._serve(self)

            do_HEAD = do_GET

            def log_message(self, *_):
                pass

        self.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, referer, origin):
        self.streams.clear()  # one player at a time
        key = secrets.token_urlsafe(16)
        self.streams[key] = {k: v for k, v in (("Referer", referer), ("Origin", origin)) if v}
        return key

    def address(self, key, url, ending):
        name = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return f"http://127.0.0.1:{self.server.server_port}/{key}/{name}{ending}"

    def _serve(self, request):
        key, _, name = request.path.lstrip("/").partition("/")
        headers = self.streams.get(key)
        try:
            name = name.partition(".")[0]
            url = base64.urlsafe_b64decode(name + "=" * (-len(name) % 4)).decode()
        except ValueError:
            url = ""
        if headers is None or urlsplit(url).scheme not in ("http", "https"):
            return self._fail(request, 404)
        headers = headers | {"User-Agent": AGENT}
        if request.headers.get("Range"):
            headers["Range"] = request.headers["Range"]
        try:
            upstream = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30, context=TLS)
        except urllib.error.HTTPError as e:
            return self._fail(request, e.code)
        except OSError:
            return self._fail(request, 502)
        with upstream:
            try:
                start = upstream.read(7)
                if start == b"#EXTM3U":
                    text = (start + upstream.read()).decode("utf-8", "replace")
                    body = self._playlist(key, upstream.url, text).encode()
                    self._head(request, 200, "application/vnd.apple.mpegurl", len(body))
                    if request.command == "GET":
                        request.wfile.write(body)
                    return
                length = upstream.headers.get("Content-Length")
                kind = upstream.headers.get("Content-Type", "application/octet-stream")
                self._head(request, upstream.status, kind, length, upstream.headers)
                if request.command == "GET":
                    request.wfile.write(start)
                    shutil.copyfileobj(upstream, request.wfile, 1 << 16)
            except OSError:
                request.close_connection = True  # the player skipped ahead or was closed

    @staticmethod
    def _head(request, status, kind, length, extra=None):
        request.send_response(status)
        request.send_header("Content-Type", kind)
        for name in ("Content-Range", "Accept-Ranges"):
            if extra and extra.get(name):
                request.send_header(name, extra[name])
        if length is not None:
            request.send_header("Content-Length", str(length))
        else:
            request.send_header("Connection", "close")
        request.end_headers()

    @staticmethod
    def _fail(request, status):
        Relay._head(request, status, "text/plain", 0)

    def _playlist(self, key, base, text):
        """Point every address in an HLS playlist back at the relay."""
        master = "#EXT-X-STREAM-INF" in text
        fallback = ".m3u8" if master else ".m4s" if "#EXT-X-MAP" in text else ".ts"

        def local(url, ending=None):
            url = urljoin(base, url.strip())
            # Servers disguise segments as .jpg or .html, and ffmpeg refuses those names.
            suffix = Path(urlsplit(url).path).suffix.lower()
            return self.address(key, url, ending or (suffix if suffix in MEDIA else fallback))

        def tag(line):
            ending = ".key" if line.startswith(("#EXT-X-KEY", "#EXT-X-SESSION-KEY")) else ".m3u8" if master else None
            return re.sub(r'URI="([^"]+)"', lambda m: f'URI="{local(m[1], ending)}"', line)

        lines = (line.strip() for line in text.splitlines())
        return "\n".join(tag(x) if x.startswith("#") else local(x) if x else x for x in lines) + "\n"


def address(relay, args):
    """Turn the mpv options ani-cli passes to a player into one address Soia can open."""
    options = dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)
    video = next(a for a in args if not a.startswith("--"))
    title = options.get("force-media-title", "ani-cli")
    origin = options.get("http-header-fields", "").removeprefix("Origin:").strip()
    key = relay.add(options.get("referrer"), origin)
    quote = lambda s: f"%{len(s.encode())}%{s}"
    parts = [f"!global_tags,title={quote(title)}", "!no_clip", quote(relay.address(key, video, ""))]
    if options.get("audio-file"):
        parts += ["!new_stream", "!no_clip", quote(relay.address(key, options["audio-file"], ""))]
    if options.get("sub-file"):
        # Marked as default, because Soia leaves other subtitles off.
        parts += ["!new_stream", "!no_clip", "!track_meta,lang=en,title=English,flags=default"]
        parts.append(quote(relay.address(key, options["sub-file"], "")))
    return "edl://" + ";".join(parts)
