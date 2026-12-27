<p align="center"><img src="assets/icon.png" width="128" alt="Mewsik cat"></p>

<h1 align="center">mewsik</h1>
<p align="center"><code>// audio ripper — youtube · soundcloud · bandcamp · spotify</code></p>

A black & white, terminal-style music downloader for Windows. Paste links, pick **MP3 / FLAC / OGG**, hit download, and watch the dot-matrix equalizer fill while the cat bobs its head.

- **YouTube, YouTube Music, SoundCloud, Bandcamp** and most other sites [yt-dlp](https://github.com/yt-dlp/yt-dlp) supports
- **Spotify** tracks, albums and playlists via [spotDL](https://github.com/spotDL/spotify-downloader). Spotify doesn't serve audio files, so spotDL finds each song on YouTube Music and tags it with Spotify's title, artist, album and cover.
- Album art and tags embedded; one folder per album/playlist
- Updates itself

## Install
1. Go to **[Releases](../../releases/latest)** and download `Mewsik-x.y.z-setup.exe`.
2. Run it. It installs just for you, so no admin prompt.
3. Windows SmartScreen may say *"Windows protected your PC"* because the installer isn't code-signed. Click **More info → Run anyway**.

ffmpeg comes bundled, so there's nothing else to set up.

## Updates
Mewsik checks for a new version each time it opens. If there is one, an **`[ ↑ UPDATE TO vX ]`** button appears. Click it and Mewsik downloads the new installer, updates itself and reopens.

New versions also come out automatically: every day the repo checks whether yt-dlp or spotDL released a fix (YouTube changes often), and if so builds and publishes a new patch release.

## Settings
Saved in `%APPDATA%\Mewsik\settings.json`. Extra options you can set there:
- `"check_updates": false` turns off the update check.
- `"spotify_client_id"` / `"spotify_client_secret"`: if Spotify links stall or say *rate limited*, create a free app at developer.spotify.com and paste its ID and secret here.

## Releasing a new version
Pick one:
- `git tag v1.2.0 && git push origin v1.2.0`
- GitHub → **Actions → Build & release → Run workflow** and type a version

GitHub builds the app on Windows, tests it, wraps it in an installer, and publishes the release. Installed copies then see the update.

## Running from source
```bat
scripts\setup.bat   :: once
scripts\run.bat
```
Needs Python 3.10–3.13.

## Project layout
```
mewsik.py                        the app (UI, download engine, updater)
assets/                          icon + the original hand-drawn logo
installer/mewsik.iss             Inno Setup installer script
.github/workflows/release.yml    build exe → test → installer → GitHub release
.github/workflows/auto-rebuild.yml  daily: new yt-dlp/spotDL? → new patch release
scripts/                         run-from-source helpers
```

## Notes
- FLAC from these sites is a lossless *container* around lossy source audio. It won't sound better than the original stream, just bigger.
- Only download music you have the right to: your own uploads, free/CC-licensed tracks, Bandcamp purchases and so on.

## Credits
- Title lettering: **Unregistered Hype** by C. T. Allen ([FontStruct](https://fontstruct.com/fontstructions/show/1873156)), licensed [CC BY-SA 3.0](http://creativecommons.org/licenses/by-sa/3.0/). The dot-matrix wordmark in the app is drawn from it and shared under the same license.
- Cat logo: drawn by kurrigloop.
