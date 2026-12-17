# Accounting & risk change scanner (EDGAR)

Documents come from the sec-api.io EDGAR mirror (200 requests/s) when `SEC_API_KEY` is set, otherwise from www.sec.gov (10 requests/s). Filing lists come from EDGAR's free submissions API by default, or from the sec-api Query API with `SEC_LIST_SOURCE=secapi` (needs a paid key). Delisted filers are covered either way. Speed, update design, logging and global expansion: [PIPELINE_DESIGN.md](PIPELINE_DESIGN.md).

Design choices are tied to published research in [LITERATURE.md](LITERATURE.md).

## Setup

```bash
pip install -r requirements.txt
echo 'SEC_USER_AGENT=Your Name your.email@example.com' >> .env   # SEC requires a contact User-Agent
echo 'SEC_API_KEY=...' >> .env                                    # optional: sec-api mirror for documents
# optional: SEC_DOC_SOURCE=secapi|edgar, SEC_LIST_SOURCE=edgar|secapi
```

`.env` is gitignored. Downloads are cached in `cache/`, also gitignored, so re-runs don't hit SEC again.

## Two stages

**1. Screen: a wide net across all filers.** This uses EDGAR full-text search, which covers filings from 2001 onward.

```bash
python3 scan.py screen '"billing location" previously' --start 2015-01-01 --end 2025-12-31 --out screen
```

Full-text search matches the words anywhere in a filing, so use narrow phrases. Pairing generic words (`"geographic" "headquarters" "previously"`) returns 1,000+ companies.

**2. Company scan: depth over time.** This works by CIK, including delisted companies.

```bash
python3 scan.py company 1045810 320193 --start 2024-01-01 --end 2025-12-31 --out validation/example
```

## What each filing gets (CSV row and JSON detail)

**Accounting-change sentences.** These are classified over the whole document, not just Item 8. Financial statements are often elsewhere: Part IV F-pages, Exhibit 13, or 10-Ks laid out as a cross-reference index.

| Category | Meaning |
|---|---|
| `geographic_attribution_change` | A statement of the geographic revenue basis together with change language ("previously…", "recast", "changed…basis") |
| `geographic_presentation_recast` | Geographic revenue regrouped or recast without a stated basis |
| `segment_change` | Segment reorganization, realignment or recast |
| `accounting_principle_change` | Change in accounting principle; "preferable" (ASC 250) |
| `estimate_change` | Change in accounting estimate, including useful lives |
| `error_correction` | Immaterial error, revision of previously issued statements, out-of-period adjustment |
| `mandatory_adoption`, `conforming_reclassification` | Counted separately as boilerplate |

**Geographic basis tracking.** The stated basis (billing, ship-to, headquarters, seller entity) is recorded for each filing. `geo_basis_shift` flags a change from the previous filing, even if the filing never says "previously".

**Section comparison.** Risk factors and MD&A are compared with the comparable prior filing: 10-K vs prior 10-K, and 10-Q vs the same quarter a year earlier. The whole document is compared too (the Lazy Prices headline unit). Output includes the four Lazy Prices measures (cosine, Jaccard, minimum edit, simple), an optional Brown & Tucker length-adjusted score, and the added and removed paragraphs. See `similarity.py` and LITERATURE.md for how each follows the papers.

**Explicit statuses.** Statuses are `ok`, `too_short`, `missing` and `download_or_parse_error`. A parse failure is never reported as "no change". Many 10-Qs just say "no material changes" in Item 1A, which shows up as `too_short`; Filzen (2015) treats that as the baseline.

## Validation

See [VALIDATION.md](VALIDATION.md):

- NVIDIA's change is detected in the correct filing.
- The screen found 3 previously unknown geographic-attribution changes (Thoughtworks, Dynatrace, Organon).
- On 60 control filings, all 7 flagged events are real changes.

## Known limitations

- Risk factors are matched by paragraph, not by heading-delimited factor, because formatting is lost in text conversion. A heavily rewritten factor appears as added + removed.
- Similarity is not yet length-adjusted or ranked within each period (see LITERATURE.md, next steps).
- Some idiosyncratic 10-K layouts still fail section splitting. GE's MD&A, for example, comes back `too_short`. Sentence classification is unaffected because it runs on the whole document.
- Foreign private issuers (20-F/6-K) aren't included yet.
- Recall is not yet measured (see VALIDATION.md).
