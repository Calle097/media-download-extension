"""Logged-in sites, the helper's side: which cookies reach yt-dlp, and that their file is deleted
as soon as yt-dlp has read it, again when yt-dlp writes it back as it exits, on cancel, when
Chrome goes away, and by the next helper after a crash. Also which errors count as "needs an
account".

yt-dlp reaches this file's own server through --proxy (set in a throwaway
%APPDATA%\\yt-dlp\\config.txt), so it can ask for http://www.example.test/... and cookie domains
work as on a real site. %LOCALAPPDATA% points into tests\\.work as well, so the real logs and
cookie folder aren't touched.
"""

import http.server
import importlib.util
import json
import os
import queue
import shutil
import struct
import threading
import time
import urllib.parse
from pathlib import Path

from common import HOST_PY, WORK, check, finish, start_host

PORT = 8766  # COOKIES_PORT in run.py
SAMPLE = (WORK / "sample.webm").read_bytes()  # made by run.py
SLOW_RATE = 60_000  # bytes per second for /slow...: a few seconds per download
HERE = WORK / "cookies"
shutil.rmtree(HERE, ignore_errors=True)
LOCAL, APPDATA, DL = HERE / "localappdata", HERE / "appdata", HERE / "downloads"
for d in (LOCAL, APPDATA / "yt-dlp", DL):
    d.mkdir(parents=True)
(APPDATA / "yt-dlp" / "config.txt").write_text(f"--proxy http://127.0.0.1:{PORT}\n")
COOKIE_DIR = LOCAL / "yt-dlp-bridge" / "cookies"
ENV = dict(os.environ, LOCALAPPDATA=str(LOCAL), APPDATA=str(APPDATA))


# --- the server: records the cookies of every request --------------------------------------------
requests = []  # {path, header, cookies: set of names}
held_once = set()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.reply(True)

    def do_HEAD(self):
        self.reply(False)

    def reply(self, body):
        path = urllib.parse.urlsplit(self.path).path  # the proxy request has the whole address
        header = self.headers.get("Cookie") or ""
        requests.append({"path": path, "header": header,
                         "cookies": {kv.split("=")[0].strip() for kv in header.split(";") if kv.strip()}})
        if not path.endswith(".webm") or "missing" in path:
            self.send_error(404)
            return
        if path.startswith("/hold") and path not in held_once:
            held_once.add(path)
            time.sleep(3)  # yt-dlp has read the cookie file, but hasn't found the video yet
        self.send_response(200)
        self.send_header("Content-Type", "video/webm")
        self.send_header("Content-Length", str(len(SAMPLE)))
        self.end_headers()
        if not body:
            return
        try:
            for i in range(0, len(SAMPLE), 8192):
                self.wfile.write(SAMPLE[i:i + 8192])
                if path.startswith("/slow"):
                    time.sleep(8192 / SLOW_RATE)
        except OSError:
            pass  # the client hung up, e.g. a cancelled download

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


threading.Thread(target=Server(("127.0.0.1", PORT), Handler).serve_forever, daemon=True).start()


# --- a helper process, read from in the background ------------------------------------------------
class Host:
    def __init__(self, request):
        self.proc = start_host(ENV)
        self.messages, self.q = [], queue.Queue()
        self.send(request)
        threading.Thread(target=self._read, daemon=True).start()

    def send(self, message):
        data = json.dumps(message).encode()
        self.proc.stdin.write(struct.pack("=I", len(data)) + data)
        self.proc.stdin.flush()

    def _read(self):
        while len(header := self.proc.stdout.read(4)) == 4:
            message = json.loads(self.proc.stdout.read(struct.unpack("=I", header)[0]))
            self.messages.append(message)
            self.q.put(message)
        self.q.put(None)

    def until(self, kind, timeout=60):
        """The first message of that type; None if the helper ended first."""
        deadline = time.monotonic() + timeout
        while (message := self.q.get(timeout=max(0.1, deadline - time.monotonic()))) is not None:
            if message.get("type") == kind:
                return message
        return None

    def log_text(self):
        started = next((m for m in self.messages if m.get("type") == "started"), None)
        return Path(started["log"]).read_text("utf-8") if started else ""


class Watch:
    """Notes every change in the cookie folder, looking every 10 ms."""

    def __init__(self):
        self.changes, self.running = [], True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        last = None
        while self.running:
            names = files_now()
            if names != last:
                self.changes.append((time.monotonic(), names))
                last = names
            time.sleep(0.01)

    def stop(self):
        time.sleep(0.05)
        self.running = False

    def lifetimes(self):
        """How long each cookie file was there, in seconds."""
        spans, since = [], None
        for at, names in self.changes:
            if names and since is None:
                since = at
            elif not names and since is not None:
                spans.append(round(at - since, 2))
                since = None
        return spans


