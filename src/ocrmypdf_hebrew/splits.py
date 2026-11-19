"""Rejoin left-to-right tokens that the word detector cut in two (long numbers, amounts, e-mail).

paddleocr-hebrew's word detector sometimes covers one long left-to-right token with two
overlapping boxes, and each box is then read on its own:

    0585769628          ->  058 | 5769628
    12,203.39           ->  12,203 | 3.39          (the character under the overlap is read twice)
    name39@gmail.com    ->  name39 | 9@gmail.com

Joining the two texts would keep the doubled character, so the pieces are read again as one
crop. Neighbours on a row that hold no Hebrew and sit at most ``MAX_GAP`` line heights apart are
joined into one box and passed to the recognizer once more. If the new reading has no space, it
replaces the pieces; if it has a space, the pieces really were separate tokens and are kept.

A second, related defect: the detector's box can end inside the last character, and a final
``0`` cut at its right edge reads as ``C`` or ``O`` (``21,000.0C``, ``1.0C``, ``0.OC``). Such words
(digits followed by C/O, no Hebrew) are read once more from a slightly wider crop and take the new
reading only if it is all digits and punctuation, about as long as before.

Re-reads use a crop ``PAD_X`` line heights wider on each side, which is what fixes the cut
characters. Pure geometry and a ``reread(boxes) -> texts`` callable, so the decision logic is
testable without models. ``repair_tokens`` is the entry point the engine calls.
"""
from __future__ import annotations

import re
from typing import Callable, Sequence

_HEB = re.compile(r"[֐-׿]")
_LTR_HINT = re.compile(r"[0-9@]")

# Pieces of one token overlap or touch: their boxes are expanded by the detector (unclip 1.3),
# so the gap between them is negative or a few pixels. Separate words on a row are a space
# apart, which is roughly 0.25-0.6 of the line height after expansion.
MAX_GAP = 0.15          # in line heights (min of the two box heights); negative = overlap
MIN_V_OVERLAP = 0.6     # vertical overlap / smaller height: same text line
MAX_H_RATIO = 1.5       # box heights this different are not one token
MAX_GROUP = 4           # pieces joined at most
PAD_X = 0.1             # re-read crop: extra width on each side, in line heights

# A number whose last character was cut at the box edge: 21,000.0C, 1.0C, 0.OC
_EDGE = re.compile(r"[\d.,]*\d[.,]?[OoCc]+|[\d.,]*[.,][OoCc]+")
_LETTER = re.compile(r"[A-Za-z\u0590-\u05FF]")


def _h(w: dict) -> float:
    return max(1.0, w["bbox"][3] - w["bbox"][1])


def _joinable(a: dict, b: dict) -> bool:
    """a is left of b. Both LTR-only, one holds a digit or '@', on one line, touching."""
    ta, tb = a.get("text", ""), b.get("text", "")
    if not ta.strip() or not tb.strip() or _HEB.search(ta) or _HEB.search(tb):
        return False
    if not (_LTR_HINT.search(ta) or _LTR_HINT.search(tb)):
        return False
    ha, hb = _h(a), _h(b)
    if max(ha, hb) / min(ha, hb) > MAX_H_RATIO:
        return False
    ov = min(a["bbox"][3], b["bbox"][3]) - max(a["bbox"][1], b["bbox"][1])
    if ov < MIN_V_OVERLAP * min(ha, hb):
        return False
    gap = b["bbox"][0] - a["bbox"][2]
    return gap <= MAX_GAP * min(ha, hb) and b["bbox"][2] > a["bbox"][2]


def candidate_groups(words: Sequence[dict]) -> list[list[int]]:
    """Index groups (left to right) of neighbouring pieces that may be one token.

    A piece's right neighbour is the nearest word to its right on the same line; Hebrew words
    count as neighbours too, so a Hebrew word between two numbers keeps them apart.
    """
    n = len(words)
    right = [None] * n
    for i, a in enumerate(words):
        best, best_x = None, None
        for j, b in enumerate(words):
            if j == i or b["bbox"][0] < a["bbox"][0] or b["bbox"][2] <= a["bbox"][2]:
                continue
            ov = min(a["bbox"][3], b["bbox"][3]) - max(a["bbox"][1], b["bbox"][1])
            if ov < MIN_V_OVERLAP * min(_h(a), _h(b)):
                continue
            if best is None or b["bbox"][0] < best_x:
                best, best_x = j, b["bbox"][0]
        if best is not None and _joinable(a, words[best]):
            right[i] = best
    has_left = {j for j in right if j is not None}
    groups = []
    for i in range(n):
        if right[i] is None or i in has_left:
            continue
        g = [i]
        while right[g[-1]] is not None and len(g) < MAX_GROUP and right[g[-1]] not in g:
            g.append(right[g[-1]])
        groups.append(g)
    return groups


