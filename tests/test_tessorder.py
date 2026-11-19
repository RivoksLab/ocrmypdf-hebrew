"""Tesseract word-order fix (tessorder, tessmode) on small made-up TSV/hOCR fixtures.

A line is given as Tesseract lists it: words in Tesseract's order, each with its left edge on the
page (and optionally its width). Lines with as many Latin words or numbers as Hebrew ones come out
of Tesseract in left-to-right order (its tie rule); the fix puts them back in reading order.
"""
import logging
import re
import subprocess
import sys
from types import SimpleNamespace as NS
from xml.etree import ElementTree as ET

import pytest

from ocrmypdf_hebrew.tessorder import (OrderOptions, line_order, main, page_is_hebrew, reorder_hocr,
                                       reorder_tsv, rtl_order)

LRM, RLM = "\u200e", "\u200f"
X = "{http://www.w3.org/1999/xhtml}"
W, H = 100, 30          # default word width and height in the fixtures

# made-up lines, in Tesseract's order, with their left edges on the page
HEADING = [("Annual", 100), ("Report", 250), ("דוח", 550), ("שנתי", 400)]          # 2:2 tie -> LTR
LABEL_NUMBER = [("04.11.2026", 100), ("תאריך:", 300)]                                 # 1:1 tie (a number is LTR)
KEY_VALUE = [("Bluetooth", 100), ("5.3", 250), ("/", 350), ("USB-C", 400), ("חיבור:", 550)]
HEBREW_RTL = [("עלייה", 500), ("של", 400), ("31%", 300), ("לעומת", 200), ("2025.", 100)]   # already RTL
ENGLISH = [("Please", 100), ("contact", 250), ("our", 400), ("office", 550), ("today.", 700)]
ENGLISH_WITH_HEBREW = [("Contact:", 100), ("יעל", 350), ("ברק", 250)]


def words(*specs):
    """[(text, left[, width]), ...] -> word dicts in that (Tesseract) order."""
    return [{"text": s[0], "left": s[1], "top": 0, "width": s[2] if len(s) > 2 else W, "height": H} for s in specs]


def order(specs, **kw):
    ws = words(*specs)
    kw.setdefault("page_hebrew", True)
    return " ".join(ws[i]["text"] for i in line_order(ws, **kw))


def tsv(*pages):
    """pages: [paragraph, ...]; paragraph: [line, ...]; line: [(text, left[, width]), ...]."""
    rows = ["level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"]
    for pn, paras in enumerate(pages, 1):
        rows.append(f"1\t{pn}\t0\t0\t0\t0\t0\t0\t2000\t2000\t-1\t")
        top = 10
        for bn, para in enumerate(paras, 1):
            rows.append(f"2\t{pn}\t{bn}\t0\t0\t0\t0\t{top}\t2000\t{40 * len(para)}\t-1\t")
            rows.append(f"3\t{pn}\t{bn}\t1\t0\t0\t0\t{top}\t2000\t{40 * len(para)}\t-1\t")
            for ln, line in enumerate(para, 1):
                rows.append(f"4\t{pn}\t{bn}\t1\t{ln}\t0\t0\t{top}\t2000\t{H}\t-1\t")
                for wn, s in enumerate(line, 1):
                    rows.append(f"5\t{pn}\t{bn}\t1\t{ln}\t{wn}\t{s[1]}\t{top}\t{s[2] if len(s) > 2 else W}\t{H}\t95.0\t{s[0]}")
                top += 40
    return "\n".join(rows) + "\n"


def hocr(*pages):
    """The same structure as tsv(), as Tesseract-style hOCR (namespace, DOCTYPE, single quotes)."""
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"\n'
           '    "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">\n'
           '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">\n <head>\n  <title></title>\n'
           " </head>\n <body>\n"]
    wid = 0
    for pn, paras in enumerate(pages, 1):
        out.append(f"  <div class='ocr_page' id='page_{pn}' title='bbox 0 0 2000 2000; ppageno {pn - 1}'>\n")
        top = 10
        for bn, para in enumerate(paras, 1):
            box = f"bbox 0 {top} 2000 {top + 40 * len(para)}"
            out.append(f"   <div class='ocr_carea' id='block_{pn}_{bn}' title=\"{box}\">\n"
                       f"    <p class='ocr_par' id='par_{pn}_{bn}' lang='heb' title=\"{box}\">\n")
            for ln, line in enumerate(para, 1):
                out.append(f"     <span class='ocr_line' id='line_{pn}_{bn}_{ln}' "
                           f"title=\"bbox 0 {top} 2000 {top + H}; baseline 0 -5\">\n")
                for s in line:
                    wid += 1
                    right = s[1] + (s[2] if len(s) > 2 else W)
                    out.append(f"      <span class='ocrx_word' id='word_{wid}' "
                               f"title='bbox {s[1]} {top} {right} {top + H}; x_wconf 95'>{s[0]}</span>\n")
                out.append("     </span>\n")
                top += 40
            out.append("    </p>\n   </div>\n")
        out.append("  </div>\n")
    out.append(" </body>\n</html>\n")
    return "".join(out)


