"""Regression tests for the confirmed findings of the adversarial review (see HANDOVER.md).

Each test is the reviewer's counterexample, reduced to a few rows, plus the expected result.
"""
import json

import numpy as np
import pandas as pd
import pytest

from conftest import ACT_COLS, A, E, build, run
from smartestimates import DataBundle, EngineConfig, SmartEstimateEngine, prepare
from smartestimates.cli import main
from smartestimates.discover import default_queries, discover, referenced_columns
from smartestimates.evaluate import dm_test
from smartestimates.mappings import qa_legacy_us, source_map_from_spec
from smartestimates.research import add_forward_returns, add_forward_surprise, event_sample, signal_report
from smartestimates.schema import conform
from smartestimates.signals import attach_vendor_smart, build_signals, consensus_panel
from smartestimates.skill import SkillModel


def reasons(detail):
    return dict(zip(detail["estimator_id"], detail["reason"]))


# 1. A production run for one date must still produce lagged signals ---------------------------

def test_single_date_run_builds_signal_history(tmp_path):
    sim_dir, out = tmp_path / "sim", tmp_path / "out"
    assert main(["simulate", "--scenario", "decomposed", "--seed", "6", "--out", str(sim_dir)]) == 0
    spec = {"source": {"type": "files", "mapping": "wrds",
                       "paths": {t: str(sim_dir / f"{t}.csv") for t in ("actuals", "securities", "consensus")}},
            "mode": "consensus", "as_of": "2018-03-02", "signals": True, "output_dir": str(out)}
    (tmp_path / "run.json").write_text(json.dumps(spec))
    assert main(["run", str(tmp_path / "run.json")]) == 0
    sig = pd.read_csv(out / "signals.csv")
    assert sig["as_of"].nunique() == 1                                    # only the requested date is reported
    assert sig["rev_4w"].notna().mean() > 0.5 and sig["sue"].notna().mean() > 0.5


def test_single_date_panel_warns():
    rows = [dict(security_id="S", period_type="FQ", period_end="2024-06-30", as_of="2024-04-01", mean=1.0)]
    d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame(columns=ACT_COLS), consensus=pd.DataFrame(rows)))
    with pytest.warns(UserWarning, match="single date"):
        build_signals(consensus_panel(d, ["2024-04-05"]), d)


# 2. Consensus-only path: an actual in another currency than the consensus is not scored --------

def test_consensus_path_blanks_an_actual_in_another_currency():
    cons = [dict(security_id="S", period_type="FQ", period_end="2024-03-31", as_of="2024-03-15", mean=1.0, currency="USD")]
    act = [dict(A("S", 150.0, "2024-04-20", pe="2024-03-31"), currency="JPY")]
    d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame(act), consensus=pd.DataFrame(cons)))
    assert np.isnan(d.actuals["actual_value"].iloc[0])
    q = d.quality.set_index(["table", "step"])["rows"]
    assert q[("actuals", "currency_differs_from_consensus_value_blanked")] == 1


def test_revision_across_a_currency_change_is_empty():
    rows = [dict(security_id="S", period_type="FQ", period_end="2024-06-30", as_of=d, mean=m, currency=c)
            for d, m, c in (("2024-03-01", 1.0, "USD"), ("2024-03-29", 150.0, "JPY"))]
    d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame(columns=ACT_COLS), consensus=pd.DataFrame(rows)))
    p = build_signals(consensus_panel(d, ["2024-03-01", "2024-03-29"]), d)
    assert p["rev_4w"].isna().all()


# 3. Significance holds its size when firms have persistent traits -----------------------------

def test_dm_test_size_with_persistent_firm_effects():
    rng = np.random.default_rng(3)
    rejections = 0
    for _ in range(120):
        firms, quarters = 40, 10
        f = np.repeat(np.arange(firms), quarters)
        q = np.tile(np.arange(quarters), firms)
        effect = rng.normal(0, 1.0, firms)[f] + rng.normal(0, 0.3, quarters)[q] + rng.normal(0, 0.5, len(f))
        keys = pd.DataFrame({"security_id": f.astype(str), "period_type": "FQ",
                             "period_end": pd.Timestamp("2022-03-31") + pd.to_timedelta(91 * q, unit="D")})
        rejections += dm_test(effect, np.zeros(len(f)), keys, pd.Series(q.astype(str)))[2] < 0.05
    assert rejections / 120 < 0.12          # quarter-only clustering rejected 55-75% here


