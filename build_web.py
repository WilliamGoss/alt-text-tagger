"""
Package the web version for upload to a server (e.g. cPanel File Manager).

    python build_web.py   -> dist/FigureTagger-web.zip

Contains app.py, passenger_wsgi.py, tagger.py, requirements-web.txt and static/
(without the desktop test samples). Paths use forward slashes so the zip
extracts correctly on Linux servers.
"""

import os
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
FILES = ["app.py", "passenger_wsgi.py", "tagger.py", "requirements-web.txt"]


def main():
    out = os.path.join(ROOT, "dist", "FigureTagger-web.zip")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in FILES:
            zf.write(os.path.join(ROOT, f), f)
        static = os.path.join(ROOT, "static")
        for d, dirs, files in os.walk(static):
            dirs[:] = [x for x in dirs if x not in ("samples", "__pycache__")]
            for f in files:
                full = os.path.join(d, f)
                zf.write(full, os.path.relpath(full, ROOT).replace(os.sep, "/"))
    print(f"Built {os.path.relpath(out, ROOT)} ({os.path.getsize(out) / 2**20:.1f} MB)")


if __name__ == "__main__":
    main()
