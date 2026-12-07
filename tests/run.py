"""Runs every test suite: python tests/run.py

Needs what the extension needs (README, "Requirements"), the helper registered from
this repo (host\\install.ps1), Node.js, and `npm install` run once in this folder.

While it runs, host/host.py gets a test hook (the folder dialog answers from a file
instead of opening); it is always put back, even when a suite fails or you press Ctrl+C.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
import winreg
from pathlib import Path

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
WORK = TESTS / ".work"  # samples, downloads, Chrome profiles; deleted afterwards
HOST_PY = REPO / "host" / "host.py"
SAMPLE = WORK / "sample.webm"
LOG_DIR = Path(os.environ["LOCALAPPDATA"]) / "yt-dlp-bridge" / "logs"
PORT = 8765  # the local test server; the suites use http://127.0.0.1:8765
COOKIES_PORT = 8766  # test_cookies.py's own server

HOOK_ANCHOR = "    chosen = ask_for_folder(initial, title)"
HOOK = [
    '    answer = os.environ.get("YTDLP_BRIDGE_TEST_PICK_FILE")  # added by tests/run.py for the run only',
    '    chosen = Path(answer).read_text(encoding="utf-8").strip() if answer else ask_for_folder(initial, title)',
]
SUITES = [
    ("security", [sys.executable, "test_security.py"]),
    ("cancel", [sys.executable, "test_cancel.py"]),
    ("cookies", [sys.executable, "test_cookies.py"]),
    ("sites", ["node", "test_sites.js"]),
    ("chrome", ["node", "e2e.js"]),
]


def stop(message):
    sys.exit(f"Can't run the tests: {message}")


def preflight():
    key_path = r"Software\Google\Chrome\NativeMessagingHosts\local.ytdlp_bridge"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            registered = Path(winreg.QueryValue(key, None))
    except OSError:
        stop("the helper isn't registered. Run host\\install.ps1 first.")
    if registered.resolve() != (REPO / "host" / "local.ytdlp_bridge.json").resolve():
        stop(f"the registered helper is {registered}. Run host\\install.ps1 from this repo.")
    for tool in ("yt-dlp.exe", "ffmpeg.exe", "node.exe"):
        if not shutil.which(tool):
            stop(f"{tool} is not on PATH.")
    if subprocess.run(["node", "-e", "require.resolve('puppeteer-core')"], cwd=TESTS, capture_output=True).returncode:
        stop("puppeteer-core is missing. Run `npm install` in the tests folder once.")
    if "YTDLP_BRIDGE_TEST_PICK_FILE" in HOST_PY.read_text(encoding="utf-8"):
        stop("host/host.py still has the test hook from an interrupted run. Restore it: git checkout host/host.py")
    for port in (PORT, COOKIES_PORT):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                stop(f"port {port} is already in use.")


def make_sample():
    """An 8-second test pattern with a tone, about 450 KB: big enough to watch progress at the
    test server's slow speed, and no third-party video in the repo."""
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=8:size=320x240:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
        "-c:v", "libvpx-vp9", "-b:v", "400k", "-c:a", "libopus", "-b:a", "64k", "-shortest", str(SAMPLE),
    ], check=True)


def add_hook(text):
    newline = "\r\n" if "\r\n" in text else "\n"
    if text.count(HOOK_ANCHOR + newline) != 1:
        stop("host/host.py has changed: update HOOK_ANCHOR in tests/run.py.")
    return text.replace(HOOK_ANCHOR + newline, newline.join(HOOK) + newline)


def remove_test_logs():
    for log in LOG_DIR.glob("*.log"):
        try:
            with log.open(encoding="utf-8", errors="replace") as f:
                ours = f.readline().startswith(f"[bridge] url: http://127.0.0.1:{PORT}/")
            if ours:
                log.unlink()
        except OSError:
            pass


def main():
    preflight()
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir()
    make_sample()
    original = HOST_PY.read_bytes()
    server = subprocess.Popen([sys.executable, str(TESTS / "serve.py"), str(SAMPLE), str(PORT)])
    results = {}
    try:
        HOST_PY.write_bytes(add_hook(original.decode("utf-8")).encode("utf-8"))
        time.sleep(1)  # let the server start
        for name, cmd in SUITES:
            print(f"\n=== {name} ===", flush=True)
            results[name] = subprocess.run(cmd, cwd=TESTS).returncode
    finally:
        HOST_PY.write_bytes(original)
        server.terminate()
        remove_test_logs()
        shutil.rmtree(WORK, ignore_errors=True)
    print("\n=== summary ===")
    for name, code in results.items():
        print(f"{name:10} {'passed' if code == 0 else 'FAILED'}")
    sys.exit(0 if results and all(code == 0 for code in results.values()) else 1)


if __name__ == "__main__":
    main()
