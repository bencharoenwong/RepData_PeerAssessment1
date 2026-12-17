# Data schema plan

How vendor data becomes the package's tables, what each path needs, and what to check the
first time the code meets the real Snowflake database. It is meant to be adapted: every
column name below can be changed from a run file without touching code (section 5).

**Start here:**

```bash
python -m smartestimates discover --probes --samples --counts    # Snowflake, credentials from SNOWFLAKE_* env vars
```

`discover` reads `INFORMATION_SCHEMA`, compares it with every table and column the
package's SQL reads, and recommends a path. `--probes` runs read-only queries that settle
the open questions in section 4.

Output goes to `discover_out/`:

- `discovery.md`
- `columns.csv`
- `queries.json`, when a query had to be rewritten for the columns that exist.

---

## 1. Three paths, depending on what the database holds

| path | needs | produces |
|---|---|---|
| **detail** | broker-level estimates + actuals (+ securities, stops, exclusions) | the engine: our own consensus and SmartEstimate, the industry / firm skill decomposition, and **every** signal |
| **consensus** | consensus history + actuals (+ securities) | consensus-only signals: revisions, industry vs firm revisions, breadth, dispersion, coverage change, FY growth, surprise drift, peers' surprises |
| **benchmark** | the vendor's StarMine tables (`TRESMARTSUMPER`, `TRESMARTDETPER`) | the vendor's predicted surprise as a signal to beat (`vendor_ps`), and reconciliation of our numbers with theirs |

- **Prices** (daily closes keyed by the same `security_id`) are needed in every path for the return tests (`event_ret`, `ret_{h}d`). Surprise tests (`fwd_surprise`) need only actuals.
- **Choosing the path.** Run mode `detail` when broker detail exists, and mode `consensus` otherwise.
- **Benchmark.** When the StarMine tables exist, load them through `QA_V2_REFERENCE_QUERIES` and attach them with `signals.attach_vendor_smart`.

Which signal needs which columns:

| signal | path | needs |
|---|---|---|
| `ps`, `ps_accuracy`, `ps_recency`, `ps_skill`, `ps_industry_skill`, `ps_firm_skill`, `ps_industry`, `ps_firm`, `ps_clean`, `smart_rev_4w`, `cluster_30d` | detail | estimates (broker level), actuals for skill |
| `rev_4w`, `rev_13w` | both | consensus mean history |
| `ind_rev_4w`, `firm_rev_4w`, `peer_sue` | both | + securities.industry |
| `breadth` | both | detail, or consensus `n_up` / `n_down` |
| `dispersion` | both | detail, or consensus `std` |
| `coverage_chg` | both | number of estimates |
| `fy_growth` | both | FY1 and FY2 targets |
| `sue` | both | actuals with announce dates |
| `vendor_ps` | benchmark | `TRESMARTSUMPER.DEFSMARTEST` |

---

## 2. Canonical tables

Every source is mapped into these tables (`schema.SPECS`); nothing downstream sees vendor
names.

**Types:**

- **Ids** are strings; a float id such as `123.0` becomes `"123"`.
- **Dates** parse from strings, datetimes (time zones are converted to UTC) or YYYYMMDD integers. They are cut to days.
- **Times of day** only order versions of a record made on the same day.

### estimates: one row per broker forecast record

| column | required | meaning | role |
|---|---|---|---|
| `security_id` | yes | issuer / instrument key, the same in every table | key |
| `broker_id` | yes | contributing broker | skill is tracked per broker (`analyst_id` optional) |
| `period_type` | yes | `FQ`, `FS` or `FY` | target |
| `period_end` | yes | fiscal period end | target |
| `value` | yes | EPS forecast, per share, in the reporting currency | |
| `estimate_date` | yes | when the number was made | recency weighting |
| `available_date` | no (= estimate_date) | when the record could first be seen; a confirmation of an unchanged number is a later record with the same `estimate_date` | **point-in-time visibility** |
| `analyst_id` | no | analyst | used when `data.estimator_level = "analyst"` |
| `currency`, `basis` | no | e.g. USD; P(rimary) / D(iluted) | minority values at a date are excluded (reason `basis`) |
| `measure` | no | EPS, ... | filtered by `data.measure` |
| `vendor_excluded` | no | the vendor left it out of its consensus | reason `vendor` |

