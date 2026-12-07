"""
Local web server for the PDF figure tagger.

    python server.py [--port 8765] [--no-browser]

Everything runs on this machine; files never leave it.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import threading
import traceback
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import tagger

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DOCS: dict[str, dict] = {}  # docId -> {"data": bytes, "writer": PdfWriter, "pages": {i: payload}}
LOCK = threading.Lock()
MAX_DOCS = 8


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
        if full.endswith(".js"):
            ctype = "text/javascript"
        with open(full, "rb") as fh:
            self._send(200, fh.read(), ctype)

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        path = urlparse(self.path).path
        try:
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


def main():
    ap = argparse.ArgumentParser(description="PDF figure tagger")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Figure Tagger running at {url}  (Ctrl+C to stop)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
