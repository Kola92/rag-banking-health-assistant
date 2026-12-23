"""File lookup for the eval corpus. No Qdrant or API keys needed."""

import hashlib

import pytest

from evals.run_retrieval_eval import EvalSetupError, _resolve_files, build_corpus


def entry(name, content):
    return {"file": name, "sha256": hashlib.sha256(content).hexdigest()}


def test_exact_name_wins(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"A")
    assert _resolve_files(tmp_path, [entry("a.pdf", b"A")]) == {"a.pdf": tmp_path / "a.pdf"}


def test_renamed_download_found_by_hash(tmp_path):
    (tmp_path / "a (1).pdf").write_bytes(b"A")
    assert _resolve_files(tmp_path, [entry("a.pdf", b"A")]) == {"a.pdf": tmp_path / "a (1).pdf"}


def test_different_contents_not_matched(tmp_path):
    (tmp_path / "a (1).pdf").write_bytes(b"B")
    assert _resolve_files(tmp_path, [entry("a.pdf", b"A")]) == {}


def test_missing_file_is_a_setup_error(tmp_path):
    with pytest.raises(EvalSetupError, match="not found"):
        build_corpus(tmp_path, [entry("a.pdf", b"A")], 500, 50)