### actuals: one row per reported period

| column | required | meaning | role |
|---|---|---|---|
| `security_id`, `period_type`, `period_end` | yes | target | |
| `actual_value` | yes | reported EPS | scoring, skill, surprises |
| `announce_date` | strongly recommended | report date | the target stops being a forecast target on this day; the actual is usable from the next day. Missing dates are imputed **late** (FQ +90, FS/FY +120 days). |
| `currency`, `basis`, `measure` | no | | an actual in another currency than the estimates is blanked; its date still closes the period |

The first announcement day of a period is kept: rows on later days are restatements that
nobody had at the announcement. Several rows on that first day are corrections of one print.
The day's last version stands, ordered by time of day, since an actual is only used from the
next day.

### securities

| column | required | meaning |
|---|---|---|
| `security_id` | yes | |
| `industry` | no | industry code (e.g. TRBC industry group). Unknown industries never pool firms. Static: see section 7. |

### stops: broker stops and restrictions

| column | required | meaning |
|---|---|---|
| `security_id`, `broker_id`, `stop_start` | yes | |
| `stop_end` | no | empty = still in force |
| `period_type`, `period_end` | no | empty = every period of the security |
| `is_restriction` | no (false) | **false** (coverage stop: WRDS, legacy): estimates made before `stop_start` are excluded from then on, and a new estimate resumes coverage. **true** (restriction: QA v2 `TREDETRESTR`): every estimate of the broker is excluded while the restriction is in force. |

### exclusions: vendor exclusion of one estimate record for a time window

`security_id, broker_id, period_type, period_end, estimate_date, exclude_start` (required),
`exclude_end` (empty = open-ended).

### prices

`security_id, date, price`: daily closes. They are used for return tests and, optionally, price
scaling. The entry for a signal at date T is the first close **after** T. Rows with a zero,
negative or missing price are dropped, and for one security and day the last row supplied is
kept.

### consensus: vendor consensus history (consensus-only path)

| column | required | meaning |
|---|---|---|
| `security_id`, `period_type`, `period_end` | yes | target |
| `as_of` | yes | when these statistics were published / became effective |
| `mean` | yes | consensus mean, in the same units as actuals |
| `median`, `std`, `high`, `low` | no | |
| `n_estimates`, `n_up`, `n_down` | no | number of estimates; up / down revisions in the last month |
| `currency` | no | |
| `valid_to` | no | when the row was replaced or expired (interval tables such as TRESUMPER); empty = valid until replaced |

**Validity at a date.** A row is used at date T if it is the target's latest row published on or before T, and either of these holds:

- its `valid_to` is after T;
- it has no `valid_to` (valid until replaced). An optional `max_staleness_days` caps this.

The validity rule is set by the mapping, never inferred from the data: the data seen at a date can differ from the full history.

- **Snapshot tables:** valid_to = date + 45 days. This covers WRDS statsum, monthly, and legacy IBESESTL1, whose cadence is UNVERIFIED. A target that drops out of later snapshots then expires.
- **TRESUMPER:** valid_to = its expiry date.
- **Your own consensus table:** set `valid_to` to its publication cadence, e.g. `{"valid_to": {"column": "NEXT_DATE"}}`, or leave it empty for "valid until replaced".

An actual in another currency than the target's consensus is blanked: it still closes the period
but is not scored. A consensus revision across a currency change is left empty.

---

## 3. Vendor tables to canonical

### QA Direct I/B/E/S v2 on Snowflake: mapping `qa_v2`, SQL `QA_V2_QUERIES`

Status column:

- **team SQL**: seen in the team's own Snowflake queries.
- **docs**: the QA Direct schema documentation.
- **UNVERIFIED**: `discover` checks the column exists. The meaning needs a probe (section 4).

