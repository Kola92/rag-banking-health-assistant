"""Unit tests for the retrieval eval's scoring. Pure functions: no Qdrant, no API keys."""

from evals.metrics import Target, aggregate, normalize, score_question


def chunk(source, text, score=0.5):
    return {"source": source, "text": text, "score": score}


def test_normalize_collapses_pdf_line_breaks():
    assert normalize("Lodge a\n  complaint\twith the BANK") == "lodge a complaint with the bank"


def test_target_needs_matching_source_and_anchor():
    t = Target("faq.pdf", "within two weeks")
    assert t.matches("faq.pdf", "...resolved WITHIN two\nweeks of receipt...")
    assert not t.matches("other.pdf", "resolved within two weeks")
    assert not t.matches("faq.pdf", "resolved within three weeks")


def test_hit_at_rank_one():
    r = score_question("q", "?", "easy", [Target("a.pdf", "needle")],
                       [chunk("a.pdf", "a needle here"), chunk("a.pdf", "hay")])
    assert r.first_hit_rank == 1
    assert r.recall_at(1) == 1.0
    assert r.reciprocal_rank(5) == 1.0


def test_hit_at_rank_three_counts_for_r5_not_r1():
    retrieved = [chunk("a.pdf", "hay"), chunk("a.pdf", "straw"), chunk("a.pdf", "the needle")]
    r = score_question("q", "?", "easy", [Target("a.pdf", "needle")], retrieved)
    assert r.recall_at(1) == 0.0
    assert r.recall_at(5) == 1.0
    assert abs(r.reciprocal_rank(5) - 1 / 3) < 1e-9


def test_hit_beyond_mrr_cutoff_scores_zero():
    retrieved = [chunk("a.pdf", f"hay {i}") for i in range(6)] + [chunk("a.pdf", "needle")]
    r = score_question("q", "?", "hard", [Target("a.pdf", "needle")], retrieved)
    assert r.first_hit_rank == 7
    assert r.reciprocal_rank(5) == 0.0
    assert r.recall_at(10) == 1.0


def test_multi_target_question_gets_partial_recall():
    targets = [Target("a.pdf", "first clause"), Target("b.pdf", "second clause")]
    r = score_question("q", "?", "clause", targets, [chunk("a.pdf", "the first clause")])
    assert r.recall_at(5) == 0.5
    assert r.first_hit_rank == 1


def test_miss():
    r = score_question("q", "?", "hard", [Target("a.pdf", "needle")], [chunk("a.pdf", "hay")])
    assert r.first_hit_rank is None
    assert r.recall_at(10) == 0.0
    assert r.reciprocal_rank(5) == 0.0


def test_aggregate_macro_averages():
    hit = score_question("1", "?", "easy", [Target("a.pdf", "x")], [chunk("a.pdf", "x")])
    miss = score_question("2", "?", "easy", [Target("a.pdf", "x")], [chunk("a.pdf", "y")])
    m = aggregate([hit, miss], ks=(1, 5), mrr_k=5)
    assert m["n"] == 2
    assert m["recall@1"] == 0.5
    assert m["recall@5"] == 0.5
    assert m["mrr@5"] == 0.5


def test_target_with_alternative_anchors_matches_either():
    t = Target("cyber.pdf", ["not later than 24 hours", "within 24 hours of the incident"])
    assert t.matches("cyber.pdf", "report ... within 24 hours of the incident happening")
    assert t.matches("cyber.pdf", "not later than 24 hours after detection")
    assert not t.matches("cyber.pdf", "within 48 hours")
