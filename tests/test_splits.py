"""splits.merge_split_tokens: made-up word boxes and a fake re-reader, no models."""
from ocrmypdf_hebrew.splits import accept, candidate_groups, merge_split_tokens, union_box


def w(x1, x2, text, y1=100, y2=130):
    return {"bbox": [x1, y1, x2, y2], "text": text}


def fake_reread(answers):
    """Returns the answer for each union box, keyed by its left edge."""
    calls = []

    def reread(boxes):
        calls.append(boxes)
        return [answers.get(b[0], "") for b in boxes]
    reread.calls = calls
    return reread


def test_overlapping_number_pieces_are_reread_as_one():
    words = [w(100, 160, "058"), w(150, 300, "5769628"), w(400, 470, "טלפון")]
    rr = fake_reread({100: "0585769628"})
    out, n = merge_split_tokens(words, rr)
    assert n == 1
    texts = sorted(x["text"] for x in out)
    assert texts == sorted(["0585769628", "טלפון"])
    merged = next(x for x in out if x["text"] == "0585769628")
    assert merged["bbox"] == [100, 100, 300, 130]


def test_doubled_character_is_not_kept():
    # 12,203.39 read as 12,203 + 3.39: the joined reading replaces both pieces
    words = [w(100, 200, "12,203"), w(190, 260, "3.39")]
    out, n = merge_split_tokens(words, fake_reread({100: "12,203.39"}))
    assert n == 1 and [x["text"] for x in out] == ["12,203.39"]


def test_email_pieces():
    words = [w(100, 250, "name39"), w(240, 420, "9@gmail.com")]
    out, n = merge_split_tokens(words, fake_reread({100: "name39@gmail.com"}))
    assert n == 1 and out[0]["text"] == "name39@gmail.com"


def test_separate_numbers_a_space_apart_are_not_candidates():
    # gap 15 px = 0.5 line heights: a normal word space
    assert candidate_groups([w(100, 200, "274.00"), w(215, 330, "1,096.00")]) == []


def test_reading_with_a_space_keeps_the_pieces():
    words = [w(100, 200, "274.00"), w(198, 330, "1,096.00")]
    out, n = merge_split_tokens(words, fake_reread({100: "274.00 1,096.00"}))
    assert n == 0 and out == words


def test_hebrew_pieces_are_never_joined():
    assert candidate_groups([w(100, 200, "שלום"), w(195, 300, "2024")]) == []
    assert candidate_groups([w(100, 200, "ב-"), w(195, 300, "2024")]) == []


def test_hebrew_word_between_numbers_keeps_them_apart():
    words = [w(100, 200, "12"), w(195, 260, "עד"), w(255, 330, "34")]
    assert candidate_groups(words) == []


def test_latin_words_without_digits_are_left_alone():
    assert candidate_groups([w(100, 200, "Machine"), w(195, 300, "Learning")]) == []


def test_different_heights_or_lines_are_not_joined():
    assert candidate_groups([w(100, 200, "0775600604"), w(195, 215, ":", y1=80, y2=150)]) == []
    assert candidate_groups([w(100, 200, "123"), w(195, 300, "456", y1=140, y2=170)]) == []


def test_chain_of_three_pieces_is_one_group():
    words = [w(300, 380, "4567"), w(100, 210, "IL12"), w(200, 310, "0123")]
    groups = candidate_groups(words)
    assert groups == [[1, 2, 0]]
    assert union_box([words[i] for i in groups[0]]) == [100, 100, 380, 130]


def test_accept_rules():
    assert accept("0585769628", ["058", "5769628"])
    assert accept("12,203.39", ["12,203", "3.39"])
    assert not accept("", ["058", "5769628"])
    assert not accept("058 5769628", ["058", "5769628"])
    assert not accept("05857", ["058", "5769628"])            # shorter than the longest piece
    assert not accept("0585769628123", ["058", "5769628"])    # much longer than both pieces
    assert not accept("שלום", ["058", "5769628"])


def test_no_candidates_means_no_reread_call():
    rr = fake_reread({})
    out, n = merge_split_tokens([w(100, 200, "שלום"), w(300, 400, "עולם")], rr)
    assert n == 0 and rr.calls == []


def test_engine_rejoins_by_default_and_not_with_the_flag(tmp_path, monkeypatch):
    import pytest
    pytest.importorskip("ocrmypdf")
    from types import SimpleNamespace as NS

    from PIL import Image

    import ocrmypdf_hebrew

    page = tmp_path / "page.png"
    Image.new("RGB", (600, 200), "white").save(page)
    words = [w(100, 160, "058"), w(150, 300, "5769628"), w(312, 380, "טלפון")]   # one line

    class FakeRec:
        def rec_crops(self, crops, mode="cascade"):
            return ["0585769628" for _ in crops]

    class FakeOCR:
        gershayim = True
        rec = FakeRec()

        def read_array(self, img, rec_mode="cascade"):
            return {"words": [dict(x) for x in words]}

    monkeypatch.setattr(ocrmypdf_hebrew, "_reader", lambda *a: FakeOCR())
    monkeypatch.setattr(ocrmypdf_hebrew, "models_dir", lambda *a, **k: "unused")

    def run(**kw):
        h = dict(pipeline="word", rec_mode="cascade", models=None, threads=1, no_rejoin=False) | kw
        lines, *_ = ocrmypdf_hebrew._recognize(page, NS(hebrew=NS(**h)))
        from ocrmypdf_hebrew.layout import lines_text
        return lines_text(lines)

    assert run() == "טלפון 0585769628\n"
    assert run(no_rejoin=True) == "טלפון 058 5769628\n"
    assert run(pipeline="line") == "טלפון 058 5769628\n"


def test_edge_cut_numbers_are_reread():
    from ocrmypdf_hebrew.splits import accept_edge, edge_suspects, repair_tokens

    words = [w(100, 220, "21,000.0C"), w(300, 360, "1.00"), w(400, 470, "USB-C"), w(500, 560, "3.5GB"),
             w(600, 700, "סה\"כ")]
    assert edge_suspects(words) == [0]
    assert accept_edge("21,000.00", "21,000.0C")
    assert not accept_edge("21,000.0C", "21,000.0C")                 # still a letter: keep the original
    assert not accept_edge("21,000 00", "21,000.0C")
    assert not accept_edge("5C", "5C")                               # a letter stays: keep the original
    assert not accept_edge("21,000.00000", "21,000.0C")              # much longer: keep the original
    rr = fake_reread({100: "21,000.00"})
    out, stats = repair_tokens(words, rr)
    assert stats == {"merged": 0, "edge": 1}
    assert [x["text"] for x in out][0] == "21,000.00" and out[0]["bbox"] == [100, 100, 220, 130]
    assert len(rr.calls) == 1


def test_repair_tokens_batches_groups_and_edges_in_one_call():
    from ocrmypdf_hebrew.splits import repair_tokens

    words = [w(100, 160, "058"), w(150, 300, "5769628"), w(400, 500, "1.0C")]
    rr = fake_reread({100: "0585769628", 400: "1.00"})
    out, stats = repair_tokens(words, rr)
    assert stats == {"merged": 1, "edge": 1}
    assert sorted(x["text"] for x in out) == ["0585769628", "1.00"]
    assert len(rr.calls) == 1 and len(rr.calls[0]) == 2
