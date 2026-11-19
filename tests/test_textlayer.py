"""Text-layer check (ocrmypdf_hebrew.textlayer) on small made-up fixtures (no real documents)."""
import re
import shutil
from pathlib import Path

import pytest

from ocrmypdf_hebrew.textlayer import THRESHOLDS, agreement, check_page, check_pdf, tokens, wordlist

PARA = (
    "מערכת הבריאות בישראל מספקת שירותים לכל התושבים באמצעות קופות החולים.\n"
    "בשנים האחרונות גדל מספר המטופלים בבתי החולים, והממשלה החליטה להקצות\n"
    "תקציב נוסף לפיתוח שירותים בפריפריה. לפי הנתונים, רוב התושבים מרוצים\n"
    "מהשירות אך מתלוננים על זמני ההמתנה הארוכים בחדרי המיון ובמרפאות.\n"
)
HEB = {chr(c) for c in range(0x05D0, 0x05EB)}


def visual(text):
    """What a visual-order PDF stores: every line left to right as displayed."""
    return "\n".join(line[::-1] for line in text.splitlines())


def test_wordlist_loads_without_header():
    wl = wordlist()
    assert len(wl) == 50000
    assert {"של", "ישראל", "הבריאות"} <= wl
    assert not any(w.startswith("#") for w in wl)


def test_clean_hebrew_is_trusted():
    r = check_page(PARA)
    assert r.verdict == "trust" and not r.reasons and not r.warnings
    assert r.scores["forward_share"] > 0.8 and r.scores["reversed"] == 0


def test_visual_order_page():
    r = check_page(visual(PARA))
    assert r.verdict == "reocr"
    assert "visual_order" in r.reasons and "visual_lines" in r.reasons


def test_symbol_font_bullets_are_not_broken_encoding():
    text = "\n".join(f"\uf0b7 {line}" for line in PARA.splitlines()) + "\n\uf0a7סעיף נוסף\n\uf0fc"
    r = check_page(text)
    assert r.verdict == "trust" and "encoding" not in r.types
    assert r.scores["symbol_chars"] == 6 and r.scores["broken_tokens"] == 0


def test_private_use_letters_are_broken_encoding():
    pua = "".join(chr(0xF0E0 + ord(c) - 0x05D0) if c in HEB else c for c in PARA)
    r = check_page(pua)
    assert r.verdict == "reocr" and "encoding" in r.reasons


def test_replacement_and_control_characters():
    assert "encoding" in check_page("".join("\ufffd" if c in HEB else c for c in PARA)).reasons
    ctrl = "".join(chr(1 + ord(c) - 0x05D0) if c in HEB else c for c in PARA)
    assert "encoding" in check_page(ctrl).reasons


def test_presentation_forms_inside_words():
    # U+FB2A (shin with shin dot) and U+FB4B (vav with holam) in every word that has them
    pf = PARA.replace("ש", "\ufb2a").replace("ו", "\ufb4b")
    assert "encoding" in check_page(pf).reasons


def test_words_dropped_digits_left():
    # a font without a Unicode map for its Hebrew glyphs: only digits and punctuation come out
    text = "245\n18.8 60.6 5.1 22.3 16.6 26.6\n. , , :\n. 2016 **\n- 100,000- 2020-2010\n" * 3
    r = check_page(text)
    assert r.verdict == "reocr" and r.reasons == ["encoding"] and r.scores["letter_share"] == 0
    assert check_page("2023 2024 2025 סה\"כ 1,234 5,678 9,012 טבלה 3 מקור הלמ\"ס " * 4).verdict == "trust"


def test_latin1_mojibake():
    moj = PARA.encode("cp1255").decode("latin-1")
    r = check_page(moj)
    assert r.verdict == "reocr" and "encoding" in r.reasons


def test_gibberish_hebrew_is_encoding():
    # every letter shifted by one: Hebrew letters, but no words
    shifted = "".join(chr(0x05D0 + (ord(c) - 0x05D0 + 1) % 27) if c in HEB else c for c in PARA)
    r = check_page(shifted)
    assert "encoding" in r.reasons


def test_empty_page():
    for text in ("", "  \n ", "12", "עמוד 3"):
        r = check_page(text)
        assert r.verdict == "reocr" and r.reasons == ["no_text"]


def test_english_page_is_trusted():
    r = check_page("The committee discussed the annual report and approved the budget for 2025. " * 3)
    assert r.verdict == "trust"


