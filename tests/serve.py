"""Local test server: python serve.py SAMPLE PORT

  /<name>.webm      the sample video (any name; yt-dlp takes the title from it)
  /slow<name>.webm  the same, sent at about 40 KB/s, so progress and cancel can be watched
  /page.html        a page without any video
  anything else     404
"""

import http.server
import sys
import time
import urllib.parse

SAMPLE = open(sys.argv[1], "rb").read()
SLOW_RATE = 40_000  # bytes per second


class Handler(http.server.BaseHTTPRequestHandler):
    def do_HEAD(self):
        self.reply(send_body=False)

    def do_GET(self):
        self.reply(send_body=True)

    def reply(self, send_body):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if path == "/page.html":
            data, ctype, rate = b"<html><head><title>No video</title></head><body>nothing</body></html>", "text/html", None
        elif path.endswith(".webm"):
            data, ctype, rate = SAMPLE, "video/webm", SLOW_RATE if path.startswith("/slow") else None
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not send_body:
            return
        try:
            for i in range(0, len(data), 8192):
                self.wfile.write(data[i:i + 8192])
                if rate:
                    time.sleep(8192 / rate)
        except OSError:
            pass  # the client hung up, e.g. a cancelled download

    def log_message(self, *args):
        pass


http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Handler).serve_forever()