def files_now():
    try:
        return sorted(p.name for p in COOKIE_DIR.iterdir())
    except OSError:
        return []


def cookie(domain, name, value, path="/", secure=False, http_only=False, expires=None):
    return {"domain": domain, "path": path, "secure": secure, "httpOnly": http_only,
            "expires": expires, "name": name, "value": value}


GOOD = [
    cookie("www.example.test", "sid", "VAL-sid-9q", http_only=True),  # this host only, HttpOnly, session
    cookie(".example.test", "dom", "VAL-dom-9q"),                      # the whole site
    cookie(".example.test", "exp", "VAL-exp-9q", expires=time.time() + 3600.5),
    cookie(".example.test", "sec", "VAL-sec-9q", secure=True),         # https only: not sent here
    cookie(".other.test", "other", "VAL-other-9q"),                    # another site: not sent
    cookie(".example.test", "deep", "VAL-deep-9q", path="/private"),   # another path: not sent
]
BAD = [  # each would break the cookies.txt format: left out
    cookie(".example.test", "tab", "a\tb"),
    cookie(".example.test", "new\nline", "v"),
    cookie("evil.test\n.example.test", "dom2", "v"),
    {"domain": ".example.test", "name": "nopath", "value": "v"},
    cookie(".example.test", "badexp", "v", expires="soon"),
    "not a cookie",
]
EXPECTED = {"sid", "dom", "exp"}
VALUES = [c["value"] for c in GOOD]


def download(path, cookies=None, extra=None):
    request = {"type": "download", "url": f"http://www.example.test/{path}", "folder": str(DL)}
    if cookies is not None:
        request["cookies"] = cookies
    return Host({**request, **(extra or {})})


def sent_to(path):
    return [r for r in requests if r["path"] == "/" + path]


def finished(host, timeout=60):
    done = host.until("done", timeout)
    host.proc.wait(15)
    return done or {}


# The right cookies arrive, and their file is gone early
watch = Watch()
h = download("slow-a.webm", GOOD + BAD)
h.until("title")
at_title = files_now()
done = finished(h)
watch.stop()
reqs = sent_to("slow-a.webm")
check("a download with cookies works", done.get("ok"), done)
check("every request had exactly the right cookies (this site, this path, not https-only)",
      len(reqs) >= 2 and all(r["cookies"] == EXPECTED for r in reqs), [sorted(r["cookies"]) for r in reqs])
check("the video request, after the file was deleted, had them too", reqs and reqs[-1]["cookies"] == EXPECTED)
check("the cookie file was deleted before the title arrived", at_title == [], at_title)
check("the cookie folder is empty at the end", files_now() == [], files_now())
lifetimes = watch.lifetimes()
check("the file was there twice, briefly: until read, and when written back at exit",
      len(lifetimes) in (1, 2) and lifetimes[0] < 5 and all(t < 1 for t in lifetimes[1:]), lifetimes)
log_text = h.log_text()
check("the log says how many cookies there were, never their values",
      "[bridge] cookies: 6 from Chrome" in log_text and not any(v in log_text for v in VALUES),
      [v for v in VALUES if v in log_text])
check("yt-dlp gets the file's path and the read marker", "--cookies" in log_text and "cookies-read" in log_text)

# The sweep: leftovers go, a file in use stays
h = download("hold-b.webm", GOOD)
deadline = time.monotonic() + 15
while not files_now() and time.monotonic() < deadline:
    time.sleep(0.01)
in_use = files_now()
try:
    os.remove(COOKIE_DIR / in_use[0])
    removed = True
except (OSError, IndexError):
    removed = False
check("a cookie file in use can't be deleted by another process", in_use and not removed, in_use)
Host({"type": "check"}).proc.wait(15)  # every helper sweeps as it starts
check("another helper's sweep leaves it alone", files_now() == in_use, files_now())
done = finished(h)
check("that download still got its cookies", done.get("ok") and sent_to("hold-b.webm")[-1]["cookies"] == EXPECTED)
check("and its file is gone afterwards", files_now() == [], files_now())
COOKIE_DIR.mkdir(parents=True, exist_ok=True)
(COOKIE_DIR / "0123456789abcdef.txt").write_text("# left behind by a power cut\n")
Host({"type": "check"}).proc.wait(15)
check("a leftover file is deleted by the next helper", files_now() == [], files_now())

# Cancel
h = download("slow-c.webm", GOOD)
h.until("progress")
h.send({"type": "cancel"})
done = finished(h, 30)
check("cancel with cookies: cancelled", done.get("cancelled"), done)
check("cancel: the cookie folder is empty", files_now() == [], files_now())
time.sleep(3)
check("cancel: still empty 3 s later (nothing written back)", files_now() == [], files_now())

