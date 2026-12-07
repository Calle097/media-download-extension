"""Security checks on host.py. Each section names the finding from the security review it guards
against (README, "Security")."""

import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from common import BASE, DATA_DIR, WORK, check, command_line, finish, folder, frame, log_of, talk


def download(url, name, env=None):
    return talk(frame({"type": "download", "url": url, "folder": str(folder(name))}), env=env)


# A .bat/.cmd yt-dlp: cmd.exe would run "&..." in a URL. The fake yt-dlp.cmd notes if it ever runs,
# and the injected command would write INJECTED.txt into yt-dlp's working folder.
shim = Path(tempfile.mkdtemp(dir=folder()))
(shim / "yt-dlp.cmd").write_text('@echo off\r\necho ran>"%~dp0ran.txt"\r\n')
injected = DATA_DIR / "INJECTED.txt"
injected.unlink(missing_ok=True)
evil = f"{BASE}/a.webm?x=1&echo,INJECTED>INJECTED.txt"
system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
msgs, _, _ = download(evil, "cmd-only", env=dict(os.environ, PATH=f"{shim};{system32}"))
check("only a .cmd yt-dlp on PATH: refused", "only yt-dlp.exe is supported" in (msgs[-1].get("error") or ""), msgs[-1].get("error"))
msgs, _, _ = download(evil, "cmd-first", env=dict(os.environ, PATH=f"{shim};{os.environ['PATH']}"))
time.sleep(1)
check("a .cmd earlier on PATH than yt-dlp.exe: the .exe is used", not (shim / "ran.txt").exists() and "yt-dlp.exe" in log_of(msgs).lower())
check("no command ran from the URL", not injected.exists())
check("the URL is not on yt-dlp's command line", command_line(msgs) and evil not in command_line(msgs))

# yt-dlp.conf next to downloads is ignored; %APPDATA%\yt-dlp\config.txt is still loaded
conf_folder = folder("conf")
(conf_folder / "yt-dlp.conf").write_text('-o "CONFIG-WAS-LOADED.%(ext)s"\n')
msgs, _, _ = talk(frame({"type": "download", "url": f"{BASE}/conf.webm", "folder": str(conf_folder)}))
check("yt-dlp.conf in the download folder is ignored", msgs[-1].get("ok") and "CONFIG-WAS-LOADED" not in (msgs[-1].get("file") or ""), msgs[-1].get("file"))
appdata = folder("appdata", "yt-dlp").parent
(appdata / "yt-dlp" / "config.txt").write_text('-o "USERCONF %(title)s.%(ext)s"\n')
msgs, _, _ = talk(frame({"type": "download", "url": f"{BASE}/user.webm", "folder": str(conf_folder)}),
                  env=dict(os.environ, APPDATA=str(appdata)))
check("%APPDATA%\\yt-dlp\\config.txt is still loaded", Path(msgs[-1].get("file") or "x").name.startswith("USERCONF"), msgs[-1].get("file"))

# Programs in a download folder are never picked up: tools by full path, config ignored
cmd = command_line(msgs)
check("config files ignored", "--ignore-config" in cmd)
ffmpeg, deno = shutil.which("ffmpeg.exe"), shutil.which("deno.exe")
check("ffmpeg passed by full path", subprocess.list2cmdline(["--ffmpeg-location", ffmpeg]) in cmd)
if deno:
    check("deno passed by full path", subprocess.list2cmdline(["--js-runtimes", f"deno:{deno}"]) in cmd)
else:
    print("SKIP  deno passed by full path (deno isn't installed)")

# Remote text can't fake the helper's lines: a fresh marker per download
marker = lambda msgs: (re.search(r"before_dl:(@@[0-9a-f]+)", log_of(msgs)) or [None, ""])[1]
first, second = download(f"{BASE}/m1.webm", "marker")[0], download(f"{BASE}/m2.webm", "marker")[0]
check("the marker differs between downloads", marker(first) and marker(second) and marker(first) != marker(second))

# "Show in folder" never touches a network or device path
for path in [r"\\127.0.0.1\c$\Windows\win.ini", r"\\?\C:\Windows\win.ini", r"\\.\C:\Windows\win.ini", r"Windows\win.ini"]:
    started = time.time()
    msgs, _, _ = talk(frame({"type": "show_file", "path": path}))
    check(f"show_file refuses {path}", msgs and not msgs[-1]["ok"] and "local drive" in msgs[-1]["error"], f"{time.time() - started:.1f}s")

# Bad input gets "Bad request." and a clean exit
bad_messages = {
    "invalid JSON": struct.pack("=I", 5) + b"{oops",
    "JSON array": frame([1, 2]),
    "short body": struct.pack("=I", 100) + b'{"a":',
    "huge length": struct.pack("=I", 0xFFFFFFF0),
    "bad UTF-8": struct.pack("=I", 2) + b"\xff\xfe",
}
for name, raw in bad_messages.items():
    msgs, code, err = talk(raw, close_input=True)
    check(f"bad message ({name}): 'Bad request.', clean exit", msgs and msgs[-1].get("error") == "Bad request." and code == 0 and not err, f"code={code} {err[:80]}")
msgs, _, _ = talk(frame({"type": "open_log", "id": "20261207-194053-97448f\n"}))
check("open_log refuses an id with a trailing newline", msgs and not msgs[-1]["ok"])
for url in [f"{BASE}/ü.webm", "javascript:alert(1)", "file:///C:/Windows/win.ini"]:
    msgs, _, _ = talk(frame({"type": "download", "url": url}))
    check(f"URL refused: {url}", msgs and "Not an http(s) URL" in (msgs[-1].get("error") or ""))

# Normal operation still works
msgs, code, err = download(f"{BASE}/clean.webm", "clean")
check("a download ends with exit code 0, no 'Fatal Python error'", msgs[-1].get("ok") and code == 0 and "Fatal" not in err, f"code={code} {err[:80]}")
msgs, _, _ = talk(frame({"type": "check"}))
check("check reports yt-dlp.exe and ffmpeg", msgs and (msgs[-1].get("ytdlp") or "").lower().endswith("yt-dlp.exe") and msgs[-1].get("ffmpeg"))

finish()
