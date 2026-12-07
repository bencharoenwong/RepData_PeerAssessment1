"""
Change detectors.

1. classify_sentences(text)       - sentence-level accounting-change language over a
                                    whole filing (geographic attribution, segment,
                                    principle/estimate, error correction, ...).
2. compare_sections(old, new)     - period-over-period comparison of a section
                                    (risk factors, MD&A): similarity scores plus the
                                    paragraphs that were added / removed / modified.

Grounding (see LITERATURE.md):
- Comparison design and similarity measures follow Cohen, Malloy & Nguyen (2020),
  "Lazy Prices": 10-K vs prior 10-K, 10-Q vs same quarter a year earlier; cosine and
  Jaccard on word vectors; numeric tables removed (>15% numeric characters).
- Added/removed risk factors follow Lyle, Riedl & Siano (2023): fuzzy matching of
  individual risk factors at an 85% threshold. We match paragraphs rather than
  heading-delimited risk factors, because formatting is lost in text conversion.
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
               r"|if (a|any) (change|reorganization))\b")


def _is_generic(s):
    return bool(_GENERIC.search(s)) or (len(s) < 80 and not s.rstrip().endswith("."))


def classify_sentences(text):
    """Return findings: list of dicts {category, boilerplate, sentence, ...}."""
    sents = list(sentences(text))
    out = []
    for i, s in enumerate(sents):
        # geographic attribution: a statement of the basis, and whether it signals a change
        if GEO_CONTEXT.search(s) and GEO_VERB.search(s):
            bases = [b for b, rx in GEO_BASIS.items() if rx.search(s)]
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
_YEAR = re.compile(r"\b(19|20)\d{2}\b")
_NUM = re.compile(r"[$€£]?\d[\d,]*(\.\d+)?%?")
_WORD = re.compile(r"[a-z][a-z'\-]+")
_STOP = set("the a an and or of to in for on by with as at from that this is are was were be been be it its our we "
            "us which these those such any may could would will can not".split())


def _clean_lines(text):
    """Drop table-like lines (>15% numeric characters, per Lazy Prices) and mask numbers/years."""
    out = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        alnum = sum(c.isalnum() for c in line) or 1
        if sum(c.isdigit() for c in line) / alnum > 0.15:
            continue
        line = _YEAR.sub(" YEAR ", line)
        line = _NUM.sub(" NUM ", line)
        out.append(line)
    return out


def _tokens(s, drop=frozenset()):
    out = []
    for w in _WORD.findall(s.lower().replace("’", "'")):
        w = w[:-2] if w.endswith("'s") else w
        if w not in _STOP and w not in drop:
            out.append(w)
    return out


_CORP_SUFFIX = {"inc", "corp", "corporation", "co", "company", "ltd", "plc", "llc", "holdings", "holding",
                "group", "nv", "sa", "ag", "the", "de"}


def entity_tokens(company):
    """Tokens of the filer's own name, plus their concatenation, so a self-rename
    ("JPMorgan Chase" -> "JPMorganChase") is not counted as changed text."""
    words = [w for w in re.findall(r"[a-z]+", company.lower().split("(")[0]) if w not in _CORP_SUFFIX]
    return frozenset(words + ["".join(words)] + ["".join(words[i:i + 2]) for i in range(len(words) - 1)])


def _cosine(a, b):
    ca, cb = Counter(a), Counter(b)
    dot = sum(ca[w] * cb[w] for w in ca if w in cb)
    na = math.sqrt(sum(v * v for v in ca.values()))
    nb = math.sqrt(sum(v * v for v in cb.values()))
    return dot / (na * nb) if na and nb else 0.0


def _jaccard(a, b):
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else 1.0


def _paragraphs(text, drop=frozenset(), min_words=12):
    paras = []
    for line in _clean_lines(text):
        toks = _tokens(line, drop)
        if len(toks) >= min_words:
            paras.append((line, toks))
    return paras


def compare_sections(old_text, new_text, company="", match_threshold=0.85, modified_floor=0.5):
    """Lazy-Prices similarity plus paragraph-level added/removed/modified lists.
    `company` (the filer name) is used to ignore the filer's own name tokens."""
    drop = entity_tokens(company) if company else frozenset()
    old_p, new_p = _paragraphs(old_text, drop), _paragraphs(new_text, drop)
    old_all = [t for _, toks in old_p for t in toks]
    new_all = [t for _, toks in new_p for t in toks]

    old_sets = [set(t) for _, t in old_p]
    used_old = set()
    added, modified = [], []
    for line, toks in new_p:
        ts = set(toks)
        best, best_j = 0.0, None
        for j, (oline, otoks) in enumerate(old_p):
            # cheap prefilter before the expensive ratio
            if len(ts & old_sets[j]) / (len(ts | old_sets[j]) or 1) < 0.3:
                continue
            r = SequenceMatcher(None, toks, otoks, autojunk=False).ratio()
            if r > best:
                best, best_j = r, j
                if r >= 0.99:
                    break
        if best >= match_threshold:
            used_old.add(best_j)
        elif best >= modified_floor:
            used_old.add(best_j)
            modified.append({"new": line, "old": old_p[best_j][0], "similarity": round(best, 3)})
        else:
            added.append(line)
    removed = [line for j, (line, _) in enumerate(old_p) if j not in used_old]

    return {
        "cosine": round(_cosine(old_all, new_all), 4),
        "jaccard": round(_jaccard(old_all, new_all), 4),
        "old_words": len(old_all), "new_words": len(new_all),
        "paragraphs_old": len(old_p), "paragraphs_new": len(new_p),
        "added": added, "removed": removed, "modified": modified,
    }
