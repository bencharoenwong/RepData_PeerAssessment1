"""Reconcile our numbers with the vendor's, and derive the team's 12-month-forward blend.

Typical use once Snowflake is connected:

    ref = qa_v2_reference(SQLSource(..., QA_V2_REFERENCE_QUERIES, ...).fetch(...)["consensus"])
    ref_at = reference_as_of(ref, dates)
    stats, rows = reconcile(ours, ref_at, "consensus_mean", "mean")   # our consensus vs TRESUMPER
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .mappings import _V2_PERTYPE
from .schema import TARGET, as_id, as_of_day, to_day

KEYS = TARGET + ["as_of"]


def latest_versions(df: pd.DataFrame, keys, start_col: str = "effective_date", end_col: str = "expire_date",
                    start_ts=None, end_ts=None) -> pd.DataFrame:
    """One version per key and day: order by full timestamps, cut to days, drop versions
    replaced on the day they started, keep the day's last version.

    ``start_ts`` / ``end_ts``: full timestamps when ``start_col`` / ``end_col`` were already
    cut to days (default: those columns themselves).
    """
    keys = list(keys)
    order = pd.DataFrame({"s": start_ts if start_ts is not None else df[start_col],
                          "e": end_ts if end_ts is not None else df[end_col]}, index=df.index)
    d = df.loc[order.sort_values(["s", "e"], kind="mergesort", na_position="last").index].copy()
    d[start_col], d[end_col] = to_day(d[start_col]), to_day(d[end_col])
    d = d.loc[~(d[end_col].notna() & (d[end_col] <= d[start_col])).to_numpy()]
    return d.drop_duplicates(keys + [start_col], keep="last").reset_index(drop=True)


def qa_v2_reference(raw: pd.DataFrame) -> pd.DataFrame:
    """Normalise a QA_V2_REFERENCE_QUERIES result (TRESUMPER / TRESMARTSUMPER / TRESMARTDETPER)."""
    r = raw.rename(columns=str.lower).copy()
    r["security_id"] = as_id(r.pop("estpermid"))
    r["period_type"] = pd.to_numeric(r.pop("pertype"), errors="coerce").map(_V2_PERTYPE)
    r["period_end"] = to_day(r.pop("perenddate"))
    eff = pd.to_datetime(r.pop("effective_utc"), errors="coerce", format="mixed")
    exp = pd.to_datetime(r.pop("expire_utc"), errors="coerce", format="mixed")
    r["effective_date"], r["expire_date"] = eff, exp
    keys = TARGET.copy()
    if "brokerid" in r.columns:
        r["broker_id"] = as_id(r.pop("brokerid"))
        keys.append("broker_id")
    return latest_versions(r, keys, start_ts=eff, end_ts=exp)


def reference_as_of(ref: pd.DataFrame, dates, keys=TARGET, effective_col: str = "effective_date",
                    expire_col: str = "expire_date") -> pd.DataFrame:
    """The vendor row valid at each as-of date: effective <= as_of < expire (empty expire = current).

    Same-day versions resolve to the day's last one (see ``latest_versions``).
    """
    dates = pd.DatetimeIndex(sorted({as_of_day(d) for d in dates}))
    keys = list(keys)
    ref = latest_versions(ref, keys, effective_col, expire_col)
    if "period_end" in ref.columns:
        ref["period_end"] = to_day(ref["period_end"])
    grid = ref[keys].drop_duplicates().merge(pd.DataFrame({"as_of": dates}), how="cross")
    right = ref.sort_values(effective_col, kind="mergesort")
    m = pd.merge_asof(grid.sort_values("as_of", kind="mergesort"), right, left_on="as_of",
                      right_on=effective_col, by=keys, direction="backward")
    valid = m[effective_col].notna() & (m[expire_col].isna() | (m[expire_col] > m["as_of"]))
    return m.loc[valid.to_numpy()].reset_index(drop=True)


def reconcile(ours: pd.DataFrame, reference: pd.DataFrame, ours_col: str, ref_col: str,
              keys=KEYS, rel_tol: float = 0.005) -> tuple[dict, pd.DataFrame]:
    """Match rows on ``keys`` and summarise how far ``ours_col`` is from ``ref_col``.

    Relative differences use max(|reference|, our level scale) so near-zero values do not
    inflate them. Unmatched rows on either side are counted: they usually mean a universe,
    period or timing difference worth investigating before comparing numbers.
    """
    keys = list(keys)
    m = ours.merge(reference, on=keys, how="outer", indicator=True, suffixes=("", "_ref"))
    both = m.loc[m["_merge"] == "both"].copy()
    ref_vals = both[ref_col].to_numpy(float)
    our_vals = both[ours_col].to_numpy(float)
    denom = np.abs(ref_vals)
    if "level_scale" in both.columns:
        denom = np.maximum(denom, both["level_scale"].to_numpy(float))
    denom = np.maximum(np.nan_to_num(denom), 1e-12)
    both["diff"] = our_vals - ref_vals
    both["rel_diff"] = np.abs(both["diff"].to_numpy(float)) / denom
    ok = np.isfinite(both["rel_diff"].to_numpy(float))
    rel = both["rel_diff"].to_numpy(float)[ok]
    stats = {
        "n_ours": int((m["_merge"] != "right_only").sum()),
        "n_reference": int((m["_merge"] != "left_only").sum()),
        "n_matched": int(len(both)),
        "n_only_ours": int((m["_merge"] == "left_only").sum()),
        "n_only_reference": int((m["_merge"] == "right_only").sum()),
        "correlation": float(np.corrcoef(our_vals[ok], ref_vals[ok])[0, 1]) if ok.sum() > 2 else np.nan,
        "median_rel_diff": float(np.median(rel)) if len(rel) else np.nan,
        "p95_rel_diff": float(np.quantile(rel, 0.95)) if len(rel) else np.nan,
        "share_within_tol": float(np.mean(rel <= rel_tol)) if len(rel) else np.nan,
    }
    return stats, both.drop(columns="_merge")


def compare_surprise(ours: pd.DataFrame, reference: pd.DataFrame, ref_col: str = "presurprisepct",
                     ref_to_pct: float = 100.0, threshold_pct: float = 2.0, keys=KEYS) -> dict:
    """Agreement of our predicted surprise with the vendor's (StarMine PRESURPRISEPCT is a fraction)."""
    m = ours.merge(reference, on=list(keys), how="inner")
    a = m["predicted_surprise_pct"].to_numpy(float)
    b = m[ref_col].to_numpy(float) * ref_to_pct
    ok = np.isfinite(a) & np.isfinite(b)
    a, b = a[ok], b[ok]
    sig_a, sig_b = np.abs(a) >= threshold_pct, np.abs(b) >= threshold_pct
    return {
        "n_matched": int(ok.sum()),
        "correlation": float(np.corrcoef(a, b)[0, 1]) if len(a) > 2 else np.nan,
        "sign_agreement": float(np.mean(np.sign(a) == np.sign(b))) if len(a) else np.nan,
        "signal_agreement": float(np.mean(np.where(sig_a, np.sign(a), 0) == np.where(sig_b, np.sign(b), 0))) if len(a) else np.nan,
    }


