# Handover: SmartEstimates, industry vs firm-specific skill, and earnings-expectation signals

Status as of 2026-12-07. Branch: `claude/refinitiv-smartestimates-docs-019sC59STMf37gpKNx92h8TP`.

**The goal is new trading signals from earnings expectations.** The package does three things:

- rebuilds a StarMine-style SmartEstimate from broker detail, with broker skill split into an industry-level part and a firm-specific part;
- builds the signals that vendor consensus history alone supports, when broker detail or StarMine tables are missing;
- tests any signal against later surprises and returns.

Everything is point-in-time. The full guide is `docs/smartestimates.md`. How vendor tables map in, and what to check
on first connection, is in `docs/data_schema.md`. Measured results are in `docs/e2e_results.md`.

---

## Where things stand

- **Package `smartestimates/`** (version 2.1.0). The pipeline is source → mapping → prepare → engine or consensus panel → signals → research. Production (`engine.estimate(date)`) and backtest (`engine.run(dates)`) share one code path.
- **Two data paths.**
  - **detail:** broker-level estimates; full engine and every signal.
  - **consensus:** vendor consensus history only, e.g. `TRESUMPER` or WRDS `statsum`; revisions, breadth, dispersion, surprise drift, industry spillovers.
- **The schema is adaptable without code changes.** Run files can rename any column, remap coded columns, filter rows, replace whole queries or load a subset of tables. `discover` writes a consensus query that uses only the columns that exist.
- **Tests.** 85 tests pass on pandas 3.0.5 and on pandas 2.2.3. The point-in-time test is the important one; see the audit guide below.
- **Reviews.** Two independent reviews were run this session:
  - a code review: 8 main findings plus smaller ones, all fixed with regression tests;
  - an adversarial "break-it" review: `ADVERSARIAL_SUMMARY`.

  See the audit trail below.
- **Evidence is simulated only.** No real data has been run. The simulator has known broker skills, injected data errors, a consensus history, and prices that react to surprises against the consensus. It shows that the machinery finds effects that exist and stays quiet where there are none. It is not evidence about real markets.

## First session on real data, step by step

```bash
pip install -e ".[dev,snowflake]"      # in this container use python3.13 (python is 3.11 without packages)
export SNOWFLAKE_ACCOUNT=... SNOWFLAKE_USER=... SNOWFLAKE_ROLE=... SNOWFLAKE_WAREHOUSE=... SNOWFLAKE_DATABASE=...
# plus SNOWFLAKE_PASSWORD, SNOWFLAKE_AUTHENTICATOR or SNOWFLAKE_PRIVATE_KEY_FILE
```

1. **Discover.** Run `python -m smartestimates discover --probes --samples --counts`, then read `discover_out/discovery.md`.
   - It says which path the database supports: detail, consensus or benchmark.
   - It lists every missing table or column.
   - It answers the open questions. Work through the checklist in `docs/data_schema.md` section 4; `ISOPEN` semantics, `RESTRTYPE` values and units come first.
2. **Pick a run file.** Copy one of these and set dates and the load window (2–3 years before the first as-of date):
   - `examples/snowflake_consensus.json`: no broker detail needed;
   - `examples/snowflake_detail.json`.
   - If `discover` wrote `discover_out/queries.json`, keep the `queries` line. Fix any column-name differences in `source.mapping` (`docs/data_schema.md` section 5).
3. **Reconcile one date before trusting anything.**
   - Compare `consensus_mean` with `TRESUMPER.DEFMEANEST` (`compare.reconcile`, `reference_as_of`). Most targets should agree within 0.5%; differences mean visibility, stop or unit issues.
   - Compare `detail.csv` inclusion with `TRESMARTDETPER` notes (`compare.compare_detail`).
4. **Run the signals.** `python -m smartestimates run <file>` with `"signals": true` writes:
   - `signals.csv`;
   - `signal_report_events.csv`: one row per target, the last date 1–30 days before its report, ICs by report season. **Read this first.**
   - `fama_macbeth.csv`: what each signal adds to the others;
   - `signal_report_returns.csv`: non-overlapping 5/21/63-day returns, raw and industry-neutral (needs prices).
5. **Prices.** The QA queries have no price table. Add a `prices` query keyed by the estimates' `security_id`, using split-adjusted closes (`docs/data_schema.md` section 6). Without prices, the surprise tests still run.
6. **Detail path questions.** Use these signals to answer whether skill weighting adds anything beyond recency (`ps_skill` next to `ps_recency`), and which part carries it (`ps_industry` vs `ps_firm`). Run the same accuracy backtest as the study: `evaluate.score` against `filtered_mean` and `consensus_mean`, by horizon. Compare with LSEG's `DEFSMARTEST` (`vendor_ps`).
7. **Calibrate** on real data: recency half-life, cluster threshold, skill shrinkage. The sensitivity table shows which matter.

**Discipline for signal research.**

- Many signals across many targets is a multiple-testing setup. Judge each signal by event-level ICs across report seasons, not weekly ICs, which repeat each target for months.
- Hold out the most recent years.
- Require the sign to hold across seasons (`ic_positive_share`).
- Check industry-neutral returns before believing a return effect: the industry signals are sector bets.

## Audit guide: how to check the claims

