"""Clean canonical tables and attach what later stages need.

Every row dropped or changed is counted in ``PreparedData.quality`` with the reason,
so a run on real data shows exactly what was filtered.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from .config import EngineConfig
from .schema import TARGET, DataBundle, _by_unique, conform, empty, intern_strings

_BUCKET_SHIFT_DAYS = {"FQ": 45, "FS": 91, "FY": 182}


@dataclass
class PreparedData:
    estimates: pd.DataFrame
    actuals: pd.DataFrame
    levels: pd.DataFrame
    securities: pd.DataFrame
    stops: pd.DataFrame | None = None
    exclusions: pd.DataFrame | None = None
    prices: pd.DataFrame | None = None
    consensus: pd.DataFrame | None = None
    quality: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["table", "step", "rows"]))
    config: EngineConfig = field(default_factory=EngineConfig)


class _QualityLog:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def log(self, table: str, step: str, rows: int) -> None:
        self.rows.append({"table": table, "step": step, "rows": int(rows)})

    def drop(self, df: pd.DataFrame, mask, table: str, step: str) -> pd.DataFrame:
        mask = np.asarray(mask, dtype=bool)
        self.log(table, step, mask.sum())
        return df.loc[~mask].reset_index(drop=True)

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(self.rows, columns=["table", "step", "rows"])


def period_bucket(period_type: pd.Series, period_end: pd.Series) -> pd.Series:
    """Calendar period a fiscal period mostly covers ('2024Q1', '2024H2', '2024').

    Lets firms with different fiscal calendars be compared within an industry. Computed
    as integer codes and labelled once per distinct bucket.
    """
    shift = period_type.map(_BUCKET_SHIFT_DAYS).fillna(45)
    mid = period_end - pd.to_timedelta(shift, unit="D")
    month = mid.dt.month.to_numpy(float)
    part = np.where(period_type.to_numpy() == "FY", 0,
                    np.where(period_type.to_numpy() == "FS", np.where(month > 6, 2, 1), 3 + (month - 1) // 3))
    code = pd.Series(mid.dt.year.to_numpy(float) * 10 + part, index=period_end.index)

    def label(codes):
        out = []
        for c in codes:
            y, r = divmod(int(c), 10)
            out.append(str(y) if r == 0 else f"{y}H{r}" if r <= 2 else f"{y}Q{r - 2}")
        return np.array(out, dtype=object)

    return pd.Series(_by_unique(code, label), index=period_end.index, dtype=object)


def bucket_last_period_end(period_type: pd.Series, period_end: pd.Series) -> pd.Series:
    """The latest period end that falls in the same calendar bucket as ``period_end``.

    A bucket holds periods whose midpoint is in it, so a fiscal quarter ending in mid-May
    still belongs to Q1: Q1's last possible period end is March 31 + 45 days.
    """
    shift = pd.to_timedelta(period_type.map(_BUCKET_SHIFT_DAYS).fillna(45), unit="D")
    mid = period_end - shift
    quarter_end = mid + pd.offsets.QuarterEnd(0)
    year_end = mid + pd.offsets.YearEnd(0)
    half_end = pd.to_datetime(pd.DataFrame({"year": mid.dt.year, "month": np.where(mid.dt.month > 6, 12, 6),
                                            "day": np.where(mid.dt.month > 6, 31, 30)}), errors="coerce")
    end = np.where(period_type == "FY", year_end, np.where(period_type == "FS", half_end, quarter_end))
    return (pd.Series(pd.to_datetime(end), index=period_end.index) + shift).dt.normalize().astype("datetime64[ns]")


def _modal(df: pd.DataFrame, keys: list[str], col: str) -> pd.DataFrame:
    """Most frequent non-null value of ``col`` per key (ties broken alphabetically)."""
    counts = (
        df.dropna(subset=[col])
        .groupby(keys + [col], sort=False)
        .size()
        .rename("n")
        .reset_index()
        .sort_values(keys + ["n", col], ascending=[True] * len(keys) + [False, True])
    )
    return counts.drop_duplicates(keys)[keys + [col]].rename(columns={col: f"{col}_mode"})


def _clean_prices(prices: pd.DataFrame | None, q: _QualityLog) -> pd.DataFrame | None:
    """Positive, finite closes; one per security and day (the latest printed: see schema.VERSION_ORDER)."""
    if prices is None or not len(prices):
        return None
    q.log("prices", "input", len(prices))
    p = q.drop(prices, prices[["security_id", "date"]].isna().any(axis=1).to_numpy(), "prices", "missing_key")
    v = p["price"].to_numpy(float)
    p = q.drop(p, ~(np.isfinite(v) & (v > 0)), "prices", "non_positive_or_missing_price")
    p = q.drop(p, p.duplicated(["security_id", "date"], keep="last").to_numpy(), "prices", "duplicate_day")
    return p.sort_values("date", kind="mergesort").reset_index(drop=True) if len(p) else None


def _filter_measure(df: pd.DataFrame, measure: str | None, table: str, q: _QualityLog) -> pd.DataFrame:
    if measure is None or df["measure"].isna().all():
        return df
    keep = df["measure"].astype(str).str.upper().eq(measure.upper())
    return q.drop(df, ~keep.to_numpy(), table, f"measure_not_{measure}")


def prepare(bundle: DataBundle, config: EngineConfig | None = None) -> PreparedData:
    cfg = config or EngineConfig()
    dc = cfg.data
    q = _QualityLog()

    est = conform(bundle.estimates, "estimates") if bundle.estimates is not None else empty("estimates")
    act = conform(bundle.actuals, "actuals")
    sec = conform(bundle.securities, "securities") if bundle.securities is not None else empty("securities")
    stops = conform(bundle.stops, "stops")
    excl = conform(bundle.exclusions, "exclusions")
    prices = conform(bundle.prices, "prices")
    q.log("estimates", "input", len(est))
    q.log("actuals", "input", len(act))

    # --- estimates: basic validity -------------------------------------------------
    est = _filter_measure(est, dc.measure, "estimates", q)
    est = q.drop(est, est[TARGET + ["broker_id", "estimate_date"]].isna().any(axis=1), "estimates", "missing_key")
    est = q.drop(est, ~np.isfinite(est["value"].to_numpy()), "estimates", "non_finite_value")
    est["available_date"] = est["available_date"].fillna(est["estimate_date"])
    est["available_date"] = est[["available_date", "estimate_date"]].max(axis=1)
    if dc.estimator_level == "analyst":
        est["estimator_id"] = intern_strings(pd.Series(np.where(
            est["analyst_id"].notna(), est["broker_id"] + "|" + est["analyst_id"].astype(str), est["broker_id"]
        ), index=est.index))
    else:
        est["estimator_id"] = est["broker_id"]

    record = TARGET + ["estimator_id", "value", "estimate_date", "available_date", "currency", "basis", "vendor_excluded"]
    est = q.drop(est, est.duplicated(record, keep="first"), "estimates", "duplicate")
    # Two different numbers from one estimator with the same dates: keep the last supplied.
    est = est.sort_values(["available_date", "estimate_date"], kind="mergesort").reset_index(drop=True)
    conflict = est.duplicated(TARGET + ["estimator_id", "estimate_date", "available_date"], keep="last")
    est = q.drop(est, conflict, "estimates", "conflicting_duplicate")

    # Mixed currencies or bases are resolved per as-of date in the snapshot (reason "basis"):
    # a majority taken over the whole history would use estimates not yet made.

    # --- actuals ---------------------------------------------------------------------
    act = _filter_measure(act, dc.measure, "actuals", q)
    act = q.drop(act, act[TARGET].isna().any(axis=1), "actuals", "missing_key")
    act = q.drop(act, ~np.isfinite(act["actual_value"].to_numpy()), "actuals", "non_finite_value")
    imputed = act["announce_date"].isna()
    lag = act["period_type"].map(dc.impute_report_lag_days).fillna(dc.default_report_lag_days)
    act.loc[imputed, "announce_date"] = (act["period_end"] + pd.to_timedelta(lag, unit="D"))[imputed]
    act["announce_imputed"] = imputed.to_numpy()
    q.log("actuals", "announce_date_imputed_late", imputed.sum())
    act = q.drop(act, act["announce_date"] < act["period_end"], "actuals", "announced_before_period_end")
    # Rows on later days are restatements nobody had at the first announcement. Several rows
    # on the first day are corrections of one print: the day's last version stands, since an
    # actual is only used from the next day. (Rows arrive in time-of-day order: conform.)
    act = act.sort_values(TARGET + ["announce_date"], kind="mergesort").reset_index(drop=True)
    first_day = act.groupby(TARGET, sort=False)["announce_date"].transform("min")
    act = q.drop(act, (act["announce_date"] > first_day).to_numpy(), "actuals", "restatement")
    act = q.drop(act, act.duplicated(TARGET, keep="last"), "actuals", "same_day_correction_or_duplicate")

    # --- estimates vs actuals ----------------------------------------------------------
    est = est.merge(act[TARGET + ["announce_date"]], on=TARGET, how="left")
    # An estimate dated on or after the actual's announcement is not a forecast.
    est = q.drop(est, (est["estimate_date"] >= est["announce_date"]).to_numpy(), "estimates", "made_on_or_after_announcement")
    # Decided without looking at whether an actual arrives later, so production and backtest agree.
    stale = est["estimate_date"] > est["period_end"] + pd.Timedelta(days=dc.max_report_lag_days)
    est = q.drop(est, stale.to_numpy(), "estimates", "made_long_after_period_end")

    # An actual in a different currency or basis than the estimates it would score cannot be
    # compared with them: its value is blanked, but its announce date still closes the period.
    for col in ("currency", "basis"):
        if act[col].notna().any() and est[col].notna().any():
            merged = act[TARGET + [col]].merge(_modal(est, TARGET, col), on=TARGET, how="left")
            bad = (merged[col].notna() & merged[f"{col}_mode"].notna() & (merged[col] != merged[f"{col}_mode"])).to_numpy()
            act.loc[bad, "actual_value"] = np.nan
            q.log("actuals", f"{col}_differs_from_estimates_value_blanked", bad.sum())

    # --- industry and calendar buckets ---------------------------------------------------
    sec = sec.dropna(subset=["security_id"])
    multi = sec.dropna(subset=["industry"]).groupby("security_id")["industry"].nunique()
    q.log("securities", "securities_with_several_industries_last_kept", int((multi > 1).sum()))
    sec = sec.drop_duplicates("security_id", keep="last")
    industry = sec.set_index("security_id")["industry"]
    est["industry"] = est["security_id"].map(industry)
    act["industry"] = act["security_id"].map(industry)
    q.log("securities", "estimated_securities_without_industry", est.loc[est["industry"].isna(), "security_id"].nunique())
    est["period_bucket"] = period_bucket(est["period_type"], est["period_end"])
    act["period_bucket"] = period_bucket(act["period_type"], act["period_end"])

    # --- vendor consensus history (consensus-only path) --------------------------------
    cons = conform(bundle.consensus, "consensus")
    if cons is not None and len(cons):
        q.log("consensus", "input", len(cons))
        cons = q.drop(cons, cons[TARGET + ["as_of"]].isna().any(axis=1), "consensus", "missing_key")
        cons = q.drop(cons, ~np.isfinite(cons["mean"].to_numpy()), "consensus", "non_finite_mean")
        # Rows arrive ordered by full timestamps (schema.conform): a version replaced on the day
        # it started never stood at the end of a day, and the day's last version wins.
        cons = q.drop(cons, (cons["valid_to"].notna() & (cons["valid_to"] <= cons["as_of"])).to_numpy(),
                      "consensus", "replaced_the_same_day")
        cons = cons.sort_values(TARGET + ["as_of"], kind="mergesort").reset_index(drop=True)
        cons = q.drop(cons, cons.duplicated(TARGET + ["as_of"], keep="last"), "consensus", "duplicate_as_of")
        cons = cons.merge(act[TARGET + ["announce_date"]], on=TARGET, how="left")
        # Statistics published on or after the actual describe a finished period.
        cons = q.drop(cons, (cons["as_of"] >= cons["announce_date"]).to_numpy(), "consensus", "on_or_after_announcement")
        # An actual in another currency than the consensus cannot be scored against it (the
        # consensus-only path has no estimates for the check above).
        if cons["currency"].notna().any() and act["currency"].notna().any():
            mode = _modal(cons, TARGET, "currency")
            merged = act[TARGET + ["currency"]].merge(mode, on=TARGET, how="left")
            bad = (merged["currency"].notna() & merged["currency_mode"].notna()
                   & (merged["currency"] != merged["currency_mode"])).to_numpy() & act["actual_value"].notna().to_numpy()
            act.loc[bad, "actual_value"] = np.nan
            q.log("actuals", "currency_differs_from_consensus_value_blanked", bad.sum())
        cons["industry"] = cons["security_id"].map(industry)
        cons["period_bucket"] = period_bucket(cons["period_type"], cons["period_end"])
        cons = cons.sort_values("as_of", kind="mergesort").reset_index(drop=True)
        q.log("consensus", "output", len(cons))
    else:
        cons = None

    # --- point-in-time helper: trailing typical |actual| per security ------------------
    lag_days = pd.Timedelta(days=cfg.skill.actual_lag_days)
    levels = act.sort_values(["security_id", "period_type", "announce_date"], kind="mergesort").reset_index(drop=True)
    grp = levels.groupby(["security_id", "period_type"], sort=False)
    levels["abs_actual"] = levels["actual_value"].abs()
    levels["abs_change"] = grp["actual_value"].diff().abs()
    roll = lambda col: (
        levels.groupby(["security_id", "period_type"], sort=False)[col]
        .rolling(cfg.scale.trailing_periods, min_periods=1).mean()
        .reset_index(level=[0, 1], drop=True)
    )
    levels["trailing_mean"] = roll("actual_value")
    levels["trailing_abs"] = roll("abs_actual")
    levels["trailing_vol"] = roll("abs_change")
    levels["available_date"] = levels["announce_date"] + lag_days
    levels = levels[["security_id", "period_type", "available_date", "trailing_mean", "trailing_abs", "trailing_vol"]]
    levels = levels.sort_values("available_date", kind="mergesort").reset_index(drop=True)

    # The estimator's previous number for the same target (revision size for cluster detection).
    # Within a day, a later estimate_date supersedes an earlier one.
    est = est.sort_values(TARGET + ["estimator_id", "available_date", "estimate_date"], kind="mergesort")
    est["prev_value"] = est.groupby(TARGET + ["estimator_id"], sort=False)["value"].shift(1)
    est = est.sort_values(["available_date", "estimate_date"], kind="mergesort").reset_index(drop=True)
    est["row_id"] = np.arange(len(est))
    q.log("estimates", "output", len(est))
    q.log("actuals", "output", len(act))

    return PreparedData(
        estimates=est,
        actuals=act,
        levels=levels,
        securities=sec.reset_index(drop=True),
        stops=stops if stops is not None and len(stops) else None,
        exclusions=excl if excl is not None and len(excl) else None,
        prices=_clean_prices(prices, q),
        consensus=cons,
        quality=q.frame(),
        config=cfg,
    )
