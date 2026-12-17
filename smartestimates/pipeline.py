"""One run file, end to end: load -> prepare -> engine or consensus panel -> signals -> tests.

Two steps keep runs repeatable:

1. ``pull_spec`` (``python -m smartestimates pull``) is the only step that reads the database.
   It saves the raw query results to files with ``snapshot.json``: the exact SQL and bind
   values, the column types, row counts and a hash of each file. The database changes every
   day (new estimates, backfills, restatements); a snapshot does not.
2. ``run_spec`` (``python -m smartestimates run``) does everything else, from a snapshot
   (``"source": {"type": "snapshot", "path": ...}``), from files or straight from the
   database. Its ``manifest.json`` records the code version and git commit, the run file,
   the configuration, a fingerprint of every input table, row counts, the quality log and
   timings. The same inputs, configuration and code give the same output, row for row, with
   any number of workers.

``run_spec`` returns the tables in memory, for notebooks; ``RunResult.write`` saves them.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

MODES = ("detail", "consensus")
SNAPSHOT_FILE = "snapshot.json"
FORMATS = ("csv", "csv.gz", "parquet", "auto")
_TEXT_DTYPES = ("object", "str", "string", "category")


# --- fingerprints and environment -------------------------------------------------------------

def fingerprint(df: pd.DataFrame | None) -> str | None:
    """A content hash of a table: columns, types, values and row order (not the index)."""
    if df is None:
        return None
    h = hashlib.sha256(json.dumps([[str(c), str(t)] for c, t in df.dtypes.items()]).encode())
    if len(df):
        h.update(pd.util.hash_pandas_object(df, index=False).to_numpy().tobytes())
    return h.hexdigest()[:16]


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:16]


def _git() -> dict[str, Any]:
    root = Path(__file__).resolve().parent
    try:
        run = lambda *a: subprocess.run(["git", "-C", str(root), *a], capture_output=True, text=True, timeout=5).stdout.strip()
        commit = run("rev-parse", "--short", "HEAD")
        return {"git_commit": commit, "uncommitted_changes": bool(run("status", "--porcelain", "--", "."))} if commit else {}
    except (OSError, subprocess.SubprocessError):
        return {}


def environment() -> dict[str, Any]:
    from . import __version__

    return {"smartestimates": __version__, **_git(), "python": sys.version.split()[0],
            "pandas": pd.__version__, "numpy": np.__version__}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- typed tables on disk -------------------------------------------------------------------

def parquet_available() -> bool:
    try:
        import pyarrow  # noqa: F401
        return True
    except ImportError:
        return False


def write_table(df: pd.DataFrame, path_stem: Path, fmt: str = "csv") -> Path:
    """``df`` as ``<stem>.csv``, ``.csv.gz`` or ``.parquet`` ("auto": parquet if pyarrow is installed)."""
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {FORMATS}")
    if fmt == "auto":
        fmt = "parquet" if parquet_available() else "csv.gz"
    path = path_stem.with_name(f"{path_stem.name}.{fmt}")
    if fmt == "parquet":
        df.to_parquet(path, index=False)
    else:
        df.to_csv(path, index=False)
    return path


def read_typed(path: Path, dtypes: dict[str, str]) -> pd.DataFrame:
    """Read a table written by ``write_table`` with the column types it had (from snapshot.json).

    CSV keeps text as text (no "0100" -> 100, no "NA" -> missing), numbers and flags as the
    same types and dates with their time zone. Only "" means missing. Objects that were not
    text in memory (database decimals, dates) come back as their text, which the mapping
    parses as it parses any file."""
    from .schema import _as_float

    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    typed, dates, nullable_floats = {}, {}, []
    for col, t in dtypes.items():
        if t in _TEXT_DTYPES or t.startswith("string"):
            typed[col] = str
        elif t.startswith("datetime64"):
            dates[col] = t
        elif t.startswith("Float"):             # the C parser's nullable floats are not exact: parse the text
            typed[col] = str
            nullable_floats.append(col)
        elif t in ("bool", "boolean") or t.startswith(("int", "uint", "float", "Int", "UInt")):
            typed[col] = t
    # round_trip: the default float parser can be one unit off in the last place
    df = pd.read_csv(path, dtype=typed, keep_default_na=False, na_values=[""], low_memory=False,
                     float_precision="round_trip")
    for col, t in dates.items():
        tz = t.split(",", 1)[1].strip(" ]") if "," in t else None
        try:
            parsed = pd.to_datetime(df[col], utc=tz is not None, format="ISO8601")
        except (OverflowError, pd.errors.OutOfBoundsDatetime):     # pandas 2 reading 9999-12-31 written by pandas 3
            parsed = pd.to_datetime(df[col], utc=tz is not None, format="ISO8601", errors="coerce")
        df[col] = (parsed.dt.tz_convert(tz) if tz else parsed).astype(t)
    for col in nullable_floats:
        df[col] = _as_float(df[col]).astype(dtypes[col])
    return df


# --- sources --------------------------------------------------------------------------------

def _queries(spec) -> dict:
    if spec is None:
        return {}
    if isinstance(spec, str):
        return json.loads(Path(spec).read_text(encoding="utf-8"))
    return dict(spec)


def tables_for(mode: str, available) -> list[str]:
    """What a mode reads: consensus mode needs no broker detail, and detail mode does not read
    the consensus history (one failing query would stop the run)."""
    wanted = (("actuals", "consensus", "securities", "prices") if mode == "consensus"
              else ("estimates", "actuals", "securities", "stops", "exclusions", "prices"))
    return [t for t in wanted if t in available]


def mapping_spec(source: dict, default=None):
    """The mapping a source uses: ``mapping`` (a name or a dict), by default qa_v2 for
    Snowflake, canonical for SQLite and wrds for files (or ``default``, e.g. what a snapshot
    recorded). ``strict_pit`` and ``mapping_options`` set the base mapping's options and win
    over options inside ``mapping``."""
    kind = source.get("type", "files")
    fallback = {"snowflake": "qa_v2", "sqlite": "canonical"}.get(kind, "wrds")
    spec = source.get("mapping", default if default is not None else fallback)
    options = dict(source.get("mapping_options") or {})
    if "strict_pit" in source:
        options["strict_pit"] = source["strict_pit"]
    if not options:
        return spec
    if isinstance(spec, str):
        return {"base": spec, "options": options}
    return {**spec, "options": {**spec.get("options", {}), **options}}


def snowflake_settings(spec: dict) -> tuple[dict, str]:
    """Connection settings a run file's Snowflake source may hold (never credentials):
    ``connection`` ("connector" or "sql_api") and account, warehouse, database, role."""
    connection = spec.get("connection", "connector")
    return {k: spec[k] for k in ("account", "warehouse", "database", "role") if spec.get(k)}, connection


def sql_source(spec: dict, mode: str = "detail"):
    """The SQLSource a run file's 'snowflake' or 'sqlite' source describes, and its load parameters."""
    from .mappings import QA_V2_QUERIES, source_map_from_spec
    from .sources import SQLSource, snowflake_source

    kind = spec.get("type", "snowflake")
    queries = _queries(spec.get("queries"))
    mapping = source_map_from_spec(mapping_spec(spec))
    if kind == "snowflake":
        connect_kwargs, connection = snowflake_settings(spec)
        src = snowflake_source(queries=queries, mapping=mapping, table_schema=spec.get("table_schema", "DBO"),
                               measure=spec.get("measure", 9),
                               tables=spec.get("tables") or tables_for(mode, {**QA_V2_QUERIES, **queries}),
                               universe=spec.get("universe"), workers=spec.get("workers", 4),
                               connect_kwargs=connect_kwargs, connection=connection)
        return src, {"start": spec["start"], "end": spec["end"]}
    if kind == "sqlite":                    # local databases and tests: your own queries, ? binds
        import sqlite3

        path, tables = spec["path"], spec.get("tables") or tables_for(mode, queries)
        src = SQLSource(lambda: sqlite3.connect(path), {t: queries[t] for t in tables}, mapping, paramstyle="qmark",
                        params=spec.get("params"), universe=spec.get("universe"), workers=spec.get("workers", 1))
        return src, {k: spec[k] for k in ("start", "end") if k in spec}
    raise ValueError(f"source type {kind!r} is not a database (use 'snowflake' or 'sqlite')")


