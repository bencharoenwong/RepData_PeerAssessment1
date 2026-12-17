"""Data sources and mappings (incl. a SQL source via sqlite), vendor reconciliation, 12-month blend."""
import sqlite3

import numpy as np
import pandas as pd
import pytest

from smartestimates import CANONICAL, FileSource, FrameSource, SQLSource, qa_legacy_us, qa_v2, wrds, wrds_actuals_from_detail
from smartestimates.compare import reconcile, reference_as_of, twelve_month_forward
from smartestimates.sources import render


def test_render_bind_styles_and_injection_guard():
    sql = "SELECT * FROM {schema}.T WHERE A = {{a}} AND B LIKE '%x%' AND C = {{a}}"
    text, p = render(sql, {"a": 1}, "named", "DBO")
    assert text == "SELECT * FROM DBO.T WHERE A = :a AND B LIKE '%x%' AND C = :a" and p == {"a": 1}
    text, p = render(sql, {"a": 1}, "pyformat", "DBO")
    assert "%(a)s" in text and "'%%x%%'" in text
    text, p = render(sql, {"a": 1}, "qmark", "DBO")
    assert text.count("?") == 2 and p == [1, 1]
    with pytest.raises(KeyError):
        render(sql, {}, "named", "DBO")
    with pytest.raises(ValueError):
        render(sql, {"a": 1}, "named", "DBO; DROP TABLE X")


def test_sql_source_matches_frame_source_via_sqlite():
    est = pd.DataFrame({"security_id": ["S", "S"], "broker_id": ["B1", "B2"], "period_type": ["FQ", "FQ"],
                        "period_end": ["2024-06-30", "2024-06-30"], "value": [1.0, 1.1],
                        "estimate_date": ["2024-04-01", "2024-04-02"]})
    act = pd.DataFrame({"security_id": ["S"], "period_type": ["FQ"], "period_end": ["2024-06-30"],
                        "actual_value": [1.05], "announce_date": ["2024-07-25"]})
    conn = sqlite3.connect(":memory:")
    est.to_sql("est", conn, index=False)
    act.to_sql("act", conn, index=False)
    queries = {"estimates": "SELECT * FROM est WHERE estimate_date >= {{start}}",
               "actuals": "SELECT * FROM act WHERE announce_date >= {{start}}"}
    via_sql = SQLSource(conn, queries, CANONICAL).load(start="2024-01-01")
    via_frames = FrameSource({"estimates": est, "actuals": act}, CANONICAL).load()
    pd.testing.assert_frame_equal(via_sql.estimates, via_frames.estimates)
    pd.testing.assert_frame_equal(via_sql.actuals, via_frames.actuals)


def test_wrds_mapping_and_actuals_from_detail(tmp_path):
    detail = pd.DataFrame({"TICKER": ["IBM", "IBM", "IBM"], "ESTIMATOR": [7, 7, 9], "ANALYS": [1, 1, 2],
                           "FPI": ["6", "1", 6], "VALUE": [2.1, 9.5, 2.0], "FPEDATS": ["2024-06-30", "2024-12-31", "2024-06-30"],
                           "ANNDATS": ["2024-04-01"] * 3, "ACTDATS": ["2024-04-02"] * 3,
                           "ACTUAL": [2.2, np.nan, 2.2], "ANNDATS_ACT": ["2024-07-20", None, "2024-07-20"]})
    actuals = wrds_actuals_from_detail(detail)
    assert len(actuals) == 1 and actuals.iloc[0]["PDICITY"] == "QTR"
    p_est, p_act = tmp_path / "det.csv", tmp_path / "act.csv"
    detail.to_csv(p_est, index=False)
    actuals.to_csv(p_act, index=False)
    b = FileSource({"estimates": p_est, "actuals": p_act}, wrds()).load()
    assert list(b.estimates["period_type"]) == ["FQ", "FY", "FQ"]
    assert list(b.estimates["broker_id"].astype(str)) == ["7", "7", "9"]
    assert b.actuals.iloc[0]["period_type"] == "FQ"


