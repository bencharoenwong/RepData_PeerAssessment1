"""
Period-over-period text similarity, implemented as in the source papers.

Every choice is tagged:
  [LP]   Cohen, Malloy & Nguyen (2020), "Lazy Prices", JF 75(3). Page numbers refer to
         the authors' accepted manuscript (7 Mar 2019, Harvard DASH).
  [BT]   Brown & Tucker (2011), JAR 49(2), pp. 309-346.
  [LRS]  Lyle, Riedl & Siano (2023), TAR; methods from the March 2021 working paper.
  [OURS] The paper is silent; our assumption, stated so it can be changed.

Filing-level measures (compare_texts):
  cosine   [LP p.12]  cosine of raw term-frequency vectors (not tf-idf)
  jaccard  [LP p.13]  |A∩B| / |A∪B| on sets of unique words
  minedit  [LP p.13]  word-level minimum edit distance. [OURS] normalised as
                      1 - distance / max(len1, len2); LP gives no normalisation.
  simple_c [LP p.14]  c = (additions + deletions + changes) / (len1 + len2), from a
                      word diff. Sim_Simple = (c_max - c) / c_max needs the sample
                      maximum, so it is computed across the panel (panel.py).
Preprocessing:
  - tables whose numeric characters exceed 15% are removed [LP p.11]. [OURS]
    numeric share = digits / (letters + digits) over the whole table. Prose is
    never dropped for containing numbers.
  - tokens: lowercased alphabetic words; stop words KEPT and no stemming [LP p.28:
    stop-word removal is a robustness check, not the baseline]. [OURS] numbers are
    not tokens (LP is silent; Loughran-McDonald word lists are alphabetic), so a
    "2024" -> "2025" rollover does not count as a change.
  - no length adjustment in the measure itself [LP: length enters only as a control].
    The Brown & Tucker length adjustment is available in panel.py.

Diagnostic, not a paper measure:
  paragraph matching [LRS fn 17]: average of three fuzzy ratios (order-insensitive,
  repeated-token-insensitive, plain); a match is > 85. [OURS] LRS name no library;
  we use rapidfuzz token_sort_ratio, token_set_ratio and ratio. LRS match
  heading-delimited risk factors from HTML bold/italic; we match paragraphs, because
  formatting is lost in text conversion.
"""

import math
import re
from collections import Counter

from rapidfuzz import fuzz, process
from rapidfuzz.distance import Levenshtein

TABLE_START, TABLE_END = "\u27e6T\u27e7", "\u27e6/T\u27e7"
_WORD = re.compile(r"[a-z]+")


# ---------------------------------------------------------------- preprocessing
def strip_numeric_tables(text, threshold=0.15):
    """Drop table blocks whose digits/(letters+digits) > threshold; keep the rest."""
    out, buf, depth = [], [], 0
    for line in text.split("\n"):
        s = line.strip()
        if s == TABLE_START:
            depth += 1
            continue
        if s == TABLE_END:
            depth = max(0, depth - 1)
            if depth == 0 and buf:
                block = "\n".join(buf)
                digits = sum(c.isdigit() for c in block)
                alnum = sum(c.isalnum() for c in block) or 1
                if digits / alnum <= threshold:
                    out.extend(buf)
                buf = []
            continue
        (buf if depth else out).append(line)
    out.extend(buf)                      # unterminated table: keep (conservative)
    return "\n".join(out)


def tokens(text, drop=frozenset()):
    words = _WORD.findall(text.lower().replace("\u2019", "'"))
    return [w for w in words if w not in drop] if drop else words


def entity_tokens(company):
    """The filer's own name tokens (and joined forms), for an optional variant that
    ignores self-renames such as 'JPMorgan Chase' -> 'JPMorganChase'. [OURS]"""
    suffix = {"inc", "corp", "corporation", "co", "company", "ltd", "plc", "llc",
              "holdings", "holding", "group", "nv", "sa", "ag", "the", "de"}
    words = [w for w in re.findall(r"[a-z]+", company.lower().split("(")[0]) if w not in suffix]
    return frozenset(words + ["".join(words)] + ["".join(words[i:i + 2]) for i in range(len(words) - 1)])


# ---------------------------------------------------------------- measures
def cosine(a, b):
    ca, cb = Counter(a), Counter(b)
    dot = sum(v * cb[w] for w, v in ca.items() if w in cb)
    na = math.sqrt(sum(v * v for v in ca.values()))
    nb = math.sqrt(sum(v * v for v in cb.values()))
    return dot / (na * nb) if na and nb else float("nan")


def jaccard(a, b):
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else float("nan")


def minedit(a, b):
    if not a and not b:
        return float("nan")
    return 1 - Levenshtein.distance(a, b) / max(len(a), len(b))


def simple_c(a, b):
    """Track-changes ratio: words added + deleted + changed over total words."""
    if not a and not b:
        return float("nan")
    changed = 0
    for tag, i1, i2, j1, j2 in Levenshtein.opcodes(a, b).as_list():
        if tag == "insert":
            changed += j2 - j1
        elif tag == "delete":
            changed += i2 - i1
        elif tag == "replace":
            changed += max(i2 - i1, j2 - j1)
    return changed / (len(a) + len(b))


def compare_texts(old_text, new_text, company=""):
    """Lazy Prices measures for one filing pair (text of a section or whole document)."""
    old = strip_numeric_tables(old_text)
    new = strip_numeric_tables(new_text)
    a, b = tokens(old), tokens(new)
    out = {"cosine": cosine(a, b), "jaccard": jaccard(a, b), "minedit": minedit(a, b),
           "simple_c": simple_c(a, b), "words_old": len(a), "words_new": len(b)}
    if company:                          # robustness variant, not the LP baseline
        drop = entity_tokens(company)
        a2, b2 = [w for w in a if w not in drop], [w for w in b if w not in drop]
        out["cosine_excl_name"] = cosine(a2, b2)
        out["jaccard_excl_name"] = jaccard(a2, b2)
    return {k: (round(v, 4) if isinstance(v, float) and not math.isnan(v) else v) for k, v in out.items()}


# ---------------------------------------------------------------- paragraph diagnostic
def _lrs_score(s1, s2, **_):
    return (fuzz.token_sort_ratio(s1, s2) + fuzz.token_set_ratio(s1, s2) + fuzz.ratio(s1, s2)) / 3


def _paragraphs(text, min_words=8):
    paras = []
    for line in strip_numeric_tables(text).split("\n"):
        line = " ".join(line.split())
        if len(tokens(line)) >= min_words:
            paras.append(line)
    return paras


def match_paragraphs(old_text, new_text, threshold=85.0):
    """Added / removed paragraphs. As in LRS, each current paragraph is compared with
    every prior paragraph; it is 'added' if no prior paragraph scores above the
    threshold, and a prior paragraph no current one matches is 'removed'."""
    old_p, new_p = _paragraphs(old_text), _paragraphs(new_text)
    if not old_p or not new_p:
        return {"added": new_p, "removed": old_p, "n_old": len(old_p), "n_new": len(new_p)}
    proc = lambda s: " ".join(tokens(s))
    old_proc = [proc(p) for p in old_p]
    used, added = set(), []
    for p in new_p:
        best = process.extractOne(proc(p), old_proc, scorer=_lrs_score,
                                  processor=None, score_cutoff=threshold)
        if best is None:
            added.append(p)
        else:
            used.add(best[2])
    removed = [p for j, p in enumerate(old_p) if j not in used]
    return {"added": added, "removed": removed, "n_old": len(old_p), "n_new": len(new_p)}
