"""
Change detectors.

1. classify_sentences(text)       - sentence-level accounting-change language over a
                                    whole filing (geographic attribution, segment,
                                    principle/estimate, error correction, ...).
2. compare_sections(old, new)     - period-over-period comparison of a section
                                    (risk factors, MD&A): similarity scores plus the
                                    paragraphs that were added / removed / modified.

Grounding (see LITERATURE.md):
- Section similarity: see similarity.py, which documents each choice against
  Lazy Prices, Brown & Tucker (2011) and Lyle, Riedl & Siano (2023).
- Change-language categories follow ASC 250 (principle / estimate changes,
  preferability), Choudhary, Merkley & Schipper (2021) on immaterial error
  corrections ("revisions"), and ASC 280-10-50-41 on the basis for attributing
  revenue to countries.
"""

import math
import re
from collections import Counter
from difflib import SequenceMatcher

# ---------------------------------------------------------------- sentences
# Lookbehinds are evaluated just after the period, so they include it.
_ABBREV = (r"(?<!\bU\.S\.)(?<!\bInc\.)(?<!\bNo\.)(?<!\bCo\.)(?<!\bCorp\.)(?<!\bLtd\.)"
           r"(?<!\bvs\.)(?<!\be\.g\.)(?<!\bi\.e\.)")
_SENT_SPLIT = re.compile(_ABBREV + r"(?<=[.;])\s+(?=[A-Z(\"“])|\n+")


def sentences(text):
    for s in _SENT_SPLIT.split(text):
        s = " ".join(s.split())
        if 25 <= len(s) <= 1500:
            yield s


def _rx(p):
    return re.compile(p, re.I)


# Geographic attribution basis (ASC 280-10-50-41 requires disclosing the basis).
GEO_CONTEXT = _rx(r"\b(geograph\w*|countr(y|ies)|region\w*|by location)\b")
GEO_VERB = _rx(r"\b(based (up)?on|attribut\w+|determined (by|based)|designated|allocated|classified|assigned)\b")
GEO_BASIS = {
    "billing_location": _rx(r"\b(billing|bill-to|invoic\w*)\b"),
    "ship_to_location": _rx(r"\b(ship-to|shipping|shipped|ships? to|delivery|delivered|destination)\b"),
    "customer_headquarters": _rx(r"\b(headquarter\w*|domicile\w*|principal place of business)\b"),
    "customer_location": _rx(r"\blocation of (the |our |its )?(end )?customers?\b|\bcustomers?['’]? (physical )?location\b"),
    "seller_location": _rx(r"\blocation of (the |our )?(selling|legal) entit\w+\b|\bentity (that )?(recorded|recognized)\b"),
    "end_customer": _rx(r"\bend[- ]customers?\b"),
}

CHANGE_MARKER = _rx(
    r"\bpreviously\b|\bprior to (this|the) change\b|\bformerly\b"
    r"|\bchang(e|ed|ing)\b.{0,60}\b(method\w*|basis|presentation|approach|attribution|definition)\b"
    r"|\b(method\w*|basis|presentation|approach)\b.{0,40}\bchang(e|ed)\b"
    r"|\brecast\b|\bretrospective(ly)?\b|\brevised\b.{0,40}\b(prior|previously)\b"
    r"|\bconform to (the )?current (period|year)\b|\beffective (as of |beginning )\w+")

REVENUE_ATTR = _rx(r"\b(revenue|sales)\b.{0,80}\b(geograph\w*|countr(y|ies)|region\w*|area)\b"
                   r"|\bprior period\b|\bhistorical amounts\b")

PATTERNS = [
    # (category, regex, boilerplate?)  -- first match wins, order matters
    # Geographic presentation recast without a stated basis (e.g. regrouped regions):
    # "prior period sales by geographic area have been recast"
    ("geographic_presentation_recast",
     _rx(r"\b(revenue|sales)\b.{0,60}\b(geograph\w*|by (country|region)|regions?)\b.{0,80}\b(recast|reclassified|revised|restated)\b"
         r"|\b(recast|reclassified|revised|restated)\b.{0,80}\b(revenue|sales)\b.{0,40}\b(by )?(geograph\w*|country|region)"), False),
    ("error_correction",
     _rx(r"\b(immaterial (error|misstatement)s?|out[- ]of[- ]period adjustment|revision of (the )?previously issued"
         r"|restate(d|ment) (of )?(our |the )?previously issued|error in (the |our )?previously (issued|reported)"
         r"|previously issued financial statements (should|can) no longer be relied)\b"), False),
    ("accounting_principle_change",
     _rx(r"\b(change in accounting principle|preferab(le|ility)|changed (our|its) (method|accounting policy)"
         r"|voluntar(y|ily) chang\w+ (in|to) (our |its )?(accounting|method))\b"), False),
    ("estimate_change",
     _rx(r"\b(change in (accounting )?estimate|changed? (the )?(estimated )?useful li(fe|ves)"
         r"|revised (our |its )?estimate of the useful)\b"), False),
    ("segment_change",
     _rx(r"\b(segment\w*)\b.{0,80}\b(reorganiz\w+|realign\w+|recast|re-cast|chang\w+ (in|to) (our |its |the )?(reportable )?segment"
         r"|new (reportable )?segment|no longer (a )?(separate|reportable)|resegment\w*)\b"
         r"|\b(reorganiz\w+|realign\w+)\b.{0,80}\bsegment\w*\b"), False),
    ("mandatory_adoption",
     _rx(r"\b(adopted|adoption of)\b.{0,60}\b(ASU|Accounting Standards Update|ASC \d{3})\b"), True),
    ("conforming_reclassification",
     _rx(r"\breclassifi\w+\b.{0,80}\bconform\b|\bconform\b.{0,80}\bcurrent (period|year)['’]?s? presentation\b"), True),
]


