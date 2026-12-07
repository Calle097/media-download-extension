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
    and exits. While it runs, the extension may send {"type": "cancel"} on the same port:
    yt-dlp and everything it started are stopped, its partial files are deleted, and the
    answer is {"type": "done", "ok": false, "cancelled": true, "error": "Cancelled."}.
    If the extension goes away instead (Chrome closed, extension reloaded), the helper
    exits early and yt-dlp keeps running; its log is still written.
  {"type": "check"}                   which tools were found (for the setup indicator)
  {"type": "pick_folder", "initial": ..., "title": ...}
      shows a folder dialog; answers {"ok": true, "folder": path, or null if cancelled}
  {"type": "open_log", "id": ...}     opens that download's log; answers {"ok": ...}
  {"type": "show_file", "path": ...}  selects the file in Explorer; answers {"ok": ...}

Why yt-dlp is started the way it is: README, "Security".
"""

import ctypes
import json
import math
import os
import platform
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
from ctypes import wintypes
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

# One progress line: numbers yt-dlp doesn't know come out as "NA". The last field is the file
# being written, as JSON; a Windows file name can't contain "|".
PROGRESS_FIELDS = (
    "%(progress.status)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
    "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s|%(progress.filename)j"
)
LOG_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
LOCAL_DRIVE = re.compile(r"[A-Za-z]:")
FOLDERID_DOWNLOADS = uuid.UUID("374DE290-123F-4565-9164-39C4925E467B")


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
        self.cancel = threading.Event()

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

    def listen(self):
        """In the background: set `cancel` on a cancel request, `closed` when Chrome closes the pipe."""

        def run():
            try:
                while (message := self.read()) is not None:
                    if isinstance(message, dict) and message.get("type") == "cancel":
                        self.cancel.set()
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
    """fields: status, downloaded, total, estimated total, speed and ETA, as yt-dlp printed them."""
    status, downloaded, total, estimate, speed, eta = (list(fields) + ["NA"] * 6)[:6]
    downloaded, total = number(downloaded), number(total) or number(estimate)
    percent = round(downloaded / total * 100, 1) if downloaded is not None and total else None
    return {
        "status": status[:20],
        "percent": 100.0 if status == "finished" else percent,
        "downloaded": downloaded,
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
        "--encoding", "utf-8",  # the log is read back as UTF-8 (ERROR: lines, file names)
        "--no-playlist",  # a watch URL with &list= gets the video, not the whole playlist
        "--progress-template", f"download:{marker}progress {PROGRESS_FIELDS}",
        "--print", f"before_dl:{marker}title %(title)j",
        "--print", f"before_dl:{marker}target %(filename)j",  # where it will be saved; for cancel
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

    log_id, log_path = new_log()  # also creates DATA_DIR, yt-dlp's working folder
    marker = f"@@{secrets.token_hex(8)} "  # unguessable, so remote text can't fake our lines
    cmd = build_command(ytdlp, folder, marker)
    # yt-dlp gets its own hidden console, which ffmpeg and deno inherit, so no window flashes.
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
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
            creationflags=subprocess.CREATE_NEW_CONSOLE,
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


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
    ]


def child_processes(pid):
    """(pid, exe name) of every process whose parent is pid."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return []
    try:
        entry = PROCESSENTRY32W(dwSize=ctypes.sizeof(PROCESSENTRY32W))
        found, more = [], kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.th32ParentProcessID == pid:
                found.append((entry.th32ProcessID, entry.szExeFile))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return found
    finally:
        kernel32.CloseHandle(snapshot)


