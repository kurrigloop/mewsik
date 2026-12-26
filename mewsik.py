"""
MEWSIK — a black & white music downloader with a dizzy headphone cat.

Paste links from YouTube, YouTube Music, SoundCloud, Bandcamp, Spotify (and
many more sites) and save the audio as MP3, FLAC or OGG.

- Spotify links are handled by spotDL (finds the matching audio and tags it
  with Spotify's metadata).
- Everything else is handled by yt-dlp.
"""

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
import urllib.request
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

__version__ = "0.0.0-dev"           # stamped by the release build

# GitHub "owner/repo" whose Releases the auto-updater watches.
GITHUB_REPO = "kurrigloop/mewsik"

APP_NAME = "MEWSIK"                 # the dot-matrix logo redraws from this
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
    "check_updates": True,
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

        fmt = self.opts["format"]
        name = "%(artist&{} - |)s%(title)s.%(ext)s"
        template = str(out / "%(playlist_title|)s" / name) if self.opts["playlist_folders"] else str(out / name)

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
                path = (d.get("info_dict") or {}).get("filepath", "")
                self.log(f"[+] saved  {Path(path).name if path else '(file)'}")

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
                code = ydl.download([url])
        except DownloadCancelled:
            raise Cancelled
        if code:
            self.failed += 1

    # ---------------- spotDL: Spotify tracks / albums / playlists ---------------- #
    def spotify(self, url, out):
        fmt = self.opts["format"].lower()
        is_list = re.search(r"(/|:)(playlist|album|artist)(/|:)", url)
        name = "{artists} - {title}.{output-ext}"
        template = str(out / "{list-name}" / name) if (is_list and self.opts["playlist_folders"]) else str(out / name)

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
        self.proc = subprocess.Popen(
            spotdl_command(log_path, args), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, env=env, creationflags=NO_WINDOW,
        )
        try:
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
GRAYS = ["#232323"] + [
    "#{0:02x}{0:02x}{0:02x}".format(int(40 + (255 - 40) * (i / LEVELS) ** 0.9)) for i in range(1, LEVELS + 1)
]


class DotMatrix(tk.Canvas):
    """A grid of round dots. `rows` is fixed; columns fill whatever width we get.
    Each dot takes a 0..1 value: size and brightness grow with it (halftone)."""

    def __init__(self, master, rows, height, min_dot=0.22, cols=None, **kw):
        if cols:
            kw.setdefault("width", int(height * cols / rows))
        super().__init__(master, bg=BG, highlightthickness=0, height=height, **kw)
        self.rows = rows
        self.fixed_cols = cols
        self.cols = 0
        self.min_dot = min_dot
        self.ids, self.centers, self.state = [], [], []
        self.bind("<Configure>", self._layout)

    def _layout(self, _=None):
        w, h = self.winfo_width(), self.winfo_height()
        if w < 20 or h < 20:
            return
        if self.fixed_cols:
            cols = self.fixed_cols
            self.pitch = min(h / self.rows, w / cols)
        else:
            self.pitch = h / self.rows
            cols = int(w / self.pitch)
        if cols == self.cols and self.ids:
            return
        self.delete("all")
        self.cols = cols
        ox = (w - cols * self.pitch) / 2
        self.ids, self.centers = [], []
        for r in range(self.rows):
            for c in range(cols):
                cx, cy = ox + (c + 0.5) * self.pitch, (h - self.rows * self.pitch) / 2 + (r + 0.5) * self.pitch
                self.centers.append((cx, cy))
                self.ids.append(self.create_oval(cx, cy, cx, cy, fill=GRAYS[0], outline=""))
        self.state = [-1] * len(self.ids)

    def paint(self, values):
        """values: flat list, row-major, len == rows*cols."""
        if len(values) != len(self.ids):
            return
        half = self.pitch * 0.47
        for i, v in enumerate(values):
            q = int(max(0.0, min(1.0, v)) * LEVELS + 0.5)
            if q == self.state[i]:
                continue
            self.state[i] = q
            rad = half * (self.min_dot + (1 - self.min_dot) * q / LEVELS)
            cx, cy = self.centers[i]
            self.coords(self.ids[i], cx - rad, cy - rad, cx + rad, cy + rad)
            self.itemconfigure(self.ids[i], fill=GRAYS[q])


