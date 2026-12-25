# Changelog

## 0.1.3 (not released yet)

- Needs paddleocr-hebrew below version 2. Version 2 will have a different interface, which this plugin
  doesn't use yet. Nothing else changed.

## 0.1.2 (2026-12-09)

- NOTICE credits the bundled word list: `data/hebrew_words.txt.gz` is derived from
  tesseract-ocr/langdata_lstm `heb/heb.wordlist` (Apache License 2.0).
- NOTICE is shipped in the package (license-files), with a credit line and how to cite.

## 0.1.1 (2026-11-19)

- Fixed: with no `--hebrew-models`, a Hugging Face cache holding only part of the model repo's
  latest revision (for example just the README, fetched by another tool) made every page fail
  with "det.onnx ... File doesn't exist". The plugin now checks the cached folder and downloads
  the models when files are missing. Fresh installs were not affected.

## 0.1.0 (2026-11-19)

First release.

- **The paddleocr-hebrew engine.** With `-l heb` (or `heb+eng`), OCRmyPDF reads pages with the
  paddleocr-hebrew models in place of Tesseract. Options: `--hebrew-pipeline word|line`,
  `--hebrew-rec-mode cascade|nrtr|ctc`, `--hebrew-models DIR` and `--hebrew-no-rejoin`.
  Long numbers that the detector cut in two are joined and read again.
- **`--hebrew-tess-order`.** OCRmyPDF's own Tesseract runs, with any `-l`, and the word order of
  Hebrew lines that contain English or numbers is corrected. On 20 synthetic pages the sidecar
  error rate goes from 17.8% to 7.9% with stock `heb+eng`, and from 10.8% to 2.7% with heb_rivok.
  Variants: `--hebrew-order-cells` and `--hebrew-order-conservative`.
- **`hebrew-tess-order`**, the same fix as a command-line filter for Tesseract's TSV or hOCR.
- **`--hebrew-reocr-broken`** with `--skip-text`: re-OCRs only the pages of a born-digital PDF
  whose Hebrew text layer is broken.

Needs OCRmyPDF 17.14.0 or later, which fixed three bugs in how right-to-left text is written into
the PDF (#1781, #1782, #1783), and paddleocr-hebrew 0.1.2 or later.
