"""Native messaging helper for the Media Download extension: runs yt-dlp.

Chrome starts this through host.bat when the extension calls connectNative(). Every
message, in both directions, is a 4-byte length (native byte order) followed by that
many bytes of UTF-8 JSON. stdout carries only those messages, so nothing here may
print(); diagnostics go to host.log.

Requests from the extension (one per helper process):
  {"type": "download", "url": ..., "folder": ...}
      folder is optional (default: the Downloads folder). The helper answers with
      {"type": "started", "id", "log", "folder"}
      {"type": "title", "title"}
      {"type": "progress", "status", "percent", "downloaded", "total", "speed", "eta"}  (repeated)
      {"type": "done", "ok": true, "file"} or {"type": "done", "ok": false, "error"}
    and exits. If the extension goes away first (Chrome closed, extension reloaded),
    the helper exits early and yt-dlp keeps running; its log is still written.
  {"type": "check"}                   which tools were found (for the setup indicator)
  {"type": "pick_folder", "initial": ..., "title": ...}
      shows a folder dialog; answers {"ok": true, "folder": path, or null if cancelled}
  {"type": "open_log", "id": ...}     opens that download's log; answers {"ok": ...}
  {"type": "show_file", "path": ...}  selects the file in Explorer; answers {"ok": ...}

Safety rules (README, "Security"):
  - Only yt-dlp.exe is run, never a .bat/.cmd: cmd.exe would read & | ^ % in arguments as syntax.
  - The URL reaches yt-dlp on stdin (--batch-file -), never on a command line.
  - yt-dlp ignores config files it would otherwise find next to downloads or in its
    working folder (--ignore-config); only %APPDATA%\\yt-dlp\\config.txt is loaded.
  - yt-dlp runs in this helper's private data folder, and gets ffmpeg and deno by full
    path, so programs sitting in a download folder are never picked up.
  - Lines read back from yt-dlp carry a random per-download marker and JSON-encoded
    values, so text from a website (a title, say) can't imitate them.
"""

import ctypes
import json
import math
import os
import platform
import re
import secrets
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit

# Never look for programs in the current folder: not here, not in anything we start.
os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"

DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "yt-dlp-bridge"
LOG_DIR = DATA_DIR / "logs"
HOST_LOG = DATA_DIR / "host.log"
USER_CONFIG = Path(os.environ.get("APPDATA") or Path.home()) / "yt-dlp" / "config.txt"
KEEP_LOGS = 100
PROGRESS_INTERVAL = 0.3  # seconds between progress messages to the extension
MAX_MESSAGE = 1024 * 1024  # requests are tiny; refuse anything bigger
MAX_TEXT = 500  # longest title or error passed on to the extension

PROGRESS_FIELDS = (
    "%(progress.status)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
    "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s"
)
LOG_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
LOCAL_DRIVE = re.compile(r"[A-Za-z]:")
FOLDERID_DOWNLOADS = uuid.UUID("374DE290-123F-4565-9164-39C4925E467B")
CREATE_NEW_CONSOLE = 0x00000010
SW_HIDE = 0


