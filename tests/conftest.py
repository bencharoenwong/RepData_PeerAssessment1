import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from smartestimates import DataBundle, EngineConfig, SmartEstimateEngine, prepare  # noqa: E402

ACT_COLS = ["security_id", "period_type", "period_end", "actual_value", "announce_date"]


def E(sec, broker, value, date, pe="2024-06-30", ptype="FQ", **kw):
    """One canonical estimate row."""
    return dict(security_id=sec, broker_id=broker, period_type=ptype, period_end=pe, value=value,
                estimate_date=date, **kw)


def A(sec, value, announce, pe="2024-06-30", ptype="FQ"):
    """One canonical actual row."""
    return dict(security_id=sec, period_type=ptype, period_end=pe, actual_value=value, announce_date=announce)


def build(est, act=(), industries=None, stops=None, exclusions=None, prices=None, config=None):
    bundle = DataBundle(
        estimates=pd.DataFrame(est),
        actuals=pd.DataFrame(list(act), columns=ACT_COLS) if not act else pd.DataFrame(list(act)),
        securities=pd.DataFrame({"security_id": list(industries), "industry": list(industries.values())}) if industries else None,
        stops=pd.DataFrame(stops) if stops else None,
        exclusions=pd.DataFrame(exclusions) if exclusions else None,
        prices=pd.DataFrame(prices) if prices else None,
    )
    return prepare(bundle, config or EngineConfig())


def run(data, as_of, detail=True, config=None):
    res = SmartEstimateEngine(data, config or data.config).estimate(as_of, detail=detail)
    return res.summary, res.detail


@pytest.fixture(scope="session")
def small_sim():
    from smartestimates import SimConfig, simulate

    return simulate(SimConfig(seed=3, n_industries=3, firms_per_industry=8, n_brokers=40, n_quarters=10))
