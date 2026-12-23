"""
Retrieval-only eval: does the right chunk come back for a known question?

What this measures:
    For each question in retrieval_set.jsonl, run the app's own retrieve()
    and check whether the chunk(s) holding the answer are in the results.
    Reports recall@1/3/5/10 and MRR@5, overall, per difficulty and per question.

What this does NOT measure:
    Answer quality. No LLM is called. A perfect retrieval score says the
    right context reached the prompt, not that the model used it faithfully.

Isolation:
    The script builds its own in-memory Qdrant collection from the corpus.json
    PDFs found in --docs-dir, using the app's own load_pdf -> chunk_text -> embed -> store
    path, and points the app's Qdrant client at it before anything runs.
    It never reads from or writes to the Qdrant Cloud cluster in .env.

Usage (from backend/, venv active, .env present):
    python -m evals.run_retrieval_eval
    python -m evals.run_retrieval_eval --embedder local      # sentence-transformers, no HF key needed
    python -m evals.run_retrieval_eval --chunk-size 300 --chunk-overlap 60
    python -m evals.run_retrieval_eval --json-out evals/last_run.json

Exit codes:
    0  scores at or above the thresholds
    1  scores below a threshold (a regression)
    2  setup or labelling error (missing PDF, anchor not found in any chunk)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from evals.metrics import Target, aggregate, normalize, score_question  # noqa: E402

DEFAULT_SET = BACKEND_DIR / "evals" / "retrieval_set.jsonl"
DEFAULT_MANIFEST = BACKEND_DIR / "evals" / "corpus.json"
DEFAULT_DOCS = BACKEND_DIR / "data" / "sample_docs"

# Thresholds sit a little under the recorded baseline (see docs/EVALS.md), so
# normal noise passes and a real regression fails. Raise them when you improve
# retrieval; never lower them to make a change pass.
# Baseline 2026-12-23: recall@5 0.70, MRR@5 0.535 (see docs/EVALS.md).
DEFAULT_MIN_RECALL_AT_5 = 0.65
DEFAULT_MIN_MRR_AT_5 = 0.50

KS = (1, 3, 5, 10)
MRR_K = 5          # production sends the top 5 chunks to the LLM (rag_chain.answer)
RETRIEVE_K = 10    # fetch 10 so a miss shows where the right chunk actually landed
EMBED_BATCH = 32

# all-MiniLM-L6-v2 reads at most 256 word pieces and drops the rest of the
# chunk silently. 256 word pieces is roughly 200 cl100k tokens for this kind
# of English text (a rough conversion, not exact), so an anchor that starts
# later than this in its chunk is probably not in the embedded part at all.
LATE_TOKEN_OFFSET = 200


class EvalSetupError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #

def load_question_set(path: Path) -> list[dict]:
    questions = []
    seen = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            q = json.loads(line)
        except json.JSONDecodeError as e:
            raise EvalSetupError(f"{path.name}:{lineno}: invalid JSON ({e})") from e
        for key in ("id", "question", "difficulty", "targets"):
            if key not in q:
                raise EvalSetupError(f"{path.name}:{lineno}: missing '{key}'")
        if q["id"] in seen:
            raise EvalSetupError(f"{path.name}:{lineno}: duplicate id {q['id']}")
        if not q["targets"]:
            raise EvalSetupError(f"{path.name}:{lineno}: {q['id']} has no targets")
        seen.add(q["id"])
        questions.append(q)
    return questions


def load_manifest(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["documents"]


def build_corpus(docs_dir: Path, manifest: list[dict], chunk_size: int, chunk_overlap: int) -> dict[str, list[str]]:
    """
    Chunk the manifest's PDFs with the app's own loader and chunker.

    Only files named in the manifest are indexed. Every extra or missing
    document changes the distractors each question competes with, so a
    fixed set is what makes two runs comparable.
    """
    resolved = _resolve_files(docs_dir, manifest)
    missing = [d["file"] for d in manifest if d["file"] not in resolved]
    if missing:
        raise EvalSetupError(
            f"{len(missing)} eval document(s) not found in {docs_dir}:\n  "
            + "\n  ".join(missing)
            + "\nSee evals/corpus.json for the full list."
        )

    # Imported after the file check so a missing PDF is reported before the
    # tokenizer loads.
    from app.services.chunker import chunk_text
    from app.services.document_loader import DocumentLoadError, load_pdf

    corpus = {}
    for d in manifest:
        pdf = resolved[d["file"]]
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        if d.get("sha256") and digest != d["sha256"]:
            print(f"WARNING: {pdf.name} differs from the copy the labels were written against "
                  f"(sha256 {digest[:12]} vs {d['sha256'][:12]}). Label check will catch real drift.")
        try:
            text = load_pdf(pdf)
        except DocumentLoadError as e:
            raise EvalSetupError(str(e)) from e
        # Key by the manifest name, which is what the labels use, even when
        # the file on disk was found under another name by its hash.
        corpus[d["file"]] = chunk_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
    return corpus


def _resolve_files(docs_dir: Path, manifest: list[dict]) -> dict[str, Path]:
    """
    Map each manifest name to a file in docs_dir.

    Exact name first. Failing that, any PDF in the folder with the same
    sha256, so a download saved as "name (1).pdf" still works.
    """
    resolved: dict[str, Path] = {}
    unmatched = []
    for d in manifest:
        p = docs_dir / d["file"]
        if p.exists():
            resolved[d["file"]] = p
        else:
            unmatched.append(d)
            if docs_dir.is_dir() and d["file"] in os.listdir(docs_dir):
                raise EvalSetupError(
                    f"{d['file']!r} is in {docs_dir} but Python can't open it. On Windows this "
                    f"usually means the full path is over 260 characters: rename the file "
                    f"to something shorter and use the same name in evals/corpus.json and "
                    f"evals/retrieval_set.jsonl."
                )
    if unmatched and docs_dir.is_dir():
        by_hash = {}
        for p in docs_dir.iterdir():
            if p.suffix.lower() == ".pdf":
                try:
                    by_hash[hashlib.sha256(p.read_bytes()).hexdigest()] = p
                except OSError:
                    continue
        for d in unmatched:
            p = by_hash.get(d.get("sha256", ""))
            if p is not None:
                print(f"Using {p.name!r} for {d['file']!r} (same contents, different name)")
                resolved[d["file"]] = p
    return resolved


def anchor_offsets(questions: list[dict], corpus: dict[str, list[str]]) -> dict[str, int | None]:
    """
    For each question, how many tokens into its chunk the answer starts.

    Takes the best case over the question's anchors and the chunks holding
    them. Used only as a diagnostic: a large offset suggests the answer may
    sit past the part of the chunk the embedding model actually reads.
    """
    from app.services.chunker import _ENCODING

    out: dict[str, int | None] = {}
    for q in questions:
        best = None
        for t in q["targets"]:
            anchors = [t["anchor"]] if isinstance(t["anchor"], str) else list(t["anchor"])
            for anchor in anchors:
                na = normalize(anchor)
                for chunk in corpus.get(t["source"], []):
                    nc = normalize(chunk)
                    idx = nc.find(na)
                    if idx >= 0:
                        off = len(_ENCODING.encode(nc[:idx]))
                        best = off if best is None else min(best, off)
        out[q["id"]] = best
    return out


def check_labels(questions: list[dict], corpus: dict[str, list[str]]) -> dict[tuple[str, str], list[int]]:
    """
    Fail loudly when a label no longer points at any chunk.

    Returns {(source, anchor): [chunk indices containing the anchor]}.
    An anchor can legitimately sit in two adjacent chunks because of the
    50-token overlap; either one counts as a hit.
    """
    errors = []
    where: dict[tuple[str, str], list[int]] = {}
    for q in questions:
        for t in q["targets"]:
            src = t["source"]
            anchors = [t["anchor"]] if isinstance(t["anchor"], str) else list(t["anchor"])
            if src not in corpus:
                errors.append(f"{q['id']}: source file not in docs dir: {src!r}")
                continue
            for anchor in anchors:
                norm = normalize(anchor)
                hits = [i for i, c in enumerate(corpus[src]) if norm in normalize(c)]
                if not hits:
                    errors.append(f"{q['id']}: anchor not found in any chunk of {src!r}: {anchor!r}")
                elif len(hits) > 2:
                    errors.append(
                        f"{q['id']}: anchor matches {len(hits)} chunks of {src!r} "
                        f"(too generic, pick a more specific phrase): {anchor!r}"
                    )
                where[(src, anchor)] = hits
    if errors:
        raise EvalSetupError("Label check failed:\n  " + "\n  ".join(errors))
    return where


# --------------------------------------------------------------------------- #
# Embedding + in-memory index
# --------------------------------------------------------------------------- #

def pick_embedder(name: str):
    from app.services import embeddings

    if name == "hf":
        return embeddings.embed_texts
    if name == "local":
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as e:
            raise EvalSetupError(
                "--embedder local needs sentence-transformers: pip install sentence-transformers"
            ) from e
        model = SentenceTransformer(embeddings.MODEL_NAME)

        def embed_local(texts: list[str]) -> list[list[float]]:
            if not texts:
                return []
            return model.encode(texts, convert_to_numpy=True).tolist()

        return embed_local
    raise EvalSetupError(f"Unknown embedder {name!r}")


def build_index(corpus: dict[str, list[str]], embed) -> int:
    """
    Point the app's Qdrant client at a fresh in-memory instance and ingest.

    Setting vector_store._client before any other call means get_client()
    returns the in-memory client everywhere, including inside retrieve().
    """
    from qdrant_client import QdrantClient
    from app.services import vector_store

    vector_store._client = QdrantClient(":memory:")
    vector_store.ensure_collection()

    total = 0
    for source, chunks in corpus.items():
        vectors: list[list[float]] = []
        for i in range(0, len(chunks), EMBED_BATCH):
            vectors.extend(embed(chunks[i : i + EMBED_BATCH]))
        total += vector_store.store_chunks(chunks, vectors, source=source)
    return total


# --------------------------------------------------------------------------- #
# Run
# --------------------------------------------------------------------------- #

def run(args) -> int:
    questions = load_question_set(args.set)
    corpus = build_corpus(args.docs_dir, load_manifest(args.manifest), args.chunk_size, args.chunk_overlap)
    label_map = check_labels(questions, corpus)
    offsets = anchor_offsets(questions, corpus)

    embed = pick_embedder(args.embedder)

    from app.services import retriever

    # retrieve() imported embed_texts by name, so patch it on the retriever module.
    retriever.embed_texts = embed

    n_points = build_index(corpus, embed)
    print(
        f"Indexed {n_points} chunks from {len(corpus)} PDFs "
        f"(chunk_size={args.chunk_size}, overlap={args.chunk_overlap}, embedder={args.embedder})"
    )
    for src, chunks in corpus.items():
        print(f"  {len(chunks):>3}  {src}")
    print()

    results = []
    for q in questions:
        targets = [Target(t["source"], t["anchor"]) for t in q["targets"]]
        retrieved = retriever.retrieve(q["question"], top_k=RETRIEVE_K)
        results.append(score_question(q["id"], q["question"], q["difficulty"], targets, retrieved))

    # Per question
    print(f"{'id':<5} {'diff':<7} {'rank':>5} {'R@5':>5} {'top':>6} {'pos':>5}  question")
    for r in results:
        rank = "miss" if r.first_hit_rank is None else str(r.first_hit_rank)
        top = f"{r.top_score:.3f}" if r.top_score is not None else "-"
        q_short = r.question if len(r.question) <= 70 else r.question[:67] + "..."
        off = offsets.get(r.qid)
        pos = "-" if off is None else (f"{off}*" if off > LATE_TOKEN_OFFSET else str(off))
        print(f"{r.qid:<5} {r.difficulty:<7} {rank:>5} {r.recall_at(5):>5.2f} {top:>6} {pos:>5}  {q_short}")
    print(f"pos = tokens into the chunk where the answer starts; * = past ~{LATE_TOKEN_OFFSET}, "
          f"likely beyond what all-MiniLM-L6-v2 reads (256 word pieces)")
    late = [r for r in results if (offsets.get(r.qid) or 0) > LATE_TOKEN_OFFSET]
    if late:
        late_r5 = sum(r.recall_at(5) for r in late) / len(late)
        rest = [r for r in results if r not in late]
        rest_r5 = sum(r.recall_at(5) for r in rest) / len(rest) if rest else 0.0
        print(f"answer late in chunk: n={len(late)} R@5 {late_r5:.2f}   "
              f"answer early: n={len(rest)} R@5 {rest_r5:.2f}")
    print()

    overall = aggregate(results, KS, MRR_K)
    by_diff = defaultdict(list)
    for r in results:
        by_diff[r.difficulty].append(r)

    def fmt(m: dict) -> str:
        parts = [f"R@{k} {m[f'recall@{k}']:.2f}" for k in KS]
        return f"n={m['n']:<3} " + "  ".join(parts) + f"  MRR@{MRR_K} {m[f'mrr@{MRR_K}']:.3f}"

    print("overall   " + fmt(overall))
    for diff in ("easy", "clause", "hard"):
        if diff in by_diff:
            print(f"{diff:<9} " + fmt(aggregate(by_diff[diff], KS, MRR_K)))
    print()

    if args.json_out:
        report = {
            "config": {
                "chunk_size": args.chunk_size,
                "chunk_overlap": args.chunk_overlap,
                "embedder": args.embedder,
                "retrieve_k": RETRIEVE_K,
                "docs": {s: len(c) for s, c in corpus.items()},
            },
            "overall": overall,
            "by_difficulty": {d: aggregate(rs, KS, MRR_K) for d, rs in by_diff.items()},
            "questions": [
                {
                    "id": r.qid,
                    "difficulty": r.difficulty,
                    "first_hit_rank": r.first_hit_rank,
                    "target_ranks": r.target_ranks,
                    "top_score": r.top_score,
                    "anchor_token_offset": offsets.get(r.qid),
                }
                for r in results
            ],
            "label_chunks": {f"{s} :: {a}": idx for (s, a), idx in label_map.items()},
        }
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Wrote {args.json_out}")

    r5, mrr = overall["recall@5"], overall[f"mrr@{MRR_K}"]
    failed = []
    if r5 < args.min_recall_at_5:
        failed.append(f"recall@5 {r5:.2f} < {args.min_recall_at_5:.2f}")
    if mrr < args.min_mrr:
        failed.append(f"MRR@{MRR_K} {mrr:.3f} < {args.min_mrr:.3f}")
    if failed:
        print("FAIL: " + "; ".join(failed))
        return 1
    print(f"PASS: recall@5 {r5:.2f} >= {args.min_recall_at_5:.2f}, MRR@{MRR_K} {mrr:.3f} >= {args.min_mrr:.3f}")
    return 0


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Retrieval-only eval (no LLM calls).")
    p.add_argument("--set", type=Path, default=DEFAULT_SET, help="question set (.jsonl)")
    p.add_argument("--docs-dir", type=Path, default=DEFAULT_DOCS, help="folder holding the eval PDFs")
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="which PDFs to index (corpus.json)")
    p.add_argument("--embedder", choices=("hf", "local"), default="hf",
                   help="hf = the app's Hugging Face API path (needs HF_API_KEY); "
                        "local = same model via sentence-transformers")
    p.add_argument("--chunk-size", type=int, default=500)
    p.add_argument("--chunk-overlap", type=int, default=50)
    p.add_argument("--min-recall-at-5", type=float, default=DEFAULT_MIN_RECALL_AT_5)
    p.add_argument("--min-mrr", type=float, default=DEFAULT_MIN_MRR_AT_5)
    p.add_argument("--json-out", type=str, default=None, help="also write a JSON report here")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except EvalSetupError as e:
        print(f"SETUP ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
