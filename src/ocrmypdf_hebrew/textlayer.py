"""Decide, per PDF page, whether the page's Hebrew text layer can be trusted.

Born-digital Hebrew PDFs often carry text that extracts wrong. This module looks at the
extracted text of a page (no OCRmyPDF dependency) and returns a verdict:

    trust   keep the text layer
    reocr   the text is missing or broken: rasterize the page and OCR it

    from ocrmypdf_hebrew.textlayer import check_page, check_pdf
    check_page(text, alt_text=None)      # one page; alt_text = a second extractor's text
    check_pdf("doc.pdf")                 # one PageCheck per page (pypdfium2 + pdftotext)

Failure types (``PageCheck.reasons`` holds those that cause ``reocr``; ``warnings`` holds
those found below the re-OCR threshold, so callers that extract text can repair them):

    no_text             (almost) no text on the page
    encoding            broken font encodings: private-use, U+FFFD, control or Hebrew
                        presentation-form characters inside words; Latin-1 mojibake;
                        Hebrew "words" that are not words (forward and reversed); words
                        missing while digits and punctuation remain (glyphs without Unicode)
    visual_order        Hebrew stored in visual order: words hit the word list reversed (``םולש``)
    visual_lines        lines in visual order: reversed Hebrew, word order reversed (the full
                        stop comes first), mixed Hebrew/English lines stored left to right
                        (``Region and year (1) ושנה אזור``)
    visual_tokens       numbers and acronyms stored in visual order inside a token: ``כ46%-``
                        for ``כ-46%``, ``ג"מנתב`` for ``מנתב"ג``
    visual_punct        punctuation on the wrong side of a word or not mirrored: ``,בהן`` for
                        ``בהן,``, ``)פרק 2(`` for ``(פרק 2)``. Mostly the extractor's BiDi (it also
                        shows when extracting OCRmyPDF's own text layer), so warning only
    extractor_disagree  two extractors (e.g. pypdfium2 and pdftotext) return different words

Re-OCR replaces a born-digital page by an image plus OCR text, which costs ~5-10% of the
words on a clean page. The thresholds therefore re-OCR only pages whose layer is worse than
that, and only for failures that re-OCR fixes (missing text, broken characters, reversed
letters, numbers stored in visual order). Word order inside lines and punctuation placement
depend on the extractor's BiDi and come back after re-OCR, so they are warnings only.

Symbol-font bullets (U+F0B7 and friends, private-use code points) are counted separately:
they are standalone symbols, not broken Hebrew.

Word list: ``data/hebrew_words.txt.gz``, the 50,000 most frequent Hebrew words of
tesseract-ocr/langdata_lstm ``heb/heb.wordlist`` (Apache-2.0), niqqud removed.
"""
from __future__ import annotations

import collections
import gzip
import re
import shutil
import subprocess
import unicodedata
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from importlib import resources
from typing import Optional

__all__ = ["PageCheck", "THRESHOLDS", "check_page", "check_pdf", "extract_pdf", "agreement", "tokens"]

# Re-OCR thresholds (checked on a private set of born-digital Hebrew PDFs and on synthetic corruptions)
THRESHOLDS = {
    "min_tokens": 5,              # fewer tokens than this: no_text
    "min_heb_words": 10,          # Hebrew words (3+ letters) needed for the page-level word tests
    "encoding_tokens": 0.05,      # share of tokens with broken characters
    "mojibake_letters": 0.30,     # share of letters that are Latin-1 accented letters (Hebrew in cp1255/iso-8859-8)
    "letter_share": 0.05,         # letters / (letters + digits) below this on a page of ...
    "min_letter_tokens": 20,      # ... 20+ tokens: words were dropped (glyphs without Unicode)
    "known_words": 0.40,          # forward word-list hits below this share: encoding (gibberish Hebrew)
    "reversed_ratio": 3.0,        # visual_order when forward < ratio x reversed hits ...
    "reversed_min": 3,            # ... and at least this many reversed hits
    "reversed_share": 0.20,       # ... and this share of the Hebrew words (else: encoding, gibberish)
    "visual_lines": 0.30,         # share of Hebrew words in lines with reversed letters
    "visual_tokens": 0.10,        # share of Hebrew tokens with numbers/acronyms in visual order
    "agreement": 0.80,            # F1 of the letter/digit runs of two extractors
    # below the re-OCR thresholds, report a warning from:
    "warn_visual_lines": 0.05,    # share of Hebrew words in visual-order lines of any kind
    "warn_visual_tokens": 0.01,   # (and 2+ tokens)
    "warn_visual_punct": 0.01,    # (and 2+ tokens); visual_punct is never a reason
    "warn_agreement": 0.90,
}

