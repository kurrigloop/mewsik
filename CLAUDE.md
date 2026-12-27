# Mewsik — notes for Claude

Black & white, ASCII/dot-matrix music downloader for Windows. Owner: kurrigloop. Single-file app: `mewsik.py`.

## How it fits together
- **UI**: customtkinter, pure black/white palette, monospace font, `[ BUTTON ]` / `[x] toggle` style. `DotMatrix` canvas draws halftone dots (size + brightness = value).
  - Header: the mascot (`CAT_BITMAP`, from the owner's hand-drawn dizzy headphone cat in `assets/logo-drawing.png`) + lowercase "mewsik" wordmark (`WORDMARK`, 51x10 bitmap sampled from the font Unregistered Hype by C. T. Allen, CC BY-SA 3.0 — keep the credit in README/LICENSE). The cat is a 48x48 halftone bitmap (dot size follows line thickness).
  - Visualizer: equalizer bars fill left→right with progress; modes idle / busy / progress / done / fail. The cat bobs to a beat while downloading.
- **Engines**: yt-dlp in-process for everything except Spotify; spotDL for Spotify, run as a child of the same program (`mewsik.exe --run-spotdl <logfile> ...args`) whose output is tailed from a log file (windowed exes have no stdout).
- **Updater**: `Updater` checks `GITHUB_REPO` releases/latest on launch (frozen builds only), downloads `*-setup.exe`, runs it with `/VERYSILENT`; the installer relaunches the app.
- **Window**: custom ASCII title bar (`[ - ] [ □ ] [ x ]`) on a borderless window (`overrideredirect`); Windows taskbar entry restored via WS_EX_APPWINDOW, minimize briefly restores the frame, maximize uses the work area, ◢ corner resizes. Use `tk.Tk.wm_geometry` (CTk's `geometry` rescales). `"ascii_titlebar": false` in settings falls back to the native bar.
- **Album art**: real cover image (PIL → ImageTk) in a square left of the waveform; yt-dlp thumbnail per track, Spotify oEmbed then embedded cover from each saved file.
- **Folders**: `folder_template` (tokens {artist} {album} {year}, `/` = sub-folder); the path line in section 03 cycles `FOLDER_STYLES`, ✎ for custom. Album folder decided once per album from its first track; non-album playlists → playlist name. Optional `album_cover_file` tick writes a square `cover.jpg` (letterbox trimmed) into album folders only, from the first saved track's embedded art.
- **Settings**: `%APPDATA%\Mewsik\settings.json` (migrates from the old `%APPDATA%\MusicDownloader`).

## Build & release
- `.github/workflows/release.yml` (tag `v*`, manual, or called): PyInstaller onedir `--windowed` → adds `bin/` with LGPL ffmpeg/ffprobe + deno → `--self-test` + spotDL entry smoke test → Inno Setup (`installer/mewsik.iss`, per-user, no admin) → GitHub release. Release notes must contain `yt-dlp X` and `spotDL Y` (auto-rebuild compares them).
- `.github/workflows/auto-rebuild.yml`: daily; new yt-dlp/spotDL on PyPI → next patch release.
- `__version__` is stamped by CI from the tag; in source it stays `0.0.0-dev`.

## Dev
- `scripts\setup.bat` then `scripts\run.bat` (Python 3.10–3.13). From source, ffmpeg comes from `static-ffmpeg`.
- `python mewsik.py --self-test out.txt` checks imports/tools.
- Keep the black & white ASCII look; formats are MP3 (128–320) / FLAC / OGG only.
