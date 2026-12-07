"""Point-in-time selection: which estimate of each estimator counts at an as-of date, and why not.

The same functions serve production (one as-of date for every target) and skill
measurement (a different as-of date per target), so the rules cannot drift apart.

Exclusion reasons, in the order they are checked: vendor, stopped, age, cluster, outlier.
The last three match the exclusion notes in LSEG's StarMine SmartEstimate tables.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import EngineConfig
from .prepare import PreparedData
from .schema import TARGET, as_of_day

GROUP = TARGET + ["as_of"]
REASONS = ("vendor", "stopped", "age", "cluster", "outlier")
_EPOCH = np.datetime64("1970-01-01", "ns")
_DAY = np.timedelta64(1, "D")

_RECORD_COLS = [
    "estimator_id", "broker_id", "analyst_id", "value", "prev_value", "estimate_date",
    "available_date", "vendor_excluded", "row_id",
]
_EVENT_COLS = ["estimator_id", "estimate_date", "value", "prev_value"]


def _days(values) -> np.ndarray:
    return ((np.asarray(values, dtype="datetime64[ns]") - _EPOCH) // _DAY).astype(np.int64)


def candidates_at(data: PreparedData, as_of, config: EngineConfig) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Latest record per (target, estimator) visible at ``as_of``, for targets not yet reported.

    Also returns the updates inside the age window (revision events for cluster detection;
    an older cluster could only exclude estimates that are already too old).
    """
    f = config.filters
    tau = as_of_day(as_of)
    est = data.estimates
    avail = est["available_date"].to_numpy()
    lo = np.searchsorted(avail, (tau - pd.Timedelta(days=f.consensus_max_age_days)).to_datetime64(), side="left")
    hi = np.searchsorted(avail, tau.to_datetime64(), side="right")
    window = est.iloc[lo:hi]
    alive = (window["announce_date"].isna() | (window["announce_date"] > tau)) & (
        window["period_end"] >= tau - pd.Timedelta(days=f.max_unreported_days)
    )
    window = window.loc[alive.to_numpy()]
    latest = window.drop_duplicates(TARGET + ["estimator_id"], keep="last")
    cand = latest[TARGET + _RECORD_COLS + ["industry", "period_bucket"]].assign(as_of=tau).reset_index(drop=True)
    recent = window["available_date"] >= tau - pd.Timedelta(days=f.max_age_days)
    events = window.loc[recent.to_numpy(), TARGET + _EVENT_COLS].assign(as_of=tau)
    return cand, events