_HEB = "א-ת"
_FINALS = set("ךםןףץ")
_BIDI = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff\u061c"))
_FOLD = str.maketrans({"׳": "'", "״": '"', "־": "-", "–": "-", "—": "-", "‘": "'", "’": "'", "“": '"', "”": '"'})
_BAD = re.compile("[\ue000-\uf8ff\U000f0000-\U0010fffd\ufffd\ufb1d-\ufb4f\x00-\x08\x0e-\x1f\x7f]")
_MOJIBAKE = re.compile("[À-ÿ]")
_LETTER = re.compile(f"[A-Za-zÀ-ɏ{_HEB}]")
_HEB_RUN = re.compile(f"[{_HEB}]+(?:[\"'][{_HEB}]+)*")   # acronyms (צה"ל, למ"ס) stay whole
_HEB_CHAR = re.compile(f"[{_HEB}]")
_STRONG = re.compile(f"[A-Za-z]{{2,}}|[{_HEB}]")      # one Latin letter alone is often a bullet (o, l, n)
_URLISH = re.compile(r"\S*(?:https?://|www\.|@)\S*|\S+\.(?:il|com|org|net|gov|edu|int|eu|uk)\S*", re.I)

# Visual-order patterns inside tokens (text already folded, bidi controls removed).
# "content": letters/digits of a token in visual order; the same in every extractor (Word-made
# PDFs). "punct": neutral characters on the wrong side of a word or not mirrored.
_P = "בהוכלמש"                     # one-letter prefixes; an acronym mark after one may open a quotation
_END = "(?![^\\s.,;:!?()\\[\\]])"   # followed by a space, punctuation or the end
_VISUAL_PATTERNS = {
    # ג"מנתב for מנתב"ג, ס''למ for למ"ס (mark after the first letter, which is not a prefix)
    "acronym": (f"(?<![{_HEB}\"'])[{_HEB}](?<![{_P}])(?:\"|'')[{_HEB}]{{2,5}}(?![{_HEB}\"'])", "content"),
    # ל"צה for צה"ל, if no closing quote follows on the line (else: ה"מנויים", a quotation)
    "acronym_prefix": (f"(?<![{_HEB}\"'])[{_P}](?:\"|'')[{_HEB}]{{2,4}}(?![{_HEB}\"'])(?![^\\n\"]*\")", "content"),
    # כ46%- for כ-46%, )כ41%- for (כ-41%, כ,10%- for כ-10%, התשנ"ו1996- for התשנ"ו-1996
    "prefix_number": (f"(?<![^\\s()\\[\\]])[{_HEB}][{_HEB}\"']*[,.;:]?\\d[\\d.,/:%]*-{_END}", "content"),
    # 100,000-ל for ל-100,000 (number first, then the prefix)
    "number_prefix": (f"(?<![^\\s()\\[\\]])\\d[\\d.,%]*-[{_P}]{{1,2}}{_END}", "content"),
    "percent": ("(?<![^\\s()])%\\d", "content"),                                   # %46 for 46%
    "leading_punct": (f"(?<![^\\s(])[,.:;?!][{_HEB}]", "punct"),                    # ,בהן for בהן,
    "parens": (f"\\)[{_HEB}]{{1,2}}\\(", "punct"),                                # )א( for (א)
    "paren_open": (f"(?<![^\\s.,;:])\\)[{_HEB}]{{2,}}", "punct"),                 # )פרק 2( for (פרק 2)
    "paren_close": (f"(?:[{_HEB}]{{2,}}|\\d)\\({_END}", "punct"),
}
_VISUAL_RE = {k: (re.compile(v), kind) for k, (v, kind) in _VISUAL_PATTERNS.items()}
_LINE_LEAD_PUNCT = re.compile(f"^\\s*[,.:;?!][{_HEB}]")   # sentence end at the start: word order reversed
_LINE_TRAIL_PUNCT = re.compile(f"[{_HEB}][,.:;?!]\\s*$")   # sentence end at the end: logical


# ------------------------------------------------------------------ text helpers
def _clean(text: str) -> str:
    """Bidi controls removed, niqqud removed (also from presentation forms), quotes folded."""
    t = unicodedata.normalize("NFD", (text or "").translate(_BIDI))
    t = "".join(c for c in t if not ("\u0591" <= c <= "\u05c7" and unicodedata.category(c) == "Mn"))
    return unicodedata.normalize("NFC", t).translate(_FOLD)


