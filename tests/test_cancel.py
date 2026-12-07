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


# partial_files(): only the exact files yt-dlp reported writing (plus their partial forms)
spec = importlib.util.spec_from_file_location("host", HOST_PY)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


def leftovers_of(target, written, since):
    return {f.name for f in host.partial_files(str(target), [str(w) for w in written], since)}


names = folder("names")
x = "Sample video [abc123]"
existed = names / f"{x}.f137.mp4.ytdl"
existed.write_bytes(b"x")  # created before the download "started"
time.sleep(3)
since = time.time()
target = names / f"{x}.mkv"
written = [names / f"{x}.f137.mp4", names / f"{x}.f251.webm", names / f"{x}.fdash-video=400.mp4",
           Path(r"C:\elsewhere") / f"{x}.f999.mp4"]  # the last one was written in another folder
leftovers = [
    f"{x}.f137.mp4", f"{x}.f251.webm.part", f"{x}.f251.webm.part-Frag3", f"{x}.f251.webm.part-Frag3.part",
    f"{x}.f251.webm.ytdl", f"{x}.fdash-video=400.mp4.part", f"{x}.temp.mkv", f"{x}.mkv.part",
]
keep = [
    f"{x}.mkv",  # the finished target
    f"{x}.f140.m4a.part",  # a stream yt-dlp never reported
    f"{x}.f999.mp4",  # same name as a stream written elsewhere
    "Other video [xyz].mkv.part", f"{x} (2).mkv.part", f"{x}.mkv.part.txt", "notes.txt",
]
for name in leftovers + keep:
    (names / name).write_bytes(b"x")
os.utime(names / f"{x}.f137.mp4", (since - 86400, since - 86400))  # an old modification time, as with --mtime
found = leftovers_of(target, written, since)
check("partial_files finds every leftover", set(leftovers) <= found, sorted(set(leftovers) - found))
wrong = found & set(keep + [existed.name])
check("partial_files spares the target, unreported files, other folders' names and older files", not wrong, sorted(wrong))
check("partial_files refuses a network target", host.partial_files(r"\\server\share\x.webm", [], 0) == [])

# With a title-only template, "Interview" and "Interview.final" share a prefix: still no overlap
titles = folder("titles")
since = time.time()
others = ["Interview.final.mp4", "Interview.final.mp4.part", "Interview.final.f137.mp4", "Interview.final.temp.mp4"]
for name in others:
    (titles / name).write_bytes(b"x")
found = leftovers_of(titles / "Interview.mp4", [titles / "Interview.f137.mp4", titles / "Interview.f140.m4a"], since)
check("cancelling 'Interview' never touches 'Interview.final' files", not found, sorted(found))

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


# Files this run was seen downloading go whatever their age: a resumed .part is older than the run,
# and Windows gives a file re-created within 15 s of a deletion the old creation time.
resumed = folder("resumed")
y = "Retried video [def456]"
old_part, old_ytdl = resumed / f"{y}.f399.mp4.part", resumed / f"{y}.f137.mp4.ytdl"
old_part.write_bytes(b"x")  # from an earlier, stopped attempt
old_ytdl.write_bytes(b"x")  # some other run's, never downloaded in this one
time.sleep(3)
since = time.time()
found = {f.name for f in host.partial_files(str(resumed / f"{y}.mkv"), [str(resumed / f"{y}.f399.mp4"), str(resumed / f"{y}.f137.mp4")],
                                            since, downloaded=[str(resumed / f"{y}.f399.mp4")])}
check("an older .part this run downloaded into is found", old_part.name in found, sorted(found))
check("an older file this run never downloaded into is still spared", old_ytdl.name not in found, sorted(found))


def download_then_cancel(url, into, run_for=0):
    """Start a download, cancel it run_for seconds after its first progress; the 'done' message."""
    proc = start_host()
    proc.stdin.write(frame({"type": "download", "url": url, "folder": str(into)}))
    proc.stdin.flush()
    while (message := read_message(proc)) and message.get("type") != "progress":
        pass
    time.sleep(run_for)
    proc.stdin.write(frame({"type": "cancel"}))
    proc.stdin.flush()
    while (message := read_message(proc)) and message.get("type") != "done":
        pass
    proc.stdin.close()
    proc.wait(10)
    return message


# A .part left by an earlier attempt, which this download resumes
again = folder("resume-cancel")
(again / "slow-resume [slow-resume].webm.part").write_bytes(b"\0" * 20_000)
time.sleep(3)
done = download_then_cancel(f"{BASE}/slow-resume.webm", again)
left = [f.name for f in again.iterdir()]
check("cancel after resuming an older .part: nothing left", done.get("cancelled") and left == [], left)

# A quick retry: cancel, start again at once, cancel again. The first attempt runs a few seconds,
# so the new .part's borrowed creation time is clearly older than the second attempt.
retry = folder("retry-cancel")
first = download_then_cancel(f"{BASE}/slow-retry.webm", retry, run_for=4)
second = download_then_cancel(f"{BASE}/slow-retry.webm", retry)
left = [f.name for f in retry.iterdir()]
check("cancel, retry at once, cancel: nothing left", first.get("cancelled") and second.get("cancelled") and left == [], left)

finish()
