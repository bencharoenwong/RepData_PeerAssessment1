"""Does a signal predict anything? Point-in-time tests against surprises and returns.

Targets attached to a signal panel (one row per as-of date and target):

* ``fwd_surprise``: (actual - consensus at as_of) / scale, for the target's next report.
* ``ret_{h}d``: return from entry to the last price on or before as_of + h calendar days.
* ``event_ret``: return from entry to the close ``post_days`` trading days after the first
  trading day on or after the report (so weekend, holiday and after-close reports are
  inside it), for reports due within ``event_days``: the "trade before the announcement"
  use of a predicted surprise.

Entry is the first price strictly after the as-of date: a signal computed from data up
to the end of day T is traded at the next close, never at a price it could not get.

Statistics are cross-sectional: signals and targets are ranked within each group (date or
report season). Two things make naive t-stats too large:

- **Overlap.** A target sits in a weekly panel for months with the same eventual surprise.
  Use ``event_sample`` (one row per target, grouped by report season) for surprise and
  event-return tests, and ``thin_dates`` (non-overlapping dates) for h-day returns.
- **Persistent firm traits.** If a signal and a target both carry stable firm effects, the
  same firms line up the same way every season. Averaging per-season ICs then counts one
  accident many times.

``ic_t`` and ``panel_regression`` therefore pool the ranked observations and cluster standard
errors two ways, by security and by group, with min(clusters) - 1 degrees of freedom.
``ic_t_groups`` (Newey-West across per-group ICs) is kept for reference only.

``signal_tests`` runs the standard battery; the command line and the study both use it.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .evaluate import clustered_ols, newey_west_se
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
        ex = _price_after_report(p.loc[due.fillna(False).to_numpy()], data.prices, post_days).reindex(p.index)
        ok = due & ex["_pdate"].notna() & (ex["_pdate"] > entry["_pdate"])
        p["event_ret"] = (ex["price"] / entry["price"] - 1).where(ok)
    return p.drop(columns="_exit", errors="ignore")


def _price_after_report(p: pd.DataFrame, prices: pd.DataFrame, post_days: int) -> pd.DataFrame:
    """Close ``post_days`` trading days after the first trading day on or after each report."""
    out = pd.DataFrame(index=p.index, columns=["price", "_pdate"]).astype({"price": float, "_pdate": "datetime64[ns]"})
    if p.empty:
        return out
    px = object_ids(prices.sort_values(["security_id", "date"], kind="mergesort").reset_index(drop=True))
    px["seq"] = px.groupby("security_id", sort=False).cumcount()
    left = object_ids(p[["security_id", "announce_date"]].reset_index().sort_values("announce_date", kind="mergesort"))
    first = pd.merge_asof(left, px[["security_id", "date", "seq"]].sort_values("date", kind="mergesort"),
                          left_on="announce_date", right_on="date", by="security_id", direction="forward")
    first = first.dropna(subset=["seq"])
    first["seq"] = first["seq"].astype(np.int64) + post_days
    hit = first.merge(px[["security_id", "seq", "price", "date"]].rename(columns={"date": "_pdate"}),
                      on=["security_id", "seq"], how="inner")
    out.loc[hit["index"].to_numpy(), "price"] = hit["price"].to_numpy(float)
    out.loc[hit["index"].to_numpy(), "_pdate"] = hit["_pdate"].to_numpy()
    return out


def neutralize(panel: pd.DataFrame, cols, by: str = "industry") -> pd.DataFrame:
    """Subtract the per-date group mean (e.g. industry-neutral signals); adds ``{col}_{by}_neutral``."""
    p = panel.copy()
    for c in cols:
        if c in p.columns:
            p[f"{c}_{by}_neutral"] = p[c] - p.groupby(["as_of", by], dropna=True)[c].transform("mean")
    return p


def event_sample(panel: pd.DataFrame, max_days: int = 30, min_days: int = 1, tradable: bool = False) -> pd.DataFrame:
    """One row per target: its last as-of row between ``min_days`` and ``max_days`` before
    the report, with ``season`` = the report's calendar quarter (needs add_forward_surprise).

    ``tradable``: only rows whose entry (next close) comes before the report day, i.e. where
    a trade before the announcement was possible (needs add_forward_returns). Use it for
    event returns: the last weekly date before a Monday report enters on the report day.
    """
    keep = (panel["days_to_report"] >= min_days) & (panel["days_to_report"] <= max_days)
    if tradable:
        keep &= panel["entry_date"] < panel["announce_date"]
    p = normalize_keys(panel.loc[keep].copy())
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


def _per_date(panel: pd.DataFrame, cols: list[str], min_names: int, by: str = "as_of",
              extra: tuple[str, ...] = ()) -> pd.DataFrame:
    d = panel[[by, *cols, *[c for c in extra if c not in cols and c != by]]].dropna(subset=[by, *cols])
    return d.loc[d.groupby(by)[cols[0]].transform("size") >= min_names]


def _centred_ranks(d: pd.DataFrame, cols: list[str], by: str) -> pd.DataFrame:
    return d.groupby(by)[cols].rank(pct=True) - 0.5


def pooled_rank_test(panel: pd.DataFrame, signal: str, target: str, min_names: int = 10, by: str = "as_of",
                     cluster: str = "security_id") -> tuple[float, float, int]:
    """Slope of the target's within-group rank on the signal's (about the rank IC), and its
    t-stat clustered by ``cluster`` and by group (by group only if the panel has no
    ``cluster`` column). Returns (slope, t, degrees of freedom)."""
    extra = (cluster,) if cluster in panel.columns else ()
    d = _per_date(panel, [signal, target], min_names, by, extra=extra)
    if len(d) < 10 or d[by].nunique() < 3:
        return float("nan"), float("nan"), 0
    r = _centred_ranks(d, [signal, target], by)
    x = r[signal].to_numpy(float)
    if not np.any(x != 0):
        return float("nan"), float("nan"), 0
    groups = [d[cluster].to_numpy(), d[by].to_numpy()] if extra else [d[by].to_numpy()]
    beta, se, dof = clustered_ols(r[target].to_numpy(float), x[:, None], groups)
    return float(beta[0]), float(beta[0] / se[0]) if se[0] > 0 else float("nan"), dof


def panel_regression(panel: pd.DataFrame, signals, target: str, min_names: int = 20, by: str = "as_of",
                     cluster: str = "security_id", rank_target: bool = True) -> pd.DataFrame:
    """Pooled regression of the target on within-group signal ranks, clustered by security and group.

    The slope of a signal is its effect holding the others fixed: whether a new signal (say
    ps_firm_skill) adds information beyond known ones (rev_4w, sue). The target is ranked
    within group too by default, so a few extreme surprises cannot decide the slopes.
    """
    cols = [s for s in signals if s in panel.columns]
    extra = (cluster,) if cluster in panel.columns else ()
    d = _per_date(panel, [*cols, target], max(min_names, len(cols) + 3), by, extra=extra)
    if d.empty or not cols or d[by].nunique() < 3:
        return pd.DataFrame(columns=["signal", "slope", "t", "dof", "n"])
    x = _centred_ranks(d, cols, by).to_numpy(float)
    y = (_centred_ranks(d, [target], by)[target] if rank_target else d[target]).to_numpy(float)
    x = np.column_stack([np.ones(len(d)), x])
    groups = [d[cluster].to_numpy(), d[by].to_numpy()] if extra else [d[by].to_numpy()]
    beta, se, dof = clustered_ols(y, x, groups)
    return pd.DataFrame({"signal": cols, "slope": beta[1:], "t": beta[1:] / np.where(se[1:] > 0, se[1:], np.nan),
                         "dof": dof, "n": len(d)})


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


def _summ(series: pd.Series, lags: int) -> tuple[float, float]:
    if len(series) < 3:
        return float("nan"), float("nan")
    se = newey_west_se(series.to_numpy(), lags)
    return float(series.mean()), float(series.mean() / se) if se > 0 else float("nan")


def signal_report(panel: pd.DataFrame, signals, targets=("fwd_surprise", "event_ret", "ret_21d"),
                  min_names: int = 10, lags: int = 1, q: int = 5, by: str = "as_of",
                  cluster: str = "security_id") -> pd.DataFrame:
    """Rank IC and top-minus-bottom quantile spread per signal and target.

    ``mean_ic``: average of per-group ICs (``by`` = "as_of", or "season" on an event_sample).
    ``ic_t``: t-stat of the pooled rank slope clustered by security and group (use this).
    ``ic_t_groups`` / ``q_spread_t``: Newey-West across groups, which assumes the groups are
    independent; ``lags`` should cover their overlap.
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
            ic_mean, ic_t_groups = _summ(ic, lags)
            sp_mean, sp_t = _summ(spread, lags)
            _, ic_t, dof = pooled_rank_test(panel, s, t, min_names, by, cluster)
            used = _per_date(panel, [s, t], min_names, by)
            rows.append({"signal": s, "target": t, "groups": len(ic), "mean_ic": ic_mean, "ic_t": ic_t,
                         "ic_t_dof": dof, "ic_t_groups": ic_t_groups,
                         "ic_positive_share": float((ic > 0).mean()) if len(ic) else np.nan,
                         "q_spread": sp_mean, "q_spread_t": sp_t,
                         "names_per_group": float(used.groupby(by).size().mean()) if len(used) else np.nan})
    return pd.DataFrame(rows)