_STRIP = ".,:;!?()[]{}\"'-_/\\₪%*•·"


def tokens(text: str) -> list[str]:
    """Order-free comparison tokens: cleaned, Hebrew/digit runs split, edge punctuation stripped."""
    t = re.sub(f"(?<=[{_HEB}])(?=\\d)|(?<=\\d)(?=[{_HEB}])", " ", _clean(text))
    return [w for w in (x.strip(_STRIP) for x in t.split()) if w]


_ALNUM = re.compile(f"[{_HEB}]+|[A-Za-z]+|\\d+")


def agreement(a: str, b: str) -> float:
    """F1 between the letter and digit runs of two texts (1.0 = same words, any order).

    Punctuation is left out on purpose: extractors place and mirror it differently (``5)א(``
    vs ``(א)5``), which is cosmetic and comes back after re-OCR.
    """
    ca, cb = (collections.Counter(_ALNUM.findall(_clean(t))) for t in (a, b))
    n = sum(ca.values()) + sum(cb.values())
    return 1.0 if n == 0 else 2 * sum((ca & cb).values()) / n


@lru_cache(maxsize=1)
def wordlist() -> frozenset:
    data = resources.files(__package__).joinpath("data/hebrew_words.txt.gz").read_bytes()
    lines = gzip.decompress(data).decode("utf-8").splitlines()
    return frozenset(w for w in lines if w and not w.startswith("#"))


def _heb_words(text):
    """Hebrew words without acronym marks (an acronym's parts are not words: הלמ reversed is מלה)."""
    return [w for w in _HEB_RUN.findall(text) if "'" not in w and '"' not in w]


def _first_last_strong(line: str):
    s = _STRONG.findall(_URLISH.sub(" xx ", line))        # a URL or e-mail counts as one Latin word
    if not s:
        return None, None
    heb = lambda c: "א" <= c[0] <= "ת"  # noqa: E731
    return ("heb" if heb(s[0]) else "lat"), ("heb" if heb(s[-1]) else "lat")


def _word_order(words, wl):
    """(forward hits, reversed-only hits, final letter first, final letter last) over Hebrew words."""
    fwd = rev = fin_first = fin_last = 0
    for w in words:
        if len(w) >= 3:
            if w in wl:
                fwd += 1
            elif w[::-1] in wl:
                rev += 1
        if len(w) >= 2:
            fin_first += w[0] in _FINALS
            fin_last += w[-1] in _FINALS
    return fwd, rev, fin_first, fin_last


def _is_reversed(fwd, rev, fin_first, fin_last) -> bool:
    """A run of Hebrew words reads better reversed (word list, then final-letter positions)."""
    if fwd + rev:
        return rev > fwd
    return fin_first > fin_last


# ------------------------------------------------------------------ result
@dataclass
class PageCheck:
    verdict: str                                     # "trust" or "reocr"
    reasons: list = field(default_factory=list)      # failure types that cause reocr
    warnings: list = field(default_factory=list)     # failure types found below the reocr threshold
    scores: dict = field(default_factory=dict)
    page: Optional[int] = None                       # 0-based, set by check_pdf

    def as_dict(self) -> dict:
        return asdict(self)

    @property
    def types(self) -> list:
        """Every failure type found (reasons + warnings)."""
        return self.reasons + self.warnings


