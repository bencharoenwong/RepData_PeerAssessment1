"""The run pipeline: snapshots, manifests, universes, and that a run gives the same output every time."""
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest

from smartestimates import SimConfig, simulate
from smartestimates.cli import main
from smartestimates.pipeline import (fingerprint, load_run_file, load_source, mapping_spec, read_typed, run_dates,
                                     run_spec, write_table)
from smartestimates.schema import conform, truthy
from smartestimates.sources import render, universe_clause

TABLES = ("estimates", "actuals", "securities", "stops", "prices", "consensus")


@pytest.fixture(scope="module")
def sim_db(tmp_path_factory):
    """The simulator's raw tables (WRDS columns) as CSV files and as a SQLite database."""
    root = tmp_path_factory.mktemp("pipeline")
    sim = simulate(SimConfig(seed=3, n_industries=2, firms_per_industry=6, n_brokers=25, n_quarters=8))
    # Full-precision doubles: rounded test values would hide a parser that is one unit off.
    rng = np.random.default_rng(0)
    for name, col in (("estimates", "VALUE"), ("actuals", "VALUE"), ("prices", "PRICE"), ("consensus", "MEANEST")):
        sim.raw[name][col] = sim.raw[name][col] * (1 + 1e-7 * rng.standard_normal(len(sim.raw[name])))
    with sqlite3.connect(root / "ibes.db") as conn:
        for name in TABLES:
            sim.raw[name].to_sql(name, conn, index=False)
            sim.raw[name].to_csv(root / f"{name}.csv", index=False)
    return root, sim


def spec_for(root, source, **extra):
    return {"source": source, "mode": "detail", "engine": {"combine": {"method": "decomposed"}},
            "dates": {"start": "2016-03-04", "end": "2016-09-30", "freq": "4W-FRI"}, "signals": True,
            "research": {"horizons": [21]}, "output_dir": str(root / "out"), **extra}


def sqlite_source(root):
    queries = {t: f"SELECT * FROM {t}" for t in TABLES}
    queries["estimates"] = "SELECT * FROM estimates WHERE ANNDATS >= {{start}} AND ANNDATS <= {{end}}"
    # Every table, consensus included, although detail mode would not load it by default.
    return {"type": "sqlite", "path": str(root / "ibes.db"), "mapping": "wrds", "queries": queries,
            "tables": list(TABLES), "start": "2010-01-01", "end": "2030-01-01", "workers": 3}


def assert_same_tables(a, b):
    assert list(a.tables) == list(b.tables)
    for name in a.tables:
        pd.testing.assert_frame_equal(a.tables[name], b.tables[name], check_exact=True, obj=name)


def test_typed_tables_survive_a_round_trip_through_csv(tmp_path):
    """Leading zeros, the text "NA", time zones, nullable integers and infinities come back as they were."""
    df = pd.DataFrame({
        "code": ["0100", "NA", None, "007"], "ticker": ["0001", "AAPL", "", "nan"],
        "n": [1, 2, 3, 4], "x": [0.1, np.nan, np.inf, -1e-300], "flag": [True, False, True, True],
        "maybe": pd.array([1, None, 3, 9007199254740993], dtype="Int64"),   # above 2**53: no detour through float
        "known": pd.array([True, None, False, True], dtype="boolean"),
        "day": pd.to_datetime(["2024-01-05", None, "2024-02-29", "1999-12-31"]),
        "stamp": pd.to_datetime(["2024-01-05 10:30:00.123456", "2024-01-06", None, "2024-03-31 23:59:59"], utc=True,
                                format="ISO8601"),
        "local": pd.to_datetime(["2024-01-05 10:30", "2024-07-05 10:30", None, None]).tz_localize("America/New_York"),
    })
    dtypes = {c: str(t) for c, t in df.dtypes.items()}
    for fmt in ("csv", "csv.gz"):
        back = read_typed(write_table(df, tmp_path / "t", fmt), dtypes)
        expected = df.assign(ticker=["0001", "AAPL", np.nan, "nan"])     # "" is the one missing-value marker
        pd.testing.assert_frame_equal(back, expected, check_exact=True, check_dtype=False)
        assert [str(t) for t in back.dtypes] == [str(t) for t in df.dtypes]


def test_open_ended_dates_written_as_9999_mean_no_end():
    """Vendors write "no end" as 9999-12-31; on pandas 3 that parses as a real date out of nanosecond range."""
    from smartestimates.schema import to_day

    for values in (["2024-01-05", "9999-12-31", None], pd.Series(["2024-01-05", "9999-12-31", None]).astype(object)):
        out = to_day(values)
        assert out.dtype == "datetime64[ns]" and out.iloc[0] == pd.Timestamp("2024-01-05") and out.iloc[1:].isna().all()
    import datetime as dt
    out = to_day(pd.Series([dt.datetime(9999, 12, 31), dt.datetime(2024, 1, 5, 10, 30)]))
    assert out.isna().tolist() == [True, False] and out.iloc[1] == pd.Timestamp("2024-01-05")


