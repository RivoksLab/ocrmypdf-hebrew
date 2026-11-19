#!/usr/bin/env python3
"""End-to-end check of the Tesseract word-order fix on step 1's synthetic pages.

Step 1 (``../tess-direction/``, read/import only) measured the rule on 20 synthetic pages with
exact logical references. This script runs the shipped code paths on the same pages and scores
them with step 1's own functions, so the numbers are comparable:

- **rules:** ``tessorder.line_order`` against step 1's ``common.reorder`` on every line of step 1's
  cached TSVs (synth + examples, both models; rules page, safe, page_cells, safe_cells).
- **CLI:** ``tesseract page.png - --psm 3 tsv`` (fresh), piped through the installed
  ``hebrew-tess-order`` console script (text, and ``--emit tsv`` for the word boxes); rows scored
  like step 1's ``accuracy.py`` (CER over 187 rows). The text output is checked to equal the
  rewritten TSV's lines.
- **plugin:** the synthetic pages as one image PDF (img2pdf), ``ocrmypdf --ocr-engine tesseract``
  (baseline) and ``ocrmypdf --hebrew-tess-order`` (+ conservative / cells); the sidecar text is
  scored with the line boxes of the kept hOCR, and the PDF text with pdftotext, pypdfium2 and
  MuPDF (step 1's ``ocrmypdf_path.py`` extraction and scoring).

    python -I scripts/eval_tess_order.py [--step1 ../tess-direction] [--work work/tess_order] [--jobs 3]

Writes <work>/results.json. heb_rivok runs need ``../heb_rivok-release/tessdata``; OCRmyPDF gets
it through a TESSDATA_PREFIX folder of symlinks (the model + the system ``configs/``).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True     # step 1's folder is read/import only: leave no __pycache__ there
REPO = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent
MARKS = dict.fromkeys(map(ord, "\u200e\u200f\u061c\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"))
CLI_RULES = {"page": [], "safe": ["--conservative"], "page_cells": ["--cells"],
             "safe_cells": ["--conservative", "--cells"]}
PLUGIN_RULES = {"tess": None, "page": [], "safe": ["--hebrew-order-conservative"],
                "page_cells": ["--hebrew-order-cells"]}
EXTRACTORS = ["sidecar", "pdftotext", "pdfium", "mupdf"]


def step1_modules(step1: Path):
    sys.path.insert(0, str(step1))
    import accuracy  # noqa: F401  (read/import only)
    import common
    import ocrmypdf_path
    return common, accuracy, ocrmypdf_path


def env1(**kw):
    return dict(os.environ, OMP_THREAD_LIMIT="1", PATH=f"{BIN}:{os.environ.get('PATH', '')}", **kw)


# ------------------------------------------------------------------ 1. rules vs step 1
def check_rules(step1: Path, common) -> dict:
    from ocrmypdf_hebrew.tessorder import OrderOptions, line_order, page_is_hebrew
    opts = {"page": OrderOptions(), "safe": OrderOptions(conservative=True),
            "page_cells": OrderOptions(cells=True), "safe_cells": OrderOptions(conservative=True, cells=True)}
    n = bad = 0
    for tsv in sorted((step1 / "cache").glob("*/*/*.tsv")):
        lines = common.parse_tsv(tsv.read_text(encoding="utf-8"))
        heb = page_is_hebrew(w["text"] for ln in lines for w in ln["words"])
        for ln, ctx in zip(lines, common.line_contexts(lines)):
            ws = ln["words"]
            for rule, o in opts.items():
                ref = [id(w) for w in common.reorder(ws, rule, ctx)]
                got = [id(ws[i]) for i in line_order(ws, page_hebrew=heb, par_lines=ln["par_lines"], opts=o)]
                n += 1
                bad += ref != got
    return {"line_rule_checks": n, "mismatches": bad}


# ------------------------------------------------------------------ 2. CLI
def tesseract_tsv(img: Path, model: str, common) -> str:
    tessdir, lang = common.MODELS[model]
    # -c tessedit_create_tsv=1, not the `tsv` config name: a --tessdata-dir holding only heb_rivok
    # has no configs/ folder, and Tesseract then prints plain text instead
    cmd = ["nice", "-n", "10", "tesseract", str(img), "-", "--psm", "3", "-l", lang, "-c", "tessedit_create_tsv=1"]
    if tessdir:
        cmd[4:4] = ["--tessdata-dir", str(tessdir)]
    return subprocess.run(cmd, capture_output=True, text=True, env=env1(), check=True).stdout


def cli(tsv: Path, flags: list[str], emit: str = "text") -> str:
    cmd = ["nice", "-n", "10", str(BIN / "hebrew-tess-order"), str(tsv), *flags]
    if emit != "text":
        cmd += ["--emit", emit]
    return subprocess.run(cmd, capture_output=True, text=True, env=env1(), check=True).stdout


def score_rows(refs, hyps_per_page, common) -> dict:
    e = c = rows = exact = 0
    for page, hyps in zip(refs, hyps_per_page):
        for row, hyp in zip(page["rows"], hyps):
            g, h = common.norm(row["ref"]), common.norm(hyp)
            d = common.lev(g, h)
            e, c, rows, exact = e + d, c + max(1, len(g)), rows + 1, exact + (d == 0)
    return {"cer": round(100 * e / c, 2), "rows": rows, "exact": exact}


def run_cli(step1: Path, work: Path, jobs: int, common, accuracy) -> dict:
    pages = step1 / "pages" / "synth"
    refs = json.loads((pages / "refs.json").read_text(encoding="utf-8"))
    out = {}
    for model in common.MODELS:
        d = work / "cli" / model
        d.mkdir(parents=True, exist_ok=True)

        def tsv_for(p):
            f = d / f"{p['id']}.tsv"
            if not f.exists():
                f.write_text(tesseract_tsv(pages / f"{p['id']}.png", model, common), encoding="utf-8")
            return f
        with ThreadPoolExecutor(jobs) as ex:
            tsvs = list(ex.map(tsv_for, refs))
        same = sum(f.read_text(encoding="utf-8") == (step1 / "cache" / "synth" / model / f.name).read_text(encoding="utf-8")
                   for f in tsvs if (step1 / "cache" / "synth" / model / f.name).exists())
        res = {"tsv_identical_to_step1_cache": f"{same}/{len(tsvs)}"}
        hyps = [accuracy.assign_rows(p, common.parse_tsv(f.read_text(encoding="utf-8")), "tess") for p, f in zip(refs, tsvs)]
        res["tess"] = score_rows(refs, hyps, common)
        for rule, flags in CLI_RULES.items():
            jobs_ = [(f, flags) for f in tsvs]
            with ThreadPoolExecutor(jobs) as ex:
                texts = list(ex.map(lambda t: cli(*t), jobs_))
                docs = list(ex.map(lambda t: cli(*t, emit="tsv"), jobs_))
            consistent = 0
            hyps = []
            for p, text, doc in zip(refs, texts, docs):
                lines = common.parse_tsv(doc)
                consistent += [" ".join(w["text"] for w in ln["words"]) for ln in lines] == \
                    [ln for ln in text.translate(MARKS).split("\n") if ln.strip()]
                hyps.append(accuracy.assign_rows(p, lines, "tess"))
            res[rule] = {**score_rows(refs, hyps, common), "text_equals_rewritten_tsv": f"{consistent}/{len(refs)}"}
        out[model] = res
    return out


# ------------------------------------------------------------------ 3. plugin
def tessdata_prefix(work: Path, model: str, common, op) -> str | None:
    tessdir = common.MODELS[model][0]
    if not tessdir:
        return None
    td = work / f"tessdata_{model}"            # TESSDATA_PREFIX must also hold Tesseract's configs/
    td.mkdir(parents=True, exist_ok=True)
    for f in Path(tessdir).glob("*.traineddata"):
        if not (td / f.name).exists():
            (td / f.name).symlink_to(f)
    if not (td / "configs").exists():
        (td / "configs").symlink_to(op.SYSTEM_TESSDATA / "configs")
    return str(td)


def run_ocrmypdf(work: Path, src: Path, model: str, rule: str, jobs: int, common, op) -> Path:
    d = work / "plugin" / f"{model}.{rule}"
    if (d / "out.pdf").exists():
        return d
    shutil.rmtree(d, ignore_errors=True)
    (d / "tmp").mkdir(parents=True)
    flags = ["--ocr-engine", "tesseract"] if PLUGIN_RULES[rule] is None else ["--hebrew-tess-order", *PLUGIN_RULES[rule]]
    env = env1(TMPDIR=str(d / "tmp"))
    if (td := tessdata_prefix(work, model, common, op)):
        env["TESSDATA_PREFIX"] = td
    cmd = ["nice", "-n", "10", str(BIN / "ocrmypdf"), *flags, "-l", common.MODELS[model][1], "--output-type", "pdf",
           "--optimize", "0", "-j", str(jobs), "-k", "--sidecar", str(d / "sidecar.txt"), str(src), str(d / "out.pdf")]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    (d / "log.txt").write_text(r.stdout + r.stderr)
    if r.returncode:
        sys.exit(f"ocrmypdf failed for {d.name}: see {d / 'log.txt'}")
    (kept,) = (d / "tmp").glob("ocrmypdf.io.*")
    (d / "hocr").mkdir()
    for h in kept.glob("*_ocr_hocr.hocr"):
        shutil.copy(h, d / "hocr" / h.name)
    shutil.rmtree(d / "tmp")
    return d


def sidecar_lines(d: Path, npages: int) -> tuple[list, int]:
    """Sidecar text lines with the boxes of the kept hOCR's lines (same order); the count of pages
    whose sidecar lines equal the hOCR lines' words (bidi marks and spacing aside)."""
    from xml.etree import ElementTree as ET
    X = "{http://www.w3.org/1999/xhtml}"
    side = (d / "sidecar.txt").read_text(encoding="utf-8").split("\f")
    pages, agree = [], 0
    for i in range(npages):
        root = ET.parse(d / "hocr" / f"{i + 1:06d}_ocr_hocr.hocr").getroot()
        hl = []
        for line in root.iter(X + "span"):
            if line.get("class") not in ("ocr_line", "ocr_header", "ocr_footer", "ocr_caption", "ocr_textfloat"):
                continue
            ws = [("".join(w.itertext()).translate(MARKS).strip(), [int(v) for v in w.get("title").split(";")[0].split()[1:5]])
                  for w in line if w.get("class") == "ocrx_word"]
            ws = [(t, b) for t, b in ws if t]
            if ws:
                hl.append((" ".join(t for t, _ in ws), [min(b[0] for _, b in ws), min(b[1] for _, b in ws),
                                                      max(b[2] for _, b in ws), max(b[3] for _, b in ws)]))
        sl = [" ".join(t.translate(MARKS).split()) for t in side[i].split("\n") if t.translate(MARKS).strip()]
        agree += sl == [t for t, _ in hl]
        pages.append([{"text": t, "box": b} for t, (_, b) in zip(sl, hl)])
    return pages, agree


