"""Trading signals from earnings expectations, point-in-time.

Input is a panel with one row per (as_of, security_id, period_type, period_end), either:

* ``SmartEstimateEngine.run(dates).summary``: broker detail is available; or
* ``consensus_panel(data, dates)``: built from vendor consensus history alone (e.g.
  TRESUMPER or WRDS statsum), for when broker detail or StarMine tables are missing.

``build_signals`` adds every signal the panel's columns support (see ``SIGNALS``). Signals
are divided by the level scale the engine uses, so they compare across firms. Each value at
as-of date T uses only data available at T: lagged values come from the panel's own
earlier rows, and reported surprises only count from the day after the announcement.

Industry signals use leave-one-out means: a firm's industry signal never contains its
own value, so "industry" and "firm" parts can be tested separately.
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from .config import EngineConfig
from .prepare import PreparedData
from .schema import TARGET, as_of_day, normalize_keys, object_ids
from .snapshot import label_relative_periods

KEYS = TARGET + ["as_of"]

SIGNALS = {
    # need broker detail (engine summary)
    "ps": "predicted surprise: (smart estimate - consensus) / scale",
    "ps_accuracy": "same with one skill per broker (StarMine-like weighting)",
    "ps_recency": "(recency-weighted mean - consensus) / scale: the part of ps that needs no skill",
    "ps_skill": "ps - ps_recency: what skill weighting adds to the smart estimate",
    "ps_industry": "industry part of the decomposed adjustment (recency and skill): brokers' sector call",
    "ps_firm": "firm-specific part of the decomposed adjustment (recency and skill): brokers' stock call",
    "ps_industry_skill": "what industry-skill weighting adds (ps_skill = ps_industry_skill + ps_firm_skill)",
    "ps_firm_skill": "what firm-skill weighting adds",
    "ps_clean": "(filtered mean - consensus) / scale: effect of dropping stale, clustered and outlier estimates",
    "smart_rev_4w": "smart-estimate revision over 4 weeks / scale",
    "cluster_30d": "direction of a revision cluster in the last 30 days (+1 / -1 / 0)",
    # consensus history is enough
    "rev_4w": "consensus revision over 4 weeks / scale",
    "rev_13w": "consensus revision over 13 weeks / scale",
    "ind_rev_4w": "industry peers' mean 4-week revision (leave-one-out)",
    "firm_rev_4w": "rev_4w minus ind_rev_4w: the firm-specific revision",
    "breadth": "(upward - downward revisions) / number of estimates, last month",
    "dispersion": "consensus standard deviation / scale (disagreement)",
    "coverage_chg": "change in the number of estimates over 13 weeks, relative",
    "fy_growth": "(FY2 - FY1 consensus) / FY1 scale: expected growth",
    "sue": "last reported surprise / scale (post-earnings drift)",
    "peer_sue": "industry peers' mean surprise reported in the last 45 days (leave-one-out)",
    # vendor benchmark (TRESMARTSUMPER), when loaded with attach_vendor_smart
    "vendor_ps": "vendor SmartEstimate - consensus, / scale",
}


def _level_scale(panel: pd.DataFrame, data: PreparedData, center: pd.Series, config: EngineConfig) -> np.ndarray:
    """The engine's level scale: max(|center|, floor_frac x trailing |actual|, vol_mult x trailing |change|)."""
    sc = config.scale
    left = panel[["as_of", "security_id", "period_type"]].reset_index().sort_values("as_of", kind="mergesort")
    lv = data.levels.rename(columns={"available_date": "level_date"})
    m = pd.merge_asof(left, lv, left_on="as_of", right_on="level_date", by=["security_id", "period_type"],
                      direction="backward").set_index("index").reindex(panel.index)
    floor = np.maximum(sc.floor_frac * m["trailing_abs"].fillna(0.0).to_numpy(),
                       sc.vol_mult * m["trailing_vol"].fillna(0.0).to_numpy())
    return np.maximum(np.maximum(center.abs().to_numpy(float), floor), sc.abs_floor)


def history_dates(dates, lookback_days: int = 400, freq: str = "W-FRI") -> pd.DatetimeIndex:
    """The requested dates plus a grid over the ``lookback_days`` before them.

    Signals read their own history (revisions compare with the panel 4 and 13 weeks back;
    surprises use the panel's last consensus before each report), so a panel for one
    production date must be built over this grid; keep only the requested dates afterwards.
    """
    d = pd.DatetimeIndex(sorted({as_of_day(x) for x in dates}))
    return d.union(pd.date_range(d.min() - pd.Timedelta(days=lookback_days), d.max(), freq=freq))


