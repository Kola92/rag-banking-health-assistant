"""
Opt-in end-to-end retrieval eval.

Skipped unless RUN_RETRIEVAL_EVAL=1, because it needs the seeded PDFs in
data/sample_docs and calls the Hugging Face embedding API (HF_API_KEY in .env).

    RUN_RETRIEVAL_EVAL=1 python -m pytest tests/test_retrieval_eval.py -s
"""

import os

import pytest

from evals.run_retrieval_eval import DEFAULT_DOCS, main

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_RETRIEVAL_EVAL") != "1",
    reason="set RUN_RETRIEVAL_EVAL=1 to run (needs seeded PDFs and HF_API_KEY)",
)


def test_retrieval_meets_thresholds():
    assert DEFAULT_DOCS.exists(), f"put the seeded PDFs in {DEFAULT_DOCS}"
    assert main([]) == 0, "retrieval scores fell below threshold (or labels broke); see output above"
