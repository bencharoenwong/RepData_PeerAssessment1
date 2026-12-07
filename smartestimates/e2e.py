"""End-to-end robustness study: simulate worlds, run the full pipeline, score every method.

One run: simulate (WRDS-style raw tables) -> mapping -> prepare -> engine with measured,
point-in-time skills -> weekly backtest after a burn-in -> score against actuals. The same
backtest is repeated with the true skills (oracle) as an upper bound on what weighting
can achieve. Scenarios vary the skill structure and the data quality.

Each default run also tests the trading signals (signals.py) with the research harness:
from the engine output, and from the simulated consensus history alone (the
consensus-only path), against the next surprise, the announcement return and 21-day
returns. Simulated prices react to surprises against the consensus, so a signal that
predicts surprises should predict announcement returns; in the null world, skill-based
signals should add nothing beyond recency (ps_recency).
"""
from __future__ import annotations

import dataclasses as dc
import json
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from .config import EngineConfig
from .engine import SmartEstimateEngine
from .evaluate import attach_actuals, score, skill_recovery, surprise_hits
from .prepare import prepare
from .research import (add_forward_returns, add_forward_surprise, event_sample, neutralize, one_per_security,
                       panel_regression, signal_report, thin_dates)
from .signals import build_signals, consensus_panel
from .simulate import SimConfig, simulate
from .snapshot import REASONS

SCENARIOS: dict[str, SimConfig] = {
    "decomposed": SimConfig(skill_mode="decomposed"),
    "aligned": SimConfig(skill_mode="aligned"),
    "null": SimConfig(skill_mode="homogeneous"),
    "dirty": SimConfig(skill_mode="decomposed").dirty(),
    "crash": SimConfig(skill_mode="decomposed", crash_quarters=(12, 13)),
    "sparse": SimConfig(skill_mode="decomposed", n_brokers=45, firms_covered=(3, 8)),
}
SCENARIO_NOTES = {
    "decomposed": "industry and firm skill drawn independently per broker",
    "aligned": "industry skill = firm skill (one skill per broker)",
    "null": "all brokers equally skilled: weighting should not help",
    "dirty": "decomposed + split/decimal/sign errors, duplicates, conflicts, NaNs, post-announcement rows, 5% unknown industry",
    "crash": "decomposed + a -3 sd industry shock in all industries for two quarters",
    "sparse": "decomposed with 45 brokers covering 3-8 firms each (about 3 per firm)",
}
METHODS = ["consensus_median", "filtered_mean", "est_recency", "est_accuracy", "est_decomposed"]
BURN_IN_MONTHS = 27
ENGINE_SIGNALS = ["ps", "ps_accuracy", "ps_recency", "ps_skill", "ps_industry_skill", "ps_firm_skill", "ps_industry",
                  "ps_firm", "ps_clean", "rev_4w", "breadth", "cluster_30d", "sue", "peer_sue"]
CONSENSUS_SIGNALS = ["rev_4w", "rev_13w", "ind_rev_4w", "firm_rev_4w", "breadth", "dispersion", "coverage_chg",
                     "sue", "peer_sue"]
# Two joint regressions: does skill weighting add to recency, and which part of it (industry
# or firm) carries the information, each next to the known consensus signals.
FM_MODELS = {
    "skill": ["ps_recency", "ps_skill", "rev_4w", "sue", "peer_sue"],
    "skill_parts": ["ps_recency", "ps_industry_skill", "ps_firm_skill", "rev_4w", "sue", "peer_sue"],
}