def stop(proc):
    """End yt-dlp and everything it started (ffmpeg, deno).

    yt-dlp.exe is a launcher: it unpacks itself to %TEMP% and runs a copy of itself, then
    deletes the unpacked files when that copy exits. So the copy's process tree is ended and
    the launcher left to finish; ending the launcher itself would leave tens of MB behind.
    Its console host is spared too, since closing the console would end the launcher as well."""
    taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"

    def end_tree(pid):
        subprocess.run(
            [str(taskkill), "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    children = [pid for pid, name in child_processes(proc.pid) if name.lower() != "conhost.exe"]
    for pid in children:
        end_tree(pid)
    try:
        if not children:
            raise subprocess.TimeoutExpired(proc.args, 0)  # nothing to wait for: not a launcher
        proc.wait(10)
    except subprocess.TimeoutExpired:
        end_tree(proc.pid)
        proc.wait(10)


def partial_files(target, written, since):
    """The files a stopped download leaves behind, by exact name. `written` holds the files
    yt-dlp reported writing; with a video+audio pair those are its two streams (X.f137.mp4,
    X.f251.webm), and the target is X.mkv. Found are those files and the target with a .part,
    .ytdl or fragment suffix, finished streams, and the merge's X.temp.mkv. Never the target
    itself, and only files in the target's folder created since `since`."""
    if not target or not is_local_path(target):
        return []
    target = Path(target)
    folder = os.path.normcase(target.parent)
    streams = {Path(p).name for p in written if os.path.normcase(Path(p).parent) == folder} - {target.name}
    finished = streams | {f"{target.stem}.temp{target.suffix}"}
    in_progress = re.compile("|".join(
        re.escape(name) + r"(\.part(-Frag\d+)?(\.part)?|\.ytdl)" for name in streams | {target.name}
    ))
    try:
        candidates = list(target.parent.iterdir())
    except OSError:
        return []
    found = []
    for f in candidates:
        if f.name not in finished and not in_progress.fullmatch(f.name):
            continue
        try:
            info = f.stat()
        except OSError:
            continue  # already gone
        # Creation time: a rename from .part keeps it, and yt-dlp's --mtime doesn't change it.
        created = getattr(info, "st_birthtime", info.st_ctime)
        if stat.S_ISREG(info.st_mode) and created >= since - 2:
            found.append(f)
    return found


def remove_partial_files(target, written, since):
    """Delete a stopped download's partial files; returns how many. A file can stay locked
    for a moment after its process has ended, so each is tried a few times."""
    removed = 0
    for leftover in partial_files(target, written, since):
        for _ in range(5):
            try:
                leftover.unlink()
                removed += 1
                break
            except FileNotFoundError:
                break
            except OSError:
                time.sleep(0.3)
    return removed


def follow(channel, proc, log_path, marker):
    """Pass yt-dlp's progress from its log to the extension until yt-dlp exits, the extension
    goes away, or the extension cancels (then yt-dlp is stopped and its partial files deleted)."""
    state = {"file": None, "target": None, "written": set(), "error": None, "last_progress": 0.0}
    started = time.time()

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
            fields = value.split("|", 6)
            if len(fields) == 7 and (name := decoded(fields[6])):
                state["written"].add(name)
            progress = parse_progress(fields[:6])
            now = time.monotonic()
            if progress["status"] != "downloading" or now - state["last_progress"] >= PROGRESS_INTERVAL:
                state["last_progress"] = now
                channel.send({"type": "progress", **progress})
        elif kind == "title":
            title = decoded(value)
            if title is not None:
                channel.send({"type": "title", "title": clip(title)})
        elif kind == "target":
            state["target"] = decoded(value)
        elif kind == "file":
            state["file"] = decoded(value)

    pending = ""
    with log_path.open("r", encoding="utf-8", errors="replace", newline="") as f:

        def read_new(final):
            nonlocal pending
            chunk = f.read()
            pending += chunk
            *lines, pending = pending.split("\n")
            if final:
                lines.append(pending)
                pending = ""
            for line in lines:
                if line:
                    handle(line.rstrip("\r"))
            return chunk

        while not channel.closed.is_set():
            if channel.cancel.is_set():
                stop(proc)
                read_new(final=True)  # it may have reported more files since the last read
                removed = remove_partial_files(state["target"], state["written"], started)
                log(f"cancelled yt-dlp pid={proc.pid}, removed {removed} partial file(s) ({log_path.name})")
                channel.send({"type": "done", "ok": False, "cancelled": True, "error": "Cancelled."})
                return
            exited = proc.poll() is not None  # checked before reading, so its last output is read
            chunk = read_new(final=exited)
            if exited:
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
        usable = isinstance(initial, str) and is_local_path(initial) and Path(initial).is_dir()
        start = initial if usable else str(downloads_dir())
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
            channel.listen()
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
    # Skip interpreter shutdown: the listen() thread may still be blocked reading stdin,
    # which makes Python abort with "could not acquire lock" instead of exiting cleanly.
    sys.stdout.flush()
    os._exit(0)
