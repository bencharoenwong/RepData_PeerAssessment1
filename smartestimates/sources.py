"""Where raw tables come from: in-memory frames, files, or any database (Snowflake included).

Every source returns a canonical ``DataBundle`` through a ``SourceMap``, so the rest of the
pipeline never sees vendor column names.
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping

import pandas as pd

from .mappings import QA_V2_QUERIES, SourceMap, qa_v2
from .schema import DataBundle

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
_UNIVERSE = re.compile(r"\{universe:(\w+)(?:\.(\w+))?\}")
_ID = re.compile(r"[A-Za-z0-9_.:-]+")


def universe_ids(universe) -> list[str]:
    """A universe given as a list of ids, checked: not a single string, not empty."""
    if isinstance(universe, (str, bytes)) or not isinstance(universe, (list, tuple, set, frozenset, pd.Series)):
        raise ValueError(f"universe must be a list of ids or {{'sql': ...}}, not {type(universe).__name__}")
    return [str(u) for u in universe]


def universe_clause(universe) -> str | None:
    """SQL for the securities to load: a list of ids (checked: letters, digits, _ . : -) or
    {"sql": "SELECT ESTPERMID FROM {schema}.MY_UNIVERSE"} (your own subquery). None = every security."""
    if universe is None:
        return None
    if isinstance(universe, Mapping):
        return str(universe["sql"])
    ids = universe_ids(universe)
    bad = [u for u in ids if not _ID.fullmatch(u)]
    if bad or not ids:
        raise ValueError(f"universe ids must be letters, digits, _ . : - (got {bad[:3] or 'none'})")
    return ", ".join(f"'{u}'" for u in ids)


class FrameSource:
    """Raw tables already in memory, e.g. pulled by your own code."""

    def __init__(self, tables: Mapping[str, pd.DataFrame], mapping: SourceMap):
        self.tables, self.mapping = dict(tables), mapping

    def load(self) -> DataBundle:
        return self.mapping.apply(self.tables)


def read_table(path: str | Path, text_columns=(), **kwargs) -> pd.DataFrame:
    """A table from .csv(.gz), .parquet or .xlsx. ``text_columns`` (any case) are read as text,
    so codes keep their leading zeros ("0100" stays "0100", not 100)."""
    p = str(path).lower()
    is_csv, is_excel = p.endswith((".csv", ".csv.gz", ".txt")), p.endswith((".xlsx", ".xls"))
    if text_columns and (is_csv or is_excel) and "dtype" not in kwargs:
        header = (pd.read_csv(path, nrows=0, **{k: v for k, v in kwargs.items() if k in ("sep", "encoding")})
                  if is_csv else pd.read_excel(path, nrows=0, **{k: v for k, v in kwargs.items() if k == "sheet_name"}))
        wanted = {str(c).upper() for c in text_columns}
        kwargs = {**kwargs, "dtype": {c: str for c in header.columns if str(c).upper() in wanted}}
    if is_csv:      # round_trip: the default float parser can be one unit off in the last place
        return pd.read_csv(path, low_memory=False, **{"float_precision": "round_trip", **kwargs})
    if p.endswith(".parquet"):
        return pd.read_parquet(path, **kwargs)
    if is_excel:
        return pd.read_excel(path, **kwargs)
    raise ValueError(f"unsupported file type: {path} (use .csv, .csv.gz, .parquet or .xlsx)")


class FileSource:
    """One file per table, e.g. {'estimates': 'det_epsus.csv', 'actuals': 'act_epsus.csv'}."""

    def __init__(self, paths: Mapping[str, str | Path], mapping: SourceMap, **read_kwargs):
        self.paths, self.mapping, self.read_kwargs = dict(paths), mapping, read_kwargs

    def load(self) -> DataBundle:
        def read(name, path):
            tm = getattr(self.mapping, name, None)
            return read_table(path, tm.text_columns() if tm is not None else (), **self.read_kwargs)

        return self.mapping.apply({name: read(name, p) for name, p in self.paths.items()})


def render(sql: str, params: Mapping[str, Any], paramstyle: str, schema: str | None = None,
           universe: str | None = None) -> tuple[str, Any]:
    """Turn ``{{name}}`` placeholders into the driver's bind style; ``{schema}`` is substituted,
    and ``{universe:X}`` becomes ``X.ESTPERMID IN (<universe>)`` (``{universe:X.TICKER}``:
    another id column), or TRUE without a universe."""
    sql = _UNIVERSE.sub(lambda m: f"{m.group(1)}.{m.group(2) or 'ESTPERMID'} IN ({universe})" if universe else "TRUE", sql)
    if schema is not None:                    # after the universe, which may be a subquery naming {schema}
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$.]*", schema):
            raise ValueError(f"invalid schema name: {schema!r}")
        sql = sql.replace("{schema}", schema)
    names = _PLACEHOLDER.findall(sql)
    missing = sorted(set(names) - set(params))
    if missing:
        raise KeyError(f"SQL needs parameters {missing}")
    if paramstyle == "named":
        return _PLACEHOLDER.sub(r":\1", sql), {n: params[n] for n in set(names)}
    if paramstyle == "pyformat":
        return _PLACEHOLDER.sub(r"%(\1)s", sql.replace("%", "%%")), {n: params[n] for n in set(names)}
    if paramstyle == "qmark":
        return _PLACEHOLDER.sub("?", sql), [params[n] for n in names]
    if paramstyle == "format":
        return _PLACEHOLDER.sub("%s", sql.replace("%", "%%")), [params[n] for n in names]
    if paramstyle == "numeric":
        counter = iter(range(1, len(names) + 1))
        return _PLACEHOLDER.sub(lambda _: f":{next(counter)}", sql), [params[n] for n in names]
    raise ValueError(f"unsupported paramstyle {paramstyle!r}")


def _fetch(conn, sql: str, bound) -> pd.DataFrame:
    cur = conn.cursor()
    try:
        cur.execute(sql, bound)
        fetch_pandas = getattr(cur, "fetch_pandas_all", None)
        if fetch_pandas is not None:
            try:
                return fetch_pandas()
            except Exception:  # pyarrow missing or unsupported types: fall back to rows
                cur.execute(sql, bound)
        cols = [d[0] for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)
    finally:
        cur.close()


class SQLSource:
    """Any DB-API 2.0 connection plus one query per table (placeholders ``{{name}}``).

    ``connect`` is a connection or a zero-argument factory. With a factory, each query gets
    its own connection (closed afterwards) and up to ``workers`` queries run at once.
    ``universe``: optional securities filter for ``{universe:X}`` placeholders (see
    ``universe_clause``), e.g. to try a run on 200 stocks or to split a global run by region.
    """

    def __init__(self, connect, queries: Mapping[str, str], mapping: SourceMap,
                 paramstyle: str = "named", schema: str | None = None, params: Mapping[str, Any] | None = None,
                 universe=None, workers: int = 1):
        self.connect, self.queries, self.mapping = connect, dict(queries), mapping
        self.paramstyle, self.schema, self.params = paramstyle, schema, dict(params or {})
        self.universe, self.workers = universe_clause(universe), workers

    def rendered(self, **params) -> dict[str, tuple[str, Any]]:
        """The exact SQL and bind values each query will run with (also recorded by ``pull``)."""
        p = {**self.params, **params}
        return {name: render(sql, p, self.paramstyle, self.schema, self.universe) for name, sql in self.queries.items()}

    def fetch(self, **params) -> dict[str, pd.DataFrame]:
        jobs = self.rendered(**params)
        owned = not hasattr(self.connect, "cursor")   # a factory for connections, not a live one

        def run(name, conn):
            try:
                frame = _fetch(conn, *jobs[name])
            except Exception as exc:
                raise RuntimeError(f"query {name!r} failed: {exc}") from exc
            upper = pd.Index([str(c).upper() for c in frame.columns])
            if upper.has_duplicates:
                raise RuntimeError(f"query {name!r} returns duplicate column names "
                                   f"{sorted(set(upper[upper.duplicated()]))}: give them distinct aliases")
            return frame

        if not owned:
            return {name: run(name, self.connect) for name in jobs}

        def own(name):
            conn = self.connect()
            try:
                return run(name, conn)
            finally:
                conn.close()

        if self.workers > 1 and len(jobs) > 1:
            with ThreadPoolExecutor(max_workers=min(self.workers, len(jobs))) as pool:
                frames = dict(zip(jobs, pool.map(own, jobs)))
            return {name: frames[name] for name in jobs}
        return {name: own(name) for name in jobs}

    def load(self, **params) -> DataBundle:
        return self.mapping.apply(self.fetch(**params))


_SNOWFLAKE_ENV = {
    "account": "SNOWFLAKE_ACCOUNT", "user": "SNOWFLAKE_USER", "password": "SNOWFLAKE_PASSWORD",
    "authenticator": "SNOWFLAKE_AUTHENTICATOR", "role": "SNOWFLAKE_ROLE", "warehouse": "SNOWFLAKE_WAREHOUSE",
    "database": "SNOWFLAKE_DATABASE", "schema": "SNOWFLAKE_SCHEMA", "private_key_file": "SNOWFLAKE_PRIVATE_KEY_FILE",
}


def snowflake_connector(connect_kwargs: Mapping[str, Any] | None = None, connection: str = "connector") -> Callable[[], Any]:
    """A factory for read-only Snowflake connections: every statement must be a single read
    (``snowflake_api.assert_read_only``).

    ``connection="connector"``: the Python connector, with credentials from SNOWFLAKE_*
    environment variables (or ``connect_kwargs``), never from code or run files.
    ``connection="sql_api"``: the SQL API over HTTPS with a token in the request header
    (``snowflake_api``); ``connect_kwargs`` holds account, warehouse, database, schema, role.
    """
    from .snowflake_api import ReadOnlyConnection, sql_api_connector

    if connection == "sql_api":
        return sql_api_connector(**dict(connect_kwargs or {}))
    if connection != "connector":
        raise ValueError(f"connection must be 'connector' or 'sql_api', not {connection!r}")
    try:
        import snowflake.connector
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ImportError("Snowflake needs `pip install snowflake-connector-python` (or \"connection\": \"sql_api\")") from exc
    kwargs = {k: os.environ[v] for k, v in _SNOWFLAKE_ENV.items() if os.environ.get(v)}
    kwargs.setdefault("session_parameters", {"QUERY_TAG": "smartestimates"})
    kwargs.update(connect_kwargs or {})
    return lambda: ReadOnlyConnection(snowflake.connector.connect(**kwargs))


def snowflake_source(queries: Mapping[str, str] | None = None, mapping: SourceMap | None = None,
                     table_schema: str = "DBO", strict_pit: bool = False, measure: int = 9,
                     connect_kwargs: Mapping[str, Any] | None = None, tables=None, universe=None,
                     workers: int = 4, connection: str = "connector") -> SQLSource:
    """QA Direct I/B/E/S v2 on Snowflake. Call ``.load(start=..., end=...)``.

    ``queries`` replace the default ones by name (e.g. a consensus query written by
    ``discover``); ``tables`` keeps only those queries (e.g. ["actuals", "consensus",
    "securities"] when there is no broker detail); ``universe`` restricts the securities;
    ``workers`` queries run at once, each on its own connection. ``connection``: "connector"
    (the Python connector) or "sql_api" (HTTPS with a token; see ``snowflake_connector``).
    Every statement is checked to be a read.
    """
    if universe is not None and not isinstance(universe, Mapping) and len(universe_ids(universe)) > 16_000:
        raise ValueError("Snowflake takes at most 16,384 values in an IN list: put the ids in a table and give "
                         "{'sql': 'SELECT ESTPERMID FROM {schema}.MY_UNIVERSE'} instead")
    q = {**QA_V2_QUERIES, **dict(queries or {})}
    if tables is not None:
        unknown = set(tables) - set(q)
        if unknown:
            raise KeyError(f"no query for tables {sorted(unknown)} (have {sorted(q)})")
        q = {k: v for k, v in q.items() if k in set(tables)}
    return SQLSource(snowflake_connector(connect_kwargs, connection), q, mapping or qa_v2(strict_pit=strict_pit),
                     paramstyle="pyformat", schema=table_schema, params={"measure": measure},
                     universe=universe, workers=workers)