| canonical | vendor | status |
|---|---|---|
| estimates | `TREDETPER`: ESTPERMID, BROKERID, PERTYPE (3 = FQ, 4 = FY, 5 = FS), PERENDDATE, DEFESTVALUE × DEFSCALE, DEFCURRPERMID, ANNOUNCEDATE − ANNOUNCEOFFSET (UTC) → estimate_date, EFFECTIVEDATE − EFFECTIVEOFFSET → available_date, ISEXCLUDED → vendor_excluded (also ISOPEN = 0 with `use_isopen`); filters MEASURE = 9 (EPS), ISPARENT = FALSE, ISPUBLIC | team SQL; DEFSCALE, ISOPEN semantics UNVERIFIED |
| estimates (confirmations) | `TREDETCONFPER`: CONFIRMDATE as a later available_date of the same number, joined as the team's `SMART_EST_DET` query does (DOMAINACTION 5 / 4) | team SQL |
| actuals | `TREACTRPT`: DEFACTVALUE × DEFSCALE, ANNOUNCEDATE − ANNOUNCEOFFSET, first version per period (EFFECTIVEDATE order); selected by announcement from two years before `start` | UNVERIFIED names (DEFSCALE, DEFCURRPERMID, ANNOUNCEOFFSET, EFFECTIVEDATE) |
| stops | `TREDETRESTR`: EFFECTIVEDATE → stop_start, RESTREXPIREDATE → stop_end, `is_restriction = true` | docs; RESTRTYPE values UNVERIFIED |
| securities | `TREINFO.ORGPERMID` → `RDCTRBCDATA` (current primary) → `RDCTRBCMAP.INDGRPTRBCID` | join UNVERIFIED (documented route is via the security master, VenType 49) |
| consensus | `TRESUMPER`: DEFMEANEST, DEFMEDIANEST, NUMESTS, NUMINCESTS → n_estimates, EFFECTIVEDATE → as_of, EXPIREDATE → valid_to; DEFSTDDEV / DEFHIGHEST / DEFLOWEST / DEFSCALE / DEFCURRPERMID if present | mean/median/counts: team SQL; the rest UNVERIFIED. `discover` rewrites the query without missing ones |
| reference | `TRESUMPER`, `TRESMARTSUMPER` (DEFSMARTEST, PRESURPRISEPCT, PRESURPRISEFLAG), `TRESMARTDETPER` (SMARTESTWEIGHT, SMARTISEXCLUDED, SMARTEXCLUDEDNOTE, ACCURACYSCORE, STARRATING, BOLDCALLFLAG) | team SQL |
| prices | not in the templates: add a `prices` query for your price source, keyed by ESTPERMID (section 6) | to do |

**Load window.** Set `start` 2–3 years before the first as-of date:

- skills need reported history;
- the consensus window needs 180 days of estimates;
- trailing actuals set the scale.

### WRDS: mapping `wrds`

| canonical | WRDS table: columns |
|---|---|
| estimates | `ibes.det_epsus` / `det_epsint`: TICKER, ESTIMATOR, ANALYS, FPI (1–5 = FY, 6–9 = FQ), FPEDATS, VALUE, ANNDATS → estimate_date, ACTDATS → available_date, CURR, PDF → basis, MEASURE. REVDATS is not used: it is overwritten later and can postdate the actual. |
| actuals | `ibes.act_epsus`: TICKER, PENDS, PDICITY (ANN / QTR / SAN), VALUE, ANNDATS, CURR_ACT; or `wrds_actuals_from_detail()` from the detail file's ACTUAL / ANNDATS_ACT |
| stops | stop files: TICKER, ESTIMATOR, ASTPDATS (coverage stops), FPEDATS / FPI if present |
| exclusions | exclusion files: EXCDATS → exclude_start, EXCENDS → exclude_end |
| consensus | `ibes.statsum_epsus`: TICKER, FPI, FPEDATS, STATPERS → as_of, MEANEST, MEDEST, STDEV, HIGHEST, LOWEST, NUMEST, NUMUP, NUMDOWN, CURCODE |
| securities | not in I/B/E/S: TICKER plus an industry column (`tr_ibes.trbc`, or dated GICS via ICLINK → CCM → `comp.co_hgic`) |

### QA Direct legacy US: mapping `qa_legacy_us`

`IBDESTL1` (estimates; CURRENCY_ = 'P' marks parent-basis rows, which are dropped),
`IBDACTL1` (actuals), `IBDSTPL1` (coverage stops), `IBDEXCL1` (exclusions), `IBESESTL1`
(consensus). Two items are UNVERIFIED:

- PERTYPE 2 = quarterly;
- the summary statistic column names.

---

