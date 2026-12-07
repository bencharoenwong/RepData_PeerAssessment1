"""Command line: ``python -m smartestimates {discover,run,simulate,e2e}``.

discover  what the database holds, which path it supports, open questions (read-only)
run       estimates and/or trading signals from a JSON/YAML run file
simulate  write a synthetic I/B/E/S-style dataset (WRDS column names) to a folder
e2e       run the end-to-end robustness study and write the measured tables

A run file (JSON or YAML)::

    {
      "source": {"type": "files", "mapping": "wrds",
                 "paths": {"estimates": "det_epsus.csv", "actuals": "act_epsus.csv",
                           "securities": "industry.csv", "consensus": "statsum_epsus.csv",
                           "prices": "prices.csv"}},
      "mode": "detail",                  # or "consensus": vendor consensus history only
      "engine": {"combine": {"method": "decomposed"}},
      "dates": {"start": "2024-01-05", "end": "2026-12-04", "freq": "W-FRI"},
      "signals": true,                   # signals.csv (+ research reports when actuals allow)
      "output_dir": "smartestimates_out"
    }

Snowflake: ``"source": {"type": "snowflake", "table_schema": "DBO", "start": "2021-01-01",
"end": "2026-12-31", "tables": ["actuals", "consensus", "securities"], "queries":
"discover_out/queries.json"}`` with credentials in SNOWFLAKE_* environment variables.
``mapping`` may be a name or {"base": "qa_v2", "tables": {...overrides...}}: see
mappings.source_map_from_spec and docs/data_schema.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

RUN_FILE_EXAMPLE = {
    "source": {"type": "files", "mapping": "wrds",
               "paths": {"estimates": "det_epsus.csv", "actuals": "act_epsus.csv", "securities": "industry.csv"}},
    "mode": "detail",
    "engine": {"filters": {"max_age_days": 120}, "combine": {"method": "decomposed"}},
    "dates": {"start": "2024-01-05", "end": "2026-12-04", "freq": "W-FRI"},
    "signals": True,
    "output_dir": "smartestimates_out",
}


def _load(path: str) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith((".yaml", ".yml")):
        import yaml

        return yaml.safe_load(text)
    return json.loads(text)


def _queries(spec) -> dict:
    if spec is None:
        return {}
    if isinstance(spec, str):
        return json.loads(Path(spec).read_text(encoding="utf-8"))
    return dict(spec)


def _source(spec: dict, mode: str = "detail"):
    from .mappings import QA_V2_QUERIES, source_map_from_spec
    from .sources import FileSource, snowflake_source

    kind = spec.get("type", "files")
    mapping_spec = spec.get("mapping", "wrds" if kind == "files" else "qa_v2")
    if kind == "files":
        if isinstance(mapping_spec, str) and spec.get("mapping_options"):
            mapping_spec = {"base": mapping_spec, "options": spec["mapping_options"]}
        return FileSource(spec["paths"], source_map_from_spec(mapping_spec)), {}
    if kind == "snowflake":
        if isinstance(mapping_spec, str) and mapping_spec == "qa_v2":
            mapping_spec = {"base": "qa_v2", "options": {"strict_pit": spec.get("strict_pit", False)}}
        queries = _queries(spec.get("queries"))
        tables = spec.get("tables")
        available = {**QA_V2_QUERIES, **queries}
        if tables is None:
            # Load only what the mode uses: consensus mode needs no broker detail, and detail
            # mode does not read the consensus history (one failing query would stop the run).
            wanted = (("actuals", "consensus", "securities", "prices") if mode == "consensus"
                      else ("estimates", "actuals", "securities", "stops", "exclusions", "prices"))
            tables = [t for t in wanted if t in available]
        src = snowflake_source(queries=queries, mapping=source_map_from_spec(mapping_spec),
                               table_schema=spec.get("table_schema", "DBO"), measure=spec.get("measure", 9),
                               tables=tables)
        return src, {"start": spec["start"], "end": spec["end"]}
    raise ValueError(f"unknown source type {kind!r} (use 'files' or 'snowflake')")


def _dates(spec: dict):
    if "as_of" in spec:
        return [spec["as_of"]]
    d = spec["dates"]
    return pd.date_range(d["start"], d["end"], freq=d.get("freq", "W-FRI"))


# Joint regressions run by default, each where its signals exist: does skill weighting add
# to recency, through which part, and which consensus signals carry separate information.
FM_DEFAULT = {
    "skill": ["ps_recency", "ps_skill", "rev_4w", "sue", "peer_sue"],
    "skill_parts": ["ps_recency", "ps_industry_skill", "ps_firm_skill", "rev_4w", "sue", "peer_sue"],
    "consensus": ["rev_4w", "breadth", "dispersion", "sue", "peer_sue"],
}


def research_outputs(sig: pd.DataFrame, data, out: Path, research: dict) -> list[str]:
    """Signal tests next to the signals: event-level (by report season) and on returns."""
    from .research import (add_forward_returns, add_forward_surprise, event_sample, neutralize,
                           one_per_security, panel_regression, signal_report, thin_dates)
    from .signals import SIGNALS

    names = [s for s in SIGNALS if s in sig.columns]
    written = []
    horizons = tuple(research.get("horizons", (5, 21, 63)))
    one = one_per_security(add_forward_surprise(sig, data))       # one target per stock and date
    if data.prices is not None:
        one = add_forward_returns(one, data, horizons=horizons, event_days=research.get("event_days", 30))
    events = event_sample(one, max_days=research.get("event_days", 30))
    if len(events):
        reports = [signal_report(events, names, targets=("fwd_surprise",), by="season")]
        if "event_ret" in one.columns:
            trades = event_sample(one, max_days=research.get("event_days", 30), tradable=True)
            reports.append(signal_report(trades, names, targets=("event_ret",), by="season"))
        pd.concat(reports, ignore_index=True).to_csv(out / "signal_report_events.csv", index=False)
        written.append("signal_report_events.csv")
        models = research.get("regressions", FM_DEFAULT)
        if isinstance(models, list):
            models = {"custom": models}
        regs = [panel_regression(events, cols, "fwd_surprise", by="season").assign(model=name)
                for name, cols in models.items() if all(c in events.columns for c in cols)]
        if regs:
            pd.concat(regs, ignore_index=True).to_csv(out / "signal_regressions.csv", index=False)
            written.append("signal_regressions.csv")
    rets = [f"ret_{h}d" for h in horizons if f"ret_{h}d" in one.columns]
    if rets:
        one = neutralize(one, rets)
        reports = [signal_report(thin_dates(one, h), names, targets=(f"ret_{h}d", f"ret_{h}d_industry_neutral"), lags=1)
                   for h in horizons]
        pd.concat(reports, ignore_index=True).to_csv(out / "signal_report_returns.csv", index=False)
        written.append("signal_report_returns.csv")
    return written


def cmd_run(args) -> int:
    from .config import EngineConfig
    from .engine import SmartEstimateEngine
    from .prepare import prepare
    from .signals import build_signals, consensus_panel, history_dates

    spec = _load(args.config)
    cfg = EngineConfig.from_dict(spec.get("engine"))
    mode = spec.get("mode", "detail")
    if mode not in ("detail", "consensus"):
        raise ValueError("mode must be 'detail' or 'consensus'")
    source, params = _source(spec["source"], mode)
    bundle = source.load(**params)
    if mode == "consensus":
        bundle.estimates = None
    data = prepare(bundle, cfg)
    dates = pd.DatetimeIndex(sorted({pd.Timestamp(d).normalize() for d in _dates(spec)}))
    # Signals read the panel's own history (revisions, surprises): build it over a look-back
    # grid and report only the requested dates.
    run_dates = (history_dates(dates, spec.get("research", {}).get("lookback_days", 400))
                 if spec.get("signals") else dates)
    out = Path(spec.get("output_dir", "smartestimates_out"))
    out.mkdir(parents=True, exist_ok=True)
    written = []
    if mode == "detail":
        engine = SmartEstimateEngine(data, cfg)
        res = engine.run(run_dates, detail=bool(spec.get("detail")),
                         progress=lambda i, n: print(f"\r{i}/{n} as-of dates", end="", file=sys.stderr))
        print(file=sys.stderr)
        panel = res.summary
        panel.loc[panel["as_of"].isin(dates)].to_csv(out / "summary.csv", index=False)
        written.append("summary.csv")
        if res.detail is not None:
            res.detail.loc[res.detail["as_of"].isin(dates)].to_csv(out / "detail.csv", index=False)
            written.append("detail.csv")
    else:
        panel = consensus_panel(data, run_dates, cfg)
        panel.loc[panel["as_of"].isin(dates)].to_csv(out / "consensus_panel.csv", index=False)
        written.append("consensus_panel.csv")
    if spec.get("signals"):
        sig = build_signals(panel, data)
        sig = sig.loc[sig["as_of"].isin(dates)].reset_index(drop=True)
        sig.to_csv(out / "signals.csv", index=False)
        written.append("signals.csv")
        written += research_outputs(sig, data, out, spec.get("research", {}))
    data.quality.to_csv(out / "quality.csv", index=False)
    (out / "config.json").write_text(json.dumps({"config_id": cfg.config_id, "mode": mode, **cfg.to_dict()},
                                                indent=2, default=str))
    print(f"{int(panel['as_of'].isin(dates).sum()):,} rows for {len(dates)} as-of dates ({mode}) -> {out}/: {', '.join(written)} "
          f"(config {cfg.config_id})")
    return 0


def cmd_discover(args) -> int:
    from .discover import discover

    from .discover import default_queries

    spec = _load(args.config)["source"] if args.config else {"type": "snowflake"}
    kind = spec.get("type", "snowflake")
    # Check what `run` will execute: the defaults with the run file's own queries on top.
    queries = {**default_queries(), **_queries(spec.get("queries"))}
    if kind == "snowflake":
        from .sources import snowflake_connector

        conn, schema = snowflake_connector()(), spec.get("table_schema", "DBO")
    elif kind == "sqlite":
        import sqlite3

        conn, schema = sqlite3.connect(spec["path"]), None
    else:
        raise ValueError("discover needs a 'snowflake' or 'sqlite' source")
    try:
        found = discover(conn, schema, queries=queries, probes=args.probes, samples=args.samples, counts=args.counts)
    finally:
        conn.close()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "discovery.md").write_text(found.to_markdown(), encoding="utf-8")
    found.columns.to_csv(out / "columns.csv", index=False)
    if found.suggested_queries:
        (out / "queries.json").write_text(json.dumps(found.suggested_queries, indent=2), encoding="utf-8")
    print(found.recommendation())
    print(found.queries[["query", "ready", "missing"]].to_string(index=False))
    print(f"-> {out}/discovery.md")
    return 0


def cmd_simulate(args) -> int:
    import dataclasses as dc

    from .e2e import SCENARIOS
    from .simulate import simulate

    sim = simulate(dc.replace(SCENARIOS[args.scenario], seed=args.seed))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in {**sim.raw, **{f"truth_{k}": v for k, v in sim.truth.items()}}.items():
        df.to_csv(out / f"{name}.csv", index=False)
    print(f"wrote {', '.join(sorted(sim.raw))} (+ truth tables) to {out}/; data ends {sim.end.date()}")
    return 0


def cmd_e2e(args) -> int:
    from .e2e import SCENARIOS, report_tables, run_study, scale_test

    out = Path(args.out)
    if args.report_only:
        # Rebuild the tables from a previous run's CSVs (no simulation).
        # keep_default_na=False: the scenario called "null" must not be read as missing.
        read = lambda f: pd.read_csv(f, keep_default_na=False, na_values=[""])
        rows = read(out.with_suffix(".rows.csv"))
        diags = read(out.with_suffix(".diagnostics.csv"))
        signals = read(out.with_suffix(".signals.csv")) if out.with_suffix(".signals.csv").exists() else None
        scale_file = out.with_suffix(".scale.json")
        scale = json.loads(scale_file.read_text()) if scale_file.exists() else None
        out.write_text(report_tables(rows, diags, scale, signals), encoding="utf-8")
        print(f"rebuilt {out} from saved CSVs")
        return 0
    seeds = tuple(range(1, args.seeds + 1))
    variants = () if args.quick else ("default", "no_cluster", "recency_90d", "no_recency", "light_shrinkage", "strong_shrinkage")
    scenarios = ["decomposed", "null"] if args.quick else list(SCENARIOS)
    rows, diags, signals = run_study(scenarios=scenarios, seeds=seeds, variants=variants or ("default",),
                                     workers=args.workers)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Save the raw results first, so a reporting problem never loses a long run.
    rows.to_csv(out.with_suffix(".rows.csv"), index=False)
    signals.to_csv(out.with_suffix(".signals.csv"), index=False)
    diags.assign(injected=diags["injected"].map(json.dumps)).to_csv(out.with_suffix(".diagnostics.csv"), index=False)
    scale = None if args.quick else scale_test()
    if scale:
        out.with_suffix(".scale.json").write_text(json.dumps(scale, indent=2, default=float))
    out.write_text(report_tables(rows, diags, scale, signals), encoding="utf-8")
    print(f"wrote {out} ({len(diags)} runs)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="smartestimates", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover", help="what the database holds and which path it supports")
    d.add_argument("config", nargs="?", help="run file whose 'source' says where to look (default: Snowflake from env)")
    d.add_argument("--probes", action="store_true", help="run the read-only probe queries")
    d.add_argument("--samples", action="store_true", help="show five rows of each table")
    d.add_argument("--counts", action="store_true", help="count rows per table")
    d.add_argument("--out", default="discover_out")
    d.set_defaults(fn=cmd_discover)
    r = sub.add_parser("run", help="estimates and signals from a JSON/YAML run file")
    r.add_argument("config", help=f"run file, e.g. {json.dumps(RUN_FILE_EXAMPLE)}")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("simulate", help="write a synthetic dataset")
    s.add_argument("--scenario", default="decomposed")
    s.add_argument("--seed", type=int, default=1)
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_simulate)
    e = sub.add_parser("e2e", help="run the robustness study")
    e.add_argument("--seeds", type=int, default=5)
    e.add_argument("--workers", type=int, default=4)
    e.add_argument("--quick", action="store_true", help="two scenarios, no sensitivity or scale test")
    e.add_argument("--out", default="docs/e2e_results.md")
    e.add_argument("--report-only", action="store_true", help="rebuild the tables from the CSVs of a previous run")
    e.set_defaults(fn=cmd_e2e)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