def signal_study(panel: pd.DataFrame, data, signals, tag: dict) -> list[dict]:
    """Signal tests on one panel: event-level ICs by report season (next surprise; event
    return on the tradable sample), 21-day returns on non-overlapping dates, and a pooled
    regression of what each signal adds. t-stats are clustered by security and season/date."""
    sig = build_signals(panel, data)
    one = add_forward_returns(one_per_security(add_forward_surprise(sig, data)), data, horizons=(21,))
    one = neutralize(one, ["ret_21d"])
    events = event_sample(one, max_days=30)
    trades = event_sample(one, max_days=30, tradable=True)
    out = []
    rep = pd.concat([
        signal_report(events, signals, targets=("fwd_surprise",), by="season"),
        signal_report(trades, signals, targets=("event_ret",), by="season"),
        signal_report(thin_dates(one, 28), signals, targets=("ret_21d_industry_neutral",)),
    ])
    out += [{**tag, "kind": "ic", **r} for r in rep.to_dict("records")]
    for model, cols in FM_MODELS.items():
        if all(c in sig.columns for c in cols):
            reg = panel_regression(events, cols, "fwd_surprise", by="season")
            out += [{**tag, "kind": "regression", "model": model, "target": "fwd_surprise", **r}
                    for r in reg.to_dict("records")]
    return out


def _engine_config(variant: str) -> EngineConfig:
    base = EngineConfig()
    if variant == "default":
        return base
    if variant == "no_cluster":
        return dc.replace(base, filters=dc.replace(base.filters, cluster_enabled=False))
    if variant == "recency_90d":
        return dc.replace(base, combine=dc.replace(base.combine, recency_halflife_days=90))
    if variant == "no_recency":
        return dc.replace(base, combine=dc.replace(base.combine, recency_halflife_days=100000))
    if variant == "light_shrinkage":
        return dc.replace(base, skill=dc.replace(base.skill, prior_strength=2.0, prior_strength_industry=4.0,
                                                 prior_strength_firm=2.0))
    if variant == "strong_shrinkage":
        return dc.replace(base, skill=dc.replace(base.skill, prior_strength=8.0, prior_strength_industry=16.0,
                                                 prior_strength_firm=8.0))
    raise ValueError(f"unknown variant {variant!r}")


def run_one(scenario: str, seed: int, variant: str = "default", oracle: bool = True,
            sim_overrides: dict | None = None) -> dict:
    """One simulated world through the whole pipeline. Returns metric rows plus diagnostics."""
    t0 = time.time()
    sim_cfg = dc.replace(SCENARIOS[scenario], seed=seed, **(sim_overrides or {}))
    sim = simulate(sim_cfg)
    cfg = _engine_config(variant)
    data = prepare(sim.source().load(), cfg)
    t_prep = time.time()
    engine = SmartEstimateEngine(data, cfg)
    t_skill = time.time()
    dates = pd.date_range(pd.Timestamp(sim_cfg.start) + pd.DateOffset(months=BURN_IN_MONTHS), sim.end, freq="W-FRI")
    summary = engine.run(dates).summary
    ev = attach_actuals(summary, data)
    t_run = time.time()

    rows = []
    tag = {"scenario": scenario, "seed": seed, "variant": variant}
    for scale_name, frame, col in (("level", ev, "level_scale"), ("price", ev.loc[ev["price"].notna()], "price")):
        # Against the vendor-style mean (cleaning + weighting) and the filtered mean (weighting only).
        for baseline in ("consensus_mean", "filtered_mean"):
            sc = score(frame, METHODS + ["consensus_mean"], baseline=baseline, scale_col=col)
            for r in sc.to_dict("records"):
                rows.append({**tag, "skills": "measured", "scale": scale_name, "baseline": baseline, **r})
    if oracle:
        ev_o = attach_actuals(SmartEstimateEngine(data, cfg, skills=sim.oracle_skills()).run(dates).summary, data)
        for baseline in ("consensus_mean", "filtered_mean"):
            so = score(ev_o, ["est_accuracy", "est_decomposed"], baseline=baseline)
            for r in so.to_dict("records"):
                rows.append({**tag, "skills": "oracle", "scale": "level", "baseline": baseline, **r})

    hits = surprise_hits(ev)
    both = hits.set_index("direction").loc["both"] if len(hits) else pd.Series(dtype=float)
    rec = skill_recovery(engine.skills_as_of(sim.end), sim.truth["brokers"])
    q = data.quality.set_index(["table", "step"])["rows"]
    excl = ev[[f"n_excluded_{r}" for r in REASONS]].sum()
    diag = {
        "scenario": scenario, "seed": seed, "variant": variant,
        "n_estimate_rows": int(len(data.estimates)), "n_targets_scored": int(len(ev)),
        "ps_signals": float(both.get("n_signals", np.nan)), "ps_coverage": float(both.get("coverage", np.nan)),
        "ps_hit_rate": float(both.get("hit_rate", np.nan)), "ps_p_value": float(both.get("p_value_vs_50pct", np.nan)),
        "ps_base_rate": float(both.get("base_rate", np.nan)), "ps_p_vs_base": float(both.get("p_value_vs_base", np.nan)),
        **{f"skill_{k}": v for k, v in rec.items() if k != "n_brokers"},
        **{f"dq_{step}": int(v) for (table, step), v in q.items() if table == "estimates" and step not in ("input", "output")},
        **{f"excluded_{k.replace('n_excluded_', '')}": int(v) for k, v in excl.items()},
        "injected": sim.truth["corruptions"]["kind"].value_counts().to_dict(),
        "seconds_prepare": t_prep - t0, "seconds_skills": t_skill - t_prep, "seconds_backtest": t_run - t_skill,
        "n_as_of_dates": len(dates),
    }
    signal_rows = []
    if variant == "default":
        signal_rows += signal_study(summary, data, ENGINE_SIGNALS, {**tag, "source": "engine"})
        bundle = sim.source().load()
        bundle.estimates = None
        cdata = prepare(bundle, cfg)
        signal_rows += signal_study(consensus_panel(cdata, dates), cdata, CONSENSUS_SIGNALS, {**tag, "source": "consensus"})
        diag["seconds_signals"] = time.time() - t_run
    return {"rows": rows, "diag": diag, "signals": signal_rows}


