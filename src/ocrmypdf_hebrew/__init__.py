"""OCRmyPDF plugin: Hebrew OCR with the paddleocr-hebrew models.

Installed, it is auto-loaded by OCRmyPDF (entry point group ``ocrmypdf``) and
takes over from Tesseract only when the job asks for Hebrew:

    ocrmypdf -l heb scan.pdf out.pdf            # this plugin
    ocrmypdf -l heb+eng scan.pdf out.pdf        # this plugin (reads embedded English too)
    ocrmypdf -l eng scan.pdf out.pdf            # Tesseract, untouched
    ocrmypdf --ocr-engine tesseract -l heb ...  # force Tesseract

Options: --hebrew-pipeline word|line, --hebrew-rec-mode cascade|nrtr|ctc,
--hebrew-models DIR (offline model folder; default: download once from the
Hugging Face Hub repo Rivok/paddleocr-hebrew), --hebrew-no-rejoin (keep long numbers that the
word detector cut in two as two words; see ``ocrmypdf_hebrew.splits``).

Born-digital PDFs with broken Hebrew text (visual order, broken font encodings):

    ocrmypdf -l heb+eng --skip-text --hebrew-reocr-broken in.pdf out.pdf

checks the text layer of every page (``ocrmypdf_hebrew.textlayer``) and re-OCRs only the
pages that fail, like --force-ocr limited to those pages; good pages are left as they are.

Tesseract with the word order of Hebrew lines fixed (any -l, e.g. heb+eng or heb_rivok):

    ocrmypdf --hebrew-tess-order -l heb+eng scan.pdf out.pdf --sidecar out.txt

runs OCRmyPDF's own Tesseract engine and rewrites each page's hOCR (``ocrmypdf_hebrew.tessmode``):
Hebrew lines with English or numbers that Tesseract put in left-to-right order are put back in
reading order, on pages whose letters are at least 25% Hebrew. Options:
--hebrew-order-conservative, --hebrew-order-cells. The same rule as a command-line filter for
Tesseract's TSV/hOCR: ``hebrew-tess-order`` (``ocrmypdf_hebrew.tessorder``).
"""
from __future__ import annotations

__version__ = "0.1.2"

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Optional

from pydantic import BaseModel

from ocrmypdf import hookimpl
from ocrmypdf.pluginspec import OcrEngine, OrientationConfidence

if TYPE_CHECKING:
    from ocrmypdf._options import OcrOptions

log = logging.getLogger(__name__)

HF_REPO = "Rivok/paddleocr-hebrew"
HF_PATTERNS = ["config.json", "charset_v2f.txt", "word-det/*", "line-det/*", "server-svtrv2/*"]
LANGS = {"heb", "eng"}


class HebrewOptions(BaseModel):
    """Options for the Hebrew engine (CLI flags --hebrew-*)."""

    pipeline: Literal["word", "line"] = "word"
    rec_mode: Literal["cascade", "nrtr", "ctc"] = "cascade"
    models: Optional[str] = None
    threads: int = 1
    reocr_broken: bool = False
    tess_order: bool = False
    order_conservative: bool = False
    order_cells: bool = False
    no_rejoin: bool = False


# ------------------------------------------------------------------ hooks
@hookimpl
def register_options():
    return {"hebrew": HebrewOptions}


@hookimpl
def add_options(parser):
    g = parser.add_argument_group("Hebrew", "paddleocr-hebrew engine (used when -l includes heb)")
    g.add_argument("--hebrew-pipeline", dest="hebrew_pipeline", choices=["word", "line"],
                   help="word (default; best on clean pages) or line (degraded scans, dense layouts)")
    g.add_argument("--hebrew-rec-mode", dest="hebrew_rec_mode", choices=["cascade", "nrtr", "ctc"],
                   help="cascade (default: fast CTC, attention fallback on Latin/digits), "
                        "nrtr (attention on every word), ctc (fastest, drops English inside Hebrew)")
    g.add_argument("--hebrew-models", dest="hebrew_models", metavar="DIR",
                   help="local copy of the Rivok/paddleocr-hebrew model folder (no download)")
    g.add_argument("--hebrew-no-rejoin", dest="hebrew_no_rejoin", action="store_true", default=None,
                   help="word pipeline: do not re-read long numbers, amounts and e-mail addresses that the "
                        "word detector cut into two overlapping boxes, or numbers whose last digit the box "
                        "cut off (both on by default)")
    g.add_argument("--hebrew-threads", dest="hebrew_threads", type=int, metavar="N",
                   help="ONNX threads per worker (default 1; OCRmyPDF already runs pages in parallel)")
    g.add_argument("--hebrew-reocr-broken", dest="hebrew_reocr_broken", action="store_true", default=None,
                   help="check the text layer of pages that have text; rasterize and OCR the pages whose "
                        "Hebrew text is broken (visual order, broken font encoding), leave the rest. "
                        "Use with --skip-text. Re-OCR'd pages become images plus OCR text, as with --force-ocr")
    g.add_argument("--hebrew-tess-order", dest="hebrew_tess_order", action="store_true", default=None,
                   help="use OCRmyPDF's Tesseract engine (any -l, e.g. heb+eng or heb_rivok) instead of the "
                        "paddleocr-hebrew models, and fix the word order of Hebrew lines with English or "
                        "numbers that Tesseract reads left to right; pages under 25%% Hebrew letters are left "
                        "as they are. Fixes the sidecar and the PDF's content order (MuPDF), not the text "
                        "pdftotext or pdfium rebuild from glyph positions")
    g.add_argument("--hebrew-order-conservative", dest="hebrew_order_conservative", action="store_true",
                   default=None,
                   help="with --hebrew-tess-order: in paragraphs of 2+ lines, reorder only lines with at least "
                        "as many Hebrew letters as Latin ones (for documents with English passages)")
    g.add_argument("--hebrew-order-cells", dest="hebrew_order_cells", action="store_true", default=None,
                   help="with --hebrew-tess-order: cut lines at column gaps and take the cells right to left "
                        "(RTL tables; also reverses the cells of Latin-only lines; not validated on real "
                        "documents)")