# 5x7 dot font for the logo
FONT5x7 = {
    "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110", "D": "11110 10001 10001 10001 10001 10001 11110",
    "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110", "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 10001 11001 10101 10011 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 10101 01010", "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
    "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    "-": "00000 00000 00000 11111 00000 00000 00000", ".": "00000 00000 00000 00000 00000 01100 01100",
    "/": "00001 00010 00010 00100 01000 01000 10000", "_": "00000 00000 00000 00000 00000 00000 11111",
    "!": "00100 00100 00100 00100 00100 00000 00100", " ": "00000 00000 00000 00000 00000 00000 00000",
}


# The mascot: a dizzy headphone cat, from the hand-drawn logo (0-9 = ink density).
CAT_BITMAP = [
    "0000000000010000000000000000",
    "0000000000099200000000000000",
    "0000000000089970000000000000",
    "0000290000019699300000000000",
    "0000990000009909960000000000",
    "0000995000001910499100000000",
    "0002999000000980019940000000",
    "0009999000000190000996000000",
    "0019769000000010000059000000",
    "0099049000000000000099500000",
    "0099009004999910000099993000",
    "0198001099631000000049099400",
    "0791000940000000000003008910",
    "0990000000000999800000000980",
    "0960000061003900990000000990",
    "0000000095002909495000000890",
    "0070000096000990919000000990",
    "0395007798000089729000049970",
    "0999002999500000044000019900",
    "0973000089999200000000009300",
    "0930000057002100006000000000",
    "0930000046000475439014000000",
    "0940000021106979999095000000",
    "0990000000999100069590000000",
    "0396000000000000006910000000",
    "0039993199100000499100000000",
    "0002999008999999930000000000",
    "0000021000013330000000000000",
]