# ------------------------------------------------------------------ the check
def check_page(text: str, alt_text: Optional[str] = None, thresholds: Optional[dict] = None) -> PageCheck:
    """Check one page's extracted text; ``alt_text`` is the same page from a second extractor."""
    th = dict(THRESHOLDS, **(thresholds or {}))
    wl = wordlist()
    raw = (text or "").translate(_BIDI)
    clean = _clean(text)
    toks = clean.split()
    s: dict = {"tokens": len(toks)}
    reasons, warns = [], []

    def flag(kind, severe):
        if severe and kind in warns:
            warns.remove(kind)
        if kind not in reasons + warns:
            (reasons if severe else warns).append(kind)

    if len(tokens(text)) < th["min_tokens"]:
        flag("no_text", True)

    # --- encoding: broken characters inside tokens; bullets (one symbol, alone or glued) don't count
    broken = symbols = 0
    for t in raw.split():
        core = _BAD.sub("", t[1:-1]) if len(t) > 2 else ""
        n_bad = len(_BAD.findall(t))
        if not n_bad:
            continue
        inner_bad = len(_BAD.findall(t[1:-1])) if len(t) > 2 else 0
        if n_bad == 1 and inner_bad == 0:
            symbols += 1                               # "\uf0b7" or "\uf0b7במסמך"
        elif n_bad >= 2 or core:
            broken += 1
    letters = len(_LETTER.findall(clean))
    mojibake = len(_MOJIBAKE.findall(clean))
    heb_letters = len(_HEB_CHAR.findall(clean))
    s.update(symbol_chars=symbols, broken_tokens=broken, broken_share=round(broken / max(1, len(toks)), 4),
             mojibake_share=round(mojibake / max(1, letters), 4), hebrew_letters=heb_letters)
    if broken and broken / max(1, len(toks)) >= th["encoding_tokens"]:
        flag("encoding", True)
    elif broken >= 3:
        flag("encoding", False)
    if letters >= 50 and mojibake / letters >= th["mojibake_letters"] and heb_letters < mojibake:
        flag("encoding", True)
    # glyphs without a Unicode mapping are dropped: digits and punctuation survive, words vanish
    digits = sum(c.isdigit() for c in clean)
    s["letter_share"] = round(letters / max(1, letters + digits), 4)
    if len(toks) >= th["min_letter_tokens"] and letters < th["letter_share"] * (letters + digits):
        flag("encoding", True)

    # --- Hebrew letter order: word list forward vs reversed, final-letter positions
    words = _heb_words(clean)
    fwd, rev, fin_first, fin_last = _word_order(words, wl)
    n3 = sum(len(w) >= 3 for w in words)
    s.update(hebrew_words=n3, forward=fwd, reversed=rev, forward_share=round(fwd / max(1, n3), 4),
             final_first=fin_first, final_last=fin_last)
    if n3 >= th["min_heb_words"]:
        if fwd < th["reversed_ratio"] * rev and rev >= th["reversed_min"] and rev / n3 >= th["reversed_share"]:
            flag("visual_order", True)
        elif fwd / n3 < th["known_words"]:
            flag("encoding", True)

    # --- lines: reversed Hebrew runs, reversed word order, mixed lines stored left to right
    vis_words = all_words = vis_lines = heb_lines = lead = trail = rev_words = 0
    kinds = collections.Counter()
    for line in clean.splitlines():
        lw = [w for w in _heb_words(line) if len(w) >= 2]
        if not lw:
            continue
        if len(lw) >= 3:                              # sentences, not table cells like ":מתוכם"
            lead += bool(_LINE_LEAD_PUNCT.search(line))
            trail += bool(_LINE_TRAIL_PUNCT.search(line))
        heb_lines += 1
        all_words += len(lw)
        first, last = _first_last_strong(line)
        if _is_reversed(*_word_order(lw, wl)):
            kinds["letters"] += 1                     # םולש
            rev_words += len(lw)
        elif first == "lat" and last == "heb":
            kinds["ltr_mixed"] += 1                   # Region and year (1) ושנה אזור
        elif _LINE_LEAD_PUNCT.match(line):
            kinds["lead_punct"] += 1                  # .הארץ במרכז  (word order reversed)
        else:
            continue
        vis_lines += 1
        vis_words += len(lw)
    vl = vis_words / max(1, all_words)
    # Lines that end a sentence show the direction of every line: an extractor that reverses
    # word order puts the full stop first. Apply that share to the lines without punctuation.
    if lead >= 2 and lead > trail:
        vl = max(vl, lead / (lead + trail))
    rl = rev_words / max(1, all_words)
    s.update(hebrew_lines=heb_lines, visual_lines=vis_lines, visual_line_words=round(vl, 4),
             reversed_line_words=round(rl, 4), visual_line_kinds=dict(kinds),
             punct_lines_lead=lead, punct_lines_trail=trail)
    # Only lines with reversed letters cause re-OCR. Word order (mixed lines left to right, full
    # stop first) comes from the extractor's BiDi and survives re-OCR: on a born-digital table page
    # re-OCR left the same lines reversed in pypdfium2 5.15 and lowered the page's word accuracy.
    if rl >= th["visual_lines"] and all_words >= th["min_heb_words"]:
        flag("visual_lines", True)
    elif vl >= th["warn_visual_lines"] and vis_lines:
        flag("visual_lines", False)

    # --- tokens with visual-order numbers and acronyms (content) or punctuation (punct)
    heb_toks = sum(1 for t in toks if _HEB_CHAR.search(t))
    per = {k: len(r.findall(clean)) for k, (r, _) in _VISUAL_RE.items()}
    content = sum(n for k, n in per.items() if _VISUAL_RE[k][1] == "content")
    punct = sum(per.values()) - content
    s.update(hebrew_tokens=heb_toks, visual_tokens=content, visual_token_share=round(content / max(1, heb_toks), 4),
             visual_punct=punct, visual_punct_share=round(punct / max(1, heb_toks), 4),
             visual_token_kinds={k: n for k, n in per.items() if n})
    if content and content / max(1, heb_toks) >= th["visual_tokens"] and heb_toks >= th["min_heb_words"]:
        flag("visual_tokens", True)
    elif content >= 2 and content / max(1, heb_toks) >= th["warn_visual_tokens"]:
        flag("visual_tokens", False)
    if punct >= 2 and punct / max(1, heb_toks) >= th["warn_visual_punct"]:
        flag("visual_punct", False)

    # --- a second extractor
    if alt_text is not None:
        ag = agreement(text, alt_text)
        s["agreement"] = round(ag, 4)
        if len(tokens(text)) >= th["min_tokens"] or len(tokens(alt_text)) >= th["min_tokens"]:
            if ag < th["agreement"]:
                flag("extractor_disagree", True)
            elif ag < th["warn_agreement"]:
                flag("extractor_disagree", False)

    return PageCheck("reocr" if reasons else "trust", reasons, warns, s)


