# Draft upstream issue for OCRmyPDF: Hebrew words with punctuation get the glyphless font

Status: **filed 2026-11-07 as https://github.com/ocrmypdf/OCRmyPDF/issues/1783** (RivoksLab
account, OCRmyPDF bug template; the filed text may differ slightly from this draft). Measured 2026-11-06 with ocrmypdf 17.13.0 on
Ubuntu 26.04 (fonts-noto-core, fonts-dejavu). Cosmetic compared with the other two drafts:
the text stays searchable and copyable.

---

**Title:** Hebrew words with attached punctuation or digits fall back to the glyphless font, though installed fonts cover them

**Version:** ocrmypdf 17.13.0, default renderer (fpdf2), Linux.

**What happens**

Any Hebrew word that carries ASCII punctuation or a digit, which in Hebrew text is very
common (`שלום,`, `טלפון:`, `עו"ד`, `ש"ח`, `מס'`, `ב-3.5`), is rendered with Occulta, the
glyphless fallback. OCRmyPDF warns once per run:

```
Text mixing scripts that no single installed font covers ('ב-3.5') was added as an invisible
text layer: it stays searchable and copyable, but appears blank when highlighted in a PDF
viewer. Installing more fonts will not help; OCRmyPDF uses one font per word.
```

Repro: `make_repro_page.py` (attached), then
`ocrmypdf --ocr-engine tesseract -l heb repro.pdf out.pdf`.

How often, on three real Hebrew documents (share of Hebrew words that get Occulta):

| document | Hebrew words | glyphless |
|---|---:|---:|
| 3-page sample | 142 | 17 (12.0%) |
| invoice A | 773 | 49 (6.3%) |
| invoice B | 124 | 19 (15.3%) |

**Cause**

- `LANGUAGE_FONT_MAP['heb']` is `NotoSansHebrew-Regular`. Noto splits scripts, and Noto
  Sans Hebrew has no ASCII apart from `-` (1 of 94 printable ASCII characters: no digits,
  no `. , : ' " ( ) /`).
- `NotoSans-Regular` (the first fallback) has ASCII but no Hebrew.
- The last-resort coverage search, `SystemFontProvider.find_font_with_glyphs`, scans only
  files matching `Noto*`. No Noto face covers Hebrew and ASCII together.
- Fonts that do cover both are installed and never considered: here DejaVu Sans, FreeSans
  and Liberation Sans (`fc-list :lang=he`). So the advice "installing more fonts will not
  help" is right, but only because the search never looks at them.

Same gap for Thai (`NotoSansThai` also has 1 of 94 ASCII characters). Arabic (15 of 94,
including `. ,` and digits) and Devanagari (38 of 94) are not affected the same way.

**Measured effect of a fix**

Adding DejaVu Sans as one more candidate for the coverage search (in-process patch of
`_get_noto_candidates`): glyphless Hebrew words drop to 0 in all three documents.

**Possible fixes (maintainer's choice)**

1. Let the coverage search consider non-Noto system fonts as a last resort, before Occulta.
2. For `heb` / `yid`, try a known Hebrew + Latin font after `NotoSansHebrew` (DejaVu Sans
   is installed by default on most Linux distributions).
3. Longer term: switch font per run inside a word instead of per word.
