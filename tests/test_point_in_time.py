"""The strongest guard against look-ahead: everything computed at a date from the full history
must equal the same computation on only what was knowable at that date.

Truncation mimics production at the as-of date: records not yet available are removed, and
end dates still in the future (restriction ends, exclusion ends, consensus expiries) are
blanked, because production would see them as open.
"""
import dataclasses as dc

import numpy as np
import pandas as pd
import pytest

from smartestimates import SimConfig, SmartEstimateEngine, prepare, simulate
from smartestimates.research import add_forward_surprise
from smartestimates.schema import DataBundle
from smartestimates.signals import build_signals, consensus_panel


def _day(s):
    return pd.to_datetime(s).dt.normalize()


def truncate(b: DataBundle, as_of: pd.Timestamp) -> DataBundle:
    e = b.estimates
    seen = np.maximum(_day(e["available_date"]).fillna(_day(e["estimate_date"])), _day(e["estimate_date"]))
    a = b.actuals
    st = b.stops.loc[_day(b.stops["stop_start"]) <= as_of].copy()
    st.loc[_day(st["stop_end"]) > as_of, "stop_end"] = pd.NaT
    ex = b.exclusions.loc[_day(b.exclusions["exclude_start"]) <= as_of].copy()
    ex.loc[_day(ex["exclude_end"]) > as_of, "exclude_end"] = pd.NaT
    c = b.consensus.loc[_day(b.consensus["as_of"]) <= as_of].copy()
    c.loc[_day(c["valid_to"]) > as_of, "valid_to"] = pd.NaT
    return DataBundle(
        estimates=e.loc[seen <= as_of].copy(),
        actuals=a.loc[_day(a["announce_date"]) <= as_of].copy(),
        securities=b.securities, stops=st, exclusions=ex,
        prices=b.prices.loc[_day(b.prices["date"]) <= as_of].copy(),
        consensus=c,
    )


@pytest.fixture(scope="module")
def world():
    """A dirty simulated world with restrictions, exclusion windows and expiring consensus rows."""
    cfg = dc.replace(SimConfig(seed=5, n_industries=3, firms_per_industry=8, n_brokers=40, n_quarters=10).dirty(),
                     stop_prob=0.05)
    sim = simulate(cfg)
    b = sim.source().load()
    rng = np.random.default_rng(1)
    # Half the stops become restrictions on the whole security (as in QA v2 TREDETRESTR) with an
    # end date 20-90 days later, so estimates for other periods made during them are blocked.
    st = b.stops.copy()
    st["is_restriction"] = rng.random(len(st)) < 0.5
    st["stop_end"] = pd.to_datetime(st["stop_start"]) + pd.to_timedelta(rng.integers(20, 90, len(st)), unit="D")
    st.loc[~st["is_restriction"], "stop_end"] = pd.NaT
    st.loc[st["is_restriction"], ["period_type", "period_end"]] = np.nan
    # Vendor exclusion windows on 2% of estimate records.
    pick = b.estimates.sample(frac=0.02, random_state=2)
    ex = pick[["security_id", "broker_id", "period_type", "period_end", "estimate_date"]].copy()
    start = pd.to_datetime(pick["estimate_date"]) + pd.to_timedelta(rng.integers(1, 30, len(pick)), unit="D")
    ex["exclude_start"] = start
    ex["exclude_end"] = start + pd.to_timedelta(rng.integers(5, 90, len(pick)), unit="D")
    # Consensus as an interval table (like TRESUMPER): each row valid until the next one.
    c = b.consensus.sort_values("as_of").copy()
    c["valid_to"] = c.groupby(["security_id", "period_type", "period_end"])["as_of"].shift(-1)
    # Brokers on a few stocks move from primary to diluted EPS mid-sample: the majority basis
    # at a date must come from estimates live at that date.
    e = b.estimates.copy()
    switch = e["security_id"].isin(["T0000", "T0001", "T0002", "T0009"])
    e.loc[switch, "basis"] = np.where(pd.to_datetime(e.loc[switch, "estimate_date"]) < "2016-10-01", "P", "D")
    b = dc.replace(b, estimates=e, stops=st, exclusions=ex, consensus=c)
    return sim, b


AS_OF = ["2016-11-18", "2017-03-03"]


@pytest.mark.parametrize("as_of", AS_OF)
def test_engine_summary_and_detail_match_on_truncated_data(world, as_of):
    sim, b = world
    tau = pd.Timestamp(as_of)
    full = SmartEstimateEngine(prepare(b)).estimate(tau, detail=True)
    cut = SmartEstimateEngine(prepare(truncate(b, tau))).estimate(tau, detail=True)
    keys = ["security_id", "period_type", "period_end"]
    assert len(full.summary) > 20
    a = full.summary.sort_values(keys).reset_index(drop=True)
    c = cut.summary.sort_values(keys).reset_index(drop=True)
    pd.testing.assert_frame_equal(a, c, check_exact=False, rtol=1e-9, atol=1e-12, check_dtype=False)
    dk = keys + ["estimator_id"]
    pd.testing.assert_frame_equal(full.detail.sort_values(dk).reset_index(drop=True),
                                  cut.detail.sort_values(dk).reset_index(drop=True),
                                  check_exact=False, rtol=1e-9, atol=1e-12, check_dtype=False)
    reasons = set(full.detail["reason"])
    assert {"", "stopped", "vendor"} <= reasons, reasons      # the rules under test actually fired
    if as_of == AS_OF[0]:
        assert "basis" in reasons                             # mid basis switch: both bases live


def test_signals_match_on_truncated_data(world):
    sim, b = world
    tau = pd.Timestamp(AS_OF[-1])
    dates = pd.date_range(tau - pd.Timedelta(weeks=14), tau, freq="W-FRI")
    keys = ["as_of", "security_id", "period_type", "period_end"]

    def last_date(frame):
        return frame.loc[frame["as_of"] == frame["as_of"].max()].sort_values(keys).reset_index(drop=True)

    out = {}
    for name, bundle in (("full", b), ("cut", truncate(b, tau))):
        data = prepare(bundle)
        eng = build_signals(SmartEstimateEngine(data).run(dates).summary, data)
        cons = build_signals(consensus_panel(data, dates), data)
        out[name] = (last_date(eng), last_date(cons))
    for i in range(2):
        a, c = out["full"][i], out["cut"][i]
        assert len(a) > 20
        pd.testing.assert_frame_equal(a, c, check_exact=False, rtol=1e-9, atol=1e-12, check_dtype=False)
    assert out["full"][0]["rev_4w"].notna().sum() > 10 and out["full"][1]["sue"].notna().sum() > 3


def test_forward_targets_are_the_only_future_information(world):
    """fwd_surprise needs the future actual (it is the target), and nothing else does."""
    sim, b = world
    data = prepare(b)
    tau = pd.Timestamp(AS_OF[0])
    panel = add_forward_surprise(consensus_panel(data, [tau]), data)
    future = panel["announce_date"] > tau
    assert panel.loc[future, "fwd_surprise"].notna().any()
    assert panel.loc[~future, "fwd_surprise"].isna().all()
