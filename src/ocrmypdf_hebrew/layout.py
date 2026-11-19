"""Turn recognized words into ordered lines and an OCRmyPDF OcrElement tree.

Pure functions, no models: unit-testable on fixed word lists.

A *word* is ``{"bbox": [x1, y1, x2, y2], "text": str}`` in page-image pixels
(top-left origin), text in LOGICAL Unicode order, as returned by
``paddleocr_hebrew.HebrewOCR.read_array(...)["words"]``.
"""
from __future__ import annotations

import re
import statistics
import unicodedata

from paddleocr_hebrew.heb_postprocess import cluster_rows, fix_geresh_yod_token

# ensure_gaps: our detector boxes are unclip-expanded (ratio 1.3) and ~10% of neighbours touch
# or overlap; they are pulled apart so PDF extractors see word breaks (OCRmyPDF #1782).
from .gaps import MAX_TRIM, MIN_GAP, ensure_gaps  # noqa: F401  (re-exported)

# A gap wider than this many median word heights splits a row into separate
# lines (column gutter, table cell). Normal Hebrew word spacing is ~0.3-0.7 h.
GUTTER_FACTOR = 2.0

# Boxes at least this many times taller than wide hold vertical text (margin
# notes such as "הופק באמצעות Priority ©"). The recognizer reads horizontally and
# returns garbage for them (e.g. 'Group D'), so drop them unless they are a single
# character (a narrow letter or digit is legitimately tall and thin).
VERTICAL_RATIO = 2.5


# A Hebrew prefix glued to a number or Latin word: ב-3.5, ה-CEO, ל-20%, ב2024, וב-2025.
# OCRmyPDF (17.13) writes an RTL word into the PDF fully reversed (text[::-1]) and
# relies on the extractor's BiDi to reverse it back. That is right for pure Hebrew
# but scrambles the LTR part of these tokens: ב-2024 extracts as ב-4202, so the number
# is wrong on copy/paste and not found by search. Rendered as two words (Hebrew prefix,
# then the LTR part as its own LTR word) the number survives. The two pieces share a
# token id so the sidecar text and the gap fixer keep them together.
_MIXED = re.compile(r"^([א-ת][א-ת'\"׳״]{0,3}[-־]?)"
                    r"([0-9A-Za-z][^֐-׿]*)$")


def split_mixed(word: dict, tok: int) -> list[dict]:
    """Split one recognized word into Hebrew prefix + LTR part, boxes in proportion
    to character counts (prefix on the right). Unmatched words come back as is."""
    m = _MIXED.match(word.get("text", ""))
    if not m:
        return [word]
    he, ltr = m.groups()
    x1, y1, x2, y2 = word["bbox"]
    xs = int(round(x2 - (x2 - x1) * len(he) / (len(he) + len(ltr))))
    return [{"bbox": [xs, y1, x2, y2], "text": he, "tok": tok},
            {"bbox": [x1, y1, xs, y2], "text": ltr, "tok": tok}]


def is_vertical_garbage(word: dict) -> bool:
    x1, y1, x2, y2 = word["bbox"]
    w, h = max(1, x2 - x1), y2 - y1
    return h >= VERTICAL_RATIO * w and len(word["text"].replace(" ", "")) >= 2

_HEB = re.compile(r"[֐-׿]")
# numeric-gated page/section refs where the yod-form is also a real word
# (mirrors paddleocr_hebrew.heb_postprocess._GY_PAGEREF, applied per word)
_PAGEREF = {"עמי": "עמ'", "מסי": "מס'", "סיק": 'ס"ק'}


def word_direction(text: str) -> str:
    """First strong bidi character decides; digits/punctuation only -> ltr."""
    for ch in text:
        bidi = unicodedata.bidirectional(ch)
        if bidi in ("R", "AL"):
            return "rtl"
        if bidi == "L":
            return "ltr"
    return "ltr"


def word_language(text: str) -> str:
    return "heb" if _HEB.search(text) else "eng"


def _split_at_gutters(row: list[dict], median_h: float) -> list[list[dict]]:
    """Split one page-wide row into segments wherever the horizontal gap between
    neighbouring words exceeds GUTTER_FACTOR x median word height."""
    xs = sorted(row, key=lambda w: w["bbox"][0])
    segs, cur = [], [xs[0]]
    for w in xs[1:]:
        gap = w["bbox"][0] - max(p["bbox"][2] for p in cur)
        if gap > GUTTER_FACTOR * median_h:
            segs.append(cur)
            cur = [w]
        else:
            cur.append(w)
    segs.append(cur)
    return segs


def _cx(w: dict) -> float:
    return (w["bbox"][0] + w["bbox"][2]) / 2


