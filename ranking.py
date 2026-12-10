"""Non-dominated sorting of schools into tiers, with median imputation of gaps and a city-average badge."""
import pickle
import statistics
import sys

import snapshot

MAX_MISSING = 0.2  # a metric missing for more than this share of a tab's schools is dropped from that tab's ranking
MAX_BUCKET = 25  # widest bucket, in percentage points, offered by the app and tried by smallerTier
SCHOOL = "school"  # the sort order's key for the Snapshot metrics, whose tie-break is the badge
DEFAULT_ORDER = ((SCHOOL, True, 0),)  # sort order (key, higher is better, bucket) of the Snapshot metrics alone


def dominates(a, b):
    """True if vector a is at least as good as b on every metric and strictly better on one (higher is better)."""
    return all(x >= y for x, y in zip(a, b)) and any(x > y for x, y in zip(a, b))


def nonDominatedSort(vectors):
    """
    Split vectors into successive Pareto fronts (fast non-dominated sort, Deb et al. 2002).
    :param vectors: list of list of float. one metric vector per school, higher is better
    :return: list of list of int. indices into vectors, best front first
    """
    beaten = [[j for j, b in enumerate(vectors) if dominates(a, b)] for a in vectors]  # whom each vector dominates
    counts = [sum(dominates(b, a) for b in vectors) for a in vectors]  # how many vectors dominate each one
    answer, front = [], [i for i, c in enumerate(counts) if not c]
    while front:
        answer.append(front)
        for j in (j for i in front for j in beaten[i]):
            counts[j] -= 1
        front = [j for j in {j for i in front for j in beaten[i]} if not counts[j]]
    return answer


def impute(rows, keys, maxMissing=MAX_MISSING):
    """
    Drop metrics missing too often, then fill each remaining gap with that metric's median over the rows.
    :param rows: list of dict. metric key -> float or None, one dict per school (must be non-empty)
    :param keys: list of str. metric keys to consider, in display order
    :param maxMissing: float. largest tolerated share of schools missing a metric
    :return: tuple (kept keys: list of str, filled rows: list of dict, imputed keys per row: list of set)
    """
    kept = [k for k in keys if sum(r[k] is None for r in rows) <= maxMissing * len(rows)]
    medians = {k: statistics.median(r[k] for r in rows if r[k] is not None) for k in kept}
    filled = [{k: medians[k] if r[k] is None else r[k] for k in kept} for r in rows]
    return kept, filled, [{k for k in kept if r[k] is None} for r in rows]


def isScore(key, value):
    """True for 1-4 ratings and scores above 1; False for shares (0-1) shown as percentages."""
    return key.startswith(("prte_", "crte_")) or value > 1


def rankVectors(filled, metricDefs, bucket=0, byHeading=False):
    """
    Build the vectors to Pareto-sort: scores are min-max scaled to 0-1 (shares already are), optionally averaged per
    Snapshot heading, then optionally coarsened into buckets anchored at 100% so near-equal values tie.
    :param filled: list of dict. metric key -> float (no gaps), one dict per school, all with the same keys
    :param metricDefs: list of dict. the tab's metric definitions (key, heading)
    :param bucket: float. bucket width on the 0-1 scale, e.g. 0.05 for 100-95%, 95-90%, ...; 0 keeps exact values
    :param byHeading: bool. True averages each school's metrics within a heading (metrics without one stay alone)
    :return: list of list of float. one vector per school, higher is better
    """
    groups = {}  # heading (or a lone metric's key) -> its metric keys
    for m in (m for m in metricDefs if m["key"] in filled[0]):
        groups.setdefault(m["heading"] if byHeading and m["heading"] is not None else m["key"], []).append(m["key"])
    spans = {k: (min(f[k] for f in filled), max(f[k] for f in filled)) for k in filled[0]}
    spans = {k: (lo, hi) if isScore(k, hi) else (0, 1) for k, (lo, hi) in spans.items()}
    answer = []
    for f in filled:
        scaled = {k: (f[k] - lo) / (hi - lo) if hi > lo else 0 for k, (lo, hi) in spans.items()}
        vector = [statistics.mean(scaled[k] for k in keys) for keys in groups.values()]
        answer.append([-int(round((1 - x) / bucket, 9)) if bucket else x for x in vector])  # round: 0.95 lands in 95-90%
    return answer


def countKey(value, bucket=0, higher=True):
    """A sort metric's value, floored into buckets of `bucket` (0 keeps it exact) and negated unless higher is better."""
    value = value // bucket if bucket else value
    return value if higher else -value


def aboveCityShare(values, metricDefs):
    """Share of metrics with a published city average on which the school beats it; None if there is no such metric."""
    pairs = [(values[m["key"]], m["city"]) for m in metricDefs if values[m["key"]] is not None and m["city"] is not None]
    return sum(v > c for v, c in pairs) / len(pairs) if pairs else None  # would divide by zero -> "Unranked"


