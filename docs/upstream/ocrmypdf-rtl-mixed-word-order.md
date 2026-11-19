# Draft upstream issue for OCRmyPDF: digits and Latin reversed inside RTL words

Status: **filed 2026-11-07 as https://github.com/ocrmypdf/OCRmyPDF/issues/1781** (RivoksLab
account, OCRmyPDF bug template; the filed text may differ slightly from this draft). Measured 2026-11-06 with ocrmypdf 17.13.0,
fpdf2 2.9.0. Of the three drafts in this folder this one matters most: it changes numbers.

---

**Title:** fpdf2 renderer: numbers and Latin inside RTL words come out reversed (`ב-2024` extracts as `ב-4202`)

**Version:** ocrmypdf 17.13.0, default renderer (fpdf2 2.9.0), Tesseract 5, Linux.

**What happens**

Hebrew attaches one-letter prefixes (ב, ה, ו, כ, ל, מ, ש) to numbers and acronyms, usually
with a hyphen: `ב-2024`, `ל-20%`, `ה-CEO`. OCR engines return such a token as one word. In
the output PDF the digits or Latin letters of that word are reversed, so copy/paste gives a
wrong number and a search for `3.5` or `2024` does not find it.

Repro with the built-in Tesseract engine (`make_repro_page.py` attached):

```
python make_repro_page.py repro.pdf
ocrmypdf --ocr-engine tesseract -l heb --sidecar repro.txt repro.pdf repro_ocr.pdf
```

| | text |
|---|---|
| on the page / Tesseract sidecar | `המחיר עלה ב-3.5 אחוז בשנת 2024.` |
| `pdftotext` (poppler) | `המחיר עלה ב 5.3-אחוז בשנת 2024.` |
| pypdfium2 (Chrome's engine) | `המחיר עלה ב5.3- אחוז בשנת 2024.` |

`2024` as a separate word is fine; only digits *inside* an RTL word are affected.

**Cause**

`Fpdf2PdfRenderer._encode_shaped_text` (`fpdf_renderer/renderer.py`, around line 953)
writes an RTL word fully reversed and relies on the extractor's BiDi pass to reverse it back:

```python
if is_rtl:
    return font.encode_text(text[::-1])
```

Full reversal is the visual order only for text that is RTL throughout. In a word whose first
strong character is Hebrew but which contains digits or Latin, the visual order keeps those
runs left to right: the visual form of `ב-3.5` is `3.5-ב`, not `5.3-ב`. Extractors apply BiDi
to `5.3-ב` and correctly recover `ב-5.3`.

**Suggested fix**

Use the Unicode BiDi implementation fpdf2 already ships to get the visual order:

```python
from fpdf.bidi import BidiParagraph
...
if is_rtl:
    return font.encode_text(BidiParagraph(text=text).get_reordered_string())
```

For words that are Hebrew throughout (letters plus punctuation) the result is identical to
`text[::-1]`: checked on every Hebrew word of three real documents (over 550 distinct words),
only the mixed words changed. No mirroring is applied, the same as today.

**Effect (measured)**

A text-only page rendered with `Fpdf2PdfRenderer` from an OcrElement tree, seven Hebrew lines
holding five mixed tokens (`ב-3.5`, `ה-CEO`, `ב-2024`, `מ-15%`, `ל-20%`). Count of those
tokens whose number or Latin part is intact in the extracted text:

| extractor | as shipped | with the fix |
|---|---:|---:|
| pdftotext | 0/5 | 5/5 |
| pypdfium2 | 0/5 | 5/5 |
| pdfminer.six | 0/5 | 5/5 |

The position of the hyphen still varies by extractor (`ב 3.5-` from pdftotext), which is the
extractor's BiDi handling of a neutral character, not a data error.
