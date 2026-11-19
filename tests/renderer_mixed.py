#!/usr/bin/env python3
"""Mixed Hebrew/LTR lines through OCRmyPDF's fpdf2 renderer, no OCR involved.

Places synthetic word boxes as they would sit on a page, builds lines with
``layout.build_lines``, renders a text-only PDF with ``Fpdf2PdfRenderer``, extracts
it with pdftotext, pypdfium2 and pdfminer.six, and scores each line against its
logical text. Backs the numbers in docs/upstream/.

Variants (renderer patches are in-process only; nothing installed is changed):
  shipped      ocrmypdf as installed, plugin split off
  split        plugin split on (ב-3.5 -> ב- | 3.5), renderer as installed
  fixed        plugin split off, renderer with both upstream fixes
               (BiDi visual order for RTL words, space for any non-zero advance)
  split+fixed  both

    python tests/renderer_mixed.py OUTDIR [--show]
"""
import logging
import subprocess
import sys
import types
from pathlib import Path

from fpdf.bidi import BidiParagraph
from ocrmypdf.font.multi_font_manager import MultiFontManager
from ocrmypdf.fpdf_renderer import renderer as R

from ocrmypdf_hebrew.layout import build_lines, to_ocr_tree, word_direction

logging.disable(logging.WARNING)

LINES = [
    "המחיר עלה ב-3.5 אחוז",
    "ה-CEO של החברה",
    "נמכרו 1,200 יחידות ב-2024",
    "עלה מ-15% ל-20% השנה",
    "שלום, עולם.",
    "פגישה עם Microsoft Azure ביום ג'",
    'עו"ד כהן, ת.ד 123',
]
LTR_PARTS = ["3.5", "CEO", "2024", "15%", "20%"]
CH, GAP, H, X0 = 22, 18, 40, 2300      # px per char, word gap, line height, right edge
BIDI_CTRL = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩؜"))


def visual_order(words):
    """Left-to-right page order of an RTL line given in logical order."""
    runs, cur = [], []
    for w in words:
        if word_direction(w) == "ltr":
            cur.append(w)
        else:
            if cur:
                runs.append(cur)
                cur = []
            runs.append([w])
    if cur:
        runs.append(cur)
    return [w for run in reversed(runs) for w in run]


def page_words():
    out = []
    for i, line in enumerate(LINES):
        y = 200 + i * 90
        vis = visual_order(line.split())
        x = X0 - sum(len(w) * CH for w in vis) - GAP * (len(vis) - 1)
        for w in vis:
            out.append({"bbox": [x, y, x + len(w) * CH, y + H], "text": w})
            x += len(w) * CH + GAP
    return out


def fixed_renderer_class():
    """A copy of the renderer module with both suggested upstream fixes applied."""
    src = Path(R.__file__).read_text()
    patched = src.replace("if advance > 0 and not both_cjk:", "if advance != 0 and not both_cjk:")
    assert patched != src, "spacing test not found; renderer changed upstream"
    mod = types.ModuleType("ocrmypdf.fpdf_renderer._renderer_fixed")
    mod.__package__ = "ocrmypdf.fpdf_renderer"
    sys.modules[mod.__name__] = mod
    exec(compile(patched, R.__file__, "exec"), mod.__dict__)
    orig = mod.Fpdf2PdfRenderer._encode_shaped_text

    def encode(self, pdf, text, is_rtl=False, shaped=True):
        if is_rtl:
            return pdf.current_font.encode_text(BidiParagraph(text=text).get_reordered_string())
        return orig(self, pdf, text, is_rtl, shaped)

    mod.Fpdf2PdfRenderer._encode_shaped_text = encode
    return mod.Fpdf2PdfRenderer


def render(variant, path):
    cls = fixed_renderer_class() if variant.endswith("fixed") else R.Fpdf2PdfRenderer
    lines = build_lines(page_words(), split_tokens=variant.startswith("split"))
    cls(to_ocr_tree(lines, 2480, 3508, 300.0, 0), 300.0, MultiFontManager()).render(path)


def extract(pdf, how):
    if how == "pdftotext":
        t = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, text=True).stdout
    elif how == "pdfminer":
        from pdfminer.high_level import extract_text
        t = extract_text(str(pdf))
    else:
        import pypdfium2 as pdfium
        t = pdfium.PdfDocument(str(pdf))[0].get_textpage().get_text_range()
    return [" ".join(l.translate(BIDI_CTRL).split()) for l in t.splitlines() if l.strip()]


def lev(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    show = "--show" in sys.argv
    for variant in ("shipped", "split", "fixed", "split+fixed"):
        pdf = out / f"mixed_{variant}.pdf"
        render(variant, pdf)
        print(f"\n### {variant}")
        for how in ("pdftotext", "pypdfium2", "pdfminer"):
            got = extract(pdf, how)
            edits = chars = exact = 0
            bad = []
            for ref in LINES:
                best = min(got, key=lambda g: lev(g, ref)) if got else ""
                e = lev(best, ref)
                edits += e; chars += len(ref); exact += e == 0
                if e:
                    bad.append((ref, best))
            intact = sum(1 for x in LTR_PARTS if x in " ".join(got))
            print(f"  {how:10s} lines exact {exact}/{len(LINES)}   CER {100 * edits / chars:5.1f}%   "
                  f"numbers/Latin intact {intact}/{len(LTR_PARTS)}")
            if show and how != "pdfminer":
                for ref, b in bad:
                    print(f"      {ref}  ->  {b}")


if __name__ == "__main__":
    sys.exit(main())