# Joint regressions run by default, each wherever its signals exist: does skill weighting
# add to recency, through which part, and which consensus signals carry their own information.
DEFAULT_REGRESSIONS = {
    "skill": ["ps_recency", "ps_skill", "rev_4w", "sue", "peer_sue"],
    "skill_parts": ["ps_recency", "ps_industry_skill", "ps_firm_skill", "rev_4w", "sue", "peer_sue"],
    "consensus": ["rev_4w", "breadth", "dispersion", "sue", "peer_sue"],
}


def signal_tests(sig: pd.DataFrame, data: PreparedData, signals=None, horizons=(5, 21, 63), event_days: int = 30,
                 regressions: dict | None = None) -> dict[str, pd.DataFrame]:
    """The standard battery of tests on a signal panel (the output of ``build_signals``).

    Returns up to three tables:

    * ``events``: ICs with the next surprise (event sample, one row per target, by report
      season) and with the announcement return (tradable event sample; needs prices).
    * ``regressions``: what each signal adds next to others (``panel_regression`` on the
      event sample, for each model in ``regressions`` whose signals all exist).
    * ``returns``: ICs with h-day returns, raw and industry-neutral, on dates h days apart
      (needs prices).

    One stock, one target (the nearest period) per date. t-stats are clustered by security
    and by season or date. The command line and the robustness study both call this.
    """
    from .signals import SIGNALS

    names = [s for s in (signals or SIGNALS) if s in sig.columns]
    one = one_per_security(add_forward_surprise(sig, data))
    if data.prices is not None:
        one = add_forward_returns(one, data, horizons=horizons, event_days=event_days)
    out: dict[str, pd.DataFrame] = {}
    events = event_sample(one, max_days=event_days)
    if len(events):
        reports = [signal_report(events, names, targets=("fwd_surprise",), by="season")]
        if "event_ret" in one.columns:
            reports.append(signal_report(event_sample(one, max_days=event_days, tradable=True), names,
                                         targets=("event_ret",), by="season"))
        out["events"] = pd.concat(reports, ignore_index=True)
        models = regressions if regressions is not None else DEFAULT_REGRESSIONS
        regs = [panel_regression(events, cols, "fwd_surprise", by="season").assign(model=name)
                for name, cols in models.items() if all(c in events.columns for c in cols)]
        if regs:
            out["regressions"] = pd.concat(regs, ignore_index=True)
    rets = [f"ret_{h}d" for h in horizons if f"ret_{h}d" in one.columns]
    if rets:
        one = neutralize(one, rets)
        out["returns"] = pd.concat(
            [signal_report(thin_dates(one, h), names, targets=(f"ret_{h}d", f"ret_{h}d_industry_neutral"))
             for h in horizons if f"ret_{h}d" in one.columns], ignore_index=True)
    return out
