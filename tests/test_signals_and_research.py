"""Signal library, research harness, consensus-only path, discovery and the CLI around them."""
import json
import sqlite3

import numpy as np
import pandas as pd
import pytest

from conftest import A, E, build
from smartestimates import DataBundle, EngineConfig, SmartEstimateEngine, prepare
from smartestimates.cli import main
from smartestimates.discover import default_queries, discover, referenced_columns
from smartestimates.mappings import qa_v2_consensus_query, source_map_from_spec
from smartestimates.research import (add_forward_returns, add_forward_surprise, event_sample, panel_regression,
                                     quantile_spread, rank_ic, signal_report, thin_dates)
from smartestimates.signals import build_signals, consensus_panel

ACT = ["security_id", "period_type", "period_end", "actual_value", "announce_date"]


def cons_rows(sec, rows, pe="2024-06-30", **extra):
    return [dict(security_id=sec, period_type="FQ", period_end=pe, as_of=d, mean=m, **extra) for d, m in rows]


def data_with(consensus, actuals=(), securities=None, prices=None):
    return prepare(DataBundle(estimates=None, actuals=pd.DataFrame(list(actuals), columns=ACT),
                              securities=securities, prices=prices, consensus=pd.DataFrame(consensus)))


# --- consensus-only panel -----------------------------------------------------------------

def test_snapshot_consensus_goes_stale_and_interval_consensus_does_not():
    snap = data_with(cons_rows("S", [("2024-01-18", 1.0)]))
    p = consensus_panel(snap, ["2024-02-01", "2024-02-15", "2024-03-15"], max_staleness_days=45)
    assert list(p["as_of"].dt.strftime("%m-%d")) == ["02-01", "02-15"]      # explicit staleness for snapshots
    # The WRDS statsum mapping says so itself: valid_to = statistics date + 45 days.
    from smartestimates.mappings import wrds
    raw = pd.DataFrame({"TICKER": ["S"], "FPEDATS": ["2024-06-30"], "STATPERS": [20240118], "MEANEST": [1.0], "FPI": ["6"]})
    act = pd.DataFrame({"TICKER": ["S"], "PENDS": ["2023-12-31"], "VALUE": [1.0], "ANNDATS": ["2024-01-25"], "PDICITY": ["QTR"]})
    b = wrds().apply({"consensus": raw, "actuals": act})
    p = consensus_panel(prepare(b), ["2024-02-01", "2024-02-15", "2024-03-15"])
    assert list(p["as_of"].dt.strftime("%m-%d")) == ["02-01", "02-15"]
    interval = data_with(cons_rows("S", [("2024-01-18", 1.0)], valid_to=None)
                         + [dict(security_id="T", period_type="FQ", period_end="2024-06-30", as_of="2024-01-18",
                                 mean=2.0, valid_to="2024-05-01")])
    p = consensus_panel(interval, ["2024-03-15", "2024-05-02"]).set_index(["as_of", "security_id"])["consensus_mean"]
    assert p.loc[(pd.Timestamp("2024-03-15"), "S")] == 1.0 and p.loc[(pd.Timestamp("2024-03-15"), "T")] == 2.0
    assert (pd.Timestamp("2024-05-02"), "T") not in p.index                 # expired
    assert p.loc[(pd.Timestamp("2024-05-02"), "S")] == 1.0                  # still current


def test_consensus_row_never_used_before_its_date_or_after_the_report():
    d = data_with(cons_rows("S", [("2024-02-10", 1.0), ("2024-03-10", 1.2)]), actuals=[A("S", 1.3, "2024-07-25")])
    p = consensus_panel(d, ["2024-02-09", "2024-03-09", "2024-03-10", "2024-07-24", "2024-07-25"], max_staleness_days=None)
    got = dict(zip(p["as_of"].dt.strftime("%m-%d"), p["consensus_mean"]))
    assert got == {"03-09": 1.0, "03-10": 1.2, "07-24": 1.2}


def test_same_day_consensus_versions_resolve_by_time_of_day():
    """The 08:00 version expired at 15:00; whatever order rows arrive in, the 15:00 one stands."""
    rows = [dict(security_id="S", period_type="FQ", period_end="2024-06-30", as_of="2024-04-10 15:00", mean=1.2,
                 valid_to=None),
            dict(security_id="S", period_type="FQ", period_end="2024-06-30", as_of="2024-04-10 08:00", mean=1.0,
                 valid_to="2024-04-10 15:00")]
    for order in (rows, rows[::-1]):
        p = consensus_panel(data_with(order), ["2024-04-10", "2024-05-01"])
        assert list(p["consensus_mean"]) == [1.2, 1.2]


# --- signals --------------------------------------------------------------------------------

