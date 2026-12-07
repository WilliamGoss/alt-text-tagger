"""
Figure Tagger as a web app (Flask / WSGI), for hosting on a server such as
cPanel's "Setup Python App" (Passenger). The desktop version is server.py.

PDFs are uploaded to the server while they are being tagged. They are kept in
a private folder (not under the website), never logged, and deleted after
FIGURE_TAGGER_TTL seconds without use. Passenger may run several copies of
the app at once, so documents live in that folder rather than in memory.

Settings (environment variables, all optional):
    FIGURE_TAGGER_STORE     folder for in-progress PDFs (default: <tmp>/figure-tagger-<user>)
    FIGURE_TAGGER_MAX_MB    largest PDF accepted, in MB (default 50)
    FIGURE_TAGGER_TTL       seconds an unused PDF is kept (default 1800 = 30 min)
    FIGURE_TAGGER_MAX_DOCS  PDFs kept at once; the least recently used go first (default 40)

Local test:  python app.py [--port 8780] [--prefix /figure-tagger]
"""

from __future__ import annotations

import getpass
import os
import re
import tempfile
import threading
import time
import uuid
from collections import OrderedDict

from flask import Flask, Response, abort, jsonify, request, send_from_directory

import tagger

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
STORE = os.environ.get("FIGURE_TAGGER_STORE") or os.path.join(
    tempfile.gettempdir(), f"figure-tagger-{getpass.getuser()}")
MAX_MB = int(os.environ.get("FIGURE_TAGGER_MAX_MB", "50"))
TTL = int(os.environ.get("FIGURE_TAGGER_TTL", "1800"))
MAX_DOCS = int(os.environ.get("FIGURE_TAGGER_MAX_DOCS", "40"))
CACHE_DOCS = 4  # parsed documents kept in memory per process
DOC_ID = re.compile(r"^[0-9a-f]{32}$")
EXPIRED = "This PDF was closed on the server after a period without use. Please open it again."

os.makedirs(STORE, mode=0o700, exist_ok=True)
app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = MAX_MB * 2**20

_cache: OrderedDict[str, dict] = OrderedDict()  # doc id -> {"writer", "pages", "lock"}
_lock = threading.Lock()


class Expired(Exception):
    pass


def _path(doc_id: str) -> str:
    if not DOC_ID.match(doc_id or ""):
        abort(404)
    return os.path.join(STORE, doc_id + ".pdf")


def _sweep():
    """Delete expired PDFs, and the least recently used ones beyond MAX_DOCS."""
    now = time.time()
    try:
        files = sorted((e for e in os.scandir(STORE) if e.name.endswith(".pdf")),
                       key=lambda e: e.stat().st_mtime, reverse=True)
    except FileNotFoundError:
        os.makedirs(STORE, mode=0o700, exist_ok=True)
        return
    for i, e in enumerate(files):
        try:
            if i >= MAX_DOCS or now - e.stat().st_mtime > TTL:
                os.remove(e.path)
                with _lock:
                    _cache.pop(e.name[:-4], None)
        except FileNotFoundError:
            pass


def _read(doc_id: str) -> bytes:
    path = _path(doc_id)
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        raise Expired(EXPIRED) from None
    os.utime(path)  # in use: restart its expiry clock
    return data


def _doc(doc_id: str) -> dict:
    data = _read(doc_id)
    with _lock:
        doc = _cache.get(doc_id)
        if doc is not None:
            _cache.move_to_end(doc_id)
            return doc
    doc = {"writer": tagger.load(data), "pages": {}, "lock": threading.Lock()}
    with _lock:
        _cache[doc_id] = doc
        while len(_cache) > CACHE_DOCS:
            _cache.popitem(last=False)
    return doc


@app.errorhandler(Expired)
def _expired(e):
    return jsonify(error=str(e)), 410


@app.errorhandler(413)
def _too_big(e):
    return jsonify(error=f"PDFs up to {MAX_MB} MB can be opened here. "
                         "For larger files, use the desktop version."), 413


@app.errorhandler(Exception)
def _failed(e):
    if hasattr(e, "code") and isinstance(e.code, int):  # HTTP errors such as 404
        return jsonify(error=getattr(e, "description", str(e))), e.code
    app.logger.exception("request failed")  # the traceback, never the PDF
    return jsonify(error=str(e)), 500


@app.after_request
def _headers(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


# ------------------------------------------------------------------------ API
@app.get("/api/info")
def info():
    return jsonify(web=True, maxMB=MAX_MB, ttlMinutes=TTL // 60)


@app.post("/api/open")
def open_doc():
    _sweep()
    data = request.get_data(cache=False)
    if b"%PDF" not in data[:1024]:
        return jsonify(error="That file doesn't look like a PDF."), 400
    writer = tagger.load(data)
    doc_id = uuid.uuid4().hex
    path = _path(doc_id)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    with _lock:
        _cache[doc_id] = {"writer": writer, "pages": {}, "lock": threading.Lock()}
        while len(_cache) > CACHE_DOCS:
            _cache.popitem(last=False)
    result = tagger.document_info(writer)
    result["docId"] = doc_id
    result["figures"] = tagger.existing_figures(writer)
    return jsonify(result)


@app.get("/api/page/<doc_id>/<int:index>")
def page(doc_id, index):
    doc = _doc(doc_id)
    with doc["lock"]:
        if index not in doc["pages"]:
            if not 0 <= index < len(doc["writer"].pages):
                abort(404)
            doc["pages"][index] = tagger.page_payload(tagger.analyze_page(doc["writer"].pages[index]))
        return jsonify(doc["pages"][index])


@app.post("/api/save")
def save():
    payload = request.get_json(force=True, silent=True) or {}
    data = _read(payload.get("docId"))
    out = tagger.save(data, payload)
    return Response(out, mimetype="application/pdf")


@app.post("/api/ping")
@app.post("/api/bye")
def keepalive():  # used by the desktop version to quit when idle; nothing to do here
    return "", 204


# --------------------------------------------------------------------- static
@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/<path:name>")
def static_file(name):
    if name.startswith("samples/"):  # test files for the desktop version only
        abort(404)
    resp = send_from_directory(STATIC, name)
    if name.endswith((".js", ".mjs")):
        resp.mimetype = "text/javascript"
    return resp


if __name__ == "__main__":
    import argparse

    from werkzeug.middleware.dispatcher import DispatcherMiddleware
    from werkzeug.serving import run_simple

    ap = argparse.ArgumentParser(description="Run the web version locally for testing")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--prefix", default="", help="serve under a sub-path, e.g. /figure-tagger")
    args = ap.parse_args()
    wsgi = app
    if args.prefix:
        wsgi = DispatcherMiddleware(Response("Not found", 404), {args.prefix.rstrip("/"): app})
    print(f"Figure Tagger (web) at http://127.0.0.1:{args.port}{args.prefix.rstrip('/')}/")
    run_simple("127.0.0.1", args.port, wsgi, threaded=True)
