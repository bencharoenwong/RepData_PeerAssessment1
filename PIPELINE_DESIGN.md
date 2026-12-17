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

## 5. Non-US firms

### What a quick probe showed (TSMC, ASML, Toyota: 20-F filers on EDGAR)

- **Downloading works unchanged.** Every 20-F was fetched and parsed.
- **Section finding fails:**
  - **MD&A equivalent:** the 20-F's is Item 5, "Operating and Financial Review and Prospects", which the splitter found for none of the three.
  - **Risk factors** sit under Item 3.D. They were missed for Toyota and mis-cut for TSMC (a 222k-character span runs on past the section).
- **No clean interim comparison:**
  - There is no 10-Q. 6-Ks are a mixed stream: TSMC filed 222 in three years, mostly monthly sales and press releases.
  - Interim reports, where required, are semi-annual in the EU and UK and quarterly in Japan, Korea and Canada.
  - So the reliable like-for-like comparison is **annual vs prior annual**, plus interim vs the same interim a year earlier where a market has one.

### Design principle: one core, plug-ins per market

| Layer | Today (US) | Generalised |
|---|---|---|
| Entity ID | CIK | Internal ID mapped to LEI (GLEIF, free) and ISIN, plus local IDs (CIK, EDINET code, DART corp code, Companies House number). Survives renames, relistings and delistings |
| Filing types | 10-K, 10-Q | Normalised `doc_type`: `annual`, `interim_h1`, `interim_q1..q3`; the local form name is kept alongside |
| Source adapter | EDGAR / sec-api | One adapter per source, returning the same `Filing` record plus the document (HTML, iXBRL, XBRL zip or PDF) |
| Parser | HTML → text (lxml) | Add PDF → text for PDF-only markets (HK, Australia, India and others); iXBRL works as is |
| Section map | "Item 1A", "Item 7" regexes | Per (market, doc_type, language) table of section headings, mapped to normalised sections: `risk`, `mdna`, `accounting_policies`, `segments`. See the table below |
| Tokeniser | English `[a-z]+` | Unicode words for Latin scripts; a word segmenter for Japanese (e.g. SudachiPy), Chinese (jieba) and Korean (Kiwi or Mecab-ko). Measures are unchanged |
| Similarity measures | LP / BT / LRS | Language-agnostic once tokenised. Thresholds and quintiles are computed **within market** (and language), never pooled with US firms |
| Accounting-change detection | English regexes for ASC terms | English IFRS terms added (IAS 8 changes in policy/estimate/prior-period errors, IFRS 8 geographic information). For non-English documents, the cheap similarity screen picks changed paragraphs and only those go to an LLM classifier with a fixed category list. The volume is small because unchanged filings never reach it |
| Comparability | US GAAP only | Record `accounting_framework` (US GAAP, IFRS, J-GAAP, K-IFRS…); compare a firm only with its own history; flag a framework switch as an event in itself |

MD&A and risk equivalents to map (headings to confirm per market, ideally per year, since templates change):

| Market | Annual document | MD&A equivalent | Risk section |
|---|---|---|---|
| Foreign filers on EDGAR | 20-F | Item 5 Operating and Financial Review and Prospects | Item 3.D Risk Factors |
| Canada (EDGAR 40-F / SEDAR+) | AIF + separate MD&A document | The MD&A is its own filing (often an exhibit) | AIF risk factors |
| UK | Annual report (ESEF iXBRL) | Strategic report | Principal risks and uncertainties |
| EU | Annual financial report (ESEF iXBRL) | Management report | Risk section of the management report |
| Japan | Yuho (EDINET) | 経営者による財政状態、経営成績及びキャッシュ・フローの状況の分析 | 事業等のリスク |
| Korea | 사업보고서 (DART) | 이사의 경영진단 및 분석의견 | 위험관리 / 사업의 내용 risk items |

### Sources, in suggested order

1. **20-F and 40-F filers on EDGAR (and the sec-api mirror).** Already reachable, and it covers ~900 large non-US companies (TSMC, ASML, Toyota, Shell, Sony…), in English. Needs only form types and a section map. **Do this first.**
2. **Japan (EDINET API v2)** and **Korea (OpenDART)**: official APIs with free keys, structured documents, quarterly or half-year interims. Need tokenisers for Japanese and Korean.
3. **UK and EU ESEF** (filings.xbrl.org, the FCA National Storage Mechanism): iXHTML that the current parser handles; English for most UK and many large EU filers. Annual only in practice.
4. **Canada (SEDAR+)**: MD&A is a separate filing. Check the access terms first.
5. **PDF-only markets** (HK, Australia, India, China): the heaviest parsing work. A commercial aggregator may be cheaper than scrapers.

Before building any adapter, check each source's terms of use and rate limits. Some allow API use but restrict bulk redistribution.

### What changes in the update loop and the logs

- `filings` gains `market`, `doc_type`, `language`, `accounting_framework`, `entity_id` (with LEI/ISIN) and `local_form`.
- The comparable-prior rule becomes **same entity, same doc_type, fiscal period one year earlier**. It generalises the current 10-K/10-Q rule.
- The daily discovery step becomes one feed per source: EDGAR daily index, EDINET's daily document list, DART's daily list, and so on. Each run logs which sources ran and whether they lag.
- **Panel ranks (quintiles, length adjustment) run within market and language.** Raw similarity is not comparable across languages, document lengths or reporting templates.

### Research caveat

The literature this pipeline is built on (Lazy Prices, Brown & Tucker, Lyle et al.) is US-based. Whether "changers underperform" or whether the 85% matching threshold transfers to other markets, languages and reporting regimes is an empirical question. Re-validate per market on a labelled sample before using the flags for anything beyond screening.
