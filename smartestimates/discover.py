"""What does the database hold? Check before the first run, then adapt the mapping.

    python -m smartestimates discover run.json --probes --samples

Reads INFORMATION_SCHEMA (Snowflake; sqlite_master for a local sqlite file), compares it
with every table and column the package's SQL templates reference, and says which path
the data supports:

* detail:     broker-level estimates + actuals -> full engine: our own SmartEstimate,
              the industry / firm skill decomposition, and every signal.
* consensus:  consensus history + actuals -> the consensus-only signals (revisions,
              breadth, dispersion, surprises, industry spillovers).
* benchmark:  the vendor's StarMine tables -> reconcile against them, and vendor_ps as a
              signal to beat.

The expected columns are parsed from the SQL itself, so this check can never drift from
what ``run`` will execute. Columns marked UNVERIFIED in mappings.py are the first to look
at in the report. ``--probes`` runs a few read-only queries that settle the open
questions (see PROBES); ``--samples`` shows five rows of each table.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping

import pandas as pd

from .mappings import QA_V2_QUERIES, QA_V2_REFERENCE_QUERIES, qa_v2_consensus_query

_KEYWORDS = ("WHERE|JOIN|ON|LEFT|RIGHT|INNER|OUTER|FULL|CROSS|GROUP|ORDER|QUALIFY|UNION|LIMIT|HAVING|USING|"
             "WINDOW|NATURAL|LATERAL|SAMPLE|PIVOT|UNPIVOT|MATCH_RECOGNIZE|EXCEPT|INTERSECT|MINUS")
_FROM = re.compile(r"\b(?:FROM|JOIN)\s+\{schema\}\.(\w+)(?:\s+(?:AS\s+)?(?!(?:" + _KEYWORDS + r")\b)(\w+))?",
                   re.IGNORECASE)
_REF = re.compile(r"\b([A-Za-z]\w*)\.([A-Za-z_]\w*)\b")
_NOT_ALIASES = {"schema"}

# Read-only queries that answer the questions the docs left open. {schema} is filled in.
PROBES: dict[str, tuple[str, str]] = {
    "pertype_counts": (
        "Which period types exist (3 = quarter, 4 = year, 5 = half year in v2)?",
        "SELECT PERTYPE, COUNT(*) AS N FROM {schema}.TREDETPER WHERE MEASURE = 9 GROUP BY PERTYPE ORDER BY PERTYPE"),
    "isopen_on_old_periods": (
        "Is ISOPEN the record's state when it was made (point-in-time) or today's state? If nearly all "
        "rows of periods reported years ago have ISOPEN = 0, it is today's state: then drop ISOPEN from "
        "vendor_excluded in the mapping, or every historical estimate is excluded.",
        "SELECT ISOPEN, COUNT(*) AS N FROM {schema}.TREDETPER WHERE MEASURE = 9 "
        "AND PERENDDATE < DATEADD(YEAR, -3, CURRENT_DATE) GROUP BY ISOPEN"),
    "restriction_types": (
        "Which restriction types does TREDETRESTR hold (the team's SQL filters 'FR')?",
        "SELECT RESTRTYPE, COUNT(*) AS N FROM {schema}.TREDETRESTR GROUP BY RESTRTYPE"),
    "trbc_rows_per_issuer": (
        "Issuers with more than one current primary TRBC row (the securities query keeps the latest).",
        "SELECT COUNT(*) AS ISSUERS FROM (SELECT ORGID FROM {schema}.RDCTRBCDATA WHERE ISPRIMARY = 1 "
        "AND ENDDATE IS NULL GROUP BY ORGID HAVING COUNT(*) > 1)"),
    "consensus_same_day_versions": (
        "How often does TRESUMPER hold several versions of one target on one day (resolved by time)?",
        "SELECT COUNT(*) AS TARGET_DAYS FROM (SELECT ESTPERMID, PERTYPE, PERENDDATE, TO_DATE(EFFECTIVEDATE) "
        "FROM {schema}.TRESUMPER WHERE MEASURE = 9 GROUP BY 1, 2, 3, 4 HAVING COUNT(*) > 1)"),
    "history_span": (
        "How far back do estimates, actuals and consensus go?",
        "SELECT 'TREDETPER' AS T, MIN(EFFECTIVEDATE) AS FIRST, MAX(EFFECTIVEDATE) AS LAST FROM {schema}.TREDETPER "
        "UNION ALL SELECT 'TREACTRPT', MIN(ANNOUNCEDATE), MAX(ANNOUNCEDATE) FROM {schema}.TREACTRPT "
        "UNION ALL SELECT 'TRESUMPER', MIN(EFFECTIVEDATE), MAX(EFFECTIVEDATE) FROM {schema}.TRESUMPER"),
}

PATHS = {
    "detail": ("estimates", "actuals"),
    "consensus": ("consensus", "actuals"),
    "benchmark": ("reference_smart",),
}


def default_queries() -> dict[str, str]:
    """The data queries plus the vendor reference queries (prefixed ``reference_``)."""
    return {**QA_V2_QUERIES, **{f"reference_{k}": v for k, v in QA_V2_REFERENCE_QUERIES.items()}}


def referenced_columns(queries: Mapping[str, str]) -> pd.DataFrame:
    """Every (query, table, column) a set of SQL templates reads, from its FROM/JOIN aliases."""
    rows = []
    for name, sql in queries.items():
        aliases = {}
        for table, alias in _FROM.findall(sql):
            aliases[(alias or table).upper()] = table.upper()
        for alias, col in _REF.findall(sql):
            if alias.lower() in _NOT_ALIASES:
                continue
            table = aliases.get(alias.upper())
            if table:
                rows.append({"query": name, "table": table, "column": col.upper()})
    return pd.DataFrame(rows, columns=["query", "table", "column"]).drop_duplicates().reset_index(drop=True)


def _is_sqlite(conn) -> bool:
    return type(conn).__module__.startswith("sqlite3")


def list_columns(conn, schema: str | None) -> pd.DataFrame:
    """table, column, data_type for every table in ``schema`` (upper case)."""
    cur = conn.cursor()
    try:
        if _is_sqlite(conn):
            cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")
            rows = []
            for (table,) in cur.fetchall():
                c2 = conn.cursor()
                c2.execute(f'PRAGMA table_info("{table}")')
                rows += [(table.upper(), r[1].upper(), str(r[2]).upper()) for r in c2.fetchall()]
                c2.close()
        else:
            # A database-qualified schema (DB.DBO) reads that database's INFORMATION_SCHEMA.
            db, _, sch = (schema or "").rpartition(".")
            if db and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", db):
                raise ValueError(f"invalid database name: {db!r}")
            view = f"{db}.INFORMATION_SCHEMA.COLUMNS" if db else "INFORMATION_SCHEMA.COLUMNS"
            cur.execute(f"SELECT TABLE_NAME, COLUMN_NAME, DATA_TYPE FROM {view} WHERE TABLE_SCHEMA = %(schema)s",
                        {"schema": sch.upper()})
            rows = [(str(t).upper(), str(c).upper(), str(d).upper()) for t, c, d in cur.fetchall()]
    finally:
        cur.close()
    return pd.DataFrame(rows, columns=["table", "column", "data_type"])


@dataclass
class Discovery:
    columns: pd.DataFrame                  # query, table, column, present, data_type
    queries: pd.DataFrame                  # query, tables, n_columns, n_missing, ready, missing
    paths: dict[str, bool]
    probes: dict[str, pd.DataFrame | str] = field(default_factory=dict)
    samples: dict[str, pd.DataFrame | str] = field(default_factory=dict)
    counts: dict[str, int | str] = field(default_factory=dict)
    # Queries rewritten for the columns that exist; pass them as a run file's "queries".
    suggested_queries: dict[str, str] = field(default_factory=dict)

    def recommendation(self) -> str:
        if self.paths.get("detail"):
            text = ("detail: run the full engine (mode 'detail'); every signal is available, including the "
                    "skill-weighted ps / ps_industry / ps_firm.")
        elif self.paths.get("consensus"):
            text = ("consensus: run mode 'consensus' for the consensus-only signals (revisions, breadth, "
                    "dispersion, sue, peer_sue); the skill-weighted signals need broker detail.")
        else:
            text = "neither path is complete: fix the missing tables or columns below (or map other ones)."
        if self.paths.get("benchmark"):
            text += " The vendor's StarMine tables are present: reconcile against them and test vendor_ps."
        if self.suggested_queries:
            text += (f" Rewritten queries for {', '.join(sorted(self.suggested_queries))} use only the columns that "
                     "exist: point the run file's source 'queries' at queries.json.")
        return text

    def to_markdown(self) -> str:
        out = ["# Data discovery", "", f"**Recommended path:** {self.recommendation()}", "",
               "| query | tables | columns | missing | ready |", "|---|---|---|---|---|"]
        for r in self.queries.itertuples():
            out.append(f"| {r.query} | {r.tables} | {r.n_columns} | {r.missing or '-'} | {'yes' if r.ready else 'NO'} |")
        if self.counts:
            out += ["", "## Row counts", "", "| table | rows |", "|---|---|"]
            out += [f"| {t} | {n} |" for t, n in self.counts.items()]
        for title, block in (("Probes", self.probes), ("Samples", self.samples)):
            if not block:
                continue
            out += ["", f"## {title}"]
            for name, res in block.items():
                q = PROBES.get(name, ("", ""))[0]
                out += ["", f"### {name}", q, ""]
                out.append(res if isinstance(res, str) else res.head(20).to_markdown(index=False)
                           if _has_tabulate() else res.head(20).to_string(index=False))
        return "\n".join(out)


def _has_tabulate() -> bool:
    try:
        import tabulate  # noqa: F401
        return True
    except ImportError:
        return False


def _run(conn, sql: str) -> pd.DataFrame | str:
    cur = conn.cursor()
    try:
        cur.execute(sql)
        cols = [d[0] for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)
    except Exception as exc:  # a probe is advisory: report and continue
        return f"failed: {type(exc).__name__}: {exc}"
    finally:
        cur.close()


def discover(conn, schema: str | None = "DBO", queries: Mapping[str, str] | None = None,
             probes: bool = False, samples: bool = False, counts: bool = False) -> Discovery:
    """Compare the database with what the queries need. Only reads metadata unless asked."""
    queries = dict(queries or default_queries())
    need = referenced_columns(queries)
    have = list_columns(conn, schema)
    have_set = set(zip(have["table"], have["column"]))
    types = dict(zip(zip(have["table"], have["column"]), have["data_type"]))
    need["present"] = [(t, c) in have_set for t, c in zip(need["table"], need["column"])]
    need["data_type"] = [types.get((t, c), "") for t, c in zip(need["table"], need["column"])]
    tables_present = set(have["table"])

    summary = []
    for name, grp in need.groupby("query", sort=False):
        missing = grp.loc[~grp["present"]]
        gone_tables = sorted(set(missing["table"]) - tables_present)
        gone_columns = [f"{t}.{c}" for t, c in missing.loc[missing["table"].isin(tables_present),
                                                            ["table", "column"]].itertuples(index=False)]
        miss_text = ", ".join([f"{t} (table)" for t in gone_tables] + gone_columns)
        summary.append({"query": name, "tables": ", ".join(sorted(set(grp["table"]))), "n_columns": len(grp),
                        "n_missing": len(missing), "ready": missing.empty, "missing": miss_text})
    qdf = pd.DataFrame(summary)
    ready = dict(zip(qdf["query"], qdf["ready"]))
    suggested = {}
    tresumper = set(have.loc[have["table"] == "TRESUMPER", "column"])
    if "consensus" in ready and not ready["consensus"] and tresumper:
        try:
            suggested["consensus"] = qa_v2_consensus_query(tresumper)
            ready["consensus"] = True
        except ValueError:
            pass
    paths = {p: all(ready.get(q, False) for q in qs) for p, qs in PATHS.items()}

    found = Discovery(columns=need, queries=qdf, paths=paths, suggested_queries=suggested)
    sch = schema or "main"
    if counts:
        for t in sorted(set(need["table"]) & tables_present):
            res = _run(conn, f"SELECT COUNT(*) AS N FROM {sch}.{t}")
            found.counts[t] = int(res.iloc[0, 0]) if isinstance(res, pd.DataFrame) else res
    if probes:
        for name, (_, sql) in PROBES.items():
            found.probes[name] = _run(conn, sql.format(schema=sch))
    if samples:
        for t in sorted(set(need["table"]) & tables_present):
            found.samples[t] = _run(conn, f"SELECT * FROM {sch}.{t} LIMIT 5")
    return found
