# SmartEstimates with an industry vs firm-specific skill decomposition

A point-in-time pipeline that turns I/B/E/S analyst EPS estimates into a consensus and a
skill-weighted "smart" estimate. Brokers are weighted separately on their industry-level
calls and their firm-specific calls, because some are better at one than the other.

**Status:** tested end to end on simulated data that has known broker skills and realistic
data problems (results below). It has not been run on real data yet. Defaults follow
LSEG/StarMine and I/B/E/S documentation where it exists; where it does not, the choice is
stated as ours.

---

## Quick start

```bash
pip install -e ".[dev]"                 # or: pip install -r requirements.txt
python -m pytest                        # about a minute
python -m smartestimates simulate --out sim/      # synthetic data with WRDS column names
python -m smartestimates run run.json             # estimates from files or Snowflake
python -m smartestimates e2e --seeds 5            # the robustness study in docs/e2e_results.md
```

A run file (JSON or YAML):

```json
{
  "source": {"type": "files", "mapping": "wrds",
             "paths": {"estimates": "det_epsus.csv", "actuals": "act_epsus.csv",
                       "securities": "industry.csv", "stops": "stop_epsus.csv"}},
  "engine": {"combine": {"method": "decomposed"}},
  "dates": {"start": "2024-01-05", "end": "2026-12-04", "freq": "W-FRI"},
  "detail": true,
  "output_dir": "smartestimates_out"
}
```

