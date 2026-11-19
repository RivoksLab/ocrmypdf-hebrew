"""Fix Tesseract's word order on Hebrew lines that contain English words or numbers.

Tesseract picks one direction per paragraph (``ResultIterator::CurrentParagraphIsLtr``): the
leftmost word RTL gives RTL, else the rightmost word LTR gives LTR, else a word-majority vote
with ties going to LTR (numbers count as LTR words). Short Hebrew lines with as many English
words or numbers as Hebrew ones (headings, ``key: value`` fields, table cells, list items,
``תאריך: 04.11.2026``) therefore come out in left-to-right word order, English first.

This module puts the words of such lines back in reading order, from Tesseract's own word
boxes (TSV or hOCR). Plain text cannot be fixed afterwards: it has no boxes and no page context.

Rule (``page``, measured in our word-order study on synthetic pages; copied here, not imported):

- **Page gate:** only pages whose letters are at least 25% Hebrew are touched. Other pages keep
  Tesseract's order exactly (on English pages the reorder would ruin English lines that hold a
  Hebrew word).
- **Direction:** on such a page, every line that holds a Hebrew letter is read right to left.
  Lines without a Hebrew letter keep Tesseract's order.
- **Assembly ("v2"):** words are taken right to left; a run of left-to-right words is put back in
  left-to-right order. A run starts and ends on a Latin-only word, numbers and punctuation
  between Latin words belong to it, a word containing Hebrew never joins it, and punctuation or
  a number at the edge of a run stays on the Hebrew side.
- **conservative** (option): in Tesseract paragraphs of 2+ lines, only lines with at least as
  many Hebrew letters as Latin ones are reordered (protects English passages inside Hebrew pages,
  at the cost of most of the gain on forms).
- **cells** (option, not validated on real documents): on Hebrew pages every line is first cut
  at column gaps (more than 3x the median word height); the pieces are taken right to left and
  each is reordered as above. This is the only rule that fixes Latin-only cells of an RTL table
  row, but it also reverses the cell order of Latin-only lines.

Library use: ``reorder_tsv(text)`` / ``reorder_hocr(text)`` return a ``Result`` with the rewritten
document, the plain text and per-page counts. Command line (``hebrew-tess-order``)::

    tesseract page.png - -l heb+eng tsv | hebrew-tess-order
    hebrew-tess-order page.hocr --emit hocr -o page.fixed.hocr

No OCRmyPDF or model imports: standard library only.
"""
from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

from .gaps import ensure_gaps

HEB = re.compile(r"[א-ת]")                 # Hebrew letters
LAT = re.compile(r"[A-Za-z]")              # Latin letters for the word classes of the assembly
LAT_LETTERS = re.compile(r"[A-Za-zÀ-ɏ]")   # Latin letters counted for the page gate and conservative mode
# bidi controls Tesseract (and others) put into word text: LRM, RLM, ALM, embeddings, overrides,
# isolates, BOM. Stripped before classifying words, and from the words of rewritten lines.
BIDI_MARKS = dict.fromkeys(map(ord, "\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e"
                                    "\u2066\u2067\u2068\u2069\ufeff"))

PAGE_HEB_SHARE = 0.25     # page gate: Hebrew letters / (Hebrew + Latin letters)
GAP_FACTOR = 3.0          # cells: a gap wider than this many median word heights cuts a line

XHTML = "http://www.w3.org/1999/xhtml"
LINE_CLASSES = {"ocr_line", "ocr_header", "ocr_footer", "ocr_caption", "ocr_textfloat"}
_BBOX = re.compile(r"\bbbox\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)")


@dataclass(frozen=True)
class OrderOptions:
    conservative: bool = False
    cells: bool = False


# ------------------------------------------------------------------ the rule
def clean(text: str) -> str:
    """Word text without bidi controls and surrounding whitespace."""
    return (text or "").translate(BIDI_MARKS).strip()


