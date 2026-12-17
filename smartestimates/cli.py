"""Command line: ``python -m smartestimates {discover,pull,run,simulate,e2e}``.

discover  what the database holds, which path it supports, open questions (read-only)
pull      save a run file's database query results to a snapshot folder (snapshot.json)
run       estimates and/or trading signals from a JSON/YAML run file (+ manifest.json)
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
      "signals": true,                   # signals + the standard signal tests
      "workers": 4,                      # engine processes (null = every CPU; default 1)
      "output_dir": "smartestimates_out",
      "output_format": "csv"             # or "csv.gz", "parquet"
    }

Snowflake: ``"source": {"type": "snowflake", "table_schema": "DBO", "start": "2021-01-01",
"end": "2026-12-31", "tables": ["actuals", "consensus", "securities"], "queries":
"discover_out/queries.json", "universe": ["4295905573", ...], "workers": 4}`` with
credentials in SNOWFLAKE_* environment variables (``workers`` here = queries at once).
Repeatable runs: ``pull run.json --out snap/`` once, then ``run snap/run.json`` (source
``{"type": "snapshot", "path": "snap"}``) as often as needed. ``mapping`` may be a name or
{"base": "qa_v2", "tables": {...overrides...}}: see mappings.source_map_from_spec and
docs/data_schema.md.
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


def cmd_run(args) -> int:
    from .pipeline import run_spec

    spec = _load(args.config)
    if args.workers is not None:
        spec["workers"] = args.workers
    result = run_spec(spec, progress=lambda i, n: print(f"\r{i}/{n} as-of dates", end="", file=sys.stderr))
    print(file=sys.stderr)
    out = Path(spec.get("output_dir", "smartestimates_out"))
    written = result.write(out, spec.get("output_format", "csv"))
    m = result.manifest
    panel = next(iter(m["outputs"].values()))
    print(f"{panel['rows']:,} rows for {m['dates']['count']} as-of dates ({m['mode']}, {m['workers']} workers, "
          f"{sum(m['seconds'].values()):.0f}s) -> {out}/: {', '.join(written)} (config {m['config_id']})")
    return 0


def cmd_pull(args) -> int:
    from .pipeline import pull_spec

    snap = pull_spec(_load(args.config), args.out, args.format)
    rows = ", ".join(f"{t} {v['rows']:,}" for t, v in snap["tables"].items())
    print(f"pulled {rows} in {snap['seconds']}s -> {args.out}/ (snapshot.json; run it with "
          f"`python -m smartestimates run {Path(args.out) / 'run.json'}`)")
    return 0


def cmd_discover(args) -> int:
    from .discover import default_queries, discover
    from .pipeline import _queries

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
    scale = None if args.quick else scale_test(workers=args.workers)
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
    pl = sub.add_parser("pull", help="save a run file's database query results to a snapshot folder")
    pl.add_argument("config", help="run file with a 'snowflake' (or 'sqlite') source")
    pl.add_argument("--out", required=True, help="snapshot folder (one file per table + snapshot.json + run.json)")
    pl.add_argument("--format", default="auto", choices=["auto", "parquet", "csv", "csv.gz"],
                    help="auto = parquet when pyarrow is installed, else csv.gz")
    pl.set_defaults(fn=cmd_pull)
    r = sub.add_parser("run", help="estimates and signals from a JSON/YAML run file")
    r.add_argument("config", help=f"run file, e.g. {json.dumps(RUN_FILE_EXAMPLE)}")
    r.add_argument("--workers", type=int, help="processes for the engine (0 = every CPU); overrides the run file")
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
