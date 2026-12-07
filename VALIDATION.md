# Validation results

Every check below was run against live EDGAR data in December 2026. I read each flagged sentence myself before calling it a true or false positive.

## 1. Known positive: NVIDIA (CIK 1045810), filings from Aug 2024 to Nov 2025

| Filed | Form | geographic change found? | basis shift |
|---|---|---|---|
| 2024-08-28 → 2025-08-27 (5 filings) | 10-Q/10-K | no | none (billing location throughout) |
| **2025-11-19** | 10-Q | **yes**: "Previously, revenue by geographic area was reported based on the billing location…" | **billing_location → customer_headquarters** |

This also corrects an earlier claim of mine: the change was first disclosed in the November 2025 10-Q, not in May 2025.

## 2. Wide-net screen: EDGAR full-text search, 2015–2025

I ran three narrow queries: `"billing location" previously`, `"ship-to location" previously`, and `"revenue by geographic" "previously" "recast"`. Between them they matched 277 companies. I classified each company's earliest matching filing.

**Flagged correctly (true positives found by the screen):**
- **Thoughtworks** (10-Q, 2024-05-07): moved revenue attribution from billing location to contracting location; historical amounts recast.
- **Dynatrace** (10-Q, 2025-08-06): moved from the location of its own contracting entity to the customer's location, effective April 1, 2025; prior periods recast.
- **Organon** (10-Q, 2022-05-06): prior-period sales by geographic area recast. The first version missed this; the `geographic_presentation_recast` category now catches it.

**False positive, now fixed:**
- **DURECT** (10-K, 2021): "previously" came from the following sentence, which is about inventory. Neighbouring sentences now count only when they are themselves about geography, revenue or the attribution basis.

**Screen limitation:** only the *earliest* hit per company was classified. A company whose change came after its first hit is missed; NVIDIA itself is missed this way. Estimating recall properly means classifying every hit (about 2,000 filings, roughly an hour). That hasn't been done yet.

## 3. False-positive check: 10 large controls, Jun 2024 to Dec 2025 (60 filings)

AAPL, MSFT, INTC, GE, BAC, JPM, KO, AMD, JNJ, CAT.

**Before** marking each finding as new or repeated, the controls produced 43 non-boilerplate sentences. Most described real changes, but:
- about 5 were generic policy wording or table labels;
- many repeated the same change in later filings.

**After** counting each change once (when first disclosed) and filtering generic wording, 7 events were flagged. All 7 are real:

| Company | Filed | Event |
|---|---|---|
| Microsoft | 2024-10-30 | FY2025 segment recast |
| Intel | 2025-04-25 | NEX folded into CCG/DCAI; segment reporting changed |
| GE | 2024-07-23 | Segment reporting change and recast; severance-reserve estimate change (GE Vernova separation) |
| JPMorgan | 2024-08-02 | CIB and Commercial Banking combined into one segment |
| JPMorgan | 2025-08-05 | Follow-on reclassification after that reorganization |
| Coca-Cola | 2025-05-01 | Operating segments recast |

No geographic-attribution change was flagged in any control. That's consistent with how rare such changes are, but 10 companies can't establish a rate.

### Risk-factor comparisons

The lowest similarity scores among the controls point to real disclosure changes:
- **Apple** 10-Q 2025-05-02 vs 2024-05-03 (cosine 0.73): new risk factors on tariffs, trade disputes and geopolitical tension.
- **Intel** 10-Q 2025-07-24 vs 2024-08-02 (cosine 0.39): new risk that Intel may pause or abandon its 14A process node without an external foundry customer.

**Artifact found and fixed:** JPMorgan's 10-K first scored 0.44 because the firm renamed itself from "JPMorgan Chase" to "JPMorganChase" throughout. The comparison now ignores the filer's own name.

## Not yet validated

- **Recall:** see the screen limitation above.
- **Sample:** the controls are mega-caps. Small caps and pre-2015 filings are untested.
- **Ranking:** similarity scores are not yet ranked within each period, so short 10-Q sections, such as Intel's 234 → 600 words, produce extreme cosines.
- **Section boundaries:** Intel's 2024 10-Q risk-factor section ran into Item 5, so its "removed" list includes executive-severance text.
