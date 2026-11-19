"""Minimal hOCR writer for the same line/word structure (debugging, legacy renderers)."""
from __future__ import annotations

from html import escape

from . import __version__
from .layout import word_language

_HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN"
    "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="he" lang="he">
<head>
 <title></title>
 <meta http-equiv="Content-Type" content="text/html;charset=utf-8"/>
 <meta name="ocr-system" content="ocrmypdf-hebrew {ver}"/>
 <meta name="ocr-capabilities" content="ocr_page ocr_carea ocr_par ocr_line ocrx_word"/>
</head>
<body>
"""


def _bbox(b):
    return "bbox {} {} {} {}".format(*(int(round(v)) for v in b))


def to_hocr(lines: list[dict], width: int, height: int, page_number: int) -> str:
    out = [_HEAD.format(ver=__version__),
           f" <div class='ocr_page' id='page_{page_number + 1}' "
           f"title='bbox 0 0 {width} {height}; ppageno {page_number}'>\n"]
    for li, ln in enumerate(lines, 1):
        out.append(f"  <div class='ocr_carea' id='block_{li}' title='{_bbox(ln['bbox'])}'>"
                   f"<p class='ocr_par' id='par_{li}' dir='{ln['direction']}' title='{_bbox(ln['bbox'])}'>"
                   f"<span class='ocr_line' id='line_{li}' title='{_bbox(ln['bbox'])}'>")
        for wi, w in enumerate(ln["words"], 1):
            out.append(f"<span class='ocrx_word' id='word_{li}_{wi}' title='{_bbox(w['bbox'])}' "
                       f"lang='{word_language(w['text'])}' dir='{w['direction']}'>{escape(w['text'])}</span> ")
        out.append("</span></p></div>\n")
    out.append(" </div>\n</body>\n</html>\n")
    return "".join(out)