def candidates_for_points(data: PreparedData, points: pd.DataFrame, config: EngineConfig) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Like :func:`candidates_at`, but each target has its own as-of date.

    ``points`` holds TARGET + ``as_of`` plus any extra columns to carry along.
    """
    f = config.filters
    est = data.estimates
    pairs = est[TARGET + ["estimator_id"]].drop_duplicates()
    left = points.merge(pairs, on=TARGET, how="inner").sort_values("as_of", kind="mergesort")
    cand = pd.merge_asof(
        left, est[TARGET + _RECORD_COLS], left_on="as_of", right_on="available_date",
        by=TARGET + ["estimator_id"], direction="backward",
    )
    cand = cand[cand["value"].notna()].reset_index(drop=True)
    ev = points[GROUP].merge(est[TARGET + _EVENT_COLS + ["available_date"]], on=TARGET)
    in_window = (ev["available_date"] <= ev["as_of"]) & (
        ev["available_date"] >= ev["as_of"] - pd.Timedelta(days=f.max_age_days)
    )
    events = ev.loc[in_window.to_numpy(), GROUP + _EVENT_COLS].reset_index(drop=True)
    return cand, events


# --- exclusion rules ------------------------------------------------------------------


def _vendor_window(c: pd.DataFrame, excl: pd.DataFrame | None) -> np.ndarray:
    hit = np.zeros(len(c), dtype=bool)
    if excl is None or not len(excl):
        return hit
    m = c[["_i"] + TARGET + ["broker_id", "estimate_date", "as_of"]].merge(
        excl, on=TARGET + ["broker_id", "estimate_date"]
    )
    active = (m["exclude_start"] <= m["as_of"]) & (m["exclude_end"].isna() | (m["as_of"] < m["exclude_end"]))
    hit[m.loc[active.to_numpy(), "_i"].to_numpy()] = True
    return hit


def _stopped(c: pd.DataFrame, stops: pd.DataFrame | None) -> np.ndarray:
    """A stop excludes estimates made before it from its start onward, and any estimate while active."""
    hit = np.zeros(len(c), dtype=bool)
    if stops is None or not len(stops):
        return hit
    m = c[["_i", "security_id", "broker_id", "period_type", "period_end", "estimate_date", "as_of"]].merge(
        stops, on=["security_id", "broker_id"], suffixes=("", "_stop")
    )
    if m.empty:
        return hit
    same_period = m["period_end_stop"].isna() | (
        (m["period_type_stop"].isna() | (m["period_type_stop"] == m["period_type"]))
        & (m["period_end_stop"] == m["period_end"])
    )
    active = (m["stop_start"] <= m["as_of"]) & (
        (m["estimate_date"] < m["stop_start"]) | (m["stop_end"].notna() & (m["as_of"] < m["stop_end"]))
    )
    hit[m.loc[(same_period & active).to_numpy(), "_i"].to_numpy()] = True
    return hit


def cluster_starts(eligible: pd.DataFrame, events: pd.DataFrame, config: EngineConfig) -> pd.DataFrame:
    """Start date of the latest revision cluster per (target, as_of), where one exists.

    A revision counts if it moves an estimator's number by at least
    ``cluster_min_revision`` of the level scale. A cluster is at least
    max(cluster_min_count, cluster_min_fraction * eligible estimators) revisions in the same
    direction within ``cluster_window_days``. Overlapping qualifying windows merge; the
    latest cluster's first revision date is returned.
    ``eligible`` needs GROUP + level_scale; ``events`` needs GROUP + estimate_date, value, prev_value.
    """
    f = config.filters
    cols = GROUP + ["cluster_start"]
    if eligible.empty or events.empty:
        return pd.DataFrame(columns=cols)
    n = eligible.groupby(GROUP, sort=False).agg(n=("value", "size"), level_scale=("level_scale", "first")).reset_index()
    n["thr"] = np.maximum(f.cluster_min_count, np.ceil(f.cluster_min_fraction * n["n"]))
    ev = events.dropna(subset=["prev_value"]).merge(n, on=GROUP)
    rev = (ev["value"] - ev["prev_value"]) / ev["level_scale"]
    ev = ev.loc[(rev.abs() >= f.cluster_min_revision).to_numpy()].assign(direction=np.sign(rev[rev.abs() >= f.cluster_min_revision]))
    ev = ev.drop_duplicates(GROUP + ["direction", "estimator_id", "estimate_date"])
    if ev.empty:
        return pd.DataFrame(columns=cols)
    code = ev.groupby(GROUP + ["direction"], sort=False).ngroup().to_numpy(np.int64)
    day = _days(ev["estimate_date"])
    order = np.lexsort((day, code))
    code, day, thr = code[order], day[order], ev["thr"].to_numpy()[order]
    span = f.cluster_window_days - 1
    combined = code * np.int64(10**6) + day
    count = np.searchsorted(combined, combined + span, side="right") - np.arange(len(combined))
    qual = count >= thr
    if not qual.any():
        return pd.DataFrame(columns=cols)
    qc, qd = code[qual], day[qual]
    new = np.ones(len(qc), dtype=bool)
    new[1:] = (qc[1:] != qc[:-1]) | (qd[1:] - qd[:-1] > span)
    starts = pd.DataFrame({"row": np.flatnonzero(qual)[new], "code": qc[new], "start": qd[new]})
    starts = starts.drop_duplicates("code", keep="last")
    keys = ev.iloc[order[starts["row"].to_numpy()]][GROUP].reset_index(drop=True)
    keys["cluster_start"] = _EPOCH + starts["start"].to_numpy() * _DAY
    # Up and down clusters are found separately; the later one governs.
    return keys.sort_values("cluster_start").drop_duplicates(GROUP, keep="last").reset_index(drop=True)


def _merge_asof_by_row(c: pd.DataFrame, right: pd.DataFrame, right_on: str, by: list[str]) -> pd.DataFrame:
    """merge_asof that keeps ``c``'s row order (``c`` must carry a unique ``_i``)."""
    left = c[["_i", "as_of"] + by].sort_values("as_of", kind="mergesort")
    m = pd.merge_asof(left, right, left_on="as_of", right_on=right_on, by=by, direction="backward")
    return m.sort_values("_i").reset_index(drop=True)


def _attach_scales(c: pd.DataFrame, eligible: np.ndarray, data: PreparedData, config: EngineConfig) -> pd.DataFrame:
    """level_scale = max(|median eligible estimate|, floor_frac * trailing typical |actual|,
    vol_mult * trailing typical |change in actual|).

    Trailing figures use only actuals available at as_of, so a near-zero consensus
    (losses, break-even years, firms that always earn around zero) does not blow up
    scaled errors, outlier tests and surprises.
    """
    sc = config.scale
    med = c.loc[eligible].groupby(GROUP, sort=False)["value"].median().rename("median_pre").reset_index()
    c = c.merge(med, on=GROUP, how="left")
    lv = data.levels.rename(columns={"available_date": "level_date"})
    trailing = _merge_asof_by_row(c, lv, "level_date", ["security_id", "period_type"])
    c["trailing_abs"] = trailing["trailing_abs"].to_numpy()
    c["trailing_mean"] = trailing["trailing_mean"].to_numpy()
    c["trailing_vol"] = trailing["trailing_vol"].to_numpy()
    floor = np.maximum(
        sc.floor_frac * trailing["trailing_abs"].fillna(0.0).to_numpy(),
        sc.vol_mult * trailing["trailing_vol"].fillna(0.0).to_numpy(),
    )
    level = np.maximum(np.maximum(c["median_pre"].abs().to_numpy(), floor), sc.abs_floor)
    c["level_scale"] = np.where(c["median_pre"].notna(), level, np.nan)
    c["error_scale"] = c["level_scale"]
    c["price"] = np.nan
    if data.prices is not None:
        px = data.prices.rename(columns={"date": "price_date"})
        price = _merge_asof_by_row(c, px, "price_date", ["security_id"])["price"].to_numpy(float)
        ok = np.isfinite(price) & (price > 0)
        c["price"] = np.where(ok, price, np.nan)
        if sc.method == "price":
            c["error_scale"] = np.where(ok, price, c["level_scale"])
    return c


