"""
MEWSIK — a black & white music downloader with a dizzy headphone cat.

Paste links from YouTube, YouTube Music, SoundCloud, Bandcamp, Spotify (and
many more sites) and save the audio as MP3, FLAC or OGG.

- Spotify links are handled by spotDL (finds the matching audio and tags it
  with Spotify's metadata).
- Everything else is handled by yt-dlp.
"""

import io
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

__version__ = "0.0.0-dev"           # stamped by the release build

# GitHub "owner/repo" whose Releases the auto-updater watches.
GITHUB_REPO = "kurrigloop/mewsik"

APP_NAME = "mewsik"
TAGLINE = "// audio ripper — youtube · soundcloud · bandcamp · spotify"

FROZEN = getattr(sys, "frozen", False)                       # running from the installed .exe
APP_DIR = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
ASSETS = Path(getattr(sys, "_MEIPASS", APP_DIR)) / "assets"

CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / "Mewsik"
CONFIG_FILE = CONFIG_DIR / "settings.json"
OLD_CONFIG_FILE = Path(os.environ.get("APPDATA", Path.home())) / "MusicDownloader" / "settings.json"

FORMATS = ["MP3", "FLAC", "OGG"]
MP3_BITRATES = ["128", "192", "256", "320"]
YTDLP_CODEC = {"MP3": "mp3", "FLAC": "flac", "OGG": "vorbis"}

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
IS_WINDOWS = sys.platform == "win32"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0

# Palette — pure black & white with a few greys.
BG = "#000000"
FG = "#f2f2f2"
DIM = "#7a7a7a"
LINE = "#3a3a3a"
HOVER = "#1e1e1e"

# Bundled tools (ffmpeg, ffprobe, deno) live in <app>/bin in the installed app;
# when running from source, the venv's Scripts folder holds deno & co.
os.environ["PATH"] = os.pathsep.join(
    [str(APP_DIR / "bin"), str(Path(sys.executable).parent), os.environ.get("PATH", "")])

# Give the app its own taskbar identity on Windows so it shows our icon, not Python's.
if IS_WINDOWS:
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("mewsik.app")
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
DEFAULTS = {
    "format": "MP3",
    "bitrate": "320",
    "output_dir": str(Path.home() / "Music"),
    "embed_art": True,
    "playlist_folders": True,
    "album_cover_file": True,          # save cover.jpg into each album folder
    "folder_template": "{artist} - {album}",   # {artist} {album} {year}, "/" makes a sub-folder
    "check_updates": True,
    "ascii_titlebar": True,            # false = use the normal Windows title bar
    "spotify_client_id": "",
    "spotify_client_secret": "",
}


def load_settings():
    s = dict(DEFAULTS)
    for f in (CONFIG_FILE, OLD_CONFIG_FILE):           # carry over settings from the pre-Mewsik build
        try:
            s.update(json.loads(f.read_text(encoding="utf-8")))
            break
        except Exception:
            continue
    return s


def save_settings(s):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def is_spotify(url):
    return "open.spotify.com" in url or url.startswith("spotify:")


def ensure_ffmpeg(log):
    """Return the path to ffmpeg. The installer bundles it; from source we fetch
    a portable copy on first run."""
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        return shutil.which("ffmpeg")
    if FROZEN:
        raise RuntimeError("ffmpeg is missing — reinstall Mewsik")
    log("[~] setting up ffmpeg (first run only, can take a minute)")
    import static_ffmpeg

    static_ffmpeg.add_paths(weak=False)
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("couldn't set up ffmpeg — run scripts\\setup.bat again")
    return path


def spotdl_command(log_path, args):
    """spotDL runs as a child process of *this* program (works for both the
    .exe and source), writing its output to log_path."""
    me = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve())]
    return me + ["--run-spotdl", str(log_path)] + list(args)


def version_tuple(v):
    nums = re.findall(r"\d+", v.split("-")[0])
    return tuple(int(n) for n in nums[:3]) + (0,) * (3 - len(nums[:3]))


def human_speed(bps):
    if not bps:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if bps < 1024:
            return f"{bps:5.1f} {unit}/s"
        bps /= 1024
    return f"{bps:5.1f} TB/s"


# Album folder naming. Tokens: {artist} {album} {year} {playlist}
FOLDER_STYLES = [                  # clicking the folder line in the app cycles through these
    "{artist} - {album}",
    "{album} - {artist}",
    "{artist}/{album}",
    "{artist}/{year} - {album}",
    "{album} ({artist})",
    "{album}",
]
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def clean_part(text):
    """Make one folder name safe for Windows and tidy leftovers from empty tokens."""
    text = _BAD_CHARS.sub("", str(text))
    text = re.sub(r"(\s*-\s*){2,}", " - ", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" .-_")
    return text[:120]


def render_folder(template, **fields):
    """'{artist}/{year} - {album}' -> ['Artist', '1997 - Album'] (empty parts dropped)."""
    parts = []
    for raw in re.split(r"[\\/]", template or ""):
        txt = clean_part(re.sub(r"\{(\w+)\}", lambda m: str(fields.get(m.group(1)) or ""), raw))
        if txt:
            parts.append(txt)
    return parts


def is_album_url(url):
    u = url.lower()
    return ("olak5uy_" in u or "/browse/mpreb" in u or "/album/" in u
            or ("soundcloud.com/" in u and "/sets/" in u))


def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": f"Mewsik/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


AUDIO_EXTS = {".mp3", ".flac", ".ogg", ".opus", ".m4a"}


def embedded_cover(path):
    """Cover image bytes embedded in an audio file, or None."""
    try:
        from mutagen import File
        f = File(path)
        if f is None:
            return None
        tags = f.tags
        if tags is not None and hasattr(tags, "getall"):            # MP3 (ID3)
            pics = tags.getall("APIC")
            if pics:
                return pics[0].data
        if getattr(f, "pictures", None):                              # FLAC
            return f.pictures[0].data
        if tags is not None and "metadata_block_picture" in tags:    # OGG
            import base64
            from mutagen.flac import Picture
            return Picture(base64.b64decode(tags["metadata_block_picture"][0])).data
    except Exception:
        pass
    return None


