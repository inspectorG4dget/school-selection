"""
Unit tests for ranking: non-dominated sorting, imputation, the city badge, per-tab ranking and cutting a citywide ranking
down to an area, the last on real elementary Snapshots from two districts fetched once and kept in DataFiles/testData/.
"""
import json
import os
import pickle
import subprocess
import sys

import pytest

import db
import ranking
import snapshot

TEST_DATA = os.path.join(os.path.dirname(db.DBPATH), "testData")
SAMPLE_YEAR = 2024  # Snapshot year of the sample
DISTRICTS = ("01", "17")  # the sample's districts (DBN prefixes); 17 plays the searched area, both together the city
PER_DISTRICT = 10  # elementary schools per district in the sample
COARSE = {"bucket": 0.05, "byHeading": True}  # ranking settings under which the sample's two pools tier differently


def sampleSnapshots(tmp_path_factory):
    """The ES metric definitions and the Snapshots ({dbn, data}) of PER_DISTRICT elementary schools in each of DISTRICTS."""
    infilepath = os.path.join(TEST_DATA, f"snapshots-es-{SAMPLE_YEAR}.json")
    if not os.path.exists(infilepath):
        realDb, db.DBPATH = db.DBPATH, str(tmp_path_factory.mktemp("snapshots") / "fetch.db")  # retrying fetches, data as-is
        rows = sorted((r for r in snapshot.schoolIndex(SAMPLE_YEAR) if r["school_type"] == "Elementary"), key=lambda r: r["dbn"])
        rows = [r for d in DISTRICTS for r in [r for r in rows if r["dbn"].startswith(d)][:PER_DISTRICT]]
        sampled = {"definitions": snapshot.metricDefinitions(SAMPLE_YEAR)["ES"],
                   "reports": [{"dbn": r["dbn"], "data": snapshot.fetch(SAMPLE_YEAR, r["dbn"], r["report_type"])} for r in rows]}
        db.DBPATH = realDb
        os.makedirs(TEST_DATA, exist_ok=True)
        with open(infilepath, "w") as outfile:
            json.dump(sampled, outfile)
    with open(infilepath) as infile:
        return json.load(infile)


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    """The sample's ES metric definitions and Snapshots, from sampleSnapshots (also used by test_app)."""
    return sampleSnapshots(tmp_path_factory)


def entries(reports):
    """Fresh ES entries of reports, each with its school's directory-like record (location code = the DBN without district)."""
    return [{"school": {"locationCode": r["dbn"][2:], "dbn": r["dbn"]}, "row": {"dbn": r["dbn"]}, "data": r["data"], "tab": "ES"}
            for r in reports]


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
    assert [[e["tier"] for e in tier] for tier in tiers] == [[1, 1], [2]] and "tier" not in unranked[0]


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


def sortEntries(extras):
    """Entries tied on one Snapshot metric (90%, badge 1), each with the given sort metric values as its "extra"."""
    return [{"data": {"v1": "90%", "c1": "50%"}, "extra": x} for x in extras]


SORT_DEFS = [{"key": "v1", "label": "One", "cityKey": "c1", "heading": None}]  # sortEntries' one Snapshot metric


def testCountKey():
    """Counts are floored into buckets (0 keeps them) and negated when lower is better."""
    assert [ranking.countKey(n, 5) for n in (0, 4, 5, 9, 10)] == [0, 0, 1, 1, 2]
    assert ranking.countKey(7, higher=False) == -7 and ranking.countKey(7) == 7


def testRankTabOrderAddsDimensions():
    """A checked metric splits schools the Snapshot metrics tie on, in its direction; unchecked, they share Tier 1."""
    rows = [{"crimes": 30}, {"crimes": 10}, {"crimes": 20}]
    assert [len(t) for t in ranking.rankTab(sortEntries(rows), SORT_DEFS)[0]] == [3]
    lower = ranking.DEFAULT_ORDER + (("crimes", False, 0),)
    assert [[e["extra"]["crimes"] for e in t] for t in ranking.rankTab(sortEntries(rows), SORT_DEFS, order=lower)[0]] == \
        [[10], [20], [30]]
    higher = ranking.DEFAULT_ORDER + (("crimes", True, 0),)
    assert [[e["extra"]["crimes"] for e in t] for t in ranking.rankTab(sortEntries(rows), SORT_DEFS, order=higher)[0]] == \
        [[30], [20], [10]]


