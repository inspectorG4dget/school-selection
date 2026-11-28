"""Non-dominated sorting of schools into tiers, with median imputation of gaps and a city-average badge."""
import statistics

import snapshot

MAX_MISSING = 0.2  # a metric missing for more than this share of a tab's schools is dropped from that tab's ranking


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


def aboveCityShare(values, metricDefs):
    """Share of metrics with a published city average on which the school beats it; None if there is no such metric."""
    pairs = [(values[m["key"]], m["city"]) for m in metricDefs if values[m["key"]] is not None and m["city"] is not None]
    return sum(v > c for v, c in pairs) / len(pairs) if pairs else None  # would divide by zero -> "Unranked"


def rankTab(entries, metricDefs, maxMissing=MAX_MISSING):
    """
    Rank one tab's schools into tiers. Each entry gains values, city, badge and (if ranked) filled/imputed keys.
    :param entries: list of dict. each has "data" (Snapshot varname -> value string)
    :param metricDefs: list of dict. the tab's metric definitions (key, label, cityKey)
    :param maxMissing: float. see impute
    :return: tuple (tiers: list of list of entry sorted by badge, unranked: list of entry)
    """
    for e in entries:
        e["metrics"] = [{**m, "city": snapshot.parseValue(e["data"].get(m["cityKey"], "")) if m["cityKey"] else None}
                        for m in metricDefs]  # city values come with each school's report
        e["values"] = {m["key"]: snapshot.parseValue(e["data"].get(m["key"], "")) for m in metricDefs}
        e["badge"] = aboveCityShare(e["values"], e["metrics"])
    ranked = [e for e in entries if e["badge"] is not None]
    if not ranked:
        return [], entries
    _kept, filled, imputed = impute([e["values"] for e in ranked], [m["key"] for m in metricDefs], maxMissing)
    for e, f, i in zip(ranked, filled, imputed):
        e["filled"], e["imputed"] = f, i
    fronts = nonDominatedSort([list(f.values()) for f in filled])
    tiers = [sorted((ranked[i] for i in front), key=lambda e: -e["badge"]) for front in fronts]
    return tiers, [e for e in entries if e["badge"] is None]
