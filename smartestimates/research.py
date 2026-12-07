"""Does a signal predict anything? Point-in-time tests against surprises and returns.

Targets attached to a signal panel (one row per as-of date and target):

* ``fwd_surprise``: (actual - consensus at as_of) / scale, for the target's next report.
* ``ret_{h}d``: return from entry to the last price on or before as_of + h calendar days.
* ``event_ret``: return from entry to the day after the report, for reports due within
  ``event_days`` (the "trade before the announcement" use of a predicted surprise).

Entry is the first price strictly after the as-of date: a signal computed from data up
to the end of day T is traded at the next close, never at a price it could not get.

Statistics are cross-sectional (rank IC, quantile spreads, Fama-MacBeth slopes), one value
per group, averaged with Newey-West t-stats. Overlap matters: a target sits in a weekly
panel for months with the same eventual surprise, so weekly ICs are far from independent.
Prefer ``event_sample`` (one row per target, grouped by report season) for surprise and
event-return tests, and ``thin_dates`` (non-overlapping dates) for h-day returns.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .evaluate import newey_west_se
from .prepare import PreparedData
from .schema import TARGET, normalize_keys, object_ids


def one_per_security(panel: pd.DataFrame, prefer=("FQ1", "FY1", "FS1", "FQ2", "FY2")) -> pd.DataFrame:
    """Keep one target per security and date (the nearest period), for return tests."""
    rank = {rp: i for i, rp in enumerate(prefer)}
    p = panel.assign(_r=panel["relative_period"].map(rank).fillna(len(prefer)))
    p = p.sort_values(["as_of", "security_id", "_r"], kind="mergesort").drop_duplicates(["as_of", "security_id"])
    return p.drop(columns="_r").reset_index(drop=True)


def add_forward_surprise(panel: pd.DataFrame, data: PreparedData) -> pd.DataFrame:
    """Adds actual_value, announce_date, days_to_report and fwd_surprise (NaN once reported)."""
    act = data.actuals[TARGET + ["actual_value", "announce_date"]]
    p = normalize_keys(panel.drop(columns=["actual_value", "announce_date"], errors="ignore").copy())
    p = p.merge(act, on=TARGET, how="left")
    future = p["announce_date"] > p["as_of"]
    p["days_to_report"] = (p["announce_date"] - p["as_of"]).dt.days.where(future)
    p["fwd_surprise"] = ((p["actual_value"] - p["consensus_mean"]) / p["level_scale"]).where(future)
    return p


def _price_at(p: pd.DataFrame, prices: pd.DataFrame, date_col: str, direction: str) -> pd.DataFrame:
    """Price and its date for each row: last on/before (backward) or first strictly after (forward)."""
    left = object_ids(p[["security_id", date_col]].reset_index().dropna(subset=[date_col]).sort_values(date_col, kind="mergesort"))
    right = object_ids(prices.rename(columns={"date": "_pdate"}).sort_values("_pdate", kind="mergesort"))
    m = pd.merge_asof(left, right, left_on=date_col, right_on="_pdate", by="security_id",
                      direction=direction, allow_exact_matches=direction == "backward")
    return m.set_index("index")[["price", "_pdate"]].reindex(p.index)


def add_forward_returns(panel: pd.DataFrame, data: PreparedData, horizons=(5, 21, 63),
                        event_days: int = 30, post_days: int = 1) -> pd.DataFrame:
    """Adds ret_{h}d for each horizon and, with announce_date present, event_ret.

    Returns are left empty when the exit falls beyond the security's price history or no
    trade is possible (exit on or before entry). event_ret also needs the report to come
    after the entry day, so the announcement move is inside the return.
    """
    if data.prices is None:
        raise ValueError("forward returns need a prices table")
    p = normalize_keys(panel.copy())
    last_px = p["security_id"].map(data.prices.groupby("security_id")["date"].max())
    entry = _price_at(p, data.prices, "as_of", "forward")
    p["entry_date"] = entry["_pdate"]
    for h in horizons:
        p["_exit"] = p["as_of"] + pd.Timedelta(days=h)
        ex = _price_at(p, data.prices, "_exit", "backward")
        ok = (p["_exit"] <= last_px) & (ex["_pdate"] > entry["_pdate"])
        p[f"ret_{h}d"] = (ex["price"] / entry["price"] - 1).where(ok)
    if "announce_date" in p.columns:
        due = (p["announce_date"] > entry["_pdate"]) & ((p["announce_date"] - p["as_of"]).dt.days <= event_days)
        p["_exit"] = (p["announce_date"] + pd.Timedelta(days=post_days)).where(due)
        ex = _price_at(p, data.prices, "_exit", "backward")
        ok = due & (p["_exit"] <= last_px) & (ex["_pdate"] > entry["_pdate"])
        p["event_ret"] = (ex["price"] / entry["price"] - 1).where(ok)
    return p.drop(columns="_exit", errors="ignore")


def neutralize(panel: pd.DataFrame, cols, by: str = "industry") -> pd.DataFrame:
    """Subtract the per-date group mean (e.g. industry-neutral signals); adds ``{col}_{by}_neutral``."""
    p = panel.copy()
    for c in cols:
        if c in p.columns:
            p[f"{c}_{by}_neutral"] = p[c] - p.groupby(["as_of", by], dropna=True)[c].transform("mean")
    return p


def event_sample(panel: pd.DataFrame, max_days: int = 30, min_days: int = 1) -> pd.DataFrame:
    """One row per target: its last as-of row between ``min_days`` and ``max_days`` before
    the report, with ``season`` = the report's calendar quarter (needs add_forward_surprise)."""
    p = normalize_keys(panel.loc[(panel["days_to_report"] >= min_days) & (panel["days_to_report"] <= max_days)].copy())
    p = p.sort_values("as_of", kind="mergesort").drop_duplicates(TARGET, keep="last").copy()
    p["season"] = p["announce_date"].dt.year.astype(str) + "Q" + p["announce_date"].dt.quarter.astype(str)
    return p.reset_index(drop=True)