| claim | where it is enforced | how to check |
|---|---|---|
| no look-ahead (engine, detail rows, signals) | `tests/test_point_in_time.py`: dirty data with restrictions, exclusion windows, a basis switch and interval consensus. Full history vs data truncated to the date, future end dates blanked. | `python3.13 -m pytest tests/test_point_in_time.py`. Reintroducing the old stop logic makes it fail (checked). |
| significance is not overstated | `evaluate.dm_test`: one observation per target, clustered by report quarter. Research: event samples by season, thinned dates. | `tests/test_evaluate_and_e2e.py::test_dm_test_detects_a_real_improvement_and_keeps_its_size_under_the_null` (rejection < 10% at nominal 5% with persistent errors) |
| exclusion rules match their descriptions | `snapshot.py` | `tests/test_snapshot.py`: one test per rule, including the review's counterexamples |
| decomposition identities | `combine.py`, `skill.py` | equal skills ⇒ decomposed = recency-weighted; `ps = ps_clean + ps_industry + ps_firm` |
| every dropped row is counted | `prepare.py` → `quality.csv` | `tests/test_prepare.py` |
| the study is reproducible | `e2e.py`, seeds 1–5 | `python3.13 -m smartestimates e2e --seeds 5 --workers 4` (≈ 30–40 min on 4 cores) |

## Audit trail

**Review 1 (independent code review).** Findings and fixes, each with a regression test:

1. Revision clusters counted revisions, not brokers: one broker revising on three days excluded everyone else. Now distinct brokers.
2. Significance t-stats were about 2× too large: per-date averages are autocorrelated far beyond the Newey-West lags. Now a target-level test clustered by report quarter. The old test rejected about 36% under the null.
3. A restriction with an empty end date blocked less than one with a known later end. That was look-ahead, because production sees the end as empty. Now an empty end means in force; coverage stops (WRDS) still resume on a new estimate. `stops.is_restriction` tells the two apart.
4. The currency / basis majority used the whole history, i.e. future estimates. It is now decided at each as-of date (exclusion reason `basis`). A mismatched actual is blanked but still closes its period.
5. Same-day versions were picked by row order once times were cut to days. They are now ordered by full timestamps for estimates, actuals, consensus and the vendor reference tables.
6. Skill records closed when the last firm in a bucket closed, so production ≠ backtest. Now:
   - total records close per firm-period;
   - industry / firm records close per calendar bucket on a fixed date.
7. 2:1 and 3:2 split errors passed the outlier rule. They are now caught near split factors.
8. Industry tilts grouped by relative period, mixing calendar quarters. They now group by calendar bucket.
9. Smaller fixes:
   - YYYYMMDD integer dates;
   - float ids in `compare`;
   - duplicate rows in a supplied skills table;
   - a stale-estimate rule that depended on future actuals;
   - NULL `ISOPEN` (`ISOPEN` is now opt-in);
   - empty input to `twelve_month_forward`;
   - hit rates now tested against the beat rate, not 50%.
10. SQL fixes:
    - actuals selected by announcement date, first version per period;
    - `COALESCE` on the confirmation-join offsets;
    - one TRBC row per issuer;
    - a consensus query that loads rows valid in the window.

**Review 2 (adversarial).** `ADVERSARIAL_TRAIL`

**Still open (need the real database):** every item marked UNVERIFIED in `smartestimates/mappings.py`. `discover --probes` checks most of them:

- `ISOPEN` semantics;
- `RESTRTYPE` values;
- `TREACTRPT` and `TRESUMPER` statistic column names and `DEFSCALE` units;
- the TRBC join;
- `PRESURPRISEPCT` units;
- legacy `PERTYPE` 2.

Also open: industry is static (today's classification), and estimate withdrawals via `TREDETPER.EXPIREDATE` are not read.

**Five possible issues in the team's own SQL**, from reading the queries; confirm on data (`docs/smartestimates.md`, "Consistency with the team's existing SQL"):

- the stop filter in the consensus-from-detail query;
- open-ended exclusions in the same query;
- the undated split factor `ADJFCTR`;
- the 12-month-forward zero-fill;
- the predicted-surprise sign when the mean is negative.

## Results summary (simulated)

RESULTS_SUMMARY

## Reference material used

- **QA Direct schema PDFs** in the team's Google Drive: IBES Estimates v2 v1.8.6, IBES v1.1.6, IBES PIT, TRBC.
- **The team's SQL:**
  - SmartEstimate: `SF_IBES_V2_SMART_EST_DET.sql`, `_PRED_SUR_CALC.sql`, `_CLUST_Info.sql`, `_12_MTH_FWD.sql`;
  - consensus, detail and actuals: `IBES _INTL_ Consensus_Calc_from_Detail.sql`, `IBES_US_DET_WithStopExcl_L123.sql`, `IBES_US_Actuals_with_Surprise.sql`, and the MSTRX mapping.
- **Public sources** (LSEG/StarMine pages and research notes, WRDS I/B/E/S manuals) set the defaults:
  - StarMine excludes estimates older than 120 days;
  - I/B/E/S drops estimates from its consensus after 180 days without update or confirmation;
  - the cluster rule is revisions of at least 1%, same direction, within 4 days;
  - the predicted-surprise threshold is ±2%.