def test_qa_v2_mapping_flags_and_strict_pit():
    raw_est = pd.DataFrame({"ESTPERMID": [30064817552] * 3, "BROKERID": [1, 2, 3], "PERTYPE": [3, 4, 1],
                            "PERENDDATE": ["2024-06-30"] * 3, "VALUE": [1.0, 4.0, 0.1],
                            "ANNOUNCE_UTC": ["2024-04-01"] * 3, "EFFECTIVE_UTC": ["2024-04-01"] * 3,
                            "ACTIVATION_UTC": ["2024-04-03"] * 3, "ISEXCLUDED": [False, True, False], "ISOPEN": [True, True, False]})
    raw_act = pd.DataFrame({"ESTPERMID": [30064817552], "PERTYPE": [3], "PERENDDATE": ["2024-06-30"], "ACTUAL": [1.1],
                            "ANNOUNCE_UTC": ["2024-07-20"], "ACTIVATION_UTC": ["2024-07-22"]})
    b = qa_v2().apply({"estimates": raw_est, "actuals": raw_act})
    assert list(b.estimates["period_type"][:2]) == ["FQ", "FY"] and pd.isna(b.estimates["period_type"][2])
    assert list(b.estimates["vendor_excluded"]) == [False, True, False]     # ISOPEN ignored unless trusted
    assert list(qa_v2(use_isopen=True).apply({"estimates": raw_est, "actuals": raw_act}).estimates["vendor_excluded"]) \
        == [False, True, True]
    assert str(b.estimates["available_date"].iloc[0]) == "2024-04-01"
    strict = qa_v2(strict_pit=True).apply({"estimates": raw_est, "actuals": raw_act})
    assert str(strict.estimates["available_date"].iloc[0]) == "2024-04-03"
    assert pd.Timestamp(strict.actuals["announce_date"].iloc[0]) == pd.Timestamp("2024-07-22")


def test_qa_legacy_drops_parent_basis_rows():
    raw = pd.DataFrame({"CODE": [1, 1], "BROKER": [5, 6], "PERTYPE": [1, 1], "PERDATE": ["2024-12-31"] * 2,
                        "VALUE_": [2.0, 2.1], "ESTDATE": ["2024-04-01"] * 2, "CURRENCY_": ["", "P"]})
    act = pd.DataFrame({"CODE": [1], "PERTYPE": ["A"], "PERDATE": ["2024-12-31"], "VALUE_": [2.2], "RPTDATE": ["2025-02-10"]})
    b = qa_legacy_us().apply({"estimates": raw, "actuals": act})
    assert len(b.estimates) == 1 and b.estimates.iloc[0]["period_type"] == "FY" and b.actuals.iloc[0]["period_type"] == "FY"


def test_reference_as_of_picks_the_row_valid_at_each_date():
    ref = pd.DataFrame({"security_id": ["S", "S"], "period_type": ["FQ", "FQ"],
                        "period_end": pd.to_datetime(["2024-06-30"] * 2), "mean": [1.0, 1.2],
                        "effective_date": pd.to_datetime(["2024-04-01", "2024-04-10"]),
                        "expire_date": pd.to_datetime(["2024-04-10", None])})
    at = reference_as_of(ref, ["2024-03-31", "2024-04-05", "2024-04-10", "2024-05-01"]).set_index("as_of")["mean"]
    assert at.to_dict() == {pd.Timestamp("2024-04-05"): 1.0, pd.Timestamp("2024-04-10"): 1.2, pd.Timestamp("2024-05-01"): 1.2}


def test_reconcile_counts_and_tolerance():
    ours = pd.DataFrame({"security_id": ["S", "T", "U"], "period_type": "FQ", "period_end": pd.Timestamp("2024-06-30"),
                         "as_of": pd.Timestamp("2024-05-01"), "consensus_mean": [1.0, 2.0, 3.0], "level_scale": [1.0, 2.0, 3.0]})
    ref = ours[["security_id", "period_type", "period_end", "as_of"]].iloc[:2].assign(mean=[1.0, 2.1])
    stats, rows = reconcile(ours, ref, "consensus_mean", "mean")
    assert stats["n_matched"] == 2 and stats["n_only_ours"] == 1 and stats["share_within_tol"] == 0.5


def test_twelve_month_forward_weights_and_no_zero_fill():
    as_of = pd.Timestamp("2024-03-15")
    rows = [("FY1", "2024-12-31", 1.0), ("FY2", "2025-12-31", 2.0)]
    s = pd.DataFrame([{"as_of": as_of, "security_id": "S", "period_type": "FY", "relative_period": rp,
                       "period_end": pd.Timestamp(pe), "smart_estimate": v} for rp, pe, v in rows])
    out = twelve_month_forward(s).iloc[0]
    assert np.isclose(out["weight_near"], 9 / 12) and np.isclose(out["smart_estimate_12m"], 0.75 * 1 + 0.25 * 2)
    # FY1 ended but unreported: blend FY2 and FY3; FY3 missing -> NaN, never zero.
    s2 = s.assign(as_of=pd.Timestamp("2025-02-10"))
    out2 = twelve_month_forward(s2).iloc[0]
    assert bool(out2["fy1_ended"]) and np.isclose(out2["weight_near"], 10 / 12) and np.isnan(out2["smart_estimate_12m"])
