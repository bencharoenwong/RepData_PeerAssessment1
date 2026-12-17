# Handover: SmartEstimates, industry vs firm-specific skill, and earnings-expectation signals

Status as of 2026-12-17. Branch: `claude/refinitiv-smartestimates-docs-019sC59STMf37gpKNx92h8TP`, pull request [#1](https://github.com/bencharoenwong/RepData_PeerAssessment1/pull/1) into `master`.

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
- **Repeatable runs.** `pull` reads the database once and saves the raw query results: the SQL, bind values, column types and file hashes go in `snapshot.json`. `run` works from that snapshot and writes `manifest.json`: code version and commit, configuration, a fingerprint of every input and output table, and timings. The same snapshot gives the same output, row for row, whatever order the database returned rows in and however many workers run.
- **Scales across processes.** With `"workers"`, skill records and as-of dates run in parallel processes and give exactly the serial result. A `universe` restricts a run to some securities, for a quick trial or to split a global run by region. Database queries run several at once.
- **Tests.** 127 tests: 126 pass and one is skipped (Parquet output, which needs pyarrow), on pandas 3.0.5 and on pandas 2.2.3. The point-in-time test, the adversarial regressions and the repeatability tests are the important ones; see the audit guide below.
- **Reviews.** Two independent reviews were run this session, and every confirmed finding was fixed with a regression test:
  - a code review: 8 main findings plus smaller ones;
  - an adversarial "break-it" review: 15 confirmed findings. Fourteen were fixed; the fifteenth is a documented trade-off.

  See the audit trail below.
- **Evidence is simulated only.** No real data has been run. The simulator has known broker skills, injected data errors, a consensus history, and prices that react to surprises against the consensus. It shows that the machinery finds effects that exist and stays quiet where there are none. It is not evidence about real markets.

## First session on real data, step by step

```bash
pip install -e ".[dev,snowflake]"      # in this container use python3.13 (python is 3.11 without packages)
export SNOWFLAKE_ACCOUNT=... SNOWFLAKE_USER=... SNOWFLAKE_ROLE=... SNOWFLAKE_WAREHOUSE=... SNOWFLAKE_DATABASE=...
# plus SNOWFLAKE_PASSWORD, SNOWFLAKE_AUTHENTICATOR or SNOWFLAKE_PRIVATE_KEY_FILE
```

0. **Connect, read-only.** Either way, every statement is checked to be a single read (`snowflake_api.assert_read_only`); use a read-only role as well.
   - Python connector: `SNOWFLAKE_*` environment variables, as above.
   - SQL API: `"connection": "sql_api"` plus `account`, `warehouse`, `database` and `role` in the run file's source, and a programmatic access token. In a cloud session the token is a credential saved for the account host, which the session's proxy adds to each request; elsewhere it is `SNOWFLAKE_TOKEN`.
   - See `docs/data_schema.md` section 5 and `examples/snowflake_sql_api_trial.json`.
1. **Discover.** Run `python -m smartestimates discover <run file> --probes --samples --counts`, then read `discover_out/discovery.md`.
   - It says which path the database supports: detail, consensus or benchmark.
   - It lists every missing table or column.
   - It answers the open questions. Work through the checklist in `docs/data_schema.md` section 4; `ISOPEN` semantics, `RESTRTYPE` values and units come first.
2. **Pick a run file.** Copy one of these and set dates and the load window (2–3 years before the first as-of date):
   - `examples/snowflake_consensus.json`: no broker detail needed;
   - `examples/snowflake_detail.json`.
   - If `discover` wrote `discover_out/queries.json`, keep the `queries` line. Fix any column-name differences in `source.mapping` (`docs/data_schema.md` section 5).
   - For a first trial, add `"universe": [...]` (a few hundred ESTPERMIDs) to the source, so a mistake costs minutes.
   - Set `"workers"` to the number of cores.
2b. **Pull once.** Run `python -m smartestimates pull <file> --out snap_YYYYMMDD/`, then `python -m smartestimates run snap_YYYYMMDD/run.json`.
   - Every later run reads the snapshot, not the live database, so results can be repeated and compared.
   - Keep the snapshot folder with the results it produced. `manifest.json` names it and its file hashes.
3. **Reconcile one date before trusting anything.**
   - Compare `consensus_mean` with `TRESUMPER.DEFMEANEST` (`compare.reconcile`, `reference_as_of`). Most targets should agree within 0.5%; differences mean visibility, stop or unit issues.
   - Compare `detail.csv` inclusion with `TRESMARTDETPER` notes (`compare.compare_detail`).
4. **Run the signals.** `python -m smartestimates run <file>` with `"signals": true` writes:
   - `signals.csv`;
   - `signal_report_events.csv`: one row per target, the last date 1–30 days before its report, ICs by report season, t-stats clustered by security and season. **Read this first.**
   - `signal_regressions.csv`: what each signal adds to the others (pooled rank regressions, same clustering);
   - `signal_report_returns.csv`: non-overlapping 5/21/63-day returns, raw and industry-neutral (needs prices).

   A single production date works too: the run builds a 400-day look-back grid for the signals' history and reports only that date.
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
| significance is not overstated | `evaluate.dm_test`: one observation per target, clustered by security and report quarter. Research: event samples by season, thinned dates, pooled rank tests clustered by security and season. | `tests/test_adversarial_regressions.py::test_dm_test_size_with_persistent_firm_effects` and `::test_research_t_stats_hold_size_with_persistent_firm_effects`: rejection < 12% at nominal 5% where earlier versions rejected 45–75% |
| every review counterexample stays fixed | `tests/test_adversarial_regressions.py`: one test per confirmed finding | reverting the skill or basis fix makes its test fail (checked) |
| exclusion rules match their descriptions | `snapshot.py` | `tests/test_snapshot.py`: one test per rule, including the review's counterexamples |
| decomposition identities | `combine.py`, `skill.py` | equal skills ⇒ decomposed = recency-weighted; `ps = ps_clean + ps_industry + ps_firm` |
| every dropped row is counted | `prepare.py` → `quality.csv` | `tests/test_prepare.py` |
| the study is reproducible | `e2e.py`, seeds 1–5 | `python3.13 -m smartestimates e2e --seeds 5 --workers 4` (about 12 minutes on 4 cores) |
| row order of the input does not matter | `schema.conform`: one total order (version timestamps, then every column) | `tests/test_repeatability.py::test_row_order_of_the_input_does_not_matter`: shuffled dirty data gives identical prepared tables, quality log and engine output. Sorting by the timestamps alone makes it fail (checked). |
| workers give the serial result | `parallel.py`; skills sorted after scoring | `tests/test_repeatability.py`: 3 workers, fork and spawn, `check_exact=True`; the scale test re-checks it on 1.3M rows |
| a snapshot run equals a database run | `pipeline.pull_spec` / `read_typed`; hashes checked on load | `tests/test_pipeline.py::test_pull_then_run_equals_a_run_straight_from_the_database` (SQLite stands in for Snowflake); an edited snapshot file is refused |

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

**Review 2 (adversarial, on the signal code and the fixes above).** Each item has a test in `tests/test_adversarial_regressions.py`:

1. **One-day look-ahead in skill.** A record used on its close day could contain an actual announced that day. Actuals now enter a record only if they were usable (announce + 1 day) by its close.
2. **Significance under persistent firm traits.** Quarter-only clustering ignored them: 31–75% rejections under the null. The DM test and every research t-stat are now clustered two ways, by security and by quarter or season (pooled rank regressions). Per-season Newey-West is kept for reference only.
3. **Consensus validity was inferred from the whole table** (narrow look-ahead). Mappings now set it: WRDS statsum gets valid_to = date + 45 days, and TRESUMPER its expiry date.
4. **A single-date run gave empty lagged signals.** Runs with signals now build a 400-day look-back grid (`history_dates`); `build_signals` warns on a one-date panel.
5. **The consensus-only path never compared currencies.** An actual in another currency than the consensus is now blanked, and revisions across a currency change are left empty.
6. **Event returns missed weekend and after-close reactions**, and the weekly event sample dropped tradable targets. The exit is now one trading day after the first trading day on or after the report, and `event_sample(tradable=True)` takes the last date a trade was possible.
7. **`discover` did not check the run file's own queries** and missed tables without an alias. It now does both, and also accepts `DB.SCHEMA` names.
8. **Stale estimates could outvote fresh ones on basis.** The majority is now taken among estimates young enough for the smart estimate.
9. **A repeated index label multiplied rows.** `conform` now resets the index.
10. **Mixed UTC offsets across a DST change crashed parsing**, as did tz-aware as-of dates. Both are now converted to UTC.
11. **A run-file `_filter` replaced the base mapping's filter.** It now adds to it.
12. **Analyst mode counted analysts.** A broker now has one live estimate, and clusters count brokers.
13. **Numeric ids silently failed to match** (123.0 vs "123"). Ids are now canonical strings everywhere.
14. **Edge cases:** an empty engine output, zero or negative prices, and same-day corrections of an actual (the day's last print is now kept).
15. **Not changed:** the split-factor outlier rule still keeps 5:4 and 4:3 errors, and drops bold calls within 3% of 1.5x or 0.667x. A ±3% band is needed to catch real 3:2 errors, and smaller factors would drop plausible bold calls.

Two suspected items were not confirmed:

- **Reference units.** The reference (StarMine) queries do not multiply by `DEFSCALE`. That is harmless for EPS (scale 1), but check it for other measures.
- **Quoted lower-case column names** in Snowflake would pass `discover` but fail in SQL.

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

**Audit 3 (whole-flow audit: simplify, repeatable, scalable, parallel).** No look-ahead or statistics changes. The changes:

- **Simplified.**
  - One research battery, `research.signal_tests`, now serves both the CLI and the e2e study. They had drifted apart.
  - `fama_macbeth` was removed: its t-stats overstate significance (Review 2) and nothing needed it. The unused `clustered_mean_test` went too.
  - `consensus_panel` and `compare.reference_as_of` share one as-of lookup (`schema.asof_rows`). It builds only the (key, date) pairs inside each key's span, instead of a keys × dates cross join.
  - One flag parser (`schema.truthy`) replaces two that disagreed.
  - The command line is a thin layer over `pipeline.run_spec`, which notebooks can call directly.
- **Repeatable.**
  - `conform` sorts every table into one total order, so ties between conflicting same-time records no longer depend on the order the database returned rows in. Skill scores are sorted after scoring.
  - `pull` / snapshot sources and `manifest.json`, as above.
  - Files keep key columns as text. A code like "0100" used to become 100 in one file and stay "0100" in another, and then silently fail to match.
  - Flags accept "1.00" and -1.
  - A "no end" date written as 9999-12-31 crashed date parsing on pandas 3. It now reads as an empty end date, which is what it means.
- **Scalable.**
  - Ids are parsed once per distinct value, and every row shares one string object. Memory per estimate row fell from about 585 to about 140 bytes, and preparing 1.3M rows from 14 s to 8 s.
  - `period_bucket` uses integer arithmetic.
  - `universe` restricts runs; queries run in parallel.
- **Parallel.** Skill scoring runs in chunks of targets and the engine in blocks of dates, across processes. Numbers are in `docs/e2e_results.md` (scale test).
- **Independent review of this audit** (a separate agent, with reproducers). It confirmed 10 bugs in the new code; all are fixed, each with a test that fails when the bug is put back (checked):
  1. CSV snapshots changed floats in the last digit, because pandas' default float parser is inexact for about half of all values. A snapshot run then differed from a database run (about 5% of `consensus_mean` values). CSV now uses the round-trip parser. Text and decimals are converted with Python's float, so a decimal from the database and its text in a snapshot give the same double.
  2. `"strict_pit": true` next to `"mapping": "qa_v2"` was ignored. `mapping_spec` now applies `strict_pit` and `mapping_options` for every source, snapshots included.
  3. A snapshot loaded only its mode's default tables, not everything pulled. It now loads every table it holds, as the database run did.
  4. A list universe did not filter queries without the placeholder, and a string was split into characters. Lists are now also applied after loading, a SQL universe refuses queries without the placeholder, and a string is rejected.
  5. The total order picked the highest price among same-day duplicates and the largest industry code. Prices are now ordered by their full timestamp, so a later correction wins. Securities keep the order they were supplied in, so the last one wins.
  6. A date range with no as-of dates crashed after loading. It now fails at once, with a message.
  7. `{schema}` inside a universe subquery was not filled in.
  8. `reference_as_of` rejected a generator of dates.
  9. `run.json` held a path relative to the current folder. It now points at its own folder (`"."`, resolved by `load_run_file`).
  10. Duplicate column names from a query passed silently into a snapshot. Every query now refuses them with a clear message.

  Also handled from its list of suspected issues:
  - process pools now avoid forking a process with other threads (a deadlock risk next to database drivers), and concurrent pools keep separate state;
  - list universes over 16,000 ids are refused for Snowflake, which caps IN lists; use a SQL universe instead;
  - a time zone in `as_of` no longer empties the outputs;
  - row counts are re-checked after reading a snapshot, and the manifest records a hash of `snapshot.json`.
- **What may move the study's numbers slightly:**
  - the deterministic tie-break between conflicting duplicates (the dirty world);
  - 21-day return windows are now thinned to dates at least 21 days apart, the same rule the CLI uses.

## Results summary (simulated)

From `docs/e2e_results.md`: 6 simulated worlds × 5 seeds. t-stats are target-level, clustered by security and report quarter. The guide's Validation section has the full reading.

- **Accuracy.** Where industry and firm skills differ, the decomposed estimate cuts RMSE by **5.3%** vs the filtered mean (5/5 seeds, t 4.5); one-skill weighting cuts it by 3.5%.
  - The aligned world gains 9.1%, the dirty world 5.1% and the sparse world 2.4% (t 2.1).
  - The null world (equal skills) gains −0.3% (t 0.4): no false gain.
  - Measured skills capture about half of the true-skill gain (−11.0%).
  - The gain is largest within 30 days of the report (−7.5%).
- **Cleaning.** It costs up to 0.8% in clean worlds: the age and cluster rules drop some informative estimates; worth calibrating on real data. In the dirty world it saves about 75%.
- **Signals vs the next surprise** (event sample, t clustered by security and season):
  - `ps_skill`, what skill weighting adds, has IC **0.28 (t 8.8)** in the decomposed world and **0.02 (t 0.6)** in the null world.
  - In a joint regression with recency and the consensus signals, `ps_industry_skill` (t 3.4) and `ps_firm_skill` (t 8.2) each add information where skills differ, and neither does in the null world.
  - Consensus-only signals work without broker detail: `rev_4w` 0.23, `breadth` 0.16, `peer_sue` 0.37 (partly by the simulator's construction).
- **Returns.** The skill signals predict announcement-window returns (`ps_skill` IC 0.09, t 3.3). 21-day industry-neutral returns show nothing, as expected: the simulated market moves only at reports.
- **Caveat.** These numbers show that the machinery finds real effects and holds its size. They are not evidence about real markets.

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
