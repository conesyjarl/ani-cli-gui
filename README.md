# ani-cli-gui

A desktop app for [ani-cli](https://github.com/pystardust/ani-cli) on Windows and Apple Silicon Macs.
It runs the real ani-cli script behind a graphical interface, so history is shared with the command line version.

- Popular, airing and top rated shows from MyAnimeList
- Covers, scores and descriptions from AniList; episode names and pictures from ani.zip
- Continue watching, episode ranges, downloads, quality and dub

## Install

Every push builds both programs; they are attached to the run under **Actions**.

**Windows:** run `ani-cli-setup.exe`. It adds ani-cli to the Start menu and the desktop. It needs Git and a video player:

```powershell
winget install Git.Git
winget install shinchiro.mpv
```

VLC also works, and is used when mpv is missing. Downloads also need `winget install yt-dlp.yt-dlp`, which brings ffmpeg.

**macOS:** open `ani-cli.dmg` and drag ani-cli to Applications. It needs a video player:

```sh
brew install --cask iina
```

mpv and VLC also work. Downloads also need `brew install ffmpeg yt-dlp`.

The programs are not signed. Windows may show "Windows protected your PC" (More info > Run anyway).
On macOS, allow the first start under System Settings > Privacy & Security.

## Use

- Click a show, then an episode. The arrow beside an episode downloads it; **Several…** takes a range.
- Quality, dub, download folder and **Update ani-cli** are behind the button at the top right.
- When videos stop loading, update ani-cli first: the site changes often and ani-cli follows it.

## Develop

Python 3.12 or newer:

```sh
pip install -r requirements.txt
python ani_cli_gui.py
python test_ani_cli_gui.py
```

[build.yml](.github/workflows/build.yml) has the packaging commands. `icon.png` is `ui/logo.svg` at 1024 pixels.

GPL-3.0, like the bundled ani-cli. ani-cli streams from a third-party site that is not a licensed
distributor; read its [disclaimer](https://github.com/pystardust/ani-cli/blob/master/disclaimer.md).
Not affiliated with MyAnimeList, AniList or Stremio.