def run_plugin(step1: Path, work: Path, jobs: int, common, op) -> dict:
    pages = step1 / "pages" / "synth"
    refs = json.loads((pages / "refs.json").read_text(encoding="utf-8"))
    src = work / "synth.pdf"
    if not src.exists():
        import img2pdf
        src.write_bytes(img2pdf.convert([str(pages / f"{p['id']}.png") for p in refs]))
    out = {}
    for model in common.MODELS:
        for rule in PLUGIN_RULES:
            d = run_ocrmypdf(work, src, model, rule, jobs, common, op)
            ext = {}
            ext["sidecar"], agree = sidecar_lines(d, len(refs))
            ext["pdftotext"], _ = op.lines_pdftotext(d / "out.pdf", len(refs))
            ext["pdfium"] = op.lines_pdfium(d / "out.pdf")
            ext["mupdf"], _ = op.lines_mupdf(d / "out.pdf")
            res = {"sidecar_equals_hocr_lines": f"{agree}/{len(refs)}",
                   "engine": "ocrmypdf-hebrew" if "word order" in subprocess.run(
                       ["pdfinfo", str(d / "out.pdf")], capture_output=True, text=True).stdout else "tesseract"}
            for ex in EXTRACTORS:
                hyps = [op.rows_from_lines(p, lines) for p, lines in zip(refs, ext[ex])]
                s = score_rows(refs, hyps, common)
                s["glued"] = sum(op.signatures(common.norm(r["ref"]), common.norm(h))[0]
                                 for p, hs in zip(refs, hyps) for r, h in zip(p["rows"], hs))
                res[ex] = s
            out[f"{model}.{rule}"] = res
            print(f"  {model}.{rule}: " + "  ".join(f"{ex} {res[ex]['cer']:.2f}%" for ex in EXTRACTORS), flush=True)
    return out


