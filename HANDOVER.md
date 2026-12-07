# Handover: SmartEstimates with industry vs firm-specific skill

Status as of 2026-12-07. Branch: `claude/refinitiv-smartestimates-docs-019sC59STMf37gpKNx92h8TP`.

The full guide is `docs/smartestimates.md`: workflow, data, method, Snowflake, consistency with
the team's SQL, and configuration. Measured results are in `docs/e2e_results.md`. This file covers
what a new session needs to know beyond that.

## Where things stand

- **Package.** `smartestimates/` was rebuilt this session as a point-in-time pipeline: source -> mapping -> prepare -> engine (snapshot, skill, combine) -> evaluate / compare. Production (`engine.estimate(date)`) and backtest (`engine.run(dates)`) share one code path.
- **Old implementation removed.** The previous `core.py` design had three structural flaws:
  - the industry weighting was a no-op;
  - auto-decomposition gave every analyst the same industry view;
  - recency assumed weekly periods.

  It is gone, along with the legacy root scripts, the old tests, about 28 MB of generated CSVs and images, and 14 overlapping docs. All are in git history (commit `5cbebdf`).
- **Tests.** 59 tests in `tests/` pass on pandas 3.0.5 and pandas 2.2.3. They include a no-look-ahead test (full data vs data truncated to the as-of date must give identical output) and decomposition identities.
- **Evidence so far is simulated only** (`RESULTS_SUMMARY` below). No real data has been run.

## How to run

In this container, `python` is 3.11 without packages; use `python3.13`. In a normal environment:

```bash
pip install -e ".[dev]"
python -m pytest
python -m smartestimates e2e --seeds 5 --workers 4 --out docs/e2e_results.md   # ~15-20 min
```

## Reference material used

All in the team's Google Drive (owner vincent@chicago.global):

- **QA Direct schema PDFs:** IBES Estimates v2 v1.8.6, IBES v1.1.6, IBES PIT, TRBC.
- **SmartEstimate SQL:** `SF_IBES_V2_SMART_EST_DET.sql`, `_PRED_SUR_CALC.sql`, `_CLUST_Info.sql`, `_12_MTH_FWD.sql`.
- **Consensus, detail and actuals SQL:** `IBES _INTL_ Consensus_Calc_from_Detail.sql`, `IBES_US_DET_WithStopExcl_L123.sql`, `IBES_US_Actuals_with_Surprise.sql`, and the MSTRX mapping.

Public sources (LSEG/StarMine pages and research notes, WRDS I/B/E/S manuals) set the defaults:

- StarMine excludes estimates older than 120 days;
- I/B/E/S drops estimates from its consensus after 180 days without update or confirmation;
- the cluster rule (>= 1% revisions, same direction, within 4 days) comes from the QA schema docs;
- the predicted-surprise threshold is ±2%.

## Next steps, in order

1. **Connect to Snowflake** (`snowflake_source`, credentials via `SNOWFLAKE_*` environment variables). Run the five one-query checks listed in `docs/smartestimates.md`; RESTRTYPE values and TREACTRPT column names come first.
2. **Reconcile before trusting anything.** Compare `consensus_mean` with `TRESUMPER.DEFMEANEST` using `compare.reconcile` and `reference_as_of`. Differences there are universe, period or timing issues to fix first. Then compare `detail.csv` inclusion with `TRESMARTDETPER`.
3. **Run the real backtest** (weekly, several years), compared against:
   - `filtered_mean`, which isolates the gain from weighting;
   - `consensus_mean`, the vendor-style mean;
   - `est_accuracy`, the StarMine-like single-skill weighting;
   - LSEG's own `DEFSMARTEST`.

   Check the decomposition gain by horizon, and the predicted-surprise hit rate against base rates.
4. **Calibrate on real data:** the recency half-life, cluster threshold, and skill shrinkage. The study's sensitivity table shows which matter.
5. **Raise the five SQL issues** listed in `docs/smartestimates.md` with whoever owns them:
   - the stop filter in the consensus-from-detail query;
   - open-ended exclusions in the same query;
   - the undated split factor `ADJFCTR`;
   - the 12-month-forward zero-fill;
   - the predicted-surprise sign when the mean is negative.

## Results summary

RESULTS_SUMMARY
