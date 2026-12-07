"""End-to-end checks of tagger.save(): run with  python tests/test_tagger.py"""

import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import tagger  # noqa: E402
from pypdf import PdfReader  # noqa: E402
from pypdf.generic import DictionaryObject  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def check_nesting(writer):
    """Every page: BDC/BMC/EMC balanced, never interleaved with q/Q or BT/ET,
    and no MCID nested inside another MCID."""
    for i, page in enumerate(writer.pages):
        stack = []
        for operands, op in tagger.analyze_page(page).ops:
            if op in (b"q", b"BT"):
                stack.append(op)
            elif op in (b"BDC", b"BMC"):
                has_mcid = op == b"BDC" and isinstance(operands[1], DictionaryObject) and "/MCID" in operands[1]
                if has_mcid:
                    assert not any(isinstance(s, tuple) and s[1] for s in stack), f"nested MCID on page {i}"
                stack.append(("mc", has_mcid))
            elif op == b"Q":
                assert stack and stack.pop() == b"q", f"Q interleaves marked content on page {i}"
            elif op == b"ET":
                assert stack and stack.pop() == b"BT", f"ET interleaves marked content on page {i}"
            elif op == b"EMC":
                assert stack and isinstance(stack.pop(), tuple), f"EMC mismatch on page {i}"
        assert not stack, f"unclosed on page {i}: {stack}"


def check_parent_tree(writer):
    st = writer.root_object["/StructTreeRoot"].get_object()
    tree = {}
    tagger.read_numtree(st["/ParentTree"], tree)
    for i, page in enumerate(writer.pages):
        pa = tagger.analyze_page(page)
        if not pa.mcids:
            continue
        arr = tree[int(page["/StructParents"])].get_object()
        for m in pa.mcids:
            elem = arr[m].get_object()
            assert elem.raw_get("/Pg").idnum == page.indirect_reference.idnum, "Pg mismatch"
            k = elem["/K"]
            ks = [int(x) for x in k] if hasattr(k, "__iter__") else [int(k)]
            assert m in ks, f"MCID {m} not in its element's K"
    return tree


def main():
    data = open(os.path.join(HERE, "sample.pdf"), "rb").read()

    # ---------- round 1: untagged file -----------------------------------
    payload = {
        "title": "Quarterly Report",
        "lang": "en-US",
        "newFigures": [
            {"page": 0, "itemIds": [15], "alt": "Photo of the team at the regional office.", "bbox": [72, 520, 272, 670]},
            # bar chart: axes, bars and the Q1..Q4 labels (one BT block)
            {"page": 0, "itemIds": [21, 24, 28, 31, 34, 37, 40], "alt": "Bar chart: sales Q1 60, Q2 95, Q3 120, Q4 80.",
             "bbox": [330, 506, 530, 660]},
            {"page": 0, "itemIds": [55], "decorative": True, "bbox": [72, 490, 540, 490]},
            {"page": 0, "itemIds": [69], "alt": "Close-up of the team photo.", "bbox": [72, 300, 222, 420]},
            {"page": 1, "itemIds": [7], "alt": "Framed copy of the team photo.", "bbox": [72, 520, 272, 675]},
        ],
    }
    out1 = tagger.save(data, payload)
    PdfReader(io.BytesIO(out1))  # parses
    w1 = tagger.load(out1)
    check_nesting(w1)
    check_parent_tree(w1)
    figs = tagger.existing_figures(w1)
    print("round 1 figures:", [(f["page"], f["mcids"], f["alt"][:25]) for f in figs])
    assert len(figs) == 4, figs
    assert [f["alt"] for f in figs][:2] == [payload["newFigures"][0]["alt"], payload["newFigures"][1]["alt"]]
    info = tagger.document_info(w1)
    assert info == {"title": "Quarterly Report", "lang": "en-US", "tagged": True, "pages": 2}, info
    root = w1.root_object
    assert root["/MarkInfo"]["/Marked"] is True or bool(root["/MarkInfo"]["/Marked"])
    assert bool(root["/ViewerPreferences"]["/DisplayDocTitle"])
    ops = [op for _, op in tagger.analyze_page(w1.pages[0]).ops]
    assert ops.count(b"BMC") == 1, "decorative rule should be one Artifact"
    # the chart's 7 items should collapse into a single marked-content sequence
    pa = tagger.analyze_page(w1.pages[0])
    chart_mcids = {it["mcid"] for it in pa.items if it["id"] in range(20, 50)}
    print("chart MCIDs:", chart_mcids)
    assert len(chart_mcids) == 1
    # untouched text stays untagged
    assert all(it["mcid"] is None for it in pa.items if it["kind"] == "text" and it["start"] < 10)

    # ---------- round 2: already-tagged file ----------------------------
    pa = tagger.analyze_page(w1.pages[0])
    title_item = next(it for it in pa.items if it["kind"] == "text")
    payload2 = {
        "existingEdits": [{"structId": figs[0]["structId"], "alt": "Edited alt text."}],
        "newFigures": [{"page": 0, "itemIds": [title_item["id"]], "alt": "Logo-style heading", "bbox": list(title_item["bbox"])}],
    }
    out2 = tagger.save(out1, payload2)
    w2 = tagger.load(out2)
    check_nesting(w2)
    tree = check_parent_tree(w2)
    figs2 = tagger.existing_figures(w2)
    print("round 2 figures:", [(f["page"], f["mcids"], f["alt"][:25]) for f in figs2])
    assert len(figs2) == 5
    assert "Edited alt text." in [f["alt"] for f in figs2]
    assert len(tree) == 2

    # pages keep their text
    text = PdfReader(io.BytesIO(out2)).pages[0].extract_text()
    assert "Quarterly Report" in text and "Body text" in text

    with open(os.path.join(HERE, "sample_tagged.pdf"), "wb") as fh:
        fh.write(out1)
    test_encoding(out1)
    print("OK - wrote tests/sample_tagged.pdf")


