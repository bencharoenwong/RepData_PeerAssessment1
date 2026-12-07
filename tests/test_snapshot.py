"""Which estimates count at an as-of date: point-in-time visibility and exclusion rules."""
import pandas as pd

from conftest import A, E, build, run


def reasons(detail):
    return dict(zip(detail["estimator_id"], detail["reason"]))


def five(values, date="2024-04-01", sec="S", **kw):
    return [E(sec, f"B{i}", v, date, **kw) for i, v in enumerate(values, 1)]


# --- point in time ----------------------------------------------------------------------

def test_estimate_invisible_before_it_is_available():
    data = build([E("S", "B1", 1.0, "2024-03-01", available_date="2024-03-05")])
    s, _ = run(data, "2024-03-04")
    assert s.empty
    s, _ = run(data, "2024-03-05")
    assert len(s) == 1


def test_latest_record_per_broker_wins():
    data = build([E("S", "B1", 1.0, "2024-03-01"), E("S", "B1", 1.2, "2024-03-10")])
    assert run(data, "2024-03-05")[0]["consensus_mean"].item() == 1.0
    assert run(data, "2024-03-15")[0]["consensus_mean"].item() == 1.2


def test_target_drops_out_once_reported():
    data = build([E("S", "B1", 1.0, "2024-04-01")], [A("S", 1.1, "2024-07-25")])
    assert len(run(data, "2024-07-24")[0]) == 1
    assert run(data, "2024-07-25")[0].empty


def test_relative_periods_label_unreported_periods():
    data = build([E("S", "B1", 1.0, "2024-04-01", pe="2024-06-30"), E("S", "B1", 1.1, "2024-04-01", pe="2024-09-30")])
    s, _ = run(data, "2024-04-02")
    assert list(s.sort_values("period_end")["relative_period"]) == ["FQ1", "FQ2"]


# --- stops and vendor exclusions -----------------------------------------------------------

def test_stop_excludes_older_estimate_until_a_new_one():
    est = [E("S", "B1", 1.0, "2024-02-01"), E("S", "B2", 1.0, "2024-02-01"), E("S", "B1", 1.1, "2024-03-10")]
    data = build(est, stops=[dict(security_id="S", broker_id="B1", stop_start="2024-03-01",
                                  period_type="FQ", period_end="2024-06-30")])
    assert reasons(run(data, "2024-02-15")[1])["B1"] == ""
    assert reasons(run(data, "2024-03-05")[1])["B1"] == "stopped"
    assert reasons(run(data, "2024-03-15")[1])["B1"] == ""


def test_restriction_interval_blocks_estimates_while_active():
    est = [E("S", "B1", 1.0, "2024-03-10"), E("S", "B2", 1.0, "2024-03-10")]
    data = build(est, stops=[dict(security_id="S", broker_id="B1", stop_start="2024-03-01", stop_end="2024-03-20",
                                  is_restriction=True)])
    assert reasons(run(data, "2024-03-15")[1])["B1"] == "stopped"
    assert reasons(run(data, "2024-03-25")[1])["B1"] == ""


def test_open_restriction_blocks_exactly_like_one_with_a_later_end():
    """Production sees an empty end date; a backtest sees the end. Before it, both must agree."""
    est = [E("S", "B1", 1.3, "2024-03-10"), E("S", "B2", 1.0, "2024-03-10"), E("S", "B3", 1.0, "2024-03-10")]
    stop = dict(security_id="S", broker_id="B1", stop_start="2024-03-01", is_restriction=True)
    open_ = run(build(est, stops=[stop]), "2024-04-01")[0]
    ended = run(build(est, stops=[{**stop, "stop_end": "2024-06-01"}]), "2024-04-01")[0]
    assert open_["consensus_mean"].item() == ended["consensus_mean"].item() == 1.0


def test_coverage_stop_without_end_lets_a_new_estimate_resume():
    est = [E("S", "B1", 1.0, "2024-02-01"), E("S", "B2", 1.0, "2024-02-01"), E("S", "B1", 1.2, "2024-03-10")]
    data = build(est, stops=[dict(security_id="S", broker_id="B1", stop_start="2024-03-01")])
    assert reasons(run(data, "2024-03-05")[1])["B1"] == "stopped"
    assert reasons(run(data, "2024-03-15")[1])["B1"] == ""


def test_vendor_flag_and_exclusion_window():
    est = [E("S", "B1", 1.0, "2024-02-01"), E("S", "B2", 1.0, "2024-02-01", vendor_excluded=True)]
    excl = [dict(security_id="S", broker_id="B1", period_type="FQ", period_end="2024-06-30",
                 estimate_date="2024-02-01", exclude_start="2024-03-01", exclude_end="2024-03-10")]
    data = build(est, exclusions=excl)
    r = reasons(run(data, "2024-03-05")[1])
    assert r == {"B1": "vendor", "B2": "vendor"}
    assert reasons(run(data, "2024-03-12")[1])["B1"] == ""


# --- age ----------------------------------------------------------------------------------------

def test_age_rules_for_smart_estimate_and_vendor_consensus():
    data = build([E("S", "B1", 1.0, "2024-01-01"), E("S", "B2", 2.0, "2024-05-01")], pe="2024-09-30") \
        if False else build([E("S", "B1", 1.0, "2024-01-01", pe="2024-09-30"),
                             E("S", "B2", 2.0, "2024-05-01", pe="2024-09-30")])
    s, d = run(data, "2024-05-15")          # B1 is 135 days old: out of the smart estimate, in the I/B/E/S-style mean
    assert reasons(d)["B1"] == "age"
    assert s["consensus_mean"].item() == 1.5 and s["smart_estimate"].item() == 2.0
    s, d = run(data, "2024-07-05")          # 186 days: gone from the vendor-style mean too
    assert "B1" not in set(d["estimator_id"]) and s["consensus_mean"].item() == 2.0