def word_class(text: str) -> str:
    """H: contains a Hebrew letter; L: Latin letters, no Hebrew; N: neither (numbers, punctuation)."""
    if HEB.search(text):
        return "H"
    if LAT.search(text):
        return "L"
    return "N"


def page_is_hebrew(texts) -> bool:
    """Page gate: at least PAGE_HEB_SHARE of the page's letters are Hebrew."""
    joined = " ".join(texts)
    nh, nl = len(HEB.findall(joined)), len(LAT_LETTERS.findall(joined))
    return nh > 0 and nh >= PAGE_HEB_SHARE * (nh + nl)


def rtl_order(words: list[dict], idx: list[int] | None = None) -> list[int]:
    """Reading order of an RTL line ("v2" assembly). ``words``: dicts with ``left`` and ``text``;
    ``idx``: the words to order (default all). Returns indices into ``words``."""
    idx = list(range(len(words))) if idx is None else list(idx)
    seq = sorted(idx, key=lambda i: (words[i]["left"], i))[::-1]          # right to left
    cls = [word_class(words[i]["text"]) for i in seq]
    out, i = [], 0
    while i < len(seq):
        if cls[i] != "L":                     # Hebrew words, and numbers/punctuation not inside a run
            out.append(seq[i])
            i += 1
            continue
        j, last_l = i, i                      # a run: over L and N words up to the last Latin word
        while j < len(seq) and cls[j] != "H":
            if cls[j] == "L":
                last_l = j
            j += 1
        out += seq[i:last_l + 1][::-1]        # the run, back to left to right
        i = last_l + 1
    return out


