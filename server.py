"""
Local web server for the PDF figure tagger.

    python server.py [--port 8765] [--no-browser] [--exit-when-idle]

Everything runs on this machine; files never leave it. When packaged as
FigureTagger.exe it opens the browser itself and quits a little while after
the last app tab is closed.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

# The Mac build ships pypdf as a zip beside this file.
_PYPDF_ZIP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pypdf.zip")
if os.path.isfile(_PYPDF_ZIP):
    sys.path.insert(0, _PYPDF_ZIP)

import tagger  # noqa: E402

FROZEN = getattr(sys, "frozen", False)  # running from the PyInstaller .exe
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(BASE, "static")
DOCS: dict[str, dict] = {}  # docId -> {"data": bytes, "writer": PdfWriter, "pages": {i: payload}}
LOCK = threading.Lock()
MAX_DOCS = 8


class Activity:
    """Open app tabs, so the .exe can quit when none are left.

    Each tab has its own id. It pings every 20 s (browsers may slow hidden
    tabs to about once a minute) and says goodbye when closed. A ping that
    arrives after its own tab's goodbye is ignored, so a late request from a
    closing tab can't keep the app alive."""

    FIRST_CONTACT = 300  # seconds to wait for the browser to load the page at all
    SILENCE = 90         # a tab that hasn't pinged for this long is gone
    GRACE = 10           # after the last tab closes; covers a page reload

    def __init__(self):
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.tabs: dict[str, float] = {}  # tab id -> last ping
        self.closed: set[str] = set()
        self.empty_since = None  # when the last open tab went away

    def ping(self, tab):
        with self.lock:
            if tab not in self.closed:
                self.tabs[tab] = time.monotonic()
                self.empty_since = None

    def bye(self, tab):
        with self.lock:
            self.closed.add(tab)
            if self.tabs.pop(tab, None) is not None and not self.tabs:
                self.empty_since = time.monotonic()

    def idle(self):
        now = time.monotonic()
        with self.lock:
            for tab, seen in list(self.tabs.items()):
                if now - seen > self.SILENCE:
                    del self.tabs[tab]
                    if not self.tabs:
                        self.empty_since = now - self.GRACE  # gone long ago: no grace
            if self.tabs:
                return False
            if self.empty_since is None:  # no tab has ever connected
                return now - self.started > self.FIRST_CONTACT
            return now - self.empty_since >= self.GRACE


ACTIVITY = Activity()


class Handler(BaseHTTPRequestHandler):
    server_version = "FigureTagger/1.0"

    def log_message(self, fmt, *args):  # quieter console
        pass

    # ---------------------------------------------------------------- utils
    def _send(self, code, body: bytes, ctype="application/json", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode("utf-8"))

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _doc(self, doc_id):
        with LOCK:
            doc = DOCS.get(doc_id)
        if doc is None:
            raise KeyError("Document is no longer loaded; please open it again.")
        return doc

    # ---------------------------------------------------------------- GET
    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/api/info":
                return self._json({"web": False})
            if path.startswith("/api/page/"):
                _, _, _, doc_id, idx = path.split("/")
                doc = self._doc(doc_id)
                i = int(idx)
                with doc["lock"]:
                    if i not in doc["pages"]:
                        pa = tagger.analyze_page(doc["writer"].pages[i])
                        doc["pages"][i] = tagger.page_payload(pa)
                    payload = doc["pages"][i]
                return self._json(payload)
            return self._static(path)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)

    def _static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        full = os.path.normpath(os.path.join(STATIC, path.lstrip("/")))
        if not full.startswith(STATIC) or not os.path.isfile(full):
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith((".js", ".mjs")):
            ctype = "text/javascript"
        with open(full, "rb") as fh:
            self._send(200, fh.read(), ctype)

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            if path in ("/api/ping", "/api/bye"):
                tab = self._body()[:64].decode("ascii", "replace") or "anonymous"
                (ACTIVITY.ping if path == "/api/ping" else ACTIVITY.bye)(tab)
                return self._send(204, b"", "text/plain")

            if path == "/api/open":
                data = self._body()
                writer = tagger.load(data)
                doc_id = uuid.uuid4().hex
                with LOCK:
                    while len(DOCS) >= MAX_DOCS:
                        DOCS.pop(next(iter(DOCS)))
                    DOCS[doc_id] = {"data": data, "writer": writer, "pages": {}, "lock": threading.Lock()}
                info = tagger.document_info(writer)
                info["docId"] = doc_id
                info["figures"] = tagger.existing_figures(writer)
                return self._json(info)

            if path == "/api/save":
                payload = json.loads(self._body() or b"{}")
                doc = self._doc(payload.get("docId"))
                out = tagger.save(doc["data"], payload)
                return self._send(200, out, "application/pdf")

            return self._json({"error": "unknown endpoint"}, 404)
        except Exception as e:
            traceback.print_exc()
            return self._json({"error": str(e)}, 500)


def show_error(msg):
    """The .exe and pythonw have no console, so report startup problems in a dialog."""
    print(msg, file=sys.stderr)
    if (FROZEN or sys.stderr is None) and os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, msg, "Figure Tagger", 0x10)


def watch_idle(srv):
    while True:
        time.sleep(5)
        if ACTIVITY.idle():
            srv.shutdown()
            return


def main():
    ap = argparse.ArgumentParser(description="PDF figure tagger")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--exit-when-idle", action="store_true",
                    help="quit once the app's browser tabs are closed (always on in the .exe)")
    args = ap.parse_args()

    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # port taken: let the OS pick one
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print(f"Figure Tagger running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    if args.exit_when_idle or FROZEN:
        threading.Thread(target=watch_idle, args=(srv,), daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        show_error(f"Figure Tagger could not start:\n\n{e}")
        sys.exit(1)