def _tess_order(options) -> bool:
    """--hebrew-tess-order, with an engine choice that allows Tesseract."""
    return (options is not None and bool(getattr(getattr(options, "hebrew", None), "tess_order", False))
            and getattr(options, "ocr_engine", "auto") in ("auto", "tesseract"))


def _wants_hebrew(options) -> bool:
    if options is None or _tess_order(options):
        return False
    if getattr(options, "ocr_engine", "auto") != "auto":
        return False
    return "heb" in (getattr(options, "languages", None) or [])


@hookimpl
def check_options(options):
    """Runs once in the main process: fetch models before workers start."""
    hopts = getattr(options, "hebrew", None)
    if hopts is not None:
        if hopts.tess_order and not _tess_order(options):
            log.warning("--hebrew-tess-order needs Tesseract (--ocr-engine auto or tesseract); ignored")
        if (hopts.order_conservative or hopts.order_cells) and not hopts.tess_order:
            log.warning("--hebrew-order-conservative/--hebrew-order-cells only apply with --hebrew-tess-order")
        if _tess_order(options) and getattr(options, "pdf_renderer", "auto") == "sandwich":
            log.warning("--hebrew-tess-order works on hOCR: with --pdf-renderer sandwich Tesseract writes the "
                        "text layer and the sidecar itself, so the word order is not fixed")
    if _wants_hebrew(options):
        models_dir(options.hebrew.models, allow_download=True)


@hookimpl
def validate(pdfinfo, options):
    """Main process, after OCRmyPDF read the PDF: choose the pages to OCR (--hebrew-reocr-broken).

    OCRmyPDF's mode is per run, so pages with broken text are OCR'd in force mode (rasterized),
    and so are the pages without text in the same run; pages with good text are skipped via
    ``options.pages``. The hook is documented as allowed to modify options.
    """
    hopts = getattr(options, "hebrew", None)
    if hopts is None or not hopts.reocr_broken:
        return
    from ocrmypdf._options import ProcessingMode

    if options.is_force_mode or options.mode == ProcessingMode.redo:
        log.warning("--hebrew-reocr-broken does nothing with --force-ocr or --redo-ocr (every page is OCR'd)")
        return
    from .textlayer import check_pdf

    try:
        checks = check_pdf(pdfinfo.filename)
    except Exception as e:  # noqa: BLE001 - never fail the run because of the check
        log.warning("Hebrew text-layer check failed (%s); pages with text are left as they are", e)
        checks = []
    wanted = options.pages if isinstance(options.pages, set) and options.pages else None
    broken, no_text = [], []
    for i, info in enumerate(pdfinfo.pages):
        if info is None or (wanted is not None and i not in wanted):
            continue
        if not info.has_text:
            if info.images:                       # what --skip-text would OCR as well
                no_text.append(i)
        elif i < len(checks) and checks[i].verdict == "reocr":
            broken.append(i)
            log.info("page %d: Hebrew text layer fails the check (%s); it will be rasterized and OCR'd",
                     i + 1, ", ".join(checks[i].reasons))
    log.info("Hebrew text-layer check: %d of %d pages re-OCR'd, %d pages without text OCR'd",
             len(broken), len(pdfinfo.pages), len(no_text))
    if broken:
        options.mode = ProcessingMode.force
        options.pages = set(broken) | set(no_text)
    elif options.mode == ProcessingMode.default:
        options.mode = ProcessingMode.skip      # nothing broken: behave like --skip-text


@hookimpl
def get_ocr_engine(options):
    if _tess_order(options):
        from .tessmode import HebrewOrderTesseract

        return HebrewOrderTesseract()
    return HebrewEngine() if _wants_hebrew(options) else None