HEB_PAGE = [[HEADING], [HEBREW_RTL, LABEL_NUMBER]]          # two paragraphs
HEB_PAGE_TEXT = "דוח שנתי Annual Report\n\nעלייה של 31% לעומת 2025.\nתאריך: 04.11.2026\n"
ENG_PAGE = [[ENGLISH, ENGLISH, ENGLISH_WITH_HEBREW]]


# ------------------------------------------------------------------ the rule
def test_tie_heading_is_read_right_to_left():
    assert order(HEADING) == "דוח שנתי Annual Report"


def test_label_and_number():
    assert order(LABEL_NUMBER) == "תאריך: 04.11.2026"


def test_numbers_and_punctuation_between_latin_words_stay_in_the_run():
    assert order(KEY_VALUE) == "חיבור: Bluetooth 5.3 / USB-C"


def test_number_or_punctuation_at_a_run_edge_stays_on_the_hebrew_side():
    assert order([("USD", 100), ("50", 200), ("מחיר:", 300)]) == "מחיר: 50 USD"
    assert order([("Atlas", 100), ("-", 200), ("פלטפורמה", 300)]) == "פלטפורמה - Atlas"
    # the rule's known cost (step 1): a number at the run's edge stays out, `3.8.1 (build 512)`
    # comes out as `3.8.1 512) (build`
    assert order([("(build", 100), ("512)", 220), ("3.8.1", 340), ("גרסה", 460)]) == "גרסה 3.8.1 512) (build"


def test_a_word_with_hebrew_never_joins_a_run():
    line = [("Pro", 100), ("Echo", 220), ("אוזניות", 340), ("Arc", 460), ("Max", 580), ("מקלדת", 700)]
    assert order(line) == "מקלדת Arc Max אוזניות Pro Echo"


def test_line_already_in_reading_order_is_unchanged():
    ws = words(*HEBREW_RTL)
    assert line_order(ws, page_hebrew=True) == list(range(len(ws)))


def test_lines_without_hebrew_and_pages_failing_the_gate_are_left_alone():
    assert line_order(words(*ENGLISH), page_hebrew=True) == list(range(5))
    assert line_order(words(*HEADING), page_hebrew=False) == list(range(4))


def test_page_gate_threshold():
    assert page_is_hebrew(["abc", "א"])            # 1 of 4 letters = 25%
    assert not page_is_hebrew(["abcd", "א"])       # 20%
    assert not page_is_hebrew(["1234", "%"])       # no letters at all
    assert not page_is_hebrew([])


def test_conservative_mode_spares_latin_majority_lines_of_longer_paragraphs():
    latin_major = [("Atlas", 100), ("Cloud", 250), ("Services", 400), ("פרק", 600)]
    opts = OrderOptions(conservative=True)
    assert order(latin_major, par_lines=2, opts=opts) == "Atlas Cloud Services פרק"      # left alone
    assert order(latin_major, par_lines=1, opts=opts) == "פרק Atlas Cloud Services"      # one-line paragraph
    assert order(latin_major, par_lines=2) == "פרק Atlas Cloud Services"                 # default mode
    assert order(LABEL_NUMBER, par_lines=3, opts=opts) == "תאריך: 04.11.2026"            # Hebrew majority


def test_cells_mode_takes_table_cells_right_to_left():
    # an RTL table row: cells כבל | Nova Cable | NV-220, read right to left; gaps of 300+ px > 3 x 30
    row = [("NV-220", 100), ("Nova", 500), ("Cable", 620), ("כבל", 1100)]
    assert order(row) == "כבל NV-220 Nova Cable"                    # one run across two cells
    assert order(row, opts=OrderOptions(cells=True)) == "כבל Nova Cable NV-220"
    latin_row = [("3", 100), ("Nova", 500), ("Cable", 620), ("NV-220", 1100)]
    assert order(latin_row) == "3 Nova Cable NV-220"               # no Hebrew: Tesseract's order
    assert order(latin_row, opts=OrderOptions(cells=True)) == "NV-220 Nova Cable 3"
    assert order(latin_row, page_hebrew=False, opts=OrderOptions(cells=True)) == "3 Nova Cable NV-220"


