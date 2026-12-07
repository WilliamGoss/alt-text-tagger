# Figure Tagger

A local tool for adding accessible **Figure tags with alternate text** to existing PDFs,
an alternative to Acrobat's *Reading Order → Figure* and *Set Alternate Text* workflow.

## Run

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python server.py
```

It opens `http://127.0.0.1:8765/`. The server only listens on this machine, so PDFs never leave it.
pdf.js is bundled in `static/vendor/pdfjs/` (Apache 2.0), so no internet access is needed.

## Portable version for Windows (no install)

```powershell
.\build_portable.ps1   # -> dist\FigureTagger\ and dist\FigureTagger.zip (~13 MB)
```

Share the zip. Users unzip it and double-click **Figure Tagger.cmd**; the app opens in their
default browser. They don't need Python. The folder holds:

* `python\`: the official Windows *embeddable* Python from python.org, the same version as `.venv`.
  The build checks that its programs are validly signed by the Python Software Foundation.
  `pypdf` sits beside it as `pypdf.zip`, which keeps file paths short (Windows' 260-character limit).
* `app\`: `server.py`, `tagger.py` and `static\`.
* `Figure Tagger.cmd`: starts `python\pythonw.exe app\server.py` without a console window.

**Why not an .exe?** Windows 11's **Smart App Control** blocks unsigned programs, and every
PyInstaller build is a new, unknown file. The portable folder contains no unsigned programs,
so Smart App Control allows it (tested with the files marked as downloaded from the internet).
If Windows shows *"The publisher could not be verified"* for the `.cmd`, click **Run**; to avoid
the prompt, right-click the zip → **Properties** → **Unblock** before extracting.

The app quits about 10 seconds after its last browser tab is closed (a reload doesn't count), or
90 seconds after the browser stops responding. If port 8765 is busy it picks a free port.

## Mac version (no install)

```powershell
.\.venv\Scripts\python build_mac.py   # -> dist\FigureTagger-mac.zip (~42 MB); runs on any OS
```

The zip holds a `Figure Tagger` folder with `Figure Tagger.command`, `app\` (with pypdf as `pypdf.zip`),
and Python for both Apple Silicon (`python-arm64`) and Intel (`python-x86_64`), from
[python-build-standalone](https://github.com/astral-sh/python-build-standalone) (checked against the
release's SHA-256 sums). The script writes the zip straight from those archives so Unix permissions
and symlinks are kept.

Nothing in it is signed with an Apple Developer ID, so macOS blocks double-clicking the launcher
after a download. **The first time, start it from Terminal:**

1. Open Terminal in the unzipped `Figure Tagger` folder: in Finder, Control-click the folder →
   **Services → New Terminal at Folder** (if it's missing, turn it on in *System Settings → Keyboard →
   Keyboard Shortcuts → Services → Files and Folders*), or type `cd ` in Terminal, drag the folder onto
   the window, and press Return.
2. Run:
   ```sh
   sh "Figure Tagger.command"
   ```
3. Click **Allow** in the dialog asking to let Figure Tagger run its bundled Python. That lifts
   the download quarantine from the Figure Tagger folder only.

After that, double-clicking `Figure Tagger.command` should work. A Terminal window shows while the app runs. `build_mac.py --linux-test`
builds the same layout with Linux Python, for testing without a Mac.

`build.ps1` still builds a single `FigureTagger.exe` with PyInstaller, but it only runs on
PCs with Smart App Control if it's code-signed.

## Web version (cPanel / Flask)

`app.py` is the same tool as a Flask app for a web server. Unlike the desktop versions, **PDFs are
uploaded to the server** while they're tagged. They're kept in a private folder (not under the
website), are never logged, and are deleted after 30 minutes without use. The page tells users this
and points them to the desktop version for sensitive documents.

### Deploy with cPanel's "Setup Python App"

1. **Package:** `.\.venv\Scripts\python build_web.py` → `dist\FigureTagger-web.zip` (0.5 MB).
2. **Upload:** in cPanel's **File Manager**, make a folder in your home directory **outside
   `public_html`**, e.g. `figure-tagger`, upload the zip there, and **Extract** it.
3. **Create the app:** cPanel → **Setup Python App** → **Create Application**:
   * *Python version*: the newest offered (3.9 or later)
   * *Application root*: `figure-tagger`
   * *Application URL*: your subdomain, e.g. `alt-text.web.illinois.edu`, with the path left
     empty so the app is at the site's root (a sub-path such as `/figure-tagger` also works)
   * *Application startup file*: `passenger_wsgi.py`, *Application entry point*: `application`
4. **Install packages:** on the app's page, under *Configuration files*, add `requirements-web.txt`
   and click **Run Pip Install** (or run `pip install -r requirements-web.txt` in cPanel's Terminal
   after the `source …/activate` command shown at the top of the app's page).
5. **Recommended setting:** under *Environment variables*, set `FIGURE_TAGGER_STORE` to a folder in
   your home directory outside `public_html`, e.g. `/home/<you>/figure-tagger-data`.
   Optional: `FIGURE_TAGGER_MAX_MB` (largest PDF, default 50), `FIGURE_TAGGER_TTL` (seconds kept
   without use, default 1800), `FIGURE_TAGGER_MAX_DOCS` (PDFs kept at once, default 40).
6. **Restart** the app and open its URL, e.g. `https://alt-text.web.illinois.edu/`. Use `https://`:
   PDFs are uploaded, so the connection should be encrypted. If the site has no certificate yet, run
   **SSL/TLS Status → Run AutoSSL** in cPanel.

