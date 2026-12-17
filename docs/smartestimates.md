# SmartEstimates with an industry vs firm-specific skill decomposition, and trading signals

A point-in-time pipeline that turns I/B/E/S analyst EPS estimates into a consensus, a
skill-weighted "smart" estimate and a set of trading signals.

- **Skill split.** Brokers are weighted separately on their industry-level calls and their firm-specific calls, because some are better at one than the other.
- **Without broker detail.** If broker-level detail is not available, the consensus-only path builds the signals that vendor consensus history supports.
- **Testing a signal.** A research harness tests whether any signal predicts surprises and returns.

**Status:**

- Tested end to end on simulated data with known broker skills, realistic data problems and prices that react to earnings surprises (results below).
- Not yet run on real data. `python -m smartestimates discover` is the first step on the team's Snowflake ([data schema plan](data_schema.md)).
- Defaults follow LSEG/StarMine and I/B/E/S documentation where it exists; where it does not, the choice is stated as ours.

---

## Quick start

```bash
pip install -e ".[dev]"                 # or: pip install -r requirements.txt
python -m pytest                        # about three minutes
python -m smartestimates discover --probes        # what the Snowflake database holds (read-only)
python -m smartestimates simulate --out sim/      # synthetic data with WRDS column names
python -m smartestimates run run.json             # estimates and signals from files or Snowflake
python -m smartestimates pull run.json --out snap/    # save the database query results once...
python -m smartestimates run snap/run.json            # ...and run from that snapshot as often as needed
python -m smartestimates e2e --seeds 5            # the robustness study in docs/e2e_results.md
```

A run file (JSON or YAML):

```json
{
  "source": {"type": "files", "mapping": "wrds",
             "paths": {"estimates": "det_epsus.csv", "actuals": "act_epsus.csv",
                       "securities": "industry.csv", "stops": "stop_epsus.csv"}},
  "mode": "detail",
  "engine": {"combine": {"method": "decomposed"}},
  "dates": {"start": "2024-01-05", "end": "2026-12-04", "freq": "W-FRI"},
  "detail": true,
  "signals": true,
  "workers": 4,
  "output_dir": "smartestimates_out",
  "output_format": "csv"
}
```