def test_revisions_breadth_dispersion_and_surprise_timing():
    cons = (cons_rows("S", [("2024-01-04", 1.00), ("2024-02-01", 1.10)], pe="2024-03-31", std=0.2, n_estimates=4,
                        n_up=3, n_down=1)
            + cons_rows("S", [("2024-04-04", 2.0)], pe="2024-06-30"))
    d = data_with(cons, actuals=[A("S", 1.21, "2024-04-20", pe="2024-03-31")])
    p = build_signals(consensus_panel(d, ["2024-01-04", "2024-02-01", "2024-04-19", "2024-04-21", "2024-04-22"],
                                      max_staleness_days=None), d)
    row = p.loc[(p["as_of"] == "2024-02-01") & (p["period_end"] == "2024-03-31")].iloc[0]
    assert np.isclose(row["rev_4w"], 0.10 / 1.10) and np.isclose(row["breadth"], 0.5)
    assert np.isclose(row["dispersion"], 0.2 / 1.10)
    q2 = p.loc[p["period_end"] == "2024-06-30"].set_index("as_of")
    assert np.isnan(q2.loc["2024-04-19", "sue"])                    # reported Apr 20, usable from Apr 21
    assert np.isclose(q2.loc["2024-04-21", "sue"], (1.21 - 1.10) / 1.10)
    assert np.isclose(q2.loc["2024-04-22", "sue"], (1.21 - 1.10) / 1.10)


def test_industry_signals_leave_the_firm_out():
    secs = pd.DataFrame({"security_id": ["S", "T", "U", "V"], "industry": ["X", "X", "X", "Y"]})
    cons = []
    for sec, new in (("S", 1.3), ("T", 1.1), ("U", 1.0), ("V", 1.2)):
        cons += cons_rows(sec, [("2024-01-04", 1.0), ("2024-02-01", new)])
    d = data_with(cons, securities=secs)
    p = build_signals(consensus_panel(d, ["2024-01-04", "2024-02-01"], max_staleness_days=None), d)
    r = p.loc[p["as_of"] == "2024-02-01"].set_index("security_id")
    assert np.isclose(r.loc["S", "ind_rev_4w"], np.mean([r.loc["T", "rev_4w"], r.loc["U", "rev_4w"]]))
    assert np.isclose(r.loc["S", "firm_rev_4w"], r.loc["S", "rev_4w"] - r.loc["S", "ind_rev_4w"])
    assert np.isnan(r.loc["V", "ind_rev_4w"])                    # alone in its industry


def test_predicted_surprise_splits_into_clean_industry_and_firm_parts(small_sim):
    data = prepare(small_sim.source().load())
    summ = SmartEstimateEngine(data).estimate(pd.Timestamp(small_sim.config.start) + pd.DateOffset(months=24)).summary
    with pytest.warns(UserWarning, match="single date"):            # one date is enough for these identities
        s = build_signals(summ, data)
    ok = ~s["smart_fallback"].astype(bool)
    assert ok.sum() > 20
    np.testing.assert_allclose(s.loc[ok, "ps"], s.loc[ok, "ps_clean"] + s.loc[ok, "ps_industry"] + s.loc[ok, "ps_firm"],
                               atol=1e-10)
    np.testing.assert_allclose(s.loc[ok, "ps_skill"], s.loc[ok, "ps"] - s.loc[ok, "ps_recency"], atol=1e-12)
    # The skill increment splits exactly into its industry and firm parts.
    np.testing.assert_allclose(s.loc[ok, "ps_skill"], s.loc[ok, "ps_industry_skill"] + s.loc[ok, "ps_firm_skill"],
                               atol=1e-10)


# --- research harness -------------------------------------------------------------------------

def _prices(sec, start, values):
    days = pd.bdate_range(start, periods=len(values))
    return pd.DataFrame({"security_id": sec, "date": days, "price": values})


def test_returns_enter_after_the_signal_date_and_event_return_contains_the_report():
    px = _prices("S", "2024-04-01", [100, 101, 102, 103, 104, 110, 111, 112, 113, 114, 115, 116])
    d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame([A("S", 1.0, "2024-04-08", pe="2024-03-31")]),
                           prices=px, consensus=pd.DataFrame(cons_rows("S", [("2024-03-01", 1.0)], pe="2024-03-31"))))
    panel = pd.DataFrame({"as_of": pd.to_datetime(["2024-04-02", "2024-04-05"]), "security_id": "S", "period_type": "FQ",
                          "period_end": pd.Timestamp("2024-03-31"), "consensus_mean": 1.0, "level_scale": 1.0})
    p = add_forward_returns(add_forward_surprise(panel, d), d, horizons=(5,), event_days=30, post_days=1)
    first = p.iloc[0]
    assert first["entry_date"] == pd.Timestamp("2024-04-03")               # next trading day, never the same day
    assert np.isclose(first["ret_5d"], 104 / 102 - 1)                      # exit: last price on/before Apr 7 (Fri 5th)
    assert np.isclose(first["event_ret"], 111 / 102 - 1)                   # through the day after the Apr 8 report
    second = p.iloc[1]                                                     # entry Apr 8 = report day: no event trade
    assert second["entry_date"] == pd.Timestamp("2024-04-08") and np.isnan(second["event_ret"])