def restrict(bundle, universe):
    """Keep only the securities in ``universe`` (a list of ids), in every table of a bundle."""
    from .schema import as_id
    from .sources import universe_ids

    ids = set(as_id(pd.Series(universe_ids(universe), dtype=object)).dropna())
    for name in ("estimates", "actuals", "securities", "stops", "exclusions", "prices", "consensus"):
        frame = getattr(bundle, name)
        if frame is not None and "security_id" in frame:
            setattr(bundle, name, frame.loc[as_id(frame["security_id"]).isin(ids)].reset_index(drop=True))
    return bundle


def load_source(spec: dict, mode: str = "detail"):
    """A run file's source as a canonical DataBundle, and what was read (for the manifest).

    A snapshot loads every table it holds (exactly what the database run that it replaces
    loaded) unless ``tables`` says otherwise."""
    from .mappings import source_map_from_spec
    from .sources import FileSource

    kind = spec.get("type", "files")
    universe = spec.get("universe")
    sql_universe = isinstance(universe, dict)
    if kind in ("files", "snapshot") and sql_universe:
        raise ValueError("a SQL universe only works with database sources; give a list of ids")
    if kind == "files":
        mapping = mapping_spec(spec)
        paths = dict(spec["paths"])
        bundle = FileSource(paths, source_map_from_spec(mapping)).load()
        info = {"type": "files", "mapping": mapping,
                "files": {t: {"path": str(p), "sha256": file_sha256(p)} for t, p in paths.items()}}
    elif kind == "snapshot":
        root = Path(spec["path"])
        raw_json = (root / SNAPSHOT_FILE).read_bytes()
        snap = json.loads(raw_json)
        mapping = mapping_spec(spec, default=snap["mapping"])
        frames = {}
        for t in spec.get("tables") or list(snap["tables"]):
            entry, path = snap["tables"][t], root / snap["tables"][t]["file"]
            if spec.get("verify", True) and file_sha256(path) != entry["sha256"]:
                raise ValueError(f"{path} changed after it was pulled (sha256 {file_sha256(path)}, "
                                 f"snapshot.json says {entry['sha256']}): pull again, or set \"verify\": false")
            frames[t] = read_typed(path, entry["dtypes"])
            if len(frames[t]) != entry["rows"]:
                raise ValueError(f"{path} reads as {len(frames[t]):,} rows; snapshot.json says {entry['rows']:,}")
        bundle = source_map_from_spec(mapping).apply(frames)
        info = {"type": "snapshot", "path": str(root), "snapshot_json_sha256": hashlib.sha256(raw_json).hexdigest()[:16],
                "pulled_utc": snap.get("pulled_utc"), "mapping": mapping,
                "tables": {t: {k: snap["tables"][t][k] for k in ("rows", "sha256")} for t in frames}}
    else:
        src, params = sql_source(spec, mode)
        if sql_universe:
            unfiltered = [t for t, q in src.queries.items() if "{universe:" not in q]
            if unfiltered:
                raise ValueError(f"queries {unfiltered} have no {{universe:X}} placeholder, so a SQL universe "
                                 "cannot filter them: add one, or give the universe as a list of ids")
        bundle = src.load(**params)
        info = {"type": kind, "params": {k: str(v) for k, v in params.items()},
                "query_sha256": {t: hashlib.sha256(sql.encode()).hexdigest()[:16]
                                 for t, (sql, _) in src.rendered(**params).items()}}
    if universe is not None:
        if not sql_universe:            # also filters any query without a {universe:X} placeholder
            bundle = restrict(bundle, universe)
        info["universe"] = "sql" if sql_universe else len(universe)
    return bundle, info


