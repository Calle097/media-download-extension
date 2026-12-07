"""Native messaging helper for the Media Download extension: runs yt-dlp.

Chrome starts this through host.bat when the extension calls connectNative() or
sendNativeMessage(). Every message, in both directions, is a 4-byte length (native
byte order) followed by that many bytes of UTF-8 JSON. stdout carries only those
messages, so nothing here may print(); diagnostics go to host.log.

Requests from the extension:
  {"type": "download", "url": ...}    on a connectNative() port. The helper answers with
      {"type": "started", "id", "log"}
      {"type": "title", "title"}
      {"type": "progress", "status", "percent", "downloaded", "total", "speed", "eta"}  (repeated)
      {"type": "done", "ok": true, "file"} or {"type": "done", "ok": false, "error"}
    and exits. If the extension goes away first (Chrome closed, extension reloaded),
    the helper exits early and yt-dlp keeps running; its log is still written.
  {"type": "open_log", "id": ...}     opens that download's log; answers {"ok": ...}
  {"type": "show_file", "path": ...}  selects the file in Explorer; answers {"ok": ...}
"""

import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "yt-dlp-bridge"
LOG_DIR = DATA_DIR / "logs"
HOST_LOG = DATA_DIR / "host.log"
KEEP_LOGS = 100
PROGRESS_INTERVAL = 0.3  # seconds between progress messages to the extension

# yt-dlp prints one of these per progress update; unknown fields come out as "NA".
PROGRESS_TEMPLATE = (
    "download:@@progress %(progress.status)s|%(progress.downloaded_bytes)s|"
    "%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|"
    "%(progress.speed)s|%(progress.eta)s"
)
LOG_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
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
        return json.loads(sys.stdin.buffer.read(length).decode("utf-8"))

    def send(self, message):
        data = json.dumps(message).encode("utf-8")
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
            except (OSError, ValueError):
                pass
            self.closed.set()

        threading.Thread(target=run, daemon=True).start()


def downloads_dir():
    override = os.environ.get("YTDLP_BRIDGE_DOWNLOAD_DIR")  # used by the tests
    if override:
        return Path(override)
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


def valid_url(url):
    if not isinstance(url, str) or len(url) > 8192:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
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
        return float(text)
    except ValueError:
        return None


def parse_progress(line):
    fields = line[len("@@progress "):].split("|")
    status, done, total, estimate, speed, eta = (fields + ["NA"] * 6)[:6]
    done, total = number(done), number(total) or number(estimate)
    percent = round(done / total * 100, 1) if done is not None and total else None
    return {
        "status": status,
        "percent": 100.0 if status == "finished" else percent,
        "downloaded": done,
        "total": total,
        "speed": number(speed),
        "eta": number(eta),
    }


def download(channel, url):
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        channel.send({"type": "done", "ok": False, "error": "yt-dlp was not found on PATH."})
        return

    folder = downloads_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log_id, log_path = new_log()
    cmd = [
        ytdlp,
        "--newline",
        "--encoding", "utf-8",  # otherwise non-Latin titles are dropped from the output
        "--no-playlist",  # a watch URL with &list= gets the video, not the whole playlist
        "--progress-template", PROGRESS_TEMPLATE,
        "--print", "before_dl:@@title %(title)s",
        "--print", "after_move:@@file %(filepath)s",
        "--no-quiet",  # --print switches quiet mode on; keep the full log
        "--",  # so the URL can never be read as an option
        url,
    ]
    # yt-dlp gets its own hidden console, which ffmpeg and deno inherit, so no window flashes.
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = SW_HIDE
    # cwd decides where files land, unless the yt-dlp config sets -P or an absolute -o.
    with log_path.open("wb") as out:
        out.write(f"[bridge] url: {url}\n[bridge] folder: {folder}\n".encode("utf-8"))
        out.write(f"[bridge] command: {subprocess.list2cmdline(cmd)}\n".encode("utf-8"))
        out.flush()
        proc = subprocess.Popen(
            cmd,
            cwd=folder,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NEW_CONSOLE,
            startupinfo=startup,
        )
    log(f"started yt-dlp pid={proc.pid} log={log_path.name} url={url}")
    channel.send({"type": "started", "id": log_id, "log": str(log_path)})
    follow(channel, proc, log_path)


def follow(channel, proc, log_path):
    """Pass yt-dlp's progress from its log to the extension until yt-dlp exits."""
    state = {"file": None, "error": None, "last_progress": 0.0}

    def handle(line):
        if line.startswith("@@progress "):
            progress = parse_progress(line)
            now = time.monotonic()
            if progress["status"] != "downloading" or now - state["last_progress"] >= PROGRESS_INTERVAL:
                state["last_progress"] = now
                channel.send({"type": "progress", **progress})
        elif line.startswith("@@title "):
            channel.send({"type": "title", "title": line[len("@@title "):]})
        elif line.startswith("@@file "):
            state["file"] = line[len("@@file "):]
        elif line.startswith("ERROR:"):
            state["error"] = line[len("ERROR:"):].strip()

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


def open_log(channel, log_id):
    path = LOG_DIR / f"{log_id}.log"
    if isinstance(log_id, str) and LOG_ID.match(log_id) and path.is_file():
        os.startfile(path)
        channel.send({"ok": True})
    else:
        channel.send({"ok": False, "error": "No such log."})


def show_file(channel, path):
    path = Path(path) if isinstance(path, str) else None
    if path and path.is_absolute() and path.is_file():
        subprocess.Popen(f'explorer /select,"{path}"')
        channel.send({"ok": True})
    else:
        channel.send({"ok": False, "error": "No such file."})


def main():
    channel = Channel()
    try:
        request = channel.read()
        if request is None:
            return
        kind = request.get("type")
        if kind == "download":
            url = request.get("url")
            if not valid_url(url):
                channel.send({"type": "done", "ok": False, "error": f"Not an http(s) URL: {str(url)[:200]}"})
                return
            channel.watch_for_disconnect()
            download(channel, url)
        elif kind == "open_log":
            open_log(channel, request.get("id"))
        elif kind == "show_file":
            show_file(channel, request.get("path"))
        else:
            channel.send({"ok": False, "error": f"Unknown request type: {kind!r}"})
    except Exception:
        log("crashed:\n" + traceback.format_exc())
        channel.send({"type": "done", "ok": False, "error": f"The helper crashed. See {HOST_LOG}"})


if __name__ == "__main__":
    main()