def testRankTabOrderBucketsTie():
    """Counts in the same bucket tie in the Pareto sort: 10 and 14 share Tier 1 with buckets of 5, 15 is a tier below."""
    order = ranking.DEFAULT_ORDER + (("crashes", False, 5),)
    tiers, _rest = ranking.rankTab(sortEntries([{"crashes": 14}, {"crashes": 10}, {"crashes": 15}]), SORT_DEFS, order=order)
    assert [sorted(e["extra"]["crashes"] for e in t) for t in tiers] == [[10, 14], [15]]


def testRankTabOrderSortsTiers():
    """Within a tier schools sort by the order's keys in turn, like a spreadsheet; ties on one fall through to the next."""
    rows = [{"a": 2, "b": 3, "c": 0}, {"a": 1, "b": 1, "c": 0}, {"a": 3, "b": 4, "c": 0}, {"a": 2, "b": 2, "c": 1},
            {"a": 3, "b": 1, "c": 0}]  # a lower, b and c higher is better: trade-offs, but the last is beaten by the second

    def triples(order):
        """(a, b, c) of every school, tier by tier, ranked with the order."""
        return [[(e["extra"]["a"], e["extra"]["b"], e["extra"]["c"]) for e in t]
                for t in ranking.rankTab(sortEntries(rows), SORT_DEFS, order=order)[0]]
    assert triples((("a", False, 0), ("c", True, 0), ("b", True, 0))) == [[(1, 1, 0), (2, 2, 1), (2, 3, 0), (3, 4, 0)],
                                                                          [(3, 1, 0)]]
    assert triples((("a", False, 0), ("b", True, 0), ("c", True, 0))) == [[(1, 1, 0), (2, 3, 0), (2, 2, 1), (3, 4, 0)],
                                                                          [(3, 1, 0)]]


def testRankTabOrderImputesAndDrops():
    """A sort metric missing once in five is imputed with its median; missing more often, it is left out of the ranking."""
    order = ranking.DEFAULT_ORDER + (("teachers", True, 0),)
    entries = sortEntries([{"teachers": n} for n in (10, 20, 30, 40, None)])
    tiers, _rest = ranking.rankTab(entries, SORT_DEFS, order=order)
    assert entries[4]["filled"]["teachers"] == 25 and entries[4]["imputed"] == {"teachers"}
    assert [[e["filled"]["teachers"] for e in t] for t in tiers] == [[40], [30], [25], [20], [10]]
    tiers, _rest = ranking.rankTab(sortEntries([{"teachers": n} for n in (10, 20, None, None)]), SORT_DEFS, order=order)
    assert [len(t) for t in tiers] == [4]


def tierPairs(tiers):
    """(DBN, tier number) of every entry, tier by tier."""
    return [[(e["row"]["dbn"], e["tier"]) for e in tier] for tier in tiers]


def testAreaTiersDistrictPool(sample):
    """Ranked over the area alone, the area keeps every school, its tier numbers 1, 2, ... and ranks equal to them."""
    area = [r for r in sample["reports"] if r["dbn"].startswith(DISTRICTS[1])]
    tiers, _rest = ranking.rankTab(entries(area), sample["definitions"])
    schools = [e["school"] for tier in tiers for e in tier]
    tabs, _unranked = ranking.areaTiers({"ES": tiers}, [], schools)
    assert tierPairs(tabs["ES"]) == tierPairs(tiers)
    assert [tier[0]["tier"] for tier in tabs["ES"]] == [tier[0]["rank"] for tier in tabs["ES"]] == list(range(1, len(tiers) + 1))