def pull_spec(spec: dict, out_dir: str | Path, fmt: str = "auto") -> dict:
    """Save the raw results of a run file's database queries to ``out_dir``.

    Writes one file per table, ``snapshot.json`` and ``run.json`` (the run file with its
    source pointing at the snapshot)."""
    mode = spec.get("mode", "detail")
    source = spec["source"]
    src, params = sql_source(source, mode)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    started = time.time()
    jobs = src.rendered(**params)
    tables = {}
    for name, frame in src.fetch(**params).items():
        path = write_table(frame, out / name, fmt)
        tables[name] = {"file": path.name, "rows": int(len(frame)), "sha256": file_sha256(path),
                        "dtypes": {str(c): str(t) for c, t in frame.dtypes.items()},
                        "query": jobs[name][0], "binds": json.loads(json.dumps(jobs[name][1], default=str))}
    snap = {"pulled_utc": _now(), "seconds": round(time.time() - started, 1), "environment": environment(),
            "mode": mode, "source": {k: v for k, v in source.items() if k != "queries"},
            "mapping": mapping_spec(source), "tables": tables}
    (out / SNAPSHOT_FILE).write_text(json.dumps(snap, indent=2, default=str), encoding="utf-8")
    # "." = the folder run.json is in (see load_run_file): the snapshot folder can be moved
    # or archived with its results and still runs.
    rerun = {k: v for k, v in spec.items() if k != "source"}
    rerun["source"] = {"type": "snapshot", "path": "."}
    if "universe" in source and not isinstance(source["universe"], dict):
        rerun["source"]["universe"] = source["universe"]
    (out / "run.json").write_text(json.dumps(rerun, indent=2, default=str), encoding="utf-8")
    return snap


