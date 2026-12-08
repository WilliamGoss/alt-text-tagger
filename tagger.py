"""
Core PDF logic for the figure tagger.

  * analyze_page()     - walks a page's content stream and finds every painted
                         "item" (images, form XObjects, vector paths, text
                         blocks, shadings) with its bounding box in PDF user
                         space, plus any marked content that already exists.
  * existing_figures() - reads Figure elements from an existing structure tree.
  * save()             - wraps the selected content in marked-content sequences
                         (/Figure <</MCID n>> BDC ... EMC, or /Artifact BMC ... EMC
                         for decorative images), builds the structure tree
                         (StructTreeRoot -> Document -> Figure with /Alt), the
                         ParentTree, and the document-level flags that
                         accessibility checkers look for.
"""

from __future__ import annotations

import io

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    ContentStream,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NullObject,
    NumberObject,
    TextStringObject,
    create_string_object,
)

# --------------------------------------------------------------------------
# geometry helpers (PDF matrices are [a b c d e f])
# --------------------------------------------------------------------------

IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mult(m, n):
    """Matrix product m x n (apply m first, then n)."""
    a1, b1, c1, d1, e1, f1 = m
    a2, b2, c2, d2, e2, f2 = n
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def apply(m, x, y):
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def rect_bbox(m, x0, y0, x1, y1):
    pts = [apply(m, x0, y0), apply(m, x1, y0), apply(m, x0, y1), apply(m, x1, y1)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def intersect(a, b):
    if a is None or b is None:
        return a or b
    r = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    if r[0] > r[2] or r[1] > r[3]:
        return (r[0], r[1], r[0], r[1])  # empty: collapse to a point
    return r


def num(o, default=0.0):
    try:
        return float(o)
    except Exception:
        return default


def raw(d, key, default=None):
    """Dictionary lookup that keeps indirect references (pypdf resolves them otherwise)."""
    return d.raw_get(key) if key in d else default


def _looks_8bit(payload: bytes):
    """Text after a UTF-16 BOM that is really 8-bit (a common producer bug):
    real UTF-16 Latin text is full of 0x00 bytes, and real UTF-16 CJK text
    almost never consists solely of printable ASCII bytes."""
    if len(payload) < 4 or b"\x00" in payload:
        return None
    try:
        s = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None
    printable = sum(1 for ch in s if ch.isprintable() or ch in "\r\n\t")
    return s if printable >= 0.95 * len(s) else None


def decode_text(obj):
    """Decode a PDF text string, repairing a mislabelled encoding.
    Returns (text, repaired). Some producers end strings with a C-style NUL
    terminator; it's dropped."""
    text, repaired = _decode_text(obj)
    return text.rstrip("\x00"), repaired


def _decode_text(obj):
    if obj is None:
        return "", False
    obj = obj.get_object() if hasattr(obj, "get_object") else obj
    raw_bytes = getattr(obj, "original_bytes", None)
    if raw_bytes is None and isinstance(obj, bytes):
        raw_bytes = bytes(obj)
    if raw_bytes:
        for bom, enc in ((b"\xfe\xff", "utf-16-be"), (b"\xff\xfe", "utf-16-le")):
            if raw_bytes.startswith(bom):
                payload = raw_bytes[2:]
                fixed = _looks_8bit(payload)
                if fixed is not None:
                    return fixed, True
                try:
                    return payload.decode(enc), False
                except UnicodeDecodeError:
                    break
        else:
            # No BOM: PDFDocEncoding (ASCII-compatible), or UTF-8 from some
            # producers. Never let pypdf guess UTF-16 for these bytes.
            if raw_bytes.startswith(b"\xef\xbb\xbf"):
                raw_bytes = raw_bytes[3:]
            try:
                return raw_bytes.decode("utf-8"), False
            except UnicodeDecodeError:
                return str(create_string_object(bytes(raw_bytes))), False
    return str(obj), False


def get_inherited(page, key):
    node = page
    for _ in range(64):
        if node is None:
            return None
        if key in node:
            return node[key].get_object()
        parent = node.get("/Parent")
        node = parent.get_object() if parent is not None else None
    return None


# --------------------------------------------------------------------------
# content stream analysis
# --------------------------------------------------------------------------

PAINT = {b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"}
PATH_CONSTRUCT = {b"m", b"l", b"c", b"v", b"y", b"re", b"h"}
CLIP = {b"W", b"W*"}
SHOW_TEXT = {b"Tj", b"TJ", b"'", b'"'}


class Block:
    """q..Q or BDC/BMC..EMC; start/end are op indices (inclusive)."""

    __slots__ = ("kind", "start", "end", "children", "mcid", "tag")

    def __init__(self, kind, start, mcid=None, tag=None):
        self.kind = kind
        self.start = start
        self.end = None
        self.children = []
        self.mcid = mcid
        self.tag = tag


class Leaf:
    """A run of ops [start, end]; `item` is an item index or None (no visible output)."""

    __slots__ = ("start", "end", "item")

    def __init__(self, start, end, item=None):
        self.start = start
        self.end = end
        self.item = item


class PageAnalysis:
    def __init__(self):
        self.ops = []
        self.items = []  # dicts
        self.root = None
        self.mcids = set()
        self.mcid_boxes = {}
        self.box = (0, 0, 612, 792)


def analyze_page(page) -> PageAnalysis:
    pa = PageAnalysis()
    mb = page.mediabox
    pa.box = (num(mb.left), num(mb.bottom), num(mb.right), num(mb.top))

    res = get_inherited(page, "/Resources") or DictionaryObject()
    xobjects = res.get("/XObject")
    xobjects = xobjects.get_object() if xobjects is not None else {}
    fonts = res.get("/Font")
    fonts = fonts.get_object() if fonts is not None else {}
    properties = res.get("/Properties")
    properties = properties.get_object() if properties is not None else {}

    cs = page.get_contents()
    ops = list(cs.operations) if cs is not None else []
    pa.ops = ops

    root = Block("root", -1)
    stack = [root]
    gs = {"ctm": IDENT, "clip": pa.box}
    gstack = []
    mc = []  # (tag, mcid) for open marked-content sequences

    path_start = None
    path_box = None
    clip_pending = False
    text = None  # state while inside BT..ET

    def mc_context():
        mcid = None
        artifact = False
        for tag, m in reversed(mc):
            if mcid is None and m is not None:
                mcid = m
            if tag == "/Artifact":
                artifact = True
        return mcid, artifact

    def add_item(kind, start, end, bbox, mcid=None, artifact=None, box_for_mcid=True):
        if mcid is None and artifact is None:
            mcid, artifact = mc_context()
        bbox = intersect(bbox, gs["clip"])
        idx = len(pa.items)
        pa.items.append(
            {
                "id": start,
                "kind": kind,
                "bbox": bbox,
                "start": start,
                "end": end,
                "mcid": mcid,
                "artifact": bool(artifact),
            }
        )
        if mcid is not None and box_for_mcid:
            pa.mcid_boxes[mcid] = union(pa.mcid_boxes.get(mcid), bbox)
        stack[-1].children.append(Leaf(start, end, idx))

    def mc_props(operands):
        if len(operands) < 2:
            return None
        p = operands[1]
        if isinstance(p, NameObject):
            p = properties.get(p)
        if p is None:
            return None
        p = p.get_object()
        if isinstance(p, DictionaryObject) and "/MCID" in p:
            return int(num(p["/MCID"]))
        return None

    for i, (operands, op) in enumerate(ops):
        # ---------------- inside a text object: absorb until ET ----------
        if text is not None:
            if op == b"ET":
                if text["box"] is not None:
                    mcid = text["mcid"]
                    if mcid is None:
                        mcid, art = mc_context()
                    else:
                        art = False
                    # Pieces tagged inside the text object get their own boxes,
                    # not the whole object's.
                    add_item("text", text["start"], i, text["box"], mcid, art or text["artifact"],
                             box_for_mcid=not text["mcid_boxes"])
                else:
                    stack[-1].children.append(Leaf(text["start"], i))
                for m, b in text["mcid_boxes"].items():
                    pa.mcid_boxes[m] = union(pa.mcid_boxes.get(m), b)
                for m in text["inner_mcids"]:
                    pa.mcids.add(m)
                text = None
                continue
            _text_op(text, operands, op, gs, fonts, mc)
            continue

        if op == b"BT":
            text = {
                "start": i,
                "box": None,
                "tm": IDENT,
                "tlm": IDENT,
                "font": None,
                "size": 12.0,
                "tc": 0.0,
                "tw": 0.0,
                "tz": 1.0,
                "tl": 0.0,
                "rise": 0.0,
                "two_byte": False,
                "inner": [],
                "inner_mcids": [],
                "mcid_boxes": {},  # MCID marked inside this text object -> its glyphs' box
                "mcid": None,
                "artifact": False,
            }
            continue

        if op == b"q":
            gstack.append(dict(gs))
            blk = Block("q", i)
            stack[-1].children.append(blk)
            stack.append(blk)
            continue
        if op == b"Q":
            if gstack:
                gs = gstack.pop()
            if stack[-1].kind == "q":
                stack[-1].end = i
                stack.pop()
            else:
                stack[-1].children.append(Leaf(i, i))
            continue
        if op in (b"BDC", b"BMC"):
            tag = str(operands[0]) if operands else ""
            mcid = mc_props(operands) if op == b"BDC" else None
            if mcid is not None:
                pa.mcids.add(mcid)
            mc.append((tag, mcid))
            blk = Block("mc", i, mcid=mcid, tag=tag)
            stack[-1].children.append(blk)
            stack.append(blk)
            continue
        if op == b"EMC":
            if mc:
                mc.pop()
            if stack[-1].kind == "mc":
                stack[-1].end = i
                stack.pop()
            else:
                stack[-1].children.append(Leaf(i, i))
            continue
        if op == b"cm" and len(operands) == 6:
            gs["ctm"] = mult(tuple(num(v) for v in operands), gs["ctm"])
            stack[-1].children.append(Leaf(i, i))
            continue

        # ---------------- paths ----------------------------------------
        if op in PATH_CONSTRUCT:
            if path_start is None:
                path_start = i
            ctm = gs["ctm"]
            if op == b"re" and len(operands) == 4:
                x, y, w, h = (num(v) for v in operands)
                path_box = union(path_box, rect_bbox(ctm, x, y, x + w, y + h))
            else:
                vals = [num(v) for v in operands]
                for k in range(0, len(vals) - 1, 2):
                    px, py = apply(ctm, vals[k], vals[k + 1])
                    path_box = union(path_box, (px, py, px, py))
            continue
        if op in CLIP:
            if path_start is None:
                path_start = i
            clip_pending = True
            continue
        if op in PAINT or op == b"n":
            start = path_start if path_start is not None else i
            if clip_pending and path_box is not None:
                new_clip = intersect(gs["clip"], path_box)
            else:
                new_clip = None
            if op in PAINT and path_box is not None:
                add_item("path", start, i, path_box)
            else:
                stack[-1].children.append(Leaf(start, i))
            if new_clip is not None:
                gs["clip"] = new_clip
            path_start = None
            path_box = None
            clip_pending = False
            continue

        # ---------------- XObjects, inline images, shadings -----------
        if op == b"Do" and operands:
            xo = xobjects.get(operands[0]) if xobjects else None
            xo = xo.get_object() if xo is not None else None
            sub = xo.get("/Subtype") if xo is not None else None
            if sub == "/Image":
                add_item("image", i, i, rect_bbox(gs["ctm"], 0, 0, 1, 1))
            elif sub == "/Form":
                bb = [num(v) for v in xo.get("/BBox", [0, 0, 1, 1])]
                fm = tuple(num(v) for v in xo.get("/Matrix", IDENT))
                add_item("form", i, i, rect_bbox(mult(fm, gs["ctm"]), *bb))
            else:
                stack[-1].children.append(Leaf(i, i))
            continue
        if op == b"INLINE IMAGE":
            add_item("image", i, i, rect_bbox(gs["ctm"], 0, 0, 1, 1))
            continue
        if op == b"sh":
            add_item("shading", i, i, gs["clip"])
            continue

        stack[-1].children.append(Leaf(i, i))

    # close anything left open (malformed streams)
    last = len(ops) - 1
    while len(stack) > 1:
        stack[-1].end = last
        stack.pop()
    root.end = last
    pa.root = root
    return pa


def _text_op(t, operands, op, gs, fonts, mc):
    """Track enough text state to estimate where glyphs land."""
    if op in (b"BDC", b"BMC"):
        tag = str(operands[0]) if operands else ""
        mcid = None
        if op == b"BDC" and len(operands) > 1:
            p = operands[1].get_object() if hasattr(operands[1], "get_object") else operands[1]
            if isinstance(p, DictionaryObject) and "/MCID" in p:
                mcid = int(num(p["/MCID"]))
        t["inner"].append((tag, mcid))
        if mcid is not None:
            t["inner_mcids"].append(mcid)
        return
    if op == b"EMC":
        if t["inner"]:
            t["inner"].pop()
        return
    if op == b"Tf" and len(operands) == 2:
        t["font"] = operands[0]
        t["size"] = num(operands[1], 12.0)
        f = fonts.get(operands[0]) if fonts else None
        f = f.get_object() if f is not None else None
        t["two_byte"] = bool(f is not None and f.get("/Subtype") == "/Type0")
        return
    if op == b"Tc" and operands:
        t["tc"] = num(operands[0])
        return
    if op == b"Tw" and operands:
        t["tw"] = num(operands[0])
        return
    if op == b"Tz" and operands:
        t["tz"] = num(operands[0], 100.0) / 100.0
        return
    if op == b"TL" and operands:
        t["tl"] = num(operands[0])
        return
    if op == b"Ts" and operands:
        t["rise"] = num(operands[0])
        return
    if op == b"Tm" and len(operands) == 6:
        t["tm"] = t["tlm"] = tuple(num(v) for v in operands)
        return
    if op in (b"Td", b"TD") and len(operands) == 2:
        tx, ty = num(operands[0]), num(operands[1])
        if op == b"TD":
            t["tl"] = -ty
        t["tm"] = t["tlm"] = mult((1, 0, 0, 1, tx, ty), t["tlm"])
        return
    if op == b"T*":
        t["tm"] = t["tlm"] = mult((1, 0, 0, 1, 0, -t["tl"]), t["tlm"])
        return
    if op == b"cm" and len(operands) == 6:
        gs["ctm"] = mult(tuple(num(v) for v in operands), gs["ctm"])
        return
    if op in SHOW_TEXT:
        if op in (b"'", b'"'):
            t["tm"] = t["tlm"] = mult((1, 0, 0, 1, 0, -t["tl"]), t["tlm"])
            if op == b'"' and len(operands) == 3:
                t["tw"], t["tc"] = num(operands[0]), num(operands[1])
        parts = operands[-1] if op != b"TJ" else (operands[0] if operands else [])
        if op != b"TJ":
            parts = [parts]
        fs, tz = t["size"], t["tz"]
        width = 0.0
        for p in parts:
            if isinstance(p, (bytes, str)) or hasattr(p, "original_bytes"):
                raw = p.original_bytes if hasattr(p, "original_bytes") else (
                    p.encode("latin-1", "replace") if isinstance(p, str) else p)
                n = len(raw) // 2 if t["two_byte"] else len(raw)
                spaces = raw.count(b" ") if not t["two_byte"] else 0
                width += (n * 0.5 * fs + n * t["tc"] + spaces * t["tw"]) * tz
            else:
                width -= num(p) / 1000.0 * fs * tz
        trm = mult(t["tm"], gs["ctm"])
        box = intersect(rect_bbox(trm, 0, -0.25 * fs + t["rise"], max(width, 0.1), 0.85 * fs + t["rise"]), gs["clip"])
        t["box"] = union(t["box"], box)
        # One text object can hold several tagged pieces (a figure label, then
        # body paragraphs): keep each piece's own box.
        inner = next((m for _, m in reversed(t["inner"]) if m is not None), None)
        if inner is None and t["inner_mcids"]:  # text outside the inner pieces: its enclosing MCID
            inner = next((m for _, m in reversed(mc) if m is not None), None)
        if inner is not None:
            t["mcid_boxes"][inner] = union(t["mcid_boxes"].get(inner), box)
        t["tm"] = mult((1, 0, 0, 1, width, 0), t["tm"])
        if t["mcid"] is None:
            for tag, m in reversed(t["inner"]):
                if m is not None:
                    t["mcid"] = m
                    break
        if any(tag == "/Artifact" for tag, _ in t["inner"]):
            t["artifact"] = True


def item_locked(item):
    return item["mcid"] is not None or item["artifact"]


# --------------------------------------------------------------------------
# choosing where to put BDC/EMC for a set of selected items
# --------------------------------------------------------------------------


def wrap_spans(root: Block, items, selected: set):
    """Return [(start_op, end_op)] ranges that cover the selected items and
    nothing else that is visible, while staying properly nested with
    q/Q, BT/ET and existing marked content."""
    stats = {}

    def walk(node):
        sel = oth = 0
        has_mcid = node.kind == "mc" and node.mcid is not None
        for ch in node.children:
            if isinstance(ch, Leaf):
                if ch.item is None:
                    continue
                if items[ch.item]["id"] in selected:
                    sel += 1
                else:
                    oth += 1
            else:
                s, o, m = walk(ch)
                sel += s
                oth += o
                has_mcid = has_mcid or m
        stats[id(node)] = (sel, oth, has_mcid)
        return sel, oth, has_mcid

    walk(root)
    spans = []

    def classify(ch):
        if isinstance(ch, Leaf):
            if ch.item is None:
                return "n"
            return "s" if items[ch.item]["id"] in selected else "o"
        sel, oth, mc = stats[id(ch)]
        if sel == 0:
            return "o" if (oth or mc) else "n"
        if oth == 0 and not mc:
            return "s"
        return "m"

    def visit(node):
        run = []

        def flush():
            while run and run[0][1] == "n":
                run.pop(0)
            while run and run[-1][1] == "n":
                run.pop()
            if any(c == "s" for _, c in run):
                spans.append((run[0][0].start, run[-1][0].end))
            run.clear()

        for ch in node.children:
            c = classify(ch)
            if c in ("s", "n"):
                run.append((ch, c))
            else:
                flush()
                if c == "m":
                    visit(ch)
        flush()

    visit(root)
    return spans


# --------------------------------------------------------------------------
# structure tree reading
# --------------------------------------------------------------------------


def load(data: bytes) -> PdfWriter:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        if not reader.decrypt(""):
            raise ValueError("This PDF is password protected.")
    return PdfWriter(clone_from=reader)


def page_index_map(writer):
    return {p.indirect_reference.idnum: i for i, p in enumerate(writer.pages)}


def resolve_role(s, rolemap):
    seen = 0
    while rolemap is not None and s in rolemap and seen < 10:
        s = rolemap[s]
        seen += 1
    return s


def _pg_index(pg, pmap):
    if isinstance(pg, IndirectObject):
        return pmap.get(pg.idnum)
    return None


def collect_mcids(k, pg, pmap, out, depth=0):
    if k is None or depth > 50:
        return
    ref = k if isinstance(k, IndirectObject) else None
    obj = k.get_object() if ref is not None else k
    if isinstance(obj, ArrayObject):
        for x in obj:
            collect_mcids(x, pg, pmap, out, depth + 1)
    elif isinstance(obj, (NumberObject, int)) and not isinstance(obj, bool):
        out.append((_pg_index(pg, pmap), int(obj)))
    elif isinstance(obj, DictionaryObject):
        if "/MCID" in obj:
            out.append((_pg_index(raw(obj, "/Pg", pg), pmap), int(num(obj["/MCID"]))))
        elif "/S" in obj:
            collect_mcids(raw(obj, "/K"), raw(obj, "/Pg", pg), pmap, out, depth + 1)


def existing_figures(writer):
    root = writer.root_object
    if "/StructTreeRoot" not in root:
        return []
    st = root["/StructTreeRoot"].get_object()
    rolemap = st.get("/RoleMap")
    rolemap = rolemap.get_object() if rolemap is not None else None
    pmap = page_index_map(writer)
    figs = []
    seen = set()

    def walk(k, pg, depth):
        if k is None or depth > 100:
            return
        ref = k if isinstance(k, IndirectObject) else None
        if ref is not None:
            if ref.idnum in seen:
                return
            seen.add(ref.idnum)
        obj = k.get_object() if ref is not None else k
        if isinstance(obj, ArrayObject):
            for x in obj:
                walk(x, pg, depth + 1)
            return
        if not isinstance(obj, DictionaryObject) or "/S" not in obj:
            return
        mypg = raw(obj, "/Pg", pg)
        if resolve_role(obj["/S"], rolemap) == "/Figure":
            mc = []
            collect_mcids(raw(obj, "/K"), mypg, pmap, mc)
            pages = [p for p, _ in mc if p is not None]
            page = pages[0] if pages else _pg_index(mypg, pmap)
            alt, repaired = decode_text(raw(obj, "/Alt"))
            figs.append(
                {
                    "structId": ref.idnum if ref is not None else None,
                    "page": page,
                    "mcids": [m for p, m in mc if p == page],
                    "alt": alt,
                    "repaired": repaired,
                }
            )
        else:
            walk(raw(obj, "/K"), mypg, depth + 1)

    walk(raw(st, "/K"), None, 0)
    return [f for f in figs if f["structId"] is not None and f["page"] is not None]


def document_info(writer):
    root = writer.root_object
    title = ""
    try:
        info = writer._info.get_object() if writer._info is not None else None
        if info is not None and "/Title" in info:
            title, _ = decode_text(info.raw_get("/Title"))
    except Exception:
        pass
    lang, _ = decode_text(raw(root, "/Lang"))
    return {
        "title": title,
        "lang": lang,
        "tagged": "/StructTreeRoot" in root,
        "pages": len(writer.pages),
    }


def page_payload(pa: PageAnalysis):
    """Compact JSON for the browser."""
    items = []
    for it in pa.items:
        b = it["bbox"]
        items.append(
            [
                it["id"],
                it["kind"],
                round(b[0], 2),
                round(b[1], 2),
                round(b[2], 2),
                round(b[3], 2),
                1 if item_locked(it) else 0,
                it["mcid"],
            ]
        )
    boxes = {str(k): [round(v, 2) for v in b] for k, b in pa.mcid_boxes.items() if b}
    return {"box": pa.box, "items": items, "mcidBoxes": boxes}


# --------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------


def read_numtree(node, out, depth=0):
    if node is None or depth > 32:
        return
    node = node.get_object()
    nums = node.get("/Nums")
    if nums is not None:
        nums = nums.get_object()
        for j in range(0, len(nums) - 1, 2):
            out[int(num(nums[j]))] = nums[j + 1]
    for kid in node.get("/Kids", []) or []:
        read_numtree(kid, out, depth + 1)


def _as_array(v):
    if v is None:
        return ArrayObject()
    obj = v.get_object() if isinstance(v, IndirectObject) else v
    if isinstance(obj, ArrayObject):
        return obj
    return ArrayObject([v])


def _elem_first_page(k, pg, pmap, depth=0):
    """Smallest page index referenced by a struct element (for ordering)."""
    if k is None or depth > 40:
        return None
    obj = k.get_object() if isinstance(k, IndirectObject) else k
    best = None
    if isinstance(obj, ArrayObject):
        for x in obj:
            p = _elem_first_page(x, pg, pmap, depth + 1)
            if p is not None and (best is None or p < best):
                best = p
        return best
    if isinstance(obj, DictionaryObject):
        mypg = raw(obj, "/Pg", pg)
        if "/MCID" in obj or "/S" in obj:
            best = _pg_index(mypg, pmap)
        if "/S" in obj:
            p = _elem_first_page(raw(obj, "/K"), mypg, pmap, depth + 1)
            if p is not None and (best is None or p < best):
                best = p
        return best
    if isinstance(obj, (NumberObject, int)):
        return _pg_index(pg, pmap)
    return None


def save(data: bytes, payload: dict) -> bytes:
    writer = load(data)
    root = writer.root_object
    pmap = page_index_map(writer)

    # ---- document-level properties ---------------------------------
    title = (payload.get("title") or "").strip()
    lang = (payload.get("lang") or "").strip()
    if title:
        writer.add_metadata({"/Title": title})
        vp = root.get("/ViewerPreferences")
        vp = vp.get_object() if vp is not None else DictionaryObject()
        vp[NameObject("/DisplayDocTitle")] = BooleanObject(True)
        root[NameObject("/ViewerPreferences")] = vp
    if lang:
        root[NameObject("/Lang")] = TextStringObject(lang)

    # ---- edits to figures that already exist ----------------------
    for edit in payload.get("existingEdits", []):
        obj = writer.get_object(int(edit["structId"]))
        if not isinstance(obj, DictionaryObject) or "/S" not in obj:
            continue
        alt = (edit.get("alt") or "").strip()
        if alt:
            obj[NameObject("/Alt")] = TextStringObject(alt)
        elif "/Alt" in obj:
            del obj["/Alt"]

    new_figs = payload.get("newFigures", [])
    if not new_figs:
        return _write(writer)

    # ---- structure tree scaffolding -------------------------------
    needs_tree = any(not f.get("decorative") for f in new_figs)
    st = st_ref = parent = parent_ref = None
    parent_tree = {}
    if needs_tree:
        if "/StructTreeRoot" in root:
            st_ref = root.raw_get("/StructTreeRoot")
            st = st_ref.get_object()
            if not isinstance(st_ref, IndirectObject):
                st_ref = writer._add_object(st)
                root[NameObject("/StructTreeRoot")] = st_ref
        else:
            st = DictionaryObject({NameObject("/Type"): NameObject("/StructTreeRoot")})
            st_ref = writer._add_object(st)
            root[NameObject("/StructTreeRoot")] = st_ref

        rolemap = st.get("/RoleMap")
        rolemap = rolemap.get_object() if rolemap is not None else None
        kids = _as_array(raw(st, "/K"))
        st[NameObject("/K")] = kids
        for k in kids:
            o = k.get_object()
            if isinstance(o, DictionaryObject) and resolve_role(o.get("/S"), rolemap) == "/Document":
                parent, parent_ref = o, k
                break
        if parent is None:
            if len(kids) == 0:
                parent = DictionaryObject(
                    {
                        NameObject("/Type"): NameObject("/StructElem"),
                        NameObject("/S"): NameObject("/Document"),
                        NameObject("/P"): st_ref,
                        NameObject("/K"): ArrayObject(),
                    }
                )
                parent_ref = writer._add_object(parent)
                kids.append(parent_ref)
            else:
                parent, parent_ref = st, st_ref
        if not isinstance(parent_ref, IndirectObject):
            # a direct-object Document: promote it so children can point at it
            idx = list(kids).index(parent_ref)
            parent_ref = writer._add_object(parent)
            kids[idx] = parent_ref
        parent[NameObject("/K")] = _as_array(raw(parent, "/K"))
        read_numtree(st.get("/ParentTree"), parent_tree)
        mi = root.get("/MarkInfo")
        mi = mi.get_object() if mi is not None else DictionaryObject()
        mi[NameObject("/Marked")] = BooleanObject(True)
        root[NameObject("/MarkInfo")] = mi

    next_key = max(
        [int(num(st.get("/ParentTreeNextKey"), 0)) if st is not None else 0]
        + [k + 1 for k in parent_tree]
        + [int(num(p.get("/StructParents"), -1)) + 1 for p in writer.pages]
        + [int(num(a.get("/StructParent"), -1)) + 1 for a in _all_annots(writer)]
    )

    created = []  # (page, top, ref)
    by_page = {}
    for f in new_figs:
        by_page.setdefault(int(f["page"]), []).append(f)

    for pidx, figs in sorted(by_page.items()):
        page = writer.pages[pidx]
        pa = analyze_page(page)
        by_id = {it["id"]: it for it in pa.items}

        plan = []  # (span, fig_index)
        for fi, f in enumerate(figs):
            sel = {int(i) for i in f.get("itemIds", []) if int(i) in by_id and not item_locked(by_id[int(i)])}
            if not sel:
                continue
            for span in wrap_spans(pa.root, pa.items, sel):
                plan.append((span, fi))
        if not plan:
            continue
        plan.sort()

        arr = None
        mcid = 0
        if any(not figs[fi].get("decorative") for _, fi in plan):
            key = page.get("/StructParents")
            if key is not None:
                key = int(num(key))
            if key is not None and key in parent_tree:
                arr = parent_tree[key].get_object()
            else:
                if key is None:
                    key = next_key
                    next_key += 1
                    page[NameObject("/StructParents")] = NumberObject(key)
                arr = ArrayObject()
                parent_tree[key] = writer._add_object(arr)
            mcid = max([len(arr)] + [m + 1 for m in pa.mcids])
            page[NameObject("/Tabs")] = NameObject("/S")

        before, after = {}, {}
        fig_mcids = {}
        for (s, e), fi in plan:
            if figs[fi].get("decorative"):
                before.setdefault(s, []).append(([NameObject("/Artifact")], b"BMC"))
            else:
                props = DictionaryObject({NameObject("/MCID"): NumberObject(mcid)})
                before.setdefault(s, []).append(([NameObject("/Figure"), props], b"BDC"))
                fig_mcids.setdefault(fi, []).append(mcid)
                mcid += 1
            after.setdefault(e, []).insert(0, ([], b"EMC"))

        new_ops = []
        for i, op in enumerate(pa.ops):
            new_ops.extend(before.get(i, ()))
            new_ops.append(op)
            new_ops.extend(after.get(i, ()))
        cs = ContentStream(None, writer)
        cs.operations = new_ops
        page.replace_contents(cs)

        page_ref = page.indirect_reference
        for fi in sorted(fig_mcids):  # newFigures order = the viewer's reading order
            mcids = fig_mcids[fi]
            f = figs[fi]
            bb = f.get("bbox") or [0, 0, 0, 0]
            elem = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/StructElem"),
                    NameObject("/S"): NameObject("/Figure"),
                    NameObject("/P"): parent_ref,
                    NameObject("/Pg"): page_ref,
                    NameObject("/K"): NumberObject(mcids[0]) if len(mcids) == 1
                    else ArrayObject([NumberObject(m) for m in mcids]),
                    NameObject("/A"): DictionaryObject(
                        {
                            NameObject("/O"): NameObject("/Layout"),
                            NameObject("/Placement"): NameObject("/Block"),
                            NameObject("/BBox"): ArrayObject([FloatObject(round(float(v), 2)) for v in bb]),
                        }
                    ),
                }
            )
            alt = (f.get("alt") or "").strip()
            if alt:
                elem[NameObject("/Alt")] = TextStringObject(alt)
            ref = writer._add_object(elem)
            while len(arr) <= max(mcids):
                arr.append(NullObject())
            for m in mcids:
                arr[m] = ref
            created.append((pidx, ref))

    # ---- hook the new elements into the tree in reading order -------
    if created and parent is not None:
        kids = parent["/K"]
        created.sort(key=lambda c: c[0])  # stable: keeps reading order within a page
        pages_of = [_elem_first_page(k, raw(parent, "/Pg"), pmap) for k in kids]
        for pidx, ref in created:
            pos = len(kids)
            for j, p in enumerate(pages_of):
                if p is not None and p > pidx:
                    pos = j
                    break
            kids.insert(pos, ref)
            pages_of.insert(pos, pidx)

    if st is not None:
        nums = ArrayObject()
        for k in sorted(parent_tree):
            nums.append(NumberObject(k))
            nums.append(parent_tree[k])
        st[NameObject("/ParentTree")] = writer._add_object(DictionaryObject({NameObject("/Nums"): nums}))
        st[NameObject("/ParentTreeNextKey")] = NumberObject(max([next_key] + [k + 1 for k in parent_tree]))

    return _write(writer)


def _all_annots(writer):
    for pg in writer.pages:
        annots = pg.get("/Annots")
        if annots is None:
            continue
        for a in annots.get_object():
            a = a.get_object()
            if isinstance(a, DictionaryObject):
                yield a


def _write(writer):
    for page in writer.pages:
        try:
            page.compress_content_streams()
        except Exception:
            pass
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
