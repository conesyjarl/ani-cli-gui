# ani-cli-gui

A window for [ani-cli](https://github.com/pystardust/ani-cli) on Windows and Apple Silicon Macs.
It runs the real ani-cli script and shows its menus, so history is shared with the command line version.

## Install what ani-cli needs

Windows:

```powershell
winget install Git.Git
winget install shinchiro.mpv
```

VLC also works, and is used when mpv is missing. Downloads also need `winget install yt-dlp.yt-dlp`, which brings ffmpeg.

macOS:

```sh
brew install --cask iina
```

mpv and VLC also work. Downloads also need `brew install ffmpeg yt-dlp`.

## Run

From source, with Python 3.12 or newer: `python ani_cli_gui.py`
(Homebrew's Python also needs `brew install python-tk`).

To build the app: `pip install pyinstaller`, then

```sh
pyinstaller --noconfirm --windowed --name ani-cli-gui --add-data ani-cli:. ani_cli_gui.py
```

The result is in `dist`. PyInstaller builds only for the system it runs on. Pushed to GitHub, the
`build` workflow makes both versions and attaches them to the run.

The apps are not signed. On macOS, allow the first start under System Settings > Privacy & Security.

## Use

- Search, then double-click a show and an episode. Shift-click selects a range of episodes.
- If only one show or episode matches, ani-cli picks it without asking.
- When videos stop loading, press **Update ani-cli**: the site changes often and ani-cli follows it.

Test: `python test_ani_cli_gui.py`

GPL-3.0, like the bundled ani-cli. ani-cli streams from a third-party site that is not a licensed
distributor; read its [disclaimer](https://github.com/pystardust/ani-cli/blob/master/disclaimer.md).
