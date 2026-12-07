"""Score estimates against the actuals reported after each as-of date.

Errors are put on a common scale with the level scale computed at the as-of date (no
look-ahead) and clipped so one bad record cannot dominate.

Significance: a target is re-scored on many consecutive as-of dates, so per-date averages
are strongly autocorrelated and ordinary time-series t-stats overstate significance
(about 2x on simulated data with no true difference). The test here therefore uses one
observation per target (its average loss difference over the dates in the bucket) and
clusters by the calendar quarter of the report, since targets reported in the same
season share industry and market news. The t-stat has (clusters - 1) degrees of freedom.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats

from .prepare import PreparedData
from .schema import TARGET

DEFAULT_METHODS = ["consensus_mean", "consensus_median", "filtered_mean", "est_recency", "est_accuracy", "est_decomposed"]
HORIZONS = ((1, 30), (31, 90), (91, 180), (181, 400))


def attach_actuals(summary: pd.DataFrame, data: PreparedData) -> pd.DataFrame:
    """Join each as-of row to its eventual actual; rows without one are dropped."""
    act = data.actuals[TARGET + ["actual_value", "announce_date"]]
    m = summary.merge(act, on=TARGET, how="inner")
    m["horizon_days"] = (m["announce_date"] - m["as_of"]).dt.days
    return m.loc[m["horizon_days"] > 0].reset_index(drop=True)


def scaled_error(df: pd.DataFrame, col: str, scale_col: str = "level_scale", clip: float = 5.0) -> np.ndarray:
    e = (df[col].to_numpy(float) - df["actual_value"].to_numpy(float)) / df[scale_col].to_numpy(float)
    return np.clip(e, -clip, clip)


def newey_west_se(x: np.ndarray, lags: int) -> float:
    x = np.asarray(x, float) - np.mean(x)
    n = len(x)
    s = x @ x / n
    for lag in range(1, min(lags, n - 1) + 1):
        s += 2 * (1 - lag / (lags + 1)) * (x[lag:] @ x[:-lag]) / n
    return float(np.sqrt(max(s, 0.0) / n))


def clustered_mean_test(values, clusters) -> tuple[float, float, float, int]:
    """Mean of ``values``, its cluster-robust t-stat, two-sided p-value (t with G-1 df), and G."""
    v = pd.Series(np.asarray(values, float))
    g = pd.Series(np.asarray(clusters)).astype(str)
    ok = v.notna().to_numpy()
    v, g = v[ok], g[ok]
    n, n_clusters = len(v), g.nunique()
    if n < 3 or n_clusters < 3:
        return float(v.mean()) if n else float("nan"), float("nan"), float("nan"), int(n_clusters)
    mean = float(v.mean())
    sums = (v - mean).groupby(g.to_numpy()).sum()
    var = float((sums ** 2).sum()) * n_clusters / (n_clusters - 1) / n ** 2
    t = mean / np.sqrt(var) if var > 0 else float("nan")
    p = float(2 * stats.t.sf(abs(t), n_clusters - 1)) if np.isfinite(t) else float("nan")
    return mean, float(t), p, int(n_clusters)


def report_quarter(announce_date: pd.Series) -> pd.Series:
    return announce_date.dt.year.astype(str) + "Q" + announce_date.dt.quarter.astype(str)


def dm_test(loss_base: np.ndarray, loss_method: np.ndarray, targets: pd.DataFrame,
            cluster: pd.Series) -> tuple[float, float, float]:
    """Mean loss improvement (base - method) per target, tested across targets clustered by ``cluster``.

    ``targets``: one row per loss (the target keys); ``cluster``: per loss, e.g. report quarter.
    """
    d = pd.DataFrame({"d": np.asarray(loss_base, float) - np.asarray(loss_method, float),
                      "c": np.asarray(cluster)}, index=targets.index)
    keys = [targets[k] for k in targets.columns]
    per_target = d.groupby(keys, sort=False).agg(d=("d", "mean"), c=("c", "first"))
    mean, t, p, _ = clustered_mean_test(per_target["d"], per_target["c"])
    return mean, t, p


def score(scored: pd.DataFrame, methods=None, baseline: str = "consensus_mean", scale_col: str = "level_scale",
          clip: float = 5.0, horizons=HORIZONS) -> pd.DataFrame:
    """Accuracy of each method vs ``baseline`` overall and by horizon (days to the actual).

    dm_t / dm_p: target-level test of the squared-error improvement, clustered by report
    quarter (see the module docstring).
    """
    methods = list(methods or DEFAULT_METHODS)
    buckets = [("all", 1, 10**6)] + [(f"{lo}-{hi}d", lo, hi) for lo, hi in horizons]
    rows = []
    for name, lo, hi in buckets:
        sub = scored.loc[(scored["horizon_days"] >= lo) & (scored["horizon_days"] <= hi)]
        if sub.empty:
            continue
        eb = scaled_error(sub, baseline, scale_col, clip)
        for m in methods:
            e = scaled_error(sub, m, scale_col, clip)
            ok = np.isfinite(e) & np.isfinite(eb)
            if not ok.any():
                continue
            e_ok, eb_ok = e[ok], eb[ok]
            rmse, rmse_b = np.sqrt(np.mean(e_ok ** 2)), np.sqrt(np.mean(eb_ok ** 2))
            mae, mae_b = np.mean(np.abs(e_ok)), np.mean(np.abs(eb_ok))
            differ = np.abs(e_ok) != np.abs(eb_ok)
            win = float(np.mean(np.abs(e_ok[differ]) < np.abs(eb_ok[differ]))) if differ.any() else float("nan")
            rows_ok = sub.loc[ok]
            gain, t, p = dm_test(eb_ok ** 2, e_ok ** 2, rows_ok[TARGET], report_quarter(rows_ok["announce_date"]))
            rows.append({
                "horizon": name, "method": m, "n": int(ok.sum()), "rmse": rmse, "mae": mae,
                "rmse_ratio": rmse / rmse_b if rmse_b > 0 else np.nan,
                "mae_ratio": mae / mae_b if mae_b > 0 else np.nan,
                "win_rate": win, "dm_gain": gain, "dm_t": t, "dm_p": p,
            })
    return pd.DataFrame(rows)


def surprise_hits(scored: pd.DataFrame, threshold_pct: float = 2.0, max_horizon: int = 30,
                  ps_col: str = "predicted_surprise_pct", base_col: str = "consensus_mean") -> pd.DataFrame:
    """Does the sign of the predicted surprise call the sign of the actual surprise?

    Uses each target's last as-of row within ``max_horizon`` days of the announcement (one
    observation per target). The bar is not 50%: most firms beat consensus, so a signal is
    compared with the base rate, the share of all those targets that beat (for "up") or
    missed (for "down"); for "both", the rate a sign drawn with the same up/down mix would hit.
    """
    last = (scored.loc[scored["horizon_days"] <= max_horizon]
            .sort_values("as_of").drop_duplicates(TARGET, keep="last"))
    if "low_coverage" in last.columns:
        last = last.loc[~last["low_coverage"].astype(bool)]
    if last.empty:
        return pd.DataFrame()
    ps = last[ps_col].to_numpy(float)
    surprise = np.sign(last["actual_value"].to_numpy(float) - last[base_col].to_numpy(float))
    up_rate, down_rate = float(np.mean(surprise > 0)), float(np.mean(surprise < 0))
    rows = []
    for name, sig in (("up", ps >= threshold_pct), ("down", ps <= -threshold_pct), ("both", np.abs(ps) >= threshold_pct)):
        n = int(sig.sum())
        hits = int((np.sign(ps[sig]) == surprise[sig]).sum())
        if name == "both":
            n_up = int((ps[sig] > 0).sum())
            base = (n_up * up_rate + (n - n_up) * down_rate) / n if n else np.nan
        else:
            base = up_rate if name == "up" else down_rate
        p50 = stats.binomtest(hits, n, 0.5, alternative="greater").pvalue if n else np.nan
        pb = stats.binomtest(hits, n, min(max(base, 1e-9), 1 - 1e-9), alternative="greater").pvalue if n else np.nan
        rows.append({"direction": name, "n_targets": len(last), "n_signals": n,
                     "coverage": n / len(last), "hit_rate": hits / n if n else np.nan,
                     "base_rate": base, "p_value_vs_base": pb, "p_value_vs_50pct": p50})
    return pd.DataFrame(rows)


def skill_recovery(skills: pd.DataFrame, truth_brokers: pd.DataFrame) -> dict[str, float]:
    """Rank correlation of measured relative MSE with the true noise levels (simulation only).

    ``industry_vs_true_firm`` near zero means the decomposition separates the two skills.
    """
    m = skills.merge(truth_brokers, left_on="estimator_id", right_on="broker_id")
    if len(m) < 5:
        return {}

    def rho(a: str, b: str) -> float:
        if m[a].nunique() < 2 or m[b].nunique() < 2:   # e.g. all brokers equally skilled
            return float("nan")
        return float(stats.spearmanr(m[a], m[b]).statistic)
    m["sigma_total"] = m["sigma_industry"] ** 2 + m["sigma_firm"] ** 2
    return {
        "n_brokers": len(m),
        "industry_vs_true_industry": rho("rel_industry", "sigma_industry"),
        "firm_vs_true_firm": rho("rel_firm", "sigma_firm"),
        "total_vs_true_total": rho("rel_total", "sigma_total"),
        "industry_vs_true_firm": rho("rel_industry", "sigma_firm"),
        "firm_vs_true_industry": rho("rel_firm", "sigma_industry"),
    }