def test_files_keep_codes_with_leading_zeros(tmp_path):
    """A numeric-looking code must not lose its zeros in one file and keep them in another."""
    from smartestimates.mappings import source_map_from_spec
    from smartestimates.sources import FileSource

    pd.DataFrame({"TICKER": ["0001", "0002"], "INDUSTRY": ["0100", "0200"]}).to_csv(tmp_path / "sec.csv", index=False)
    pd.DataFrame({"TICKER": ["0001"], "PENDS": ["2024-03-31"], "PDICITY": ["QTR"], "VALUE": [1.0],
                  "ANNDATS": ["2024-04-20"]}).to_csv(tmp_path / "act.csv", index=False)
    pd.DataFrame({"TICKER": ["0001", "AAPL"], "FPEDATS": ["2024-03-31"] * 2, "STATPERS": ["2024-02-15"] * 2,
                  "MEANEST": [1.0, 2.0], "FPI": [6, 6]}).to_csv(tmp_path / "cons.csv", index=False)
    b = FileSource({"securities": tmp_path / "sec.csv", "actuals": tmp_path / "act.csv",
                    "consensus": tmp_path / "cons.csv"}, source_map_from_spec("wrds")).load()
    assert list(b.securities["security_id"]) == ["0001", "0002"] and list(b.securities["industry"]) == ["0100", "0200"]
    assert list(b.actuals["security_id"]) == ["0001"] and list(b.consensus["security_id"]) == ["0001", "AAPL"]
    assert list(b.consensus["period_type"]) == ["FQ", "FQ"]                 # FPI read as a number still maps


def test_flags_accept_numbers_in_any_format():
    s = pd.Series(["1", "1.00", "-1", 2, "Y", "yes", "TRUE", "0", "0.0", "N", "nan", "", None, np.nan, "x"])
    assert truthy(s).tolist() == [True] * 7 + [False] * 8


def test_pull_then_run_equals_a_run_straight_from_the_database(sim_db, tmp_path):
    root, _ = sim_db
    spec = spec_for(tmp_path, sqlite_source(root))
    direct = run_spec(spec)
    assert direct.manifest["source"]["type"] == "sqlite" and len(direct.tables["summary"]) > 100

    snap_dir = tmp_path / "snap"
    assert main(["pull", str(_write(tmp_path / "run.json", spec)), "--out", str(snap_dir), "--format", "csv"]) == 0
    snap = json.loads((snap_dir / "snapshot.json").read_text())
    est = snap["tables"]["estimates"]
    assert est["binds"] == ["2010-01-01", "2030-01-01"] and "ANNDATS >= ?" in est["query"]
    assert est["dtypes"]["TICKER"] in ("object", "str") and est["rows"] == len(sim_db[1].raw["estimates"])

    assert json.loads((snap_dir / "run.json").read_text())["source"] == {"type": "snapshot", "path": "."}
    rerun = load_run_file(snap_dir / "run.json")                        # "." = the snapshot folder itself
    from_snapshot = run_spec(rerun)
    assert_same_tables(direct, from_snapshot)
    assert direct.manifest["inputs"] == from_snapshot.manifest["inputs"]      # same canonical data, same fingerprints
    assert from_snapshot.manifest["source"]["tables"].keys() == set(TABLES)  # consensus too, as the direct run

    # A snapshot is evidence: a file changed after the pull is refused.
    path = snap_dir / est["file"]
    path.write_text(path.read_text().replace("T0003", "T0004", 1))
    with pytest.raises(ValueError, match="changed after it was pulled"):
        load_source(rerun["source"])


def test_run_json_works_from_any_folder(sim_db, tmp_path, monkeypatch):
    root, _ = sim_db
    snap = tmp_path / "snap"
    assert main(["pull", str(_write(tmp_path / "run.json", spec_for(tmp_path, sqlite_source(root), signals=False))),
                 "--out", str(snap), "--format", "csv.gz"]) == 0
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert main(["run", str(snap / "run.json")]) == 0
    assert json.loads((tmp_path / "out" / "manifest.json").read_text())["source"]["type"] == "snapshot"


