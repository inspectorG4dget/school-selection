"""Unit tests for ranking: non-dominated sorting, imputation, the city badge and per-tab ranking."""
import ranking


def testNonDominatedSortFronts():
    """A dominates everything; B and C trade off; D is dominated by B and C."""
    vectors = [[5, 5], [4, 1], [1, 4], [0, 0]]
    assert ranking.nonDominatedSort(vectors) == [[0], [1, 2], [3]]


def testNonDominatedSortTiesShareAFront():
    """Identical vectors do not dominate each other."""
    assert ranking.nonDominatedSort([[1, 1], [1, 1]]) == [[0, 1]]


def testImputeDropsSparseMetricsAndFillsMedian():
    """'b' is missing in 2/4 rows (> 20%) and is dropped; 'a' is missing once and gets the median of 1, 2, 9."""
    rows = [{"a": 1, "b": None}, {"a": 2, "b": None}, {"a": 9, "b": 1}, {"a": None, "b": 2}]
    kept, filled, imputed = ranking.impute(rows, ["a", "b"], maxMissing=0.25)
    assert kept == ["a"]
    assert [f["a"] for f in filled] == [1, 2, 9, 2]
    assert imputed == [set(), set(), set(), {"a"}]


def testAboveCityShare():
    """Only metrics with both a value and a city average count; none -> None (the school goes unranked)."""
    defs = [{"key": "x", "city": 0.5}, {"key": "y", "city": 0.9}, {"key": "z", "city": None}]
    assert ranking.aboveCityShare({"x": 0.6, "y": 0.8, "z": 3}, defs) == 0.5
    assert ranking.aboveCityShare({"x": None, "y": None, "z": 3}, defs) is None


def testRankTab():
    """Ranks by Snapshot strings, orders a tier by badge, and sends schools without city comparisons to unranked."""
    defs = [{"key": "v1", "label": "One", "cityKey": "c1"}, {"key": "v2", "label": "Two", "cityKey": None}]
    entries = [{"data": {"v1": "90%", "v2": "2", "c1": "50%"}},
               {"data": {"v1": "40%", "v2": "4", "c1": "50%"}},
               {"data": {"v1": "30%", "v2": "1", "c1": "50%"}},
               {"data": {"v1": "N/A", "v2": "3"}},
               ]
    tiers, unranked = ranking.rankTab(entries, defs)
    assert [[e["data"]["v1"] for e in tier] for tier in tiers] == [["90%", "40%"], ["30%"]]
    assert unranked == [entries[3]]
    assert tiers[0][0]["badge"] == 1 and tiers[0][1]["badge"] == 0


def testIsScore():
    """Ratings and values above 1 are scores; 0-1 values are shares."""
    assert ranking.isScore("prte_lre_all", 0.5) and ranking.isScore("val_x", 3)
    assert not ranking.isScore("val_x", 0.9)


def testRankVectorsScalesScoresOnly():
    """Shares are kept as they are; a 1-4 score is min-max scaled to 0-1 over the schools."""
    defs = [{"key": "s", "heading": "A"}, {"key": "r", "heading": "A"}]
    assert ranking.rankVectors([{"s": 0.5, "r": 2}, {"s": 0.9, "r": 4}], defs) == [[0.5, 0], [0.9, 1]]


def testRankVectorsBuckets():
    """5-point buckets anchored at 100%: 100 and 96 tie, 95 and 91 tie one bucket lower, 90 is two lower."""
    rows = [{"s": x} for x in (1, 0.96, 0.95, 0.91, 0.90)]
    assert ranking.rankVectors(rows, [{"key": "s", "heading": None}], bucket=0.05) == [[0], [0], [-1], [-1], [-2]]


def testRankVectorsByHeading():
    """Metrics sharing a heading are averaged; a metric without a heading stays its own dimension."""
    defs = [{"key": "a", "heading": "H"}, {"key": "b", "heading": "H"}, {"key": "c", "heading": None}]
    assert ranking.rankVectors([{"a": 0.2, "b": 0.6, "c": 0.3}], defs, byHeading=True) == [[0.4, 0.3]]


def testRankTabBucketsMergeTiers():
    """Without buckets 90% beats 88%; with 5-point buckets they tie and share the first tier."""
    defs = [{"key": "v1", "label": "One", "cityKey": "c1", "heading": None}]
    entries = [{"data": {"v1": "90%", "c1": "50%"}}, {"data": {"v1": "88%", "c1": "50%"}}]
    assert [len(t) for t in ranking.rankTab(entries, defs)[0]] == [1, 1]
    assert [len(t) for t in ranking.rankTab(entries, defs, bucket=0.05)[0]] == [2]
