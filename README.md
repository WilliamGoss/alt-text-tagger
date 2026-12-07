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

## Standalone .exe (Windows)

```powershell
.\build.ps1            # -> dist\FigureTagger.exe (single file, ~17 MB)
.\build.ps1 -Folder    # -> dist\FigureTagger\FigureTagger.exe (starts faster)
```

The script creates `.venv` if needed and installs `pypdf` and PyInstaller. Users don't need Python:
double-click `FigureTagger.exe` and it opens the app in the default browser. There is no console window.
The exe quits by itself about 25 seconds after the last app tab is closed, or about 2½ minutes after
the browser stops responding. If port 8765 is busy it picks a free port.

The exe is unsigned, so Windows SmartScreen may show "Windows protected your PC" the first time
(**More info → Run anyway**). The `-Folder` build triggers fewer antivirus false positives than the single file.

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

* `server.py`: local HTTP server (standard library only); also the .exe entry point
* `build.ps1`: builds `dist\FigureTagger.exe` with PyInstaller
* `tagger.py`: content-stream analysis and tag writing (uses `pypdf`)
* `static/`: the viewer (pdf.js canvas, overlays, sidebar)
* `tests/`: `make_sample.py` builds a test PDF; `test_tagger.py` checks the tag structure of a round trip