# --- revision clusters ---------------------------------------------------------------------------

def _cluster_data(up=(True, True, True, True)):
    est = five([1.0] * 5, date="2024-03-01")
    for i, (day, u) in enumerate(zip(["2024-04-10", "2024-04-11", "2024-04-11", "2024-04-12"], up), 1):
        est.append(E("S", f"B{i}", 1.05 if u else 0.95, day))
    return build(est)


def test_cluster_excludes_estimates_older_than_a_same_direction_revision_burst():
    s, d = run(_cluster_data(), "2024-04-15")
    assert reasons(d)["B5"] == "cluster"
    assert s["cluster_start"].item() == pd.Timestamp("2024-04-10")
    assert abs(s["consensus_mean"].item() - 1.04) < 1e-9      # vendor-style mean still includes B5
    assert abs(s["filtered_mean"].item() - 1.05) < 1e-9


def test_mixed_direction_revisions_are_not_a_cluster():
    s, d = run(_cluster_data(up=(True, True, False, False)), "2024-04-15")
    assert reasons(d)["B5"] == ""
    assert pd.isna(s["cluster_start"].item())


def test_one_broker_revising_on_several_days_is_not_a_cluster():
    est = five([1.0] * 5, date="2024-03-01")
    est += [E("S", "B1", v, day) for v, day in ((1.05, "2024-04-10"), (1.10, "2024-04-11"), (1.15, "2024-04-12"))]
    s, d = run(build(est), "2024-04-15")
    assert pd.isna(s["cluster_start"].item())
    assert s["n_included"].item() == 5


def test_cluster_direction_is_recorded():
    s, _ = run(_cluster_data(), "2024-04-15")
    assert s["cluster_direction"].item() == 1.0
    down = five([1.0] * 5, date="2024-03-01") + [E("S", f"B{i}", 0.9, "2024-04-11") for i in (1, 2, 3)]
    s, _ = run(build(down), "2024-04-15")
    assert s["cluster_direction"].item() == -1.0


# --- outliers: catch data errors, keep bold calls -------------------------------------------------

def test_split_error_is_an_outlier():
    d = run(build(five([1.0, 1.02, 0.98, 1.01, 10.1])), "2024-04-02")[1]
    assert reasons(d)["B5"] == "outlier"


def test_two_for_one_and_three_for_two_split_errors_are_outliers():
    for bad in (2.0, 0.5, 1.5, 0.667):
        d = run(build(five([1.0, 1.02, 0.98, 1.01, bad])), "2024-04-02")[1]
        assert reasons(d)["B5"] == "outlier", bad


def test_minority_currency_or_basis_is_excluded_at_each_date():
    """Majority decided from what is live at the date, not from the target's whole history."""
    est = [E("S", "B1", 1.0, "2024-03-01", basis="P"), E("S", "B2", 1.02, "2024-03-01", basis="P"),
           E("S", f"B3", 1.01, "2024-05-01", basis="D"), E("S", "B4", 1.01, "2024-05-01", basis="D"),
           E("S", "B5", 1.01, "2024-05-02", basis="D")]
    data = build(est, act=[A("S", 1.0, "2024-07-25")])
    s, d = run(data, "2024-04-01")
    assert s["n_included"].item() == 2 and s["n_excluded_basis"].item() == 0
    s, d = run(data, "2024-05-10")
    assert reasons(d)["B1"] == "basis" and s["n_included"].item() == 3


def test_sign_flip_and_decimal_shift_are_outliers():
    assert reasons(run(build(five([1.0, 1.02, 0.98, 1.01, -1.0])), "2024-04-02")[1])["B5"] == "outlier"
    assert reasons(run(build(five([1.0, 1.02, 0.98, 1.01, 0.0101])), "2024-04-02")[1])["B5"] == "outlier"
    assert reasons(run(build(five([1.0, 1.02, 0.98, 1.01, 101.0])), "2024-04-02")[1])["B5"] == "outlier"


def test_bold_but_plausible_call_is_kept():
    s, d = run(build(five([1.0, 1.02, 0.98, 1.01, 1.30])), "2024-04-02")
    assert reasons(d)["B5"] == "" and s["n_included"].item() == 5


def test_identical_estimates_are_not_outliers():
    s, d = run(build(five([1.0] * 5)), "2024-04-02")
    assert s["n_included"].item() == 5 and s["smart_estimate"].item() == 1.0


def test_near_zero_eps_dispersion_is_not_an_outlier():
    s, d = run(build(five([0.02, 0.03, 0.01, 0.025, 0.06])), "2024-04-02")
    assert s["n_excluded_outlier"].item() == 0


def test_two_estimates_with_gross_error_caught_by_history():
    hist = [A("S", v, f"2024-{m:02d}-25", pe=f"2024-{m - 1:02d}-28" if m > 1 else "2023-12-31")
            for v, m in [(1.6, 2), (1.7, 3), (1.65, 4)]]
    est = [E("S", "B1", 1.65, "2024-05-01"), E("S", "B2", 165.0, "2024-05-01")]
    s, d = run(build(est, hist), "2024-05-02")
    assert reasons(d) == {"B1": "", "B2": "outlier"}
    assert s["smart_estimate"].item() == 1.65