def order_line(seg: list[dict]) -> tuple[list[dict], str]:
    """Logical word order for one line segment, and its base direction.

    Base direction is RTL if the segment holds any Hebrew (our documented rule:
    LTR only for lines with zero Hebrew; UAX#9 first-strong is wrong for lines
    like ``EU REGULATION ABC מסמך``). In an RTL line, words are taken right to
    left, then each run of consecutive left-to-right words (English, numbers) is
    flipped back, because such a run is laid out left to right on the page:
    ``Hello 2024`` inside Hebrew sits as ``Hello`` (left) ``2024`` (right).
    """
    if not any(_HEB.search(w["text"]) for w in seg):
        return sorted(seg, key=_cx), "ltr"
    by_pos = sorted(seg, key=lambda w: -_cx(w))
    out, run = [], []
    for w in by_pos:
        if word_direction(w["text"]) == "ltr":
            run.append(w)
        else:
            out.extend(reversed(run)); run = []
            out.append(w)
    out.extend(reversed(run))
    return out, "rtl"


def _fix_word_texts(ordered: list[dict]) -> list[str]:
    """Geresh/gershayim <- yod repair, per word so bboxes stay attached:
    whitelist tokens, plus page refs (עמ' / מס' / ס"ק) when the next word in
    reading order starts with a digit."""
    texts = [fix_geresh_yod_token(w["text"]) for w in ordered]
    for i, t in enumerate(texts[:-1]):
        if t in _PAGEREF and texts[i + 1][:1].isdigit():
            texts[i] = _PAGEREF[t]
    return texts


def build_lines(words: list[dict], row_tolerance: float = 0.5, split_tokens: bool = True) -> list[dict]:
    """Group words into lines in reading order.

    Returns ``[{"bbox", "direction", "words": [{"bbox", "text", "direction"[, "tok"]}...]}]``,
    lines top-to-bottom; within a page-wide row, RTL rows list their right-hand
    segment first. Words inside a line are in logical order (rightmost first for
    RTL lines). Words that share a ``tok`` are pieces of one recognized token
    (see ``split_mixed``).
    """
    words = [w for w in words if w.get("text", "").strip() and not is_vertical_garbage(w)]
    if not words:
        return []
    if split_tokens:
        words = [p for i, w in enumerate(words) for p in split_mixed(w, i)]
    median_h = statistics.median(w["bbox"][3] - w["bbox"][1] for w in words)
    lines = []
    for row in cluster_rows(words, row_tolerance):
        segs = _split_at_gutters(row, median_h)
        row_dir = "rtl" if any(_HEB.search(w["text"]) for w in row) else "ltr"
        segs.sort(key=lambda s: min(w["bbox"][0] for w in s), reverse=(row_dir == "rtl"))
        for seg in segs:
            ordered, direction = order_line(seg)
            texts = _fix_word_texts(ordered)
            out_words = [{"bbox": list(map(int, w["bbox"])), "text": t, "direction": word_direction(t),
                          **({"tok": w["tok"]} if "tok" in w else {})}
                         for w, t in zip(ordered, texts) if t.strip()]
            if not out_words:
                continue
            ensure_gaps(out_words, max(w["bbox"][3] for w in out_words) - min(w["bbox"][1] for w in out_words))
            bb = [min(w["bbox"][0] for w in out_words), min(w["bbox"][1] for w in out_words),
                  max(w["bbox"][2] for w in out_words), max(w["bbox"][3] for w in out_words)]
            lines.append({"bbox": bb, "direction": direction, "words": out_words})
    return lines


def line_text(words: list[dict]) -> str:
    """Logical-order text of one line; pieces of one split token are rejoined."""
    out = ""
    for i, w in enumerate(words):
        glued = i and w.get("tok") is not None and w.get("tok") == words[i - 1].get("tok")
        out += ("" if glued or not i else " ") + w["text"]
    return out


def lines_text(lines: list[dict]) -> str:
    """Plain text (logical order), one line per line, for the sidecar file."""
    return "\n".join(line_text(ln["words"]) for ln in lines) + ("\n" if lines else "")


def to_ocr_tree(lines: list[dict], width: int, height: int, dpi: float, page_number: int):
    """Build the OcrElement page tree OCRmyPDF's fpdf2 renderer consumes."""
    from ocrmypdf.hocrtransform import BoundingBox, OcrClass, OcrElement

    def box(b):
        return BoundingBox(left=float(b[0]), top=float(b[1]), right=float(b[2]), bottom=float(b[3]))

    children = []
    for ln in lines:
        children.append(OcrElement(
            ocr_class=OcrClass.LINE,
            bbox=box(ln["bbox"]),
            direction=ln["direction"],
            language="heb" if ln["direction"] == "rtl" else "eng",
            children=[OcrElement(ocr_class=OcrClass.WORD, bbox=box(w["bbox"]), text=w["text"],
                                 direction=w["direction"], language=word_language(w["text"]))
                      for w in ln["words"]],
        ))
    return OcrElement(
        ocr_class=OcrClass.PAGE,
        bbox=BoundingBox(left=0, top=0, right=width, bottom=height),
        dpi=float(dpi),
        page_number=page_number,
        children=children,
    )