def test_visual_tokens_are_warnings_on_a_good_page():
    text = PARA + "כ46%- מהתושבים טסו מנתב\"ג, ראו ג\"מנתב )כ41%- בשנה(.\n"
    r = check_page(text)
    assert r.verdict == "trust" and "visual_tokens" in r.warnings
    assert r.scores["visual_token_kinds"] == {"acronym": 1, "prefix_number": 2, "paren_close": 1}


def test_number_tokens_in_visual_order():
    r = check_page(PARA + "עלה ב,10%- ירד כ.26%- לפי חוק התשנ\"ו1996- וחוק התשס\"ז,2007- שיעור 100,000-ל\n")
    assert r.scores["visual_token_kinds"] == {"prefix_number": 4, "number_prefix": 1}
    r = check_page(PARA + "עלה ב-10%, ירד כ-26%. לפי חוק התשנ\"ו-1996 וחוק התשס\"ז-2007, בשנים 2023-2024\n")
    assert r.scores["visual_tokens"] == 0


def test_logical_tokens_and_quotations_are_not_visual():
    text = PARA + 'כ-46% מהתושבים טסו מנתב"ג. מספר ה"מנויים" גדל, וגם ל"עבודה מרחוק" יש ביקוש (ראו פרק 2).\n'
    r = check_page(text)
    assert r.scores["visual_tokens"] == 0 and r.scores["visual_punct"] == 0


def test_punctuation_on_the_wrong_side_is_a_warning_only():
    text = PARA + "המשרדים ,בהן משרד הבריאות :מקור הנתונים )ראו פרק 2( .שונים\n"
    r = check_page(text)
    assert r.verdict == "trust" and r.warnings == ["visual_punct"]
    assert r.scores["visual_token_kinds"] == {"leading_punct": 3, "paren_open": 1, "paren_close": 1}


def test_many_visual_tokens_cause_reocr():
    rows = "\n".join(f"ב{y}- עלה מספר המבקרים לכ{n},000- איש" for y, n in zip(range(2010, 2024), range(10, 24)))
    r = check_page(rows)
    assert r.verdict == "reocr" and "visual_tokens" in r.reasons


def test_unmirrored_parentheses_are_punctuation_only():
    text = PARA + "כפי שתואר )ראו פרק 2( ובסעיף 11)א( לחוק.\n"
    r = check_page(text)
    assert r.verdict == "trust" and r.scores["visual_tokens"] == 0 and r.warnings == ["visual_punct"]
    assert r.scores["visual_token_kinds"] == {"parens": 1, "paren_open": 1, "paren_close": 1}


def test_mixed_lines_stored_left_to_right():
    # a made-up bilingual table, rows extracted left to right (English first, Hebrew word order reversed)
    table = "\n".join([
        "Region and year (1) ושנה אזור",
        "PERCENTAGES באחוזים נתונים",
        "North 12 15 18 צפון",
        "Center and coast 21 19 1,204 החוף ומישור מרכז",
        "South 9 8 7 דרום",
        "Total households 3,210 2,950 בית משקי הכל סך",
    ])
    r = check_page(table)
    assert r.scores["visual_line_kinds"] == {"ltr_mixed": 6} and r.scores["visual_line_words"] == 1.0
    assert r.verdict == "trust" and r.warnings == ["visual_lines"]     # the extractor's doing
    logical = "\n".join(["אזור ושנה (1) Region and year", "נתונים באחוזים PERCENTAGES", "צפון 18 15 12 North",
                         "מרכז ומישור החוף 1,204 19 21 Center and coast", "דרום 7 8 9 South",
                         "סך הכל משקי בית 2,950 3,210 Total households"])
    assert check_page(logical).verdict == "trust" and not check_page(logical).warnings


def test_lines_with_reversed_letters_cause_reocr():
    lines = PARA.splitlines()
    mixed = "\n".join(lines[:2] + [visual(line) for line in lines[2:]]) + "\n" + PARA   # 2 of 8 lines reversed
    r = check_page(mixed)
    assert r.verdict == "trust" and "visual_lines" in r.warnings
    r = check_page("\n".join(lines[:1] + [visual(line) for line in lines[1:]]))  # 3 of 4 lines reversed
    assert r.verdict == "reocr" and "visual_lines" in r.reasons


def test_reversed_word_order_lines():
    # pypdfium2 5.13 style: line in visual order, letters inside each word put back in order
    rev = [re.sub("[\u05d0-\u05ea]+", lambda m: m.group()[::-1], line[::-1]) for line in PARA.splitlines()]
    assert rev[0].startswith(".החולים קופות")
    r = check_page("\n".join(rev))
    # only the lines that end a sentence show it (a full stop at the start); 2 of 4 here
    assert r.scores["visual_line_kinds"] == {"lead_punct": 2}
    assert r.scores["visual_line_words"] >= 0.5
    assert r.verdict == "trust" and "visual_lines" in r.warnings and "visual_punct" in r.warnings