def load_run_file(path: str | Path) -> dict:
    """A run file (JSON or YAML) as a dict. A snapshot source's relative ``path`` is taken
    from the run file's folder (else from the current folder), so ``run snap/run.json``
    works from anywhere."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix in (".yaml", ".yml"):
        import yaml

        spec = yaml.safe_load(text)
    else:
        spec = json.loads(text)
    src = spec.get("source", {})
    if src.get("type") == "snapshot" and not Path(src["path"]).is_absolute():
        beside = path.parent / src["path"]
        if (beside / SNAPSHOT_FILE).exists() or not (Path(src["path"]) / SNAPSHOT_FILE).exists():
            spec["source"] = {**src, "path": str(beside)}
    return spec


# --- run ------------------------------------------------------------------------------------

@dataclass
class RunResult:
    tables: dict[str, pd.DataFrame]
    manifest: dict[str, Any] = field(default_factory=dict)

    def write(self, out_dir: str | Path, fmt: str = "csv") -> list[str]:
        """Write every table (csv, csv.gz or parquet), manifest.json and config.json."""
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        files = {name: write_table(frame, out / name, fmt).name for name, frame in self.tables.items()}
        self.manifest["outputs"] = {name: {"file": files[name], "rows": int(len(frame)), "fingerprint": fingerprint(frame)}
                                    for name, frame in self.tables.items()}
        (out / "manifest.json").write_text(json.dumps(self.manifest, indent=2, default=str), encoding="utf-8")
        (out / "config.json").write_text(json.dumps({"config_id": self.manifest.get("config_id"),
                                                     "mode": self.manifest.get("mode"), **self.manifest.get("config", {})},
                                                    indent=2, default=str))
        return [*files.values(), "manifest.json", "config.json"]


def run_dates(spec: dict) -> pd.DatetimeIndex:
    from .schema import as_of_day

    if "as_of" in spec:
        dates = [spec["as_of"]]
    else:
        d = spec["dates"]
        dates = pd.date_range(as_of_day(d["start"]), as_of_day(d["end"]), freq=d.get("freq", "W-FRI"))
    out = pd.DatetimeIndex(sorted({as_of_day(x) for x in dates}))
    if not len(out):
        raise ValueError(f"no as-of dates in {spec.get('dates')}: check start, end and freq")
    return out


def run_spec(spec: dict, progress: Callable[[int, int], None] | None = None) -> RunResult:
    """Run a run file (as a dict): the output tables and the manifest that describes them."""
    from .config import EngineConfig
    from .engine import SmartEstimateEngine
    from .parallel import resolve_workers
    from .prepare import prepare
    from .signals import build_signals, consensus_panel, history_dates

    seconds: dict[str, float] = {}
    clock = time.time()

    def lap(step: str) -> None:
        nonlocal clock
        seconds[step] = round(time.time() - clock, 2)
        clock = time.time()

    cfg = EngineConfig.from_dict(spec.get("engine"))
    mode = spec.get("mode", "detail")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    workers = resolve_workers(spec.get("workers", 1))
    dates = run_dates(spec)
    bundle, source_info = load_source(spec["source"], mode)
    if mode == "detail" and bundle.estimates is None:
        raise ValueError("mode 'detail' needs broker estimates; without them use \"mode\": \"consensus\"")
    if mode == "consensus":
        if bundle.consensus is None:
            raise ValueError("mode 'consensus' needs a consensus table")
        bundle.estimates = None
    lap("load")
    data = prepare(bundle, cfg)
    lap("prepare")
    research = spec.get("research", {})
    # Signals read the panel's own history (revisions, surprises): build it over a look-back
    # grid and report only the requested dates.
    grid = history_dates(dates, research.get("lookback_days", 400)) if spec.get("signals") else dates
    keep = lambda frame: frame.loc[frame["as_of"].isin(dates)].reset_index(drop=True)
    tables: dict[str, pd.DataFrame] = {}
    if mode == "detail":
        engine = SmartEstimateEngine(data, cfg, workers=workers)
        lap("skills")
        res = engine.run(grid, detail=bool(spec.get("detail")), progress=progress)
        panel = res.summary
        tables["summary"] = keep(panel)
        if res.detail is not None:
            tables["detail"] = keep(res.detail)
        lap("engine")
    else:
        panel = consensus_panel(data, grid, cfg)
        tables["consensus_panel"] = keep(panel)
        lap("consensus_panel")
    if spec.get("signals"):
        from .research import signal_tests

        tables["signals"] = keep(build_signals(panel, data))
        lap("signals")
        models = research.get("regressions")
        tests = signal_tests(tables["signals"], data, horizons=tuple(research.get("horizons", (5, 21, 63))),
                             event_days=research.get("event_days", 30),
                             regressions={"custom": models} if isinstance(models, list) else models)
        names = {"events": "signal_report_events", "regressions": "signal_regressions", "returns": "signal_report_returns"}
        tables.update({names[k]: v for k, v in tests.items()})
        lap("signal_tests")
    tables["quality"] = data.quality
    inputs = {name: {"rows": int(len(frame)), "fingerprint": fingerprint(frame)}
              for name in ("estimates", "actuals", "securities", "stops", "exclusions", "prices", "consensus")
              if (frame := getattr(data, name, None)) is not None}
    manifest = {
        "created_utc": _now(), "environment": environment(), "run_file": spec, "mode": mode,
        "config_id": cfg.config_id, "config": cfg.to_dict(), "workers": workers,
        "dates": {"first": str(dates[0].date()), "last": str(dates[-1].date()), "count": len(dates),
                  "computed": len(grid)},
        "source": source_info, "inputs": inputs,
        "quality": data.quality.to_dict("records"),
        "seconds": seconds,
    }
    return RunResult(tables, manifest)
