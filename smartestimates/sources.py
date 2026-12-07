"""Where raw tables come from: in-memory frames, files, or any database (Snowflake included).

Every source returns a canonical ``DataBundle`` through a ``SourceMap``, so the rest of the
pipeline never sees vendor column names.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping

import pandas as pd

from .mappings import QA_V2_QUERIES, SourceMap, qa_v2
from .schema import DataBundle

_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


class FrameSource:
    """Raw tables already in memory, e.g. pulled by your own code."""

    def __init__(self, tables: Mapping[str, pd.DataFrame], mapping: SourceMap):
        self.tables, self.mapping = dict(tables), mapping

    def load(self) -> DataBundle:
        return self.mapping.apply(self.tables)


def read_table(path: str | Path, **kwargs) -> pd.DataFrame:
    p = str(path).lower()
    if p.endswith((".csv", ".csv.gz", ".txt")):
        return pd.read_csv(path, low_memory=False, **kwargs)
    if p.endswith(".parquet"):
        return pd.read_parquet(path, **kwargs)
    if p.endswith((".xlsx", ".xls")):
        return pd.read_excel(path, **kwargs)
    raise ValueError(f"unsupported file type: {path} (use .csv, .csv.gz, .parquet or .xlsx)")


class FileSource:
    """One file per table, e.g. {'estimates': 'det_epsus.csv', 'actuals': 'act_epsus.csv'}."""

    def __init__(self, paths: Mapping[str, str | Path], mapping: SourceMap, **read_kwargs):
        self.paths, self.mapping, self.read_kwargs = dict(paths), mapping, read_kwargs

    def load(self) -> DataBundle:
        return self.mapping.apply({name: read_table(p, **self.read_kwargs) for name, p in self.paths.items()})


def render(sql: str, params: Mapping[str, Any], paramstyle: str, schema: str | None = None) -> tuple[str, Any]:
    """Turn ``{{name}}`` placeholders into the driver's bind style; ``{schema}`` is substituted."""
    if schema is not None:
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

    ``connect`` is a connection or a zero-argument factory (closed after loading).
    """

    def __init__(self, connect, queries: Mapping[str, str], mapping: SourceMap,
                 paramstyle: str = "named", schema: str | None = None, params: Mapping[str, Any] | None = None):
        self.connect, self.queries, self.mapping = connect, dict(queries), mapping
        self.paramstyle, self.schema, self.params = paramstyle, schema, dict(params or {})

    def fetch(self, **params) -> dict[str, pd.DataFrame]:
        p = {**self.params, **params}
        owned = not hasattr(self.connect, "cursor")   # a live connection, or a factory for one
        conn = self.connect() if owned else self.connect
        try:
            return {name: _fetch(conn, *render(sql, p, self.paramstyle, self.schema)) for name, sql in self.queries.items()}
        finally:
            if owned:
                conn.close()

    def load(self, **params) -> DataBundle:
        return self.mapping.apply(self.fetch(**params))


_SNOWFLAKE_ENV = {
    "account": "SNOWFLAKE_ACCOUNT", "user": "SNOWFLAKE_USER", "password": "SNOWFLAKE_PASSWORD",
    "authenticator": "SNOWFLAKE_AUTHENTICATOR", "role": "SNOWFLAKE_ROLE", "warehouse": "SNOWFLAKE_WAREHOUSE",
    "database": "SNOWFLAKE_DATABASE", "schema": "SNOWFLAKE_SCHEMA", "private_key_file": "SNOWFLAKE_PRIVATE_KEY_FILE",
}


def snowflake_connector(connect_kwargs: Mapping[str, Any] | None = None) -> Callable[[], Any]:
    """A factory for Snowflake connections. Credentials come from SNOWFLAKE_* environment
    variables (or ``connect_kwargs``), never from code or run files."""
    try:
        import snowflake.connector
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise ImportError("Snowflake needs `pip install snowflake-connector-python`") from exc
    kwargs = {k: os.environ[v] for k, v in _SNOWFLAKE_ENV.items() if os.environ.get(v)}
    kwargs.update(connect_kwargs or {})
    return lambda: snowflake.connector.connect(**kwargs)


def snowflake_source(queries: Mapping[str, str] | None = None, mapping: SourceMap | None = None,
                     table_schema: str = "DBO", strict_pit: bool = False, measure: int = 9,
                     connect_kwargs: Mapping[str, Any] | None = None, tables=None) -> SQLSource:
    """QA Direct I/B/E/S v2 on Snowflake. Call ``.load(start=..., end=...)``.

    ``queries`` replace the default ones by name (e.g. a consensus query written by
    ``discover``); ``tables`` keeps only those queries (e.g. ["actuals", "consensus",
    "securities"] when there is no broker detail).
    """
    q = {**QA_V2_QUERIES, **dict(queries or {})}
    if tables is not None:
        unknown = set(tables) - set(q)
        if unknown:
            raise KeyError(f"no query for tables {sorted(unknown)} (have {sorted(q)})")
        q = {k: v for k, v in q.items() if k in set(tables)}
    return SQLSource(snowflake_connector(connect_kwargs), q, mapping or qa_v2(strict_pit=strict_pit),
                     paramstyle="pyformat", schema=table_schema, params={"measure": measure})
