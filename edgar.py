"""
SEC EDGAR client (free, no quota; covers delisted filers).

- full_text_search(): EDGAR full-text search (filings from 2001 on). Used as
  the wide-net screen: find every 10-K/10-Q containing a phrase, across all
  filers, without downloading each filing.
- company_filings(): every 10-K/10-Q a CIK has filed, from the submissions API.
- document_text(): download a filing's primary document and convert to text.
- split_sections(): cut Item 1A / MD&A / financial statements out of the text.

SEC requires a User-Agent with contact details and at most 10 requests/second:
https://www.sec.gov/os/accessing-edgar-data . Set SEC_USER_AGENT (environment
or .env), e.g. "Your Name your.email@example.com".
"""

import hashlib
import json
import os
import re
import time
import warnings
from dataclasses import dataclass
from pathlib import Path

import requests
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

CACHE_DIR = Path(__file__).with_name("cache")
TABLE_START, TABLE_END = "\u27e6T\u27e7", "\u27e6/T\u27e7"
_MIN_INTERVAL = 0.15          # ~6-7 requests/second, under SEC's 10/s limit
_last_request = [0.0]


def _user_agent():
    ua = os.environ.get("SEC_USER_AGENT")
    env = Path(__file__).with_name(".env")
    if not ua and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("SEC_USER_AGENT="):
                ua = line.split("=", 1)[1].strip().strip('"')
    if not ua:
        raise RuntimeError('Set SEC_USER_AGENT="Your Name your.email@example.com" in env or .env')
    return ua