def test_research_t_stats_hold_size_with_persistent_firm_effects():
    rng = np.random.default_rng(4)
    big = 0
    for _ in range(60):
        n, seasons = 100, 12
        fx, fy = rng.normal(size=n), rng.normal(size=n)
        p = pd.concat([pd.DataFrame({"season": s, "security_id": np.arange(n).astype(str),
                                     "x": fx + rng.normal(size=n), "y": fy + rng.normal(size=n)})
                       for s in range(seasons)], ignore_index=True)
        big += abs(signal_report(p, ["x"], targets=("y",), by="season").iloc[0]["ic_t"]) > 2.2
    assert big / 60 < 0.12                  # per-season ICs averaged with NW rejected ~45-50% here


# 4. The consensus validity rule is never inferred from the data seen -------------------------

def test_interval_consensus_with_nothing_expired_yet_matches_the_full_history():
    full = [dict(security_id="S", period_type="FQ", period_end="2024-06-30", as_of="2024-01-10", mean=1.0,
                 valid_to="2024-05-01"),
            dict(security_id="T", period_type="FQ", period_end="2024-06-30", as_of="2024-01-10", mean=2.0,
                 valid_to=None)]
    seen = [dict(r, valid_to=None) for r in full]                  # at T = Mar 1 no expiry has happened yet
    out = []
    for rows in (full, seen):
        d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame(columns=ACT_COLS), consensus=pd.DataFrame(rows)))
        out.append(consensus_panel(d, ["2024-03-01"])["consensus_mean"].tolist())
    assert out[0] == out[1] == [1.0, 2.0]


# 5. A skill record never contains an actual that is not yet usable --------------------------

def test_actual_announced_on_the_close_day_is_not_used_that_day():
    pe, ann = "2024-03-31", "2024-07-29"                           # announce = period end + 120 days (FQ close)
    est = []
    for b, v in (("B1", 1.00), ("B2", 1.60), ("B3", 1.30)):
        est += [E("S", b, v, "2024-04-15", pe=pe), E("S", b, v, "2024-07-10", pe=pe)]
    est += [E("S", b, v, "2024-07-01", pe="2024-06-30") for b, v in (("B1", 1.0), ("B2", 2.0), ("B3", 1.5))]
    data = prepare(DataBundle(estimates=pd.DataFrame(est), actuals=pd.DataFrame([A("S", 1.00, ann, pe=pe)])))
    sk = SkillModel.build(data, data.config)
    before = sk.as_of("2024-07-28").set_index("estimator_id")["rel_total"]
    on_day = sk.as_of("2024-07-29").set_index("estimator_id")["rel_total"]
    pd.testing.assert_series_equal(before, on_day)


# 6. Event returns: weekend reports, and the last tradable date ----------------------------------

def test_event_return_contains_the_reaction_to_a_weekend_report():
    days = pd.bdate_range("2024-04-01", periods=10)                  # Mon Apr 1 .. Fri Apr 12
    px = pd.DataFrame({"security_id": "S", "date": days, "price": [100, 100, 100, 100, 100, 120, 120, 120, 120, 120]})
    d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame([A("S", 1.0, "2024-04-06", pe="2024-03-31")]),
                           prices=px, consensus=pd.DataFrame([dict(security_id="S", period_type="FQ",
                                                                   period_end="2024-03-31", as_of="2024-03-01", mean=1.0)])))
    panel = pd.DataFrame({"as_of": pd.to_datetime(["2024-04-02"]), "security_id": "S", "period_type": "FQ",
                          "period_end": pd.Timestamp("2024-03-31"), "consensus_mean": 1.0, "level_scale": 1.0})
    p = add_forward_returns(add_forward_surprise(panel, d), d, horizons=(5,))
    assert np.isclose(p["event_ret"].iloc[0], 0.2)                  # Saturday report, Monday jump is inside