For Snowflake use `"source": {"type": "snowflake", "start": "2021-01-01", "end": "2026-12-31", "table_schema": "DBO"}`
(see [Snowflake](#snowflake-qa-direct-ibes-v2)). For a single production date, use `"as_of": "2026-12-04"` instead of `"dates"`.

The run writes `summary.csv`, `detail.csv`, `quality.csv` (every dropped row, with the reason) and
`config.json` to the output folder.

From Python:

```python
import pandas as pd
from smartestimates import FileSource, wrds, prepare, SmartEstimateEngine

data = prepare(FileSource({"estimates": "det_epsus.csv", "actuals": "act_epsus.csv",
                           "securities": "industry.csv"}, wrds()).load())
engine = SmartEstimateEngine(data)                     # measures skills once
today = engine.estimate("2026-12-04", detail=True)     # production: one date
history = engine.run(pd.date_range("2024-01-05", "2026-12-04", freq="W-FRI"))  # backtest
```

---

## How it works

```
source        files | in-memory frames | any SQL connection (Snowflake)
  -> mapping  raw vendor columns -> canonical tables    (wrds, qa_v2, qa_legacy_us, canonical)
  -> prepare  clean, dedupe, point-in-time guards, data-quality log
  -> engine   estimate(as_of) for one date, run(dates) for a backtest: the same code path
       snapshot  latest estimate per broker visible at as_of, plus why any is excluded
       skill     each broker's industry and firm skill as of that date
       combine   consensus, filtered mean, recency, accuracy and decomposed estimates; predicted surprise
  -> evaluate / compare   score against actuals; reconcile with the vendor's consensus and StarMine tables
```

| module | role |
|---|---|
| `config.py` | every parameter, grouped by stage; `config_id` hash stamped on every output row |
| `schema.py` | canonical tables and type coercion |
| `mappings.py` | WRDS, QA Direct I/B/E/S v2 and legacy mappings; Snowflake SQL templates |
| `sources.py` | `FrameSource`, `FileSource`, `SQLSource` (any DB-API connection), `snowflake_source` |
| `prepare.py` | cleaning and point-in-time preparation; `PreparedData.quality` |
| `snapshot.py` | which estimate counts at an as-of date: vendor, stopped, age, cluster, outlier |
| `skill.py` | point-in-time skill records and their decayed, shrunk averages |
| `combine.py` | all combination methods and the output columns |
| `engine.py` | `SmartEstimateEngine.estimate` / `.run` |
| `evaluate.py` | scoring by horizon, Diebold-Mariano test, predicted-surprise hit rates |
| `compare.py` | reconciliation with vendor tables; the team's 12-month-forward blend |
| `simulate.py` | synthetic I/B/E/S data with known skills and injectable data errors |
| `e2e.py`, `cli.py` | robustness study; command line |

**No look-ahead, by construction.** Every result at as-of date T uses only data
available at T:

- estimates by `available_date`
- actuals by announcement date
- skill records by a fixed close date
- scales by trailing actuals already reported

A test reruns the engine on data truncated to what was known at T and requires identical
output.

---

## Data

### Canonical tables

| table | columns (required in bold) |
|---|---|
| estimates | **security_id, broker_id, period_type** (FQ/FS/FY), **period_end, value, estimate_date**; available_date, analyst_id, currency, basis, measure, vendor_excluded |
| actuals | **security_id, period_type, period_end, actual_value**; announce_date, currency, basis, measure |
| securities | **security_id**; industry |
| stops | **security_id, broker_id, stop_start**; stop_end, period_type, period_end |
| exclusions | **security_id, broker_id, period_type, period_end, estimate_date, exclude_start**; exclude_end |
| prices | **security_id, date, price** (optional; used for price scaling and as a robustness check) |

Dates and visibility:

- **`estimate_date`** is when the number was made; recency weighting uses it.
- **`available_date`** is when the record could first be seen; point-in-time selection uses it.
- **Confirmations.** A broker confirming an unchanged estimate is a later record with the same `estimate_date` and a later `available_date`.
- **Broker vs analyst.** Skill is tracked per broker by default (`DataConfig.estimator_level`). I/B/E/S v2 detail and StarMine are broker-level, and I/B/E/S anonymised many analyst codes in 2018.

### Mappings

| mapping | source | notes |
|---|---|---|
| `wrds()` | WRDS `det_epsus`/`det_epsint`, `act_epsus`, `stop_*`, `exc_*` | FPI 1-5 = FY, 6-9 = FQ. ACTDATS bounds availability. REVDATS is not used: it is overwritten and can postdate the actual. Industry must come from a separate table (e.g. `tr_ibes.trbc`, or dated GICS via ICLINK -> CCM -> `comp.co_hgic`). `wrds_actuals_from_detail()` builds actuals from the detail file's ACTUAL/ANNDATS_ACT. |
| `qa_v2(strict_pit=False)` | QA Direct I/B/E/S v2 (`TREDETPER`, `TREDETCONFPER`, `TREACTRPT`, `TREDETRESTR`, TRBC) | `vendor_excluded` = IsExcluded or not IsOpen. PERTYPE 3/4/5 = FQ/FY/FS. Confirmations are added as later records, as in the team's `SF_IBES_V2_SMART_EST_DET.sql`. |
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

**Check these first.** They could not be settled from the schema docs; each needs one query:

1. `SELECT DISTINCT RESTRTYPE FROM TREDETRESTR`. The docs say "Full or Partial"; the team's SQL filters `= 'FR'`. The template takes all restriction types.
2. `TREACTRPT` column names `DEFSCALE`, `DEFCURRPERMID`, `ANNOUNCEOFFSET`.
3. The TRBC join `TREINFO.ORGPERMID = RDCTRBCDATA.ORGID`. The documented route is via the security master (VenType 49) and `vw_IBES2Mapping`.
4. `PRESURPRISEPCT` units (fraction vs percent) and whether StarMine divides by |mean|. Compare with `PRESURPRISEFLAG`.
5. Legacy `PERTYPE` 2 = quarterly. Only 1 = annual is documented.

---

## Method

### Which estimates count

| rule | default | basis |
|---|---|---|
| visible | latest record per broker with `available_date` <= as_of; the target is still unreported | point-in-time |
| vendor exclusion | IsExcluded, not IsOpen, or inside an `exc` window | I/B/E/S |
| stop | estimates made before a broker stop are excluded from the stop onward; any estimate is excluded while a restriction is active | I/B/E/S stop / restriction tables |
| **vendor-style consensus** | estimates updated or confirmed within 180 days | I/B/E/S excludes estimates after 180 days without update or confirmation |
| **smart estimate age** | <= 120 days | StarMine "X-Age" |
| revision cluster | when >= 50% of brokers (min 3) each revise >= 1% in the same direction within 4 days, earlier estimates are excluded until their broker updates | StarMine ("X-Cluster"; QA schema docs: >= 1%, same direction, 4 days). The count threshold is not published; 50% is ours. |
| outlier | aimed at data errors, not bold calls: >= 5 robust deviations (MAD) from the median **and** either >= 100% of the scale away or a >= 2.5x ratio to it. With fewer than 3 estimates: > 10 typical levels from recent actuals. | ours; StarMine does not publish its rule |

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
- **Point in time:** a period's records close on a fixed date, period end + 120 days (FQ) or 150
  days (FS/FY). Only actuals reported by then count, the record is usable from then, and peers
  are compared only with records already closed.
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
  industry, with deviations clipped to ±0.5 scale. It is shrunk by `n/(n+1)` and set to 0 below 2 firms or
  for an unknown industry.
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

`RESULTS_PLACEHOLDER`

---

## Configuration

Everything lives in `EngineConfig` (`config.py`). It loads from a dict, JSON or YAML, rejects unknown
keys, and validates values. The settings most worth revisiting on real data:

| setting | default | why it matters |
|---|---|---|
| `filters.max_age_days` | 120 | StarMine's age rule |
| `filters.consensus_max_age_days` | 180 | I/B/E/S's consensus rule |
| `filters.cluster_*` | 4 days, >= 1%, >= 50% of brokers, min 3 | cost about 0.3% in a simulated world with independent broker errors; worth testing on real data |
| `combine.recency_halflife_days` | 45 | not published by StarMine; 45 fits LSEG's examples; see the sensitivity table |
| `skill.prior_strength*` | 4 / 8 / 4 periods | how fast skill moves away from average; see sensitivity |
| `skill.halflife_days` | 365 | StarMine scores accuracy over roughly the last 2 years |
| `skill.close_days` | FQ 120, FS/FY 150 | how long after a period ends its skill record closes |
| `combine.method` | decomposed | the published `smart_estimate` |
| `data.estimator_level` | broker | `analyst` where analyst codes are reliable |

---

## Limitations and next steps

- **Simulated evidence only.** The size of the gain depends on how much brokers really differ in industry vs
  firm skill, which only real data can show. The first real-data step is the same backtest on
  QA Direct history, comparing `est_decomposed` with `est_accuracy` and with `TRESMARTSUMPER`.
- **Industry is static.** It is taken as of today. `IBESPITIssue.TRBC` or `RDCTRBCData` date ranges would make it point-in-time.
- **Broker-level skill does not follow an analyst who moves.** StarMine's does.
- **Revision clusters are inferred from the detail data.** `TRESMARTCLUSTERPER` could be read directly instead.
- **Performance.** Skill records are computed once. Each as-of date costs a fraction of a second per few
  thousand targets (see the scale test). A full multi-year global weekly backtest is long but
  feasible; it can be parallelised by date.