# Chrome goes away mid-download
h = download("slow-d.webm", GOOD)
h.until("progress")
h.proc.stdin.close()
time.sleep(1.5)
check("Chrome gone: with cookies, the helper stays while yt-dlp runs", h.proc.poll() is None)
code = h.proc.wait(60)
check("Chrome gone: then it exits cleanly", code == 0, code)
check("Chrome gone: the video was saved", any(p.name.startswith("slow-d") for p in DL.iterdir()))
check("Chrome gone: the cookie folder is empty", files_now() == [], files_now())
h = download("slow-e.webm")
h.until("progress")
h.proc.stdin.close()
code = h.proc.wait(10)
check("Chrome gone, no cookies: the helper exits right away, as before", code == 0, code)
deadline = time.monotonic() + 30
saved = lambda: any(p.name.startswith("slow-e") and p.suffix == ".webm" for p in DL.iterdir())
while not saved() and time.monotonic() < deadline:
    time.sleep(0.2)
check("Chrome gone, no cookies: yt-dlp still finishes", saved())

# Failures and odd requests
done = finished(download("missing.webm", GOOD))
check("a failed download (404) with cookies leaves no file", not done.get("ok") and files_now() == [], (done, files_now()))
check("a 404 doesn't count as 'needs an account'", done.get("needs_login") is False, done.get("needs_login"))
h = download("plain-f.webm", [])
done = finished(h)
check("an empty cookie list: no --cookies, the log says 0",
      done.get("ok") and "--cookies" not in h.log_text() and "cookies: 0" in h.log_text())
h = download("plain-g.webm", BAD)
done = finished(h)
check("only unusable cookies: no --cookies, and no request got any",
      done.get("ok") and "--cookies" not in h.log_text() and all(not r["header"] for r in sent_to("plain-g.webm")))
h = download("plain-h.webm")
done = finished(h)
check("no cookies at all: as before", done.get("ok") and "--cookies" not in h.log_text() and "[bridge] cookies" not in h.log_text())
done = finished(download("plain-i.webm", extra={"cookies": "sid=1"}))
check("cookies that aren't a list: 'Bad request.'", done.get("error") == "Bad request.", done)

# Which errors count as "needs an account": follow() reads a made-up log
os.environ.update(LOCALAPPDATA=str(LOCAL), APPDATA=str(APPDATA))
spec = importlib.util.spec_from_file_location("host", HOST_PY)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)


class FakeChannel:
    def __init__(self):
        self.closed, self.cancel, self.sent = threading.Event(), threading.Event(), []

    def send(self, message):
        self.sent.append(message)


class FakeProc:
    pid, returncode = 0, 1

    def poll(self):
        return 1


HINT = "See  https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp  for how to manually pass cookies"
MEMBERS = ("[site] abc: This video is available to this channel's members on level: Example Level "
           "(or any higher level). Join this channel to get access to members-only content and other exclusive perks.")
CASES = [  # (error line, needs an account?, the error as shown, if it changes)
    (f"[site] abc: Sign in to confirm your age. This video may be inappropriate for some users. "
     f"Use --cookies-from-browser or --cookies for the authentication. {HINT}",
     True, "[site] abc: Sign in to confirm your age. This video may be inappropriate for some users."),
    (f"[site] 1: This video is only available for registered users. Use --cookies, --cookies-from-browser, "
     f"--username and --password, --netrc-cmd, or --netrc (site) to provide account credentials. {HINT}",
     True, "[site] 1: This video is only available for registered users."),
    ("[site] 1: Login required. Use --username and --password, --netrc-cmd, or --netrc (site) to provide account credentials",
     True, "[site] 1: Login required."),
    (MEMBERS, True, MEMBERS),
    ("[site] abc: Join this channel to get access to members-only content like this video, and other exclusive perks.", True, None),
    ("[site] abc: This video is only available to Music Premium members", True, None),
    ("[site] v1: This video is only available to subscribers", True, None),
    ("[site] v1: This post is for patrons only", True, None),
    ("[site] v1: This video is private", True, None),
    ("[site] v1: You need to log in to watch this", True, None),
    ("[generic] Unable to download webpage: HTTP Error 404: Not Found", False, None),
    ("Unsupported URL: http://www.example.test/page.html", False, None),
    ("[site] v1: The uploader has not made this video available in your country", False, None),
    ("Postprocessing: ffmpeg not found. Please install or provide the path using --ffmpeg-location", False, None),
]
for i, (error, needs, shown) in enumerate(CASES):
    log_path = HERE / f"fake-{i}.log"
    log_path.write_text(f"ERROR: {error}\n", encoding="utf-8")
    channel = FakeChannel()
    host.follow(channel, FakeProc(), log_path, "@@marker ")
    done = channel.sent[-1]
    check(f"needs an account = {needs}: {error[:60]}", done.get("needs_login") is needs, done.get("needs_login"))
    if shown:
        check(f"  shown as: {shown[:60]}", done.get("error") == shown, done.get("error"))

finish()