def _run_job(job):
    return run_one(*job)


def run_study(scenarios=None, seeds=(1, 2, 3, 4, 5), variants=("default",), workers: int = 4,
              variant_scenarios=("decomposed",), variant_seeds=(1, 2, 3)) -> tuple[pd.DataFrame, pd.DataFrame]:
    scenarios = list(scenarios or SCENARIOS)
    jobs = [(s, seed, "default", True) for s in scenarios for seed in seeds]
    jobs += [(s, seed, v, False) for v in variants if v != "default" for s in variant_scenarios for seed in variant_seeds]
    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_run_job, jobs))
    else:
        results = [_run_job(j) for j in jobs]
    rows = pd.DataFrame([r for res in results for r in res["rows"]])
    diags = pd.DataFrame([res["diag"] for res in results])
    signals = pd.DataFrame([r for res in results for r in res.get("signals", [])])
    return rows, diags, signals


def scale_test(n_industries: int = 30, firms_per_industry: int = 40, n_brokers: int = 700,
               n_quarters: int = 24, n_dates: int = 8) -> dict:
    """Timings on a larger universe (about 1,200 firms) to size real-data runs."""
    cfg = SimConfig(seed=7, n_industries=n_industries, firms_per_industry=firms_per_industry,
                    n_brokers=n_brokers, n_quarters=n_quarters)
    t0 = time.time()
    sim = simulate(cfg)
    t1 = time.time()
    data = prepare(sim.source().load())
    t2 = time.time()
    engine = SmartEstimateEngine(data)
    t3 = time.time()
    dates = pd.date_range(sim.end - pd.DateOffset(months=6), sim.end, freq="W-FRI")[:n_dates]
    res = engine.run(dates)
    t4 = time.time()
    return {
        "firms": n_industries * firms_per_industry, "brokers": n_brokers, "quarters": n_quarters,
        "estimate_rows": len(data.estimates), "actuals": len(data.actuals),
        "seconds_simulate": t1 - t0, "seconds_prepare": t2 - t1, "seconds_skills": t3 - t2,
        "seconds_per_as_of_date": (t4 - t3) / len(dates), "targets_per_date": len(res.summary) / len(dates),
    }