def test_rtl_order_of_a_subset():
    ws = words(*HEADING)
    assert [ws[i]["text"] for i in rtl_order(ws, [0, 2])] == ["דוח", "Annual"]


# ------------------------------------------------------------------ TSV
def tsv_words(doc):
    """[(page, block, par, line, word_num, text)] of the level-5 rows, in row order."""
    return [tuple(r.split("\t")[1:6]) + (r.split("\t")[11],) for r in doc.split("\n") if r.startswith("5\t")]


def test_tsv_text_and_rewritten_rows():
    src = tsv(HEB_PAGE)
    res = reorder_tsv(src)
    assert res.text == HEB_PAGE_TEXT
    assert [(p.hebrew, p.lines, p.changed) for p in res.pages] == [(True, 3, 2)]
    rows = tsv_words(res.document)
    assert [(r[4], r[5]) for r in rows[:4]] == [("1", "דוח"), ("2", "שנתי"), ("3", "Annual"), ("4", "Report")]
    assert [r[5] for r in rows[4:9]] == [w for w, _ in HEBREW_RTL]                 # unchanged line
    assert [r[5] for r in rows[9:]] == ["תאריך:", "04.11.2026"]
    old, new = src.split("\n"), res.document.split("\n")
    assert len(old) == len(new)
    assert [o for o, n in zip(old, new) if not o.startswith("5\t")] == \
        [n for o, n in zip(old, new) if not o.startswith("5\t")]                     # other rows untouched
    assert reorder_tsv(res.document).changed == 0                                    # idempotent


def test_tsv_bidi_marks_are_ignored_and_stripped_from_rewritten_lines():
    marked = [("Annual", 100), ("Report", 250), (RLM + "דוח", 550), ("שנתי" + LRM, 400)]
    rtl_with_marks = [("בעיקר", 500), ("פלטפורמת", 400), (LRM + "Atlas" + RLM, 300)]
    res = reorder_tsv(tsv([[marked], [rtl_with_marks]]))
    assert res.text == "דוח שנתי Annual Report\n\nבעיקר פלטפורמת Atlas\n"
    rows = tsv_words(res.document)
    assert [r[5] for r in rows[:4]] == ["דוח", "שנתי", "Annual", "Report"]           # marks gone
    assert LRM + "Atlas" + RLM in [r[5] for r in rows]                                # unchanged line keeps them


def test_tsv_english_page_is_left_exactly_as_is():
    src = tsv(ENG_PAGE)
    res = reorder_tsv(src)
    assert res.document is src and res.changed == 0
    assert [(p.hebrew, p.lines) for p in res.pages] == [(False, 3)]
    assert res.text == "Please contact our office today.\n" * 2 + "Contact: יעל ברק\n"


def test_tsv_pages_are_gated_one_by_one():
    res = reorder_tsv(tsv(ENG_PAGE, HEB_PAGE))
    assert [(p.hebrew, p.changed) for p in res.pages] == [(False, 0), (True, 2)]
    eng, heb = res.text.split("\f")
    assert heb == HEB_PAGE_TEXT and eng.endswith("Contact: יעל ברק\n")


def test_tsv_options():
    row = [("NV-220", 100), ("Nova", 500), ("Cable", 620), ("כבל", 1100)]
    para = [row, [("Atlas", 100), ("Cloud", 250), ("Services", 400), ("פרק", 600)]]
    page = [para, [HEBREW_RTL]]                     # enough Hebrew letters for the page gate
    rest = "\n\nעלייה של 31% לעומת 2025.\n"
    assert reorder_tsv(tsv(page)).text == "כבל NV-220 Nova Cable\nפרק Atlas Cloud Services" + rest
    assert reorder_tsv(tsv(page), OrderOptions(cells=True)).text == \
        "כבל Nova Cable NV-220\nפרק Atlas Cloud Services" + rest
    assert reorder_tsv(tsv(page), OrderOptions(conservative=True)).text == \
        "NV-220 Nova Cable כבל\nAtlas Cloud Services פרק" + rest