## 4. Verification checklist (first connection)

Run `discover --probes`. Each probe answers one question:

| # | question | probe / check | if the answer is unexpected |
|---|---|---|---|
| 1 | Do the tables and columns exist? | `discovery.md` table | override names in the run file (section 5), or let `queries.json` drop optional consensus columns |
| 2 | Is `ISOPEN` the record's state when made, or today's? | `isopen_on_old_periods`: if nearly every row of long-reported periods has ISOPEN = 0, it is today's state | ISOPEN is ignored by default. Set `"options": {"use_isopen": true}` only if it is point-in-time: if it is today's state, it would exclude every historical estimate. |
| 3 | Which restriction types exist? | `restriction_types` (the team's SQL filters 'FR') | add `"_filter": {"column": "RESTRTYPE", "in": ["FR"]}` to `stops` |
| 4 | Period type codes | `pertype_counts` | `"period_type": {"column": "PERTYPE", "map": {"3": "FQ", "4": "FY", "5": "FS"}}` |
| 5 | Units: is DEFESTVALUE × DEFSCALE per-share EPS in the reporting currency, matching actuals and TRESUMPER? | compare one well-known stock's consensus with a published number; `discover --samples` | change the scale expression in a custom query |
| 6 | Several versions of one target per day? | `consensus_same_day_versions` | none needed: versions are ordered by time of day |
| 7 | How much history? | `history_span` | skills need 2–3 years before the first as-of date |
| 8 | Several current TRBC rows per issuer? | `trbc_rows_per_issuer` | the query keeps the latest; check a few |
| 9 | `PRESURPRISEPCT` units (fraction vs percent) | compare with `PRESURPRISEFLAG` on a sample | `compare_surprise(..., ref_to_pct=...)` |
| 10 | Actual restatements | count TREACTRPT rows per period | the first version is kept |
| 11 | Price source and its key | — | a `prices` query keyed by ESTPERMID (section 6) |

After the probes, run one date end to end and reconcile with the vendor:

1. Run one as-of date with `detail: true`.
2. Compare `consensus_mean` with `TRESUMPER` (`compare.reconcile`). Expect most targets within 0.5%. Differences point to visibility, stops or units.
3. Compare our exclusions with `TRESMARTDETPER` notes (`compare.compare_detail`).

---

## 5. Adapting the schema without code changes

**Rename or remap a column.** Put the override in the run file's `source.mapping`. Each field takes one of these forms:

- `"RAW"`: a required column;
- `{"column": "RAW", "optional": true}`: used when present;
- `{"column": "RAW", "map": {...}}`: a coded column;
- `{"column": "RAW", "truthy": true}`: a 0/1, Y/N or true/false flag;
- `{"constant": value}`: the same value on every row;
- `null`: drop the field.

Add `"_filter"` to keep matching rows only. It is combined (AND) with any filter the base mapping
already has, such as `qa_legacy_us` dropping parent-basis rows; `"_filter": null` removes the base
filter.

```json
{"source": {"type": "snowflake", "start": "2021-01-01", "end": "2026-12-31",
            "mapping": {"base": "qa_v2",
                        "tables": {"estimates": {"vendor_excluded": {"column": "ISEXCLUDED", "truthy": true}},
                                   "stops": {"_filter": {"column": "RESTRTYPE", "in": ["FR"]}}}}}}
```

**Replace a query.** `"queries": "discover_out/queries.json"` (or an inline dict of name → SQL)
replaces the default query of that name. `discover`, given the same run file, checks these
replacement queries too. Placeholders:

- `{schema}`;
- `{universe:X}`: the run file's securities filter, as `X.ESTPERMID IN (...)`. Use `{universe:X.COLUMN}` for another id column. It becomes `TRUE` when the run file has no `universe`;
- bind parameters `{{start}}`, `{{end}}`, `{{measure}}`.

A replacement query must still return the raw columns the mapping expects. Keep the
`{universe:X}` placeholder in it. Without it, a list universe is applied only after the whole
table has loaded, and a SQL universe stops the run.

**Connecting to Snowflake.** Two ways, both read-only by construction: every statement must be a single
`SELECT`, `WITH`, `SHOW`, `DESCRIBE` or `EXPLAIN`, with no data-changing keyword outside quotes and comments
(`snowflake_api.assert_read_only`). A read-only role is still the real guarantee. Queries carry the query tag
`smartestimates`, so they can be found in `QUERY_HISTORY`.

- **The Python connector** (default): credentials in `SNOWFLAKE_*` environment variables.
- **The SQL API** (`"connection": "sql_api"`): HTTPS with a token in the request header.
  - Use a programmatic access token for a read-only role, or OAuth.
  - The run file holds only `account`, `warehouse`, `database` and `role`. The token is never in a file.
  - In a Claude Code cloud session, save the token as a credential for `<account>.snowflakecomputing.com`. The session's proxy then adds it to each request, so the token never reaches the machine. Elsewhere, set `SNOWFLAKE_TOKEN`.
  - Results come back from the account host itself, so no cloud-storage hosts need to be reachable.
  - See `examples/snowflake_sql_api_trial.json`.

**A subset of securities.** `"universe": ["4295905573", ...]` in the source (letters, digits,
`_ . : -` only). Lists also work for file and snapshot sources. For a database, the universe
can also be `{"sql": "SELECT ESTPERMID FROM {schema}.MY_UNIVERSE"}`; use that form above about
16,000 ids, Snowflake's limit for a list.

**Snapshots.** `python -m smartestimates pull run.json --out snap/` saves the raw results of
the run file's queries. It writes one file per table (Parquet if pyarrow is installed, else
gzipped CSV), `snapshot.json` and `snap/run.json`. Columns are saved as the database returned
them, with their types, before any mapping. A run from the snapshot can therefore change the
mapping without pulling again: add `"strict_pit": true` or a `mapping` to the snapshot source.

