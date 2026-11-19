#!/usr/bin/env python3
"""Text-layer round trip: does the OCRmyPDF output PDF give back what our
pipeline read?

For each page: reference = the engine's own text for that page, from the
OCRmyPDF sidecar (``--sidecar out.txt``; pages separated by form feeds);
extracted = text pulled out of the output PDF by pdftotext (poppler),
pdfminer.six and pypdfium2. Reports, per extractor:
  - word recall: share of reference words found in the extracted text (order-free)
  - CER in logical order (whitespace-collapsed), which also catches reordering

    ocrmypdf -l heb+eng --sidecar work/x.txt work/x.pdf work/x_ocr.pdf
    python tests/roundtrip.py work/x_ocr.pdf work/x.txt
"""
import argparse
import collections
import subprocess
import sys


def lev(a, b):
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


BIDI_CTRL = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩؜"))


def extract(pdf, page, how):
    return _extract(pdf, page, how).translate(BIDI_CTRL)


def _extract(pdf, page, how):
    if how == "pdftotext":
        return subprocess.run(["pdftotext", "-f", str(page), "-l", str(page), "-enc", "UTF-8", pdf, "-"],
                              capture_output=True, text=True).stdout
    if how == "pdfminer":
        from pdfminer.high_level import extract_text
        return extract_text(pdf, page_numbers=[page - 1])
    if how == "pypdfium2":
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(pdf)
        return doc[page - 1].get_textpage().get_text_range()
    raise ValueError(how)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("sidecar", help="OCRmyPDF --sidecar text of the same run")
    ap.add_argument("--show", type=int, default=0, help="print N sample lines per page")
    a = ap.parse_args()

    pages = open(a.sidecar, encoding="utf-8").read().split("\f")
    tot = collections.defaultdict(lambda: [0, 0, 0, 0])   # edits, ref chars, words found, ref words
    for pno, page_text in enumerate(pages, 1):
        ref_lines = [l for l in page_text.splitlines() if l.strip()]
        if not ref_lines:
            continue
        ref = " ".join(" ".join(ref_lines).split())
        ref_words = collections.Counter(ref.split())
        print(f"\n=== page {pno}: {len(ref_lines)} lines, {sum(ref_words.values())} words")
        for how in ("pdftotext", "pdfminer", "pypdfium2"):
            got = " ".join(extract(a.pdf, pno, how).split())
            got_words = collections.Counter(got.split())
            found = sum(min(n, got_words[w]) for w, n in ref_words.items())
            rev_words = collections.Counter(w[::-1] for w in got.split())     # visual-order diagnostic
            found_rev = sum(min(n, rev_words[w]) for w, n in ref_words.items())
            e = lev(got, ref)
            t = tot[how]
            t[0] += e; t[1] += len(ref); t[2] += found; t[3] += sum(ref_words.values())
            print(f"  {how:10s} word recall {100*found/max(1,sum(ref_words.values())):5.1f}%   "
                  f"logical-order CER {100*e/max(1,len(ref)):5.1f}%   "
                  f"(recall if words reversed: {100*found_rev/max(1,sum(ref_words.values())):5.1f}%)")
        for s in ref_lines[: a.show]:
            print("   ref:", s)
    print("\n=== all pages")
    for how, (e, c, f, n) in tot.items():
        print(f"  {how:10s} word recall {100*f/max(1,n):5.1f}%   logical-order CER {100*e/max(1,c):5.1f}%")


if __name__ == "__main__":
    sys.exit(main())
