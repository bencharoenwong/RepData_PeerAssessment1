"""Estimator skill, measured point-in-time and split into industry-level and firm-specific parts.

For every reported actual, each estimator's estimate is taken as it stood ``offset`` days
before the announcement (same exclusion rules as production) and scored as a scale-free
error ``e = (estimate - actual) / scale``.

* Total skill: e^2 relative to the average e^2 of all estimators on that firm-period
  (relative to peers on the same stock, as StarMine measures accuracy).
* Decomposition, per estimator x industry x calendar period with >= ``min_coverage`` firms:
  the mean of the estimator's errors across their firms is their industry-level (common)
  error; the deviations from that mean are their firm-specific errors. Exactly,
  mean(e^2) = mean(e)^2 + mean((e - mean(e))^2). We use the unbiased versions
  MSE_common = max(mean(e)^2 - var/n, 0) and MSE_firm = var, each relative to the
  average of peers in the same industry and period.

Records close on fixed dates that do not depend on which firms exist, so production and a
backtest on later data build identical records:

* total records: per firm-period at period end + ``close_days`` (only actuals reported by
  then count); one record per estimator and close date.
* industry / firm records: per calendar bucket at the last period end the bucket can hold
  plus ``close_days`` (a fiscal quarter ending in mid-May still belongs to Q1), since they
  compare an estimator's firms with each other.

Peers are compared only with records already closed. So the skill used at any date is
computable from what was known at that date, which the tests check by re-running on
truncated data.

Skill as of a date is the exponentially decayed average of usable records (half-life
``halflife_days``), one record per estimator and period (and industry, for the components).
Total skill is shrunk toward the average (1.0). Industry and firm skill are shrunk toward
the estimator's own total skill, since general skill carries over.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import EngineConfig
from .parallel import map_chunks, resolve_workers
from .prepare import PreparedData, bucket_last_period_end
from .schema import TARGET, as_of_day
from .snapshot import apply_exclusions, candidates_for_points

COMPONENTS = ("total", "industry", "firm")
_REC_COLS = ["estimator_id", "avail", "weight", "x"]


def industry_key(df: pd.DataFrame) -> pd.Series:
    """Industry code, or a per-security key when unknown (so no fake industry is formed)."""
    return df["industry"].astype(object).where(df["industry"].notna(), "SEC:" + df["security_id"].astype(str))


def score_estimates(data: PreparedData, config: EngineConfig, chunk_targets: int = 20000,
                    workers: int | None = 1) -> pd.DataFrame:
    """Included estimates at each evaluation offset before each reported actual, with scaled errors.

    Reported targets are scored in independent chunks; ``workers`` > 1 spreads them over
    processes with the same result as the serial run.
    """
    act = data.actuals
    if act.empty or data.estimates.empty:
        return pd.DataFrame()
    n = int(act["actual_value"].notna().sum())
    workers = resolve_workers(workers)
    if workers > 1:
        chunk_targets = max(1, min(chunk_targets, -(-n // (workers * 2))))
    starts = list(range(0, n, chunk_targets))
    parts = map_chunks(_score_chunks, (data, config, chunk_targets), starts, workers)
    out = [part for part in parts if len(part)]
    if not out:
        return pd.DataFrame()
    # One fixed row order, whatever the chunking, so every sum downstream adds up identically.
    scores = pd.concat(out, ignore_index=True)
    return scores.sort_values(TARGET + ["offset", "estimator_id"], kind="mergesort").reset_index(drop=True)


def _score_chunks(shared, starts) -> pd.DataFrame:
    """Score the chunks of reported targets beginning at ``starts`` (unit of work of a parallel build)."""
    data, config, chunk_targets = shared
    sk = config.skill
    act = data.actuals
    base = act.loc[act["actual_value"].notna(), TARGET + ["actual_value", "announce_date", "industry", "period_bucket"]]
    out = []
    for start in starts:
        chunk = base.iloc[start:start + chunk_targets]
        points = pd.concat(
            [chunk.assign(as_of=chunk["announce_date"] - pd.Timedelta(days=h), offset=h) for h in sk.eval_offsets_days],
            ignore_index=True,
        )
        cand, events = candidates_for_points(data, points, config)
        if cand.empty:
            continue
        scored = apply_exclusions(cand, events, data, config)
        inc = scored.loc[scored["included"]].copy()
        err = (inc["value"] - inc["actual_value"]) / inc["error_scale"]
        inc["err"] = err.clip(-config.scale.error_clip, config.scale.error_clip)
        close = pd.to_timedelta(inc["period_type"].map(sk.close_days).fillna(sk.default_close_days), unit="D")
        inc["avail"] = inc["period_end"] + close
        inc["avail_bucket"] = bucket_last_period_end(inc["period_type"], inc["period_end"]) + close
        # An actual is usable from announce + actual_lag_days; one that is not usable by the
        # close date is not in the record (otherwise a record used on its close day would
        # contain an actual announced that same day).
        inc["usable"] = inc["announce_date"] + pd.Timedelta(days=sk.actual_lag_days)
        inc = inc.loc[(inc["usable"] <= inc["avail_bucket"]).to_numpy()]      # reported too late to score
        out.append(inc[TARGET + ["estimator_id", "offset", "industry", "period_bucket", "announce_date", "usable",
                                 "avail", "avail_bucket", "err"]])
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def _peer_mean_as_of(df: pd.DataFrame, keys: list[str], col: str) -> tuple[pd.Series, pd.Series]:
    """Mean of ``col`` over records in the same group that closed no later than each record."""
    d = df.sort_values(keys + ["avail"], kind="mergesort")
    g = d.groupby(keys, sort=False)
    csum, ccount = g[col].cumsum(), g.cumcount() + 1
    ties = [d[k] for k in keys] + [d["avail"]]
    total = csum.groupby(ties, sort=False).transform("last")
    count = ccount.groupby(ties, sort=False).transform("last")
    return (total / count).reindex(df.index), count.reindex(df.index)


def build_records(scores: pd.DataFrame, config: EngineConfig) -> dict[str, pd.DataFrame]:
    """Skill records per component: estimator_id, avail, weight, x (relative MSE; 1 = peer average)."""
    sk = config.skill
    empty = pd.DataFrame(columns=_REC_COLS)
    if scores.empty:
        return {c: empty for c in COMPONENTS}
    n_off = len(sk.eval_offsets_days)

    # Total: each estimate vs the other estimates on the same firm-period, then averaged
    # over the estimator's firms in that period (one record per estimator and period).
    tgt = TARGET + ["offset"]
    on_time = scores.loc[(scores["usable"] <= scores["avail"]).to_numpy()]
    n_peers = on_time.groupby(tgt, sort=False)["err"].transform("size")
    t = on_time.loc[n_peers >= sk.min_peers].copy()
    sq = t["err"] ** 2
    peer = sq.groupby([t[k] for k in tgt], sort=False).transform("mean")
    t["rel"] = ((sq + sk.eps) / (peer + sk.eps)).clip(upper=sk.rel_cap)
    total = (
        t.groupby(["estimator_id", "period_type", "period_bucket", "offset", "avail"], sort=False)
        .agg(x=("rel", "mean"))
        .reset_index()
        .assign(weight=1.0 / n_off)
    )[_REC_COLS]

    # Decomposition across the firms an estimator covers in one industry and period.
    s = scores.assign(ind_key=industry_key(scores), avail=scores["avail_bucket"])
    keys = ["estimator_id", "ind_key", "period_type", "period_bucket", "offset"]
    agg = (
        s.groupby(keys, sort=False)
        .agg(n=("err", "size"), mean=("err", "mean"), var=("err", "var"), avail=("avail", "max"))
        .reset_index()
    )
    agg = agg.loc[agg["n"] >= sk.min_coverage].copy()
    agg["mse_industry"] = (agg["mean"] ** 2 - agg["var"] / agg["n"]).clip(lower=0.0)
    agg["mse_firm"] = agg["var"]
    agg["weight"] = 1.0 / n_off
    peers = ["ind_key", "period_type", "period_bucket", "offset"]
    comps = {}
    for comp in ("industry", "firm"):
        col = f"mse_{comp}"
        pm, pc = _peer_mean_as_of(agg, peers, col)
        x = ((agg[col] + sk.eps) / (pm + sk.eps)).clip(upper=sk.rel_cap)
        comps[comp] = agg.assign(x=x).loc[(pc >= sk.min_peers).to_numpy(), _REC_COLS]
    return {"total": total.reset_index(drop=True), **{k: v.reset_index(drop=True) for k, v in comps.items()}}


def _cumulate(rec: pd.DataFrame, t0: pd.Timestamp, halflife: float) -> pd.DataFrame:
    if rec.empty:
        return pd.DataFrame(columns=["estimator_id", "avail", "ca", "cax"])
    r = rec.sort_values(["estimator_id", "avail"], kind="mergesort")
    growth = np.exp2((r["avail"] - t0).dt.days.to_numpy() / halflife)
    wa = r["weight"].to_numpy(float) * growth
    r = pd.DataFrame({
        "estimator_id": r["estimator_id"].to_numpy(),
        "avail": r["avail"].to_numpy(),
        "ca": wa,
        "cax": wa * r["x"].to_numpy(float),
    })
    r[["ca", "cax"]] = r.groupby("estimator_id", sort=False)[["ca", "cax"]].cumsum()
    r = r.drop_duplicates(["estimator_id", "avail"], keep="last")
    return r.sort_values("avail", kind="mergesort").reset_index(drop=True)


@dataclass
class SkillModel:
    """Cumulative, decay-weighted skill records; query any as-of date in O(estimators)."""

    cumulative: dict[str, pd.DataFrame]
    t0: pd.Timestamp
    config: EngineConfig
    scores: pd.DataFrame | None = None

    @classmethod
    def build(cls, data: PreparedData, config: EngineConfig, keep_scores: bool = False,
              workers: int | None = 1) -> "SkillModel":
        scores = score_estimates(data, config, workers=workers)
        records = build_records(scores, config)
        avails = [r["avail"].min() for r in records.values() if len(r)]
        t0 = min(avails) if avails else pd.Timestamp("2000-01-01")
        hl = float(config.skill.halflife_days)
        cumulative = {c: _cumulate(records[c], t0, hl) for c in COMPONENTS}
        return cls(cumulative=cumulative, t0=t0, config=config, scores=scores if keep_scores else None)

    def as_of(self, as_of, estimators=None) -> pd.DataFrame:
        """Relative MSE (1 = peer average, lower = better) and decayed evidence per estimator."""
        sk = self.config.skill
        tau = as_of_day(as_of)
        if estimators is None:
            ids = [c["estimator_id"] for c in self.cumulative.values() if len(c)]
            estimators = pd.unique(np.concatenate([np.asarray(i, dtype=object) for i in ids])) if ids else []
        q = pd.DataFrame({"estimator_id": pd.Series(estimators, dtype=object).drop_duplicates().to_numpy()})
        q["as_of"] = tau
        decay = np.exp2(-(tau - self.t0).days / float(sk.halflife_days))
        out = q[["estimator_id"]].copy()
        for comp in COMPONENTS:
            cum = self.cumulative[comp]
            if cum.empty or q.empty:
                rel, mass = np.full(len(q), np.nan), np.zeros(len(q))
            else:
                m = pd.merge_asof(q, cum, left_on="as_of", right_on="avail", by="estimator_id", direction="backward")
                with np.errstate(invalid="ignore", divide="ignore"):
                    rel = (m["cax"] / m["ca"]).to_numpy(float)
                mass = (decay * m["ca"]).fillna(0.0).to_numpy(float)
            out[f"raw_{comp}"] = rel
            out[f"evidence_{comp}"] = mass

        def shrink(raw, mass, prior, strength):
            raw = np.where(np.isfinite(raw), raw, prior)
            return (mass * raw + strength * prior) / (mass + strength)

        out["rel_total"] = shrink(out["raw_total"], out["evidence_total"], 1.0, sk.prior_strength)
        out["rel_industry"] = shrink(out["raw_industry"], out["evidence_industry"], out["rel_total"], sk.prior_strength_industry)
        out["rel_firm"] = shrink(out["raw_firm"], out["evidence_firm"], out["rel_total"], sk.prior_strength_firm)
        return out.drop(columns=[f"raw_{c}" for c in COMPONENTS])
