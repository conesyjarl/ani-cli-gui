# ani-cli-gui

A desktop app for [ani-cli](https://github.com/pystardust/ani-cli) on Windows and Apple Silicon Macs.
It runs the real ani-cli script behind a graphical interface, so history is shared with the command line version.
The app only takes over the slow part, asking the video servers, and asks them all at once.

- Popular and airing shows from MyAnimeList, with a banner that changes by itself
- A watchlist, and a tab with your MyAnimeList list
- Covers, scores and descriptions from AniList; episode names and pictures from ani.zip
- All seasons of a show in one menu
- Continue watching, episode ranges, downloads, quality and dub
- Plays in [Soia](https://github.com/FengZeng/soia), which the app downloads for you, or in mpv, VLC or IINA
- Updates itself from this repository's releases
- Liquid Glass on macOS 26 and newer, a frosted version of it before that

## Install

Download the program for your system from [Releases](https://github.com/conesyjarl/ani-cli-gui/releases/latest).

**Windows:** run `ani-cli-setup.exe`. It adds ani-cli to the Start menu and the desktop. It needs Git:

```powershell
winget install Git.Git
```

Downloads also need `winget install yt-dlp.yt-dlp`, which brings ffmpeg.

**macOS:** open `ani-cli.dmg` and drag ani-cli to Applications. Downloads also need `brew install ffmpeg yt-dlp`.

**Player:** press **Download** on the first page. The app fetches the newest Soia for your computer from its GitHub
releases, checks it against the published SHA-256 and keeps it in `~/.local/share/ani-cli-gui/soia`. A Soia you installed
yourself is used too. Without Soia, episodes open in mpv or VLC, or in IINA on a Mac; the settings let you choose one.

**Updates:** the app looks for a new release when it starts, downloads it, and installs it when you close the app or press
**Restart now**. This needs a public repository.

The programs are not signed. Windows may show "Windows protected your PC" (More info > Run anyway).
On macOS, allow the first start under System Settings > Privacy & Security.

## Use

- Click a show, then an episode. The arrow beside an episode downloads it; **Several…** takes a range.
- **+ My list** keeps a show on the app's own watchlist, stored in `~/.local/share/ani-cli-gui/watchlist.json`.
- To add your MyAnimeList, enter your username under **My list**. The list has to be public. The app only reads it:
  what you watch or keep here does not change it.
- Quality, dub, download folder, player and updates for Soia and the video search are behind the button at the top right.
- If Soia stays on "Loading", press **Replay**: its sound sometimes fails to start.
- When videos stop loading, update the video search first: the site changes often and ani-cli follows it.

## Develop

Python 3.12 or newer:

```sh
pip install -r requirements.txt
python ani_cli_gui.py
python test_ani_cli_gui.py
```

[build.yml](.github/workflows/build.yml) has the packaging commands. For a new version, change `VERSION` in `updater.py` and
publish both built files as a release with the tag `v` and that number. `icon.png` is `ui/logo.svg` at 1024 pixels.

GPL-3.0, like the bundled ani-cli. ani-cli streams from a third-party site that is not a licensed
distributor; read its [disclaimer](https://github.com/pystardust/ani-cli/blob/master/disclaimer.md).
Not affiliated with Soia, MyAnimeList, AniList or Stremio.