def test_rank_ic_quantiles_and_panel_regression_recover_planted_effects():
    rng = np.random.default_rng(0)
    rows = []
    for t, date in enumerate(pd.date_range("2024-01-05", periods=30, freq="W-FRI")):
        a, b = rng.normal(size=200), rng.normal(size=200)
        y = 0.5 * a + rng.normal(size=200)
        rows.append(pd.DataFrame({"as_of": date, "a": a, "b": b, "c": a + 0.01 * rng.normal(size=200), "y": y,
                                  "flag": np.where(a > 1, 1.0, 0.0)}))
    p = pd.concat(rows, ignore_index=True)
    assert rank_ic(p, "a", "y").mean() > 0.3 and abs(rank_ic(p, "b", "y").mean()) < 0.05
    assert quantile_spread(p, "a", "y").mean() > 0.5
    assert len(quantile_spread(p, "flag", "y")) == 30               # ties share a bucket; top vs rest still defined
    p["security_id"] = np.tile(np.arange(200), 30).astype(str)
    reg = panel_regression(p, ["a", "b"], "y").set_index("signal")
    assert reg.loc["a", "t"] > 10 and abs(reg.loc["b", "t"]) < 3
    # A few huge target values must not decide the slopes (ranked target by default).
    q = p.copy()
    q.loc[q.index % 97 == 0, "y"] = 1e6 * np.sign(q.loc[q.index % 97 == 0, "b"])
    robust = panel_regression(q, ["a", "b"], "y").set_index("signal")
    assert robust.loc["a", "t"] > 10 and robust.loc["a", "t"] > 3 * abs(robust.loc["b", "t"])
    rep = signal_report(p, ["a", "b"], targets=("y",))
    assert set(rep["signal"]) == {"a", "b"} and rep.set_index("signal").loc["a", "ic_t"] > 10


def test_event_sample_and_thin_dates():
    p = pd.DataFrame({"as_of": pd.to_datetime(["2024-03-01", "2024-03-29", "2024-04-05", "2024-04-12"]),
                      "security_id": "S", "period_type": "FQ", "period_end": pd.Timestamp("2024-03-31"),
                      "announce_date": pd.Timestamp("2024-04-10"), "days_to_report": [40, 12, 5, np.nan]})
    ev = event_sample(p, max_days=30)
    assert len(ev) == 1 and ev["as_of"].item() == pd.Timestamp("2024-04-05") and ev["season"].item() == "2024Q2"
    assert list(thin_dates(p, 14)["as_of"].dt.strftime("%m-%d")) == ["03-01", "03-29", "04-12"]


# --- mapping overrides, discovery, CLI ----------------------------------------------------------

def test_run_file_mapping_override_renames_a_column():
    sm = source_map_from_spec({"base": "wrds", "tables": {"consensus": {"mean": "AVG_EST", "median": None}}})
    raw = pd.DataFrame({"TICKER": ["S"], "FPEDATS": ["2024-06-30"], "STATPERS": ["2024-04-18"], "AVG_EST": [1.5],
                        "MEDEST": [9.9], "FPI": ["6"]})
    act = pd.DataFrame({"TICKER": ["S"], "PENDS": ["2024-03-31"], "VALUE": [1.0], "ANNDATS": ["2024-04-20"],
                        "PDICITY": ["QTR"]})
    b = sm.apply({"consensus": raw, "actuals": act})
    assert b.estimates is None and b.consensus["mean"].item() == 1.5 and "median" not in b.consensus


def test_discover_reports_missing_columns_and_rewrites_the_consensus_query(tmp_path):
    need = referenced_columns(default_queries())
    db = tmp_path / "qa.sqlite"
    conn = sqlite3.connect(db)
    for table, g in need.groupby("table"):
        if table in ("TREDETPER", "TREDETCONFPER"):
            continue                                          # no broker detail in this database
        cols = [c for c in g["column"].unique() if (table, c) != ("TRESUMPER", "DEFSTDDEV")]
        conn.execute(f"CREATE TABLE {table} ({', '.join(c + ' TEXT' for c in cols)})")
    conn.commit()
    found = discover(conn, None)
    conn.close()
    status = found.queries.set_index("query")
    assert not status.loc["estimates", "ready"] and "TREDETPER (table)" in status.loc["estimates", "missing"]
    assert status.loc["consensus", "missing"] == "TRESUMPER.DEFSTDDEV"
    assert found.paths == {"detail": False, "consensus": True, "benchmark": True}
    assert "DEFSTDDEV" not in found.suggested_queries["consensus"]
    assert "consensus" in found.recommendation()
    run = tmp_path / "run.json"
    run.write_text(json.dumps({"source": {"type": "sqlite", "path": str(db)}}))
    assert main(["discover", str(run), "--out", str(tmp_path / "disc"), "--probes"]) == 0
    assert json.loads((tmp_path / "disc" / "queries.json").read_text())["consensus"].count("TRESUMPER") == 1


