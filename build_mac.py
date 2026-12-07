"""
Build the macOS zip of Figure Tagger (Apple Silicon and Intel, no install needed).

    python build_mac.py                  -> dist/FigureTagger-mac.zip
    python build_mac.py --linux-test     -> dist/FigureTagger-linux-test.zip
                                            (same layout with Linux Python, to test the
                                            launcher and zip format without a Mac)

Python comes from astral-sh/python-build-standalone (the relocatable builds
uv uses); each download is checked against the release's SHA256SUMS.

The zip is written straight from the downloaded .tar.gz files, so Unix file
permissions and symlinks survive (extracting on Windows and re-zipping would
lose both). Runs on any OS.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import stat
import sys
import tarfile
import time
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(ROOT, "build", "python-standalone")
REPO = "astral-sh/python-build-standalone"
MINOR = f"{sys.version_info[0]}.{sys.version_info[1]}"  # same minor version as this Python
TOP = "Figure Tagger"  # the zip's single top folder

# Parts of the standard library the app never uses (tests, GUI toolkits, headers).
PRUNE = re.compile(
    r"^python/(include/|share/|lib/(tcl|tk|itcl|thread)[^/]*/|lib/pkgconfig/"
    r"|lib/python3\.\d+/(test|idlelib|tkinter|turtledemo|ensurepip|config-[^/]+)/"
    r"|lib/python3\.\d+/site-packages/pip"
    r"|lib/python3\.\d+/lib-dynload/_tkinter|bin/(idle|pydoc|pip|python3?-config))"
)

LAUNCHER = """#!/bin/sh
# Figure Tagger: double-click to start. Opens in your web browser.
DIR=$(cd "$(dirname "$0")" && pwd)

# Apple Silicon (also when Terminal runs under Rosetta) or Intel.
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] || [ "$(uname -m)" = arm64 ]; then
  PY="$DIR/python-arm64/bin/python{minor}"
else
  PY="$DIR/python-x86_64/bin/python{minor}"
fi

# Files unzipped from a download are quarantined by macOS, and the bundled
# Python isn't signed with an Apple Developer ID, so macOS won't run it while
# quarantined. Ask before lifting the quarantine, and only for this folder.
if command -v xattr >/dev/null 2>&1 && xattr -p com.apple.quarantine "$PY" >/dev/null 2>&1; then
  ANSWER=$(osascript -e 'button returned of (display dialog "Figure Tagger includes its own copy of Python. macOS quarantined it because it was downloaded, and it is not signed with an Apple Developer ID.\\n\\nAllow Figure Tagger to run it? This removes the download quarantine from the Figure Tagger folder only." buttons {"Cancel", "Allow"} default button "Cancel" with title "Figure Tagger" with icon caution)' 2>/dev/null)
  if [ "$ANSWER" != "Allow" ]; then
    echo "Figure Tagger was not started."
    exit 1
  fi
  xattr -dr com.apple.quarantine "$DIR"
fi

echo "Figure Tagger is running and opens in your web browser."
echo "It quits about 10 seconds after you close its browser tab, or when you close this window."
exec "$PY" -E -s "$DIR/app/server.py" --exit-when-idle "$@"
"""

README = """Figure Tagger for Mac
=====================

It runs only on this Mac: PDFs are never uploaded anywhere.
Unzip it on the Mac itself (double-click the zip in Finder).

First time: start it from Terminal
----------------------------------
macOS blocks double-clicking downloaded files that aren't signed with an
Apple Developer ID, so start it from Terminal the first time:

1. Open Terminal in this folder. Either:
     * in Finder, Control-click (right-click) the "Figure Tagger" folder >
       Services > New Terminal at Folder, or
     * open Terminal (Applications > Utilities), type  cd  and a space,
       drag the "Figure Tagger" folder onto the window, and press Return.
   (If "New Terminal at Folder" is missing, turn it on in System Settings >
   Keyboard > Keyboard Shortcuts > Services > Files and Folders.)

2. Type this and press Return:

       sh "Figure Tagger.command"

3. Figure Tagger asks whether to run its bundled copy of Python, which macOS
   quarantined because it was downloaded. Click "Allow". This lifts the
   download quarantine from this folder only (Cancel leaves everything as it was).

The app opens in your web browser.

After that
----------
Double-click "Figure Tagger.command". If your Mac still blocks the double-click,
start it from Terminal as in steps 1-2.

A Terminal window shows while it runs. The app quits about 10 seconds after
you close its browser tab, or when you close the Terminal window.

