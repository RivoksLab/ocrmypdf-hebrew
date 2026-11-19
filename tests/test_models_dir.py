"""models_dir: a partial Hugging Face snapshot in the cache must not be returned."""
import sys
import types

import pytest

import ocrmypdf_hebrew
from ocrmypdf_hebrew import models_dir


def _fake_hub(monkeypatch, cached, downloaded):
    calls = []

    def snapshot_download(repo_id, allow_patterns, local_files_only=False):
        calls.append(local_files_only)
        return str(cached if local_files_only else downloaded)

    monkeypatch.setitem(sys.modules, "huggingface_hub", types.SimpleNamespace(snapshot_download=snapshot_download))
    return calls


def _full(d):
    d.mkdir(parents=True)
    (d / "charset_v2f.txt").write_text("x")
    for sub in ("word-det", "line-det", "server-svtrv2"):
        (d / sub).mkdir(parents=True)
        (d / sub / "m.onnx").write_text("x")
    return d


def test_complete_cache_is_used(tmp_path, monkeypatch):
    full = _full(tmp_path / "full")
    calls = _fake_hub(monkeypatch, full, tmp_path / "never")
    assert models_dir(None) == str(full) and calls == [True]


def test_partial_cache_downloads(tmp_path, monkeypatch):
    partial = tmp_path / "partial"
    partial.mkdir()
    (partial / "README.md").write_text("card only")
    full = _full(tmp_path / "full")
    calls = _fake_hub(monkeypatch, partial, full)
    assert models_dir(None, allow_download=True) == str(full) and calls == [True, False]


def test_partial_cache_without_download_raises(tmp_path, monkeypatch):
    partial = tmp_path / "partial"
    partial.mkdir()
    _fake_hub(monkeypatch, partial, tmp_path / "never")
    with pytest.raises(FileNotFoundError):
        models_dir(None)


def test_override_needs_charset(tmp_path):
    with pytest.raises(FileNotFoundError):
        models_dir(str(tmp_path))
    assert ocrmypdf_hebrew.models_dir(str(_full(tmp_path / "m"))) == str(tmp_path / "m")