def union_box(ws: Sequence[dict]) -> list[int]:
    return [min(w["bbox"][0] for w in ws), min(w["bbox"][1] for w in ws),
            max(w["bbox"][2] for w in ws), max(w["bbox"][3] for w in ws)]


def accept(reread: str, pieces: Sequence[str]) -> bool:
    """Take the joined reading only if it is one LTR token about as long as the pieces."""
    t = reread.strip()
    if not t or " " in t or _HEB.search(t):
        return False
    total = sum(len(p.strip()) for p in pieces)
    return max(len(p.strip()) for p in pieces) < len(t) <= total + 1


def edge_suspects(words: Sequence[dict], skip: set = frozenset()) -> list[int]:
    """Words that look like a number whose last character was cut at the box edge."""
    return [i for i, w in enumerate(words)
            if i not in skip and not _HEB.search(w.get("text", "")) and _EDGE.fullmatch(w.get("text", "").strip())]


def accept_edge(reread: str, original: str) -> bool:
    """Take the wider re-read only if it is all digits and punctuation, about as long as before."""
    t = reread.strip()
    return bool(t) and " " not in t and not _LETTER.search(t) and abs(len(t) - len(original.strip())) <= 1


def repair_tokens(words: list[dict], reread: Callable[[list[list[int]]], list[str]]) -> tuple[list[dict], dict]:
    """Rejoin split tokens and re-read edge-cut numbers, with one ``reread`` call for all boxes.

    ``reread`` gets a list of boxes and returns one text per box. Returns the new word list and
    counts ``{"merged": groups joined, "edge": words re-read}``.
    """
    groups = candidate_groups(words)
    in_groups = {i for g in groups for i in g}
    suspects = edge_suspects(words, in_groups)
    stats = {"merged": 0, "edge": 0}
    if not groups and not suspects:
        return words, stats
    boxes = [union_box([words[i] for i in g]) for g in groups] + [list(words[i]["bbox"]) for i in suspects]
    texts = reread(boxes)
    drop, add, replace = set(), [], {}
    for g, box, t in zip(groups, boxes, texts):
        if accept(t, [words[i]["text"] for i in g]):
            drop.update(g)
            add.append({"bbox": box, "text": t.strip()})
            stats["merged"] += 1
    for i, t in zip(suspects, texts[len(groups):]):
        if accept_edge(t, words[i]["text"]) and t.strip() != words[i]["text"].strip():
            replace[i] = {**words[i], "text": t.strip()}
            stats["edge"] += 1
    if not drop and not replace:
        return words, stats
    return [replace.get(i, w) for i, w in enumerate(words) if i not in drop] + add, stats


def merge_split_tokens(words: list[dict], reread: Callable[[list[list[int]]], list[str]]) -> tuple[list[dict], int]:
    """Only the rejoin step of ``repair_tokens``. Returns (new word list, groups merged)."""
    groups = candidate_groups(words)
    if not groups:
        return words, 0
    boxes = [union_box([words[i] for i in g]) for g in groups]
    texts = reread(boxes)
    drop, add = set(), []
    for g, box, t in zip(groups, boxes, texts):
        if accept(t, [words[i]["text"] for i in g]):
            drop.update(g)
            add.append({"bbox": box, "text": t.strip()})
    if not add:
        return words, 0
    return [w for i, w in enumerate(words) if i not in drop] + add, len(add)


def recognizer_reread(img_bgr, ocr, rec_mode: str = "cascade", pad_x: float = PAD_X) -> Callable[[list[list[int]]], list[str]]:
    """A ``reread`` for ``merge_split_tokens`` backed by a paddleocr-hebrew ``HebrewOCR``: crops the
    page image (``pad_x`` line heights wider on each side) and runs the same recognizer and
    post-processing as ``HebrewOCR.read_array``."""
    from paddleocr_hebrew.detect import crop_bbox
    from paddleocr_hebrew.heb_postprocess import post_process

    def reread(boxes: list[list[int]]) -> list[str]:
        crops, idx = [], []
        for k, b in enumerate(boxes):
            x1, y1, x2, y2 = (int(v) for v in b)
            px = int(round(pad_x * (y2 - y1)))
            c = crop_bbox(img_bgr, [x1 - px, y1, x2 + px, y2])
            if c is not None:
                crops.append(c)
                idx.append(k)
        out = [""] * len(boxes)
        if crops:
            for k, t in zip(idx, ocr.rec.rec_crops(crops, mode=rec_mode)):
                out[k] = post_process(t) if getattr(ocr, "gershayim", True) else t
        return out

    return reread
