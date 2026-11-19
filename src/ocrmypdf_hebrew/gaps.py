"""Word-gap workaround for OCRmyPDF #1782 (no space between the words of RTL lines).

No imports beyond the standard library: shared by the paddleocr-hebrew engine (``layout``) and
the Tesseract word-order mode (``tessorder``).

OCRmyPDF (17.13) writes a space after a word only when the next word in the line starts further
right. In an RTL line the next word is to the left, so no word gets a space and PDF text
extractors infer word breaks from geometry alone: boxes that touch or overlap are read as one
word ("מסקבלה"). ``ensure_gaps`` pulls such neighbours apart.
"""
from __future__ import annotations

# Minimum horizontal gap between neighbouring words, as a fraction of line height.
# Never take more than MAX_TRIM of a box.
MIN_GAP = 0.2
MAX_TRIM = 0.25


def ensure_gaps(words: list[dict], line_h: float) -> None:
    """In place: pull apart touching/overlapping word boxes of one line.

    ``words``: dicts with ``"bbox": [x1, y1, x2, y2]`` (a mutable list). Words that share a
    ``"tok"`` (pieces of one split token) are left touching.
    """
    xs = sorted(words, key=lambda w: w["bbox"][0])
    need = MIN_GAP * line_h
    for a, b in zip(xs, xs[1:]):
        gap = b["bbox"][0] - a["bbox"][2]
        if gap >= need or (a.get("tok") is not None and a.get("tok") == b.get("tok")):
            continue
        cut = (need - gap) / 2
        ca = min(cut, MAX_TRIM * (a["bbox"][2] - a["bbox"][0]))
        cb = min(cut, MAX_TRIM * (b["bbox"][2] - b["bbox"][0]))
        a["bbox"][2] = int(round(a["bbox"][2] - ca))
        b["bbox"][0] = int(round(b["bbox"][0] + cb))
