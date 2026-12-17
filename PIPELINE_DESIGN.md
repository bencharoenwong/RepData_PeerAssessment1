# Pipeline design: speed, update runs, what to log, going global

## 1. Measured speed (Dec 2026, 4-core cloud container)

| Step | Measured |
|---|---|
| Download, sec-api EDGAR mirror (32 threads) | 21 filings/s, ~1.8 MB per filing |
| Download, www.sec.gov | about 6 filings/s, rate-limited by SEC (10 requests/s cap) |
| Filing list, EDGAR submissions API | 1 request per company, about 6.7 companies/s |
| HTML to text (lxml) | 0.05 s per filing (was 1.0 s with BeautifulSoup) |
| Score one filing: all measures, sections, paragraph matching, change sentences | **0.24–0.5 s** for typical large caps on one core; 1.0 s Coca-Cola; 3.2 s JPMorgan (worst case, ~150k-word 10-Ks) |
| 5 firms × 10 years (220 filings), scoring stage, 4 processes | 174 s (was ~15 min) |

Speedups made, all exact (the same results as before, checked against brute force on 30+ real section pairs):
- lxml parser in place of BeautifulSoup, with the parsed text cached.
- A single word-level edit-distance pass shared by MinEdit and Simple. The LP count of adds, deletes and changes is the Levenshtein distance.
- Unchanged paragraphs matched by lookup before fuzzy matching; fuzzy scores computed as one matrix with an exact early cutoff.
- Downloads run in parallel threads, then scoring runs in parallel processes.

## 2. Estimates for a 4,000-firm universe

Assumes an average of ~0.6 s per filing (typical firms 0.3–0.5 s, a tail of large banks and insurers at 2–3 s), and ~1.8 MB per filing.

| Job | Filings | Download (mirror) | Scoring, 4 cores | Scoring, 16 cores |
|---|---|---|---|---|
| **Quarterly update** (each firm files ~1 new 10-Q/10-K; the comparison filing is already stored) | ~4,000 | ~3 min | ~10 min | ~3 min |
| **Daily update** (filings cluster around deadlines; a peak day is ~1,000 in-universe filings) | 50–1,000 | < 1 min | < 3 min | < 1 min |
| **One-time 10-year backfill** | ~176,000 | ~2.5 h at 21/s (minutes if the mirror's 200/s is used) | ~7 h | ~2 h |

**The bottleneck in an update run is finding what is new, not scoring.** Asking EDGAR for each company's filing list costs 4,000 requests (~10 min at SEC's rate limit) just to discover that most firms filed nothing. Faster options:
- **EDGAR daily index** (`/Archives/edgar/daily-index/YYYY/QTRn/form.YYYYMMDD.idx`): one request per day lists every filing. Filter it to the universe's CIKs and to 10-K/10-Q, then fetch only those. **Recommended.** Not implemented yet.
- **sec-api Query API** with `cik:(…)` lists and a `filedAt` window: ~300 CIKs per query, so ~15 queries. Needs the paid key.

**Storage:** 176k raw filings is ~300 GB. Raw HTML does not need to be kept, because the mirror can re-serve it. Keep the extracted sections instead (~5–10% of the size), since next year's comparison needs them.

## 3. Update loop: quiet unless something changed

```
for each new filing in universe since last run:
    if accession already scored with current method_version: skip   (idempotent)
    fetch -> parse -> sections
    if sha256(section) == sha256(comparison section): mark "unchanged", no flag
    else score vs comparable prior (10-K vs prior 10-K; 10-Q vs same quarter last year)
    raise a flag only if a rule fires (below)
```

Flag rules (proposed defaults, to be tuned once a broad sample exists):
- **Accounting:**
  - any `new` non-boilerplate change sentence: geographic attribution, segment, principle, estimate, or error correction
  - `geo_basis_shift`
- **Risk or MD&A:** the risk-factor or MD&A score falls in the bottom quintile of the same period's cross-section (LP's "changers"), **and** `format_change` is empty, **and** the comparison is not `missing`.
- **Nothing else raises a flag.** Unchanged sections, format switches and missing sections are recorded but stay silent.

## 4. What to log (and what not to)

Log enough to (a) reproduce any score, (b) serve as next year's comparison, and (c) audit why a flag fired. Do not log what can be recomputed cheaply.

| Table | One row per | Fields | Why |
|---|---|---|---|
| `filings` | accession | cik, company, form, filed, period, source (`secapi`/`edgar`/other country), doc_url, raw_sha256, fetched_at | Registry; tells the next run what has been seen |
| `sections` | accession × section | text (compressed), sha256, status (`ok`/`too_short`/`missing`), format (`full`/`reference`), parser_version | The comparison base for next year; skips recomputation when the hash is unchanged |
| `scores` | accession × unit × method_version | compared_to accession, cosine, jaccard, minedit, simple_c, words_old/new, missing, format_change, n_added, n_removed | The numbers; method_version lets an algorithm change coexist with old scores |
| `panel_scores` | accession × unit × period × method_version | sim_simple, bt_score, quintile | Cross-sectional; recomputed per period after each run |
| `findings` | accession × sentence | category, boilerplate, new, sentence, bases | Audit trail for accounting flags |
| `flags` | accession × rule | rule, value, created_at, run_id, status (open/reviewed/dismissed) | The only table anyone needs to watch |
| `runs` | run | run_id, started/finished, universe size, new filings, unchanged, scored, errors (accession → message), code/parser/method versions | Operations and debugging |

**Not logged:** raw HTML (re-fetchable); full added/removed paragraph lists for every filing (keep the top 15 in `scores`, or recompute from `sections` when a flag is reviewed); per-run intermediate files.

**Versioning:**
- `parser_version` (already in `edgar.py`) and `method_version` (to add in `similarity.py`) go on every row.
- Changing either one triggers recomputation from the stored `sections` or the cached HTML, not a re-download.

## 5. Going global

Today's coverage is **SEC filers only**. That includes foreign private issuers that file 20-F or 40-F on EDGAR, which the pipeline does not yet request (only 10-K/10-Q).

What generalises and what does not:
- **The document store and scoring are source-agnostic.** A new country is a new adapter that returns the same `Filing` record and the document text; `edgar.fetch_document` is already split by backend.
- **The similarity measures are language-agnostic, but tokenisation is not.**
  - `tokens()` keeps `[a-z]+`, which is English only.
  - CJK languages need word segmentation: Japanese (e.g. MeCab/SudachiPy), Chinese (e.g. jieba), Korean (Okt/Mecab-ko).
  - Accented Latin scripts need Unicode-aware tokens.
- **Section splitting is market-specific.** The "Item 1A / Item 7" headings exist only in US forms. The MD&A equivalents are:
  - UK: the Strategic Report
  - EU: the management report under ESEF
  - Japan: Yuho Part 1, Section 2, "経営者による財政状態、経営成績及びキャッシュ・フローの状況の分析"
  - Korea: DART's business report, "이사의 경영진단 및 분석의견"
  - Canada: MD&A filed as a separate document on SEDAR+
- **Likely primary sources, each to be checked for API terms and bulk access:**
  - Japan: EDINET (official API)
  - Korea: DART (OpenDART API)
  - Canada: SEDAR+
  - UK: FCA National Storage Mechanism or Companies House
  - EU: ESEF filings (filings.xbrl.org)
  - Australia: ASX announcements
  - India: BSE/NSE
  - China: CNINFO

  A commercial aggregator may be cheaper than maintaining many scrapers.
- **The literature grounding (Lazy Prices etc.) is US-based.** Thresholds and quintile behaviour should be re-validated per market rather than assumed.
