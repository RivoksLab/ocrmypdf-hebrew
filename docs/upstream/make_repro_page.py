#!/usr/bin/env python3
"""Make a one-page Hebrew test PDF (300 dpi image, no text layer) for the upstream
OCRmyPDF issues in this folder.

    python make_repro_page.py repro.pdf
    ocrmypdf --ocr-engine tesseract -l heb --sidecar repro.txt repro.pdf repro_ocr.pdf
    pdftotext -enc UTF-8 repro_ocr.pdf -        # compare with repro.txt / the lines below

Needs Pillow, python-bidi and a font with Hebrew + Latin (DejaVu Sans by default).
"""
import sys

from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFont

LINES = [
    "המחיר עלה ב-3.5 אחוז בשנת 2024.",
    "נפגשנו עם ה-CEO ביום שלישי, בבוקר.",
    'עו"ד כהן, ת.ד 123, טלפון: 03-1234567',
    "שלום עולם, זו שורה בעברית בלבד.",
]
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def main(out):
    w, h = 2480, 1200                       # A4 width at 300 dpi
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(FONT, 64, layout_engine=ImageFont.Layout.BASIC)  # no BiDi of its own
    y = 150
    for line in LINES:
        vis = get_display(line, base_dir="R")   # PIL draws left to right: give it visual order
        tw = d.textlength(vis, font=font)
        d.text((w - 200 - tw, y), vis, font=font, fill=0)
        y += 160
    img.save(out, "PDF", resolution=300)


if __name__ == "__main__":
    main(sys.argv[1])
