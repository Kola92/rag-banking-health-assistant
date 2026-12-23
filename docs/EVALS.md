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

_To be filled in from the first run._ Until then the thresholds in
`run_retrieval_eval.py` (recall@5 0.60, MRR@5 0.40) are provisional. After
the first run, set them a little under the recorded numbers.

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