def summarize(rows: pd.DataFrame) -> pd.DataFrame:
    """Mean and spread across seeds of each method's RMSE ratio vs each baseline."""
    r = rows.loc[(rows["method"] != rows["baseline"]) & (rows["variant"] == "default")]
    g = r.groupby(["scenario", "baseline", "skills", "scale", "horizon", "method"])
    out = g.agg(
        seeds=("seed", "nunique"), rmse_ratio=("rmse_ratio", "mean"), rmse_ratio_sd=("rmse_ratio", "std"),
        mae_ratio=("mae_ratio", "mean"), dm_t=("dm_t", "mean"),
        seeds_better=("rmse_ratio", lambda s: int((s < 1).sum())),
    ).reset_index()
    return out


def _fmt(x, digits=3):
    return "" if pd.isna(x) else f"{x:.{digits}f}"


def _pct(x):
    return "" if pd.isna(x) else f"{100 * (x - 1):+.1f}%"


def signal_tables(signals: pd.DataFrame) -> str:
    """Mean IC (and mean t) across seeds per signal and scenario, for each source and target."""
    if signals is None or signals.empty:
        return ""
    out = []
    ic = signals.loc[signals["kind"] == "ic"]
    scen = [x for x in SCENARIOS if x in set(ic["scenario"])]
    titles = {"fwd_surprise": "next surprise vs consensus (one row per target, last as-of 1-30 days before the report; ICs by report season)",
              "event_ret": "return from the next close to the close one trading day after the report (last as-of where that trade was possible)",
              "ret_21d_industry_neutral": "21-day return minus the industry mean (as-of dates 4 weeks apart)"}
    for source, label in (("engine", "from broker detail (engine output)"), ("consensus", "from the consensus history alone")):
        for target, title in titles.items():
            sub = ic.loc[(ic["source"] == source) & (ic["target"] == target)]
            if sub.empty:
                continue
            g = sub.groupby(["signal", "scenario"]).agg(ic=("mean_ic", "mean"), t=("ic_t", "mean"))
            order = [x for x in (ENGINE_SIGNALS if source == "engine" else CONSENSUS_SIGNALS) if x in set(sub["signal"])]
            out.append(f"\n### Signals {label}: rank IC with the {title}\n")
            out.append("Mean of per-season ICs across seeds; in brackets the mean t-stat of the pooled rank slope, "
                       "clustered by security and season (date).\n")
            out.append("| signal | " + " | ".join(scen) + " |")
            out.append("|---|" + "---|" * len(scen))
            for sig in order:
                cells = []
                for sc in scen:
                    if (sig, sc) in g.index:
                        r = g.loc[(sig, sc)]
                        cells.append(f"{r['ic']:+.3f} ({r['t']:+.1f})")
                    else:
                        cells.append("")
                out.append(f"| {sig} | " + " | ".join(cells) + " |")
    fm = signals.loc[(signals["kind"] == "regression") & (signals["source"] == "engine")]
    for model, cols in FM_MODELS.items():
        sub = fm.loc[fm["model"] == model] if "model" in fm.columns else fm.iloc[:0]
        if sub.empty:
            continue
        g = sub.groupby(["signal", "scenario"]).agg(t=("t", "mean"))
        out.append(f"\n### What each signal adds: t-stats from one pooled regression of the next surprise's rank on "
                   f"{', '.join(cols)} (ranks within report season; clustered by security and season; mean across seeds)\n")
        out.append("| signal | " + " | ".join(scen) + " |")
        out.append("|---|" + "---|" * len(scen))
        for sig in cols:
            out.append(f"| {sig} | " + " | ".join(f"{g.loc[(sig, sc), 't']:+.1f}" if (sig, sc) in g.index else ""
                                                    for sc in scen) + " |")
    return "\n".join(out)