def test_consensus_query_requires_the_mean_and_dates():
    with pytest.raises(ValueError):
        qa_v2_consensus_query(["ESTPERMID", "PERTYPE"])


def test_cli_consensus_mode_with_signals_and_research(tmp_path):
    sim_dir, out = tmp_path / "sim", tmp_path / "out"
    assert main(["simulate", "--scenario", "decomposed", "--seed", "4", "--out", str(sim_dir)]) == 0
    spec = {
        "source": {"type": "files", "mapping": "wrds",
                   "paths": {t: str(sim_dir / f"{t}.csv") for t in ("actuals", "securities", "consensus", "prices")}},
        "mode": "consensus",
        "dates": {"start": "2017-06-02", "end": "2019-06-28", "freq": "W-FRI"},
        "signals": True,
        "research": {"horizons": [21]},
        "output_dir": str(out),
    }
    (tmp_path / "run.json").write_text(json.dumps(spec))
    assert main(["run", str(tmp_path / "run.json")]) == 0
    sig = pd.read_csv(out / "signals.csv")
    assert {"rev_4w", "breadth", "dispersion", "sue", "peer_sue", "ind_rev_4w"} <= set(sig.columns)
    assert "ps" not in sig.columns                                   # needs broker detail
    events = pd.read_csv(out / "signal_report_events.csv")
    assert {"fwd_surprise", "event_ret"} <= set(events["target"]) and events["groups"].max() >= 5
    assert (out / "signal_report_returns.csv").exists() and (out / "consensus_panel.csv").exists()


def test_example_run_files_are_valid():
    from pathlib import Path

    from smartestimates import EngineConfig

    root = Path(__file__).resolve().parents[1] / "examples"
    files = sorted(root.glob("*.json"))
    assert len(files) >= 3
    for f in files:
        spec = json.loads(f.read_text())
        EngineConfig.from_dict(spec.get("engine"))
        src = spec["source"]
        mapping = src.get("mapping", "wrds" if src["type"] == "files" else "qa_v2")
        source_map_from_spec(mapping)
        assert spec.get("mode", "detail") in ("detail", "consensus")
        assert "dates" in spec or "as_of" in spec


def test_fy_growth_uses_fy1_scale_and_an_empty_panel_is_fine():
    rows = []
    for sec, fy1, fy2 in (("S", 1.0, 1.2), ("T", 2.0, 1.8)):
        rows += [dict(security_id=sec, period_type="FY", period_end="2024-12-31", as_of="2024-01-18", mean=fy1),
                 dict(security_id=sec, period_type="FY", period_end="2025-12-31", as_of="2024-01-18", mean=fy2),
                 dict(security_id=sec, period_type="FQ", period_end="2024-03-31", as_of="2024-01-18", mean=fy1 / 4)]
    d = data_with(rows)
    with pytest.warns(UserWarning, match="single date"):
        p = build_signals(consensus_panel(d, ["2024-02-16"]), d).groupby("security_id")["fy_growth"].agg(["min", "max"])
    assert np.allclose(p.loc["S"], 0.2) and np.allclose(p.loc["T"], -0.1)     # same value on every row of the stock
    empty = consensus_panel(d, ["2020-01-01"])
    assert empty.empty and build_signals(empty, d).empty


def test_snowflake_runs_load_only_the_tables_their_mode_uses(monkeypatch):
    import smartestimates.sources as sources
    from smartestimates.pipeline import sql_source

    monkeypatch.setattr(sources, "snowflake_connector", lambda *a, **k: (lambda: None))
    spec = {"type": "snowflake", "start": "2020-01-01", "end": "2021-01-01"}
    cons, params = sql_source(spec, "consensus")
    detail, _ = sql_source(spec, "detail")
    assert sorted(cons.queries) == ["actuals", "consensus", "securities"] and params["start"] == "2020-01-01"
    assert "consensus" not in detail.queries and "estimates" in detail.queries
    chosen, _ = sql_source({**spec, "tables": ["actuals", "consensus"]}, "detail")
    assert sorted(chosen.queries) == ["actuals", "consensus"]