def split_cells(words: list[dict]) -> list[list[int]]:
    """Cut a line at column gaps (> GAP_FACTOR x the median word height). Pieces left to right,
    each piece's indices in the original (Tesseract) order."""
    if len(words) < 2:
        return [list(range(len(words)))]
    hs = sorted(w["height"] for w in words)
    gap = GAP_FACTOR * hs[len(hs) // 2]
    vis = sorted(range(len(words)), key=lambda i: words[i]["left"])
    pieces, cur = [], [vis[0]]
    for a, b in zip(vis, vis[1:]):
        if words[b]["left"] - (words[a]["left"] + words[a]["width"]) > gap:
            pieces.append(cur)
            cur = []
        cur.append(b)
    pieces.append(cur)
    return [sorted(p) for p in pieces]


def _count(words, rx, idx=None) -> int:
    return sum(len(rx.findall(words[i]["text"])) for i in (range(len(words)) if idx is None else idx))


def line_order(words: list[dict], *, page_hebrew: bool, par_lines: int = 1,
               opts: OrderOptions = OrderOptions()) -> list[int]:
    """New word order of one line (indices into ``words``, which are in Tesseract's order).

    ``words``: dicts with ``left``, ``width``, ``height`` and ``text`` (bidi marks stripped);
    ``par_lines``: number of lines in the line's Tesseract paragraph (conservative mode).
    Returns the identity when the line is left alone.
    """
    ident = list(range(len(words)))
    if not page_hebrew or not words:
        return ident
    if opts.conservative and par_lines >= 2 and _count(words, HEB) < _count(words, LAT_LETTERS):
        return ident
    pieces = split_cells(words) if opts.cells else [ident]
    out = []
    for piece in pieces[::-1]:                # cells: right to left
        out += rtl_order(words, piece) if _count(words, HEB, piece) else piece
    return out


# ------------------------------------------------------------------ documents
@dataclass
class _Line:
    words: list[dict]                 # left/top/width/height/text (clean) + format handles
    par: object                       # paragraph key: lines of one paragraph share it
    el: object = None                 # hOCR: the line element
    order: list[int] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.order != list(range(len(self.words)))


@dataclass
class PageStats:
    hebrew: bool                      # passed the page gate
    lines: int                        # lines with words
    changed: int                      # lines whose word order changed
    boxes: int = 0                    # word boxes moved apart (gaps=True)


@dataclass
class Result:
    document: str                     # the input, rewritten (returned unchanged if nothing changed)
    text: str                         # plain text, pages separated by form feeds
    pages: list[PageStats]

    @property
    def changed(self) -> int:
        return sum(p.changed for p in self.pages)


def _plan(pages: list[list[_Line]], opts: OrderOptions) -> list[PageStats]:
    stats = []
    for lines in pages:
        heb = page_is_hebrew(w["text"] for ln in lines for w in ln.words)
        per_par = Counter(id(ln.par) for ln in lines)
        for ln in lines:
            ln.order = line_order(ln.words, page_hebrew=heb, par_lines=per_par[id(ln.par)], opts=opts)
        stats.append(PageStats(hebrew=heb, lines=len(lines), changed=sum(ln.changed for ln in lines)))
    return stats


def _page_text(lines: list[_Line]) -> str:
    """Like Tesseract's text output: one line per line, a blank line between paragraphs,
    words separated by single spaces; bidi marks removed."""
    paras, prev = [], None
    for ln in lines:
        if not paras or ln.par is not prev:
            paras.append([])
        paras[-1].append(" ".join(ln.words[i]["text"] for i in ln.order))
        prev = ln.par
    return "\n\n".join("\n".join(p) for p in paras) + "\n" if paras else ""


def _text(pages: list[list[_Line]]) -> str:
    return "\f".join(_page_text(lines) for lines in pages)


# ------------------------------------------------------------------ TSV
TSV_COLUMNS = 12      # level page block par line word left top width height conf text


def reorder_tsv(tsv: str, opts: OrderOptions = OrderOptions()) -> Result:
    """Tesseract TSV in, ``Result`` out. In rewritten lines the word rows are permuted (each
    keeps its slot's ``word_num``) and their text loses its bidi marks; other rows are untouched."""
    rows = tsv.split("\n")
    pages: dict[str, dict[tuple, _Line]] = {}
    pars: dict[tuple, object] = {}
    for r, row in enumerate(rows):
        f = row.split("\t")
        if f[0] != "5" or len(f) < TSV_COLUMNS - 1:
            continue
        text = clean(f[11] if len(f) > 11 else "")
        if not text:
            continue
        try:
            left, top, width, height = (int(v) for v in f[6:10])
        except ValueError:
            continue
        par = pars.setdefault(tuple(f[1:4]), object())
        line = pages.setdefault(f[1], {}).setdefault(tuple(f[1:5]), _Line([], par))
        line.words.append({"left": left, "top": top, "width": width, "height": height, "text": text, "row": r})
    page_lines = [list(p.values()) for p in pages.values()]
    stats = _plan(page_lines, opts)
    if not any(s.changed for s in stats):
        return Result(tsv, _text(page_lines), stats)
    out = list(rows)
    for lines in page_lines:
        for ln in lines:
            if not ln.changed:
                continue
            slots = sorted(w["row"] for w in ln.words)
            for slot, i in zip(slots, ln.order):
                f = rows[ln.words[i]["row"]].split("\t")
                f[5] = rows[slot].split("\t")[5]                # the slot's word_num
                f[11] = f[11].translate(BIDI_MARKS)
                out[slot] = "\t".join(f)
    return Result("\n".join(out), _text(page_lines), stats)


# ------------------------------------------------------------------ hOCR
def _classes(el) -> set:
    return set((el.get("class") or "").split())


def _lines_under(el, par=None):
    """(line element, paragraph element or None) in document order."""
    for child in el:
        cls = _classes(child)
        if "ocr_par" in cls:
            yield from _lines_under(child, child)
        elif cls & LINE_CLASSES:
            yield child, par
        else:
            yield from _lines_under(child, par)


def _strip_marks(el) -> None:
    """Remove bidi controls from the text inside a word element (not from its own tail)."""
    for sub in el.iter():
        if sub.text:
            sub.text = sub.text.translate(BIDI_MARKS)
        if sub is not el and sub.tail:
            sub.tail = sub.tail.translate(BIDI_MARKS)


def _hocr_pages(root) -> list[list[_Line]]:
    page_els = [e for e in root.iter() if "ocr_page" in _classes(e)] or [root]
    pages = []
    for page in page_els:
        lines = []
        for line_el, par_el in _lines_under(page):
            kids = list(line_el)
            words = []
            for pos, w in enumerate(kids):
                if "ocrx_word" not in _classes(w):
                    continue
                m = _BBOX.search(w.get("title") or "")
                text = clean("".join(w.itertext()))
                if not m or not text:
                    continue
                x0, y0, x1, y1 = map(int, m.groups())
                words.append({"left": x0, "top": y0, "width": x1 - x0, "height": y1 - y0,
                              "text": text, "el": w, "pos": pos})
            nested = sum("ocrx_word" in _classes(e) for e in line_el.iter()) > \
                sum("ocrx_word" in _classes(e) for e in kids)
            if words and not nested:           # words must be the line's own children to be moved
                lines.append(_Line(words, par_el if par_el is not None else line_el, line_el))
        pages.append(lines)
    return pages


def _set_bbox(el, box) -> None:
    title = el.get("title") or ""
    el.set("title", _BBOX.sub("bbox {} {} {} {}".format(*box), title, count=1))


def _apply_gaps(lines: list[_Line]) -> int:
    """Gap workaround (OCRmyPDF #1782) on the lines that hold Hebrew; returns boxes changed."""
    moved = 0
    for ln in lines:
        if not _count(ln.words, HEB):
            continue
        boxes = [{"bbox": [w["left"], w["top"], w["left"] + w["width"], w["top"] + w["height"]]}
                 for w in ln.words]
        before = [list(b["bbox"]) for b in boxes]
        line_h = max(b["bbox"][3] for b in boxes) - min(b["bbox"][1] for b in boxes)
        ensure_gaps(boxes, line_h)
        for w, b, old in zip(ln.words, boxes, before):
            if b["bbox"] != old:
                _set_bbox(w["el"], b["bbox"])
                moved += 1
    return moved


def reorder_hocr(hocr: str, opts: OrderOptions = OrderOptions(), gaps: bool = False) -> Result:
    """hOCR in, ``Result`` out. In rewritten lines the word elements are permuted, their text
    loses its bidi marks and the line gets ``dir='rtl'``; everything else is kept (the document
    is re-serialized, so quoting and empty-element syntax may change).

    gaps: also pull apart touching word boxes in the Hebrew lines of Hebrew pages (the
    OCRmyPDF #1782 workaround; for PDF rendering only)."""
    prolog = hocr[:m.start()] if (m := re.search(r"<html\b", hocr)) else ""
    ET.register_namespace("", XHTML)
    root = ET.fromstring(hocr)
    pages = _hocr_pages(root)
    stats = _plan(pages, opts)
    for lines, st in zip(pages, stats):
        for ln in lines:
            if not ln.changed:
                continue
            line_el = ln.el
            slots = [w["pos"] for w in ln.words]
            tails = [line_el[s].tail for s in slots]
            moved = [ln.words[i]["el"] for i in ln.order]
            for s, el, tail in zip(slots, moved, tails):
                el.tail = tail
                line_el[s] = el
            for el in moved:
                _strip_marks(el)
            line_el.set("dir", "rtl")
        if gaps and st.hebrew:
            st.boxes = _apply_gaps(lines)
    text = _text(pages)
    if not any(s.changed or s.boxes for s in stats):
        return Result(hocr, text, stats)
    body = ET.tostring(root, encoding="unicode", short_empty_elements=False)
    if not prolog.lstrip().startswith("<?xml"):
        prolog = '<?xml version="1.0" encoding="UTF-8"?>\n' + prolog
    return Result(prolog + body + "\n", text, stats)


# ------------------------------------------------------------------ CLI
def detect_format(data: str) -> str:
    head = data.lstrip("\ufeff \t\r\n")[:2000]
    if not head:
        raise ValueError("empty input")
    if head.startswith("level\t") or re.match(r"\d+\t\d+\t", head):
        return "tsv"
    if "<html" in head or "ocr_page" in head or head.startswith("<?xml"):
        return "hocr"
    raise ValueError("input is neither Tesseract TSV nor hOCR. Plain text has no word boxes and cannot be "
                     "fixed. If Tesseract printed text although you asked for tsv/hocr, it did not find its "
                     "configs/ folder (a --tessdata-dir or TESSDATA_PREFIX holding only your model): use "
                     "-c tessedit_create_tsv=1 (or tessedit_create_hocr=1) instead of the config name")


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="hebrew-tess-order",
        description="Fix Tesseract's word order on Hebrew lines with English or numbers. Reads Tesseract "
                    "TSV or hOCR (which have word boxes; plain text cannot be fixed) and writes plain text "
                    "in reading order, or the rewritten TSV/hOCR. Pages whose letters are less than 25% "
                    "Hebrew are left as Tesseract read them.",
        epilog="examples:\n"
               "  tesseract page.png - -l heb+eng tsv | hebrew-tess-order > page.txt\n"
               "  tesseract page.png page -l heb+eng hocr && hebrew-tess-order page.hocr --emit hocr -o fixed.hocr",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", nargs="?", default="-", help="TSV or hOCR file (default: standard input)")
    ap.add_argument("--from", dest="fmt", choices=["auto", "tsv", "hocr"], default="auto",
                    help="input format (default: detected)")
    ap.add_argument("--emit", choices=["text", "tsv", "hocr"], default="text",
                    help="text (default), or the rewritten input: tsv for TSV input, hocr for hOCR input")
    ap.add_argument("-o", "--output", default="-", help="output file (default: standard output)")
    ap.add_argument("--conservative", action="store_true",
                    help="in paragraphs of 2+ lines, reorder only lines with at least as many Hebrew "
                         "letters as Latin ones (protects English passages; loses most of the gain on forms)")
    ap.add_argument("--cells", action="store_true",
                    help="cut lines at column gaps first and take the cells right to left (tables; "
                         "also reverses the cells of Latin-only lines; not validated on real documents)")
    ap.add_argument("-v", "--verbose", action="store_true", help="per-page summary on standard error")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    try:
        if a.input == "-":
            data = sys.stdin.buffer.read().decode("utf-8")
        else:
            with open(a.input, encoding="utf-8") as f:
                data = f.read()
        fmt = detect_format(data) if a.fmt == "auto" else a.fmt
        if a.emit not in ("text", fmt):
            raise ValueError(f"--emit {a.emit} needs {a.emit} input, got {fmt}")
        opts = OrderOptions(conservative=a.conservative, cells=a.cells)
        res = reorder_tsv(data, opts) if fmt == "tsv" else reorder_hocr(data, opts)
    except (OSError, ValueError, ET.ParseError) as e:
        print(f"hebrew-tess-order: {e}", file=sys.stderr)
        return 1
    if a.verbose:
        for n, p in enumerate(res.pages, 1):
            what = f"{p.changed} of {p.lines} lines reordered" if p.hebrew else \
                f"{p.lines} lines, under 25% Hebrew letters: left as is"
            print(f"page {n}: {what}", file=sys.stderr)
    out = (res.text if a.emit == "text" else res.document).encode("utf-8")
    if a.output == "-":
        sys.stdout.buffer.write(out)
        sys.stdout.buffer.flush()
    else:
        with open(a.output, "wb") as f:
            f.write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