**Tables loaded.** By default each mode loads only what it uses:

- consensus mode: actuals, consensus, securities (+ prices);
- detail mode: estimates, actuals, securities, stops, exclusions (+ prices).

`"tables": [...]` sets the list explicitly.

**A consensus-only run on Snowflake:**

```json
{
  "source": {"type": "snowflake", "table_schema": "DBO", "start": "2019-01-01", "end": "2026-12-31",
             "tables": ["actuals", "consensus", "securities"], "queries": "discover_out/queries.json"},
  "mode": "consensus",
  "dates": {"start": "2021-01-01", "end": "2026-12-04", "freq": "W-FRI"},
  "signals": true,
  "output_dir": "signals_out"
}
```

**Our own consensus numbers.** If the team's existing machinery produces consensus by
date, load it with the `canonical` mapping as a `consensus` table:

- `security_id, period_type, period_end, as_of, mean` are required;
- the rest is optional.

`as_of` must be the date each number was known. A table holding only today's values gives no
history: store a snapshot each day from now on.

---

## 6. Building what is missing

- **No StarMine tables.** The engine rebuilds the SmartEstimate from broker detail:
  - `est_accuracy` is the closest analogue of StarMine's single-skill weighting;
  - `est_decomposed` adds the industry / firm split.
- **No broker detail, but consensus history.** Use the consensus path. The skill-weighted signals need detail; everything else works.
- **Prices.** Add a `prices` query that returns `ESTPERMID` (or whatever the estimates use as `security_id`), a date and a close. Map it as `{"prices": {"security_id": "ESTPERMID", "date": "PRICEDATE", "price": "CLOSE"}}`.
  - The link from I/B/E/S ids to a price source usually goes through the QA security master.
  - Write that join once, in SQL.
  - Use split-adjusted closes, or returns will jump at splits.
- **Dated industries.** `IBESPITIssue.TRBC` or `RDCTRBCDATA` start/end dates would give point-in-time industries (section 7).

---

## 7. Known limitations of the data layer

- **Industry is static** (one row per security, today's classification). A firm reclassified later is grouped with its new peers in earlier history too. For a backtest, prefer a dated classification; the table would need `valid_from` / `valid_to` (not yet supported).
- **Withdrawn estimates.** Record expiry (`TREDETPER.EXPIREDATE`) is not read. Withdrawals are caught through restrictions, the 120-day age rule (smart estimate) and the 180-day rule (consensus).
- **Restated actuals** are ignored after the first version, deliberately: nobody had them at the announcement.
- **One measure at a time** (EPS by default, `measure = 9`).
