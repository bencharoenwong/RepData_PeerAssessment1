# Literature grounding

How the detector's design maps to published research. Compiled with web-search-assisted review. Citations were checked against publisher or index records. Only Lazy Prices and Lyle/Riedl/Siano were read in full text; the rest are summarized from abstracts. Items marked **[unverified]** could not be confirmed.

## 1. Period-over-period text change (risk factors, MD&A)

| Paper | What we take from it |
|---|---|
| Cohen, Malloy & Nguyen (2020), "Lazy Prices," *Journal of Finance* 75(3):1371–1415, [doi:10.1111/jofi.12885](https://doi.org/10.1111/jofi.12885) | **Comparison design:** each 10-K against the prior 10-K, and each 10-Q against the same quarter a year earlier, section by section. **Measures:** cosine, Jaccard, edit-distance and "simple" similarity on word vectors. **Preprocessing:** tables with >15% numeric characters are dropped. **Findings:** firms that change their reports underperform. Item 1A (risk factors) carries the largest effect, up to 188 bp/month; MD&A carries a much smaller one. Markets are slow to react. |
| Brown & Tucker (2011), *Journal of Accounting Research* 49(2):309–346, [doi:10.1111/j.1475-679X.2010.00396.x](https://doi.org/10.1111/j.1475-679X.2010.00396.x) | **MD&A changes:** year-over-year MD&A modification scores rise with economic change, and price reactions rise with the score. Raw cosine similarity depends on document length; their exact length adjustment is **[unverified]**. |
| Lyle, Riedl & Siano (2023), *The Accounting Review*, [doi:10.2308/TAR-2021-0174](https://doi.org/10.2308/TAR-2021-0174) | **Added and removed risk factors:** individual risk factors are fuzzy-matched to the prior year at 85% similarity. Unmatched factors count as added or removed, and the counts carry information beyond word-count measures. |
| Campbell et al. (2014), *Review of Accounting Studies* 19(1):396–455, [doi:10.1007/s11142-013-9258-3](https://doi.org/10.1007/s11142-013-9258-3) | **Risk factors aren't just boilerplate:** they reflect the risks firms actually face and are priced. |
| Kravet & Muslu (2013), *Review of Accounting Studies* 18(4):1088–1122, [doi:10.1007/s11142-013-9228-9](https://doi.org/10.1007/s11142-013-9228-9) | **Investor perception:** increases in risk disclosure raise investors' risk perceptions. |
| Hope, Hu & Lu (2016), *Review of Accounting Studies* 21(4):1005–1045, [doi:10.1007/s11142-016-9371-1](https://doi.org/10.1007/s11142-016-9371-1) | **Specificity:** specific risk disclosures (names, places, amounts) are more informative, so added text should be weighted by specificity. |
| Dyer, Lang & Stice-Lawrence (2017), *Journal of Accounting and Economics* 64(2–3):221–245, [doi:10.1016/j.jacceco.2017.07.002](https://doi.org/10.1016/j.jacceco.2017.07.002) | **Rule-driven growth:** 10-K length growth comes mostly from new rules (risk factors, fair value, internal control). Changes many filers make at once are regime shifts, not firm news. |
| Filzen (2015), *Accounting Horizons* 29(4):887–916, [doi:10.2308/acch-51175](https://doi.org/10.2308/acch-51175) | **10-Q updates:** updating risk factors in a 10-Q predicts lower returns. A 10-Q that says "no material changes" is therefore a meaningful baseline, not a parse failure. |
| Loughran & McDonald (2011, *JF* 66(1):35–65, [doi:10.1111/j.1540-6261.2010.01625.x](https://doi.org/10.1111/j.1540-6261.2010.01625.x); 2016, *JAR* 54(4):1187–1230, [doi:10.1111/1475-679X.12123](https://doi.org/10.1111/1475-679X.12123)) | **Tone and parsing:** finance-specific word lists (negative, uncertainty, litigious) for characterizing what changed, plus a survey of parsing pitfalls. |

## 2. Segment / geographic presentation and accounting changes

| Paper | What we take from it |
|---|---|
| Berger & Hann (2003), *JAR* 41(2):163–223, doi:10.1111/1475-679X.00100; Berger & Hann (2007), *TAR* 82(4):869–906, doi:10.2308/accr.2007.82.4.869 | **Why segments are hidden:** SFAS 131 brought out previously hidden segment information, and markets responded. Firms hide underperforming segments (agency motive). When prior periods are recast, the gap between the old and new versions of the same period is the information. |
| Hope & Thomas (2008), *JAR* 46(3):591–626, doi:10.1111/j.1475-679X.2008.00289.x; Akamah, Hope & Thomas (2018), *JIBS* 49(1):49–69, [doi:10.1057/s41267-017-0084-x](https://doi.org/10.1057/s41267-017-0084-x) | **Geographic aggregation:** firms that stop disclosing geographic earnings behave in ways consistent with empire building, and tax-haven firms aggregate geography more coarsely. Coarser geography is a red flag. |
| Bens, Berger & Monahan (2011), *TAR* 86(2):417–449 (DOI **[unverified]**); Botosan & Stanford (2005), *TAR* 80(3):751–771 | **Motives:** both agency and proprietary costs drive segment aggregation. |
| Cho (2015), *JAR* 53(4):669–723, doi:10.1111/1475-679X.12089 | **Benefits:** firms that make their segment definitions more transparent allocate capital better internally. |
| Mangeney, Moldovan, Filip & André (2026), SSRN 6380459 **[partly verified]** | **Silent reshuffles:** firms reshuffle what sits inside segments without changing segment names and rarely explain it. A check based on names alone will miss this. |
| Hennes, Leone & Miller (2008), *TAR* 83(6):1487–1520, doi:10.2308/accr.2008.83.6.1487 | **Errors vs irregularities:** restatements caused by irregularities draw far worse market reactions than error corrections, so restatements shouldn't be pooled. |
| Choudhary, Merkley & Schipper (2021), *CAR* 38(4):2423–2460, doi:10.1111/1911-3846.12713 | **Revisions:** immaterial error corrections ("revisions", "little r") have been rising. They predict later errors and comment letters, and they appear only in 10-K/10-Q text, never in 8-K Item 4.02. |
| Pincus & Wasley (1994), *Accounting Horizons*; ASC 250 | **Base rates:** base rates for accounting-method changes. A voluntary change of principle requires a preferability statement, and the word "preferable" is a strong textual marker. |
| Hoitash & Hoitash (2018), *TAR* 93(1):259–287; Chychyla & Kogan (2015), *JIS* 29(1):37–72 | **XBRL data:** tag counts measure accounting complexity. Use filers' original XBRL rather than vendor-standardized data. |

**No academic literature was found on firms re-attributing geographic revenue specifically** (e.g., Singapore billing hubs and export controls). The NVIDIA case appears to be an open research gap.

## How this maps to the code

Method details were checked against the papers' own method sections: the Lazy Prices accepted manuscript (Mar 2019, Harvard DASH), the published Brown & Tucker article, and the Lyle, Riedl & Siano March 2021 working paper. Each choice is also tagged in `similarity.py` and `panel.py`.

| What | Paper says | Code (`similarity.py`, `panel.py`, `scan.py`) |
|---|---|---|
| Pairs | 10-K vs prior 10-K; 10-Q vs same quarter a year earlier [LP p.14, 16] | Same (`scan.comparable_prior`) |
| Unit | Whole document is the main result; item-level as an extension [LP p.22] | Both: `document`, `risk_factors`, `mdna` |
| Cosine | Raw term-frequency vectors, not tf-idf [LP p.12] | Same |
| Jaccard | Sets of unique words [LP p.13] | Same |
| MinEdit | Word-level minimum edit distance; no normalisation given [LP p.13] | Levenshtein on words, `1 - dist / max(len)` **(our normalisation)** |
| Simple | `c = (adds + deletes + changes) / (size1 + size2)`, `(c_max - c)/c_max`; c_max undefined [LP p.14] | `simple_c` per filing; `sim_simple` uses the panel maximum **(our choice)** |
| Tables | Drop tables with >15% numeric characters [LP p.11]; "numeric" undefined | Whole table blocks with digits / (letters+digits) > 15% **(our definition)**. Prose with numbers is kept |
| Tokens | Words; stop words kept in the baseline [LP p.28]; stemming and numbers not mentioned | Lowercased alphabetic words, stop words kept, no stemming; numbers are not tokens **(our choice)** |
| Length | No adjustment in LP; length is a control | Raw measures. Brown & Tucker adjustment available: OLS of 1 - cosine on length to the 5th power, residual = `bt_score` [BT App. B] |
| BT weighting | tf-idf with Porter stemming [BT §3] | **Not implemented**; BT's length adjustment is applied to the LP cosine |
| Signal | Winsorise 1/99; quintiles from the prior period's cross-section (paper says month in one place, year in another) [LP p.15–16] | `panel.winsorize`, `panel.quintiles(period=...)`. Only meaningful on a broad cross-section |
| Added/removed risk factors | Header-delimited risk factors; average of 3 fuzzy ratios > 85 [LRS fn 17] | Average of rapidfuzz `token_sort_ratio`, `token_set_ratio`, `ratio` > 85 **(library is our choice)**, applied to paragraphs, not header-delimited factors |
| Own-name changes | Not addressed | Extra `cosine_excl_name` / `jaccard_excl_name` variant (JPMorgan "JPMorganChase" rename) |

Fixed in this revision (deviations found in the audit):
- Numeric prose was dropped by a line-level 15% rule. The rule now applies to tables only.
- Section scores used only paragraphs of 12+ words. They now use the full text.
- Stop words were removed. They are now kept, as in the LP baseline.

## Recommended next steps from the literature (not yet implemented)

1. **Rank changes within each period** by percentile rather than using an absolute threshold. Flag market-wide changes, such as new-rule years, separately.
2. **Characterize added risk text** with Loughran-McDonald tone lists and a specificity measure (named entities and numbers).
3. **Use the SEC Financial Statement & Notes datasets** to compare the same XBRL fact (concept × period × axis/member) across filing vintages. A value that changes with no 10-K/A signals a recast, and members appearing or disappearing on a geographic axis signal re-attribution.
4. **Labels for validation:** SEC comment letters (CORRESP/UPLOAD), and Audit Analytics if available.
