"""Skill measurement and the engine: no look-ahead, decomposition identities, consistency."""
import dataclasses as dc

import numpy as np
import pandas as pd

from smartestimates import EngineConfig, SmartEstimateEngine, prepare
from smartestimates.schema import DataBundle
from smartestimates.skill import SkillModel, build_records, score_estimates


def truncate(bundle: DataBundle, as_of: pd.Timestamp) -> DataBundle:
    """Only what was knowable at ``as_of``."""
    e = bundle.estimates
    avail = pd.to_datetime(e["available_date"]).fillna(pd.to_datetime(e["estimate_date"]))
    avail = np.maximum(avail, pd.to_datetime(e["estimate_date"]))
    a = bundle.actuals
    return DataBundle(
        estimates=e[avail <= as_of].copy(),
        actuals=a[pd.to_datetime(a["announce_date"]) <= as_of].copy(),
        securities=bundle.securities,
        stops=bundle.stops[pd.to_datetime(bundle.stops["stop_start"]) <= as_of].copy() if bundle.stops is not None else None,
        prices=bundle.prices[pd.to_datetime(bundle.prices["date"]) <= as_of].copy() if bundle.prices is not None else None,
    )


def test_no_look_ahead_full_data_equals_truncated_data(small_sim):
    bundle = small_sim.source().load()
    as_of = pd.Timestamp(small_sim.config.start) + pd.DateOffset(months=20)
    full = SmartEstimateEngine(prepare(bundle)).estimate(as_of, detail=True)
    cut = SmartEstimateEngine(prepare(truncate(bundle, as_of))).estimate(as_of, detail=True)
    cols = ["security_id", "period_end", "consensus_mean", "filtered_mean", "est_accuracy", "est_decomposed",
            "n_included", "predicted_surprise_pct", "level_scale"]
    a = full.summary[cols].sort_values(["security_id", "period_end"]).reset_index(drop=True)
    b = cut.summary[cols].sort_values(["security_id", "period_end"]).reset_index(drop=True)
    assert len(a) > 20
    pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-10, atol=1e-12)


def test_skills_use_only_actuals_already_reported(small_sim):
    data = prepare(small_sim.source().load())
    model = SkillModel.build(data, data.config)
    first = data.actuals["announce_date"].min()
    before = model.as_of(first)                   # same day: lag of one day not yet passed
    assert np.allclose(before["rel_total"], 1.0) and np.allclose(before["evidence_total"], 0.0)
    later = model.as_of(data.actuals["announce_date"].max() + pd.Timedelta(days=2))
    assert (later["evidence_total"] > 0).all() and later["rel_total"].std() > 0


def test_decomposition_identity_per_record(small_sim):
    data = prepare(small_sim.source().load())
    scores = score_estimates(data, data.config)
    keys = ["estimator_id", "industry", "period_type", "period_bucket", "offset"]
    g = scores.groupby(keys)["err"]
    stats = pd.DataFrame({"n": g.size(), "mse": g.apply(lambda e: np.mean(e ** 2)), "mean": g.mean(), "var": g.var(ddof=0)})
    stats = stats[stats["n"] >= 2]
    assert len(stats) > 50
    assert np.allclose(stats["mse"], stats["mean"] ** 2 + stats["var"])   # total = common + firm-specific


def test_relative_skill_is_one_on_average_and_records_need_peers(small_sim):
    data = prepare(small_sim.source().load())
    rec = build_records(score_estimates(data, data.config), data.config)
    for comp in ("total", "industry", "firm"):
        assert len(rec[comp]) > 0 and np.isfinite(rec[comp]["x"]).all()
        assert (rec[comp]["x"] >= 0).all() and (rec[comp]["x"] <= data.config.skill.rel_cap).all()
    assert 0.8 < np.average(rec["total"]["x"], weights=rec["total"]["weight"]) < 1.2


def test_run_equals_estimate_per_date_and_is_deterministic(small_sim):
    data = prepare(small_sim.source().load())
    engine = SmartEstimateEngine(data)
    dates = pd.date_range(pd.Timestamp(small_sim.config.start) + pd.DateOffset(months=15), periods=3, freq="W-FRI")
    batch = engine.run(dates).summary
    single = pd.concat([engine.estimate(d).summary for d in dates], ignore_index=True)
    pd.testing.assert_frame_equal(batch, single)
    again = SmartEstimateEngine(prepare(small_sim.source().load())).run(dates).summary
    pd.testing.assert_frame_equal(batch, again)


def test_config_id_tracks_settings(small_sim):
    base = EngineConfig()
    other = dc.replace(base, combine=dc.replace(base.combine, recency_halflife_days=60))
    assert base.config_id != other.config_id
    assert EngineConfig.from_dict(base.to_dict()).config_id == base.config_id
    data = prepare(small_sim.source().load())
    s = SmartEstimateEngine(data).estimate(pd.Timestamp(small_sim.config.start) + pd.DateOffset(months=15)).summary
    assert set(s["config_id"]) == {base.config_id}


def test_config_validation():
    import pytest

    with pytest.raises(ValueError):
        EngineConfig.from_dict({"filters": {"age_basis": "whenever"}})
    with pytest.raises(ValueError):
        EngineConfig.from_dict({"filters": {"not_a_setting": 1}})
    with pytest.raises(ValueError):
        EngineConfig.from_dict({"skill": {"eval_offsets_days": [0]}})   # would use the actual itself
    cfg = EngineConfig.from_dict({"skill": {"eval_offsets_days": [1, 15]}})
    assert cfg.skill.eval_offsets_days == (1, 15)


def test_oracle_skills_beat_consensus_in_decomposed_world(small_sim):
    from smartestimates.evaluate import attach_actuals, score

    data = prepare(small_sim.source().load())
    dates = pd.date_range(pd.Timestamp(small_sim.config.start) + pd.DateOffset(months=15), small_sim.end, freq="W-FRI")
    ev = attach_actuals(SmartEstimateEngine(data, skills=small_sim.oracle_skills()).run(dates).summary, data)
    sc = score(ev, ["est_decomposed"], baseline="filtered_mean")
    assert sc.loc[sc["horizon"] == "all", "rmse_ratio"].item() < 1.0
