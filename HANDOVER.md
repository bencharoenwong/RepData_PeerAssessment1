# Handover: SmartEstimates with Industry/Company Decomposition

Status as of 2026-12-07. Branch: `claude/refinitiv-smartestimates-docs-019sC59STMf37gpKNx92h8TP`.

**Read this file first.** The other docs in the repo overstate how finished the work is. This file corrects them.

## Goal

The goal is to produce our own EPS estimates from I/B/E/S analyst forecasts, using a variant of Refinitiv SmartEstimates. Each forecast is split into two parts:

- an **industry component** (the sector-level call)
- a **company component** (the stock-specific deviation from the sector)

Each analyst is weighted separately on each part, according to their past accuracy on that part. The idea is that some analysts are good at macro calls and others are good stock pickers.

The user wants a plug-and-play setup: map the I/B/E/S columns, then run.

## Where things are

| Path | What it is |
|---|---|
| `smartestimates/core.py` | `SmartEstimateBuilder`. Main entry point is `construct_smartestimates_sequential()`. `construct_smartestimate()` handles one company-period, for legacy tests. |
| `smartestimates/decomposition.py` | `ForecastDecomposer`, which adds the industry/company columns to raw data. |
| `smartestimates/data_loader.py` | `IBESDataLoader` (load and preprocess) and `RealDataSmartEstimateEngine`, which takes `auto_decompose=True` and is the real-data entry point. |
| `smartestimates/simulation.py`, `ibes_simulator.py` | Synthetic data generators. The second one emits I/B/E/S column names. |
| `smartestimates/evaluation.py` | RMSE, MAE, bias, IC and the Diebold-Mariano test. |
| `test_*.py` (root) | Six test files. |
| `smartestimates_simulation*.py`, `smartestimates_real_data.py` (root) | Legacy pre-package code. Nothing in the package imports it. Safe to delete once confirmed. |

Intended workflow (see `QUICKREF_WHEN_YOU_GET_DATA.md`):

```python
from smartestimates import IBESDataLoader, RealDataSmartEstimateEngine
loader = IBESDataLoader()
raw = loader.load_ibes_detail_file(path, ticker_col=..., analyst_col=..., forecast_date_col=...,
                                   fiscal_period_col=..., estimate_col=..., actual_col=..., industry_col=...)
clean = loader.preprocess_ibes_data(raw, min_analysts=5)
results = RealDataSmartEstimateEngine().compute_smartestimates(clean)
```

## How to run the tests

In this container, `python` is 3.11 and has no packages installed. `pip` installs into Python 3.13. Use that interpreter:

```bash
pip install numpy pandas scipy matplotlib pytest
python3.13 -m pytest -q test_*.py      # about 2 minutes
```

## Current test status: 68 passed, 7 failed

Earlier messages said "40/40 passing". That count covered only `test_data_simulation.py`, `test_optimization.py` and `test_integration.py`. The other three files have failures:

| Test | Cause |
|---|---|
| `test_full_pipeline.py::test_end_to_end_ibes_workflow` | The test expects decomposition columns on the caller's `clean_data`. The engine adds them to an internal copy instead. Either the test or the API should change. |
| `test_full_pipeline.py::test_plug_and_play_with_minimal_code`, `::test_decomposition_preserves_forecast_values` | The test calls `create_realistic_ibes_sample(n_companies=...)`, which the real function signature does not accept. This is a test bug. |
| `test_smartestimates.py::test_stock_split_not_adjusted` (SmartEstimate 2.47, expected < 2.0) and `::test_extreme_negative_outlier` (got -159) | **Real robustness gap.** Winsorizing at the 5%/95% quantiles does nothing with only a few analysts, so a single 10x outlier passes straight through. Needs a median/MAD-based filter. |
| `test_smartestimates.py::test_missing_forecast_values` | NaN forecasts propagate into the weighted sum. |
| `test_smartestimates.py::test_real_data_pipeline` | Preprocessing drops every row at the horizon filter. Check the date handling in that test's data and in `preprocess_ibes_data`. |

## Open methodology issues

These matter more than the failing tests. Items 1 and 2 mean the core idea does not yet work on real data, even when the code runs.

1. **Industry weighting does nothing.** `core.py:263` gives every analyst the same `industry_component` (the industry mean). So the weighted sum at `core.py:303` always equals that mean, whatever the weights are. Only the company-deviation weights affect the output.
2. **Auto-decomposition gives analysts no individual industry view.** `decomposition.py` defines each analyst's industry component as the mean across *all* analysts' forecasts. That value is identical for every analyst, so industry accuracy cannot separate them. A real fix needs an analyst-specific industry call, for example the analyst's own average forecast across the industry stocks they cover in that period, compared with the realized industry mean.
3. **Recency decay assumes weekly periods.** `core.py` computes `days_ago = (current_period - period) * 7`. I/B/E/S periods built in preprocessing are fiscal periods (quarterly or annual), so the decay is about 13x too fast for quarterly data.
4. **Look-ahead risk.** `realization_date` is FPEDATS, the fiscal period *end*. Actuals are announced weeks later. Updating accuracy with the previous period's actuals can use numbers nobody had when the forecast was made. Use the actual's announcement date (ANNDATS_ACT) to decide when an actual becomes usable.
5. **Periods are not aligned across companies.** `period = groupby('realization_date').ngroup()` mixes fiscal year ends. Consider calendar quarters.
6. **Slow warm-up.** Company accuracy is keyed per (analyst, company) and needs `min_history=10` observations. With quarterly data that is about 2.5 years per pair before weighting starts.
7. **Default `industry_col='GVKEY'` is wrong.** GVKEY is Compustat's company identifier, not an industry code. Map it to SIC, GICS or similar.
8. **Scale.** `update_accuracy_history` uses `iterrows()`, which will be slow on millions of rows. Vectorize it.

## Claims in the docs that are not verified

- "10–15% RMSE improvement" and the runtime table (100K rows in about 30 s, and so on) are illustrative. They were never measured. Given items 1 and 2 above, any measured gain on real data currently comes from company-deviation weighting alone.
- "Production-ready" and "plug-and-play" are premature until the issues above are fixed.

## Repo hygiene

- About 16 overlapping Markdown docs, including near-duplicates such as `QUICKSTART.md`/`QUICK_START.md` and `PLUG_AND_PLAY_GUIDE.md`/`PLUG_AND_PLAY_READY.md`. They should be merged into a README plus this handover.
- Large generated CSVs are committed (`analyst_forecasts.csv` is about 23 MB).
- The project shares a repo with unrelated R coursework (`PA1_template.Rmd`, `activity.zip`). `CLEANUP_REVIEW.md` proposes a separate repo.

## Suggested next steps, in order

1. Fix items 1 and 2: give each analyst their own industry forecast, and weight on it.
2. Fix items 3 and 4: period-aware recency, and point-in-time availability of actuals.
3. Add a robust outlier filter (median/MAD) and NaN handling, then get the 7 failing tests green.
4. Fix the `industry_col` default, vectorize accuracy updates, and benchmark on a realistically sized synthetic set.
5. Measure the gain on `ibes_simulator` data with known skills, so it is clear whether the decomposition adds value beyond standard SmartEstimates.
6. Consolidate the docs and delete the legacy root scripts.