# Generic policy wording that mentions a change category without reporting one
# ("we reevaluate reporting units ... upon reorganization", "to evaluate if a change in
# estimate is necessary"), and short table labels such as "Cumulative effect of a change
# in accounting principle(a)".
_GENERIC = _rx(r"\b(annually or when|when triggered|as applicable|to evaluate (if|whether)|whether a change"
               r"|is recognized in the (quarter|period) in which|not impacted by the|in the event (of|that)"
               r"|if (a|any) (change|reorganization))\b"
               # conditional policy text: "If the actual amounts ... differ ..., the differences
               # will be recorded ... as a change in accounting estimate" (TSMC 20-F)
               r"|\bif (the )?actual\b.{0,160}\bchange in (accounting )?estimate"
               r"|\bwill be (recorded|accounted for|treated|recognized)\b.{0,60}\bas a change in (accounting )?estimate")

# Negated statements: "did not result in restatement of previously issued financial
# statements" (Infosys 20-F) is the opposite of an error correction.
_NEGATED = _rx(r"\b(did|does|do|will|would) not (result in|require|lead to)\b.{0,30}\b(restat|revis)"
               r"|\bno (restatement|revision)\b|\bnot (been )?restated\b")


# Later references to a change already disclosed ("Excluding the impact of the change in
# accounting estimate, gross margin ..."): mentions, not new disclosures.
_BACK_REFERENCE = _rx(r"\b(excluding|offset in part by|driven by|due to|as well as|and|from|reflecting)"
                      r"\s+(the\s+)?(impact\s+of\s+)?(the\s+)?(prior[- ]year\s+)?(change|changes)\s+in\s+"
                      r"(accounting\s+)?(estimate|principle)")


_CAVEAT = re.compile(r"\b(?:do|does) not reflect\b|\beven (?:if|though)\b|\brather than\b|\binstead of\b", re.I)


def _is_generic(s):
    return (bool(_GENERIC.search(s)) or bool(_BACK_REFERENCE.search(s)) or bool(_NEGATED.search(s))
            or (len(s) < 80 and not s.rstrip().endswith(".")))


def classify_sentences(text):
    """Return findings: list of dicts {category, boilerplate, sentence, ...}."""
    sents = list(sentences(text))
    out = []
    for i, s in enumerate(sents):
        # geographic attribution: a statement of the basis, and whether it signals a change
        if GEO_CONTEXT.search(s) and GEO_VERB.search(s):
            # Bases named after a caveat ("... do not reflect the geographies where the
            # actual delivery ...", "even if ... attributable to end customers") are not
            # the basis being stated.
            head = _CAVEAT.split(s, 1)[0]
            bases = [b for b, rx in GEO_BASIS.items() if rx.search(head)]
            if bases and re.search(r"\b(revenue|sales|net sales)\b", s, re.I):
                # The change is often explained in the next sentence(s); only count a neighbour
                # if it is itself about geography / revenue attribution (DURECT false positive:
                # "previously capitalized inventory" in the following sentence).
                related = [s] + [n for n in sents[i + 1:i + 3]
                                 if GEO_CONTEXT.search(n) or REVENUE_ATTR.search(n)
                                 or any(rx.search(n) for rx in GEO_BASIS.values())]
                window = " ".join(related)
                changed = bool(CHANGE_MARKER.search(window))
                out.append({"category": "geographic_attribution_change" if changed else "geographic_attribution_basis",
                            "boilerplate": not changed, "bases": bases,
                            "sentence": s, "context": window if changed else ""})
                continue
        for cat, rx, boiler in PATTERNS:
            if rx.search(s):
                out.append({"category": cat, "boilerplate": boiler or _is_generic(s), "sentence": s})
                break
    # de-duplicate identical sentences (repeated in MD&A and notes)
    seen, uniq = set(), []
    for f in out:
        k = (f["category"], f["sentence"][:200])
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq


# ------------------------------------------------------- section comparison
# Similarity measures live in similarity.py, implemented as in the source papers.
from similarity import compare_texts, match_paragraphs  # noqa: E402


def compare_sections(old_text, new_text, company=""):
    """Lazy Prices measures plus the paragraph-level added/removed diagnostic."""
    out = compare_texts(old_text, new_text, company=company)
    out.update(match_paragraphs(old_text, new_text))
    return out