def compare_detail(ours: pd.DataFrame, reference: pd.DataFrame, keys=KEYS + ["broker_id"],
                   ref_excluded: str = "smartisexcluded") -> pd.DataFrame:
    """Per-estimate inclusion agreement with StarMine (TRESMARTDETPER), as a count table."""
    m = ours.merge(reference, on=list(keys), how="inner")
    vendor_in = ~m[ref_excluded].astype(str).str.strip().str.lower().isin({"1", "true", "t"})
    return pd.crosstab(m["included"].rename("ours_included"), vendor_in.rename("vendor_included"))


def twelve_month_forward(summary: pd.DataFrame, value_col: str = "smart_estimate") -> pd.DataFrame:
    """Blend FY1/FY2/FY3 into a 12-month-forward number, with the team's month weighting.

    w = ((FY1 period-end month - as-of month) mod 12) / 12
    FY1 not yet ended:                 w * FY1 + (1 - w) * FY2
    FY1 ended but not yet reported:    w * FY2 + (1 - w) * FY3

    All periods come from the same as-of snapshot, so FY1 and FY2 can never be taken from
    different dates, and a missing period gives NaN rather than being treated as zero.
    """
    fy = summary.loc[summary["period_type"] == "FY", ["as_of", "security_id", "relative_period", "period_end", value_col]]
    if fy.empty:
        return pd.DataFrame(columns=["as_of", "security_id", "FY1", "FY2", "FY3", "fy1_period_end", "weight_near",
                                     "fy1_ended", f"{value_col}_12m"])
    wide = fy.pivot_table(index=["as_of", "security_id"], columns="relative_period", values=value_col, aggfunc="first")
    ends = fy.loc[fy["relative_period"] == "FY1"].set_index(["as_of", "security_id"])["period_end"]
    out = pd.DataFrame(index=wide.index)
    for col in ("FY1", "FY2", "FY3"):
        out[col] = wide[col] if col in wide.columns else np.nan
    out["fy1_period_end"] = ends.reindex(out.index)
    as_of = out.index.get_level_values("as_of")
    pe = pd.DatetimeIndex(out["fy1_period_end"])
    w = ((pe.month - as_of.month) % 12) / 12.0
    ended = (pe.year < as_of.year) | ((pe.year == as_of.year) & (pe.month < as_of.month))
    out["weight_near"] = np.asarray(w, dtype=float)
    out["fy1_ended"] = np.asarray(ended, dtype=bool)
    near = np.where(out["fy1_ended"], out["FY2"], out["FY1"])
    far = np.where(out["fy1_ended"], out["FY3"], out["FY2"])
    out[f"{value_col}_12m"] = out["weight_near"] * near + (1 - out["weight_near"]) * far
    return out.reset_index()
