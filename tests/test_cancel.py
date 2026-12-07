"""Cancel and partial-file cleanup in host.py."""

import importlib.util
import os
import re
import subprocess
import time
from pathlib import Path

from common import BASE, DATA_DIR, HOST_PY, check, finish, folder, frame, read_message, start_host


def running(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


# partial_files() on realistic names
spec = importlib.util.spec_from_file_location("host", HOST_PY)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
names = folder("names")
stem = "Sample video [abc123]"
existed = names / f"{stem}.f140.m4a.part"
existed.write_bytes(b"x")  # created before the download "started"
time.sleep(3)
since = time.time()
leftovers = [
    f"{stem}.webm.part", f"{stem}.f251.webm", f"{stem}.f395.mp4.part", f"{stem}.f395.mp4.part-Frag3",
    f"{stem}.f395.mp4.part-Frag3.part", f"{stem}.f395.mp4.ytdl", f"{stem}.temp.webm", f"{stem}.f399-1.mp4",
    f"{stem}.fdash-video=400.mp4.part", f"{stem}.fhls-2.5M.mp4",
]
keep = [f"{stem}.webm", "Other video [xyz].webm.part", f"{stem} (2).webm.part", f"{stem}.webm.part.txt", "notes.txt"]
for name in leftovers + keep:
    (names / name).write_bytes(b"x")
os.utime(names / f"{stem}.f251.webm", (since - 86400, since - 86400))  # an old modification time, as with --mtime
found = {f.name for f in host.partial_files(str(names / f"{stem}.webm"), since)}
check("partial_files finds every leftover", set(leftovers) <= found, sorted(set(leftovers) - found))
wrong = found & set(keep + [existed.name])
check("partial_files spares the finished file, other downloads and older files", not wrong, sorted(wrong))
check("partial_files refuses a network target", host.partial_files(r"\\server\share\x.webm", 0) == [])

# Cancel a running download
target_folder = folder("cancel")
temp = Path(os.environ["TEMP"])
unpacked_before = {p.name for p in temp.glob("_MEI*")}
proc = start_host()
proc.stdin.write(frame({"type": "download", "url": f"{BASE}/slow-cancel.webm", "folder": str(target_folder)}))
proc.stdin.flush()
started = None
while (message := read_message(proc)) and message.get("type") != "progress":
    started = started or (message if message.get("type") == "started" else None)
host_log = (DATA_DIR / "host.log").read_text("utf-8")
pid = int(re.search(rf"started yt-dlp pid=(\d+) log={re.escape(Path(started['log']).name)}", host_log).group(1))
partial = [f.name for f in target_folder.iterdir()]
check("the download is running, with a .part file", running(pid) and any(n.endswith(".part") for n in partial), partial)
asked = time.time()
proc.stdin.write(frame({"type": "cancel"}))
proc.stdin.flush()
while (message := read_message(proc)) and message.get("type") != "done":
    pass
took = time.time() - asked
proc.stdin.close()
proc.wait(10)
err = proc.stderr.read().decode(errors="replace")
check("the answer says cancelled", message == {"type": "done", "ok": False, "cancelled": True, "error": "Cancelled."}, f"{took:.1f}s")
check("cancel takes under 5 s", took < 5, f"{took:.1f}s")
time.sleep(0.5)
check("yt-dlp is gone", not running(pid), f"pid {pid}")
left = [f.name for f in target_folder.iterdir()]
check("no partial or finished file is left", left == [], left)
time.sleep(2)
unpacked_left = {p.name for p in temp.glob("_MEI*")} - unpacked_before
check("yt-dlp removed its unpacked copy from %TEMP%", not unpacked_left, sorted(unpacked_left))
check("the helper exits cleanly", proc.returncode == 0 and "Fatal" not in err, f"code={proc.returncode} {err[:80]}")

finish()
