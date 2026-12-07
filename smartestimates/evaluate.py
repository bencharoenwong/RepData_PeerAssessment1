"""Score estimates against the actuals reported after each as-of date.

Errors are put on a common scale with the level scale computed at the as-of date (no
look-ahead) and clipped so one bad record cannot dominate. Methods are compared with a
Diebold-Mariano test on per-date average squared-error differences, using Newey-West
standard errors because a target is re-scored on consecutive as-of dates.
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


def dm_test(loss_base: np.ndarray, loss_method: np.ndarray, dates, lags: int = 8) -> tuple[float, float, float]:
    """Mean per-date loss improvement (base - method), its t-stat and two-sided p-value."""
    d = pd.Series(loss_base - loss_method).groupby(np.asarray(dates)).mean().sort_index().to_numpy()
    if len(d) < 3:
        return float("nan"), float("nan"), float("nan")
    se = newey_west_se(d, lags)
    t = float(np.mean(d) / se) if se > 0 else float("nan")
    p = float(2 * stats.norm.sf(abs(t))) if np.isfinite(t) else float("nan")
    return float(np.mean(d)), t, p


def score(scored: pd.DataFrame, methods=None, baseline: str = "consensus_mean", scale_col: str = "level_scale",
          clip: float = 5.0, horizons=HORIZONS, lags: int = 8) -> pd.DataFrame:
    """Accuracy of each method vs ``baseline`` overall and by horizon (days to the actual)."""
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
            gain, t, p = dm_test(eb_ok ** 2, e_ok ** 2, sub["as_of"].to_numpy()[ok], lags)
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
    observation per target, so a binomial test applies). Base rates are the share of all
    those targets that actually beat / missed, the bar a signal must clear.
    """
    last = (scored.loc[scored["horizon_days"] <= max_horizon]
            .sort_values("as_of").drop_duplicates(TARGET, keep="last"))
    if "low_coverage" in last.columns:
        last = last.loc[~last["low_coverage"].astype(bool)]
    if last.empty:
        return pd.DataFrame()
    ps = last[ps_col].to_numpy(float)
    surprise = np.sign(last["actual_value"].to_numpy(float) - last[base_col].to_numpy(float))
    rows = []
    for name, sig in (("up", ps >= threshold_pct), ("down", ps <= -threshold_pct), ("both", np.abs(ps) >= threshold_pct)):
        n = int(sig.sum())
        hits = int((np.sign(ps[sig]) == surprise[sig]).sum())
        base = {"up": np.mean(surprise > 0), "down": np.mean(surprise < 0), "both": np.nan}[name]
        p = stats.binomtest(hits, n, 0.5, alternative="greater").pvalue if n else np.nan
        rows.append({"direction": name, "n_targets": len(last), "n_signals": n,
                     "coverage": n / len(last), "hit_rate": hits / n if n else np.nan,
                     "base_rate": base, "p_value_vs_50pct": p})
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
