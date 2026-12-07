"""Shared by test_security.py and test_cancel.py: paths, PASS/FAIL output, and talking to
host.py the way Chrome does (a 4-byte length, then JSON, on stdin/stdout)."""

import json
import os
import struct
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
HOST_PY = TESTS.parent / "host" / "host.py"
WORK = TESTS / ".work"
BASE = "http://127.0.0.1:8765"  # tests/serve.py, started by run.py
DATA_DIR = Path(os.environ["LOCALAPPDATA"]) / "yt-dlp-bridge"

failures = 0


def check(name, ok, detail=""):
    global failures
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""), flush=True)
    failures += not ok


def finish():
    print(f"\n{failures} check(s) failed" if failures else "\nall checks passed")
    sys.exit(1 if failures else 0)


def folder(*parts):
    path = WORK.joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def frame(message):
    data = json.dumps(message).encode()
    return struct.pack("=I", len(data)) + data


def start_host(env=None):
    return subprocess.Popen([sys.executable, str(HOST_PY)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)


def read_message(proc):
    header = proc.stdout.read(4)
    if len(header) < 4:
        return None
    return json.loads(proc.stdout.read(struct.unpack("=I", header)[0]))


def talk(raw, env=None, close_input=False):
    """Send raw bytes to a fresh host.py and collect its messages until a final one.
    close_input ends stdin right away, as when Chrome goes away. Returns (messages, exit code, stderr)."""
    proc = start_host(env)
    proc.stdin.write(raw)
    proc.stdin.flush()
    if close_input:
        proc.stdin.close()
    messages = []
    while (message := read_message(proc)) is not None:
        messages.append(message)
        if message.get("type") == "done" or ("ok" in message and "type" not in message):
            break
    if not close_input:
        proc.stdin.close()
    proc.wait(15)
    return messages, proc.returncode, proc.stderr.read().decode("utf-8", "replace").strip()


def log_of(messages):
    """The per-download log of a download's messages, or ''."""
    started = next((m for m in messages if m.get("type") == "started"), None)
    return Path(started["log"]).read_text("utf-8") if started else ""


def command_line(messages):
    return next((line for line in log_of(messages).splitlines() if line.startswith("[bridge] command")), "")
