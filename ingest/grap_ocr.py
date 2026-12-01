"""Local OCR for scanned GRAP PDFs (RapidOCR, offline; no page leaves the machine).

Runs in its own Python 3.13 environment because onnxruntime has no Python 3.15 wheel yet
(Tesseract would need system packages). Writes {page: text} JSON; ingest.grap stores it.

    python ingest/grap_ocr.py in.pdf out.json [page ...]     # pages 1-based; default all
"""

import json
import sys


def ocr(pdf: str, pages: list[int] | None = None) -> dict[int, str]:
    import numpy as np
    import pypdfium2 as pdfium
    from rapidocr_onnxruntime import RapidOCR

    engine, doc, out = RapidOCR(), pdfium.PdfDocument(pdf), {}
    for i in pages or range(1, len(doc) + 1):
        img = np.asarray(doc[i - 1].render(scale=200 / 72).to_pil().convert("RGB"))
        result, _ = engine(img)
        lines = sorted(result or [], key=lambda r: (round(r[0][0][1] / 15), r[0][0][0]))
        rows, last_y = [], None
        for box, text, _score in lines:  # join boxes on the same printed line
            y = round(box[0][1] / 15)
            if rows and y == last_y:
                rows[-1] += " " + text
            else:
                rows.append(text)
            last_y = y
        out[i] = "\n".join(rows)
    return out


if __name__ == "__main__":
    src, dst, *pg = sys.argv[1:]
    with open(dst, "w") as f:
        json.dump(ocr(src, [int(p) for p in pg] or None), f, ensure_ascii=False)