def test_decimals_from_a_database_equal_their_snapshot(tmp_path):
    """Drivers return NUMBER columns as Decimal objects; a snapshot stores their text. Both must give the same double."""
    from decimal import Decimal

    rng = np.random.default_rng(1)
    values = [Decimal(repr(float(v))) for v in rng.standard_normal(500) * 3]
    raw = pd.DataFrame({"security_id": ["S1"] * 500, "period_type": ["FQ"] * 500, "period_end": ["2024-03-31"] * 500,
                        "actual_value": pd.Series(values, dtype=object), "announce_date": ["2024-04-20"] * 500})
    back = read_typed(write_table(raw, tmp_path / "act", "csv"), {c: str(t) for c, t in raw.dtypes.items()})
    a, b = conform(raw, "actuals"), conform(back, "actuals")
    pd.testing.assert_frame_equal(a, b, check_exact=True)
    assert (np.sort(a["actual_value"].to_numpy()) == np.sort([float(v) for v in values])).all()   # conform sorts rows


def test_mapping_options_and_strict_pit_reach_the_mapping():
    assert mapping_spec({"type": "snowflake"}) == "qa_v2"
    assert mapping_spec({"type": "snowflake", "mapping": "qa_v2", "strict_pit": True}) == \
        {"base": "qa_v2", "options": {"strict_pit": True}}
    assert mapping_spec({"type": "snowflake", "strict_pit": True,
                         "mapping": {"base": "qa_v2", "options": {"strict_pit": False, "use_isopen": True}}}) == \
        {"base": "qa_v2", "options": {"strict_pit": True, "use_isopen": True}}
    recorded = {"base": "qa_v2", "options": {"strict_pit": False}}
    assert mapping_spec({"type": "snapshot", "strict_pit": True}, default=recorded) == \
        {"base": "qa_v2", "options": {"strict_pit": True}}
    assert mapping_spec({"type": "files", "mapping_options": {"industry_col": "TRBC"}}) == \
        {"base": "wrds", "options": {"industry_col": "TRBC"}}


def test_dates_must_exist_and_may_carry_a_time_zone():
    with pytest.raises(ValueError, match="no as-of dates"):
        run_dates({"dates": {"start": "2024-06-08", "end": "2024-06-09", "freq": "W-FRI"}})
    assert run_dates({"as_of": "2024-06-07T00:00:00Z"})[0] == pd.Timestamp("2024-06-07")


def test_duplicate_column_names_from_a_query_fail_clearly(sim_db):
    root, _ = sim_db
    src = sqlite_source(root)
    src["queries"] = {**src["queries"], "securities": "SELECT TICKER, INDUSTRY, ticker FROM securities"}
    with pytest.raises(RuntimeError, match="duplicate column names"):
        load_source(src)


def test_later_price_print_and_last_supplied_industry_win():
    """Prices: a same-day correction printed later wins in any row order. Securities have no
    date, so the last row supplied wins (a history listed in date order keeps the latest)."""
    from smartestimates import DataBundle, prepare

    act = pd.DataFrame({"security_id": ["S"], "period_type": ["FQ"], "period_end": ["2024-03-31"],
                        "actual_value": [1.0], "announce_date": ["2024-04-20"]})
    prices = pd.DataFrame({"security_id": ["S", "S"], "date": ["2024-05-01 18:30", "2024-05-01 16:00"],
                           "price": [99.5, 101.0]})
    cons = pd.DataFrame({"security_id": ["S"], "period_type": ["FQ"], "period_end": ["2024-06-30"],
                         "as_of": ["2024-04-25"], "mean": [1.1]})
    sec = pd.DataFrame({"security_id": ["S", "S"], "industry": ["5010", "4020"]})
    for order in ([0, 1], [1, 0]):
        d = prepare(DataBundle(None, act, sec, prices=prices.iloc[order], consensus=cons))
        assert d.prices["price"].tolist() == [99.5]
    assert prepare(DataBundle(None, act, sec, consensus=cons)).actuals["industry"].tolist() == ["4020"]


def test_the_same_run_twice_and_with_workers_gives_identical_output(sim_db, tmp_path):
    root, _ = sim_db
    paths = {t: str(root / f"{t}.csv") for t in TABLES if t != "consensus"}
    spec = spec_for(tmp_path, {"type": "files", "mapping": "wrds", "paths": paths})
    first, second, parallel = run_spec(spec), run_spec(spec), run_spec({**spec, "workers": 3})
    assert_same_tables(first, second)
    assert_same_tables(first, parallel)
    assert parallel.manifest["workers"] == 3

    written = first.write(tmp_path / "out", "csv")
    m = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert "manifest.json" in written and m["outputs"]["summary"]["rows"] == len(first.tables["summary"])
    assert m["outputs"]["summary"]["fingerprint"] == fingerprint(second.tables["summary"])
    assert m["environment"]["smartestimates"] and m["config_id"] == first.tables["summary"]["config_id"].iloc[0]
    assert m["source"]["files"]["estimates"]["sha256"] and m["inputs"]["estimates"]["fingerprint"]
    assert {"load", "prepare", "skills", "engine", "signals", "signal_tests"} <= set(m["seconds"])
    assert m["dates"]["count"] == 8 and m["dates"]["computed"] > 8          # the look-back grid for signals
    # The written CSV holds what the run computed.
    back = pd.read_csv(tmp_path / "out" / "summary.csv")
    assert len(back) == len(first.tables["summary"])