def log(message):
    """Append a line to host.log (the helper's own log, not yt-dlp's)."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if HOST_LOG.stat().st_size > 1_000_000:
            HOST_LOG.replace(HOST_LOG.with_name("host.old.log"))
    except OSError:
        pass
    with HOST_LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{os.getpid()}] {message}\n")


class BadRequest(Exception):
    pass


class Channel:
    """The stdin/stdout message pipe to Chrome."""

    def __init__(self):
        self._lock = threading.Lock()
        self.closed = threading.Event()

    def read(self):
        header = sys.stdin.buffer.read(4)
        if len(header) < 4:
            return None
        (length,) = struct.unpack("=I", header)
        if length > MAX_MESSAGE:
            raise BadRequest(f"message of {length} bytes")
        body = sys.stdin.buffer.read(length)
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError as e:  # includes bad UTF-8, bad JSON, short reads
            raise BadRequest(str(e)) from None

    def send(self, message):
        try:
            data = json.dumps(message, allow_nan=False).encode("utf-8")
        except ValueError as e:
            log(f"not sent ({e}): {message!r:.300}")
            return
        with self._lock:
            try:
                sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
                sys.stdout.buffer.flush()
            except OSError:
                self.closed.set()

    def watch_for_disconnect(self):
        """Set `closed` when Chrome closes the pipe. Further messages are ignored."""

        def run():
            try:
                while self.read() is not None:
                    pass
            except (OSError, BadRequest):
                pass
            self.closed.set()

        threading.Thread(target=run, daemon=True).start()


def clip(text, limit=MAX_TEXT):
    return text if len(text) <= limit else text[: limit - 1] + "…"


def find_exe(name):
    """Full path of name.exe on PATH, or None. Never a .bat or .cmd."""
    path = shutil.which(name + ".exe")
    return Path(path) if path and path.lower().endswith(".exe") else None


def find_ytdlp():
    """(path, None) if yt-dlp.exe is usable, else (None, reason)."""
    exe = find_exe("yt-dlp")
    if exe:
        return exe, None
    other = shutil.which("yt-dlp")
    if other:
        return None, f"Found {other}, but only yt-dlp.exe is supported: a .bat/.cmd wrapper isn't safe to run."
    return None, "yt-dlp.exe was not found on PATH."


def downloads_dir():
    try:
        folder_id = ctypes.create_string_buffer(FOLDERID_DOWNLOADS.bytes_le, 16)
        path = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(folder_id, 0, None, ctypes.byref(path)) == 0:
            try:
                return Path(path.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(path)
    except (AttributeError, OSError):
        pass
    return Path.home() / "Downloads"


def resolve_folder(folder):
    """The folder the extension asked for, or the Downloads folder if it sent none."""
    if not folder:
        return downloads_dir()
    if not isinstance(folder, str) or len(folder) > 1000 or not Path(folder).is_absolute():
        raise ValueError(f"Not a full folder path: {str(folder)[:200]}")
    return Path(folder)


def is_local_path(path):
    """An absolute path on a drive letter. Rejects \\\\server\\share and \\\\?\\ device paths."""
    p = PureWindowsPath(path)
    return p.is_absolute() and LOCAL_DRIVE.fullmatch(p.drive) is not None


def valid_url(url):
    # Chrome always hands over URLs in their ASCII form (punycode, percent-encoding).
    if not isinstance(url, str) or len(url) > 8192 or not url.isascii():
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    parts = urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def new_log():
    """Return (id, path) for a new per-download log, pruning the oldest logs."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    existing = sorted(LOG_DIR.glob("*.log"))
    for stale in existing[: max(0, len(existing) - KEEP_LOGS + 1)]:
        try:
            stale.unlink()
        except OSError:
            pass  # still open by a running download
    log_id = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    return log_id, LOG_DIR / f"{log_id}.log"


def number(text):
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def parse_progress(fields):
    status, done, total, estimate, speed, eta = (fields.split("|") + ["NA"] * 6)[:6]
    done, total = number(done), number(total) or number(estimate)
    percent = round(done / total * 100, 1) if done is not None and total else None
    return {
        "status": status[:20],
        "percent": 100.0 if status == "finished" else percent,
        "downloaded": done,
        "total": total,
        "speed": number(speed),
        "eta": number(eta),
    }


def build_command(ytdlp, folder, marker):
    cmd = [str(ytdlp), "--ignore-config"]  # no yt-dlp.conf from the download or working folder
    if USER_CONFIG.is_file():
        cmd += ["--config-locations", str(USER_CONFIG)]
    cmd += ["--paths", str(folder)]  # beats a -P in the config; an absolute -o there still wins
    ffmpeg, deno = find_exe("ffmpeg"), find_exe("deno")
    if ffmpeg:
        cmd += ["--ffmpeg-location", str(ffmpeg)]
    if deno:
        cmd += ["--js-runtimes", f"deno:{deno}"]
    return cmd + [
        "--newline",
        "--encoding", "utf-8",  # otherwise non-Latin titles are dropped from the output
        "--no-playlist",  # a watch URL with &list= gets the video, not the whole playlist
        "--progress-template", f"download:{marker}progress {PROGRESS_FIELDS}",
        "--print", f"before_dl:{marker}title %(title)j",
        "--print", f"after_move:{marker}file %(filepath)j",
        "--no-quiet",  # --print switches quiet mode on; keep the full log
        "--batch-file", "-",  # the URL arrives on stdin
    ]


