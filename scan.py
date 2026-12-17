#!/usr/bin/env python3
"""
Accounting / risk change scanner (EDGAR backend).

Two entry points:

  screen   Wide net: EDGAR full-text search over ALL filers for change language,
           e.g. python3 scan.py screen '"billing location" previously' --start 2020-01-01

  company  Deep scan of specific companies over time (CIKs work for delisted firms):
           python3 scan.py company 1045810 320193 --start 2024-01-01 --end 2025-12-31

For each 10-K/10-Q the company scan records:
  - sentence-level accounting-change findings (detectors.classify_sentences)
  - the stated geographic-attribution basis and whether it shifted vs the prior filing
  - risk-factor and MD&A comparison against the comparable prior filing
    (10-K vs prior 10-K; 10-Q vs same quarter one year earlier, per Lazy Prices)
  - explicit extraction status, so a parse failure is never read as "no change"

Outputs: <out>.json (full detail) and <out>.csv (one row per filing).
"""

import argparse
import os
import time
from concurrent.futures import ProcessPoolExecutor
import csv
import json
import sys
from datetime import date, timedelta

import detectors
import edgar
import panel
import similarity

SECTIONS = ("risk_factors", "mdna")
FULL_REPRINT_WORDS = 5000
CORE_BASES = {"billing_location", "ship_to_location", "customer_headquarters", "seller_location"}


def _d(s):
    return date.fromisoformat(s)


def comparable_prior(filing, history):
    """10-K -> previous 10-K. 10-Q -> 10-Q whose period ended ~1 year earlier."""
    if not filing.period:
        return None
    p = _d(filing.period)
    best = None
    for h in history:
        if h.form != filing.form or not h.period or h.filed >= filing.filed:
            continue
        gap = (p - _d(h.period)).days
        if 330 <= gap <= 400 and (best is None or h.filed > best.filed):
            best = h
    return best


def _summarise_cmp(c, keep=15):
    return {k: (v[:keep] if isinstance(v, list) else v) for k, v in c.items()} | {
        "n_added": len(c["added"]), "n_removed": len(c["removed"])}


MEASURES = ("cosine", "jaccard", "minedit", "simple_c", "sim_simple", "bt_score", "words_new",
            "n_added", "n_removed", "format_change")