def test_universe_limits_the_securities(sim_db, tmp_path):
    root, _ = sim_db
    paths = {t: str(root / f"{t}.csv") for t in TABLES if t != "consensus"}
    spec = spec_for(tmp_path, {"type": "files", "mapping": "wrds", "paths": paths, "universe": ["T0001", "T0002"]})
    res = run_spec({**spec, "signals": False})
    assert set(res.tables["summary"]["security_id"]) == {"T0001", "T0002"}
    assert res.manifest["source"]["universe"] == 2
    with pytest.raises(ValueError, match="database sources"):
        load_source({**spec["source"], "universe": {"sql": "SELECT 1"}})
    with pytest.raises(ValueError, match="list of ids"):
        load_source({**spec["source"], "universe": "T0001"})         # a string is not a list of one id
    # Queries without a {universe:X} placeholder (here: all of them) are filtered after loading...
    bundle, info = load_source({**sqlite_source(root), "universe": ["T0003"]})
    assert set(bundle.estimates["security_id"]) == {"T0003"} and info["universe"] == 1
    # ...which a SQL universe cannot do, so it refuses.
    with pytest.raises(ValueError, match="no \\{universe:X\\} placeholder"):
        load_source({**sqlite_source(root), "universe": {"sql": "SELECT 'T0003'"}})


def test_universe_in_sql_is_checked_and_rendered():
    sql = "SELECT * FROM T E WHERE {universe:E} AND {universe:E.TICKER} AND X = {{start}}"
    text, binds = render(sql, {"start": "2020-01-01"}, "qmark", universe=universe_clause(["4295", "AB.C"]))
    assert text == "SELECT * FROM T E WHERE E.ESTPERMID IN ('4295', 'AB.C') AND E.TICKER IN ('4295', 'AB.C') AND X = ?"
    assert binds == ["2020-01-01"]
    assert "WHERE TRUE AND TRUE" in render(sql, {"start": 1}, "qmark")[0]
    assert universe_clause({"sql": "SELECT ESTPERMID FROM U"}) == "SELECT ESTPERMID FROM U"
    with pytest.raises(ValueError, match="universe ids"):
        universe_clause(["1'; DROP TABLE x; --"])
    # {schema} inside a universe subquery is filled in like anywhere else in the query.
    sub = universe_clause({"sql": "SELECT ESTPERMID FROM {schema}.MY_UNIVERSE"})
    assert render("SELECT 1 FROM {schema}.T E WHERE {universe:E}", {}, "named", "DBO", sub)[0] == \
        "SELECT 1 FROM DBO.T E WHERE E.ESTPERMID IN (SELECT ESTPERMID FROM DBO.MY_UNIVERSE)"


def test_mode_mismatches_fail_with_a_clear_message(sim_db, tmp_path):
    root, _ = sim_db
    no_detail = {"type": "files", "mapping": "wrds",
                 "paths": {t: str(root / f"{t}.csv") for t in ("actuals", "securities", "consensus")}}
    with pytest.raises(ValueError, match="needs broker estimates"):
        run_spec(spec_for(tmp_path, no_detail))
    no_consensus = {"type": "files", "mapping": "wrds",
                    "paths": {t: str(root / f"{t}.csv") for t in ("estimates", "actuals", "securities")}}
    with pytest.raises(ValueError, match="needs a consensus table"):
        run_spec(spec_for(tmp_path, no_consensus, mode="consensus"))


@pytest.mark.skipif(not __import__("smartestimates.pipeline", fromlist=["x"]).parquet_available(),
                    reason="pyarrow is not installed")
def test_parquet_outputs(sim_db, tmp_path):
    root, _ = sim_db
    paths = {t: str(root / f"{t}.csv") for t in TABLES if t != "consensus"}
    res = run_spec(spec_for(tmp_path, {"type": "files", "mapping": "wrds", "paths": paths}, signals=False))
    res.write(tmp_path / "pq", "parquet")
    pd.testing.assert_frame_equal(pd.read_parquet(tmp_path / "pq" / "summary.parquet"), res.tables["summary"])


def _write(path, spec):
    path.write_text(json.dumps(spec))
    return path