def download(channel, url, folder):
    ytdlp, problem = find_ytdlp()
    if problem:
        channel.send({"type": "done", "ok": False, "error": problem})
        return
    try:
        folder = resolve_folder(folder)
        folder.mkdir(parents=True, exist_ok=True)
    except ValueError as e:
        channel.send({"type": "done", "ok": False, "error": str(e)})
        return
    except OSError as e:
        channel.send({"type": "done", "ok": False, "error": f"Can't save to {folder}: {e.strerror or e}"})
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    log_id, log_path = new_log()
    marker = f"@@{secrets.token_hex(8)} "  # unguessable, so remote text can't fake our lines
    cmd = build_command(ytdlp, folder, marker)
    # yt-dlp gets its own hidden console, which ffmpeg and deno inherit, so no window flashes.
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = SW_HIDE
    with log_path.open("wb") as out:
        out.write(f"[bridge] url: {url}\n[bridge] folder: {folder}\n".encode("utf-8"))
        out.write(f"[bridge] command: {subprocess.list2cmdline(cmd)}\n".encode("utf-8"))
        out.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=DATA_DIR,  # private folder: nothing to pick up from a download folder
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NEW_CONSOLE,
            startupinfo=startup,
        )
    try:
        proc.stdin.write(url.encode("ascii") + b"\n")
        proc.stdin.close()
    except OSError:
        pass  # yt-dlp already exited; follow() reports it
    log(f"started yt-dlp pid={proc.pid} log={log_path.name} url={url}")
    channel.send({"type": "started", "id": log_id, "log": str(log_path), "folder": str(folder)})
    follow(channel, proc, log_path, marker)


def follow(channel, proc, log_path, marker):
    """Pass yt-dlp's progress from its log to the extension until yt-dlp exits."""
    state = {"file": None, "error": None, "last_progress": 0.0}

    def decoded(value):
        try:
            text = json.loads(value)
        except ValueError:
            return None
        return text if isinstance(text, str) else None

    def handle(line):
        if not line.startswith(marker):
            if line.startswith("ERROR:"):
                state["error"] = clip(line[len("ERROR:"):].strip())
            return
        kind, _, value = line[len(marker):].partition(" ")
        if kind == "progress":
            progress = parse_progress(value)
            now = time.monotonic()
            if progress["status"] != "downloading" or now - state["last_progress"] >= PROGRESS_INTERVAL:
                state["last_progress"] = now
                channel.send({"type": "progress", **progress})
        elif kind == "title":
            title = decoded(value)
            if title is not None:
                channel.send({"type": "title", "title": clip(title)})
        elif kind == "file":
            state["file"] = decoded(value)

    pending = ""
    with log_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        while not channel.closed.is_set():
            exited = proc.poll() is not None
            chunk = f.read()
            pending += chunk
            *lines, pending = pending.split("\n")
            for line in lines:
                handle(line.rstrip("\r"))
            if exited:
                if pending:
                    handle(pending.rstrip("\r"))
                break
            if not chunk:
                time.sleep(0.2)

    if channel.closed.is_set():
        log(f"extension disconnected; yt-dlp pid={proc.pid} keeps running ({log_path.name})")
        return
    code = proc.returncode
    log(f"yt-dlp pid={proc.pid} exited with {code} ({log_path.name})")
    if code == 0:
        channel.send({"type": "done", "ok": True, "file": state["file"]})
    else:
        error = state["error"] or f"yt-dlp exited with code {code}."
        channel.send({"type": "done", "ok": False, "error": error})


