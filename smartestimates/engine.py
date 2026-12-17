"""Production and backtest share one code path: ``estimate(as_of)`` for a single date,
``run(dates)`` for a grid. Both see only data available at each as-of date.

Dates are independent of each other, so ``run`` can spread them over worker processes
(``workers``); the result is identical to the serial run.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

import pandas as pd

from .combine import DETAIL_COLUMNS, SUMMARY_COLUMNS, combine
from .config import EngineConfig
from .parallel import map_chunks, resolve_workers
from .prepare import PreparedData
from .skill import SkillModel
from .schema import as_of_day
from .snapshot import apply_exclusions, candidates_at, revision_breadth

_SKILL_COLS = ["estimator_id", "rel_total", "rel_industry", "rel_firm"]


@dataclass
class EstimateResult:
    summary: pd.DataFrame
    detail: pd.DataFrame | None = None


class SmartEstimateEngine:
    """Build once per dataset (skill records are computed up front), then query any date.

    ``skills``: optional fixed skill table (estimator_id, rel_total, rel_industry, rel_firm),
    e.g. ground truth in a simulation. It replaces the measured, point-in-time skills.
    ``workers``: processes for measuring skills and for ``run`` (1 = serial, None/0 = all CPUs).
    """

    def __init__(self, data: PreparedData, config: EngineConfig | None = None, skills: pd.DataFrame | None = None,
                 workers: int | None = 1):
        self.data = data
        self.config = config or data.config
        self.workers = workers
        if skills is not None:
            missing = set(_SKILL_COLS) - set(skills.columns)
            if missing:
                raise ValueError(f"skills table is missing {sorted(missing)}")
            self.fixed_skills = skills[_SKILL_COLS].copy()
            self.skill_model = None
        else:
            self.fixed_skills = None
            self.skill_model = SkillModel.build(data, self.config, workers=workers)

    def skills_as_of(self, as_of, estimators=None) -> pd.DataFrame:
        if self.fixed_skills is not None:
            return self.fixed_skills
        return self.skill_model.as_of(as_of, estimators)

    def estimate(self, as_of, detail: bool = False) -> EstimateResult:
        tau = as_of_day(as_of)
        cand, events = candidates_at(self.data, tau, self.config)
        if cand.empty:
            empty = pd.DataFrame(columns=SUMMARY_COLUMNS + ["config_id"])
            return EstimateResult(empty, pd.DataFrame(columns=DETAIL_COLUMNS) if detail else None)
        scored = apply_exclusions(cand, events, self.data, self.config)
        skills = self.skills_as_of(tau, scored["estimator_id"].unique())
        summary, det = combine(scored, skills, self.config, breadth=revision_breadth(events))
        summary["config_id"] = self.config.config_id
        return EstimateResult(summary, det if detail else None)

    def run(self, dates: Iterable, detail: bool = False, progress: Callable[[int, int], None] | None = None,
            workers: int | None = None) -> EstimateResult:
        """``estimate`` for every date, concatenated in date order.

        ``workers`` (default: the engine's) spreads contiguous blocks of dates over processes.
        """
        dates = sorted({as_of_day(d) for d in dates})
        workers = resolve_workers(self.workers if workers is None else workers)
        if workers > 1 and len(dates) > 1:
            parts = map_chunks(_run_block, self, dates, workers, progress=progress, detail=detail)
        else:
            parts = [_run_block(self, dates, detail=detail, progress=progress)]
        summaries = [p.summary for p in parts if len(p.summary)]
        details = [p.detail for p in parts if p.detail is not None and len(p.detail)]
        summary = pd.concat(summaries, ignore_index=True) if summaries else pd.DataFrame(columns=SUMMARY_COLUMNS + ["config_id"])
        det = (pd.concat(details, ignore_index=True) if details else pd.DataFrame(columns=DETAIL_COLUMNS)) if detail else None
        return EstimateResult(summary, det)


def _run_block(engine: SmartEstimateEngine, dates, detail: bool = False,
               progress: Callable[[int, int], None] | None = None) -> EstimateResult:
    """One block of dates, in order (the unit of work of a parallel run)."""
    summaries, details = [], []
    for i, tau in enumerate(dates):
        res = engine.estimate(tau, detail=detail)
        if len(res.summary):
            summaries.append(res.summary)
        if detail and res.detail is not None and len(res.detail):
            details.append(res.detail)
        if progress:
            progress(i + 1, len(dates))
    summary = pd.concat(summaries, ignore_index=True) if summaries else pd.DataFrame(columns=SUMMARY_COLUMNS + ["config_id"])
    det = pd.concat(details, ignore_index=True) if details else None
    return EstimateResult(summary, det)
