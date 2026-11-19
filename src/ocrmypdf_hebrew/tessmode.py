"""--hebrew-tess-order: OCRmyPDF's own Tesseract engine, with the word order of Hebrew lines fixed.

Tesseract runs exactly as OCRmyPDF runs it (any ``-l``, including custom models such as
heb_rivok). After each page, its hOCR is rewritten with ``tessorder.reorder_hocr`` before
OCRmyPDF renders the text layer, so the PDF's content stream carries the words of Hebrew lines in
reading order, and the page's sidecar text is rebuilt from the rewritten hOCR.

Pages the rule leaves alone (under 25% Hebrew letters, or no line to change) keep Tesseract's
text byte for byte. The hOCR of Hebrew pages also gets the plugin's gap workaround for OCRmyPDF
#1782 (``gaps.ensure_gaps``), as the paddleocr-hebrew engine does.
"""
from __future__ import annotations

import logging
from pathlib import Path

from ocrmypdf.builtin_plugins.tesseract_ocr import TesseractOcrEngine

from . import __version__
from .tessorder import OrderOptions, PageStats, reorder_hocr

log = logging.getLogger(__name__)


def order_options(options) -> OrderOptions:
    h = getattr(options, "hebrew", None)
    return OrderOptions(conservative=bool(getattr(h, "order_conservative", False)),
                        cells=bool(getattr(h, "order_cells", False)))


def fix_page(hocr_path: Path, text_path: Path, opts: OrderOptions) -> PageStats | None:
    """Rewrite one page's hOCR (and its text when a line changed) in place. Never raises: on any
    problem the page keeps Tesseract's output."""
    try:
        hocr = Path(hocr_path).read_text(encoding="utf-8")
        res = reorder_hocr(hocr, opts, gaps=True)
    except Exception as e:  # noqa: BLE001 - never fail the run because of the reorder
        log.warning("Hebrew word order: %s left as Tesseract wrote it (%s)", Path(hocr_path).name, e)
        return None
    if res.document is not hocr:
        Path(hocr_path).write_text(res.document, encoding="utf-8")
    if res.changed:
        Path(text_path).write_text(res.text, encoding="utf-8")
    page = res.pages[0] if res.pages else PageStats(False, 0, 0)
    log.debug("Hebrew word order: %s, %d of %d lines reordered, %d word boxes moved apart",
              "Hebrew page" if page.hebrew else "not a Hebrew page", page.changed, page.lines, page.boxes)
    return page


class HebrewOrderTesseract(TesseractOcrEngine):
    """Tesseract, then the Hebrew line-order fix on its hOCR (fpdf2/hOCR renderer path)."""

    @staticmethod
    def creator_tag(options) -> str:
        return f"{TesseractOcrEngine.creator_tag(options)} + ocrmypdf-hebrew {__version__} word order"

    def __str__(self) -> str:
        return f"{TesseractOcrEngine.__str__(self)} + Hebrew word order (ocrmypdf-hebrew)"

    @staticmethod
    def generate_hocr(input_file, output_hocr, output_text, options) -> None:
        TesseractOcrEngine.generate_hocr(input_file, output_hocr, output_text, options)
        fix_page(Path(output_hocr), Path(output_text), order_options(options))
