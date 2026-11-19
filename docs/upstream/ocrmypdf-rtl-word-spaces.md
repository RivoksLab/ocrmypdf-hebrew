# Draft upstream issue for OCRmyPDF: no space between words of RTL lines

Status: **filed 2026-11-07 as https://github.com/ocrmypdf/OCRmyPDF/issues/1782** (RivoksLab
account, OCRmyPDF bug template; the filed text may differ slightly from this draft). Measured 2026-11-06 with ocrmypdf 17.13.0.
Related upstream: #1731 (closed; added the trailing space for line-final words, the same
code path) and #807 (closed; the maintainer asked for new issues with a repro if RTL
problems remain in v17).

---

**Title:** fpdf2 renderer: words in right-to-left lines get no separating space, so extractors glue them

**Version:** ocrmypdf 17.13.0, default renderer (fpdf2), Tesseract 5, Python 3.12, Linux.

**What happens**

In a Hebrew (RTL) line, text extracted from the output PDF often joins neighbouring words.

Repro with the built-in Tesseract engine (page generator attached: `make_repro_page.py`,
which draws four Hebrew lines at 300 dpi):

```
python make_repro_page.py repro.pdf
ocrmypdf --ocr-engine tesseract -l heb --sidecar repro.txt repro.pdf repro_ocr.pdf
pdftotext -enc UTF-8 repro_ocr.pdf -
```

Tesseract reads the line correctly (sidecar: `שלום עולם, זו שורה בעברית בלבד.`), but both
pdftotext and pypdfium2 return `... בעבריתבלבד.`, and `שלישי, בבוקר` comes back as
`שלישי,בבוקר`. On real invoices: `מס קבלה` → `מסקבלה`, `מבשרת ציון` → `מבשרתציון`.

**Cause**

`Fpdf2PdfRenderer._emit_line_bt_block` (`fpdf_renderer/renderer.py`, around line 878)
appends a trailing space to a non-final word only when the next word starts further right:

```python
advance = next_word.x_baseline - word.x_baseline
...
if advance > 0 and not both_cjk:
    text_to_render = word.text + ' '
```

Words of an RTL line arrive in logical order, so the next word is to the *left*, `advance`
is negative, and only the line-final word (since #1731) gets a space. Extractors then have
to infer word breaks from geometry, and they miss them wherever the boxes are close.

**Suggested fix**

Treat any non-zero advance as a word break (or make the test direction-aware, so that
`advance < 0` is expected for RTL lines):

```python
if advance != 0 and not both_cjk:
```

**Effect of that one-line change (measured)**

Words extracted exactly, per extractor, on a real Hebrew invoice (189 words) and a
3-page Hebrew sample:

| document | extractor | as shipped | with `advance != 0` |
|---|---|---:|---:|
| invoice | pypdfium2 | 87.8% exact, 7.4% glued | 94.2% exact, 1.1% glued |
| invoice | pdftotext | 78.3% exact, 10.1% glued | 87.3% exact, 6.9% glued |
| 3-page sample | pypdfium2 | 84.7% exact, 7.1% glued | 87.8% exact, 4.1% glued |
| 3-page sample | pdftotext | 81.1% exact, 9.7% glued | 83.2% exact, 9.2% glued |

(Engine for these numbers: an OCR engine plugin that emits OcrElement trees with words in
logical order, the same order Tesseract's hOCR uses for RTL lines.)

**Not checked yet:** whether the trailing space causes any regression for Arabic, where
fpdf2 shapes visible text. The invisible-text path encodes RTL words 1:1, so it should
behave like Hebrew.