def label_relative_periods(c: pd.DataFrame) -> np.ndarray:
    """'FQ1', 'FY2', ...: rank of the period end among the security's unreported periods at as_of."""
    keys = c[["security_id", "period_type", "as_of", "period_end"]].drop_duplicates()
    keys["rank"] = keys.groupby(["security_id", "period_type", "as_of"])["period_end"].rank(method="dense").astype(int)
    rank = c[["security_id", "period_type", "as_of", "period_end"]].merge(keys, how="left")["rank"]
    return (c["period_type"].astype(str).to_numpy() + rank.astype(str).to_numpy()).astype(object)


def apply_exclusions(cand: pd.DataFrame, events: pd.DataFrame, data: PreparedData, config: EngineConfig) -> pd.DataFrame:
    """Add reason / included / ages / scales / cluster_start / relative_period to candidate records."""
    f = config.filters
    c = cand.reset_index(drop=True).copy()
    c["_i"] = np.arange(len(c))
    reason = np.full(len(c), "", dtype=object)

    reason[c["vendor_excluded"].to_numpy(bool) | _vendor_window(c, data.exclusions)] = "vendor"
    reason[_stopped(c, data.stops) & (reason == "")] = "stopped"

    ref = c["available_date"] if f.age_basis == "last_update" else c["estimate_date"]
    c["age_days"] = (c["as_of"] - ref).dt.days.to_numpy()
    c["recency_days"] = (c["as_of"] - c["estimate_date"]).dt.days.to_numpy()
    reason[(c["age_days"].to_numpy() > f.max_age_days) & (reason == "")] = "age"

    c = _attach_scales(c, reason == "", data, config)

    c["cluster_start"] = pd.Series(pd.NaT, index=c.index, dtype="datetime64[ns]")
    if f.cluster_enabled:
        starts = cluster_starts(c.loc[reason == ""], events, config)
        if len(starts):
            cs = c[GROUP].merge(starts, on=GROUP, how="left")["cluster_start"].astype("datetime64[ns]")
            c["cluster_start"] = cs.to_numpy()
            reason[(c["estimate_date"] < c["cluster_start"]).to_numpy() & (reason == "")] = "cluster"

    elig = reason == ""
    med = c.loc[elig].groupby(GROUP, sort=False)["value"].median().rename("median_post")
    post = c[GROUP].merge(med.reset_index(), on=GROUP, how="left")["median_post"].to_numpy()
    dev = np.abs(c["value"].to_numpy() - post)
    stats = (
        pd.DataFrame({"dev": dev[elig]}, index=c.index[elig])
        .join(c.loc[elig, GROUP])
        .groupby(GROUP, sort=False)["dev"]
        .agg(mad="median", n_eligible="size")
        .reset_index()
    )
    s = c[GROUP].merge(stats, on=GROUP, how="left")
    level = c["level_scale"].to_numpy(float)
    value = c["value"].to_numpy(float)
    with np.errstate(invalid="ignore", divide="ignore"):
        far = dev > f.outlier_k * 1.4826 * s["mad"].to_numpy()
        big = dev > f.outlier_min_rel * level
        ratio = value / post
        multiplicative = (np.abs(post) >= 0.5 * level) & (ratio > 0) & (
            (ratio >= f.outlier_ratio) | (ratio <= 1.0 / f.outlier_ratio)
        )
        enough = s["n_eligible"].to_numpy() >= f.outlier_min_estimates
        outlier = elig & enough & far & (big | multiplicative)
        # Too few estimates to judge dispersion: compare with the firm's own recent actuals.
        hist_scale = np.maximum(np.nan_to_num(c["trailing_abs"].to_numpy(float)),
                                np.nan_to_num(c["trailing_vol"].to_numpy(float)))
        hist_dev = np.abs(value - c["trailing_mean"].to_numpy(float))
        gross = elig & ~enough & (hist_scale > 0) & (hist_dev > f.history_k * hist_scale)
    reason[outlier | gross] = "outlier"

    c["reason"] = reason
    c["included"] = reason == ""
    c["relative_period"] = label_relative_periods(c)
    return c.drop(columns=["_i"])