def newest_audio_file(root, since):
    """Most recently written audio file under root (skips folders untouched since `since`)."""
    best, best_t = None, since
    stack = [Path(root)]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            try:
                st = e.stat()
            except OSError:
                continue
            if e.is_dir():
                if st.st_mtime >= since:
                    stack.append(Path(e.path))
            elif os.path.splitext(e.name)[1].lower() in AUDIO_EXTS and st.st_mtime >= best_t:
                best, best_t = e.path, st.st_mtime
    return best


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------- #
# Download engine (runs in a background thread)
# --------------------------------------------------------------------------- #
class Downloader:
    """Posts messages to the UI:
    ("log", text) · ("progress", fraction|None, status, meta) · ("done", summary, ok)
    """

    def __init__(self, urls, opts, post, stop_event):
        self.urls = urls
        self.opts = opts
        self.post = post
        self.stop = stop_event
        self.proc = None
        self.saved = 0
        self.failed = 0
        self._cur_track = None
        self._folder = None
        self._covered = set()                # album folders that already got cover.jpg

    def log(self, text):
        self.post("log", text)

    def progress(self, frac, status, meta=""):
        self.post("progress", frac, status, meta)

    def run(self):
        try:
            self.ffmpeg = ensure_ffmpeg(self.log)
            out = Path(self.opts["output_dir"])
            out.mkdir(parents=True, exist_ok=True)
            for i, url in enumerate(self.urls, 1):
                if self.stop.is_set():
                    raise Cancelled
                self.log(f"[>] link {i}/{len(self.urls)}  {url}")
                try:
                    if is_spotify(url):
                        self.spotify(url, out)
                    else:
                        self.ytdlp(url, out)
                except Cancelled:
                    raise
                except Exception as e:
                    self.failed += 1
                    self.log(f"[x] failed: {e}")
            ok = self.failed == 0
            self.post("done", f"done — {self.saved} saved, {self.failed} failed", ok)
        except Cancelled:
            self.post("done", f"stopped — {self.saved} saved", False)
        except Exception as e:
            self.post("done", f"error: {e}", False)

    # ---------------- now-playing info + cover art ---------------- #
    def track_started(self, key, title, artist, album, art_url=None, art_bytes=None):
        if key == self._cur_track:
            return
        self._cur_track = key
        self.post("track", {"title": title or "", "artist": artist or "", "album": album or ""})
        if art_bytes:
            self.post("art", art_bytes)
        elif art_url:
            def fetch():
                try:
                    self.post("art", http_get(art_url))
                except Exception:
                    pass
            threading.Thread(target=fetch, daemon=True).start()

    def folder_for(self, info, url, out):
        """Folder for an album/playlist, decided once from its first track."""
        if self._folder is None:
            if is_album_url(url):
                artists = info.get("artists") or []
                artist = (info.get("album_artist") or (artists[0] if artists else None)
                          or (info.get("artist") or "").split(",")[0].strip()
                          or info.get("playlist_uploader") or info.get("uploader") or "Unknown Artist")
                artist = re.sub(r"\s*-\s*Topic$", "", artist)
                album = (info.get("album") or re.sub(r"^Album\s*-\s*", "", info.get("playlist_title") or "")
                         or "Unknown Album")
                year = info.get("release_year") or (info.get("release_date") or info.get("upload_date") or "")[:4]
                parts = render_folder(self.opts["folder_template"], artist=artist, album=album, year=year,
                                      playlist=info.get("playlist_title"))
            else:
                parts = render_folder("{playlist}", playlist=info.get("playlist_title") or info.get("playlist_id"))
            self._folder = out.joinpath(*parts)
        return self._folder

    def album_cover(self, audio_path, fallback_url=None):
        """cover.jpg for an album folder, from the saved file's embedded art (or the thumbnail)."""
        folder = Path(audio_path).parent
        if not self.opts.get("album_cover_file") or folder in self._covered:
            return
        self._covered.add(folder)
        data = embedded_cover(audio_path)
        if not data and fallback_url:
            try:
                data = http_get(fallback_url)
            except Exception:
                data = None
        if save_album_cover(folder, data):
            self.log(f"[+] saved  {folder.name}{os.sep}cover.jpg")

    def cancel(self):
        self.stop.set()
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except Exception:
                pass

    # ---------------- yt-dlp: YouTube, SoundCloud, Bandcamp, ... ---------------- #
    def ytdlp(self, url, out):
        import yt_dlp
        from yt_dlp.utils import DownloadCancelled

        from yt_dlp.postprocessor.common import PostProcessor

        fmt = self.opts["format"]
        name = "%(artist&{} - |)s%(title)s.%(ext)s"
        template = str(out / name)
        self._folder = None
        dl = self

        class TrackPP(PostProcessor):
            """Runs before each track: picks its folder and shows its info + cover."""

            def run(self, info):
                if dl.stop.is_set():
                    raise DownloadCancelled()
                folder = out
                if dl.opts["playlist_folders"] and (info.get("playlist_id") or info.get("playlist_index")):
                    folder = dl.folder_for(info, url, out)
                self._downloader.params["outtmpl"]["default"] = str(folder / name)
                artists = info.get("artists") or []
                dl.track_started(
                    info.get("id"), info.get("track") or info.get("title"),
                    (artists[0] if artists else None) or info.get("artist") or
                    re.sub(r"\s*-\s*Topic$", "", info.get("uploader") or ""),
                    info.get("album") or info.get("playlist_title"), art_url=info.get("thumbnail"))
                return [], info

        pps = []
        if self.opts["embed_art"]:
            pps.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
        pps.append({
            "key": "FFmpegExtractAudio",
            "preferredcodec": YTDLP_CODEC[fmt],
            "preferredquality": self.opts["bitrate"] if fmt == "MP3" else "0",
        })
        pps.append({"key": "FFmpegMetadata", "add_metadata": True})
        if self.opts["embed_art"]:
            pps.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})

        ui = self

        class Logger:
            def debug(self, msg):
                if msg.startswith("[download] Downloading playlist"):
                    ui.log("[~] " + msg.replace("[download] ", "").lower())

            def info(self, msg):
                pass

            def warning(self, msg):
                if "nsig" in msg or "SABR" in msg:
                    return
                ui.log(f"[!] {msg}")

            def error(self, msg):
                ui.log(f"[x] {msg.replace('ERROR: ', '')}")

        def overall(info, frac):
            idx, total = info.get("playlist_index"), info.get("n_entries")
            if idx and total and frac is not None:
                return ((idx - 1) + frac) / total, f"{idx}/{total}"
            return frac, ""

        def hook(d):
            if self.stop.is_set():
                raise DownloadCancelled()
            info = d.get("info_dict") or {}
            title = info.get("title", "")
            if d["status"] == "downloading":
                size = d.get("total_bytes") or d.get("total_bytes_estimate")
                frac = d.get("downloaded_bytes", 0) / size if size else None
                frac, count = overall(info, frac)
                meta = "  ".join(x for x in (count, human_speed(d.get("speed"))) if x)
                self.progress(frac, f"downloading  {title}", meta)
            elif d["status"] == "finished":
                frac, count = overall(info, 1.0)
                self.progress(frac, f"converting  {title}", count)

        def pp_hook(d):
            if self.stop.is_set():
                raise DownloadCancelled()
            if d["status"] == "finished" and d.get("postprocessor") == "MoveFiles":
                self.saved += 1
                info = d.get("info_dict") or {}
                path = info.get("filepath", "")
                self.log(f"[+] saved  {Path(path).name if path else '(file)'}")
                if path and self._folder is not None and is_album_url(url) and self.opts["playlist_folders"]:
                    self.album_cover(path, info.get("thumbnail"))

        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": {"default": template},
            "writethumbnail": self.opts["embed_art"],
            "postprocessors": pps,
            "ffmpeg_location": self.ffmpeg,
            "ignoreerrors": True,
            "noplaylist": False,
            "quiet": True,
            "no_warnings": False,
            "noprogress": True,
            "logger": Logger(),
            "progress_hooks": [hook],
            "postprocessor_hooks": [pp_hook],
            "windowsfilenames": True,
            "overwrites": False,
            "retries": 5,
            "fragment_retries": 5,
        }
        self.progress(None, "looking up link")
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.add_post_processor(TrackPP(), when="pre_process")
                code = ydl.download([url])
        except DownloadCancelled:
            raise Cancelled
        if code:
            self.failed += 1

    # ---------------- spotDL: Spotify tracks / albums / playlists ---------------- #
    def spotify(self, url, out):
        fmt = self.opts["format"].lower()
        name = "{artists} - {title}.{output-ext}"
        folder = []
        if self.opts["playlist_folders"]:
            if re.search(r"(/|:)(album|artist)(/|:)", url):
                spot = {"artist": "{album-artist}", "album": "{album}", "year": "{year}", "playlist": "{list-name}"}
                for raw in re.split(r"[\\/]", self.opts["folder_template"]):
                    literal = re.split(r"(\{\w+\})", raw)
                    part = "".join(spot.get(x[1:-1], "") if x.startswith("{") else _BAD_CHARS.sub("", x)
                                   for x in literal)
                    if part.strip(" .-_"):
                        folder.append(part.strip())
            elif re.search(r"(/|:)playlist(/|:)", url):
                folder = ["{list-name}"]
        template = str(out.joinpath(*folder, name))
        self._sp_out, self._sp_t0 = out, time.time() - 2
        self._sp_album = bool(folder) and bool(re.search(r"(/|:)(album|artist)(/|:)", url))

        def first_cover():
            # the album / playlist cover right away, from Spotify's public oEmbed (no login)
            try:
                o = json.loads(http_get("https://open.spotify.com/oembed?url=" + urllib.parse.quote(url, safe="")))
                self.track_started("spotify:" + url, o.get("title"), "", "", art_url=o.get("thumbnail_url"))
            except Exception:
                pass
        threading.Thread(target=first_cover, daemon=True).start()

        args = [
            "download", url,
            "--format", fmt,
            "--output", template,
            "--ffmpeg", self.ffmpeg,
            "--simple-tui",
            "--overwrite", "skip",
        ]
        if fmt == "mp3":
            args += ["--bitrate", f"{self.opts['bitrate']}k"]
        if self.opts.get("spotify_client_id") and self.opts.get("spotify_client_secret"):
            args += ["--client-id", self.opts["spotify_client_id"],
                     "--client-secret", self.opts["spotify_client_secret"]]

        fd, log_path = tempfile.mkstemp(prefix="mewsik-spotdl-", suffix=".log")
        os.close(fd)
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", NO_COLOR="1", TERM="dumb")
        self.progress(None, "asking spotify for the tracklist")
        try:
            self.proc = subprocess.Popen(
                spotdl_command(log_path, args), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env=env, creationflags=NO_WINDOW,
            )
            self._follow_spotdl(log_path)
        finally:
            try:
                os.remove(log_path)
            except OSError:
                pass
        if self.stop.is_set():
            raise Cancelled
        if self.proc.returncode not in (0, None):
            raise RuntimeError(f"spotDL exited with code {self.proc.returncode}")

    def _follow_spotdl(self, log_path):
        """Tail spotDL's log file while it runs and turn its lines into progress."""
        total, done = 0, 0
        with open(log_path, encoding="utf-8", errors="replace") as f:
            buf = ""
            while True:
                chunk = f.read()
                if chunk:
                    buf += chunk
                elif self.proc.poll() is not None:
                    chunk = f.read()
                    if not chunk:
                        break
                    buf += chunk
                else:
                    if self.stop.is_set():
                        self.cancel()
                        raise Cancelled
                    time.sleep(0.15)
                    continue
                *lines, buf = re.split(r"[\r\n]", buf)
                for raw in lines:
                    line = ANSI_RE.sub("", raw).strip()
                    if not line:
                        continue
                    total, done = self._spotdl_line(line, total, done)
            if buf.strip():
                self._spotdl_line(ANSI_RE.sub("", buf).strip(), total, done)

    def _spotdl_line(self, line, total, done):
        m = re.search(r"Found (\d+) songs?", line)
        if m:
            total = int(m.group(1))
            self.log(f"[~] {line.lower()}")
            self.progress(0.0 if total else None, "matching songs", f"0/{total}")
        elif line.startswith("Downloaded "):
            done += 1
            self.saved += 1
            song = line[len("Downloaded "):].split(": http")[0].strip('"')
            self.log(f"[+] saved  {song}")

            def cover_from_file(song=song):
                path = newest_audio_file(self._sp_out, self._sp_t0)
                artist, _, title = song.partition(" - ")
                self.track_started(path or song, title or song, artist if title else "", "",
                                   art_bytes=embedded_cover(path) if path else None)
                if path and self._sp_album:
                    self.album_cover(path)
            threading.Thread(target=cover_from_file, daemon=True).start()
            frac = done / total if total else None
            self.progress(frac, f"downloaded  {song}", f"{done}/{total}" if total else "")
        elif "Skipping" in line and "exist" in line.lower():
            done += 1
            self.log(f"[=] {line}")
        elif "LookupError" in line or "AudioProviderError" in line:
            done += 1
            self.failed += 1
            self.log(f"[x] {line}")
        elif "error" in line.lower():
            self.log(f"[!] {line}")
        return total, done