**Updating:** run `build_web.py` again, upload and extract over the old files, and click **Restart**.

If large PDFs fail with an error before reaching the app (e.g. "Request Entity Too Large" from
the web server rather than the app's own message), the server limits upload size; ask IT to raise it.

**Test locally:** `pip install -r requirements-web.txt`, then `python app.py` →
`http://127.0.0.1:8780/` (add `--prefix /figure-tagger` to test serving under a sub-path).

## Use

| Step | How |
|---|---|
| Open | **Open PDF**, drag a PDF onto the page, or `Ctrl+O` |
| Tag an image | **Select** mode (`V`): detected images are outlined with dashes. Click one. |
| Tag a chart/diagram | **Draw box** mode (`B`): drag a box. Everything ≥60 % inside it (paths, labels, images) is highlighted as you drag and becomes **one** figure. |
| Alt text | Type in the sidebar. `Ctrl+Enter` = done & jump to the next figure missing alt text. |
| Decorative | Tick *Decorative*. It is written as an `/Artifact`, which screen readers skip. |
| Batch alt text | **Batch alt text** button: paste or drop a `.txt` with `Figure 1: …`, `Figure 2: (a) … (b) …` or `Figure 2 (a): …` lines. A preview shows which figure/subfigure each text goes to (adds / replaces / not found); untick any row, then **Apply**. Subfigure texts keep their `(a)`/`(b)` prefix so the grouping stays intact. In an untagged PDF, untagged images are matched to the document's own `Figure N:` / `Fig. N.` captions (the caption just below them) and tagged as new figures; if a figure has as many images as subfigure descriptions they are tagged one each, otherwise together. `Table N:` entries are skipped. |
| Review | Boxes and the list are green (has alt), orange (missing), grey (decorative). *Needs alt* filters the list; *Next untagged image* jumps to images you haven't handled. |
| Save | **Save tagged PDF** (`Ctrl+S`). The saved file is reopened, so you can keep editing. |

Already-tagged PDFs (e.g. exported from Word) work too: their existing Figure tags are listed,
and you can fill in or edit their alt text. Separately tagged subfigures (alt text starting with
"Subfigure") are listed under their parent figure, e.g. *Figure 4 › Figure 4 (b)*; their tags are left as they are.

## What gets written

For each figure the tool:

* wraps the figure's drawing operators in the page content stream with
  `/Figure <</MCID n>> BDC … EMC`, staying properly nested with `q/Q`, `BT/ET`, and any existing marked content.
  A chart made of many paths becomes a single sequence where possible.
* adds a `/Figure` structure element with `/Alt`, `/Pg`, and a Layout `/BBox` under the `Document` element
  (creating `StructTreeRoot` → `Document` if the file is untagged).
* updates the `ParentTree`, `/StructParents`, `/MarkInfo /Marked true`, page `/Tabs /S`,
  `/Lang`, `/Title`, and `DisplayDocTitle`.

## Limitations

* **Figures only.** If the source PDF is untagged, its text stays untagged, so a full PDF/UA or
  Acrobat check will still flag "tagged content". For an untagged source, this tool covers the figure part of remediation.
* New figures are inserted into the existing tag tree by page order, not by exact reading position on the page.
* You can't yet turn an *existing* Figure tag into a decorative artifact, or delete one.
* Content that is already inside another tag (e.g. an image tagged as `/P`) is locked and cannot be re-tagged.
* Text bounds are estimated without font metrics, so a drawn box may need to be slightly generous around labels.

## Files

* `server.py`: local HTTP server (standard library only)
* `app.py`, `passenger_wsgi.py`: the web version (Flask); `build_web.py` packages it for upload
* `build_portable.ps1`: builds the portable folder and zip for Windows
* `build_mac.py`: builds the Mac zip
* `build.ps1`: builds `dist\FigureTagger.exe` with PyInstaller (needs code signing to pass Smart App Control)
* `tagger.py`: content-stream analysis and tag writing (uses `pypdf`)
* `static/`: the viewer (pdf.js canvas, overlays, sidebar)
* `tests/`: `make_sample.py` builds a test PDF; `test_tagger.py` checks the tag structure of a round trip
