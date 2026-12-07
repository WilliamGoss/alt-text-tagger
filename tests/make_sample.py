"""Build tests/sample.pdf: an untagged 2-page PDF with raster images, a clipped
image, a vector bar chart, a decorative rule and a form XObject."""

import os
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))


def gradient(w, h):
    px = bytearray()
    for y in range(h):
        for x in range(w):
            px += bytes((int(255 * x / (w - 1)), int(255 * y / (h - 1)), 160))
    return bytes(px)


def build(path):
    objs = {}

    def stream(dict_src, data, compress=True):
        if compress:
            data = zlib.compress(data)
            dict_src += " /Filter /FlateDecode"
        return f"<< {dict_src} /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"

    img = gradient(32, 24)
    objs[5] = stream("/Type /XObject /Subtype /Image /Width 32 /Height 24 /ColorSpace /DeviceRGB /BitsPerComponent 8", img)
    objs[6] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"

    page1 = b"""
BT /F1 24 Tf 72 730 Td (Quarterly Report) Tj ET
BT /F1 11 Tf 72 705 Td 14 TL (Sales grew in every region this quarter. The photo and chart below) Tj T* (summarise the results.) Tj ET
q 200 0 0 150 72 520 cm /Im1 Do Q
q 1 0 0 1 330 520 cm
0 0 0 RG 1 w 0 0 m 0 140 l S 0 0 m 200 0 l S
0.20 0.45 0.80 rg 15 0 30 60 re f 0.20 0.45 0.80 rg 60 0 30 95 re f
0.20 0.45 0.80 rg 105 0 30 120 re f 0.20 0.45 0.80 rg 150 0 30 80 re f
0 g BT /F1 8 Tf 20 -12 Td (Q1) Tj 45 0 Td (Q2) Tj 45 0 Td (Q3) Tj 45 0 Td (Q4) Tj ET
Q
q 0.6 G 0.5 w 72 490 m 540 490 l S Q
BT /F1 11 Tf 72 470 Td (A cropped detail of the photo:) Tj ET
q 72 300 150 120 re W n 400 0 0 300 20 250 cm /Im1 Do Q
BT /F1 11 Tf 260 360 Td (Body text next to the cropped image.) Tj ET
"""
    objs[7] = stream("", page1)

    # form xobject wrapping an image + a frame
    form = b"q 180 0 0 135 10 10 cm /Im1 Do Q 0 0 0 RG 2 w 5 5 190 145 re S"
    objs[8] = stream(
        "/Type /XObject /Subtype /Form /BBox [0 0 200 155] /Resources << /XObject << /Im1 5 0 R >> >>", form
    )
    page2 = b"""
BT /F1 18 Tf 72 730 Td (Appendix) Tj ET
q 1 0 0 1 72 520 cm /Fx1 Do Q
BT /F1 11 Tf 72 490 Td (Figure in a form XObject above.) Tj ET
"""
    objs[9] = stream("", page2)

    res = "<< /Font << /F1 6 0 R >> /XObject << /Im1 5 0 R /Fx1 8 0 R >> >>"
    objs[3] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources {res} /Contents 7 0 R >>".encode()
    objs[4] = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources {res} /Contents 9 0 R >>".encode()
    objs[2] = b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>"
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"

    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = {}
    for n in sorted(objs):
        offsets[n] = len(out)
        out += f"{n} 0 obj\n".encode() + objs[n] + b"\nendobj\n"
    xref = len(out)
    size = max(objs) + 1
    out += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for n in range(1, size):
        out += f"{offsets[n]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    with open(path, "wb") as fh:
        fh.write(out)


if __name__ == "__main__":
    p = os.path.join(HERE, "sample.pdf")
    build(p)
    print("wrote", p)