def test_tradable_event_sample_uses_the_last_date_a_trade_was_possible():
    p = pd.DataFrame({"as_of": pd.to_datetime(["2024-03-29", "2024-04-05"]), "security_id": "S", "period_type": "FQ",
                      "period_end": pd.Timestamp("2024-03-31"), "announce_date": pd.Timestamp("2024-04-08"),
                      "days_to_report": [10, 3], "entry_date": pd.to_datetime(["2024-04-01", "2024-04-08"])})
    assert event_sample(p)["as_of"].item() == pd.Timestamp("2024-04-05")                  # for surprises
    assert event_sample(p, tradable=True)["as_of"].item() == pd.Timestamp("2024-03-29")   # for event returns


# 7. discover checks what run will execute ------------------------------------------------------

def test_discover_uses_the_run_file_queries_and_tables_without_alias(tmp_path):
    need = referenced_columns(default_queries())
    db = tmp_path / "qa.sqlite"
    import sqlite3
    conn = sqlite3.connect(db)
    for table, g in need.groupby("table"):
        conn.execute(f"CREATE TABLE {table} ({', '.join(c + ' TEXT' for c in g['column'].unique())})")
    conn.commit()
    conn.close()
    typo = "SELECT S.DEFMEANEST_TYPO FROM {schema}.TRESUMPER S WHERE S.MEASURE = {{measure}}"
    run = tmp_path / "run.json"
    run.write_text(json.dumps({"source": {"type": "sqlite", "path": str(db), "queries": {"consensus": typo}}}))
    assert main(["discover", str(run), "--out", str(tmp_path / "d")]) == 0
    cols = pd.read_csv(tmp_path / "d" / "columns.csv")
    assert not cols.loc[(cols["query"] == "consensus") & (cols["column"] == "DEFMEANEST_TYPO"), "present"].item()
    no_alias = referenced_columns({"q": "SELECT TREINFO.ESTPERMID FROM {schema}.TREINFO WHERE TREINFO.ORGPERMID = 1"})
    assert set(no_alias["column"]) == {"ESTPERMID", "ORGPERMID"}


# 8. A stale majority cannot outvote current estimates on basis ---------------------------------

def test_basis_majority_is_taken_among_young_estimates():
    est = [E("S", f"B{i}", 1.0, "2024-01-01", basis="P", pe="2024-09-30") for i in (1, 2, 3)]
    est += [E("S", f"B{i}", 0.8, "2024-05-20", basis="D", pe="2024-09-30") for i in (4, 5)]
    s, d = run(build(est), "2024-05-23")                            # P estimates are 143 days old
    assert s["n_included"].item() == 2 and np.isclose(s["smart_estimate"].item(), 0.8)
    assert {reasons(d)[f"B{i}"] for i in (1, 2, 3)} == {"basis"}


# 9. A repeated index label neither multiplies rows nor breaks time-of-day order ---------------

def test_conform_with_a_repeated_index():
    a = pd.DataFrame([E("S", "B1", 1.0, "2024-04-01 09:00")])
    b = pd.DataFrame([E("S", "B1", 1.2, "2024-04-01 15:00")])
    est = pd.concat([b, a])                                          # both rows have index 0
    out = conform(est, "estimates")
    assert len(out) == 2
    data = prepare(DataBundle(estimates=est, actuals=pd.DataFrame(columns=ACT_COLS)))
    assert data.estimates["value"].tolist() == [1.2]                  # the 15:00 revision wins


# 10. Time zones: offsets that change with daylight saving, and tz-aware as-of dates ------------

def test_mixed_utc_offsets_and_tz_aware_dates():
    est = pd.DataFrame([E("S", "B1", 1.0, "2024-03-08T10:00:00-05:00"), E("S", "B2", 1.0, "2024-03-12T10:00:00-04:00"),
                        E("S", "B3", 1.0, "2024-03-12T11:00:00-04:00")])
    data = prepare(DataBundle(estimates=est, actuals=pd.DataFrame(columns=ACT_COLS)))
    assert data.estimates["estimate_date"].min() == pd.Timestamp("2024-03-08")
    tz_date = pd.Timestamp("2024-04-01 20:00", tz="UTC")
    assert len(SmartEstimateEngine(data).run([tz_date]).summary) == 1


# 11. A run-file filter adds to the base mapping's own filter ----------------------------------