# ------------------------------------------------------------------ models
def models_dir(override: Optional[str], allow_download: bool = False) -> str:
    if override:
        p = Path(override).expanduser()
        if not (p / "charset_v2f.txt").is_file():
            raise FileNotFoundError(f"--hebrew-models {p}: charset_v2f.txt not found")
        return str(p)
    from huggingface_hub import snapshot_download
    try:
        cached = snapshot_download(repo_id=HF_REPO, allow_patterns=HF_PATTERNS, local_files_only=True)
        # The cache can hold a partial snapshot of the latest revision (for example only the
        # README, fetched by another tool); local_files_only does not check for our files.
        if _models_complete(cached):
            return cached
        err: Exception = FileNotFoundError(f"incomplete model cache: {cached}")
    except Exception as e:
        err = e
    if not allow_download:
        raise err
    log.info("Downloading Hebrew OCR models from huggingface.co/%s (one time)", HF_REPO)
    return snapshot_download(repo_id=HF_REPO, allow_patterns=HF_PATTERNS)


def _models_complete(d: str) -> bool:
    """True if a model folder has the charset and a non-empty folder for each model we use."""
    p = Path(d)
    return (p / "charset_v2f.txt").is_file() and all(
        (p / sub).is_dir() and any((p / sub).iterdir())
        for sub in (pat.split("/")[0] for pat in HF_PATTERNS if pat.endswith("/*")))


@lru_cache(maxsize=2)
def _reader(mdir: str, pipeline: str, threads: int):
    """One HebrewOCR per worker process (cached across pages)."""
    from unittest import mock

    import onnxruntime as ort
    from paddleocr_hebrew import HebrewOCR

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.inter_op_num_threads = 1
    base = ort.InferenceSession

    class _Session(base):  # inject thread limits; HebrewOCR has no sess_options parameter yet
        def __init__(self, path, sess_options=None, providers=None, **kw):
            super().__init__(path, sess_options or so, providers=providers, **kw)

    with mock.patch.object(ort, "InferenceSession", _Session):
        factory = HebrewOCR.line if pipeline == "line" else HebrewOCR.word
        return factory(mdir, providers=["CPUExecutionProvider"])


def _recognize(input_file: Path, options) -> tuple[list[dict], int, int, float]:
    import cv2
    from PIL import Image

    from .layout import build_lines

    opts = options.hebrew
    with Image.open(input_file) as im:
        width, height = im.size
        dpi = im.info.get("dpi", (300, 300))
        dpi = float(dpi[0] if isinstance(dpi, tuple) else dpi)
    img = cv2.imread(str(input_file), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"could not read page image {input_file}")
    ocr = _reader(models_dir(opts.models), opts.pipeline, max(1, opts.threads))
    res = ocr.read_array(img, rec_mode=opts.rec_mode)
    words = res["words"]
    if opts.pipeline == "word" and not opts.no_rejoin:
        from .splits import recognizer_reread, repair_tokens

        words, n = repair_tokens(words, recognizer_reread(img, ocr, opts.rec_mode))
        if n["merged"] or n["edge"]:
            log.debug("%s: rejoined %d split token(s), re-read %d edge-cut number(s)",
                      input_file.name, n["merged"], n["edge"])
    return build_lines(words), width, height, dpi


# ------------------------------------------------------------------ engine
class HebrewEngine(OcrEngine):
    @staticmethod
    def version() -> str:
        try:
            from importlib.metadata import version
            return f"{__version__} (paddleocr-hebrew {version('paddleocr-hebrew')})"
        except Exception:
            return __version__

    @staticmethod
    def creator_tag(options) -> str:
        return f"ocrmypdf-hebrew {HebrewEngine.version()}"

    def __str__(self) -> str:
        return f"ocrmypdf-hebrew {HebrewEngine.version()}"

    @staticmethod
    def languages(options) -> set[str]:
        return set(LANGS)

    @staticmethod
    def get_orientation(input_file: Path, options) -> OrientationConfidence:
        # TODO(M3): delegate to Tesseract OSD when installed
        return OrientationConfidence(angle=0, confidence=0.0)

    @staticmethod
    def get_deskew(input_file: Path, options) -> float:
        return 0.0

    @staticmethod
    def supports_generate_ocr() -> bool:
        return True

    @staticmethod
    def generate_ocr(input_file: Path, options, page_number: int = 0):
        from .layout import lines_text, to_ocr_tree

        lines, w, h, dpi = _recognize(input_file, options)
        return to_ocr_tree(lines, w, h, dpi, page_number), lines_text(lines)

    @staticmethod
    def generate_hocr(input_file: Path, output_hocr: Path, output_text: Path, options) -> None:
        from .hocr import to_hocr
        from .layout import lines_text

        lines, w, h, _ = _recognize(input_file, options)
        Path(output_hocr).write_text(to_hocr(lines, w, h, 0), encoding="utf-8")
        Path(output_text).write_text(lines_text(lines), encoding="utf-8")

    @staticmethod
    def generate_pdf(input_file: Path, output_pdf: Path, output_text: Path, options) -> None:
        raise NotImplementedError(
            "ocrmypdf-hebrew does not render text-only PDFs itself; "
            "use the default renderer (--pdf-renderer auto or fpdf2), not sandwich."
        )