# --------------------------------------------------------------------------- #
# Auto-updater (GitHub Releases)
# --------------------------------------------------------------------------- #
class Updater:
    API = "https://api.github.com/repos/{repo}/releases/latest"

    @staticmethod
    def check():
        """Return {"version", "url", "size"} if a newer installer is out, else None."""
        if "OWNER/" in GITHUB_REPO:
            return None
        req = urllib.request.Request(
            Updater.API.format(repo=GITHUB_REPO),
            headers={"Accept": "application/vnd.github+json", "User-Agent": f"Mewsik/{__version__}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        latest = data.get("tag_name", "").lstrip("v")
        if not latest or version_tuple(latest) <= version_tuple(__version__):
            return None
        for asset in data.get("assets", []):
            if asset["name"].lower().endswith("-setup.exe"):
                return {"version": latest, "url": asset["browser_download_url"], "size": asset.get("size", 0)}
        return None

    @staticmethod
    def download(info, on_progress):
        """Download the installer to a temp folder; returns its path."""
        dest = Path(tempfile.gettempdir()) / f"Mewsik-{info['version']}-setup.exe"
        req = urllib.request.Request(info["url"], headers={"User-Agent": f"Mewsik/{__version__}"})
        with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or info.get("size") or 0)
            got = 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                on_progress(got / total if total else None, got)
        if total and dest.stat().st_size != total:
            raise RuntimeError("download was incomplete")
        return dest

    @staticmethod
    def install(installer):
        """Run the installer silently. It closes Mewsik, updates, and reopens it."""
        subprocess.Popen(
            [str(installer), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
            close_fds=True)


# --------------------------------------------------------------------------- #
# Dot matrix canvas
# --------------------------------------------------------------------------- #
LEVELS = 12


def square_cover(data, size=None):
    """Decode cover-art bytes into a square RGB image (letterbox bars trimmed).
    size=None keeps the full resolution."""
    from PIL import Image, ImageOps

    im = Image.open(io.BytesIO(data))
    im.load()
    im = ImageOps.exif_transpose(im).convert("RGB")
    box = im.convert("L").point(lambda v: 255 if v > 16 else 0).getbbox()
    if box and box[2] - box[0] > im.width * 0.3 and box[3] - box[1] > im.height * 0.3:
        im = im.crop(box)
    side = size or min(im.size)
    return ImageOps.fit(im, (side, side), Image.LANCZOS)


def load_cover(data, size):
    return square_cover(data, size)


_cover_lock = threading.Lock()


def save_album_cover(folder, data):
    """Write cover.jpg into an album folder (once). Returns True if written."""
    dest = Path(folder) / "cover.jpg"
    with _cover_lock:
        if not data or dest.exists():
            return False
        try:
            square_cover(data).save(dest, "JPEG", quality=92)
            return True
        except Exception:
            return False


DOT_PITCH = 4          # px per dot — the same everywhere (cat, title, visualizer)


def _gray(level):
    return 35 if level == 0 else int(40 + (255 - 40) * (level / LEVELS) ** 0.9)


def make_sprites(pitch, min_dot):
    """One pitch x pitch RGB tile per brightness level: an anti-aliased round dot
    whose size and brightness grow with the level. Returned as rows of bytes."""
    ss = 8                                         # supersampling for smooth edges
    sprites = []
    for level in range(LEVELS + 1):
        if level == 0:
            rad = pitch * 0.14                     # faint grid dot when "off"
        else:
            rad = pitch * 0.48 * (min_dot + (1 - min_dot) * level / LEVELS)
        g = _gray(level)
        c = pitch / 2
        rows = []
        for y in range(pitch):
            row = bytearray()
            for x in range(pitch):
                hit = 0
                for sy in range(ss):
                    for sx in range(ss):
                        dx = x + (sx + 0.5) / ss - c
                        dy = y + (sy + 0.5) / ss - c
                        hit += dx * dx + dy * dy <= rad * rad
                v = int(g * hit / (ss * ss))
                row += bytes((v, v, v))
            rows.append(bytes(row))
        sprites.append(rows)
    return sprites


class DotMatrix(tk.Canvas):
    """A grid of round dots, drawn as one image per frame (fast even with
    thousands of dots). `rows` is fixed; columns are fixed too if `cols` is
    given, otherwise they fill the width. Each dot takes a 0..1 value: size and
    brightness grow with it (halftone)."""

    def __init__(self, master, rows, cols=None, min_dot=0.2, pitch=DOT_PITCH, **kw):
        if cols:
            kw.setdefault("width", cols * pitch)
        super().__init__(master, bg=BG, highlightthickness=0, height=rows * pitch, **kw)
        self.rows, self.fixed_cols, self.pitch = rows, cols, pitch
        self.cols = cols or 0
        self.sprites = make_sprites(pitch, min_dot)
        self.header = b""
        self.last = None
        self.img = tk.PhotoImage(width=1, height=1)
        self.item = self.create_image(0, 0, anchor="nw", image=self.img)
        if not cols:
            self.bind("<Configure>", self._layout)

    def _layout(self, _=None):
        cols = max(0, self.winfo_width() // self.pitch)
        if cols != self.cols:
            self.cols, self.last = cols, None

    def paint(self, values):
        """values: flat list, row-major, len == rows*cols."""
        cols, p = self.cols, self.pitch
        if not cols or len(values) != self.rows * cols:
            return
        q = [int((0.0 if v < 0 else 1.0 if v > 1 else v) * LEVELS + 0.5) for v in values]
        if q == self.last:
            return
        self.last = q
        sp = self.sprites
        out = [b"P6 %d %d 255\n" % (cols * p, self.rows * p)]
        for r in range(self.rows):
            row = q[r * cols:(r + 1) * cols]
            for y in range(p):
                out.append(b"".join([sp[lv][y] for lv in row]))
        self.img.configure(data=b"".join(out), format="ppm", width=cols * p, height=self.rows * p)


# Wordmark "mewsik" in the font "Unregistered Hype" by C. T. Allen
# (fontstruct.com/fontstructions/show/1873156), CC BY-SA 3.0 — this bitmap is shared under the same license.
WORDMARK = [
    "000000000000000000000000000000000000000001100110000",
    "000000000000000000000000000000000000000001100110000",
    "000000000000000000000000000000000000000000000110000",
    "111111111000011110001100110011000011100001100110011",
    "110011001100110011001100110011000110011001100110110",
    "110011001100111111001100110011000110000001100111100",
    "110011001100110000001100110011000011100001100111000",
    "110011001100110000001100110011000000011001100111100",
    "110011001100110011001100110011000110011001100110110",
    "110011001100011110001111111110000011100001100110011",
]


# The mascot: a dizzy headphone cat, from the hand-drawn logo (0-9 = ink density).
CAT_BITMAP = [
    "000000000000000000000000000000000000000000000000",
    "000000000000006000000000000000000000000000000000",
    "000000000000099100000000000000000000000000000000",
    "000000000000499500000000000000000000000000000000",
    "000000000001999900000000000000003900000000000000",
    "000000000009949900000000000000009980000000000000",
    "000000000059909900000000000000009995000000000000",
    "000000000199109930000000000000019999200000000000",
    "000000000998005970000000000000079819900000000000",
    "000000002990002990000000000000099305990000000000",
    "000000009960000990000000000000099000995000000000",
    "000000049900000990000000000000399000099100000000",
    "000000079700000990001454210000898000049900000000",
    "000000099000000992699999999970994000009950000000",
    "000000398000000795750000000590990000002991000000",
    "000000991000000598049999999810990000000996000000",
    "000003990000000399098300015943990000000199000000",
    "000009920000000099000000000007980000000099200000",
    "000019900000000094000000000003950000000019900000",
    "000099600000000000037999999993000000000009930000",
    "000099000000000019999999999999971000000002990000",
    "000399000000000699993000000016999500000000992000",
    "000997000000009996000000000000059990000000698000",
    "000499200000099910000000000000001999000000899000",
    "000049910000999000000000000000000198900003991000",
    "000003990009990000000000000000000049870019910000",
    "000000292029921000000000000001330009991089200000",
    "000000001099390000000000000499999902949000000000",
    "000005998199740000000810006992004990989069800000",
    "000099992794908900019910049600000098596429991000",
    "000999100992900990299000099002997019191700699000",
    "003990000996900099980000096009739402094000079500",
    "009910000999700029900000098009109800098000009900",
    "019900000999600199990000099100019400099000006920",
    "049500000999700990099000009953699000099000001950",
    "069300000897909900019900000899960000099000001930",
    "059500000492909100001700000000007900099000005930",
    "029900000094920000000000000000019800096000009900",
    "009920000099390000000000000000089600592000069900",
    "004991000039669000000000001333299200990000899100",
    "000699941229933810000000049999999005971999991000",
    "000049999950992000004998893006929019901786100000",
    "000000121000299400000258930000989199200000000000",
    "000000000000029980000000000000997993000000000000",
    "000000000000001999710000000000399920000000000000",
    "000000000000000069999953223599999100000000000000",
    "000000000000000000489999999997130000000000000000",
    "000000000000000000000000000000000000000000000000",
]


# --------------------------------------------------------------------------- #
# ASCII-styled widgets
# --------------------------------------------------------------------------- #
def pick_mono():
    families = set(tkfont.families())
    for f in ("JetBrains Mono", "Cascadia Mono", "Cascadia Code", "Consolas", "Lucida Console", "Courier New"):
        if f in families:
            return f
    return "Courier"


class AsciiButton(ctk.CTkButton):
    """Flat button that reads like `[ LABEL ]`. primary=True draws it inverted."""

    def __init__(self, master, label, primary=False, **kw):
        self.label = label
        self.primary = primary
        super().__init__(
            master, text=f"[ {label} ]", corner_radius=0, border_width=1,
            border_color=FG if primary else LINE,
            fg_color=FG if primary else BG, hover_color="#cfcfcf" if primary else HOVER,
            text_color=BG if primary else FG, text_color_disabled=DIM, **kw)


class AsciiToggle(ctk.CTkButton):
    """[x] LABEL / [ ] LABEL"""

    def __init__(self, master, label, value, **kw):
        self.label, self.value = label, value
        super().__init__(master, text="", corner_radius=0, border_width=0, fg_color=BG,
                         hover_color=HOVER, text_color=FG, anchor="w", command=self.flip, **kw)
        self._render()

    def flip(self):
        self.value = not self.value
        self._render()

    def _render(self):
        self.configure(text=f"[{'x' if self.value else ' '}] {self.label}",
                       text_color=FG if self.value else DIM)


class AsciiChoice(ctk.CTkFrame):
    """Row of options; the selected one is inverted (white block, black text)."""

    def __init__(self, master, options, value, font, command=None):
        super().__init__(master, fg_color=BG, corner_radius=0)
        self.value, self.command, self.buttons = value, command, {}
        for opt in options:
            b = ctk.CTkButton(self, text=f" {opt} ", width=10, corner_radius=0, border_width=1,
                              border_color=LINE, font=font, command=lambda o=opt: self.set(o, True))
            b.pack(side="left", padx=(0, 4))
            self.buttons[opt] = b
        self.enabled = True
        self._render()

    def set(self, value, user=False):
        if not self.enabled:
            return
        self.value = value
        self._render()
        if user and self.command:
            self.command(value)

    def set_enabled(self, on):
        self.enabled = on
        self._render()

    def _render(self):
        for opt, b in self.buttons.items():
            sel = opt == self.value
            if not self.enabled:
                b.configure(fg_color=BG, text_color="#444444", hover_color=BG, border_color="#222222")
            elif sel:
                b.configure(fg_color=FG, text_color=BG, hover_color=FG, border_color=FG)
            else:
                b.configure(fg_color=BG, text_color=FG, hover_color=HOVER, border_color=LINE)


# --------------------------------------------------------------------------- #
# Window
# --------------------------------------------------------------------------- #
class App(ctk.CTk):
    VIS_ROWS = 38

    def __init__(self):
        super().__init__(fg_color=BG)
        ctk.set_appearance_mode("dark")
        self.title(f"{APP_NAME.lower()}  {__version__}")
        self.geometry("900x1030")
        self.minsize(760, 900)

        mono = pick_mono()
        self.f_body = ctk.CTkFont(family=mono, size=13)
        self.f_small = ctk.CTkFont(family=mono, size=11)
        self.f_big = ctk.CTkFont(family=mono, size=15, weight="bold")

        self.settings = load_settings()
        self.msgs = queue.Queue()
        self.engine = None

        # visualizer state
        self.t0 = time.time()
        self.vis_mode = "idle"          # idle | busy | progress | done | fail
        self.vis_target = 0.0
        self.vis_shown = 0.0
        self.vis_event_t = 0.0
        self.frame = 0
        self.status_text = "ready"
        self.cover_photo = None           # current song's cover (Tk image)
        self.track = {}

        self._build()
        self.after(300, self._set_icon)
        if self.settings.get("ascii_titlebar", True):
            self.after(350, self._go_borderless)
        if FROZEN and self.settings.get("check_updates", True):
            threading.Thread(target=self._check_updates, daemon=True).start()   # customtkinter sets its own icon at ~200ms
        self.after(40, self._tick)
        self.after(100, self._poll)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- layout ---------- #
    def _section(self, row, title, weight=0):
        box = ctk.CTkFrame(self, fg_color=BG, corner_radius=0, border_width=1, border_color=LINE)
        box.grid(row=row, column=0, sticky="nsew", padx=20, pady=(12, 0))
        self.grid_rowconfigure(row, weight=weight, minsize=150 if weight else 0)
        ctk.CTkLabel(box, text=f"┌─ {title} ", font=self.f_small, text_color=DIM, anchor="w").pack(
            anchor="w", padx=8, pady=(4, 0))
        return box

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        if self.settings.get("ascii_titlebar", True):
            self._build_titlebar()

        # header: dot-matrix logo
        head = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        head.grid(row=1, column=0, sticky="ew", padx=20, pady=(14, 0))
        self.cat_rows = len(CAT_BITMAP) + 2               # +2 rows of headroom for bobbing
        self.cat = DotMatrix(head, rows=self.cat_rows, cols=len(CAT_BITMAP[0]), min_dot=0.0)
        self.cat.pack(side="left")
        # crisp it up: strong ink -> full dot, faint edges -> half dot, the rest off
        self.cat_bits = [[min(1.0, int(ch) / 9 * 1.3) if int(ch) >= 2 else 0.0 for ch in row]
                         for row in CAT_BITMAP]
        right = ctk.CTkFrame(head, fg_color=BG, corner_radius=0)
        right.pack(side="left", fill="x", expand=True, padx=(16, 0))
        self.logo_bits = [[int(ch) for ch in row] for row in WORDMARK]
        self.logo = DotMatrix(right, rows=len(WORDMARK) * 2 + 4, min_dot=0.2)   # each font block = 2x2 dots
        self.logo.pack(fill="x")
        ctk.CTkLabel(right, text=f"{TAGLINE}   v{__version__}", font=self.f_small, text_color=DIM,
                     anchor="w").pack(anchor="w", pady=(2, 0))

        # 01 links
        box = self._section(2, "01 · LINKS  (one per line — songs, albums, playlists)", weight=2)
        bar = ctk.CTkFrame(box, fg_color=BG)
        bar.pack(fill="x", padx=10)
        AsciiButton(bar, "PASTE", font=self.f_small, width=80, command=self._paste).pack(side="left")
        AsciiButton(bar, "CLEAR", font=self.f_small, width=80,
                    command=lambda: self.links.delete("1.0", "end")).pack(side="left", padx=6)
        self.links = ctk.CTkTextbox(box, height=90, wrap="none", corner_radius=0, border_width=0,
                                    fg_color="#080808", text_color=FG, font=self.f_body)
        self.links.pack(fill="both", expand=True, padx=10, pady=10)

        # 02 options
        box = self._section(3, "02 · FORMAT")
        row = ctk.CTkFrame(box, fg_color=BG)
        row.pack(fill="x", padx=10, pady=(2, 4))
        ctk.CTkLabel(row, text="type  ", font=self.f_body, text_color=DIM).pack(side="left")
        self.fmt = AsciiChoice(row, FORMATS, self.settings["format"], self.f_body, command=self._on_format)
        self.fmt.pack(side="left")
        ctk.CTkLabel(row, text="    kbps  ", font=self.f_body, text_color=DIM).pack(side="left")
        self.rate = AsciiChoice(row, MP3_BITRATES, self.settings["bitrate"], self.f_body)
        self.rate.pack(side="left")
        row2 = ctk.CTkFrame(box, fg_color=BG)
        row2.pack(fill="x", padx=4, pady=(0, 8))
        self.art = AsciiToggle(row2, "embed album art", self.settings["embed_art"], font=self.f_body)
        self.art.pack(side="left")
        self.folders = AsciiToggle(row2, "folder per album/playlist", self.settings["playlist_folders"],
                                   font=self.f_body)
        self.folders.pack(side="left", padx=12)
        self.cover_file = AsciiToggle(row2, "cover.jpg in album folders", self.settings["album_cover_file"],
                                      font=self.f_body)
        self.cover_file.pack(side="left")
        self._on_format(self.settings["format"])

        # 03 output
        box = self._section(4, "03 · SAVE TO")
        row = ctk.CTkFrame(box, fg_color=BG)
        row.pack(fill="x", padx=10, pady=(2, 10))
        ctk.CTkLabel(row, text=">", font=self.f_body, text_color=DIM).pack(side="left", padx=(0, 6))
        self.out_var = ctk.StringVar(value=self.settings["output_dir"])
        ctk.CTkEntry(row, textvariable=self.out_var, corner_radius=0, border_width=0, fg_color="#080808",
                     text_color=FG, font=self.f_body).pack(side="left", fill="x", expand=True)
        AsciiButton(row, "BROWSE", font=self.f_small, width=90, command=self._browse).pack(side="left", padx=6)
        AsciiButton(row, "OPEN", font=self.f_small, width=70, command=self._open_folder).pack(side="left")
        # album folders: one line showing the real path. Click / scroll it to switch style, ✎ to type your own.
        row = ctk.CTkFrame(box, fg_color=BG)
        row.pack(fill="x", padx=10, pady=(0, 2))
        ctk.CTkLabel(row, text="album folder", font=self.f_small, text_color=DIM).pack(side="left")
        self.folder_tmpl = self.settings["folder_template"]
        self.folder_btn = ctk.CTkButton(row, text="", anchor="w", corner_radius=0, border_width=0, fg_color=BG,
                                        hover_color=HOVER, text_color=FG, font=self.f_small,
                                        command=lambda: self._cycle_folder(1))
        self.folder_btn.pack(side="left", fill="x", expand=True, padx=(8, 4))
        self.folder_btn.bind("<MouseWheel>", lambda e: self._cycle_folder(-1 if e.delta > 0 else 1))
        self.folder_btn.bind("<Button-4>", lambda e: self._cycle_folder(-1))
        self.folder_btn.bind("<Button-5>", lambda e: self._cycle_folder(1))
        self.folder_edit_btn = AsciiButton(row, "✎", font=self.f_small, width=36, command=self._edit_folder)
        self.folder_edit_btn.pack(side="left")
        self.folder_entry = ctk.CTkEntry(row, corner_radius=0, border_width=1, border_color=FG, fg_color="#080808",
                                         text_color=FG, font=self.f_small)
        self.folder_entry.bind("<Return>", lambda e: self._edit_folder_done(True))
        self.folder_entry.bind("<Escape>", lambda e: self._edit_folder_done(False))
        self.folder_hint = ctk.CTkLabel(box, text="", font=self.f_small, text_color=DIM, anchor="w")
        self.folder_hint.pack(fill="x", padx=12, pady=(0, 8))
        self.out_var.trace_add("write", lambda *_: self._update_folder_example())
        self._update_folder_example()

        # actions
        act = ctk.CTkFrame(self, fg_color=BG)
        act.grid(row=5, column=0, sticky="ew", padx=20, pady=(14, 0))
        self.dl_btn = AsciiButton(act, "▶ DOWNLOAD", primary=True, font=self.f_big, height=40, width=190,
                                  command=self._start)
        self.dl_btn.pack(side="left")
        self.stop_btn = AsciiButton(act, "■ STOP", font=self.f_big, height=40, width=110,
                                    state="disabled", command=self._stop)
        self.stop_btn.pack(side="left", padx=10)
        self.pct = ctk.CTkLabel(act, text="000%", font=ctk.CTkFont(family=self.f_big.cget("family"),
                                size=28, weight="bold"), text_color=DIM)
        self.pct.pack(side="right")
        self.update_btn = AsciiButton(act, "UPDATE", font=self.f_small, height=40, command=self._do_update)
        self.update_info = None

        # visualizer
        vis_box = ctk.CTkFrame(self, fg_color=BG, corner_radius=0, border_width=1, border_color=LINE)
        vis_box.grid(row=6, column=0, sticky="ew", padx=20, pady=(12, 0))
        vis_row = tk.Frame(vis_box, bg=BG)
        vis_row.pack(fill="x", padx=8, pady=8)
        side = self.VIS_ROWS * DOT_PITCH
        card = tk.Frame(vis_row, bg=BG, width=side, height=side)
        card.pack(side="left", padx=(0, 10))
        card.pack_propagate(False)
        self.cover_cv = DotMatrix(card, rows=self.VIS_ROWS, cols=self.VIS_ROWS, min_dot=0.0)   # placeholder cat
        self.cover_cv.place(x=0, y=0)
        self.cover_lbl = tk.Label(card, bg=BG, bd=0, highlightthickness=0)
        self.vis = DotMatrix(vis_row, rows=self.VIS_ROWS)
        self.vis.pack(side="left", fill="x", expand=True)
        self.track_lbl = ctk.CTkLabel(vis_box, text="", font=self.f_body, text_color=FG, anchor="w")
        self.track_lbl.pack(fill="x", padx=10)
        status_row = ctk.CTkFrame(vis_box, fg_color=BG)
        status_row.pack(fill="x", padx=10, pady=(0, 6))
        self.status = ctk.CTkLabel(status_row, text="", font=self.f_body, text_color=FG, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.meta = ctk.CTkLabel(status_row, text="", font=self.f_body, text_color=DIM, anchor="e")
        self.meta.pack(side="right")

        # log
        self.grid_rowconfigure(7, weight=1)
        self.log_box = ctk.CTkTextbox(self, wrap="word", state="disabled", corner_radius=0, border_width=1,
                                      border_color=LINE, fg_color=BG, text_color="#bdbdbd",
                                      font=self.f_small)
        self.log_box.grid(row=7, column=0, sticky="nsew", padx=20, pady=(12, 18))
        self._append_log(f"{APP_NAME.lower()} ready. paste links above and hit download.")

    # ---------- ASCII title bar ---------- #
    def _build_titlebar(self):
        bar = tk.Frame(self, bg=BG, height=34)
        bar.grid(row=0, column=0, sticky="ew")
        tk.Frame(bar, bg=LINE, height=1).pack(side="bottom", fill="x")
        title = tk.Label(bar, text=f"  mewsik  ", bg=BG, fg=FG, font=self.f_small)
        title.pack(side="left", pady=6)
        ver = tk.Label(bar, text=f"v{__version__}", bg=BG, fg=DIM, font=self.f_small)
        ver.pack(side="left")
        self.max_btn_lbl = None
        for text, cmd in (("[ x ]", self._on_close), ("[ □ ]", self._toggle_max), ("[ - ]", self._minimize)):
            b = tk.Label(bar, text=text, bg=BG, fg=FG, font=self.f_small, padx=6, cursor="hand2")
            b.pack(side="right", padx=(0, 2 if text != "[ x ]" else 8))
            b.bind("<Enter>", lambda e, w=b: w.configure(bg=FG, fg=BG))
            b.bind("<Leave>", lambda e, w=b: w.configure(bg=BG, fg=FG))
            b.bind("<ButtonRelease-1>", lambda e, c=cmd: c())
        for w in (bar, title, ver):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)
            w.bind("<Double-Button-1>", lambda e: self._toggle_max())
        # resize corner, bottom right
        grip = tk.Label(self, text="◢", bg=BG, fg=DIM, font=self.f_small, cursor="size_nw_se" if IS_WINDOWS else "bottom_right_corner")
        grip.place(relx=1.0, rely=1.0, anchor="se")
        grip.bind("<ButtonPress-1>", self._resize_start)
        grip.bind("<B1-Motion>", self._resize_move)
        self.bind("<Map>", self._on_map)
        self.bind("<Alt-F4>", lambda e: self._on_close())
        self._maxed, self._normal_geom, self._was_minimized = False, None, False
        self.configure(highlightthickness=1, highlightbackground=LINE, highlightcolor=LINE)

    def _go_borderless(self):
        self.overrideredirect(True)
        self._show_in_taskbar()

    def _show_in_taskbar(self):
        """Borderless windows drop off the Windows taskbar; mark it as an app window again."""
        if not IS_WINDOWS:
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.winfo_id())
            GWL_EXSTYLE, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = -20, 0x00040000, 0x00000080
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW)
            self.withdraw()
            self.after(10, self.deiconify)
            self.after(60, self._set_win_icons)
        except Exception:
            pass

    def _minimize(self):
        # Windows can't minimize a borderless window, so briefly give the frame back.
        self._was_minimized = True
        self.overrideredirect(False)
        self.iconify()

    def _on_map(self, _=None):
        if self._was_minimized and self.state() == "normal":
            self._was_minimized = False
            self.after(10, self._go_borderless)

    def _work_area(self):
        if IS_WINDOWS:
            try:
                import ctypes
                from ctypes import wintypes
                r = wintypes.RECT()
                ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)   # SPI_GETWORKAREA
                return r.left, r.top, r.right - r.left, r.bottom - r.top
            except Exception:
                pass
        return 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()

    def _toggle_max(self):
        if self._maxed:
            tk.Tk.wm_geometry(self, self._normal_geom)
        else:
            self._normal_geom = tk.Tk.wm_geometry(self)
            x, y, w, h = self._work_area()
            tk.Tk.wm_geometry(self, f"{w}x{h}+{x}+{y}")
        self._maxed = not self._maxed

    def _drag_start(self, e):
        if self._maxed:                                   # dragging a maximized window restores it under the mouse
            w = int(self._normal_geom.split("x")[0])
            self._toggle_max()
            tk.Tk.wm_geometry(self, f"+{e.x_root - w // 2}+{e.y_root - 15}")
            self.update_idletasks()
        self._drag = (e.x_root - self.winfo_x(), e.y_root - self.winfo_y())

    def _drag_move(self, e):
        dx, dy = self._drag
        tk.Tk.wm_geometry(self, f"+{e.x_root - dx}+{max(0, e.y_root - dy)}")

    def _resize_start(self, e):
        self._resize = (e.x_root, e.y_root, self.winfo_width(), self.winfo_height())

    def _resize_move(self, e):
        x0, y0, w0, h0 = self._resize
        mw, mh = tk.Tk.wm_minsize(self)
        w, h = max(mw, w0 + e.x_root - x0), max(mh, h0 + e.y_root - y0)
        tk.Tk.wm_geometry(self, f"{w}x{h}")
        self._maxed = False

    def _set_icon(self):
        try:
            if IS_WINDOWS and (ASSETS / "icon.ico").exists():
                self.iconbitmap(str(ASSETS / "icon.ico"))
                self._set_win_icons()
            elif (ASSETS / "icon.png").exists():
                self._icon_img = tk.PhotoImage(file=str(ASSETS / "icon.png"))
                self.iconphoto(True, self._icon_img)
        except Exception:
            pass

    def _set_win_icons(self):
        """Give Windows the icon sizes it really wants (taskbar + title), picked from icon.ico
        for this screen's scaling. Tk alone hands over one small size that gets stretched."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            vp = ctypes.c_void_p
            user32.GetParent.restype = vp
            user32.LoadImageW.restype = vp
            user32.LoadImageW.argtypes = [vp, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_uint]
            user32.SendMessageW.argtypes = [vp, ctypes.c_uint, vp, vp]
            setclass = getattr(user32, "SetClassLongPtrW", None) or user32.SetClassLongW
            setclass.argtypes = [vp, ctypes.c_int, vp]
            hwnd = user32.GetParent(self.winfo_id())
            try:
                dpi = user32.GetDpiForWindow(vp(hwnd)) or 96
            except Exception:
                dpi = 96
            path = str(ASSETS / "icon.ico")
            IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
            big = user32.LoadImageW(None, path, IMAGE_ICON, round(32 * dpi / 96), round(32 * dpi / 96),
                                    LR_LOADFROMFILE)
            small = user32.LoadImageW(None, path, IMAGE_ICON, round(16 * dpi / 96), round(16 * dpi / 96),
                                      LR_LOADFROMFILE)
            if big:
                user32.SendMessageW(hwnd, WM_SETICON, 1, big)        # ICON_BIG: taskbar, alt-tab
                setclass(hwnd, -14, big)                             # GCLP_HICON
            if small:
                user32.SendMessageW(hwnd, WM_SETICON, 0, small)      # ICON_SMALL
                setclass(hwnd, -34, small)                           # GCLP_HICONSM
            self._hicons = (big, small)                              # keep the handles alive
        except Exception:
            pass

    # ---------- visualizer animation ---------- #
    def _tick(self):
        self.frame += 1
        t = time.time() - self.t0
        self._draw_vis(t)
        if self.frame % 2 == 0:
            self._draw_logo(t)
            self._draw_cat(t)
            if self.cover_photo is None:
                self._draw_card()
        cursor = "█" if int(t * 2) % 2 == 0 else " "
        self.status.configure(text=f"> {self.status_text} {cursor}")
        self.after(40, self._tick)

    # ---------- cover art ---------- #
    def _draw_card(self):
        """No cover yet: a faint dotted cat sits where the album art goes."""
        cv = self.cover_cv
        n, bits, m = cv.rows, self.cat_bits, len(self.cat_bits)
        cv.paint([0.3 * bits[r * m // n][c * m // n] for r in range(n) for c in range(n)])

    def _show_cover(self, data):
        from PIL import ImageTk

        try:
            img = load_cover(data, self.VIS_ROWS * DOT_PITCH)
        except Exception:
            return
        self.cover_photo = ImageTk.PhotoImage(img)
        self.cover_lbl.configure(image=self.cover_photo)
        self.cover_lbl.place(x=0, y=0)

    def _clear_cover(self):
        self.cover_photo = None
        self.cover_lbl.place_forget()

    def _draw_vis(self, t):
        v = self.vis
        cols, rows = v.cols, v.rows
        if not cols:
            return
        self.vis_shown += (self.vis_target - self.vis_shown) * 0.12
        shown, mode = self.vis_shown, self.vis_mode
        since = t - self.vis_event_t
        vals = [0.0] * (rows * cols)
        sin, exp = math.sin, math.exp
        for c in range(cols):
            x = c / max(1, cols - 1)
            k = c * DOT_PITCH / 11                       # keep the wave's width independent of dot size
            wave = 0.5 + 0.5 * (0.5 * sin(k * 0.31 + t * 2.4) + 0.3 * sin(k * 0.13 - t * 1.3)
                                + 0.2 * sin(k * 0.77 + t * 4.3))
            if mode == "progress":
                if x <= shown:
                    height, bright = 0.25 + 0.75 * wave, 1.0
                else:
                    height, bright = 0.12 * wave, 0.35
            elif mode == "busy":                          # unknown progress: sweeping glow
                sweep = 0.5 + 0.5 * sin(t * 1.5)
                g = exp(-((x - sweep) * 5) ** 2)
                height, bright = 0.15 + 0.8 * g * wave, 0.35 + 0.65 * g
            elif mode in ("done", "fail"):
                k = 1.0 if since < 1.0 else max(0.0, 1.0 - (since - 1.0) / 1.5)  # flash, hold, settle
                if mode == "done":
                    height, bright = (0.3 + 0.7 * wave) * (0.25 + 0.75 * k), 0.4 + 0.6 * k
                else:
                    flick = 1.0 if int(since * 8) % 2 == 0 and k > 0 else 0.3
                    height, bright = 0.2 * wave + 0.6 * k, 0.3 + 0.5 * k * flick
            else:                                         # idle: slow, quiet
                height, bright = 0.1 + 0.25 * wave, 0.32
            col_h = height * rows
            for r in range(rows):
                from_bottom = rows - 1 - r
                fill = max(0.0, min(1.0, col_h - from_bottom))
                vals[r * cols + c] = fill * bright
        v.paint(vals)

    def _draw_cat(self, t):
        """Idle: a slow shine. Downloading: bobs its head to the beat.
        Done: lights up. Failed: flickers like a dying screen."""
        cv = self.cat
        cols, rows = cv.cols, cv.rows
        if not cols:
            return
        mode = self.vis_mode
        since = t - self.vis_event_t
        offset, gain = 1, 0.8
        if mode in ("progress", "busy"):
            beat = (t * 2.2) % 1.0                         # ~132 bpm
            offset = 2 if beat < 0.22 else 1
            gain = 1.0 if beat < 0.22 else 0.78
        elif mode == "done" and since < 2.5:
            gain = 1.0
        elif mode == "fail" and since < 2.5:
            gain = 0.9 if int(since * 10) % 3 else 0.2
        sweep = (t * 0.3) % 1.8 - 0.4
        vals = [0.0] * (rows * cols)
        for r in range(rows):
            br = r - offset
            if not 0 <= br < len(self.cat_bits):
                continue
            row = self.cat_bits[br]
            for c in range(cols):
                ink = row[c]
                if ink > 0.05:
                    shine = 0.15 * math.exp(-(((c + br) / (cols + rows) - sweep) * 7) ** 2)
                    vals[r * cols + c] = min(1.0, ink * gain + shine)
        cv.paint(vals)

    def _draw_logo(self, t):
        lg = self.logo
        cols, rows = lg.cols, lg.rows
        if not cols:
            return
        bits = self.logo_bits
        bw = len(bits[0])
        sweep = (t * 0.35) % 1.6 - 0.3                    # slow light sweep across the word
        vals = [0.0] * (rows * cols)
        for r in range(rows):
            br = (r - 2) // 2
            for c in range(cols):
                on = r >= 2 and br < len(bits) and c < bw * 2 and bits[br][c // 2]
                if on:
                    x = c / max(1, bw * 2)
                    vals[r * cols + c] = 0.9 + 0.1 * math.exp(-((x - sweep) * 6) ** 2)
                else:
                    vals[r * cols + c] = 0.0
        lg.paint(vals)

    # ---------- UI actions ---------- #
    def _paste(self):
        try:
            text = self.clipboard_get()
        except Exception:
            return
        current = self.links.get("1.0", "end").strip()
        self.links.insert("end", ("\n" if current else "") + text.strip() + "\n")

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.out_var.get() or str(Path.home()))
        if d:
            self.out_var.set(str(Path(d)))

    def _open_folder(self):
        p = Path(self.out_var.get())
        p.mkdir(parents=True, exist_ok=True)
        if IS_WINDOWS:
            os.startfile(p)
        else:
            subprocess.Popen(["xdg-open" if sys.platform != "darwin" else "open", str(p)])

    def _cycle_folder(self, step):
        styles = FOLDER_STYLES
        i = styles.index(self.folder_tmpl) if self.folder_tmpl in styles else -1
        self.folder_tmpl = styles[(i + step) % len(styles)]
        self._update_folder_example()

    def _edit_folder(self):
        self.folder_btn.pack_forget()
        self.folder_edit_btn.pack_forget()
        self.folder_entry.delete(0, "end")
        self.folder_entry.insert(0, self.folder_tmpl)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.folder_entry.focus_set()
        self.folder_hint.configure(text="type a pattern with {artist} {album} {year} — use / for a sub-folder · "
                                        "enter = save · esc = cancel")

    def _edit_folder_done(self, save):
        if save:
            text = self.folder_entry.get().strip()
            if text and render_folder(text, artist="a", album="b", year="c"):
                self.folder_tmpl = text
        self.folder_entry.pack_forget()
        self.folder_btn.pack(side="left", fill="x", expand=True, padx=(8, 4))
        self.folder_edit_btn.pack(side="left")
        self._update_folder_example()

    def _update_folder_example(self):
        if not hasattr(self, "folder_hint"):
            return
        base = (self.out_var.get().strip() or "Music").rstrip("\\/")
        sep = "\\" if IS_WINDOWS or "\\" in base else "/"
        parts = render_folder(self.folder_tmpl, artist="Artist", album="Album", year="2024")
        self.folder_btn.configure(text=f"{base}{sep}{sep.join(parts)}{sep}")
        styles = FOLDER_STYLES
        where = f"style {styles.index(self.folder_tmpl) + 1}/{len(styles)}" if self.folder_tmpl in styles else "custom"
        self.folder_hint.configure(text=f"↑ click or scroll to change · {where} · playlists go in their own folder "
                                        f"by playlist name")

    def _on_format(self, value):
        self.rate.set_enabled(value == "MP3")

    def _collect_settings(self):
        self.settings.update(
            format=self.fmt.value,
            bitrate=self.rate.value,
            output_dir=self.out_var.get().strip() or DEFAULTS["output_dir"],
            embed_art=self.art.value,
            album_cover_file=self.cover_file.value,
            playlist_folders=self.folders.value,
            folder_template=self.folder_tmpl,
        )
        save_settings(self.settings)
        return dict(self.settings)

    def _start(self):
        urls = [u.strip() for u in self.links.get("1.0", "end").splitlines() if u.strip()]
        urls = [u for u in urls if re.match(r"^(https?://|spotify:)", u)]
        if not urls:
            self.status_text = "no links — paste at least one https:// link"
            return
        opts = self._collect_settings()
        self._clear_log()
        self.dl_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.vis_mode, self.vis_target, self.vis_shown = "busy", 0.0, 0.0
        self.pct.configure(text="000%", text_color=FG)
        self.meta.configure(text="")
        self.status_text = "starting"
        self.track = {}
        self._clear_cover()
        self.track_lbl.configure(text="")
        self.engine = Downloader(urls, opts, lambda *m: self.msgs.put(m), threading.Event())
        threading.Thread(target=self.engine.run, daemon=True).start()

    def _stop(self):
        if isinstance(self.engine, Downloader):
            self.status_text = "stopping"
            self.stop_btn.configure(state="disabled")
            self.engine.cancel()

    # ---------- updates ---------- #
    def _check_updates(self):
        try:
            info = Updater.check()
        except Exception:
            return                                       # offline etc. — try again next launch
        if info:
            self.msgs.put(("update", info))

    def _show_update(self, info):
        self.update_info = info
        self.update_btn.configure(text=f"[ ↑ UPDATE TO v{info['version']} ]")
        self.update_btn.pack(side="right", padx=(0, 16))
        self._append_log(f"[↑] mewsik v{info['version']} is out (you have v{__version__}). "
                         "hit update to install it.")

    def _do_update(self):
        if not self.update_info or self.engine:
            if self.engine:
                self.status_text = "finish or stop the current download first"
            return
        info = self.update_info
        self.update_btn.configure(state="disabled")
        self.dl_btn.configure(state="disabled")
        self.vis_mode, self.vis_shown = "busy", 0.0
        self.status_text = f"downloading mewsik v{info['version']}"
        self.engine = "update"

        def work():
            try:
                path = Updater.download(
                    info, lambda frac, got: self.msgs.put(
                        ("progress", frac, f"downloading mewsik v{info['version']}", f"{got / 1048576:.1f} MB")))
                self.msgs.put(("log", "[↑] installing update — mewsik will reopen by itself"))
                self.msgs.put(("install", str(path)))
            except Exception as e:
                self.msgs.put(("update_failed", str(e)))

        threading.Thread(target=work, daemon=True).start()

    # ---------- message pump ---------- #
    def _poll(self):
        try:
            while True:
                kind, *data = self.msgs.get_nowait()
                if kind == "log":
                    self._append_log(data[0])
                elif kind == "progress":
                    frac, text, meta = data
                    if frac is None:
                        if self.vis_mode != "progress":
                            self.vis_mode = "busy"
                    else:
                        if self.vis_mode != "progress":
                            self.vis_shown = 0.0
                        self.vis_mode = "progress"
                        self.vis_target = max(0.0, min(1.0, frac))
                        self.pct.configure(text=f"{int(self.vis_target * 100):03d}%")
                    self.status_text = text.lower()[:70]
                    self.meta.configure(text=meta)
                elif kind == "track":
                    self.track = data[0]
                    tr = self.track
                    line = "♪ " + (tr["title"] or "")
                    if tr["artist"]:
                        line += f"  —  {tr['artist']}"
                    if tr["album"] and tr["album"] != tr["title"]:
                        line += f"  ·  {tr['album']}"
                    self.track_lbl.configure(text=line[:95])
                elif kind == "art":
                    self._show_cover(data[0])
                elif kind == "update":
                    self._show_update(data[0])
                elif kind == "install":
                    self.status_text = "installing update"
                    self._collect_settings()
                    self.after(400, lambda p=data[0]: (Updater.install(p), self.destroy()))
                elif kind == "update_failed":
                    self.engine = None
                    self.vis_mode = "fail"
                    self.vis_event_t = time.time() - self.t0
                    self.status_text = f"update failed: {data[0]}"
                    self.update_btn.configure(state="normal")
                    self.dl_btn.configure(state="normal")
                elif kind == "done":
                    summary, ok = data
                    self.vis_mode = "done" if ok else "fail"
                    self.vis_event_t = time.time() - self.t0
                    if ok:
                        self.vis_target = 1.0
                        self.pct.configure(text="100%")
                    self.pct.configure(text_color=DIM)
                    self.status_text = summary
                    self.meta.configure(text="")
                    self._append_log(f"[=] {summary}")
                    self.dl_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    self.engine = None
                    self.after(3000, self._settle)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _settle(self):
        if self.engine is None and self.vis_mode in ("done", "fail"):
            self.vis_mode = "idle"

    def _append_log(self, text):
        stamp = time.strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"{stamp}  {text}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _on_close(self):
        self._collect_settings()
        if isinstance(self.engine, Downloader):
            self.engine.cancel()
        self.destroy()


def run_spotdl(log_path, args):
    """Child-process mode: run spotDL with all output going to log_path."""
    import runpy

    out = open(log_path, "w", encoding="utf-8", errors="replace", buffering=1)
    sys.stdout = sys.stderr = out
    sys.argv = ["spotdl"] + args
    code = 0
    try:
        runpy.run_module("spotdl", run_name="__main__")
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except Exception as e:
        print(f"error: {e!r}")
        code = 1
    finally:
        out.flush()
    os._exit(code)


def self_test(report_path):
    """Used by the build pipeline: make sure everything got bundled."""
    import importlib.metadata as md

    lines, ok = [f"mewsik {__version__}  frozen={FROZEN}"], True
    for mod, dist in (("yt_dlp", "yt-dlp"), ("spotdl", "spotdl"), ("customtkinter", "customtkinter"),
                      ("mutagen", "mutagen"), ("PIL", "pillow"), ("yt_dlp_ejs", "yt-dlp-ejs")):
        try:
            __import__(mod)
            try:
                ver = md.version(dist)
            except Exception:
                ver = "?"
            lines.append(f"ok    {mod} {ver}")
        except Exception as e:
            ok = False
            lines.append(f"FAIL  {mod}: {e!r}")
    for tool in ("ffmpeg", "ffprobe", "deno"):
        path = shutil.which(tool)
        if path or (not FROZEN and tool != "deno"):
            lines.append(f"ok    {tool} {path or '(fetched on first run)'}")
        else:
            ok = False
            lines.append(f"FAIL  {tool} not found")
    Path(report_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--run-spotdl":
        run_spotdl(sys.argv[2], sys.argv[3:])
    elif len(sys.argv) >= 3 and sys.argv[1] == "--self-test":
        self_test(sys.argv[2])
    else:
        App().mainloop()