def thin_dates(panel: pd.DataFrame, every_days: int) -> pd.DataFrame:
    """Keep as-of dates at least ``every_days`` apart, so h-day returns do not overlap."""
    dates = np.sort(panel["as_of"].unique())
    keep, last = [], None
    for d in dates:
        if last is None or (d - last) >= np.timedelta64(every_days, "D"):
            keep.append(d)
            last = d
    return panel.loc[panel["as_of"].isin(keep)].reset_index(drop=True)


def _per_date(panel: pd.DataFrame, cols: list[str], min_names: int, by: str = "as_of") -> pd.DataFrame:
    d = panel[[by, *cols]].dropna()
    return d.loc[d.groupby(by)[cols[0]].transform("size") >= min_names]


def rank_ic(panel: pd.DataFrame, signal: str, target: str, min_names: int = 10, by: str = "as_of") -> pd.Series:
    """Spearman correlation of signal and target across names, one value per ``by`` group."""
    d = _per_date(panel, [signal, target], min_names, by)
    if d.empty:
        return pd.Series(dtype=float)
    g = d.groupby(by)
    rx, ry = g[signal].rank(), g[target].rank()
    dx = rx - rx.groupby(d[by]).transform("mean")
    dy = ry - ry.groupby(d[by]).transform("mean")
    s = pd.DataFrame({"xy": dx * dy, "xx": dx * dx, "yy": dy * dy, by: d[by]}).groupby(by).sum()
    with np.errstate(invalid="ignore", divide="ignore"):
        return (s["xy"] / np.sqrt(s["xx"] * s["yy"])).replace([np.inf, -np.inf], np.nan).dropna()


def quantile_spread(panel: pd.DataFrame, signal: str, target: str, q: int = 5, min_names: int = 10,
                    by: str = "as_of") -> pd.Series:
    """Mean target of the top signal quantile minus the bottom one, per ``by`` group.

    Ties share a quantile (average ranks), so a mostly-zero signal is not split arbitrarily:
    for a 0/1 flag the spread is "flagged minus the rest". Top and bottom are the highest
    and lowest quantiles that hold names; groups where every name ties are skipped.
    """
    d = _per_date(panel, [signal, target], max(min_names, q), by)
    if d.empty:
        return pd.Series(dtype=float)
    pct = d.groupby(by)[signal].rank(pct=True, method="average")
    d = d.assign(bucket=np.ceil(pct * q).clip(1, q))
    means = d.groupby([by, "bucket"])[target].mean().reset_index()
    ends = means.groupby(by)["bucket"].agg(["min", "max"])
    ends = ends.loc[ends["max"] > ends["min"]]
    m = means.set_index([by, "bucket"])[target]
    hi = m.reindex(list(zip(ends.index, ends["max"]))).to_numpy()
    lo = m.reindex(list(zip(ends.index, ends["min"]))).to_numpy()
    return pd.Series(hi - lo, index=ends.index).dropna()