def report_tables(rows: pd.DataFrame, diags: pd.DataFrame, scale: dict | None = None,
                  signals: pd.DataFrame | None = None) -> str:
    """Markdown tables of the measured results (no interpretation)."""
    s = summarize(rows)
    out = []
    seeds = int(diags.loc[diags["variant"] == "default", "seed"].nunique())

    def head(baseline, scale_name, skills="measured", horizon="all"):
        sub = s[(s["baseline"] == baseline) & (s["scale"] == scale_name) & (s["skills"] == skills) & (s["horizon"] == horizon)]
        return sub.set_index(["scenario", "method"])

    for baseline, title in (("filtered_mean", "weighting only: vs the filtered mean"),
                            ("consensus_mean", "cleaning + weighting: vs the vendor-style mean")):
        out.append(f"\n### RMSE change, {title} ({seeds} seeds; mean, with seeds improved and mean t)\n")
        out.append("t: squared-error improvement, one observation per target, clustered by security and report "
                   "quarter (about 11 quarters per world, so |t| > 2.2 is significant at 5%).\n")
        out.append("| scenario | method | level scale | seeds better | t | price scale | seeds better |")
        out.append("|---|---|---|---|---|---|---|")
        lv, px = head(baseline, "level"), head(baseline, "price")
        for scen in SCENARIOS:
            for m in ("est_recency", "est_accuracy", "est_decomposed") + (("filtered_mean",) if baseline == "consensus_mean" else ()):
                if (scen, m) not in lv.index:
                    continue
                a, b = lv.loc[(scen, m)], px.loc[(scen, m)] if (scen, m) in px.index else None
                out.append(f"| {scen} | {m} | {_pct(a['rmse_ratio'])} | {int(a['seeds_better'])}/{int(a['seeds'])} | "
                           f"{_fmt(a['dm_t'], 1)} | {_pct(b['rmse_ratio']) if b is not None else ''} | "
                           f"{(str(int(b['seeds_better'])) + '/' + str(int(b['seeds']))) if b is not None else ''} |")

    ran = [x for x in SCENARIOS if x in set(s["scenario"])]
    out.append("\n### Decomposed vs filtered mean by horizon (days to the report, level scale)\n")
    out.append("| scenario | 1-30d | 31-90d | 91-180d | 181-400d |")
    out.append("|---|---|---|---|---|")
    hz = s[(s["baseline"] == "filtered_mean") & (s["scale"] == "level") & (s["skills"] == "measured") & (s["method"] == "est_decomposed")]
    for scen in ran:
        h = hz[hz["scenario"] == scen].set_index("horizon")["rmse_ratio"]
        out.append(f"| {scen} | " + " | ".join(_pct(h.get(k)) for k in ("1-30d", "31-90d", "91-180d", "181-400d")) + " |")

    out.append("\n### Measured vs true skills (oracle), vs filtered mean, level scale\n")
    out.append("| scenario | accuracy (measured) | accuracy (true skills) | decomposed (measured) | decomposed (true skills) |")
    out.append("|---|---|---|---|---|")
    me, orc = head("filtered_mean", "level"), head("filtered_mean", "level", skills="oracle")
    for scen in ran:
        cells = []
        for m in ("est_accuracy", "est_decomposed"):
            cells += [_pct(me.loc[(scen, m), "rmse_ratio"]) if (scen, m) in me.index else "",
                      _pct(orc.loc[(scen, m), "rmse_ratio"]) if (scen, m) in orc.index else ""]
        out.append(f"| {scen} | " + " | ".join(cells) + " |")

    d = diags[diags["variant"] == "default"].groupby("scenario")
    out.append("\n### Predicted surprise (|PS| >= 2%, last as-of within 30 days of the report) and skill recovery\n")
    out.append("Hit rate: share of signals whose sign matches the actual surprise. Base rate: what a sign drawn with the "
               "same up/down mix would hit (the bar to clear).\n")
    out.append("| scenario | signals per seed | coverage | hit rate | base rate | industry skill rho | firm skill rho | industry vs true firm rho |")
    out.append("|---|---|---|---|---|---|---|---|")
    for scen in SCENARIOS:
        if scen not in d.groups:
            continue
        g = d.get_group(scen)
        out.append(f"| {scen} | {g['ps_signals'].mean():.0f} | {_fmt(g['ps_coverage'].mean(), 3)} | "
                   f"{_fmt(g['ps_hit_rate'].mean(), 3)} | {_fmt(g.get('ps_base_rate', pd.Series(dtype=float)).mean(), 3)} | "
                   f"{_fmt(g.get('skill_industry_vs_true_industry', pd.Series(dtype=float)).mean(), 2)} | "
                   f"{_fmt(g.get('skill_firm_vs_true_firm', pd.Series(dtype=float)).mean(), 2)} | "
                   f"{_fmt(g.get('skill_industry_vs_true_firm', pd.Series(dtype=float)).mean(), 2)} |")

    if "dirty" in d.groups and "injected" in diags.columns:
        g = d.get_group("dirty")
        inj = pd.DataFrame([json.loads(x) if isinstance(x, str) else x for x in g["injected"]]).sum()
        out.append("\n### Data problems injected vs caught (dirty scenario, summed over seeds)\n")
        out.append("| problem | injected rows | caught by |")
        out.append("|---|---|---|")
        out.append(f"| exact duplicates | {int(inj.get('duplicate', 0))} | prepare: {int(g['dq_duplicate'].sum())} dropped |")
        out.append(f"| conflicting duplicates | {int(inj.get('conflict', 0))} | prepare: {int(g['dq_conflicting_duplicate'].sum())} dropped |")
        out.append(f"| NaN values | {int(inj.get('nan', 0))} | prepare: {int(g['dq_non_finite_value'].sum())} dropped |")
        out.append(f"| estimates dated on/after the actual | {int(inj.get('post_announcement', 0))} | prepare: {int(g['dq_made_on_or_after_announcement'].sum())} dropped |")
        bad = int(inj.get("split", 0) + inj.get("decimal", 0) + inj.get("sign", 0))
        out.append(f"| split / decimal / sign errors | {bad} rows | outlier rule: {int(g['excluded_outlier'].sum())} exclusions across all as-of dates |")

    var = summarize_variants(rows)
    if len(var):
        out.append("\n### Sensitivity (decomposed scenario, vs filtered mean, level scale)\n")
        out.append("| variant | recency | accuracy | decomposed |")
        out.append("|---|---|---|---|")
        for v, r in var.iterrows():
            out.append(f"| {v} | {_pct(r.get('est_recency'))} | {_pct(r.get('est_accuracy'))} | {_pct(r.get('est_decomposed'))} |")

    sig_text = signal_tables(signals)
    if sig_text:
        out.append(sig_text)

    t = diags[diags["variant"] == "default"]
    out.append("\n### Run size and time per simulated world (mean)\n")
    out.append(f"- estimate rows after cleaning: {t['n_estimate_rows'].mean():,.0f}; scored (as-of, target) rows: {t['n_targets_scored'].mean():,.0f}")
    out.append(f"- prepare {t['seconds_prepare'].mean():.1f}s, skill records {t['seconds_skills'].mean():.1f}s, "
               f"backtest {t['seconds_backtest'].mean():.1f}s over {t['n_as_of_dates'].mean():.0f} weekly as-of dates")
    if scale:
        out.append(f"- scale test: {scale['firms']:,} firms, {scale['brokers']} brokers, {scale['estimate_rows']:,} estimate rows: "
                   f"prepare {scale['seconds_prepare']:.1f}s, skill records {scale['seconds_skills']:.1f}s, "
                   f"{scale['seconds_per_as_of_date']:.2f}s per as-of date ({scale['targets_per_date']:,.0f} targets)")
    return "\n".join(out)


def summarize_variants(rows: pd.DataFrame) -> pd.DataFrame:
    r = rows[(rows["scenario"] == "decomposed") & (rows["baseline"] == "filtered_mean") & (rows["scale"] == "level")
             & (rows["skills"] == "measured") & (rows["horizon"] == "all")]
    seeds = r.loc[r["variant"] != "default", "seed"].unique()
    if not len(seeds):
        return pd.DataFrame()
    r = r[r["seed"].isin(seeds)]
    return r.pivot_table(index="variant", columns="method", values="rmse_ratio", aggfunc="mean")