def test_extractor_disagreement():
    assert agreement(PARA, PARA) == 1.0
    assert check_page(PARA, alt_text=PARA).verdict == "trust"
    half = "\n".join(PARA.splitlines()[:1])
    r = check_page(PARA, alt_text=half)
    assert r.verdict == "reocr" and "extractor_disagree" in r.reasons and r.scores["agreement"] < 0.8


def test_tokens_normalise_bidi_marks_niqqud_and_quotes():
    assert tokens("\u202bש\u05b8\u05c1לו\u05b9ם\u202c, עולם! צה״ל") == ["שלום", "עולם", 'צה"ל']
    assert tokens("טלפון0775") == ["טלפון", "0775"]


def test_thresholds_override():
    text = PARA + "כ46%- מהתושבים\n"
    assert check_page(text).verdict == "trust"
    assert check_page(text, thresholds={"visual_tokens": 0.01}).verdict == "reocr"
    assert THRESHOLDS["visual_tokens"] == 0.10


# ------------------------------------------------------------------ PDFs (fpdf2 + a Hebrew font)
FONT = next((p for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                         "/usr/share/fonts/truetype/freefont/FreeSans.ttf"] if Path(p).exists()), None)
needs_font = pytest.mark.skipif(FONT is None, reason="no TTF font with Hebrew")


def make_pdf(path, pages):
    fpdf = pytest.importorskip("fpdf")
    pdf = fpdf.FPDF()
    pdf.add_font("heb", fname=FONT)
    pdf.set_font("heb", size=12)
    for text in pages:
        pdf.add_page()
        for line in text.splitlines():
            pdf.cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))
    return path


@needs_font
def test_check_pdf_logical_and_visual_pages(tmp_path):
    # fpdf2 without text shaping draws a string's glyphs left to right, and pdfium reads RTL runs
    # right to left: the reversed string extracts in logical order (page 1); the logical string
    # is drawn mirrored and extracts in visual order (page 2); page 3 has no text
    path = make_pdf(tmp_path / "t.pdf", [visual(PARA), PARA, ""])
    res = check_pdf(path, pdftotext=False)
    assert [r.page for r in res] == [0, 1, 2]
    assert [r.verdict for r in res] == ["trust", "reocr", "reocr"]
    assert "visual_order" in res[1].reasons and res[2].reasons == ["no_text"]
    if shutil.which("pdftotext"):
        res = check_pdf(path)
        assert res[0].verdict == "trust" and "agreement" in res[0].scores


# ------------------------------------------------------------------ plugin: --hebrew-reocr-broken
@needs_font
def test_validate_hook_selects_broken_pages(tmp_path):
    from types import SimpleNamespace as NS

    pytest.importorskip("ocrmypdf")
    from ocrmypdf._options import ProcessingMode

    import ocrmypdf_hebrew

    path = make_pdf(tmp_path / "t.pdf", [visual(PARA), PARA, "", visual(PARA)])
    page = lambda text, images: NS(has_text=text, images=[1] if images else [])  # noqa: E731
    info = NS(filename=path, pages=[page(True, False), page(True, False), page(False, True), page(True, False)])

    def opts(mode=ProcessingMode.skip, pages=None, on=True):
        return NS(mode=mode, pages=pages, hebrew=NS(reocr_broken=on),
                  is_force_mode=mode in (ProcessingMode.force, ProcessingMode.force_ocr_no_links))

    o = opts()
    ocrmypdf_hebrew.validate(info, o)
    assert o.mode == ProcessingMode.force and o.pages == {1, 2}     # broken page + page without text
    o = opts(pages={0, 2, 3})                                        # the user's --pages is respected
    ocrmypdf_hebrew.validate(info, o)
    assert o.mode == ProcessingMode.skip                             # no broken page among them
    o = opts(mode=ProcessingMode.default, pages={0, 3})
    ocrmypdf_hebrew.validate(info, o)
    assert o.mode == ProcessingMode.skip and o.pages == {0, 3}       # nothing broken: like --skip-text
    for mode in (ProcessingMode.force, ProcessingMode.redo):
        o = opts(mode=mode)
        ocrmypdf_hebrew.validate(info, o)
        assert o.mode == mode and o.pages is None                    # every page is OCR'd anyway
    o = opts(on=False)
    ocrmypdf_hebrew.validate(info, o)
    assert o.mode == ProcessingMode.skip and o.pages is None         # option off: untouched