def _get(url, params=None, as_json=False):
    """Rate-limited, cached GET."""
    key = hashlib.sha1((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()
    CACHE_DIR.mkdir(exist_ok=True)
    path = CACHE_DIR / key
    if path.exists():
        raw = path.read_text()
    else:
        wait = _MIN_INTERVAL - (time.time() - _last_request[0])
        if wait > 0:
            time.sleep(wait)
        for attempt in range(4):
            r = requests.get(url, params=params, timeout=60,
                             headers={"User-Agent": _user_agent()})
            _last_request[0] = time.time()
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 ** attempt)
                continue
            r.raise_for_status()
            break
        else:
            r.raise_for_status()
        raw = r.text
        path.write_text(raw)
    return json.loads(raw) if as_json else raw


# --------------------------------------------------------------- filings
@dataclass
class Filing:
    cik: int
    company: str
    form: str
    filed: str
    period: str
    accession: str
    primary_doc: str

    @property
    def url(self):
        return (f"https://www.sec.gov/Archives/edgar/data/{self.cik}/"
                f"{self.accession.replace('-', '')}/{self.primary_doc}")


def company_filings(cik, forms=("10-K", "10-Q"), start=None, end=None):
    """All filings of the given forms for a CIK, oldest first (includes delisted filers)."""
    cik = int(cik)
    sub = _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", as_json=True)
    blocks = [sub["filings"]["recent"]]
    for f in sub["filings"].get("files", []):          # older filings are paged out
        blocks.append(_get(f"https://data.sec.gov/submissions/{f['name']}", as_json=True))
    out = []
    for b in blocks:
        for i, form in enumerate(b["form"]):
            if form not in forms:
                continue
            filed = b["filingDate"][i]
            if (start and filed < start) or (end and filed > end):
                continue
            out.append(Filing(cik, sub["name"], form, filed, b["reportDate"][i],
                              b["accessionNumber"][i], b["primaryDocument"][i]))
    return sorted(out, key=lambda f: f.filed)


@dataclass
class SearchHit:
    cik: int
    company: str
    form: str
    filed: str
    period: str
    accession: str
    primary_doc: str

    def filing(self):
        return Filing(self.cik, self.company, self.form, self.filed, self.period,
                      self.accession, self.primary_doc)


def full_text_search(query, forms=("10-K", "10-Q"), start=None, end=None, max_hits=1000):
    """EDGAR full-text search. `query` uses EDGAR syntax: "exact phrase", AND/OR, -exclude.

    Returns one hit per primary document (exhibits are dropped).
    """
    params = {"q": query, "forms": ",".join(forms)}
    if start or end:
        params.update(dateRange="custom", startdt=start or "2001-01-01", enddt=end or "2100-01-01")
    hits, offset = [], 0
    while len(hits) < max_hits:
        params["from"] = offset
        d = _get("https://efts.sec.gov/LATEST/search-index", params, as_json=True)
        batch = d["hits"]["hits"]
        if not batch:
            break
        for h in batch:
            s = h["_source"]
            adsh, doc = h["_id"].split(":", 1)
            if s.get("file_type") not in forms:        # skip exhibits within the filing
                continue
            hits.append(SearchHit(int(s["ciks"][0]), s["display_names"][0], s["form"],
                                  s["file_date"], s.get("period_ending", ""), adsh, doc))
        offset += len(batch)
        if offset >= d["hits"]["total"]["value"]:
            break
    return hits[:max_hits]


# ------------------------------------------------------------------ text
def document_text(filing):
    """Primary document as plain text, one block element per line."""
    html = _get(filing.url)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style"]):
        t.decompose()
    for t in soup.find_all(style=re.compile(r"display:\s*none")):   # hidden iXBRL header
        t.decompose()
    # Older filings hard-wrap text inside the HTML source; those newlines are not
    # paragraph breaks, so flatten them before adding breaks at block boundaries.
    for s in soup.find_all(string=True):
        if "\n" in s:
            s.replace_with(s.replace("\r", " ").replace("\n", " "))
    # Mark outermost tables so similarity code can drop numeric tables as a whole
    # (Lazy Prices removes tables whose numeric content exceeds 15%). The marker
    # lines are too short to be sentences or section headings, so other code ignores them.
    for t in soup.find_all("table"):
        if t.find_parent("table") is None:
            t.insert_before("\n" + TABLE_START + "\n")
            t.insert_after("\n" + TABLE_END + "\n")
    # Line breaks only at block boundaries, so styled spans inside a heading
    # ("ITEM 1A. RIS" + "K FACTORS") stay on one line. Table cells become tab-separated.
    for t in soup.find_all(["p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table"]):
        t.insert_after("\n")
    for t in soup.find_all(["td", "th"]):
        t.insert_after("\t")
    text = soup.get_text("")
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    # Drop running page headers that are bare labels ("PART II", "Item 7", "Item 9, 9A"):
    # they repeat on every page and would otherwise look like section starts.
    lines = text.split("\n")
    bare = re.compile(r"^\s*(part\s+[ivx, ]+|items?\s+\d{1,2}[a-c]?(\s*,\s*\d{1,2}[a-c]?)*)\s*$", re.I)
    counts = {}
    for line in lines:
        if bare.match(line):
            counts[line.strip().lower()] = counts.get(line.strip().lower(), 0) + 1
    lines = [l for l in lines if not (bare.match(l) and counts[l.strip().lower()] >= 3)]
    return "\n".join(lines)


# Sections used for period-over-period comparison. Accounting-change detection
# runs on the whole document instead, because financial statements are often
# outside "Item 8" (Part IV F-pages, Exhibit 13, cross-reference-index 10-Ks).
#
# Primary rule: an "Item N" heading at the start of a line; the item number and
# title may be split across lines (common when headings sit in table cells).
_SEP = r"[\s\.:\-–—]*"
_ITEM_HEADINGS = {
    "risk_factors": rf"^\s*item{_SEP}1a{_SEP}risk\s+factors",
    "mdna":         rf"^\s*item{_SEP}[27]{_SEP}management[’']?s\s+discussion\s+and\s+analysis",
}
_ANY_ITEM = re.compile(rf"^\s*item{_SEP}\d{{1,2}}[a-c]?\b{_SEP}[A-Z]", re.M | re.I)

# Fallback for 10-Ks laid out as a "Form 10-K cross-reference index" (e.g. Intel, GE):
# a short line that is just the section title. Repeated running page headers with
# the same title do not end the section; a line with a different major title does.
_TITLE = {
    "risk_factors": r"risk factors[\.:]?",
    "mdna": r"management[’']?s discussion and analysis( of financial condition and results of operations)?"
            r"( \(md&a\))?[\.:]?",
}
# Some filers run an upper-case heading into its first paragraph: "RISK FACTORS. The following ..."
_TITLE_INLINE_UPPER = {
    "risk_factors": r"RISK FACTORS\.\s",
    "mdna": r"MANAGEMENT[’']?S DISCUSSION AND ANALYSIS\b",
}
_MAJOR_TITLES = re.compile(
    r"^\s*(risk factors|management[’']?s discussion|notes to (the )?(condensed )?consolidated financial"
    r"|(consolidated )?financial statements and supplementary|unresolved staff comments|cybersecurity"
    r"|properties|legal proceedings|quantitative and qualitative disclosures|controls and procedures"
    r"|market for (the )?registrant|other key information|signatures|exhibits|"
    r"consolidated statements? of (income|operations|earnings))\b.{0,60}$", re.I)


# 10-Q risk-factor sections often just point to the 10-K ("no material changes")
# instead of repeating the full text. Comparing that with a full-text section from a
# year earlier yields a huge "change" that is only a format switch.
_REFERENCE_FORMAT = re.compile(
    r"(no\s+material\s+changes?|have\s+not\s+materially\s+changed|refer\s+to\s+.{0,80}?annual\s+report"
    r"|described\s+in\s+.{0,60}?form\s+10-k|previously\s+disclosed\s+in\s+.{0,80}?10-k)", re.I | re.S)


@dataclass
class Section:
    status: str      # ok | missing | too_short
    text: str = ""
    method: str = ""  # item_heading | title_fallback

    @property
    def format(self):
        """'reference' if the section defers to the 10-K, else 'full'."""
        return "reference" if _REFERENCE_FORMAT.search(self.text[:3000]) else "full"


def _item_split(text, pat):
    starts = [m.start() for m in _ANY_ITEM.finditer(text)] + [len(text)]
    best = ""
    for m in re.finditer(pat, text, re.M | re.I):
        nxt = next((s for s in starts if s > m.end()), len(text))
        if nxt - m.start() > len(best):
            best = text[m.start():nxt]
    return best


def _title_split(text, name):
    lines = text.split("\n")
    title_re = re.compile(rf"^\s*{_TITLE[name]}\s*$", re.I)
    inline_re = re.compile(rf"^\s*{_TITLE_INLINE_UPPER[name]}")   # case-sensitive on purpose
    best = ""
    for i, line in enumerate(lines):
        if not (title_re.match(line) or inline_re.match(line)):
            continue
        j = i + 1
        while j < len(lines) and not (_MAJOR_TITLES.match(lines[j]) and not title_re.match(lines[j])):
            j += 1
        span = "\n".join(lines[i:j])
        if len(best) < len(span) < 0.5 * len(text):
            best = span
    return best


def split_sections(text, min_chars=1500):
    """Locate each section; when a heading appears several times (table of contents,
    cross-references), keep the candidate that yields the longest span."""
    out = {}
    for name, pat in _ITEM_HEADINGS.items():
        span, method = _item_split(text, pat), "item_heading"
        if len(span) < min_chars:
            alt = _title_split(text, name)
            if len(alt) > len(span):
                span, method = alt, "title_fallback"
        if not span:
            out[name] = Section("missing")
        elif len(span) < min_chars:
            out[name] = Section("too_short", span, method)
        else:
            out[name] = Section("ok", span, method)
    return out
