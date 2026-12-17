"""Repeatability: the same data gives the same results, whatever the row order or the number of workers."""
import dataclasses as dc

import numpy as np
import pandas as pd
import pytest

from smartestimates import SimConfig, SmartEstimateEngine, prepare, simulate
from smartestimates.schema import DataBundle


@pytest.fixture(scope="module")
def dirty_bundle():
    cfg = dc.replace(SimConfig(seed=8, n_industries=3, firms_per_industry=8, n_brokers=40, n_quarters=10).dirty(),
                     conflict_prob=0.02, duplicate_prob=0.02)
    return simulate(cfg).source().load()


def _shuffled(b: DataBundle, seed: int) -> DataBundle:
    def mix(df):
        return None if df is None else df.sample(frac=1.0, random_state=seed).reset_index(drop=True)
    return DataBundle(*(mix(getattr(b, f.name)) for f in dc.fields(DataBundle)))


def test_row_order_of_the_input_does_not_matter(dirty_bundle):
    """Databases return rows in no fixed order; conflicting same-time records must still resolve the same way."""
    a, b = prepare(dirty_bundle), prepare(_shuffled(dirty_bundle, 1))
    for table in ("estimates", "actuals", "levels", "consensus", "prices"):
        pd.testing.assert_frame_equal(getattr(a, table).drop(columns="row_id", errors="ignore"),
                                      getattr(b, table).drop(columns="row_id", errors="ignore"), check_exact=True)
    pd.testing.assert_frame_equal(a.quality, b.quality)
    dates = pd.date_range("2016-09-02", periods=6, freq="4W-FRI")
    ra, rb = SmartEstimateEngine(a).run(dates, detail=True), SmartEstimateEngine(b).run(dates, detail=True)
    pd.testing.assert_frame_equal(ra.summary, rb.summary, check_exact=True)
    pd.testing.assert_frame_equal(ra.detail, rb.detail, check_exact=True)
    assert (a.quality.set_index("step")["rows"].get("conflicting_duplicate", 0)) > 0   # the tie-breaking was exercised


def test_parallel_runs_equal_the_serial_run(dirty_bundle):
    """Skills measured in 3 processes and dates spread over 3 processes give the serial result exactly."""
    data = prepare(dirty_bundle)
    serial = SmartEstimateEngine(data, workers=1)
    parallel = SmartEstimateEngine(data, workers=3)
    for comp in ("total", "industry", "firm"):
        pd.testing.assert_frame_equal(serial.skill_model.cumulative[comp], parallel.skill_model.cumulative[comp],
                                      check_exact=True)
    dates = pd.date_range("2016-06-03", periods=10, freq="3W-FRI")
    a = serial.run(dates, detail=True)
    seen = []
    b = parallel.run(dates, detail=True, progress=lambda done, total: seen.append((done, total)))
    pd.testing.assert_frame_equal(a.summary, b.summary, check_exact=True)
    pd.testing.assert_frame_equal(a.detail, b.detail, check_exact=True)
    assert seen[-1] == (10, 10) and len(seen) > 1


def test_split_keeps_order_and_covers_everything():
    from smartestimates.parallel import split

    parts = split(list(range(10)), 4)
    assert [len(p) for p in parts] == [3, 3, 2, 2] and sum(parts, []) == list(range(10))
    assert split([1, 2], 5) == [[1], [2]]


def test_spawned_workers_give_the_same_result(dirty_bundle, monkeypatch):
    """macOS and Windows spawn workers (each gets a pickled copy of the engine) instead of forking."""
    monkeypatch.setenv("SMARTESTIMATES_START_METHOD", "spawn")
    data = prepare(dirty_bundle)
    engine = SmartEstimateEngine(data)
    dates = pd.date_range("2016-09-02", periods=4, freq="4W-FRI")
    pd.testing.assert_frame_equal(engine.run(dates).summary, engine.run(dates, workers=2).summary, check_exact=True)


def test_workers_are_not_forked_while_other_threads_run(monkeypatch):
    """Forking a multi-threaded process can deadlock a child; such processes start workers fresh."""
    import sys
    import threading

    from smartestimates import parallel

    monkeypatch.delenv("SMARTESTIMATES_START_METHOD", raising=False)
    stop = threading.Event()
    t = threading.Thread(target=stop.wait)
    t.start()
    try:
        assert parallel._start_method() == ("forkserver" if sys.platform.startswith("linux") else "spawn")
    finally:
        stop.set()
        t.join()
    if sys.platform.startswith("linux") and threading.active_count() == 1:
        assert parallel._start_method() == "fork"


def test_concurrent_parallel_maps_keep_their_own_work():
    """Two threads running map_chunks at once each get their own results (no shared global state)."""
    import operator
    import threading

    from smartestimates.parallel import map_chunks

    out = {}

    def job(tag):
        out[tag] = map_chunks(operator.add, [tag], list(range(8)), workers=2)

    threads = [threading.Thread(target=job, args=(tag,)) for tag in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=300)
    assert not any(t.is_alive() for t in threads)
    for tag in ("A", "B"):
        assert all(r[0] == tag for r in out[tag]) and sum((r[1:] for r in out[tag]), []) == list(range(8))