For Snowflake use `"source": {"type": "snowflake", "start": "2021-01-01", "end": "2026-12-31", "table_schema": "DBO"}`
(see [Snowflake](#snowflake-qa-direct-ibes-v2)). For a single production date, use `"as_of": "2026-12-04"` instead of `"dates"`.
`workers` is the number of engine processes (default 1; `null` = every CPU); `output_format` is
`csv` (default), `csv.gz` or `parquet` (needs pyarrow).

The run writes to the output folder:

- `summary.csv`
- `detail.csv`
- `quality.csv`: every dropped row, with the reason
- `config.json`
- `manifest.json`: what the run read and how (see [Repeatable runs](#repeatable-runs))

`"mode": "consensus"` uses vendor consensus history instead of broker detail and writes
`consensus_panel.csv`. `"signals": true` adds:

- `signals.csv`;
- the research reports `signal_report_events.csv`, `signal_regressions.csv` and `signal_report_returns.csv` (the last needs prices).

Signals read their own history: 4- and 13-week revisions, and the last consensus before each
report. A run with signals therefore builds its panel over a look-back grid (400 days, weekly)
and writes only the requested dates. This also holds for a single production `as_of`.

`source.mapping` can override any column name (see [data schema plan](data_schema.md)).

From Python, `run_spec(spec)` runs a run file given as a dict and returns the tables and the
manifest (`result.tables["signals"]`, `result.write(folder)`). Or step by step:

```python
import pandas as pd
from smartestimates import FileSource, wrds, prepare, SmartEstimateEngine

data = prepare(FileSource({"estimates": "det_epsus.csv", "actuals": "act_epsus.csv",
                           "securities": "industry.csv"}, wrds()).load())
engine = SmartEstimateEngine(data)                     # measures skills once
today = engine.estimate("2026-12-04", detail=True)     # production: one date
history = engine.run(pd.date_range("2024-01-05", "2026-12-04", freq="W-FRI"))  # backtest

from smartestimates import build_signals, consensus_panel, add_forward_surprise, event_sample, signal_report
sig = build_signals(history.summary, data)        # or build_signals(consensus_panel(data, dates), data)
events = event_sample(add_forward_surprise(sig, data))
print(signal_report(events, ["ps", "ps_firm_skill", "rev_4w", "peer_sue"], targets=("fwd_surprise",), by="season"))
```

### Repeatable runs

A database changes every day: new estimates arrive, history is backfilled, actuals are
restated. A backtest read straight from it cannot be repeated exactly a week later. So the
database is read in one step and everything else runs from what it returned:

1. **`pull`** runs the run file's queries (several at once, each on its own connection; the
   source's `workers`, default 4) and saves one file per table to the snapshot folder. It also writes:
   - `snapshot.json`: the exact SQL and bind values, column types, row counts and a hash of each file;
   - `run.json`: the same run file with its source pointing at the snapshot. The path is `"."`: a snapshot path is read from the run file's folder, so the folder can be moved or archived and `run <folder>/run.json` still works from anywhere.
2. **`run`** reads the snapshot (`"source": {"type": "snapshot", "path": "snap"}`). It loads every table the snapshot holds, which is exactly what the database run loaded. It checks every
   file against its hash and row count first: a file edited after the pull is refused. It writes
   `manifest.json` next to the outputs, with:
   - the package version, git commit and whether the code had uncommitted changes; Python, pandas and numpy versions;
   - the run file and the full configuration (`config_id`);
   - the source: the snapshot (with a hash of `snapshot.json`), files with their hashes, or the hashes of the SQL that ran;
   - a fingerprint (content hash) and row count of every input table after preparation, and of every output table;
   - the quality log and the seconds each step took.

The same inputs, configuration and code give the same output, row for row:

- **Row order.** Rows are sorted by their content as they are loaded, so the order a database returns them in does not matter, ties included. Versions of a record are ordered by their full timestamps first: a price corrected later the same day wins. The exception is securities, which carry no date. When one has several industries, the last row supplied wins, so list a classification history in date order. The default query returns one row per security.
- **Workers.** A run with any number of workers equals the serial run exactly.
- **Tests.** `tests/test_repeatability.py` and `tests/test_pipeline.py` check both. They also check that a run from a snapshot equals a run straight from the database.

Snapshots are Parquet when pyarrow is installed, else gzipped CSV. The column types are kept
either way:

- codes keep their leading zeros, and a ticker "NA" stays a ticker;
- numbers come back as exactly the same doubles. Both CSV readers here use the round-trip float parser; pandas' default parser is one unit off in the last place for about half of all values;
- database decimals saved as text are converted with Python's float, as the decimals themselves are.

File sources keep key columns (ids, industry, currency) as text and parse numbers exactly for the same reasons.

**A subset of securities.** `"universe"` in the source limits a run to some securities. Uses:

- try a run on a few hundred names;
- split a global run by region;
- run several studies from one global snapshot.

It takes a list of ids, which works for every source. The ids are checked: letters, digits,
`_ . : -` only. A database filters them in each query's `{universe:X}` placeholder, and the
loaded tables are filtered again, which catches a query of your own without the placeholder.
For a database it can also take a subquery,
`{"universe": {"sql": "SELECT ESTPERMID FROM {schema}.MY_UNIVERSE"}}`. Every query then needs
the placeholder, or the run stops. Use the subquery for more than about 16,000 ids, Snowflake's
limit for a list.

### Scaling and parallelism

| step | runs in | scales with |
|---|---|---|
| database queries (`pull`, or `run` from a database) | threads, one connection each (`source.workers`) | the slowest query |
| load and prepare | one process | rows. Ids are parsed once per distinct value and their strings are shared, about 140 bytes per estimate row in memory |
| skill records | `workers` processes, in chunks of targets | targets × brokers |
| engine (`run(dates)`) | `workers` processes, in contiguous blocks of dates | dates × targets |
| signals and their tests | one process | panel rows; seconds |

On Linux, workers fork and share the prepared data without copying it. They do so only when
the process runs no other threads: forking next to a database driver's or a notebook kernel's
threads can hang a worker. Otherwise, and always on macOS and Windows, workers start fresh and
each gets a copy (`SMARTESTIMATES_START_METHOD` overrides the choice).
Measured times are in [Validation](#validation).

**For a global history too large for memory,** split it by region with `universe` and run the
parts separately. The trade-offs:

- Each part measures broker skill from its own securities only, so a broker who covers two regions gets two skill histories.
- Industry peer signals (`ind_rev_4w`, `peer_sue`) only use peers within the same part.
- The signal tests have to be pooled across the parts' outputs afterwards.

Splitting by date saves little memory, because each part still needs the years of history
before its first date to measure skills.

---

## How it works

```
source        files | snapshot (pull) | in-memory frames | any SQL connection (Snowflake); discover checks it first
  -> mapping  raw vendor columns -> canonical tables    (wrds, qa_v2, qa_legacy_us, canonical, run-file overrides)
  -> prepare  clean, dedupe, point-in-time guards, data-quality log
  -> engine   estimate(as_of) for one date, run(dates) for a backtest: the same code path
       snapshot  latest estimate per broker visible at as_of, plus why any is excluded
       skill     each broker's industry and firm skill as of that date
       combine   consensus, filtered mean, recency, accuracy and decomposed estimates; predicted surprise
     or consensus_panel   vendor consensus history as it stood at each date (no broker detail needed)
  -> signals  scale-free signals per (date, target)
  -> research forward surprises and returns; ICs, quantile spreads, pooled rank regressions (signal_tests)
  -> evaluate / compare   score against actuals; reconcile with the vendor's consensus and StarMine tables
```

| module | role |
|---|---|
| `config.py` | every parameter, grouped by stage; `config_id` hash stamped on every output row |
| `schema.py` | canonical tables and type coercion |
| `mappings.py` | WRDS, QA Direct I/B/E/S v2 and legacy mappings; Snowflake SQL templates |
| `sources.py` | `FrameSource`, `FileSource`, `SQLSource` (any DB-API connection), `snowflake_source` |
| `prepare.py` | cleaning and point-in-time preparation; `PreparedData.quality` |
| `snapshot.py` | which estimate counts at an as-of date: vendor, stopped, basis, age, cluster, outlier |
| `skill.py` | point-in-time skill records and their decayed, shrunk averages |
| `combine.py` | all combination methods and the output columns |
| `engine.py` | `SmartEstimateEngine.estimate` / `.run` |
| `evaluate.py` | scoring by horizon, target-level significance test, predicted-surprise hit rates vs base rates |
| `compare.py` | reconciliation with vendor tables; the team's 12-month-forward blend |
| `signals.py` | trading signals from the engine output or from consensus history (`consensus_panel`) |
| `research.py` | forward surprises and returns, event samples, rank IC, quantile spreads, pooled rank regressions; `signal_tests` runs the standard battery |
| `discover.py` | what a database holds vs what the SQL needs; probes; rewritten queries |
| `simulate.py` | synthetic I/B/E/S data with known skills, injectable data errors, consensus history and reacting prices |
| `pipeline.py` | `run_spec` (a run file end to end), `pull_spec` (snapshots), manifests, typed table files |
| `parallel.py` | process pools for the engine and skill records; same result as serial |
| `e2e.py`, `cli.py` | robustness study; command line |

**No look-ahead, by construction.** Every result at as-of date T uses only data
available at T:

- estimates by `available_date`
- actuals by announcement date
- skill records by fixed close dates that do not depend on which firms exist
- scales by trailing actuals already reported
- signals by the panel's own earlier rows; surprises are usable from the day after the report

`tests/test_point_in_time.py` checks this on data truncated to what was known at T:

- Truncation removes everything not yet available and blanks end dates still in the future, as production would see them.
- The data are dirty and include restrictions, exclusion windows, a basis switch and interval-style consensus.
- Engine summary, detail and signals must be identical to the full-data run.
- Reintroducing the old stop logic makes this test fail.

---

## Data

### Canonical tables

Field-by-field definitions, vendor mappings and the first-connection checklist are in the
[data schema plan](data_schema.md).

| table | columns (required in bold) |
|---|---|
| estimates | **security_id, broker_id, period_type** (FQ/FS/FY), **period_end, value, estimate_date**; available_date, analyst_id, currency, basis, measure, vendor_excluded |
| actuals | **security_id, period_type, period_end, actual_value**; announce_date, currency, basis, measure |
| securities | **security_id**; industry |
| stops | **security_id, broker_id, stop_start**; stop_end, period_type, period_end, is_restriction |
| exclusions | **security_id, broker_id, period_type, period_end, estimate_date, exclude_start**; exclude_end |
| prices | **security_id, date, price** (daily closes; return tests and optional price scaling) |
| consensus | **security_id, period_type, period_end, as_of, mean**; median, std, high, low, n_estimates, n_up, n_down, currency, valid_to |

Dates and visibility:

- **`estimate_date`** is when the number was made; recency weighting uses it.
- **`available_date`** is when the record could first be seen; point-in-time selection uses it.
- **Confirmations.** A broker confirming an unchanged estimate is a later record with the same `estimate_date` and a later `available_date`.
- **Broker vs analyst.** Skill is tracked per broker by default (`DataConfig.estimator_level`). I/B/E/S v2 detail and StarMine are broker-level, and I/B/E/S anonymised many analyst codes in 2018. With `analyst`, skill is per analyst, but each broker still has one live estimate (its latest), and revision clusters count brokers.
- **Dates and time zones.** Dates are UTC days: timestamps with UTC offsets (mixed offsets across a daylight-saving change included) are converted to UTC first, and naive ones are taken as UTC.

### Mappings

| mapping | source | notes |
|---|---|---|
| `wrds()` | WRDS `det_epsus`/`det_epsint`, `act_epsus`, `stop_*`, `exc_*` | FPI 1-5 = FY, 6-9 = FQ. ACTDATS bounds availability. REVDATS is not used: it is overwritten and can postdate the actual. Industry must come from a separate table (e.g. `tr_ibes.trbc`, or dated GICS via ICLINK -> CCM -> `comp.co_hgic`). `wrds_actuals_from_detail()` builds actuals from the detail file's ACTUAL/ANNDATS_ACT. |
| `qa_v2(strict_pit=False)` | QA Direct I/B/E/S v2 (`TREDETPER`, `TREDETCONFPER`, `TREACTRPT`, `TREDETRESTR`, TRBC, `TRESUMPER`) | `vendor_excluded` = IsExcluded (plus not IsOpen with `use_isopen=True`, once `discover --probes` shows ISOPEN is point-in-time). PERTYPE 3/4/5 = FQ/FY/FS. Confirmations are added as later records, as in the team's `SF_IBES_V2_SMART_EST_DET.sql`. `TREDETRESTR` rows are restrictions. |
| `qa_legacy_us()` | QA Direct legacy (`IBDESTL1`, `IBDACTL1`, `IBDSTPL1`, `IBDEXCL1`) | `CURRENCY_ = 'P'` marks parent-basis rows (not a currency); these are dropped. |
| `CANONICAL` | anything already in canonical names | |

### Snowflake (QA Direct I/B/E/S v2)

Install the connector:

```bash
pip install "snowflake-connector-python[pandas]"
```

Credentials come from environment variables only: `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, and either
`SNOWFLAKE_PASSWORD`, `SNOWFLAKE_AUTHENTICATOR` or `SNOWFLAKE_PRIVATE_KEY_FILE`, plus
`SNOWFLAKE_ROLE`, `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_DATABASE`.

```python
from smartestimates import snowflake_source, prepare, SmartEstimateEngine
src = snowflake_source(table_schema="DBO")                         # measure=9 (EPS) by default
data = prepare(src.load(start="2021-01-01", end="2026-12-31"))     # load 3+ years before the first as-of date
```

**Availability date.** By default it is the EffectiveDate (UTC), as the team's SQL uses. For backfilled
history, ActivationDate is the database load date and would hide old estimates. Use
`strict_pit=True` from the date your feed became truly point-in-time. The
`IBESPIT*` tables (weekly PointDate snapshots, PIT TRBC) are the alternative for older history.

**Check these first.** `python -m smartestimates discover --probes --samples` covers what the
schema docs could not settle. [Data schema plan](data_schema.md), section 4, lists each question and
what to change in the run file if the answer is unexpected. In brief:

- the `ISOPEN` meaning;
- `RESTRTYPE` values (the team's SQL filters `'FR'`);
- `TREACTRPT` / `TRESUMPER` column names;
- the TRBC join;
- `PRESURPRISEPCT` units;
- legacy `PERTYPE` 2.

---

## Method

### Which estimates count

| rule | default | basis |
|---|---|---|
| visible | latest record per broker with `available_date` <= as_of; the target is still unreported | point-in-time |
| vendor exclusion | IsExcluded (and not IsOpen if enabled), or inside an `exc` window | I/B/E/S |
| stop | **coverage stop** (WRDS, legacy): estimates made before the stop are excluded from the stop onward; a new estimate resumes coverage. **Restriction** (QA v2): every estimate of the broker is excluded while it is in force. An empty end date means still in force, so a backtest that knows the end date behaves exactly as production did. | I/B/E/S stop / restriction tables |
| basis | an estimate whose currency or basis (primary / diluted) differs from the majority at that date | ours. The majority is taken among the target's estimates young enough for the smart estimate (all live ones if none are), at each date, never from later estimates. |
| **vendor-style consensus** | estimates updated or confirmed within 180 days | I/B/E/S excludes estimates after 180 days without update or confirmation |
| **smart estimate age** | <= 120 days | StarMine "X-Age" |
| revision cluster | when >= 50% of brokers (min 3 **distinct** brokers; one broker revising on several days counts once) each revise >= 1% in the same direction within 4 days, earlier estimates are excluded until their broker updates | StarMine ("X-Cluster"; QA schema docs: >= 1%, same direction, 4 days). The count threshold is not published; 50% is ours. |
| outlier | aimed at data errors, not bold calls. The estimate must be >= 5 robust deviations (MAD) from the median **and** one of: >= 100% of the scale away; a >= 2.5x ratio to the median; within 3% of a split factor (2:1, 3:2, 3:1, 4:1, 5:1, 10:1 or the inverse). With fewer than 3 estimates: > 10 typical levels from recent actuals. | ours; StarMine does not publish its rule |

### Scale

Errors and surprises are measured relative to a scale, so they are comparable across firms:

`max(|median estimate|, 0.5 x trailing mean |actual|, 1.0 x trailing mean |change in actual|)`

The trailing terms use the last four reported actuals available at the as-of date. They keep
firms with near-zero EPS from dominating. Price scaling is available (`ScaleConfig.method = "price"`)
and is used as a robustness check in the study.

### Skill

Skill is measured on each broker's estimate as it stood 1, 30, 60 and 90 days before every reported
actual, using the same exclusion rules as production. Scoring several horizons rewards being
right early, as StarMine does. With `e = (estimate - actual) / scale`:

- **Total skill:** `e^2` relative to the mean `e^2` of all brokers on the same firm-period, averaged
  over the broker's firms in the period. 1.0 is peer average; lower is better.
- **Decomposition:** across the `n >= 2` firms a broker covers in one industry and calendar period,
  `mean(e^2) = mean(e)^2 + var(e)` exactly. The broker's **industry error** is
  `max(mean(e)^2 - var/n, 0)`, its common miss across the industry with firm noise removed.
  Its **firm-specific error** is `var` (n-1 denominator), its relative calls within the industry.
  Each is relative to the peer average for the same industry and period.
- **Point in time:** records close on fixed dates that do not depend on which firms exist, so a
  backtest on later data builds exactly the records production built.
  - **Total records** close per firm-period at period end + 120 days (FQ) or 150 days (FS/FY).
  - **Industry / firm records** compare a broker's firms with each other, so they close per calendar bucket: the bucket's last possible period end plus the same delay. A fiscal quarter ending in mid-May still belongs to Q1, so Q1 closes at May 15 + 120 days. For FY this delays the components by up to six months.
  - Only actuals reported by the close count, and peers are compared only with records already closed.
- **Averaging:** exponential decay with a 365-day half-life. Total skill is shrunk toward 1.0
  (4 periods of evidence for half weight). Industry and firm skill are shrunk toward the broker's
  total skill (8 and 4 periods), since general skill carries over and industry skill is the noisier.
- **Weights:** accuracy factor = 1 / relative MSE, capped to [1/4, 4].

### Combination

All methods are computed on every run; `smart_estimate` is the configured one (`decomposed` by default).

| column | method |
|---|---|
| `consensus_mean` / `consensus_median` | vendor-style mean / median of live estimates; the predicted-surprise base, like the I/B/E/S mean |
| `filtered_mean` | plain mean of the estimates that pass every rule |
| `est_recency` | weights `r = 2^(-age/45 days)` |
| `est_accuracy` | weights `accuracy_total x r`: one skill per broker, StarMine-like |
| `est_decomposed` | see below |

**Decomposed.** Let `z` be each estimate's deviation from the filtered mean, in scale units.

- **Industry tilt:** the broker's recency-weighted average deviation across the firms it covers in the same
  industry, for the same calendar period (the bucket skill is measured on), with deviations clipped to ±0.5
  scale. It is shrunk by `n/(n+1)` and set to 0 below 2 firms or for an unknown industry.
- **Firm part:** the remainder `z - tilt`.
- **Estimate:** `filtered_mean + scale x (sum of industry-weighted tilts + sum of firm-weighted remainders)`.
  Industry weights are `accuracy_industry x r` and firm weights are `accuracy_firm x r`, each normalised to sum to 1.

When every broker has equal skill, this equals `est_recency` exactly; a test checks the identity.

**Predicted surprise:** `100 x (smart_estimate - consensus_mean) / max(|consensus_mean|, 0.5 x trailing |actual|)`.
`surprise_signal` is ±1 at |PS| >= 2% (StarMine's threshold) when at least 3 estimates are included.

`detail.csv` has one row per broker estimate:

- **Inclusion:** whether it counted, and the exclusion reason if not.
- **Weighting:** recency weight, the broker's relative skills and accuracy factors, and the three normalised weights.
- **Decomposition:** deviation, industry tilt and firm remainder.
- **Bold call:** a ±1 flag. The detail is comparable broker by broker with `TRESMARTDETPER`.

`twelve_month_forward()` blends FY1, FY2 and FY3 with the team's month weighting.

---

## Signals and research

The goal is trading signals. `build_signals(panel, data)` adds every signal the panel's columns
support. The panel is either the engine summary (broker detail) or `consensus_panel(data, dates)`
(vendor consensus only).

- **Units.** Each signal is in scale units, so it compares across firms.
- **Point in time.** Each value at date T uses only data known at T.
- **Industry signals** are leave-one-out means: a firm's industry signal never contains its own value.

| signal | meaning | needs |
|---|---|---|
| `ps` | predicted surprise: (smart estimate − consensus) / scale | detail |
| `ps_recency` | the same with recency weights only: the part that needs no skill | detail |
| `ps_skill` | `ps − ps_recency`: what skill weighting adds | detail |
| `ps_accuracy` | the same with one skill per broker (StarMine-like) | detail |
| `ps_industry`, `ps_firm` | the industry and firm-specific parts of the decomposed adjustment, recency and skill together (`ps = ps_clean + ps_industry + ps_firm`) | detail |
| `ps_industry_skill`, `ps_firm_skill` | what industry-skill and firm-skill weighting add, exactly (`ps_skill = ps_industry_skill + ps_firm_skill`) | detail |
| `ps_clean` | (filtered mean − consensus) / scale: the effect of dropping stale, clustered and outlier estimates | detail |
| `smart_rev_4w`, `cluster_30d` | 4-week smart-estimate revision; direction of a revision cluster in the last 30 days | detail |
| `rev_4w`, `rev_13w` | consensus revisions | consensus |
| `ind_rev_4w`, `firm_rev_4w` | industry peers' mean revision, and the firm's own minus it | consensus + industry |
| `breadth` | (up − down revisions) / estimates, last month | detail, or consensus n_up/n_down |
| `dispersion`, `coverage_chg`, `fy_growth` | disagreement; change in coverage; FY2 vs FY1 | consensus |
| `sue` | last reported surprise (post-earnings drift), usable from the day after the report | actuals |
| `peer_sue` | industry peers' surprises reported in the last 45 days (information transfer to late reporters) | actuals + industry |
| `vendor_ps` | the vendor's SmartEstimate vs consensus (`attach_vendor_smart`) | StarMine tables |

**Testing a signal (`research.py`):**

- **Targets.**
  - `add_forward_surprise` gives the next surprise vs the consensus at the date.
  - `add_forward_returns` gives `ret_{h}d`.
  - It also gives `event_ret`: the return to the close one trading day after the first trading day on or after the report, so weekend, holiday and after-close reports are inside it.
- **Entry and exit.** Entry is always the first close **after** the signal date. Returns past the price history are left empty. Prices that are zero, negative or missing are dropped in `prepare`.
- **Independent samples.** Weekly panels repeat each target for months with the same eventual surprise, so weekly ICs are far from independent.
  - Use `event_sample`: one row per target, the last date 1–30 days before its report, grouped by report season.
  - For event returns, use `event_sample(..., tradable=True)`. It takes the last date whose entry came before the report: the Friday before a Monday report enters on the report day.
  - Use `thin_dates` for non-overlapping return windows.
- **Statistics.** Signals and targets are ranked within each season or date.
  - `signal_report` gives the mean IC across groups, the top-minus-bottom quantile spread, and `ic_t`. `ic_t` is the t-stat of the pooled rank slope, clustered by security **and** by season.
  - `panel_regression` asks whether a signal adds anything next to others, e.g. `ps_skill` next to `ps_recency`, `rev_4w` and `sue`, with the same two-way clustering.
  - **Why two-way clustering.** Per-season ICs averaged with Newey-West (`ic_t_groups`, and Fama-MacBeth t-stats, which the package no longer computes for this reason) assume the seasons are independent. When signal and target both carry persistent firm traits, the same firms line up every season. In a simulated null those t-stats rejected about 45% of the time at a nominal 5%; the two-way clustered ones rejected 1–4%.

---

## Consistency with the team's existing SQL

| team SQL / vendor table | here |
|---|---|
| `IBES_INTL_Consensus_Calc_from_Detail.sql` (latest estimate per broker as of a date, stops, exclusions) | `consensus_mean`, plus I/B/E/S's 180-day rule; reconcile with `compare.reconcile` |
| `TRESUMPER.DEFMEANEST` / `NUMINCESTS` | `consensus_mean` / `n_estimates`; `QA_V2_REFERENCE_QUERIES["consensus"]` + `reference_as_of` |
| `TRESMARTSUMPER.DEFSMARTEST`, `PRESURPRISEPCT` | `est_accuracy` (closest analogue) and `smart_estimate`, `predicted_surprise_pct`; `compare_surprise` |
| `TRESMARTDETPER` (weights, Outlier/Cluster/Age notes) | `detail.csv` with the same exclusion categories; `compare_detail` |
| `SF_IBES_V2_SMART_EST_12_MTH_FWD.sql` | `compare.twelve_month_forward` (same weights, one snapshot) |

Possible issues spotted while reading the team's SQL. Each is reasoned from the query text and the
schema docs and should be confirmed on the data:

1. **`IBES _INTL_ Consensus_Calc_from_Detail.sql`, stop filter.** `@DATE NOT BETWEEN E.ESTDATE AND S.STOPDATE` runs against a LEFT JOIN to `IBGDSTPL1`, which holds only stop events.
   - For a live estimate STOPDATE is NULL, the condition is never true, and the row is dropped.
   - For an estimate stopped before `@DATE` the condition is true, and the row is kept.
   - The likely intent is `(S.STOPDATE IS NULL OR S.STOPDATE > @DATE)`, with S limited to the first stop after ESTDATE. The team's recommendations query already uses this pattern.
2. **Same query, exclusions.** `COALESCE(X.ENDEXCLUDEDATE, '1/1/1900')` makes "after the exclusion ended" true whenever the end date is NULL, so open-ended exclusions are never applied. `COALESCE(..., '2079-01-01')` would fix it.
3. **Same query, split factor.** `ADJFCTR` holds one current interim factor per security, with no dates. It suits today's consensus but not historical as-of dates.
4. **`SF_IBES_V2_SMART_EST_12_MTH_FWD.sql`, missing periods.** FY2/FY3 are joined on an exact `EFFECTIVEDATE` match with FY1. Their rows update independently, so FY2 is often missing, and `IFNULL(..., 0)` then blends FY1 with zero. The query also selects the row as of `$DATADATE` but weights by `$ASOFDATE`.
5. **`SF_IBES_V2_SMART_EST_PRED_SUR_CALC.sql`, sign.** `SMART / MEAN - 1` flips sign when the mean is negative and explodes near zero. StarMine's own definition is `(smart - mean) / max(min_div, |mean|)`, which is what `predicted_surprise_pct` uses.

---

## Validation

The full tables are in [`e2e_results.md`](e2e_results.md), with the raw rows in `e2e_results.*.csv`. Rebuild them with
`python -m smartestimates e2e --seeds 5 --workers 4` (about 12 minutes on 4 cores). `--report-only` rebuilds the tables from the CSVs.

**Design.**

- **Worlds.** Six simulated worlds, each with 5 seeds. A world has 120 firms in 6 industries, 110 brokers and 20 quarters. Raw data is in WRDS layout and goes through the whole pipeline.
- **Backtest.** Weekly, 145 dates after a 27-month burn-in, scored against the actuals reported later. Errors are in scale units, clipped at 5.
- **Significance.** One observation per target, clustered by security and report quarter (about 11 quarters, so |t| > 2.2 is significant at 5%).
- **Oracle.** The same backtest with the true skills.

| world | what differs |
|---|---|
| decomposed | industry and firm skill drawn independently per broker |
| aligned | industry skill = firm skill |
| null | all brokers equally skilled: weighting should not help |
| dirty | decomposed + split/decimal/sign errors, duplicates, conflicts, NaNs, post-announcement rows, 5% unknown industry |
| crash | decomposed + a −3 sd industry shock in all industries for two quarters |
| sparse | 45 brokers covering 3–8 firms each (about 3 per firm) |

**Accuracy: weighting only, vs the filtered mean, RMSE change (seeds better, t).**

| world | accuracy (one skill) | decomposed | decomposed with true skills |
|---|---|---|---|
| decomposed | −3.5% (5/5, 5.1) | **−5.3%** (5/5, 4.5) | −11.0% |
| aligned | −6.3% (5/5, 4.8) | −9.1% (5/5, 4.3) | −15.8% |
| null | −0.2% (4/5, 0.8) | −0.3% (3/5, 0.4) | −0.2% |
| dirty | −3.3% (5/5, 4.8) | −5.1% (5/5, 4.2) | −10.1% |
| crash | −4.0% (5/5, 2.8) | −5.7% (5/5, 3.0) | −11.2% |
| sparse | −1.4% (5/5, 2.3) | −2.4% (5/5, 2.1) | −4.6% |

What the table shows:

- **Where skills differ, the decomposition beats one-skill weighting** in every world. The measured skills capture about half of what the true skills would.
- **The gain is largest close to the report:** −7.5% at 1–30 days in the decomposed world.
- **With equal skills nothing is gained, and nothing significant is lost.**
- **Price scaling** gives the same picture (e2e_results.md).

**Cleaning, vs the vendor-style mean.**

- In clean worlds, the filtered mean is up to 0.8% *worse* than the vendor-style mean: the 120-day age and cluster rules drop some estimates that still carry information.
- In the dirty world, cleaning removes the injected errors and cuts RMSE by about 75%.

**Predicted surprise.** A |PS| ≥ 2% signal calls the sign of the surprise 81% of the time in the decomposed world. The base rate is 51% and coverage is 17% of targets. In the null world the rate is 78%, from recency alone; see `ps_recency` below.

**Signals: rank IC with the next surprise**, event sample, mean over seeds (t, clustered by security and season):

| signal | decomposed | null | dirty | what it isolates |
|---|---|---|---|---|
| `ps` | 0.48 (16.1) | 0.37 (10.8) | 0.53 (20.4) | smart estimate vs consensus |
| `ps_recency` | 0.41 (12.7) | 0.39 (11.2) | 0.48 (16.2) | recency weighting alone |
| `ps_skill` | **0.28 (8.8)** | **0.02 (0.6)** | 0.24 (7.1) | what skill weighting adds |
| `ps_industry_skill` | 0.15 (3.2) | 0.02 (0.7) | 0.13 (2.8) | ... through industry skill |
| `ps_firm_skill` | 0.24 (8.2) | 0.01 (0.3) | 0.20 (7.0) | ... through firm skill |
| `rev_4w` (consensus only) | 0.23 (6.7) | 0.18 (4.2) | 0.12 (3.6) | 4-week consensus revision |
| `breadth` (consensus only) | 0.16 (4.7) | 0.14 (3.8) | 0.13 (4.1) | up minus down revisions |
| `peer_sue` (consensus only) | 0.37 (7.5) | 0.35 (6.1) | 0.27 (4.6) | peers' recent surprises |

**What each signal adds.** In one pooled regression on `ps_recency`, the two skill parts, `rev_4w`, `sue` and `peer_sue`:

- decomposed world: `ps_industry_skill` t = 3.4, `ps_firm_skill` t = 8.2;
- null world: 0.8 and −0.3.

So both parts of the decomposition carry information of their own when skills really differ, and none when they don't.

**Returns.**

- **Announcement window.** `ps` has IC 0.12 (t 4.7) with the return from the next close through the report. `ps_skill` has 0.09 (t 3.3), against 0.01 (t 0.6) in the null world.
- **21-day industry-neutral returns.** ICs are near zero everywhere, as expected: the simulated market moves only at reports.

**How to read this.**

- **The simulator decides some of these numbers.** Its brokers do not learn from peers' reports, so `peer_sue` predicts by construction. Consensus revisions predict partly because the consensus lags its freshest estimates.
- **The tables show that the machinery works:**
  - it finds effects that are there;
  - it stays quiet on skill where there is none;
  - its t-stats hold their size.
- They are not evidence about real markets. That comes from running the same reports on QA Direct.

**Data problems** (dirty world, 5 seeds):

- all 229 estimates dated on or after the actual were dropped;
- 8,803 of 8,821 exact duplicates and 2,652 of 2,659 conflicts were removed (the rest were already dropped for another reason);
- the 5,218 rows with split, decimal or sign errors produced 7,612 outlier exclusions across as-of dates. Whatever got through barely matters: weighting gains in the dirty world (−5.1%) match the clean world's (−5.3%).

**Scale.** A 1,200-firm, 700-broker universe (1.3M estimate rows, 2,600 targets per date):

| step | 1 process | 4 processes |
|---|---|---|
| prepare | 8.1 s | 8.1 s (not parallel) |
| skill records | 9.5 s | 5.1 s |
| engine, per as-of date | 0.44 s | 0.19 s |

- The 4-process results equal the serial ones exactly (checked in the run).
- So the engine part of a six-year weekly backtest (313 dates) takes about 2.3 minutes serial, or 1 minute on 4 cores.
- On the same universe, a year of weekly dates with its 400-day look-back grid (110 dates, 270,000 panel rows) takes 13 s in the engine on 4 cores. Then the signals take 1 s, the full signal tests 12 s and the manifest's fingerprints of every input under 1 s.
- The audit cut preparation from 14 s and memory from about 585 to about 140 bytes per estimate row.

---

## Configuration

Everything lives in `EngineConfig` (`config.py`). It loads from a dict, JSON or YAML, rejects unknown
keys, and validates values. Signal and research settings (look-back weeks, peer window, event
window, return horizons) are function arguments and run-file `research` options. The settings
most worth revisiting on real data:

| setting | default | why it matters |
|---|---|---|
| `filters.max_age_days` | 120 | StarMine's age rule |
| `filters.consensus_max_age_days` | 180 | I/B/E/S's consensus rule |
| `filters.cluster_*` | 4 days, >= 1%, >= 50% of brokers, min 3 | cost about 0.3% in a simulated world with independent broker errors; worth testing on real data |
| `combine.recency_halflife_days` | 45 | not published by StarMine; 45 fits LSEG's examples; see the sensitivity table |
| `skill.prior_strength*` | 4 / 8 / 4 periods | how fast skill moves away from average; see sensitivity |
| `skill.halflife_days` | 365 | StarMine scores accuracy over roughly the last 2 years |
| `skill.close_days` | FQ 120, FS/FY 150 | how long after a period ends its skill record closes |
| `filters.outlier_split_tol` | 0.03 | how close to a split factor an outlier must be |
| `combine.method` | decomposed | the published `smart_estimate` |
| `data.estimator_level` | broker | `analyst` where analyst codes are reliable |

---

## Limitations and next steps

- **Simulated evidence only.** The size of the gain depends on how much brokers really differ in industry vs
  firm skill, which only real data can show. The first real-data steps are:
  1. Run `discover`.
  2. Run the same backtest on QA Direct history, comparing `est_decomposed` with `est_accuracy` and with `TRESMARTSUMPER`.
  3. Run the signal reports on the event sample.
- **Simulated prices are a test bed, not evidence.** They react to surprises against the consensus by construction. The signal tables show that the harness finds real effects and stays near zero where there are none. They say nothing about real markets.
- **Industry is static.** It is taken as of today. `IBESPITIssue.TRBC` or `RDCTRBCData` date ranges would make it point-in-time.
- **No transaction costs or portfolio construction** in the research harness: it measures predictive power (IC, spreads), not net returns.
- **Few seasons.** Event-level tests have one group per report season, about four a year. With two-way clustering the degrees of freedom are seasons − 1, so a few years of history gives wide confidence intervals. That is honest, not a defect.
- **Broker-level skill does not follow an analyst who moves.** StarMine's does.
- **Revision clusters are inferred from the detail data.** `TRESMARTCLUSTERPER` could be read directly instead.
- **Performance.** Skill records are computed once. Each as-of date costs a fraction of a second per few
  thousand targets (see the scale test), and both spread over processes. A global history that
  does not fit in memory has to be split by region (`universe`); nothing streams from disk.
