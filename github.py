"""Finds the newest release of a GitHub repository and downloads one of its files, checked by SHA-256."""

import hashlib
import json
import ssl
import urllib.request

import certifi

# A packaged Python on macOS does not know where the system keeps its certificate authorities.
TLS = ssl.create_default_context(cafile=certifi.where())


def newest(repo, ending):
    """The newest release's tag, and its file whose name has this ending."""
    with urllib.request.urlopen(f"https://api.github.com/repos/{repo}/releases/latest", timeout=20, context=TLS) as answer:
        release = json.load(answer)
    asset = next((a for a in release["assets"] if a["name"].endswith(ending)), None)
    if not asset or not str(asset.get("digest")).startswith("sha256:"):
        raise RuntimeError(f"{repo} has no build for this computer")
    return release["tag_name"], asset


def save(asset, file, progress=lambda text: None, cancelled=lambda: False):
    digest, done = hashlib.sha256(), 0
    with urllib.request.urlopen(asset["browser_download_url"], timeout=30, context=TLS) as answer, file.open("wb") as out:
        while block := answer.read(1 << 18):
            if cancelled():
                raise RuntimeError("Cancelled")
            out.write(block)
            digest.update(block)
            done += len(block)
            progress(f"{done / asset['size']:.0%} of {asset['size'] / 1e6:.0f} MB")
    if "sha256:" + digest.hexdigest() != asset["digest"]:
        raise RuntimeError("The download was damaged. Try again")
