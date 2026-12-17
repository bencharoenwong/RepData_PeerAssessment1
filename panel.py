"""
Cross-sectional (panel) steps that need many filings at once.

  simple_similarity    [LP p.14]  Sim_Simple = (c_max - c) / c_max. [OURS] c_max is the
                                  maximum c in the panel passed in.
  winsorize            [LP p.15]  at the 1st/99th percentiles.
  quintiles            [LP p.16]  quintile breakpoints from the PRIOR period's
                                  cross-section; quintile 1 = biggest changers (lowest
                                  similarity). LP says "prior month" in the text and
                                  "prior year" in table notes; `period` is a parameter.
  length_adjusted      [BT App. B] Score = Rawscore - fitted, where Rawscore = 1 - cosine
                                  and fitted comes from one pooled OLS of Rawscore on
                                  Length, Length^2..Length^5 (Length = current words).
                                  [OURS] BT use tf-idf cosine with Porter stemming; we
                                  apply their adjustment to the LP term-frequency cosine.

These need a broad cross-section (hundreds of firms per period) to mean anything;
on a handful of firms they run but the ranks are not informative.
"""

import math


def _clean(xs):
    return [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]


def _pct(sorted_xs, q):
    if not sorted_xs:
        return float("nan")
    k = (len(sorted_xs) - 1) * q
    f, c = math.floor(k), math.ceil(k)
    return sorted_xs[f] + (sorted_xs[c] - sorted_xs[f]) * (k - f)


def simple_similarity(rows, key="simple_c", out="sim_simple"):
    cs = _clean([r.get(key) for r in rows])
    cmax = max(cs) if cs else float("nan")
    for r in rows:
        c = r.get(key)
        r[out] = (cmax - c) / cmax if c is not None and cmax and not math.isnan(c) else float("nan")
    return rows


def winsorize(rows, key, lo=0.01, hi=0.99):
    xs = sorted(_clean([r.get(key) for r in rows]))
    a, b = _pct(xs, lo), _pct(xs, hi)
    for r in rows:
        x = r.get(key)
        if x is not None and not (isinstance(x, float) and math.isnan(x)):
            r[key + "_w"] = min(max(x, a), b)
    return rows


def quintiles(rows, key, period="year", date_key="filed"):
    """Assign quintile 1..5 using the previous period's breakpoints."""
    cut = 4 if period == "year" else 7          # 'YYYY' or 'YYYY-MM'
    by_period = {}
    for r in rows:
        by_period.setdefault(r[date_key][:cut], []).append(r)
    keys = sorted(by_period)
    for i, p in enumerate(keys):
        if i == 0:
            continue
        prior = sorted(_clean([r.get(key) for r in by_period[keys[i - 1]]]))
        if len(prior) < 5:
            continue
        bps = [_pct(prior, q) for q in (0.2, 0.4, 0.6, 0.8)]
        for r in by_period[p]:
            x = r.get(key)
            if x is None or (isinstance(x, float) and math.isnan(x)):
                continue
            r[key + "_q"] = 1 + sum(x > b for b in bps)
    return rows


def _ols(X, y):
    """Least squares via normal equations (small k)."""
    k = len(X[0])
    A = [[sum(X[n][i] * X[n][j] for n in range(len(X))) for j in range(k)] for i in range(k)]
    v = [sum(X[n][i] * y[n] for n in range(len(X))) for i in range(k)]
    for i in range(k):                                     # Gauss-Jordan
        p = max(range(i, k), key=lambda r: abs(A[r][i]))
        A[i], A[p], v[i], v[p] = A[p], A[i], v[p], v[i]
        piv = A[i][i] or 1e-12
        A[i] = [a / piv for a in A[i]]
        v[i] /= piv
        for r in range(k):
            if r != i:
                f = A[r][i]
                A[r] = [a - f * b for a, b in zip(A[r], A[i])]
                v[r] -= f * v[i]
    return v


def length_adjusted(rows, cos_key="cosine", len_key="words_new", out="bt_score"):
    data = [r for r in rows if _clean([r.get(cos_key), r.get(len_key)]) == [r.get(cos_key), r.get(len_key)]]
    if len(data) < 10:
        return rows
    scale = max(r[len_key] for r in data) or 1          # scale for numerical stability
    X = [[(r[len_key] / scale) ** p for p in range(6)] for r in data]
    y = [1 - r[cos_key] for r in data]
    beta = _ols(X, y)
    for r, x, yy in zip(data, X, y):
        r[out] = yy - sum(b * xi for b, xi in zip(beta, x))
    return rows
