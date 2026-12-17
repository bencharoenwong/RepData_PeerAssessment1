"""Combination: identities that must hold, and edge cases that must not break."""
import numpy as np
import pandas as pd
import pytest

from smartestimates import SmartEstimateEngine
from smartestimates.combine import combine
from smartestimates.snapshot import apply_exclusions, candidates_at
from conftest import A, E, build, run


def scored_at(data, as_of):
    cand, events = candidates_at(data, as_of, data.config)
    return apply_exclusions(cand, events, data, data.config)


def skills_table(ids, total=1.0, industry=1.0, firm=1.0):
    return pd.DataFrame({"estimator_id": list(ids), "rel_total": total, "rel_industry": industry, "rel_firm": firm})


def two_industry_book():
    """Brokers covering several firms in two industries, with different recency."""
    est, ind = [], {}
    for j, sec in enumerate(["F1", "F2", "F3", "G1", "G2"]):
        ind[sec] = "IND_F" if sec.startswith("F") else "IND_G"
        for i, b in enumerate(["B1", "B2", "B3", "B4"]):
            est.append(E(sec, b, 1.0 + 0.03 * i - 0.02 * j + (0.05 if b == "B2" and sec.startswith("F") else 0),
                         f"2024-04-{1 + 3 * i:02d}"))
    return build(est, industries=ind)


def test_equal_skills_make_decomposed_equal_recency_weighted():
    data = two_industry_book()
    sc = scored_at(data, "2024-04-20")
    s, _ = combine(sc, skills_table(sc["estimator_id"].unique()), data.config)
    assert np.allclose(s["est_decomposed"], s["est_recency"])
    assert np.allclose(s["est_accuracy"], s["est_recency"])


def test_skill_differences_move_the_estimate_and_weights_sum_to_one():
    data = two_industry_book()
    sc = scored_at(data, "2024-04-20")
    sk = skills_table(["B1", "B2", "B3", "B4"], total=[1.0, 0.5, 1.0, 1.0], industry=[1.0, 0.3, 1.0, 2.0], firm=[1.0, 2.0, 1.0, 1.0])
    s, d = combine(sc, sk, data.config)
    assert not np.allclose(s["est_decomposed"], s["est_recency"])
    sums = d[d["included"]].groupby(["security_id", "period_end"])[["weight_industry", "weight_firm", "weight_accuracy"]].sum()
    assert np.allclose(sums.to_numpy(), 1.0)
    # B2 (skilled at industry, poor at firm) gets more industry weight than firm weight.
    b2 = d[(d["estimator_id"] == "B2") & d["included"]]
    assert (b2["weight_industry"] > b2["weight_firm"]).all()


def test_tilt_needs_two_firms_in_the_industry():
    data = build([E("S", "B1", 1.1, "2024-04-01"), E("S", "B2", 0.9, "2024-04-01")], industries={"S": "IND"})
    _, d = run(data, "2024-04-02")
    assert (d["industry_tilt"] == 0).all()


def test_unknown_industry_never_pools_firms():
    est = [E(s, b, 1.0 + 0.1 * k, "2024-04-01") for s in ("S", "T") for k, b in enumerate(["B1", "B2"])]
    _, d = run(build(est), "2024-04-02")
    assert (d["industry_tilt"] == 0).all()


def test_single_estimate():
    s, d = run(build([E("S", "B1", 1.23, "2024-04-01")]), "2024-04-02")
    row = s.iloc[0]
    assert row["smart_estimate"] == row["consensus_mean"] == 1.23
    assert bool(row["low_coverage"]) and row["surprise_signal"] == 0


def test_negative_consensus_surprise_has_the_right_sign():
    data = build([E("S", "B1", -1.0, "2024-01-15", pe="2024-09-30"), E("S", "B2", -1.0, "2024-01-15", pe="2024-09-30"),
                  E("S", "B3", -0.80, "2024-06-01", pe="2024-09-30"), E("S", "B4", -0.80, "2024-06-01", pe="2024-09-30")])
    s, _ = run(data, "2024-06-02")
    row = s.iloc[0]
    assert row["smart_estimate"] > row["consensus_mean"]          # recent, less negative estimates weigh more
    assert row["predicted_surprise_pct"] > 0                       # not flipped by the negative mean


def test_near_zero_consensus_surprise_is_bounded_by_history():
    hist = [A("S", v, d, pe=p) for v, d, p in [(0.5, "2023-10-25", "2023-09-30"), (0.6, "2024-01-25", "2023-12-31"),
                                               (0.55, "2024-04-25", "2024-03-31")]]
    est = [E("S", "B1", 0.001, "2024-05-01"), E("S", "B2", 0.003, "2024-05-10"), E("S", "B3", -0.001, "2024-05-01")]
    s, _ = run(build(est, hist), "2024-05-12")
    assert abs(s["predicted_surprise_pct"].item()) < 5


def test_all_estimates_excluded_keeps_audit_trail():
    data = build([E("S", "B1", 1.0, "2024-04-01", vendor_excluded=True)])
    s, d = run(data, "2024-04-02")
    assert s.empty and list(d["reason"]) == ["vendor"]


def test_engine_with_no_data_at_date_returns_empty_frames():
    data = build([E("S", "B1", 1.0, "2024-04-01")])
    s, d = run(data, "2020-01-01")
    assert s.empty and d.empty and "smart_estimate" in s.columns


def test_engine_rejects_incomplete_skill_table():
    data = build([E("S", "B1", 1.0, "2024-04-01")])
    with pytest.raises(ValueError, match="rel_firm"):
        SmartEstimateEngine(data, skills=pd.DataFrame({"estimator_id": ["B1"], "rel_total": [1.0], "rel_industry": [1.0]}))