Keep this folder together: the launcher needs the "app" and "python-..." folders.
Works on Apple Silicon and Intel Macs. Nothing is installed.
"""


def fetch(url, dest=None):
    req = urllib.request.Request(url, headers={"User-Agent": "figure-tagger-build"})
    with urllib.request.urlopen(req) as r:
        data = r.read()
    if dest:
        with open(dest + ".part", "wb") as fh:
            fh.write(data)
        os.replace(dest + ".part", dest)
    return data


def python_builds(triples):
    """{triple: path to verified .tar.gz} for the newest release with our minor version."""
    os.makedirs(CACHE, exist_ok=True)
    release = json.loads(fetch(f"https://api.github.com/repos/{REPO}/releases/latest"))
    assets = {a["name"]: a["browser_download_url"] for a in release["assets"]}
    sums = {}
    for line in fetch(assets["SHA256SUMS"]).decode().splitlines():
        if line.strip():
            h, name = line.split()
            sums[name] = h
    out = {}
    for triple in triples:
        pat = re.compile(rf"^cpython-{re.escape(MINOR)}\.(\d+)\+\d+-{triple}-install_only_stripped\.tar\.gz$")
        names = sorted((n for n in assets if pat.match(n)), key=lambda n: int(pat.match(n).group(1)))
        if not names:
            raise SystemExit(f"No Python {MINOR} build for {triple} in release {release['tag_name']}")
        name = names[-1]
        path = os.path.join(CACHE, name)
        if not os.path.exists(path):
            print(f"Downloading {name}...")
            fetch(assets[name], path)
        with open(path, "rb") as fh:
            digest = hashlib.sha256(fh.read()).hexdigest()
        if digest != sums.get(name):
            os.remove(path)
            raise SystemExit(f"Checksum mismatch for {name}; deleted it, please retry.")
        out[triple] = path
    return out


def zinfo(name, mode, mtime=None):
    zi = zipfile.ZipInfo(name, time.localtime(mtime or time.time())[:6])
    zi.create_system = 3  # Unix, so extractors honor the permission bits
    zi.external_attr = mode << 16
    return zi


def add_file(zf, name, data, perm=0o644, mtime=None):
    zi = zinfo(name, stat.S_IFREG | perm, mtime)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zf.writestr(zi, data)


def add_python(zf, tar_path, folder):
    with tarfile.open(tar_path) as tf:
        members = tf.getmembers()
        by_name = {m.name: m for m in members}
        for m in members:
            if not m.name.startswith("python/") or PRUNE.match(m.name) or m.isdir():
                continue
            name = f"{TOP}/{folder}/{m.name[len('python/'):]}"
            if m.issym():
                zi = zinfo(name, stat.S_IFLNK | 0o777, m.mtime)
                zf.writestr(zi, m.linkname)  # a symlink entry stores its target
            elif m.islnk():  # hard link: store a copy of the target
                src = by_name[m.linkname]
                add_file(zf, name, tf.extractfile(src).read(), src.mode & 0o777, m.mtime)
            elif m.isfile():
                add_file(zf, name, tf.extractfile(m).read(), m.mode & 0o777, m.mtime)


def pypdf_zip():
    import pypdf

    pkg = os.path.dirname(pypdf.__file__)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for d, dirs, files in os.walk(pkg):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                full = os.path.join(d, f)
                z.write(full, os.path.relpath(full, os.path.dirname(pkg)).replace(os.sep, "/"))
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--linux-test", action="store_true", help="build with Linux x86_64 Python for testing")
    args = ap.parse_args()

    if args.linux_test:
        targets = {"x86_64-unknown-linux-gnu": "python-x86_64"}
        out = os.path.join(ROOT, "dist", "FigureTagger-linux-test.zip")
    else:
        targets = {"aarch64-apple-darwin": "python-arm64", "x86_64-apple-darwin": "python-x86_64"}
        out = os.path.join(ROOT, "dist", "FigureTagger-mac.zip")

    builds = python_builds(list(targets))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".part"
    with zipfile.ZipFile(tmp, "w") as zf:
        add_file(zf, f"{TOP}/Figure Tagger.command", LAUNCHER.replace("{minor}", MINOR), 0o755)
        add_file(zf, f"{TOP}/README.txt", README)
        for f in ("server.py", "tagger.py"):
            with open(os.path.join(ROOT, f), "rb") as fh:
                add_file(zf, f"{TOP}/app/{f}", fh.read())
        add_file(zf, f"{TOP}/app/pypdf.zip", pypdf_zip())
        static = os.path.join(ROOT, "static")
        for d, dirs, files in os.walk(static):
            dirs[:] = [x for x in dirs if x not in ("samples", "__pycache__")]
            for f in files:
                full = os.path.join(d, f)
                rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
                with open(full, "rb") as fh:
                    add_file(zf, f"{TOP}/app/{rel}", fh.read())
        for triple, folder in targets.items():
            add_python(zf, builds[triple], folder)
    os.replace(tmp, out)
    print(f"Built {os.path.relpath(out, ROOT)} ({os.path.getsize(out) / 2**20:.1f} MB)")


if __name__ == "__main__":
    main()