def check(channel):
    ytdlp, problem = find_ytdlp()
    ffmpeg, deno = find_exe("ffmpeg"), find_exe("deno")
    channel.send({
        "ok": True,
        "python": platform.python_version(),
        "ytdlp": str(ytdlp) if ytdlp else None,
        "ytdlp_problem": problem,
        "ffmpeg": str(ffmpeg) if ffmpeg else None,
        "deno": str(deno) if deno else None,
        "config": str(USER_CONFIG) if USER_CONFIG.is_file() else None,
    })


def pick_folder(channel, initial, title):
    test_answer = os.environ.get("YTDLP_BRIDGE_TEST_PICK_FILE")  # lets the automated tests answer
    if test_answer:
        chosen = Path(test_answer).read_text(encoding="utf-8").strip()
    else:
        chosen = ask_for_folder(initial, title)
    channel.send({"ok": True, "folder": str(Path(chosen)) if chosen else None})


def ask_for_folder(initial, title):
    """Show the standard Windows folder dialog. Returns the chosen path, or "" if cancelled."""
    import tkinter
    from tkinter import filedialog

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # otherwise the dialog is blurry when scaled
    except (AttributeError, OSError):
        pass
    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # Chrome starts us in the background; keep the dialog on top
    try:
        start = initial if isinstance(initial, str) and is_local_path(initial) and Path(initial).is_dir() else str(downloads_dir())
        title = title if isinstance(title, str) and title else "Choose a download folder"
        return filedialog.askdirectory(parent=root, initialdir=start, title=title[:120]) or ""
    finally:
        root.destroy()


def open_log(channel, log_id):
    if isinstance(log_id, str) and LOG_ID.fullmatch(log_id) and (LOG_DIR / f"{log_id}.log").is_file():
        os.startfile(LOG_DIR / f"{log_id}.log")
        channel.send({"ok": True})
    else:
        channel.send({"ok": False, "error": "No such log."})


def show_file(channel, path):
    # Check the drive before touching the file system: even looking up a \\server path
    # would make Windows connect to that server.
    if not isinstance(path, str) or not is_local_path(path):
        channel.send({"ok": False, "error": "Only files on a local drive can be shown."})
        return
    if not Path(path).is_file():
        channel.send({"ok": False, "error": "No such file."})
        return
    explorer = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"
    subprocess.Popen(f'"{explorer}" /select,"{Path(path)}"')  # a Windows path can't contain "
    channel.send({"ok": True})


def main():
    channel = Channel()
    try:
        try:
            request = channel.read()
        except BadRequest as e:
            log(f"bad request: {e}")
            channel.send({"type": "done", "ok": False, "error": "Bad request."})
            return
        if request is None:
            return
        if not isinstance(request, dict):
            channel.send({"type": "done", "ok": False, "error": "Bad request."})
            return
        kind = request.get("type")
        if kind == "download":
            url = request.get("url")
            if not valid_url(url):
                channel.send({"type": "done", "ok": False, "error": f"Not an http(s) URL: {str(url)[:200]}"})
                return
            channel.watch_for_disconnect()
            download(channel, url, request.get("folder"))
        elif kind == "check":
            check(channel)
        elif kind == "pick_folder":
            pick_folder(channel, request.get("initial"), request.get("title"))
        elif kind == "open_log":
            open_log(channel, request.get("id"))
        elif kind == "show_file":
            show_file(channel, request.get("path"))
        else:
            channel.send({"ok": False, "error": f"Unknown request type: {str(kind)[:50]}"})
    except Exception:
        log("crashed:\n" + traceback.format_exc())
        channel.send({"type": "done", "ok": False, "error": f"The helper crashed. See {HOST_LOG}"})


if __name__ == "__main__":
    main()
    # Skip interpreter shutdown: the disconnect watcher may still be blocked reading stdin,
    # which makes Python abort with "could not acquire lock" instead of exiting cleanly.
    sys.stdout.flush()
    os._exit(0)