def scan_company(cik, start, end, verbose=True, forms=("10-K", "10-Q")):
    # Fetch an extra ~14 months of history so early filings have a comparison base.
    lookback = (_d(start) - timedelta(days=430)).isoformat() if start else None
    filings = edgar.company_filings(cik, forms=forms, start=lookback, end=end)
    texts, secs = {}, {}

    def load(f):
        if f.accession not in texts:
            try:
                texts[f.accession] = edgar.document_text(f)
                secs[f.accession] = edgar.split_sections(texts[f.accession], form=f.form)
            except Exception as e:                      # record, don't hide
                texts[f.accession], secs[f.accession] = None, {"error": str(e)}
        return texts[f.accession], secs[f.accession]

    results, prev_bases, seen = [], None, []
    for f in filings:
        in_window = (not start or f.filed >= start)
        pending = []
        text, sec = load(f)
        if text is None:
            if in_window:
                results.append({"cik": f.cik, "company": f.company, "form": f.form, "filed": f.filed,
                                "period": f.period, "url": f.url, "status": "download_or_parse_error",
                                "error": sec.get("error")})
            continue

        findings = detectors.classify_sentences(text)
        # A finding is "new" only if no similar sentence appeared in an earlier filing, so a
        # change is counted once, when first disclosed, not in every later filing that repeats it.
        for x in findings:
            if x["boilerplate"]:
                continue
            toks = set(similarity.tokens(x["sentence"]))
            x["new"] = not any(len(toks & p) / (len(toks | p) or 1) >= 0.7 for p in seen)
            pending.append(toks)
        # Stated basis = bases named in basis statements (not in sentences describing the
        # old method). Only the core bases count; "end customer" appears in caveats and
        # "customer location" is generic, used only when nothing more specific is named.
        named = {b for x in findings if x["category"] == "geographic_attribution_basis" for b in x["bases"]}
        core = named & CORE_BASES
        stated = sorted(core or (named & {"customer_location"}))
        # A shift needs a specific basis (billing, ship-to, headquarters, seller entity) on
        # both sides: generic "location of customers" vs "domicile of customers" is a
        # wording change, not a method change (SAP 2015, Infosys 2020 20-Fs).
        basis_shift = bool(prev_bases and stated and set(stated) <= CORE_BASES
                           and set(prev_bases) <= CORE_BASES and set(stated) != set(prev_bases))
        if stated:
            prior_stated, prev_bases = prev_bases, stated
        else:
            prior_stated = prev_bases
        seen.extend(pending)

        if not in_window:
            continue

        row = {"cik": f.cik, "company": f.company, "form": f.form, "filed": f.filed, "period": f.period,
               "url": f.url, "status": "ok", "doc_chars": len(text),
               "findings": [x for x in findings if not x["boilerplate"]],
               "boilerplate_counts": {}, "geo_basis": stated, "geo_basis_prior": prior_stated,
               "geo_basis_shift": basis_shift, "sections": {}, "comparison": {}}
        for x in findings:
            if x["boilerplate"]:
                row["boilerplate_counts"][x["category"]] = row["boilerplate_counts"].get(x["category"], 0) + 1

        prior = comparable_prior(f, filings)
        row["compared_to"] = prior.filed if prior else None
        if prior is not None:
            ptext, _ = load(prior)
            if ptext is not None:            # whole-document comparison (LP headline unit)
                row["comparison"]["document"] = similarity.compare_texts(ptext, text, company=f.company)
        for name in SECTIONS:
            s = sec[name]
            row["sections"][name] = {"status": s.status, "chars": len(s.text), "method": s.method,
                                     "format": s.format if s.text else ""}
            if prior is None:
                continue
            _, psec = load(prior)
            if "error" in psec:
                continue
            ps = psec[name]
            if s.status == "ok" and ps.status == "ok":
                row["comparison"][name] = _summarise_cmp(
                    detectors.compare_sections(ps.text, s.text, company=f.company))
                # Flag format switches (full text vs "refer to the 10-K") so the score is not
                # read as a change in risk; the score itself is left as the paper defines it.
                cmp = row["comparison"][name]
                small, big = sorted([cmp["words_old"], cmp["words_new"]])
                if ps.format != s.format:
                    cmp["format_change"] = f"{ps.format}->{s.format}"
                elif big >= FULL_REPRINT_WORDS and small / big < 0.25:
                    # same deferral wording, but one filing reprints the full section
                    # (e.g. Apple 10-Q Jan 2019: 8,271 words vs Jan 2020: 393). The size
                    # floor keeps real expansions, such as NVIDIA adding COVID-19 risks in
                    # May 2020 (566 -> 2,626 words), from being flagged.
                    cmp["format_change"] = f"length {cmp['words_old']}->{cmp['words_new']}"
                else:
                    cmp["format_change"] = ""
            else:
                row["comparison"][name] = {"skipped": f"current={s.status}, prior={ps.status}"}
        results.append(row)

        if verbose:
            cats = sorted({x["category"] for x in row["findings"] if x.get("new")})
            rf = row["comparison"].get("risk_factors", {})
            print(f"  {f.form:5} {f.filed}  findings={cats or '-'}"
                  f"{'  GEO-BASIS-SHIFT ' + str(prior_stated) + '->' + str(stated) if basis_shift else ''}"
                  f"  rf_cos={rf.get('cosine', rf.get('skipped', '-'))} +{rf.get('n_added', '')}/-{rf.get('n_removed', '')}",
                  flush=True)
    return results


def apply_panel_steps(results):
    """Cross-sectional steps (panel.py) per comparison unit, over all filings passed in."""
    for unit in ("document",) + SECTIONS:
        rows = [r["comparison"][unit] | {"filed": r["filed"]} for r in results
                if r.get("status") == "ok" and "cosine" in r.get("comparison", {}).get(unit, {})]
        panel.simple_similarity(rows)
        panel.length_adjusted(rows)
        for r_out, r in zip([r for r in results if r.get("status") == "ok"
                             and "cosine" in r.get("comparison", {}).get(unit, {})], rows):
            r_out["comparison"][unit]["sim_simple"] = r["sim_simple"]
            if "bt_score" in r:
                r_out["comparison"][unit]["bt_score"] = r["bt_score"]