def gap_counts(work: Path, common) -> dict:
    """Word boxes the #1782 gap workaround moves, on Tesseract's own hOCR (baseline runs)."""
    from ocrmypdf_hebrew.tessorder import reorder_hocr
    out = {}
    for model in common.MODELS:
        words = moved = 0
        for h in sorted((work / "plugin" / f"{model}.tess" / "hocr").glob("*.hocr")):
            text = h.read_text(encoding="utf-8")
            words += text.count("ocrx_word")
            moved += sum(p.boxes for p in reorder_hocr(text, gaps=True).pages)
        out[model] = {"words": words, "boxes_moved": moved}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--step1", type=Path, default=REPO.parent / "tess-direction")
    ap.add_argument("--work", type=Path, default=REPO / "work" / "tess_order")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--skip", nargs="*", default=[], choices=["rules", "cli", "plugin"])
    a = ap.parse_args()
    a.work.mkdir(parents=True, exist_ok=True)
    common, accuracy, op = step1_modules(a.step1)
    s1_acc = json.loads((a.step1 / "results" / "accuracy.json").read_text())["synth"]
    s1_ocr = json.loads((a.step1 / "results" / "ocrmypdf.json").read_text())
    res = {}
    if "rules" not in a.skip:
        res["rules"] = check_rules(a.step1, common)
        print("rules vs step 1:", res["rules"], flush=True)
    if "cli" not in a.skip:
        res["cli"] = run_cli(a.step1, a.work, a.jobs, common, accuracy)
        print("CLI (CER over 187 rows; step 1 accuracy.py in brackets)")
        for model, r in res["cli"].items():
            print(f"  {model}: TSV identical to step 1's cache {r['tsv_identical_to_step1_cache']}")
            for rule in ["tess", *CLI_RULES]:
                print(f"    {rule:11s} {r[rule]['cer']:6.2f}%  [{s1_acc[model][rule]['all']['cer']:6.2f}%]"
                      + (f"  text == rewritten TSV {r[rule]['text_equals_rewritten_tsv']}" if rule != "tess" else ""))
    if "plugin" not in a.skip:
        print("plugin runs:", flush=True)
        res["plugin"] = run_plugin(a.step1, a.work, a.jobs, common, op)
        res["gaps"] = gap_counts(a.work, common)
        print("OCRmyPDF (CER over 187 rows; step 1 ocrmypdf_path.py, shipped renderer, in brackets)")
        for name, r in res["plugin"].items():
            model, rule = name.split(".")
            s1 = s1_ocr.get(f"{model}.{rule}.shipped")
            print(f"  {name:20s} engine {r['engine']:15s} sidecar==hOCR {r['sidecar_equals_hocr_lines']}  " + "  ".join(
                f"{ex} {r[ex]['cer']:6.2f}%" + (f" [{s1[ex]['all']['cer']:6.2f}]" if s1 else "") + f" glued {r[ex]['glued']}"
                for ex in EXTRACTORS))
        print("gap workaround:", res["gaps"])
    (a.work / "results.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