# ------------------------------------------------------------------ hOCR
def hocr_lines(doc):
    """[(line dir, [word ids])] in document order."""
    out = []
    for line in ET.fromstring(doc).iter(X + "span"):
        if line.get("class") == "ocr_line":
            out.append((line.get("dir"), [w.get("id") for w in line if w.get("class") == "ocrx_word"]))
    return out


def test_hocr_rewrite():
    src = hocr(HEB_PAGE)
    res = reorder_hocr(src)
    assert res.text == HEB_PAGE_TEXT == reorder_tsv(tsv(HEB_PAGE)).text
    assert hocr_lines(res.document) == [("rtl", ["word_3", "word_4", "word_1", "word_2"]),
                                        (None, ["word_5", "word_6", "word_7", "word_8", "word_9"]),
                                        ("rtl", ["word_11", "word_10"])]
    assert res.document.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html PUBLIC')
    assert "<title></title>" in res.document
    assert re.search(r"</span>\n      <span class=\"ocrx_word\"", res.document)     # whitespace kept
    again = reorder_hocr(res.document)
    assert again.changed == 0 and again.document is res.document                      # idempotent


def test_hocr_marks_and_english_page():
    marked = [("Annual", 100), ("Report", 250), ("דוח", 550), ("שנתי" + LRM, 400)]
    res = reorder_hocr(hocr([[marked]]))
    assert LRM not in res.document and res.text == "דוח שנתי Annual Report\n"
    src = hocr(ENG_PAGE)
    res = reorder_hocr(src, gaps=True)
    assert res.document is src and not res.pages[0].hebrew


def test_hocr_gap_workaround_only_on_hebrew_lines_of_hebrew_pages():
    touching = [("שלום", 300, 100), ("עולם", 200, 100), ("2026", 120, 80)]    # gaps of 0 px
    english = [("Hello", 100), ("World", 250)]
    src = hocr([[touching, english]])
    assert reorder_hocr(src).document is src                                    # already in order, no gaps
    res = reorder_hocr(src, gaps=True)
    assert res.changed == 0 and res.pages[0].boxes == 3
    boxes = [tuple(map(int, b)) for b in re.findall(r"bbox (\d+) \d+ (\d+) \d+; x_wconf", res.document)]
    assert boxes[:3] == [(303, 400), (203, 297), (120, 197)]                   # 0.2 x 30 px apart
    assert boxes[3:] == [(x, x + W) for _, x in english]                        # Latin-only line untouched
    src = hocr([[touching, ENGLISH, ENGLISH]])                                  # under 25% Hebrew letters
    assert reorder_hocr(src, gaps=True).document is src


def test_hocr_without_namespace_or_paragraphs():
    src = ("<html><body><div class='ocr_page' title='bbox 0 0 900 900'>"
           "<span class='ocr_line' title='bbox 0 0 900 30'>"
           "<span class='ocrx_word' title='bbox 100 0 200 30'>Annual</span> "
           "<span class='ocrx_word' title='bbox 250 0 350 30'>Report</span> "
           "<span class='ocrx_word' title='bbox 550 0 650 30'>דוח</span> "
           "<span class='ocrx_word' title='bbox 400 0 500 30'>שנתי</span>"
           "</span></div></body></html>")
    res = reorder_hocr(src)
    assert res.text == "דוח שנתי Annual Report\n" and "xmlns" not in res.document