def _scan_quiet(args):
    cik, start, end, forms = args
    return scan_company(cik, start, end, verbose=False, forms=forms)


def scan_many(ciks, start, end, workers=None, forms=("10-K", "10-Q")):
    """Stage 1: list and download every needed filing (threads, I/O bound).
    Stage 2: parse and score companies in parallel processes (CPU bound)."""
    t0 = time.time()
    lookback = (_d(start) - timedelta(days=430)).isoformat() if start else None
    filings = [f for cik in ciks for f in edgar.company_filings(cik, forms=forms, start=lookback, end=end)]
    fetched = edgar.prefetch(filings)
    t1 = time.time()
    print(f"stage 1: {len(filings)} filings listed, {fetched['requested']} downloaded "
          f"({len(fetched['errors'])} errors) via {edgar.doc_source()} in {t1 - t0:.1f}s", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=workers or 1) as ex:
        for cik, rows in zip(ciks, ex.map(_scan_quiet, [(c, start, end, tuple(forms)) for c in ciks])):
            results += rows
    print(f"stage 2: scored {len(results)} filings from {len(ciks)} companies in "
          f"{time.time() - t1:.1f}s", flush=True)
    return results


def write_outputs(results, out):
    apply_panel_steps(results)
    with open(out + ".json", "w") as fh:
        json.dump(results, fh, indent=1, default=str)
    cats = ["geographic_attribution_change", "geographic_presentation_recast", "segment_change",
            "accounting_principle_change", "estimate_change", "error_correction"]
    units = ("document",) + SECTIONS
    head = ["cik", "company", "form", "filed", "period", "status", "compared_to", *cats,
            "geo_basis", "geo_basis_prior", "geo_basis_shift"]
    for u in units:
        if u != "document":
            head.append(f"{u}_status")
        head += [f"{u}_{m}" for m in MEASURES if not (u == "document" and m.startswith("n_"))]
    head.append("url")
    with open(out + ".csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        for r in results:
            if r["status"] != "ok":
                w.writerow([r["cik"], r["company"], r["form"], r["filed"], r["period"], r["status"]]
                           + [""] * (len(head) - 7) + [r["url"]])
                continue
            n = {c: sum(1 for x in r["findings"] if x["category"] == c and x.get("new")) for c in cats}
            row = [r["cik"], r["company"], r["form"], r["filed"], r["period"], "ok", r["compared_to"],
                   *[n[c] for c in cats], "|".join(r["geo_basis"]), "|".join(r["geo_basis_prior"] or []),
                   r["geo_basis_shift"]]
            for u in units:
                c = r["comparison"].get(u, {})
                if u != "document":
                    row.append(r["sections"][u]["status"])
                row += [c.get(m, "") for m in MEASURES if not (u == "document" and m.startswith("n_"))]
            w.writerow(row + [r["url"]])
    print(f"\nwrote {out}.json and {out}.csv ({len(results)} filings)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("screen")
    s.add_argument("query")
    s.add_argument("--start"); s.add_argument("--end")
    s.add_argument("--max", type=int, default=500)
    s.add_argument("--out", default="screen_results")
    c = sub.add_parser("company")
    c.add_argument("ciks", nargs="+", type=int)
    c.add_argument("--start"); c.add_argument("--end")
    c.add_argument("--out", default="company_scan")
    c.add_argument("--forms", default="10-K,10-Q", help="comma-separated, e.g. 20-F")
    c.add_argument("--workers", type=int, default=os.cpu_count(), help="parallel processes for scoring")
    a = ap.parse_args()

    if a.cmd == "screen":
        hits = edgar.full_text_search(a.query, start=a.start, end=a.end, max_hits=a.max)
        with open(a.out + ".csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["cik", "company", "form", "filed", "period", "url"])
            for h in hits:
                w.writerow([h.cik, h.company, h.form, h.filed, h.period, h.filing().url])
        print(f"{len(hits)} filings from {len({h.cik for h in hits})} companies -> {a.out}.csv")
    else:
        results = scan_many(a.ciks, a.start, a.end, workers=a.workers, forms=tuple(a.forms.split(",")))
        write_outputs(results, a.out)


if __name__ == "__main__":
    sys.exit(main())
