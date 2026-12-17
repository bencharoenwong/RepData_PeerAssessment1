"""
SEC filing client. Two interchangeable backends:

  documents   SEC_DOC_SOURCE  = "secapi" (default when SEC_API_KEY is set): the
                                sec-api.io EDGAR mirror, 200 requests/second
                              = "edgar": www.sec.gov, 10 requests/second
  filing list SEC_LIST_SOURCE = "edgar" (default): data.sec.gov submissions, one
                                request per company, free
                              = "secapi": sec-api.io Query API (needs a paid key)

Every document is cached under its sec.gov URL whichever backend fetched it, so
the cache (and any shared document pool built on it) is backend-independent.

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
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import requests
from lxml import etree

sys.setrecursionlimit(20000)          # deeply nested filing HTML

CACHE_DIR = Path(__file__).with_name("cache")
TEXT_CACHE = CACHE_DIR / "text"
PARSER_VERSION = "lxml-1"             # bump when document_text output changes
TABLE_START, TABLE_END = "\u27e6T\u27e7", "\u27e6/T\u27e7"

# Minimum seconds between requests, per host (SEC: 10/s; sec-api mirror: 200/s).
_INTERVAL = {"www.sec.gov": 0.15, "data.sec.gov": 0.15, "efts.sec.gov": 0.15,
             "edgar-mirror.sec-api.io": 0.007, "api.sec-api.io": 0.1}
_last, _lock = {}, threading.Lock()
_session = requests.Session()


def _setting(name, default=None):
    v = os.environ.get(name)
    env = Path(__file__).with_name(".env")
    if v is None and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith(name + "="):
                v = line.split("=", 1)[1].strip().strip('"').strip("'")
    return v if v not in (None, "") else default


def _user_agent():
    ua = _setting("SEC_USER_AGENT")
    if not ua:
        raise RuntimeError('Set SEC_USER_AGENT="Your Name your.email@example.com" in env or .env')
    return ua


def doc_source():
    return _setting("SEC_DOC_SOURCE", "secapi" if _setting("SEC_API_KEY") else "edgar")


def list_source():
    return _setting("SEC_LIST_SOURCE", "edgar")


def _throttle(host):
    gap = _INTERVAL.get(host, 0.15)
    while True:
        with _lock:
            now = time.monotonic()
            wait = _last.get(host, 0) + gap - now
            if wait <= 0:
                _last[host] = now
                return
        time.sleep(wait)


def _decode(content):
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def _request(method, url, *, params=None, body=None, headers=None):
    host = urlsplit(url).netloc
    for attempt in range(5):
        _throttle(host)
        r = _session.request(method, url, params=params, json=body, headers=headers, timeout=90)
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** attempt)
            continue
        r.raise_for_status()
        return _decode(r.content)
    r.raise_for_status()


def _cached(key_parts, fetch):
    key = hashlib.sha1(json.dumps(key_parts, sort_keys=True).encode()).hexdigest()
    path = CACHE_DIR / key
    if path.exists():
        return path.read_text()
    raw = fetch()
    CACHE_DIR.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp%d" % threading.get_ident())
    tmp.write_text(raw)
    tmp.replace(path)                 # atomic, safe with parallel downloads
    return raw


def _get(url, params=None, as_json=False):
    """Cached GET against SEC hosts (key kept compatible with earlier caches)."""
    key = url + json.dumps(params or {}, sort_keys=True)
    h = hashlib.sha1(key.encode()).hexdigest()
    path = CACHE_DIR / h
    if path.exists():
        raw = path.read_text()
    else:
        raw = _request("GET", url, params=params, headers={"User-Agent": _user_agent()})
        CACHE_DIR.mkdir(exist_ok=True)
        tmp = path.with_suffix(".tmp%d" % threading.get_ident())
        tmp.write_text(raw)
        tmp.replace(path)
    return json.loads(raw) if as_json else raw


def fetch_document(sec_url):
    """A filing document by its sec.gov URL, from the configured backend; cached
    under the sec.gov URL either way."""
    h = hashlib.sha1((sec_url + "{}").encode()).hexdigest()
    path = CACHE_DIR / h
    if path.exists():
        return path.read_text()
    if doc_source() == "secapi":
        key = _setting("SEC_API_KEY")
        if not key:
            raise RuntimeError("SEC_DOC_SOURCE=secapi needs SEC_API_KEY")
        tail = sec_url.split("/Archives/edgar/data/", 1)[1]
        raw = _request("GET", "https://edgar-mirror.sec-api.io/" + tail, headers={"Authorization": key})
        CACHE_DIR.mkdir(exist_ok=True)
        tmp = path.with_suffix(".tmp%d" % threading.get_ident())
        tmp.write_text(raw)
        tmp.replace(path)
        return raw
    return _get(sec_url)


def prefetch(filings, workers=None):
    """Download documents in parallel (I/O bound); per-host rate limits still apply."""
    workers = workers or (32 if doc_source() == "secapi" else 6)
    todo = [f for f in filings if not (CACHE_DIR / hashlib.sha1((f.url + "{}").encode()).hexdigest()).exists()]
    errors = {}
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fetch_document, f.url): f for f in todo}
        for fu in futs:
            try:
                fu.result()
            except Exception as e:                    # recorded; scan reports it per filing
                errors[futs[fu].accession] = str(e)
    return {"requested": len(todo), "errors": errors}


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
    if list_source() == "secapi":
        return _secapi_filings(int(cik), forms, start, end)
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


def _secapi_filings(cik, forms, start, end):
    """sec-api.io Query API: 50 per page, at most 10,000 per query."""
    key = _setting("SEC_API_KEY")
    form_q = ", ".join(f'"{f}"' for f in forms)
    q = f"cik:{cik} AND formType:({form_q}) AND filedAt:[{start or '1994-01-01'} TO {end or '2100-01-01'}]"
    out, offset = [], 0
    while offset < 10000:
        body = {"query": q, "from": str(offset), "size": "50", "sort": [{"filedAt": {"order": "asc"}}]}
        d = json.loads(_cached(["secapi-query", body],
                               lambda: _request("POST", "https://api.sec-api.io", body=body,
                                                headers={"Authorization": key})))
        batch = d.get("filings", [])
        for x in batch:
            if x.get("formType") not in forms:          # exact forms only (no 10-K/A)
                continue
            doc = x["linkToFilingDetails"].rsplit("/", 1)[1]
            out.append(Filing(int(x["cik"]), x.get("companyName", ""), x["formType"],
                              x["filedAt"][:10], x.get("periodOfReport", ""), x["accessionNo"], doc))
        if len(batch) < 50:
            break
        offset += 50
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
_BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table"}
_HIDDEN = re.compile(r"display:\s*none")
_BARE = re.compile(r"^\s*(part\s+[ivx, ]+|items?\s+\d{1,2}[a-c]?(\s*,\s*\d{1,2}[a-c]?)*)\s*$", re.I)


def _flat(t):
    # Older filings hard-wrap text inside the HTML source; those newlines are not
    # paragraph breaks, so they are flattened (breaks come from block elements).
    return t.replace("\r", " ").replace("\n", " ")


def _walk(el, out, in_table):
    tag = el.tag if isinstance(el.tag, str) else None        # comments / PIs have no str tag
    if tag is not None:
        tag = tag.lower()
        skip = tag in ("script", "style") or bool(_HIDDEN.search(el.get("style") or ""))
        if not skip:
            outer = tag == "table" and not in_table
            if outer:
                # Mark outermost tables so similarity code can drop numeric tables as a
                # whole (Lazy Prices removes tables with >15% numeric content).
                out.append("\n" + TABLE_START + "\n")
            if el.text:
                out.append(_flat(el.text))
            for ch in el:
                _walk(ch, out, in_table or tag == "table")
            # Line breaks only at block boundaries, so styled spans inside a heading
            # ("ITEM 1A. RIS" + "K FACTORS") stay on one line; table cells get a separator.
            if tag in _BLOCK:
                out.append("\n")
            elif tag in ("td", "th"):
                out.append("\t")
            if outer:
                out.append("\n" + TABLE_END + "\n")
    if el.tail:
        out.append(_flat(el.tail))


def html_to_text(html):
    """Filing HTML as plain text, one block element per line."""
    parser = etree.HTMLParser(encoding="utf-8", huge_tree=True, remove_comments=True, remove_pis=True)
    root = etree.fromstring(html.encode("utf-8"), parser)
    if root is None:
        return ""
    out = []
    _walk(root, out, False)
    text = "".join(out).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    # Drop running page headers that are bare labels ("PART II", "Item 7", "Item 9, 9A"):
    # they repeat on every page and would otherwise look like section starts.
    lines = text.split("\n")
    counts = {}
    for line in lines:
        if _BARE.match(line):
            counts[line.strip().lower()] = counts.get(line.strip().lower(), 0) + 1
    return "\n".join(l for l in lines if not (_BARE.match(l) and counts[l.strip().lower()] >= 3))


def document_text(filing):
    """Primary document as plain text; the parsed text is cached per PARSER_VERSION."""
    key = hashlib.sha1((filing.url + PARSER_VERSION).encode()).hexdigest()
    path = TEXT_CACHE / key
    if path.exists():
        return path.read_text()
    text = html_to_text(fetch_document(filing.url))
    TEXT_CACHE.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp%d" % threading.get_ident())
    tmp.write_text(text)
    tmp.replace(path)
    return text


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
_ANY_ITEM = re.compile(rf"^\s*item{_SEP}(\d{{1,2}}[a-k]?)\b{_SEP}[A-Z]", re.M | re.I)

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
    status: str      # ok | missing | too_short | unsupported_layout
    text: str = ""
    method: str = ""  # item_heading | title_fallback

    @property
    def format(self):
        """'reference' if the section defers to the 10-K, else 'full'."""
        return "reference" if _REFERENCE_FORMAT.search(self.text[:3000]) else "full"


# Form 20-F (foreign private issuers): risk factors are Item 3.D, often under a bare
# "Risk Factors" heading inside Item 3; the MD&A equivalent is Item 5 "Operating and
# Financial Review(s) and Prospects" (TSMC writes "Reviews").
_ITEM_HEADINGS_20F = {
    # "Item 3.D Risk Factors", "3.D RISK FACTORS", "D. Risk factors" or a bare "Risk Factors"
    "risk_factors": rf"^\s*((item{_SEP})?3{_SEP}d|d)?{_SEP}risk\s+factors\s*\.?\s*$",
    "mdna":         rf"^\s*item{_SEP}5{_SEP}operating\s+and\s+financial\s+reviews?\s+and\s+prospects",
}
# Titles also cover UK-style annual reports filed as the 20-F (Unilever, Shell, Diageo,
# BP...): the MD&A equivalent is the Strategic Report, the risk section "Principal
# risks". Some filers (HDFC) title Item 5 US-style ("Management's Discussion...").
_TITLE_20F = {
    "risk_factors": r"(risk factors( and risk management)?|(our )?principal risks( and uncertainties)?)( \(continued\))?[\.:]?",
    "mdna": r"(operating and financial reviews? and prospects|strategic report"
            r"|management[’']?s discussion and analysis( of financial condition and results of operations)?)[\.:]?",
}
_TITLE_INLINE_UPPER_20F = {"risk_factors": r"RISK FACTORS\.\s", "mdna": r"OPERATING AND FINANCIAL REVIEWS? AND PROSPECTS\.\s"}
_MAJOR_20F = (r"risk factors|key information|information on the company|operating and financial reviews?"
              r"|directors,? senior management|major shareholders|financial information|the offer and listing"
              r"|additional information|quantitative and qualitative disclosures|controls and procedures"
              r"|unresolved staff comments|cybersecurity|exhibits|signatures|consolidated financial statements"
              r"|management[’']?s discussion|strategic report|governance( report)?|corporate governance"
              r"|directors[’']? (report|remuneration report)|financial statements|shareholder information")
_MAJOR_TITLES_20F = re.compile(rf"^\s*({_MAJOR_20F})\b.{{0,60}}$", re.I)
# The same titles as a whole line only (for ending a section found by a bare title).
_MAJOR_EXACT_20F = re.compile(rf"^\s*({_MAJOR_20F})[\s\.:]*$", re.I)

_SPECS = {
    "us":  (_ITEM_HEADINGS, _TITLE, _TITLE_INLINE_UPPER, _MAJOR_TITLES),
    "20f": (_ITEM_HEADINGS_20F, _TITLE_20F, _TITLE_INLINE_UPPER_20F, _MAJOR_TITLES_20F),
}


def _spec(form):
    return _SPECS["20f" if form and form.upper().startswith("20-F") else "us"]


def _is_caps_heading(line):
    line = line.strip()
    letters = [c for c in line if c.isalpha()]
    return (4 <= len(line) <= 90 and len(letters) >= 6 and line.upper() == line
            and not any(c.isdigit() for c in line) and len(line.split()) >= 1 and not line.startswith("\u27e6"))


def _item_split(text, pat, major=None):
    """From each heading match to the next Item heading with a DIFFERENT item number.
    Running page headers repeat the section's own item ("ITEM 5. Operating and
    Financial Review..." on every page), so they must not end the section. For
    sections located by a bare title, a different major title also ends it."""
    items = [(m.start(), m.group(1).lower()) for m in _ANY_ITEM.finditer(text)]
    line_counts = {}                    # repeated lines are running page headers
    if major is not None:
        for line in text.split("\n"):
            line = line.strip().lower()
            if 0 < len(line) <= 90:
                line_counts[line] = line_counts.get(line, 0) + 1
    best = ""
    for m in re.finditer(pat, text, re.M | re.I):
        own = _ANY_ITEM.match(text, m.start())
        own_no = own.group(1).lower() if own else None
        if own_no is None:                                  # bare title: own item = the one we are in
            prev = [no for pos, no in items if pos < m.start()]
            own_no = prev[-1] if prev else None
        nxt = next((pos for pos, no in items if pos > m.end() and no != own_no), len(text))
        if major is not None and own is None:
            # A bare-title section also ends at (a) a different major title occupying
            # the whole line (not a subheading such as "Corporate Governance and
            # Compliance Risks" or a running header "Strategic Report | ... continued"),
            # or (b) when it started at an ALL-CAPS heading, the next ALL-CAPS heading
            # (HDFC: "RISK FACTORS" -> "CERTAIN INFORMATION ABOUT OUR AMERICAN DEPOSITARY
            # SHARES"). Lines that repeat more than twice are running page headers
            # (Shell: "Strategic Report" on every page) and never end a section.
            caps_start = _is_caps_heading(m.group(0))
            body = text[m.end():nxt]
            for mm in re.finditer(r"^.*$", body, re.M):
                line = mm.group(0).strip()
                if not line or re.match(pat, mm.group(0), re.I):
                    continue
                if line_counts.get(line.lower(), 0) > 2:
                    continue
                if _MAJOR_EXACT_20F.match(line) or (caps_start and _is_caps_heading(line)):
                    nxt = m.end() + mm.start()
                    break
        if len(best) < nxt - m.start() < 0.5 * len(text):
            best = text[m.start():nxt]
    return best


def _title_split(text, title_pat, inline_pat, major):
    lines = text.split("\n")
    title_re = re.compile(rf"^\s*{title_pat}\s*$", re.I)
    inline_re = re.compile(rf"^\s*{inline_pat}")   # case-sensitive on purpose
    best = ""
    for i, line in enumerate(lines):
        if not (title_re.match(line) or inline_re.match(line)):
            continue
        j = i + 1
        while j < len(lines) and not (major.match(lines[j]) and not title_re.match(lines[j])):
            j += 1
        span = "\n".join(lines[i:j])
        if len(best) < len(span) < 0.5 * len(text):
            best = span
    return best


def split_sections(text, form="10-K", min_chars=1500):
    """Locate each section; when a heading appears several times (table of contents,
    cross-references), keep the candidate that yields the longest span (under half the
    document). `form` selects the heading map: US 10-K/10-Q or Form 20-F."""
    items, titles, inline, major = _spec(form)
    # 20-Fs filed as an integrated annual report (Shell, Diageo, HSBC, BHP; ASML from
    # 2018...) have no Item structure in the body: sections are mapped by a
    # cross-reference index, and title rules can neither start nor end them reliably.
    # There, a section is only accepted if it starts at an ALL-CAPS heading (and so is
    # bounded by the next one, as for HDFC); otherwise it is reported as
    # "unsupported_layout" rather than returned as a wrong span.
    integrated = False
    if items is _ITEM_HEADINGS_20F:
        cut = int(0.05 * len(text))
        integrated = len({m.group(1).lower() for m in _ANY_ITEM.finditer(text) if m.start() > cut}) < 5
    out = {}
    for name, pat in items.items():
        span, method = _item_split(text, pat, major if items is _ITEM_HEADINGS_20F else None), "item_heading"
        if len(span) < min_chars:
            alt = _title_split(text, titles[name], inline[name], major)
            if len(alt) > len(span):
                span, method = alt, "title_fallback"
        if integrated and span and not _is_caps_heading(span.split("\n", 1)[0]):
            out[name] = Section("unsupported_layout")
        elif not span:
            out[name] = Section("missing")
        elif len(span) < min_chars:
            out[name] = Section("too_short", span, method)
        else:
            out[name] = Section("ok", span, method)
    return out