def text_bitmap(text):
    """Return a 7-row list of 0/1 lists for `text` in the 5x7 font."""
    rows = [[] for _ in range(7)]
    for ch in text.upper():
        glyph = FONT5x7.get(ch, FONT5x7[" "]).split()
        for r in range(7):
            rows[r] += [int(b) for b in glyph[r]] + [0]
    return rows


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
    VIS_ROWS = 14

    def __init__(self):
        super().__init__(fg_color=BG)
        ctk.set_appearance_mode("dark")
        self.title(f"{APP_NAME.lower()}  {__version__}")
        self.geometry("900x990")
        self.minsize(760, 880)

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

        self._build()
        self.after(300, self._set_icon)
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

        # header: dot-matrix logo
        head = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        head.grid(row=0, column=0, sticky="ew", padx=20, pady=(14, 0))
        self.cat_rows = len(CAT_BITMAP) + 2               # +2 rows of headroom for bobbing
        self.cat = DotMatrix(head, rows=self.cat_rows, cols=len(CAT_BITMAP[0]), height=168, min_dot=0.0)
        self.cat.pack(side="left")
        # crisp it up: strong ink -> full dot, faint edges -> half dot, the rest off
        self.cat_bits = [[1.0 if int(ch) >= 4 else (0.45 if int(ch) >= 2 else 0.0) for ch in row]
                         for row in CAT_BITMAP]
        right = ctk.CTkFrame(head, fg_color=BG, corner_radius=0)
        right.pack(side="left", fill="x", expand=True, padx=(16, 0))
        self.logo = DotMatrix(right, rows=9, height=84, min_dot=0.18)
        self.logo.pack(fill="x")
        self.logo_bits = text_bitmap(APP_NAME)
        ctk.CTkLabel(right, text=f"{TAGLINE}   v{__version__}", font=self.f_small, text_color=DIM, anchor="w").pack(
            anchor="w", pady=(2, 0))

        # 01 links
        box = self._section(1, "01 · LINKS  (one per line — songs, albums, playlists)", weight=2)
        bar = ctk.CTkFrame(box, fg_color=BG)
        bar.pack(fill="x", padx=10)
        AsciiButton(bar, "PASTE", font=self.f_small, width=80, command=self._paste).pack(side="left")
        AsciiButton(bar, "CLEAR", font=self.f_small, width=80,
                    command=lambda: self.links.delete("1.0", "end")).pack(side="left", padx=6)
        self.links = ctk.CTkTextbox(box, height=90, wrap="none", corner_radius=0, border_width=0,
                                    fg_color="#080808", text_color=FG, font=self.f_body)
        self.links.pack(fill="both", expand=True, padx=10, pady=10)

        # 02 options
        box = self._section(2, "02 · FORMAT")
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
        self._on_format(self.settings["format"])

        # 03 output
        box = self._section(3, "03 · SAVE TO")
        row = ctk.CTkFrame(box, fg_color=BG)
        row.pack(fill="x", padx=10, pady=(2, 10))
        ctk.CTkLabel(row, text=">", font=self.f_body, text_color=DIM).pack(side="left", padx=(0, 6))
        self.out_var = ctk.StringVar(value=self.settings["output_dir"])
        ctk.CTkEntry(row, textvariable=self.out_var, corner_radius=0, border_width=0, fg_color="#080808",
                     text_color=FG, font=self.f_body).pack(side="left", fill="x", expand=True)
        AsciiButton(row, "BROWSE", font=self.f_small, width=90, command=self._browse).pack(side="left", padx=6)
        AsciiButton(row, "OPEN", font=self.f_small, width=70, command=self._open_folder).pack(side="left")

        # actions
        act = ctk.CTkFrame(self, fg_color=BG)
        act.grid(row=4, column=0, sticky="ew", padx=20, pady=(14, 0))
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
        vis_box.grid(row=5, column=0, sticky="ew", padx=20, pady=(12, 0))
        self.vis = DotMatrix(vis_box, rows=self.VIS_ROWS, height=self.VIS_ROWS * 11)
        self.vis.pack(fill="x", padx=8, pady=8)
        status_row = ctk.CTkFrame(vis_box, fg_color=BG)
        status_row.pack(fill="x", padx=10, pady=(0, 6))
        self.status = ctk.CTkLabel(status_row, text="", font=self.f_body, text_color=FG, anchor="w")
        self.status.pack(side="left", fill="x", expand=True)
        self.meta = ctk.CTkLabel(status_row, text="", font=self.f_body, text_color=DIM, anchor="e")
        self.meta.pack(side="right")

        # log
        self.grid_rowconfigure(6, weight=1)
        self.log_box = ctk.CTkTextbox(self, wrap="word", state="disabled", corner_radius=0, border_width=1,
                                      border_color=LINE, fg_color=BG, text_color="#bdbdbd",
                                      font=self.f_small)
        self.log_box.grid(row=6, column=0, sticky="nsew", padx=20, pady=(12, 18))
        self._append_log(f"{APP_NAME.lower()} ready. paste links above and hit download.")

    def _set_icon(self):
        try:
            if IS_WINDOWS and (ASSETS / "icon.ico").exists():
                self.iconbitmap(str(ASSETS / "icon.ico"))
            elif (ASSETS / "icon.png").exists():
                self._icon_img = tk.PhotoImage(file=str(ASSETS / "icon.png"))
                self.iconphoto(True, self._icon_img)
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
        cursor = "█" if int(t * 2) % 2 == 0 else " "
        self.status.configure(text=f"> {self.status_text} {cursor}")
        self.after(40, self._tick)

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
            wave = 0.5 + 0.5 * (0.5 * sin(c * 0.31 + t * 2.4) + 0.3 * sin(c * 0.13 - t * 1.3)
                                + 0.2 * sin(c * 0.77 + t * 4.3))
            if mode == "progress":
                if x <= shown:
                    height, bright = 0.25 + 0.75 * wave, 1.0
                else:
                    height, bright = 0.12 * wave, 0.35
                if abs(x - shown) < 1.2 / cols:          # leading scanline
                    height, bright = 1.0, 1.0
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
            br = r - 1
            for c in range(cols):
                on = 0 <= br < 7 and c < bw and bits[br][c]
                if on:
                    x = c / max(1, bw)
                    vals[r * cols + c] = 0.72 + 0.28 * math.exp(-((x - sweep) * 6) ** 2)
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

    def _on_format(self, value):
        self.rate.set_enabled(value == "MP3")

    def _collect_settings(self):
        self.settings.update(
            format=self.fmt.value,
            bitrate=self.rate.value,
            output_dir=self.out_var.get().strip() or DEFAULTS["output_dir"],
            embed_art=self.art.value,
            playlist_folders=self.folders.value,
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
                      ("mutagen", "mutagen"), ("yt_dlp_ejs", "yt-dlp-ejs")):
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
