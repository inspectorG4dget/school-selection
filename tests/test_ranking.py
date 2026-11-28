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