# ------------------------------------------------------------------ PDFs
def extract_pdf(path, pdftotext: Optional[bool] = None, timeout: float = 300) -> tuple[list[str], Optional[list[str]]]:
    """Text of every page with pypdfium2, and with pdftotext (poppler) when it is installed.

    ``pdftotext=None`` uses it when found on PATH (and skips it if it fails); False never;
    True requires it. A page pypdfium2 cannot read gives "" (so it is OCR'd).
    """
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        main = []
        for i in range(len(doc)):
            try:
                page = doc[i]
                tp = page.get_textpage()
                main.append(tp.get_text_range())
                tp.close()
                page.close()
            except Exception:  # noqa: BLE001 - a damaged page: treat as no text
                main.append("")
    finally:
        doc.close()
    exe = shutil.which("pdftotext") if pdftotext is not False else None
    if pdftotext and not exe:
        raise FileNotFoundError("pdftotext not found")
    alt = None
    if exe:
        try:
            out = subprocess.run([exe, "-enc", "UTF-8", str(path), "-"], capture_output=True, text=True,
                                 timeout=timeout, check=pdftotext is True).stdout
        except (subprocess.SubprocessError, OSError):
            if pdftotext:
                raise
            out = ""
        pages = out.split("\f")
        if len(pages) == len(main) + 1 and not pages[-1].strip():
            pages = pages[:-1]
        alt = pages if len(pages) == len(main) else None
    return main, alt


def check_pdf(path, pdftotext: Optional[bool] = None, thresholds: Optional[dict] = None) -> list[PageCheck]:
    """One PageCheck per page of a PDF (pypdfium2 text, checked against pdftotext when available)."""
    main, alt = extract_pdf(path, pdftotext)
    out = []
    for i, text in enumerate(main):
        r = check_page(text, alt[i] if alt else None, thresholds)
        r.page = i
        out.append(r)
    return out


def _main(argv=None):  # python -m ocrmypdf_hebrew.textlayer FILE.pdf
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Check the Hebrew text layer of each page of a PDF")
    ap.add_argument("pdf", nargs="+")
    ap.add_argument("--json", action="store_true", help="one JSON object per page")
    ap.add_argument("--pages", action="store_true",
                    help="print only the pages that fail, as an OCRmyPDF --pages list (1-based)")
    ap.add_argument("--no-pdftotext", action="store_true")
    a = ap.parse_args(argv)
    for p in a.pdf:
        res = check_pdf(p, pdftotext=False if a.no_pdftotext else None)
        if a.pages:
            print(",".join(str(r.page + 1) for r in res if r.verdict == "reocr"))
            continue
        for r in res:
            if a.json:
                print(json.dumps({"pdf": p, **r.as_dict()}, ensure_ascii=False))
            else:
                print(f"{p} page {r.page + 1}: {r.verdict:5s} {','.join(r.reasons) or '-'}"
                      f"{'  (warn: ' + ','.join(r.warnings) + ')' if r.warnings else ''}")


if __name__ == "__main__":
    _main()