def fama_macbeth(panel: pd.DataFrame, signals, target: str, min_names: int = 20, lags: int = 1,
                 by: str = "as_of", rank_target: bool = True) -> pd.DataFrame:
    """Per-group regression of the target on cross-sectional signal ranks (scaled to [-0.5, 0.5]).

    The slope of a signal is its effect holding the others fixed: use it to test whether
    a new signal (say ps_firm_skill) adds information beyond known ones (rev_4w, sue).
    The target is ranked too by default: a few extreme surprises (near-zero EPS, a bad
    consensus) would otherwise decide every slope. Set ``rank_target=False`` for slopes in
    the target's own units (e.g. returns).
    """
    cols = [s for s in signals if s in panel.columns]
    d = _per_date(panel, [*cols, target], max(min_names, len(cols) + 3), by)
    if d.empty or not cols:
        return pd.DataFrame(columns=["signal", "slope", "t", "dates"])
    ranks = d.groupby(by)[cols].rank(pct=True) - 0.5
    ys = (d.groupby(by)[target].rank(pct=True) - 0.5) if rank_target else d[target]
    coefs = []
    for date, idx in d.groupby(by).groups.items():
        x = np.column_stack([np.ones(len(idx)), ranks.loc[idx].to_numpy(float)])
        y = ys.loc[idx].to_numpy(float)
        if np.linalg.matrix_rank(x) < x.shape[1]:
            continue
        coefs.append(np.linalg.lstsq(x, y, rcond=None)[0][1:])
    if len(coefs) < 3:
        return pd.DataFrame(columns=["signal", "slope", "t", "dates"])
    c = np.array(coefs)
    rows = []
    for k, name in enumerate(cols):
        se = newey_west_se(c[:, k], lags)
        rows.append({"signal": name, "slope": float(c[:, k].mean()),
                     "t": float(c[:, k].mean() / se) if se > 0 else np.nan, "dates": len(c)})
    return pd.DataFrame(rows)


def _summ(series: pd.Series, lags: int) -> tuple[float, float]:
    if len(series) < 3:
        return float("nan"), float("nan")
    se = newey_west_se(series.to_numpy(), lags)
    return float(series.mean()), float(series.mean() / se) if se > 0 else float("nan")


def signal_report(panel: pd.DataFrame, signals, targets=("fwd_surprise", "event_ret", "ret_21d"),
                  min_names: int = 10, lags: int = 1, q: int = 5, by: str = "as_of") -> pd.DataFrame:
    """Mean rank IC and top-minus-bottom quantile spread per signal and target, with NW t-stats.

    One IC per ``by`` group ("as_of", or "season" on an event_sample). ``lags`` should cover
    the overlap between consecutive groups (0-1 for seasons or thinned dates).
    """
    rows = []
    for t in targets:
        if t not in panel.columns:
            continue
        for s in signals:
            if s not in panel.columns:
                continue
            ic = rank_ic(panel, s, t, min_names, by)
            spread = quantile_spread(panel, s, t, q, min_names, by)
            ic_mean, ic_t = _summ(ic, lags)
            sp_mean, sp_t = _summ(spread, lags)
            used = _per_date(panel, [s, t], min_names, by)
            rows.append({"signal": s, "target": t, "groups": len(ic), "mean_ic": ic_mean, "ic_t": ic_t,
                         "ic_positive_share": float((ic > 0).mean()) if len(ic) else np.nan,
                         "q_spread": sp_mean, "q_spread_t": sp_t,
                         "names_per_group": float(used.groupby(by).size().mean()) if len(used) else np.nan})
    return pd.DataFrame(rows)
