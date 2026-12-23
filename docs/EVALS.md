# Evals

## Retrieval eval

Scores retrieval on its own, separately from the generated answer. If the
right chunk never reaches the prompt, no prompt engineering fixes the answer,
so this is the first number to check after any change to chunking,
embeddings, top-k or the document set.

### What it measures

- **Documents:** a fixed set of 7 public PDFs listed in
  `backend/evals/corpus.json`: six CBN documents (cybersecurity framework,
  AML/CFT/CPF baseline standards, blacklisting guidelines, payments market
  structure circular, NIGSAC/OFAC sanctions circular, CSAT letter) and one
  CBN Bullion paper on the National Health Insurance Scheme. Only these files
  are indexed, even if `sample_docs/` holds others, so two runs always compete
  against the same distractors. Each file's sha256 is recorded; a different
  copy prints a warning.
- **Question set:** `backend/evals/retrieval_set.jsonl`, 20 questions (16
  banking, 4 health insurance), tagged `easy` (wording close to the source,
  4), `clause` (needs one specific clause, often next to a similar one, 8) or
  `hard` (paraphrased so the question shares few words with the answer, 8).
  Each line has a `note` saying what makes it easy or hard.
- **Labels:** each question lists one or more targets: the source filename
  plus a short verbatim *anchor* phrase from the passage that answers it.
  A retrieved chunk counts as a hit when it comes from that file and contains
  the anchor (case and whitespace ignored). Where the same rule is stated
  twice in a document (q15: in the body and in an appendix), the target lists
  both phrases and either chunk counts. Labels are tied to text, not to
  chunk numbers, so they survive re-chunking. Anchors are kept well under the
  50-token overlap, so any anchor always sits whole inside at least one chunk. If a change means an anchor no
  longer appears in any chunk, or appears in more than two, the run stops
  with a label error (exit code 2) instead of quietly scoring zero.
- **Metrics:**
  - `recall@k`: share of a question's targets found in the top k, averaged
    over questions. Reported for k = 1, 3, 5, 10. Production sends the top 5
    to the LLM, so `recall@5` is the one that matters most.
  - `MRR@5`: 1 / rank of the first hit, 0 if it isn't in the top 5,
    averaged over questions. Tells you whether the right chunk is first or
    just scraping in at rank 5.
- **Isolation:** the script builds a throwaway in-memory Qdrant collection
  from the PDFs in `backend/data/sample_docs/`, using the app's own
  `load_pdf` → `chunk_text` → embeddings → `store_chunks` path, then calls the
  app's own `retrieve()`. It never touches the Qdrant Cloud cluster in `.env`.

### What it doesn't measure

- **Answer faithfulness:** whether the Llama 3.1 answer sticks to the
  retrieved chunks, cites the right document, or refuses when it should. No
  LLM is called. That needs a separate answer-level eval (planned).
- **Scanned PDFs:** 7 more CBN circulars (cash policies, dormant accounts,
  foreign cards, cash reserve requirement and others) are image-only.
  `load_pdf` has no OCR, so the app can't ingest them at all, and they're
  listed under `excluded_scanned` in `corpus.json`. That's a known gap in the
  app, not just in the eval.
- **Retrieval at scale:** the eval corpus is roughly 100 chunks. Good numbers
  here say the pipeline finds the right clause among a hundred; they don't
  say how it behaves over thousands.
- **OCR noise:** the NHIS paper is an OCR'd scan with garbled words
  ("Heolth lnsuronce"). The health questions partly measure how embeddings
  cope with that, which is realistic but worth knowing when reading their
  scores.

### Baseline

Recorded 2026-12-23 on a Windows laptop: 7 PDFs, 100 chunks (500 tokens,
50 overlap), `all-MiniLM-L6-v2` run locally (`--embedder local`, the same
model the app calls through the Hugging Face API).

| Slice  | n  | R@1  | R@3  | R@5  | R@10 | MRR@5 |
|--------|----|------|------|------|------|-------|
| All    | 20 | 0.45 | 0.65 | 0.70 | 0.85 | 0.535 |
| easy   | 4  | 0.50 | 1.00 | 1.00 | 1.00 | 0.667 |
| clause | 8  | 0.25 | 0.38 | 0.50 | 0.75 | 0.317 |
| hard   | 8  | 0.62 | 0.75 | 0.75 | 0.88 | 0.688 |

