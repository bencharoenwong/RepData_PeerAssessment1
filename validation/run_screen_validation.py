"""Classify the earliest screen hit per company; write the flagged change sentences for manual review."""
import json, sys
sys.path.insert(0, ".")
import edgar, detectors

qs = ['"billing location" previously', '"ship-to location" previously', '"revenue by geographic" "previously" "recast"']
first = {}
for q in qs:
    for h in edgar.full_text_search(q, start="2015-01-01", end="2025-12-31", max_hits=3000):
        if h.cik not in first or h.filed < first[h.cik].filed:
            first[h.cik] = h
print(len(first), "companies", flush=True)
rows = []
for i, h in enumerate(sorted(first.values(), key=lambda h: h.filed)):
    f = h.filing()
    try:
        found = detectors.classify_sentences(edgar.document_text(f))
    except Exception as e:
        rows.append({"cik": f.cik, "company": f.company, "filed": f.filed, "form": f.form, "error": str(e)}); continue
    ch = [x for x in found if x["category"] == "geographic_attribution_change"]
    rows.append({"cik": f.cik, "company": f.company, "filed": f.filed, "form": f.form, "url": f.url,
                 "n_change": len(ch), "change_sentences": [x["context"] for x in ch],
                 "basis": sorted({b for x in found if x["category"] == "geographic_attribution_basis" for b in x["bases"]})})
    if i % 25 == 0: print(i, flush=True)
json.dump(rows, open("validation/screen_validation.json", "w"), indent=1)
flag = [r for r in rows if r.get("n_change")]
print(f"done: {len(rows)} filings, {len(flag)} flagged as geographic_attribution_change, "
      f"{sum(1 for r in rows if 'error' in r)} errors")