def test_filter_override_keeps_the_base_filter():
    raw = pd.DataFrame({"CODE": ["S", "S"], "BROKER": [1, 2], "PERTYPE": [2, 2], "PERDATE": ["2024-06-30"] * 2,
                        "VALUE_": [1.0, 5.0], "ESTDATE": ["2024-04-01"] * 2, "MEASURE": ["EPS"] * 2, "CURRENCY_": ["", "P"]})
    act = pd.DataFrame({"CODE": ["S"], "PERDATE": ["2024-03-31"], "VALUE_": [1.0], "RPTDATE": ["2024-04-20"], "PERTYPE": ["Q"]})
    sm = source_map_from_spec({"base": "qa_legacy_us", "tables": {"estimates": {"_filter": {"column": "MEASURE", "in": ["EPS"]}}}})
    assert sm.apply({"estimates": raw, "actuals": act}).estimates["value"].tolist() == [1.0]
    assert qa_legacy_us().apply({"estimates": raw, "actuals": act}).estimates["value"].tolist() == [1.0]


# 12. Analyst mode: one live estimate per broker, clusters count brokers -------------------------

def test_analyst_mode_counts_brokers():
    from smartestimates import DataConfig

    cfg = EngineConfig(data=DataConfig(estimator_level="analyst"))
    est = [E("S", f"B{i}", 1.0, "2024-03-01", analyst_id=f"A{i}") for i in (1, 2, 3, 4, 5)]
    est += [E("S", "B1", 1.0, "2024-03-01", analyst_id="A9"),
            E("S", "B1", 1.05, "2024-04-10", analyst_id="A1"), E("S", "B1", 1.05, "2024-04-11", analyst_id="A9"),
            E("S", "B2", 1.05, "2024-04-12", analyst_id="A2")]
    s, d = run(build(est, config=cfg), "2024-04-15", config=cfg)
    assert s["n_estimates"].item() == 5                              # five brokers, not six analysts
    assert pd.isna(s["cluster_start"].item())                         # two brokers revising is not a cluster


# 13. Ids: numeric vendor ids match, "123.0" means 123 ----------------------------------------

def test_numeric_ids_match_across_frames():
    panel = pd.DataFrame({"as_of": pd.to_datetime(["2024-04-05"]), "security_id": ["30064817552"], "period_type": "FQ",
                          "period_end": pd.Timestamp("2024-06-30"), "consensus_mean": 1.0, "level_scale": 1.0})
    vendor = panel[["as_of", "security_id", "period_type", "period_end"]].assign(security_id=[30064817552.0], smart=1.1)
    assert attach_vendor_smart(panel, vendor)["vendor_smart"].item() == 1.1
    est = pd.DataFrame([E("123.0", "B1", 1.0, "2024-04-01"), E(123, "B2", 1.0, "2024-04-01")])
    assert set(prepare(DataBundle(estimates=est, actuals=pd.DataFrame(columns=ACT_COLS))).estimates["security_id"]) == {"123"}


# 14. Edge cases: empty engine output, bad prices, same-day corrections ------------------------

def test_empty_engine_summary_bad_prices_and_same_day_actual_correction():
    data = build([E("S", "B1", 1.0, "2024-04-01")])
    empty = SmartEstimateEngine(data).run(["2020-01-03"]).summary
    assert build_signals(empty, data).empty
    px = pd.DataFrame({"security_id": "S", "date": pd.to_datetime(["2024-04-01", "2024-04-02", "2024-04-02"]),
                       "price": [0.0, 10.0, 11.0]})
    d = prepare(DataBundle(estimates=None, actuals=pd.DataFrame(columns=ACT_COLS), prices=px,
                           consensus=pd.DataFrame([dict(security_id="S", period_type="FQ", period_end="2024-06-30",
                                                        as_of="2024-03-01", mean=1.0)])))
    assert d.prices["price"].tolist() == [11.0]                       # zero dropped, last of the day kept
    act = pd.DataFrame([dict(A("S", 1.00, "2024-04-20 08:00", pe="2024-03-31")),
                        dict(A("S", 1.05, "2024-04-20 17:00", pe="2024-03-31")),
                        dict(A("S", 1.10, "2024-05-02", pe="2024-03-31"))])
    d2 = prepare(DataBundle(estimates=None, actuals=act, consensus=pd.DataFrame(
        [dict(security_id="S", period_type="FQ", period_end="2024-03-31", as_of="2024-03-01", mean=1.0)])))
    assert d2.actuals["actual_value"].tolist() == [1.05]              # the day's last print; the restatement dropped