def testAreaTiersCityPool(sample):
    """
    Ranked over the city (both districts) and cut down to the area, the area's schools keep their citywide tier numbers,
    with gaps, ranked 1, 2, ... in the area; the cached ranking isn't changed, and each entry points to the area's record.
    """
    cityTiers, _rest = ranking.rankTab(entries(sample["reports"]), sample["definitions"], **COARSE)
    cityTier = {e["row"]["dbn"]: e["tier"] for tier in cityTiers for e in tier}
    area = [r for r in sample["reports"] if r["dbn"].startswith(DISTRICTS[1])]
    districtTier = {e["row"]["dbn"]: e["tier"]
                    for tier in ranking.rankTab(entries(area), sample["definitions"], **COARSE)[0] for e in tier}
    schools = [{"locationCode": r["dbn"][2:], "located": True} for r in area]
    outside = {"locationCode": "X999", "reasons": ["not here"]}
    unranked = [{"locationCode": schools[0]["locationCode"], "reasons": ["why"]}, outside]
    tabs, found = ranking.areaTiers({"ES": cityTiers}, unranked, schools)
    shown = [e for tier in tabs["ES"] for e in tier]
    assert {e["row"]["dbn"] for e in shown} == set(districtTier)  # every area school, no other
    assert all(e["tier"] == cityTier[e["row"]["dbn"]] for e in shown)
    assert [tier[0]["rank"] for tier in tabs["ES"]] == list(range(1, len(tabs["ES"]) + 1))
    assert all(len({e["tier"] for e in tier}) == 1 for tier in tabs["ES"])
    assert districtTier["17K191"] == 1 < cityTier["17K191"]  # first in its district, but not in the city
    assert all(e["school"]["located"] for e in shown)  # the area's own records
    assert not any("rank" in e for tier in cityTiers for e in tier)  # the citywide ranking is left as it was
    assert found == [{**schools[0], "reasons": ["why"]}]


def smallerTier(sample, bucket, byHeading, target, district=None):
    """ranking.smallerTier over the sample, the area being one of DISTRICTS (or, by default, the whole sample)."""
    codes = {r["dbn"][2:] for r in sample["reports"] if district is None or r["dbn"].startswith(district)}
    return ranking.smallerTier(entries(sample["reports"]), sample["definitions"], codes, bucket, byHeading, target)


def testSmallerTierWidensBucket(sample):
    """
    Keeping heading averaging off, the first wider bucket that brings Tier 1 down to the target wins (bucket 19), though
    an earlier one comes close (bucket 11: 6 schools) and some widen Tier 1 again (bucket 6: 15 after 12 at bucket 5).
    """
    assert smallerTier(sample, 0, False, 5) == (19, False, 5)


def testSmallerTierCountsTheArea(sample):
    """Ranked over both districts, only the area's schools in its best tier count: 4 of district 17's at bucket 11."""
    assert smallerTier(sample, 0, False, 5, DISTRICTS[1]) == (11, False, 4)


def testSmallerTierFlipsAveraging(sample):
    """With no wider bucket left, heading averaging is flipped and every bucket tried from 0 (bucket 12 works)."""
    assert smallerTier(sample, ranking.MAX_BUCKET, False, 5) == (12, True, 5)
    assert smallerTier(sample, 3, True, 2) == (14, True, 2)  # averaging kept while a wider bucket works


def testSmallerTierNothingWorks(sample):
    """No setting brings Tier 1 below 2 schools: no suggestion."""
    assert smallerTier(sample, 0, False, 1) is None


def testSmallerTierScript(sample):
    """Run as a script, as the app's child process, ranking.py reads smallerTier's pickled arguments and answers on stdout."""
    args = (entries(sample["reports"]), sample["definitions"], {r["dbn"][2:] for r in sample["reports"]}, 0, False, 5)
    done = subprocess.run([sys.executable, ranking.__file__], input=pickle.dumps(args), capture_output=True, check=True)
    assert pickle.loads(done.stdout) == ranking.smallerTier(*args) == (19, False, 5)
