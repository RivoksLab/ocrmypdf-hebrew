"""End to end: step 1's 20 synthetic pages through the CLI and the plugin (opt-in, about 3 minutes).

    OCRMYPDF_HEBREW_E2E=1 python -I -m pytest tests/test_tessorder_e2e.py

Runs ``scripts/eval_tess_order.py`` into a temporary folder (or OCRMYPDF_HEBREW_E2E_WORK, which
reuses earlier outputs) and checks that it reproduces step 1's numbers
(``../tess-direction/results``). Needs ``../tess-direction`` (synthetic pages only), Tesseract
with heb+eng, and ``../heb_rivok-release/tessdata``.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
STEP1 = REPO.parent / "tess-direction"
pytestmark = pytest.mark.skipif(
    not os.environ.get("OCRMYPDF_HEBREW_E2E") or not (STEP1 / "pages" / "synth" / "refs.json").exists(),
    reason="opt-in (OCRMYPDF_HEBREW_E2E=1) and needs ../tess-direction")


def test_reproduces_step1_on_synthetic_pages(tmp_path):
    work = Path(os.environ.get("OCRMYPDF_HEBREW_E2E_WORK") or tmp_path)
    subprocess.run([sys.executable, "-I", str(REPO / "scripts" / "eval_tess_order.py"),
                    "--step1", str(STEP1), "--work", str(work), "--jobs", "3"], check=True)
    res = json.loads((work / "results.json").read_text())
    acc = json.loads((STEP1 / "results" / "accuracy.json").read_text())["synth"]
    ocr = json.loads((STEP1 / "results" / "ocrmypdf.json").read_text())

    assert res["rules"]["mismatches"] == 0 and res["rules"]["line_rule_checks"] > 2000
    for model in ("stock", "heb_rivok"):
        # Step 1 measured heb_rivok 1.0; the model in ../heb_rivok-release is 1.0.1 since 2026-11-07, so
        # only the stock model is held to step 1's exact numbers. heb_rivok is checked for consistency
        # and for the reorder's gain.
        exact = model == "stock"
        cli = res["cli"][model]
        for rule in ("tess", "page", "safe", "page_cells", "safe_cells"):      # CLI text = step 1's CLI numbers
            if exact:
                assert cli[rule]["cer"] == pytest.approx(acc[model][rule]["all"]["cer"], abs=0.01), (model, rule)
            if rule != "tess":
                assert cli[rule]["text_equals_rewritten_tsv"] == "20/20"
        assert cli["page"]["cer"] < cli["tess"]["cer"] - 5, model               # the reorder helps either model
        for rule in ("tess", "page"):                                          # sidecar = step 1's OCRmyPDF numbers
            r = res["plugin"][f"{model}.{rule}"]
            assert r["sidecar_equals_hocr_lines"] == "20/20"
            if exact:
                assert r["sidecar"]["cer"] == pytest.approx(ocr[f"{model}.{rule}.shipped"]["sidecar"]["all"]["cer"], abs=0.01)
        assert res["plugin"][f"{model}.page"]["sidecar"]["cer"] < res["plugin"][f"{model}.tess"]["sidecar"]["cer"] - 5, model
        mode, base = res["plugin"][f"{model}.page"], res["plugin"][f"{model}.tess"]
        assert mode["engine"] == "ocrmypdf-hebrew" and base["engine"] == "tesseract"
        assert mode["mupdf"]["cer"] < base["mupdf"]["cer"] - 5                  # MuPDF follows the content stream
