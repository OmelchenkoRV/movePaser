"""
Tier 2's pairing rules (FR-7.9, FR-7.10), without a database: photos are
paired most similar first, each in one pair, and a pair of listings
scores its second photo pair.
"""
from db.embedding_matching import EmbeddingComparison, embedding_pairs, pair_score


def test_photos_pair_most_similar_first_each_in_one_pair():
    similar = [("a1", "b1", 0.40), ("a1", "b2", 0.95), ("a2", "b2", 0.90), ("a2", "b1", 0.80), ("a3", "b3", 0.10)]
    assert embedding_pairs(similar) == [("a1", "b2", 0.95), ("a2", "b1", 0.80), ("a3", "b3", 0.10)]


def test_near_identical_photos_within_one_listing_cannot_count_twice():
    # a1 and a2 are one photo uploaded twice; the other listing has it once.
    similar = [("a1", "b1", 1.0), ("a2", "b1", 1.0), ("a1", "b2", 0.3), ("a2", "b2", 0.2)]
    pairs = embedding_pairs(similar)
    assert [p[2] for p in pairs] == [1.0, 0.2]
    assert pair_score(pairs, 2) == 0.2


def test_ties_pair_in_key_order_so_a_report_is_repeatable():
    assert embedding_pairs([("a2", "b1", 0.5), ("a1", "b1", 0.5)]) == [("a1", "b1", 0.5)]


def test_fr710_the_second_pair_decides():
    pairs = [("a1", "b1", 0.97), ("a2", "b2", 0.81), ("a3", "b3", 0.40)]
    assert pair_score(pairs, 2) == 0.81
    assert pair_score(pairs, 3) == 0.40
    assert pair_score(pairs[:1], 2) is None
    assert pair_score([], 2) is None


def test_a_comparison_scores_all_photos_and_those_tier_1_did_not_pair():
    c = EmbeddingComparison(
        "1", "2",
        pairs=[("a1", "b1", 1.0), ("a2", "b2", 0.9), ("a3", "b3", 0.6)],
        fresh=[("a2", "b2", 0.9), ("a3", "b3", 0.6)],
        tier1=[("a1", "b1", 2)], photos=(3, 5), tier1_compared=3)
    assert (c.score, c.fresh_score, c.compared) == (0.9, 0.6, 3)
