import numpy as np
import pandas as pd
import pytest

from smartestimates import DataConfig, EngineConfig, SchemaError
from conftest import A, E, build


def q(data, step, table="estimates"):
    s = data.quality.set_index(["table", "step"])["rows"]
    return int(s.get((table, step), 0))


def test_missing_and_non_finite_values_are_dropped_and_counted():
    data = build([
        E("S", "B1", 1.0, "2024-04-01"),
        E("S", "B2", np.nan, "2024-04-01"),
        E("S", "B3", np.inf, "2024-04-01"),
        E(None, "B4", 1.0, "2024-04-01"),
        E("S", "B5", 1.0, None),
    ])
    assert list(data.estimates["estimator_id"]) == ["B1"]
    assert q(data, "non_finite_value") == 2
    assert q(data, "missing_key") == 2


def test_exact_duplicates_and_conflicts():
    data = build([
        E("S", "B1", 1.0, "2024-04-01"),
        E("S", "B1", 1.0, "2024-04-01"),          # exact duplicate
        E("S", "B2", 1.0, "2024-04-01"),
        E("S", "B2", 1.2, "2024-04-01"),          # same dates, different number: last supplied wins
        E("S", "B3", 1.0, "2024-04-01", available_date="2024-04-03"),
        E("S", "B3", 1.1, "2024-04-02", available_date="2024-04-03"),  # same day visible, later estimate
    ])
    est = data.estimates.set_index("estimator_id")
    assert q(data, "duplicate") == 1
    assert q(data, "conflicting_duplicate") == 1
    assert est.loc["B2", "value"] == 1.2
    b3 = data.estimates[data.estimates.estimator_id == "B3"]
    assert len(b3) == 2 and b3.iloc[-1]["value"] == 1.1  # later estimate_date ordered last


def test_estimates_on_or_after_the_actual_are_not_forecasts():
    data = build(
        [E("S", "B1", 1.0, "2024-07-20"), E("S", "B2", 1.0, "2024-07-25"), E("S", "B3", 1.0, "2024-07-26")],
        [A("S", 1.1, "2024-07-25")],
    )
    assert sorted(data.estimates["estimator_id"]) == ["B1"]
    assert q(data, "made_on_or_after_announcement") == 2


def test_missing_announce_date_is_imputed_late_not_early():
    data = build([E("S", "B1", 1.0, "2024-04-01")], [A("S", 1.1, None)])
    a = data.actuals.iloc[0]
    assert a["announce_date"] == pd.Timestamp("2024-06-30") + pd.Timedelta(days=90)
    assert bool(a["announce_imputed"])


def test_restated_actual_keeps_first_announcement():
    data = build([E("S", "B1", 1.0, "2024-04-01")],
                 [A("S", 1.1, "2024-07-25"), A("S", 1.3, "2024-09-10")])
    assert len(data.actuals) == 1 and data.actuals.iloc[0]["actual_value"] == 1.1


def test_available_date_never_before_estimate_date():
    data = build([E("S", "B1", 1.0, "2024-04-05", available_date="2024-04-01")])
    assert data.estimates.iloc[0]["available_date"] == pd.Timestamp("2024-04-05")


def test_analyst_level_estimators():
    cfg = EngineConfig(data=DataConfig(estimator_level="analyst"))
    data = build([E("S", "B1", 1.0, "2024-04-01", analyst_id="A1"),
                  E("S", "B1", 1.1, "2024-04-02", analyst_id="A2")], config=cfg)
    assert sorted(data.estimates["estimator_id"]) == ["B1|A1", "B1|A2"]


def test_minority_currency_is_excluded_at_the_as_of_date_not_in_prepare():
    from conftest import run

    data = build([E("S", "B1", 1.0, "2024-04-01", currency="USD"),
                  E("S", "B2", 1.0, "2024-04-01", currency="USD"),
                  E("S", "B3", 150.0, "2024-04-01", currency="JPY")])
    assert len(data.estimates) == 3
    s, d = run(data, "2024-04-02")
    assert dict(zip(d["estimator_id"], d["reason"]))["B3"] == "basis"
    assert s["consensus_mean"].item() == 1.0 and s["n_excluded_basis"].item() == 1


def test_actual_in_another_currency_still_closes_the_period():
    from conftest import run

    est = [E("S", "B1", 1.0, "2024-04-01", currency="USD"), E("S", "B2", 1.0, "2024-04-01", currency="USD")]
    data = build(est, act=[dict(A("S", 150.0, "2024-07-25"), currency="JPY")])
    a = data.actuals.iloc[0]
    assert np.isnan(a["actual_value"]) and a["announce_date"] == pd.Timestamp("2024-07-25")
    assert q(data, "currency_differs_from_estimates_value_blanked", "actuals") == 1
    assert run(data, "2024-08-01")[0].empty          # reported: no longer an open target


def test_integer_yyyymmdd_dates_are_parsed_as_dates():
    data = build([E("S", "B1", 1.0, 20240401, pe=20240630), E("S", "B2", 1.0, 20240402, pe=20240630)])
    assert data.estimates["estimate_date"].min() == pd.Timestamp("2024-04-01")
    assert data.estimates["period_end"].iloc[0] == pd.Timestamp("2024-06-30")


def test_measure_filter():
    cfg = EngineConfig(data=DataConfig(measure="EPS"))
    data = build([E("S", "B1", 1.0, "2024-04-01", measure="EPS"),
                  E("S", "B2", 0.5, "2024-04-01", measure="DPS")], config=cfg)
    assert list(data.estimates["estimator_id"]) == ["B1"]


def test_missing_required_column_is_a_clear_error():
    with pytest.raises(SchemaError, match="value"):
        build([{"security_id": "S", "broker_id": "B", "period_type": "FQ", "period_end": "2024-06-30",
                "estimate_date": "2024-04-01"}])


def test_period_bucket_aligns_fiscal_calendars():
    data = build([E("S", "B1", 1.0, "2024-04-01", pe="2024-06-30"),
                  E("T", "B1", 1.0, "2024-04-01", pe="2024-07-31")])
    assert set(data.estimates["period_bucket"]) == {"2024Q2"}


def test_same_day_records_resolve_by_time_of_day_not_row_order():
    # A query can return rows in any order; the 15:00 revision must win over the 09:00 one.
    data = build([E("S", "B1", 1.2, "2024-04-01 15:00", available_date="2024-04-01 15:05"),
                  E("S", "B1", 1.0, "2024-04-01 09:00", available_date="2024-04-01 09:05")])
    from conftest import run
    assert run(data, "2024-04-02")[0]["consensus_mean"].item() == 1.2