Six questions miss the top 5 that production sends to the LLM:

- **Ranked 6 to 8:** q03 (sanctions nil returns, 7), q07 (resigning to
  avoid blacklisting, 8), q12 (NHIS capitation, 6).
- **Not in the top 10:** q14 (quarterly vulnerability scans), q18 (NHIS
  decree), q19 (states with their own scheme).

What it says so far:

- The `clause` questions score worst (R@5 0.50), worse than the reworded
  `hard` ones (0.75). Rewording isn't the main problem. Finding one line
  inside a long 500-token chunk is.
- Truncation is not the main cause. `all-MiniLM-L6-v2` reads only the
  first 256 word pieces of a chunk (roughly 200 of our tokens), so we
  checked where each answer sits (`pos` column). Answers past ~200 tokens
  scored R@5 0.67 against 0.73 for answers near the start: too small a gap
  over 20 questions to blame truncation, and four "late" answers still came
  first.
- 2 of the 4 health questions miss. The NHIS paper is an OCR'd scan, so
  noisy text is a suspect there too.

Thresholds in `run_retrieval_eval.py` are set just under this baseline:
recall@5 0.65, MRR@5 0.50.

### Experiments

| Date       | Change                          | Chunks | R@1  | R@5  | R@10 | MRR@5 | Kept? |
|------------|---------------------------------|--------|------|------|------|-------|-------|
| 2026-12-23 | baseline (500 / 50)             | 100    | 0.45 | 0.70 | 0.85 | 0.535 | yes   |
| 2026-12-23 | `--chunk-size 200 --chunk-overlap 40` | 276    | 0.45 | 0.75 | 0.90 | 0.549 | no    |

Smaller chunks fixed q03, q07 and q19 but broke q05, q10 and q12: a net
gain of one question, which is within noise at n = 20, for 2.8 times as many
chunks to embed. Not enough to change the app's chunking. q14 (quarterly
vulnerability scans) misses under both, which points at a keyword-plus-vector
(hybrid) search as the next thing to try, and at growing the question set
so a one-question swing stops looking like a result.

### How to run

From `backend/`, with the venv active and `.env` in place (only `HF_API_KEY`
is actually used; the Qdrant and Groq values just have to be present):

```bash
# Put the 7 PDFs named in evals/corpus.json in data/sample_docs/ first
# (that folder is gitignored). The script names any file it can't find.
python -m evals.run_retrieval_eval

# Try a chunking change without editing code:
python -m evals.run_retrieval_eval --chunk-size 300 --chunk-overlap 60

# Save a JSON report (per-question ranks, which chunks each label maps to):
python -m evals.run_retrieval_eval --json-out evals/last_run.json
```

Unit tests for the scoring, and the opt-in end-to-end test:

```bash
pip install -r requirements-dev.txt
python -m pytest                                      # metrics tests only
RUN_RETRIEVAL_EVAL=1 python -m pytest tests/test_retrieval_eval.py -s
```

Exit codes: `0` pass, `1` below threshold, `2` setup or label error.

### After a chunking or embedding change

1. Run the eval before the change and keep the output.
2. Make the change, run it again with the same command.
3. If it stops with a label error, the anchor moved or got split. Fix the
   anchor in `retrieval_set.jsonl` (pick a shorter, more specific phrase from
   the same passage). Never delete a question to make the run pass.
4. Compare `recall@5` and `MRR@5`, and look at which questions moved. A
   change that lifts the average but drops a `clause` question is worth a
   second look.
5. If the new numbers are better, update the baseline table above and raise
   the thresholds in `run_retrieval_eval.py` to just under the new numbers.

If Hugging Face returns 402 (free monthly credits used up) or you have no
token, run with `--embedder local`. It needs `pip install
sentence-transformers` in your venv only; never add it to requirements.txt,
because PyTorch doesn't fit in Render's free 512 MB.
