"""Layout tests on fixed word lists (no models needed)."""
from ocrmypdf_hebrew.hocr import to_hocr
from ocrmypdf_hebrew.layout import build_lines, lines_text, order_line, to_ocr_tree, word_direction


def W(x1, x2, text, y1=100, y2=130):
    return {"bbox": [x1, y1, x2, y2], "text": text}


def texts(line):
    return [w["text"] for w in line["words"]]


def test_word_direction():
    assert word_direction("שלום") == "rtl"
    assert word_direction("Hello") == "ltr"
    assert word_direction("2024") == "ltr"
    assert word_direction("ה-CEO") == "rtl"      # first strong char is Hebrew
    assert word_direction("(15%)") == "ltr"


def test_pure_hebrew_line_is_right_to_left():
    seg = [W(100, 200, "עולם"), W(300, 400, "שלום")]
    ordered, d = order_line(seg)
    assert d == "rtl" and [w["text"] for w in ordered] == ["שלום", "עולם"]


def test_ltr_run_inside_hebrew_keeps_its_own_order():
    # page, left to right:  עולם | Hello | 2024 | שלום
    seg = [W(100, 180, "עולם"), W(220, 300, "Hello"), W(320, 380, "2024"), W(420, 500, "שלום")]
    ordered, d = order_line(seg)
    assert d == "rtl"
    assert [w["text"] for w in ordered] == ["שלום", "Hello", "2024", "עולם"]


def test_english_only_line_is_ltr():
    ordered, d = order_line([W(300, 400, "World"), W(100, 200, "Hello")])
    assert d == "ltr" and [w["text"] for w in ordered] == ["Hello", "World"]


def test_column_gutter_splits_row_right_column_first():
    words = [W(100, 160, "שמאל"), W(170, 230, "טור"),           # left column
             W(600, 660, "ימין"), W(670, 730, "טור")]           # right column, gap 370 px >> 2x30
    lines = build_lines(words)
    assert len(lines) == 2
    assert texts(lines[0]) == ["טור", "ימין"]                   # right column first, RTL inside
    assert texts(lines[1]) == ["טור", "שמאל"]


def test_rows_top_to_bottom_and_text():
    words = [W(100, 200, "שנייה", 200, 230), W(100, 200, "ראשונה", 100, 130)]
    lines = build_lines(words)
    assert [texts(l) for l in lines] == [["ראשונה"], ["שנייה"]]
    assert lines_text(lines) == "ראשונה\nשנייה\n"


def test_geresh_yod_repair_per_word():
    # reading order: עמי 131  -> עמ' 131 ; standalone whitelist token עויד -> עו"ד
    words = [W(400, 470, "עמי"), W(340, 385, "131"), W(240, 325, "עויד")]
    line = build_lines(words)[0]
    assert texts(line) == ["עמ'", "131", 'עו"ד']


def test_vertical_margin_text_is_dropped_but_narrow_single_chars_stay():
    words = [W(0, 16, "Group D", 487, 586),          # vertical margin strip read as junk
             W(400, 410, "1", 100, 130),             # a narrow digit: tall and thin, keep
             W(420, 500, "שלום")]
    line = build_lines(words)[0]
    assert texts(line) == ["שלום", "1"]


def test_touching_boxes_are_pulled_apart():
    # overlapping detector boxes (unclip-expanded): gap -10 px, line height 30
    words = [W(100, 210, "קבלה"), W(200, 300, "מס")]
    line = build_lines(words)[0]
    (left, right) = sorted(line["words"], key=lambda w: w["bbox"][0])
    assert right["bbox"][0] - left["bbox"][2] >= 0.2 * 30 - 1     # now a clear gap
    assert left["bbox"][2] - left["bbox"][0] >= 0.75 * 110 - 1    # never trimmed past 25%


def test_ocr_tree_and_hocr():
    lines = build_lines([W(320, 400, "Hello"), W(420, 500, "שלום")])
    page = to_ocr_tree(lines, 1000, 800, 300.0, 0)
    assert page.ocr_class == "ocr_page" and len(page.children) == 1
    line = page.children[0]
    assert line.direction == "rtl"
    assert [(c.text, c.direction, c.language) for c in line.children] == [("שלום", "rtl", "heb"), ("Hello", "ltr", "eng")]
    h = to_hocr(lines, 1000, 800, 0)
    assert "ocrx_word" in h and "dir='rtl'" in h and "שלום" in h


def test_mixed_token_is_split_but_text_stays_whole():
    # one recognized word ב-3.5 between שלום (right) and עולם (left)
    words = [W(500, 580, "שלום"), W(380, 480, "ב-3.5"), W(280, 360, "עולם")]
    line = build_lines(words)[0]
    assert texts(line) == ["שלום", "ב-", "3.5", "עולם"]
    he, num = line["words"][1], line["words"][2]
    assert he["direction"] == "rtl" and num["direction"] == "ltr"
    assert num["bbox"][2] == he["bbox"][0]                         # touching, not pulled apart
    assert he["bbox"][0] > num["bbox"][0]                          # prefix on the right
    assert lines_text([line]) == "שלום ב-3.5 עולם\n"              # sidecar keeps the token


def test_split_mixed_patterns():
    from ocrmypdf_hebrew.layout import split_mixed
    t = lambda s: [p["text"] for p in split_mixed({"bbox": [0, 0, 100, 30], "text": s}, 0)]
    assert t("ה-CEO") == ["ה-", "CEO"]
    assert t("וב-2025") == ["וב-", "2025"]
    assert t("ל-20%") == ["ל-", "20%"]
    assert t("ב2024") == ["ב", "2024"]
    for keep in ("שלום", 'עו"ד', "ת.ד", "12,500", "Hello", "פור3ן", "2024-ב"):
        assert t(keep) == [keep]