# ------------------------------------------------------------------ CLI
def test_cli_text_and_emit(tmp_path, capsys):
    t = tmp_path / "page.tsv"
    t.write_text(tsv(HEB_PAGE, ENG_PAGE), encoding="utf-8")
    out = tmp_path / "out.txt"
    assert main([str(t), "-o", str(out), "-v"]) == 0
    assert out.read_text(encoding="utf-8").split("\f")[0] == HEB_PAGE_TEXT
    err = capsys.readouterr().err
    assert "page 1: 2 of 3 lines reordered" in err and "page 2: 3 lines, under 25% Hebrew" in err
    assert main([str(t), "--emit", "tsv", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == reorder_tsv(t.read_text(encoding="utf-8")).document
    h = tmp_path / "page.hocr"
    h.write_text(hocr(HEB_PAGE), encoding="utf-8")
    assert main([str(h), "--emit", "hocr", "-o", str(out)]) == 0
    assert hocr_lines(out.read_text(encoding="utf-8"))[0] == ("rtl", ["word_3", "word_4", "word_1", "word_2"])
    assert main([str(h), "--cells", "--conservative", "-o", str(out)]) == 0


def test_cli_errors(tmp_path, capsys):
    t = tmp_path / "page.tsv"
    t.write_text(tsv(HEB_PAGE), encoding="utf-8")
    assert main([str(t), "--emit", "hocr"]) == 1
    assert "--emit hocr needs hocr input" in capsys.readouterr().err
    p = tmp_path / "page.txt"
    p.write_text("Orbit Mouse M5 מפרט טכני:\n", encoding="utf-8")
    assert main([str(p)]) == 1
    assert "tessedit_create_tsv=1" in capsys.readouterr().err
    assert main([str(tmp_path / "missing.tsv")]) == 1


def test_cli_reads_standard_input():
    r = subprocess.run([sys.executable, "-m", "ocrmypdf_hebrew.tessorder"], input=tsv(HEB_PAGE).encode(),
                       capture_output=True, check=True)
    assert r.stdout.decode("utf-8") == HEB_PAGE_TEXT


# ------------------------------------------------------------------ plugin: --hebrew-tess-order
def test_engine_selection(monkeypatch):
    pytest.importorskip("ocrmypdf")
    import ocrmypdf_hebrew
    from ocrmypdf_hebrew.tessmode import HebrewOrderTesseract

    def opts(engine="auto", langs=("heb",), on=True, **kw):
        h = dict(tess_order=on, order_conservative=False, order_cells=False, models=None, **kw)
        return NS(ocr_engine=engine, languages=list(langs), pdf_renderer="auto", hebrew=NS(**h))

    for o in (opts(), opts("tesseract"), opts(langs=["heb_rivok"]), opts(langs=["eng"])):
        assert isinstance(ocrmypdf_hebrew.get_ocr_engine(o), HebrewOrderTesseract)
    assert ocrmypdf_hebrew.get_ocr_engine(opts("none")) is None
    assert isinstance(ocrmypdf_hebrew.get_ocr_engine(opts(on=False)), ocrmypdf_hebrew.HebrewEngine)

    def no_models(*a, **k):
        raise AssertionError("the Tesseract mode must not fetch the paddleocr-hebrew models")
    monkeypatch.setattr(ocrmypdf_hebrew, "models_dir", no_models)
    ocrmypdf_hebrew.check_options(opts())


def test_generate_hocr_rewrites_hocr_and_sidecar_text(tmp_path, monkeypatch, caplog):
    pytest.importorskip("ocrmypdf")
    from ocrmypdf.builtin_plugins.tesseract_ocr import TesseractOcrEngine

    from ocrmypdf_hebrew.tessmode import HebrewOrderTesseract

    pages = {"heb": hocr(HEB_PAGE), "eng": hocr(ENG_PAGE), "bad": "<html><body><div class='ocr_page'>"}
    tess_text = "Annual Report " + RLM + "דוח שנתי" + LRM + "\n\nעלייה של 31% לעומת 2025.\n04.11.2026 תאריך:\n"

    def fake_tesseract(input_file, output_hocr, output_text, options):
        output_hocr.write_text(pages[input_file], encoding="utf-8")
        output_text.write_text(tess_text, encoding="utf-8")
    monkeypatch.setattr(TesseractOcrEngine, "generate_hocr", staticmethod(fake_tesseract))
    o = NS(hebrew=NS(order_conservative=False, order_cells=False))
    hp, tp = tmp_path / "p.hocr", tmp_path / "p.txt"

    HebrewOrderTesseract.generate_hocr("heb", hp, tp, o)
    assert tp.read_text(encoding="utf-8") == HEB_PAGE_TEXT
    assert hocr_lines(hp.read_text(encoding="utf-8"))[0] == ("rtl", ["word_3", "word_4", "word_1", "word_2"])

    HebrewOrderTesseract.generate_hocr("eng", hp, tp, o)                       # not a Hebrew page
    assert hp.read_text(encoding="utf-8") == pages["eng"] and tp.read_text(encoding="utf-8") == tess_text

    with caplog.at_level(logging.WARNING):
        HebrewOrderTesseract.generate_hocr("bad", hp, tp, o)                   # never fails the run
    assert "left as Tesseract wrote it" in caplog.text
    assert hp.read_text(encoding="utf-8") == pages["bad"] and tp.read_text(encoding="utf-8") == tess_text
