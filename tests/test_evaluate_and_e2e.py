"""Evaluation statistics, small end-to-end runs, and the command line."""
import json

import numpy as np
import pandas as pd

from smartestimates.cli import main
from smartestimates.e2e import run_one
from smartestimates.evaluate import dm_test, newey_west_se, surprise_hits

SMALL = dict(n_industries=4, firms_per_industry=10, n_brokers=60, n_quarters=14)


def _scored_panel(rng, effect: float, n_quarters=16, firms=60, dates_per_target=12):
    """Targets re-scored on consecutive dates with persistent errors and shared quarter shocks,
    the structure that made per-date t-stats overstate significance."""
    q = np.repeat(np.arange(n_quarters), firms)
    tgt = np.arange(len(q))
    quarter_shock = rng.normal(0, 0.3, n_quarters)[q]
    target_effect = rng.normal(0, 0.5, len(q)) + quarter_shock
    rows = np.repeat(tgt, dates_per_target)
    diff = effect + target_effect[rows] + rng.normal(0, 0.05, len(rows))   # base loss - method loss
    keys = pd.DataFrame({"security_id": rows.astype(str), "period_type": "FQ", "period_end": pd.Timestamp("2024-06-30")})
    return np.zeros(len(rows)) + diff, np.zeros(len(rows)), keys, pd.Series(q[rows].astype(str))


def test_dm_test_detects_a_real_improvement_and_keeps_its_size_under_the_null():
    rng = np.random.default_rng(0)
    lb, lm, keys, cl = _scored_panel(rng, effect=0.5)
    _, t_real, p_real = dm_test(lb, lm, keys, cl)
    assert t_real > 3 and p_real < 0.01
    rejections = 0
    for _ in range(200):
        lb, lm, keys, cl = _scored_panel(rng, effect=0.0, n_quarters=12, firms=20, dates_per_target=6)
        rejections += dm_test(lb, lm, keys, cl)[2] < 0.05
    assert rejections / 200 < 0.10          # nominal 5%; per-date NW t-stats rejected ~36%
    assert newey_west_se(np.ones(10), 3) == 0.0


def test_surprise_hits_counts_direction_and_coverage():
    rows = pd.DataFrame({
        "security_id": list("ABCDEF"), "period_type": "FQ", "period_end": pd.Timestamp("2024-06-30"),
        "as_of": pd.Timestamp("2024-07-15"), "horizon_days": 10,
        "predicted_surprise_pct": [5.0, 3.0, -4.0, -2.5, 0.5, 6.0],
        "consensus_mean": 1.0, "actual_value": [1.1, 1.05, 0.9, 1.02, 1.0, 0.95], "low_coverage": False,
    })
    h = surprise_hits(rows).set_index("direction")
    assert h.loc["up", "n_signals"] == 3 and np.isclose(h.loc["up", "hit_rate"], 2 / 3)
    assert h.loc["down", "n_signals"] == 2 and np.isclose(h.loc["down", "hit_rate"], 1 / 2)
    assert np.isclose(h.loc["both", "coverage"], 5 / 6)
    # The bar is the base rate, not 50%: 3 of 6 targets beat, 2 missed.
    assert np.isclose(h.loc["up", "base_rate"], 3 / 6) and np.isclose(h.loc["down", "base_rate"], 2 / 6)
    assert np.isclose(h.loc["both", "base_rate"], (3 * 3 / 6 + 2 * 2 / 6) / 5)


def test_small_end_to_end_run_is_sane():
    res = run_one("decomposed", 11, sim_overrides=SMALL)
    rows = pd.DataFrame(res["rows"])
    pick = lambda skills, method: rows[(rows.skills == skills) & (rows.method == method) & (rows.horizon == "all")
                                       & (rows.baseline == "filtered_mean") & (rows.scale == "level")]["rmse_ratio"].item()
    assert pick("oracle", "est_decomposed") < 1.0          # true skills must help in a decomposed world
    assert pick("measured", "est_decomposed") < 1.02       # measured skills must not do real harm
    assert np.isfinite(rows["rmse"]).all()
    assert res["diag"]["ps_hit_rate"] > 0.5


def test_dirty_data_is_caught_end_to_end():
    res = run_one("dirty", 12, oracle=False, sim_overrides=SMALL)
    d = res["diag"]
    inj = d["injected"]
    assert d["dq_made_on_or_after_announcement"] == inj.get("post_announcement", 0)
    assert d["dq_duplicate"] >= 0.95 * inj.get("duplicate", 0)
    assert d["dq_non_finite_value"] >= inj.get("nan", 0)
    assert d["excluded_outlier"] > 0
    rows = pd.DataFrame(res["rows"])
    clean = rows[(rows.baseline == "consensus_mean") & (rows.method == "filtered_mean") & (rows.horizon == "all")]
    assert (clean["rmse_ratio"] < 0.9).all()               # cleaning beats the raw vendor-style mean


def test_cli_simulate_then_run_from_files(tmp_path):
    sim_dir, out_dir = tmp_path / "sim", tmp_path / "out"
    assert main(["simulate", "--scenario", "decomposed", "--seed", "2", "--out", str(sim_dir)]) == 0
    spec = {
        "source": {"type": "files", "mapping": "wrds",
                   "paths": {t: str(sim_dir / f"{t}.csv") for t in ("estimates", "actuals", "securities", "stops")}},
        "engine": {"combine": {"method": "decomposed"}},
        "dates": {"start": "2018-01-05", "end": "2018-02-02", "freq": "W-FRI"},
        "detail": True,
        "output_dir": str(out_dir),
    }
    cfg = tmp_path / "run.json"
    cfg.write_text(json.dumps(spec))
    assert main(["run", str(cfg)]) == 0
    summary = pd.read_csv(out_dir / "summary.csv")
    assert len(summary) > 100 and summary["smart_estimate"].notna().all()
    assert (out_dir / "detail.csv").exists() and (out_dir / "quality.csv").exists()
    assert json.loads((out_dir / "config.json").read_text())["config_id"] == summary["config_id"].iloc[0]
