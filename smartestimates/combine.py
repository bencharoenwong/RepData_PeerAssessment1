"""Combine the estimates that count into one number per target, by every method at once.

Columns produced per target (as_of, security, period):

* consensus_mean / consensus_median: vendor-style consensus over every live estimate
  (not vendor-excluded, not stopped), like the I/B/E/S mean that StarMine's predicted
  surprise is measured against. No age, cluster or outlier rule.
* filtered_mean: plain mean of the estimates that pass all rules.
* est_recency: recency-weighted mean.
* est_accuracy: accuracy x recency weighted mean, one skill per estimator (StarMine-like).
* est_decomposed: each estimate's deviation from the filtered mean, in scale-free units,
  is split into the estimator's industry tilt (their average deviation across the firms
  they cover in that industry, same calendar period) and a firm-specific remainder. Tilts are averaged with
  industry-skill weights and remainders with firm-skill weights. With equal skills it
  equals the recency-weighted mean.
* smart_estimate: the configured method; predicted_surprise_pct compares it to consensus_mean.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import EngineConfig
from .schema import TARGET, object_ids
from .skill import industry_key
from .snapshot import GROUP, REASONS

LIVE_REASONS = ("", "age", "cluster", "outlier")
METHOD_COLUMNS = {
    "mean": "filtered_mean",
    "median": "filtered_median",
    "recency": "est_recency",
    "accuracy": "est_accuracy",
    "decomposed": "est_decomposed",
}

SUMMARY_COLUMNS = [
    "as_of", "security_id", "period_type", "period_end", "relative_period", "industry",
    "n_estimates", "consensus_mean", "consensus_median", "consensus_std", "consensus_low", "consensus_high",
    "n_included", *[f"n_excluded_{r}" for r in REASONS],
    "filtered_mean", "filtered_median", "est_recency", "est_accuracy", "est_decomposed",
    "smart_estimate", "smart_method", "smart_fallback", "industry_adj", "firm_adj",
    "industry_adj_recency", "firm_adj_recency",
    "predicted_surprise_pct", "surprise_signal", "low_coverage",
    "level_scale", "error_scale", "price", "eff_n_industry", "eff_n_firm",
    "max_weight_industry", "max_weight_firm", "cluster_start", "cluster_direction", "n_up_30d", "n_down_30d",
]

DETAIL_COLUMNS = [
    "as_of", "security_id", "period_type", "period_end", "relative_period", "estimator_id", "broker_id",
    "analyst_id", "value", "estimate_date", "available_date", "age_days", "included", "reason",
    "recency_weight", "rel_total", "rel_industry", "rel_firm", "acc_total", "acc_industry", "acc_firm",
    "weight_accuracy", "weight_industry", "weight_firm", "deviation", "industry_tilt", "firm_deviation",
    "bold_call",
]


def _accuracy(rel: pd.Series, config: EngineConfig) -> np.ndarray:
    cc = config.combine
    r = rel.to_numpy(float)
    r = np.where(np.isfinite(r) & (r > 0), r, 1.0)
    return np.clip(r ** (-cc.accuracy_power), 1.0 / cc.accuracy_cap, cc.accuracy_cap)


def combine(scored: pd.DataFrame, skills: pd.DataFrame, config: EngineConfig,
            breadth: pd.DataFrame | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """``scored``: output of apply_exclusions. ``skills``: estimator_id, rel_total, rel_industry, rel_firm.
    ``breadth``: optional GROUP + n_up_30d / n_down_30d (see snapshot.revision_breadth)."""
    cc = config.combine
    if scored.empty:
        return pd.DataFrame(columns=SUMMARY_COLUMNS), pd.DataFrame(columns=DETAIL_COLUMNS)

    sk = skills[["estimator_id", "rel_total", "rel_industry", "rel_firm"]].drop_duplicates("estimator_id", keep="last")
    c = scored.merge(sk, on="estimator_id", how="left", validate="many_to_one")
    for comp in ("total", "industry", "firm"):
        c[f"rel_{comp}"] = c[f"rel_{comp}"].fillna(1.0)
        c[f"acc_{comp}"] = _accuracy(c[f"rel_{comp}"], config)
    c["recency_weight"] = np.exp2(-c["recency_days"].to_numpy(float) / cc.recency_halflife_days)
    live = c["reason"].isin(LIVE_REASONS).to_numpy()
    inc = c["included"].to_numpy(bool)

    # --- vendor-style consensus over live estimates ---------------------------------
    lv = c.loc[live]
    summary = (
        lv.groupby(GROUP, sort=False)["value"]
        .agg(n_estimates="size", consensus_mean="mean", consensus_median="median",
             consensus_std="std", consensus_low="min", consensus_high="max")
        .reset_index()
    )
    if summary.empty:
        # No live estimate anywhere: nothing to publish, but keep the audit trail of why.
        det = c.assign(bold_call=0)
        for col in DETAIL_COLUMNS:
            if col not in det.columns:
                det[col] = np.nan
        det = object_ids(det[DETAIL_COLUMNS].sort_values(GROUP + ["estimator_id"], kind="mergesort").reset_index(drop=True))
        return pd.DataFrame(columns=SUMMARY_COLUMNS), det
    target_info = (
        c.groupby(GROUP, sort=False)
        .agg(relative_period=("relative_period", "first"), industry=("industry", "first"),
             level_scale=("level_scale", "first"), error_scale=("error_scale", "first"),
             price=("price", "first"), trailing_abs=("trailing_abs", "first"),
             cluster_start=("cluster_start", "first"), cluster_direction=("cluster_direction", "first"))
        .reset_index()
    )
    counts = pd.crosstab([c[k] for k in GROUP], c["reason"]).reset_index()
    counts.columns = [str(col) for col in counts.columns]
    summary = summary.merge(target_info, on=GROUP, how="left").merge(counts, on=GROUP, how="left")
    summary["n_included"] = summary.get("", pd.Series(0, index=summary.index)).fillna(0).astype(int)
    for r in REASONS:
        summary[f"n_excluded_{r}"] = summary[r].fillna(0).astype(int) if r in summary.columns else 0

    # --- methods over included estimates -------------------------------------------
    d = c.loc[inc].copy()
    detail_extra = pd.DataFrame(index=d.index)
    if not d.empty:
        g = d.groupby(GROUP, sort=False)
        d["anchor"] = g["value"].transform("mean")
        s = d["error_scale"].to_numpy(float)
        r = d["recency_weight"].to_numpy(float)
        d["z"] = (d["value"].to_numpy(float) - d["anchor"].to_numpy(float)) / s

        # Industry tilt: the estimator's recency-weighted mean deviation over the firms it
        # covers in this industry at this as-of date, for the same calendar period (the
        # bucket skill is measured on), so firms with shifted fiscal calendars line up.
        d["ind_key"] = industry_key(d)
        tkeys = ["estimator_id", "ind_key", "period_type", "period_bucket", "as_of"]
        d["rz"] = r * np.clip(d["z"].to_numpy(float), -cc.tilt_clip, cc.tilt_clip)
        tg = d.groupby(tkeys, sort=False)
        n_cov = tg["z"].transform("size").to_numpy(float)
        tilt = (tg["rz"].transform("sum") / tg["recency_weight"].transform("sum")).to_numpy(float)
        tilt = tilt * n_cov / (n_cov + cc.tilt_shrink)
        tilt[n_cov < cc.min_industry_coverage] = 0.0
        d["tilt"] = tilt
        d["eta"] = d["z"].to_numpy(float) - tilt

        u = d["acc_industry"].to_numpy(float) * r
        v = d["acc_firm"].to_numpy(float) * r
        w = d["acc_total"].to_numpy(float) * r
        x = d["value"].to_numpy(float)
        eta = d["eta"].to_numpy(float)
        parts = pd.DataFrame({
            "r": r, "rx": r * x, "w": w, "wx": w * x, "u": u, "ut": u * tilt, "uu": u * u,
            "v": v, "ve": v * eta, "vv": v * v, "rt": r * tilt, "re": r * eta,
        }, index=d.index)
        sums = parts.groupby([d[k] for k in GROUP], sort=False).sum()
        sums["filtered_mean"] = g["value"].mean()
        sums["filtered_median"] = g["value"].median()
        sums["scale"] = g["error_scale"].first()
        sums["max_u"] = (parts["u"] / parts.groupby([d[k] for k in GROUP], sort=False)["u"].transform("sum")).groupby(
            [d[k] for k in GROUP], sort=False).max()
        sums["max_v"] = (parts["v"] / parts.groupby([d[k] for k in GROUP], sort=False)["v"].transform("sum")).groupby(
            [d[k] for k in GROUP], sort=False).max()
        m = pd.DataFrame(index=sums.index)
        m["filtered_mean"] = sums["filtered_mean"]
        m["filtered_median"] = sums["filtered_median"]
        m["est_recency"] = sums["rx"] / sums["r"]
        m["est_accuracy"] = sums["wx"] / sums["w"]
        m["industry_adj"] = sums["scale"] * sums["ut"] / sums["u"]
        m["firm_adj"] = sums["scale"] * sums["ve"] / sums["v"]
        # The same split with recency weights only (equal skills): these two add up to
        # est_recency - filtered_mean, so industry_adj - industry_adj_recency and
        # firm_adj - firm_adj_recency are exactly what skill weighting adds, by part.
        m["industry_adj_recency"] = sums["scale"] * sums["rt"] / sums["r"]
        m["firm_adj_recency"] = sums["scale"] * sums["re"] / sums["r"]
        m["est_decomposed"] = sums["filtered_mean"] + m["industry_adj"] + m["firm_adj"]
        m["eff_n_industry"] = sums["u"] ** 2 / sums["uu"]
        m["eff_n_firm"] = sums["v"] ** 2 / sums["vv"]
        m["max_weight_industry"] = sums["max_u"]
        m["max_weight_firm"] = sums["max_v"]
        summary = summary.merge(m.reset_index(), on=GROUP, how="left")

        gu = parts.groupby([d[k] for k in GROUP], sort=False)
        detail_extra["weight_accuracy"] = parts["w"] / gu["w"].transform("sum")
        detail_extra["weight_industry"] = parts["u"] / gu["u"].transform("sum")
        detail_extra["weight_firm"] = parts["v"] / gu["v"].transform("sum")
        detail_extra["deviation"] = d["z"]
        detail_extra["industry_tilt"] = d["tilt"]
        detail_extra["firm_deviation"] = d["eta"]
    for col in ["filtered_mean", "filtered_median", "est_recency", "est_accuracy", "est_decomposed",
                "industry_adj", "firm_adj", "industry_adj_recency", "firm_adj_recency", "eff_n_industry", "eff_n_firm",
                "max_weight_industry", "max_weight_firm"]:
        if col not in summary.columns:
            summary[col] = np.nan

    # --- published number and predicted surprise -------------------------------------
    method_col = METHOD_COLUMNS[cc.method]
    smart = summary[method_col]
    summary["smart_fallback"] = smart.isna().to_numpy()
    summary["smart_estimate"] = smart.fillna(summary["consensus_mean"])
    summary["smart_method"] = cc.method
    denom = np.maximum(
        np.maximum(summary["consensus_mean"].abs().to_numpy(float),
                   config.scale.floor_frac * summary["trailing_abs"].fillna(0.0).to_numpy(float)),
        config.scale.abs_floor,
    )
    ps = 100.0 * (summary["smart_estimate"].to_numpy(float) - summary["consensus_mean"].to_numpy(float)) / denom
    summary["predicted_surprise_pct"] = ps
    summary["low_coverage"] = summary["n_included"].to_numpy() < cc.min_estimates
    if breadth is not None and len(breadth):
        summary = summary.merge(breadth, on=GROUP, how="left")
    for col in ("n_up_30d", "n_down_30d"):
        summary[col] = summary[col].fillna(0).astype(int) if col in summary.columns else 0
    signal = np.where(np.abs(ps) >= cc.surprise_threshold_pct, np.sign(ps), 0.0)
    summary["surprise_signal"] = np.where(summary["low_coverage"], 0.0, signal).astype(int)
    summary = object_ids(summary[SUMMARY_COLUMNS].sort_values(GROUP, kind="mergesort").reset_index(drop=True))

    # --- detail ------------------------------------------------------------------------
    det = c.join(detail_extra, how="left")
    cons = det[GROUP].merge(summary[GROUP + ["consensus_mean", "level_scale"]], on=GROUP, how="left")
    gap = det["value"].to_numpy(float) - cons["consensus_mean"].to_numpy(float)
    bold = np.where(np.abs(gap) >= cc.bold_threshold * cons["level_scale"].to_numpy(float), np.sign(gap), 0.0)
    det["bold_call"] = np.where(det["included"].to_numpy(bool), np.nan_to_num(bold), 0).astype(int)
    for col in DETAIL_COLUMNS:
        if col not in det.columns:
            det[col] = np.nan
    det = object_ids(det[DETAIL_COLUMNS].sort_values(GROUP + ["estimator_id"], kind="mergesort").reset_index(drop=True))
    return summary, det