def rankTab(entries, metricDefs, maxMissing=MAX_MISSING, bucket=0, byHeading=False, order=DEFAULT_ORDER):
    """
    Rank one tab's schools into tiers. Each entry gains values, city, badge and (if ranked) filled/imputed keys. Every
    other metric of the order adds a dimension to the Pareto sort, and the order sorts each tier like a spreadsheet.
    :param entries: list of dict. each has "data" (Snapshot varname -> value string) and, when the order has other
                    metrics than SCHOOL, "extra" (their key -> number or None)
    :param metricDefs: list of dict. the tab's metric definitions (key, label, cityKey, heading)
    :param maxMissing: float. see impute; also drops other metrics missing too often
    :param bucket: float. see rankVectors
    :param byHeading: bool. see rankVectors
    :param order: sequence of (str, bool, int). (metric key, higher is better, bucket in counts as for countKey), sort
                  keys first; SCHOOL stands for the Snapshot metrics, which are always ranked, and sorts by badge
    :return: tuple (tiers: list of list of entry sorted by order, each entry with its tier number (1 = best) added,
             unranked: list of entry)
    """
    for e in entries:
        e["metrics"] = [{**m, "city": snapshot.parseValue(e["data"].get(m["cityKey"], "")) if m["cityKey"] else None}
                        for m in metricDefs]  # city values come with each school's report
        e["values"] = {m["key"]: snapshot.parseValue(e["data"].get(m["key"], "")) for m in metricDefs}
        e["badge"] = aboveCityShare(e["values"], e["metrics"])
    ranked = [e for e in entries if e["badge"] is not None]
    if not ranked:
        return [], entries
    extras = [o for o in order if o[0] != SCHOOL]
    kept, filled, imputed = impute([{**e["values"], **{k: e["extra"][k] for k, _h, _b in extras}} for e in ranked],
                                   [m["key"] for m in metricDefs] + [k for k, _h, _b in extras],
                                   maxMissing,
                                   )
    for e, f, i in zip(ranked, filled, imputed):
        e["filled"], e["imputed"] = f, i
    order = [o for o in order if o[0] == SCHOOL or o[0] in kept]  # other metrics missing too often are dropped
    vectors = [v + [countKey(f[k], b, h) for k, h, b in order if k != SCHOOL]
               for v, f in zip(rankVectors(filled, metricDefs, bucket, byHeading), filled)]
    fronts = nonDominatedSort(vectors)
    tiers = [sorted((ranked[i] for i in front),
                    key = lambda e: [-e["badge"] if k == SCHOOL else -countKey(e["filled"][k], b, h) for k, h, b in order],
                    )
             for front in fronts]
    for n, front in enumerate(fronts, 1):
        for i in front:
            ranked[i]["tier"] = n
    return tiers, [e for e in entries if e["badge"] is None]


def areaTiers(tabs, unranked, schools):
    """
    Cut a ranking down to the area's schools, keeping each entry's tier number (so citywide tiers can start deep and have
    gaps). Entries are copies, leaving a cached ranking untouched; each points to the area's own record of its school
    (located, with its bus and class size lines) and gains "rank", its tier's place among the area's tiers, which picks
    its colour.
    :param tabs: dict of tab code -> list of tiers (as from rankTab). a ranking of every tab, e.g. from app.rankSchools
    :param unranked: list of dict. school records with locationCode and reasons
    :param schools: list of dict. the area's school records (with locationCode)
    :return: tuple (tabs, unranked), as given, of the area's schools only
    """
    bySchool = {s["locationCode"]: s for s in schools}
    answer = {}
    for tab, tiers in tabs.items():
        tiers = [t for t in ([e for e in tier if e["school"]["locationCode"] in bySchool] for tier in tiers) if t]
        tiers = [[{**e, "school": bySchool[e["school"]["locationCode"]], "rank": k} for e in tier]
                 for k, tier in enumerate(tiers, 1)]
        answer.update({tab: tiers} if tiers else {})
    return answer, [{**bySchool[s["locationCode"]], "reasons": s["reasons"]} for s in unranked if s["locationCode"] in bySchool]


def smallerTier(entries, metricDefs, codes, bucket, byHeading, target, order=DEFAULT_ORDER):
    """
    Find ranking settings under which the area's best tier has at most target schools. Keeping byHeading, buckets wider
    than the current one are tried first; then, with byHeading flipped, every bucket from 0. The first that works wins.
    :param entries: list of dict. the ranked pool of one tab, each with "school" (locationCode), "data" and "extra" (as for
                    rankTab)
    :param metricDefs: list of dict. the tab's metric definitions
    :param codes: set of str. location codes of the area's schools (the whole pool when ranked locally)
    :param bucket: int. current bucket width in percentage points
    :param byHeading: bool. current heading averaging
    :param target: int. largest acceptable size of the area's best tier
    :param order: sequence of (str, bool, int). the sort order, kept as it is (see rankTab)
    :return: tuple (bucket: int, byHeading: bool, size of the area's best tier: int), or None if no setting works
    """
    answer = None
    tries = [(b, byHeading) for b in range(bucket + 1, MAX_BUCKET + 1)] + [(b, not byHeading) for b in range(MAX_BUCKET + 1)]
    for b, h in tries:
        tiers, _rest = rankTab(entries, metricDefs, bucket=b / 100, byHeading=h, order=order)
        size = next(n for n in (sum(e["school"]["locationCode"] in codes for e in tier) for tier in tiers) if n)  # best non-empty
        if size <= target:
            answer = b, h, size
            break
    return answer


if __name__ == "__main__":  # app.tierSearch's child process: smallerTier's pickled arguments on stdin, its answer on stdout
    pickle.dump(smallerTier(*pickle.load(sys.stdin.buffer)), sys.stdout.buffer)