def test_encoding(tagged: bytes):
    from pypdf.generic import ByteStringObject, NameObject, create_string_object

    # decode_text on its own
    s = "Teaser illustrating the SPIDER interface"
    cases = {
        b"\xff\xfe" + s.encode(): (s, True),             # the bug: LE BOM + 8-bit text
        b"\xfe\xff" + s.encode(): (s, True),
        b"\xfe\xff" + s.encode("utf-16-be"): (s, False),  # proper UTF-16BE
        b"\xff\xfe" + s.encode("utf-16-le"): (s, False),
        b"\xfe\xff" + "日本語の図".encode("utf-16-be"): ("日本語の図", False),
        s.encode(): (s, False),
    }
    for raw_bytes, want in cases.items():
        got = tagger.decode_text(create_string_object(raw_bytes))
        assert got == want, (raw_bytes[:8], got)
    # pypdf loads many strings (e.g. hex strings) as ByteStringObject; str() of
    # those guesses UTF-16 for even-length data. Both lengths must read correctly.
    for txt in ("Teaser illustrating the SPIDER", "Figure 3 presents a SPIDER node"):
        assert tagger.decode_text(ByteStringObject(txt.encode())) == (txt, False), txt
    assert tagger.decode_text(ByteStringObject("café".encode("latin-1"))) == ("café", False)

    # a tagged file whose existing /Alt has the bad encoding
    w = tagger.load(tagged)
    fig = tagger.existing_figures(w)[0]
    w.get_object(fig["structId"])[NameObject("/Alt")] = ByteStringObject(b"\xff\xfe" + s.encode())
    bad = io.BytesIO()
    w.write(bad)
    figs = tagger.existing_figures(tagger.load(bad.getvalue()))
    assert figs[0]["alt"] == s and figs[0]["repaired"], figs[0]
    # saving writes it back correctly (the app sends repaired alts as edits)
    fixed = tagger.save(bad.getvalue(), {"existingEdits": [{"structId": figs[0]["structId"], "alt": figs[0]["alt"]}]})
    again = tagger.existing_figures(tagger.load(fixed))[0]
    assert again["alt"] == s and not again["repaired"], again
    print("encoding repair OK")


if __name__ == "__main__":
    main()