def _ranges(lo: np.ndarray, hi: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Row index and position for every integer in [lo, hi) per row (vectorised ranges)."""
    n = np.clip(hi - lo, 0, None)
    rows = np.repeat(np.arange(len(n)), n)
    pos = np.repeat(lo, n) + np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    return rows, pos


def consensus_panel(data: PreparedData, dates, config: EngineConfig | None = None,
                    max_staleness_days: int | None = None, lookback_days: int = 400) -> pd.DataFrame:
    """Vendor consensus as it stood at each date, one row per unreported target.

    The row used at date T is the target's latest consensus row published on or before T,
    while it is valid: until its ``valid_to``, or, without one, until replaced (or for
    ``max_staleness_days`` if given). Snapshot tables say how long a row stands through
    their mapping: WRDS statsum (monthly) maps valid_to = statistics date + 45 days, and
    TRESUMPER maps its expiry date. The rule is never inferred from the data, since the
    data seen at a date can differ from the full history.

    Columns follow the engine summary (consensus_mean, consensus_median, consensus_std,
    n_estimates, ...), so ``build_signals`` treats both sources the same way;
    consensus_date is the row's date.
    """
    cfg = config or data.config
    cons = data.consensus
    if cons is None or cons.empty:
        raise ValueError("no consensus history in the prepared data (load a 'consensus' table)")
    grid_dates = pd.DatetimeIndex(sorted({as_of_day(d) for d in dates}))

    # Date grid per target, only over the span where the target can be alive.
    span = cons.groupby(TARGET, sort=False).agg(first=("as_of", "min"), last=("as_of", "max"),
                                                announce=("announce_date", "first")).reset_index()
    end = span["last"] + pd.Timedelta(days=lookback_days)
    end = end.where(span["announce"].isna() | (span["announce"] > end), span["announce"])
    cap = span["period_end"] + pd.Timedelta(days=cfg.filters.max_unreported_days)
    end = end.where(end <= cap, cap)
    lo = grid_dates.searchsorted(span["first"].to_numpy(), side="left")
    hi = grid_dates.searchsorted(end.to_numpy(), side="right")
    rows, pos = _ranges(lo, hi)
    grid = object_ids(span.iloc[rows][TARGET].reset_index(drop=True))
    grid["as_of"] = grid_dates[pos]

    right = cons.rename(columns={"as_of": "consensus_date"}).sort_values("consensus_date", kind="mergesort")
    p = pd.merge_asof(grid.sort_values("as_of", kind="mergesort"), right, left_on="as_of",
                      right_on="consensus_date", by=TARGET, direction="backward")
    age = (p["as_of"] - p["consensus_date"]).dt.days
    fresh = p["valid_to"].isna() & (age <= max_staleness_days if max_staleness_days is not None else True)
    alive = (p["consensus_date"].notna()
             & ((p["valid_to"] > p["as_of"]) | fresh)
             & (p["announce_date"].isna() | (p["announce_date"] > p["as_of"]))
             & (p["period_end"] >= p["as_of"] - pd.Timedelta(days=cfg.filters.max_unreported_days)))
    p = p.loc[alive.to_numpy()].reset_index(drop=True)
    p = p.rename(columns={"mean": "consensus_mean", "median": "consensus_median", "std": "consensus_std",
                          "high": "consensus_high", "low": "consensus_low"})
    center = p["consensus_median"].where(p["consensus_median"].notna(), p["consensus_mean"])
    p["level_scale"] = _level_scale(p, data, center, cfg) if len(p) else np.array([], dtype=float)
    p["relative_period"] = label_relative_periods(p) if len(p) else np.array([], dtype=object)
    keep = ["as_of", *TARGET, "relative_period", "industry", "consensus_date", "consensus_mean", "consensus_median",
            "consensus_std", "consensus_high", "consensus_low", "n_estimates", "n_up", "n_down", "currency", "level_scale"]
    return p[keep].sort_values(["as_of", *TARGET], kind="mergesort").reset_index(drop=True)


def attach_vendor_smart(panel: pd.DataFrame, vendor_at: pd.DataFrame, smart_col: str = "smart") -> pd.DataFrame:
    """Add the vendor's SmartEstimate (e.g. TRESMARTSUMPER via compare.reference_as_of) as ``vendor_smart``."""
    v = normalize_keys(vendor_at[KEYS + [smart_col]].rename(columns={smart_col: "vendor_smart"})
                       .drop_duplicates(KEYS, keep="last").copy())
    p = normalize_keys(panel.drop(columns=["vendor_smart"], errors="ignore").copy())
    return p.merge(v, on=KEYS, how="left")


def _lagged(p: pd.DataFrame, col: str, days: int, tolerance_days: int) -> pd.Series:
    """``col`` for the same target as it stood ``days`` before each as_of (within a tolerance)."""
    left = p[TARGET + ["as_of"]].assign(_t=p["as_of"] - pd.Timedelta(days=days)).reset_index()
    right = p[TARGET + ["as_of", col]].rename(columns={"as_of": "_t", col: "_lag"})
    m = pd.merge_asof(left.sort_values("_t", kind="mergesort"), right.sort_values("_t", kind="mergesort"),
                      on="_t", by=TARGET, direction="backward", tolerance=pd.Timedelta(days=tolerance_days))
    return m.set_index("index")["_lag"].reindex(p.index)


def last_surprise(p: pd.DataFrame, data: PreparedData, max_gap_days: int = 31, carry_days: int = 120) -> pd.DataFrame:
    """Each security's latest reported surprise (sue) and the date it became public (sue_date).

    The surprise is the actual vs the panel's own last consensus before the announcement
    (if that consensus is at most ``max_gap_days`` old), usable from the day after.
    """
    act = data.actuals[TARGET + ["actual_value", "announce_date"]]
    m = p[TARGET + ["as_of", "consensus_mean", "level_scale"]].merge(act, on=TARGET)
    m = m.loc[m["as_of"] < m["announce_date"]].sort_values("as_of", kind="mergesort").drop_duplicates(TARGET, keep="last")
    m = m.loc[(m["announce_date"] - m["as_of"]).dt.days <= max_gap_days]
    m["sue"] = (m["actual_value"] - m["consensus_mean"]) / m["level_scale"]
    m["sue_date"] = m["announce_date"] + pd.Timedelta(days=data.config.skill.actual_lag_days)
    right = m[["security_id", "period_type", "sue_date", "sue"]].sort_values("sue_date", kind="mergesort")
    right = right.drop_duplicates(["security_id", "period_type", "sue_date"], keep="last")
    left = p[["security_id", "period_type", "as_of"]].reset_index().sort_values("as_of", kind="mergesort")
    out = pd.merge_asof(left, right, left_on="as_of", right_on="sue_date", by=["security_id", "period_type"],
                        direction="backward", tolerance=pd.Timedelta(days=carry_days))
    return out.set_index("index")[["sue", "sue_date"]].reindex(p.index)


def _leave_one_out(values: pd.Series, groups: list[pd.Series], min_peers: int) -> pd.Series:
    """Mean of ``values`` over the other members of each group (NaN with fewer than min_peers)."""
    ok = values.notna()
    v = values.fillna(0.0)
    s = v.groupby(groups, sort=False, dropna=True).transform("sum")
    n = ok.astype(float).groupby(groups, sort=False, dropna=True).transform("sum")
    s, n = s - v, n - ok.astype(float)
    return (s / n).where(n >= min_peers)


def build_signals(panel: pd.DataFrame, data: PreparedData, revision_weeks=(4, 13), peer_days: int = 45,
                  min_peers: int = 2) -> pd.DataFrame:
    """Add every signal in ``SIGNALS`` that the panel's columns support.

    The panel must hold history, not just the dates of interest: build it over
    ``history_dates(dates)`` and keep the dates you need afterwards.
    """
    p = normalize_keys(panel.reset_index(drop=True).copy())
    if p.empty:
        return p
    if p["as_of"].nunique() < 2:
        warnings.warn("build_signals got a panel with a single date: revisions and surprises need the panel's "
                      "history and will be empty. Build the panel over history_dates(dates).", stacklevel=2)
    s = p["level_scale"].astype(float)
    has = lambda *cols: all(c in p.columns for c in cols)
    if has("smart_estimate"):
        p["ps"] = (p["smart_estimate"] - p["consensus_mean"]) / s
    if has("est_accuracy"):
        p["ps_accuracy"] = (p["est_accuracy"] - p["consensus_mean"]) / s
    if has("est_recency"):
        p["ps_recency"] = (p["est_recency"] - p["consensus_mean"]) / s
        if "ps" in p.columns:
            p["ps_skill"] = p["ps"] - p["ps_recency"]
    if has("industry_adj", "firm_adj"):
        p["ps_industry"] = p["industry_adj"] / s
        p["ps_firm"] = p["firm_adj"] / s
    if has("industry_adj", "industry_adj_recency", "firm_adj", "firm_adj_recency"):
        p["ps_industry_skill"] = (p["industry_adj"] - p["industry_adj_recency"]) / s
        p["ps_firm_skill"] = (p["firm_adj"] - p["firm_adj_recency"]) / s
    if has("filtered_mean"):
        p["ps_clean"] = (p["filtered_mean"] - p["consensus_mean"]) / s
    if has("vendor_smart"):
        p["vendor_ps"] = (p["vendor_smart"] - p["consensus_mean"]) / s
    if has("consensus_std"):
        p["dispersion"] = p["consensus_std"] / s
    n = p["n_estimates"].astype(float).clip(lower=1) if has("n_estimates") else None
    if has("n_up_30d", "n_down_30d") and n is not None:
        p["breadth"] = (p["n_up_30d"] - p["n_down_30d"]) / n
    elif has("n_up", "n_down") and n is not None:
        p["breadth"] = (p["n_up"] - p["n_down"]) / n
    if has("cluster_direction", "cluster_start"):
        recent = ((p["as_of"] - p["cluster_start"]).dt.days <= 30).fillna(False)
        p["cluster_30d"] = np.where(recent, p["cluster_direction"].fillna(0.0), 0.0)
    same_units = pd.Series(True, index=p.index)
    for w in revision_weeks:
        tol = max(7, w * 7 // 2)
        if "currency" in p.columns and p["currency"].notna().any():
            lag_cur = _lagged(p, "currency", 7 * w, tol)
            same_units = p["currency"].isna() | lag_cur.isna() | (p["currency"] == lag_cur)
        p[f"rev_{w}w"] = ((p["consensus_mean"] - _lagged(p, "consensus_mean", 7 * w, tol)) / s).where(same_units)
        if has("smart_estimate") and w == revision_weeks[0]:
            p[f"smart_rev_{w}w"] = (p["smart_estimate"] - _lagged(p, "smart_estimate", 7 * w, tol)) / s
    if n is not None and revision_weeks:
        w = revision_weeks[-1]
        lag = _lagged(p, "n_estimates", 7 * w, max(7, w * 7 // 2)).astype(float)
        p["coverage_chg"] = (p["n_estimates"].astype(float) - lag) / lag.clip(lower=1)
    if (p["period_type"] == "FY").any():
        fy = p.loc[p["period_type"] == "FY"]
        wide = fy.pivot_table(index=["as_of", "security_id"], columns="relative_period", values="consensus_mean",
                              aggfunc="first")
        sc1 = fy.loc[fy["relative_period"] == "FY1"].drop_duplicates(["as_of", "security_id"]).set_index(
            ["as_of", "security_id"])["level_scale"]
        if {"FY1", "FY2"} <= set(wide.columns):
            growth = ((wide["FY2"] - wide["FY1"]) / sc1.reindex(wide.index)).rename("fy_growth")
            p = p.merge(growth.reset_index(), on=["as_of", "security_id"], how="left")

    # --- surprises: own (post-earnings drift) and industry peers' (information transfer) ---
    p[["sue", "sue_date"]] = last_surprise(p, data)
    if "industry" in p.columns:
        first_rev = f"rev_{revision_weeks[0]}w" if revision_weeks else None
        if first_rev in p.columns:
            ind = _leave_one_out(p[first_rev], [p["as_of"], p["industry"], p["relative_period"]], min_peers)
            p[f"ind_{first_rev}"] = ind
            p[f"firm_{first_rev}"] = p[first_rev] - ind
        sec = p.drop_duplicates(["as_of", "security_id", "period_type"])[
            ["as_of", "security_id", "period_type", "industry", "sue", "sue_date"]].copy()
        recent = (sec["as_of"] - sec["sue_date"]).dt.days <= peer_days
        sec["peer_sue"] = _leave_one_out(sec["sue"].where(recent),
                                         [sec["as_of"], sec["industry"], sec["period_type"]], min_peers)
        p = p.merge(sec[["as_of", "security_id", "period_type", "peer_sue"]],
                    on=["as_of", "security_id", "period_type"], how="left")
    return p
