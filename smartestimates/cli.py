"""Command line: ``python -m smartestimates {run,simulate,e2e}``.

run       estimates for one as-of date or a date grid, from a JSON/YAML run file
simulate  write a synthetic I/B/E/S-style dataset (WRDS column names) to a folder
e2e       run the end-to-end robustness study and write the measured tables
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
    "engine": {"filters": {"max_age_days": 120}, "combine": {"method": "decomposed"}},
    "dates": {"start": "2024-01-05", "end": "2026-12-04", "freq": "W-FRI"},
    "detail": False,
    "output_dir": "smartestimates_out",
}


def _load(path: str) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith((".yaml", ".yml")):
        import yaml

        return yaml.safe_load(text)
    return json.loads(text)


def _source(spec: dict):
    from .mappings import MAPPINGS
    from .sources import FileSource, snowflake_source

    kind = spec.get("type", "files")
    if kind == "files":
        mapping = MAPPINGS[spec.get("mapping", "wrds")](**spec.get("mapping_options", {}))
        return FileSource(spec["paths"], mapping), {}
    if kind == "snowflake":
        src = snowflake_source(table_schema=spec.get("table_schema", "DBO"), strict_pit=spec.get("strict_pit", False),
                               measure=spec.get("measure", 9))
        return src, {"start": spec["start"], "end": spec["end"]}
    raise ValueError(f"unknown source type {kind!r} (use 'files' or 'snowflake')")


def cmd_run(args) -> int:
    from .config import EngineConfig
    from .engine import SmartEstimateEngine
    from .prepare import prepare

    spec = _load(args.config)
    cfg = EngineConfig.from_dict(spec.get("engine"))
    source, params = _source(spec["source"])
    data = prepare(source.load(**params), cfg)
    engine = SmartEstimateEngine(data, cfg)
    if "as_of" in spec:
        dates = [spec["as_of"]]
    else:
        d = spec["dates"]
        dates = pd.date_range(d["start"], d["end"], freq=d.get("freq", "W-FRI"))
    res = engine.run(dates, detail=bool(spec.get("detail")),
                     progress=lambda i, n: print(f"\r{i}/{n} as-of dates", end="", file=sys.stderr))
    print(file=sys.stderr)
    out = Path(spec.get("output_dir", "smartestimates_out"))
    out.mkdir(parents=True, exist_ok=True)
    res.summary.to_csv(out / "summary.csv", index=False)
    if res.detail is not None:
        res.detail.to_csv(out / "detail.csv", index=False)
    data.quality.to_csv(out / "quality.csv", index=False)
    (out / "config.json").write_text(json.dumps({"config_id": cfg.config_id, **cfg.to_dict()}, indent=2, default=str))
    print(f"{len(res.summary):,} rows for {len(dates)} as-of dates -> {out}/ (config {cfg.config_id})")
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

    seeds = tuple(range(1, args.seeds + 1))
    variants = () if args.quick else ("default", "no_cluster", "recency_90d", "no_recency", "light_shrinkage", "strong_shrinkage")
    scenarios = ["decomposed", "null"] if args.quick else list(SCENARIOS)
    rows, diags = run_study(scenarios=scenarios, seeds=seeds, variants=variants or ("default",), workers=args.workers)
    scale = None if args.quick else scale_test()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report_tables(rows, diags, scale), encoding="utf-8")
    rows.to_csv(out.with_suffix(".rows.csv"), index=False)
    diags.drop(columns=["injected"]).to_csv(out.with_suffix(".diagnostics.csv"), index=False)
    print(f"wrote {out} ({len(diags)} runs)")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="smartestimates", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="estimates from a JSON/YAML run file")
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
    e.set_defaults(fn=cmd_e2e)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
