"""Snowflake over its SQL API (HTTPS), and a guard that lets only read statements through.

The Python connector logs in with a password or token in the request body. The SQL API takes
a token (a programmatic access token, OAuth or key-pair JWT) in the ``Authorization`` header,
so a proxy that holds the token can add it to each request: in Claude Code cloud sessions, a
credential saved for the account's host is added by the session's proxy, and the token never
reaches this machine. Outside such a session, set ``SNOWFLAKE_TOKEN``.

Every statement, through either transport, passes ``assert_read_only`` first: one statement,
starting with SELECT, WITH, SHOW, DESCRIBE or EXPLAIN, and no data-changing keyword outside
quotes and comments. A read-only role on the Snowflake side is still the real guarantee.
"""
from __future__ import annotations

import os
import re
import time
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

import numpy as np
import pandas as pd


class ReadOnlyError(ValueError):
    """A statement that could change something; only reads are allowed."""


class SQLAPIError(RuntimeError):
    """Snowflake refused or failed a statement."""


_READ_FIRST = {"SELECT", "WITH", "SHOW", "DESCRIBE", "DESC", "EXPLAIN"}
_WRITE_WORDS = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|COPY|PUT|REMOVE|GRANT|REVOKE|"
                          r"UNDROP|CALL|EXECUTE|BEGIN|COMMIT|ROLLBACK)\b", re.I)
# Strings, quoted identifiers, $$-strings and comments, so that words inside them are not read as SQL.
_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"]|\"\")*\"|\$\$.*?\$\$|--[^\n]*|//[^\n]*|/\*.*?\*/", re.S)


def assert_read_only(sql: str) -> None:
    """Raise ReadOnlyError unless ``sql`` is a single read statement."""
    body = _QUOTED.sub(lambda m: " " if m.group(0)[:1] in "-/" else "''", sql).strip()
    body = body.rstrip(";").strip()
    if ";" in body:
        raise ReadOnlyError("only one statement at a time")
    first = re.match(r"[(\s]*([A-Za-z]+)", body)
    if not first or first.group(1).upper() not in _READ_FIRST:
        raise ReadOnlyError(f"only SELECT/WITH/SHOW/DESCRIBE/EXPLAIN statements are allowed, not "
                            f"{first.group(1).upper() if first else 'an empty statement'}")
    word = _WRITE_WORDS.search(body)
    if word:
        raise ReadOnlyError(f"the statement contains {word.group(1).upper()}; only reads are allowed")


class ReadOnlyConnection:
    """Wraps a DB-API connection: every cursor checks each statement with ``assert_read_only``."""

    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return _ReadOnlyCursor(self._conn.cursor())

    def close(self):
        self._conn.close()


class _ReadOnlyCursor:
    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=None):
        assert_read_only(sql)
        return self._cur.execute(sql) if params is None else self._cur.execute(sql, params)

    def __getattr__(self, name):              # description, fetchall, fetch_pandas_all, close
        return getattr(self._cur, name)


# --- SQL API ---------------------------------------------------------------------------------

_PYFORMAT = re.compile(r"%\((\w+)\)s")
_NAT = np.iinfo("int64").min                  # NaT in a datetime64 array


def _binding(value) -> dict:
    if value is None:
        return {"type": "TEXT", "value": None}
    if isinstance(value, (bool, np.bool_)):
        return {"type": "BOOLEAN", "value": str(bool(value)).lower()}
    if isinstance(value, (int, np.integer)):
        return {"type": "FIXED", "value": str(int(value))}
    if isinstance(value, (float, np.floating)):
        return {"type": "REAL", "value": repr(float(value))}
    return {"type": "TEXT", "value": str(value)}       # dates as text: Snowflake casts them in comparisons


def bind(sql: str, params) -> tuple[str, dict | None]:
    """``%(name)s`` (with a dict, as the Python connector takes them) or ``?`` (with a list)
    placeholders as SQL API positional bindings."""
    if params is None:
        return sql, None
    if isinstance(params, Mapping):
        values = [params[name] for name in _PYFORMAT.findall(sql)]
        sql = _PYFORMAT.sub("?", sql).replace("%%", "%")
    else:
        values = list(params)
    return sql, {str(i): _binding(v) for i, v in enumerate(values, 1)} or None


def _number(text) -> Decimal | None:
    try:
        return None if text is None else Decimal(text)
    except InvalidOperation:
        return None


def _column(values: list, meta: Mapping) -> pd.Series | pd.api.extensions.ExtensionArray:
    """One result column from the SQL API's strings (see Snowflake's "Handling responses")."""
    kind = str(meta.get("type", "text")).lower()
    if kind == "fixed" and not meta.get("scale"):
        return pd.array([None if (d := _number(v)) is None else int(d) for v in values], dtype="Int64")
    if kind in ("fixed", "real", "float", "decfloat"):
        return pd.Series([np.nan if v is None else float(v) for v in values], dtype="float64")
    if kind == "boolean":
        return pd.array([None if v is None else str(v).lower() == "true" for v in values], dtype="boolean")
    if kind == "date":
        if any(v is not None and "-" in v[1:] for v in values):          # a formatted date, not epoch days
            return pd.Series(pd.to_datetime(pd.Series(values, dtype=object), errors="coerce"))
        days = np.array([_NAT if v is None else int(v) for v in values], dtype="int64")
        return pd.Series(days.astype("datetime64[D]").astype("datetime64[s]"))     # int64 min is NaT
    if kind.startswith("timestamp"):
        first = [None if v is None else str(v).split(" ")[0] for v in values]   # TZ: "seconds offset"
        if any(v is not None and ("-" in v[1:] or ":" in v) for v in first):  # formatted, not epoch seconds
            return pd.Series(pd.to_datetime(pd.Series(first, dtype=object), errors="coerce", utc=True)
                             .dt.tz_localize(None))
        micros = np.array([_NAT if v is None else int(Decimal(v) * 1_000_000) for v in first], dtype="int64")
        return pd.Series(micros.astype("datetime64[us]"))                    # UTC for LTZ/TZ, wall clock for NTZ
    return pd.Series(values, dtype=object)                                   # text, time, variant, binary


def result_frame(rows: list, row_type: list) -> pd.DataFrame:
    names = [m["name"] for m in row_type]
    columns = list(zip(*rows)) if rows else [()] * len(names)
    df = pd.DataFrame({i: _column(list(col), meta) for i, (col, meta) in enumerate(zip(columns, row_type))})
    if not len(names):
        return pd.DataFrame()
    df.columns = names                       # duplicates survive, so the caller can refuse them
    return df


class SQLAPIConnection:
    """A small DB-API-style connection over ``POST /api/v2/statements``: ``cursor()``,
    ``execute(sql, params)``, ``description``, ``fetchall()``, ``fetch_pandas_all()``.

    ``account``: the account identifier (``myorg-myaccount``) or the full host. ``token``:
    leave it None in a cloud session whose proxy adds the credential for the host.
    """

    def __init__(self, account: str, warehouse: str | None = None, database: str | None = None,
                 schema: str | None = None, role: str | None = None, token: str | None = None,
                 token_type: str = "PROGRAMMATIC_ACCESS_TOKEN", timeout: int = 3600, session=None,
                 query_tag: str = "smartestimates", poll_seconds: float = 0.5):
        host = account if account.endswith(".snowflakecomputing.com") else f"{account}.snowflakecomputing.com"
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.snowflakecomputing\.com", host):
            raise ValueError(f"not a Snowflake account or host: {account!r}")
        self.host, self.base = host, f"https://{host}"
        self.context = {k: v for k, v in (("warehouse", warehouse), ("database", database), ("schema", schema),
                                          ("role", role)) if v}
        self.timeout, self.query_tag, self.poll_seconds = timeout, query_tag, poll_seconds
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        from . import __version__

        self.headers = {"Content-Type": "application/json", "Accept": "application/json",
                        "User-Agent": f"smartestimates/{__version__}", "X-Snowflake-Authorization-Token-Type": token_type}
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

    def cursor(self) -> "SQLAPICursor":
        return SQLAPICursor(self)

    def close(self) -> None:
        self.session.close()

    def _request(self, method: str, path: str, **kwargs):
        for attempt in range(6):
            response = self.session.request(method, self.base + path, headers=self.headers, timeout=(30, 600), **kwargs)
            if response.status_code not in (429, 503, 504) or attempt == 5:
                return response
            time.sleep(min(2 ** attempt, 30))

    def _check(self, response) -> dict:
        if response.status_code == 200:
            return response.json()
        try:
            info = response.json()
            detail = f"{info.get('code')}: {info.get('message')}"
        except ValueError:
            detail = response.text[:300]
        if response.status_code in (401, 403):
            raise SQLAPIError(f"Snowflake refused the credentials (HTTP {response.status_code}, {detail}). A token for "
                              f"{self.host} must be saved for this session, for a user and role that can read the tables.")
        raise SQLAPIError(f"Snowflake SQL API error (HTTP {response.status_code}): {detail}")

    def run(self, sql: str, params=None) -> pd.DataFrame:
        """Run one read statement and return its whole result."""
        sql, bindings = bind(sql, params)
        assert_read_only(sql)
        body: dict[str, Any] = {"statement": sql, "timeout": self.timeout, **self.context,
                                "parameters": {"query_tag": self.query_tag}}
        if bindings:
            body["bindings"] = bindings
        response = self._request("POST", "/api/v2/statements", params={"requestId": str(uuid.uuid4())}, json=body)
        deadline, delay = time.time() + self.timeout + 120, self.poll_seconds
        while response.status_code == 202:                     # still running: poll its handle
            if time.time() > deadline:
                raise SQLAPIError(f"statement did not finish within {self.timeout}s")
            handle = response.json()["statementHandle"]
            time.sleep(delay)
            delay = min(delay * 2, 5.0)
            response = self._request("GET", f"/api/v2/statements/{handle}")
        result = self._check(response)
        meta = result.get("resultSetMetaData") or {}
        rows = list(result.get("data") or [])
        for part in range(1, len(meta.get("partitionInfo") or [])):
            rows += self._check(self._request("GET", f"/api/v2/statements/{result['statementHandle']}",
                                              params={"partition": part})).get("data") or []
        return result_frame(rows, meta.get("rowType") or [])


class SQLAPICursor:
    def __init__(self, conn: SQLAPIConnection):
        self._conn, self._frame, self.description = conn, None, None

    def execute(self, sql: str, params=None) -> "SQLAPICursor":
        self._frame = self._conn.run(sql, params)
        self.description = [(c, None, None, None, None, None, True) for c in self._frame.columns]
        return self

    def fetch_pandas_all(self) -> pd.DataFrame:
        return self._frame

    def fetchall(self) -> list[tuple]:
        return list(self._frame.itertuples(index=False, name=None))

    def close(self) -> None:
        self._frame = None


def sql_api_connector(account: str | None = None, warehouse: str | None = None, database: str | None = None,
                      schema: str | None = None, role: str | None = None, **kwargs) -> Callable[[], SQLAPIConnection]:
    """A factory for SQL API connections. Settings default to SNOWFLAKE_ACCOUNT, _WAREHOUSE,
    _DATABASE, _SCHEMA and _ROLE; the token to SNOWFLAKE_TOKEN, or to the session's proxy."""
    given = {"account": account, "warehouse": warehouse, "database": database, "schema": schema, "role": role}
    settings = {k: v or os.environ.get(f"SNOWFLAKE_{k.upper()}") for k, v in given.items()}
    if not settings["account"]:
        raise ValueError("the Snowflake SQL API needs an account: 'account' in the run file's source, or SNOWFLAKE_ACCOUNT")
    token = kwargs.pop("token", None) or os.environ.get("SNOWFLAKE_TOKEN")
    return lambda: SQLAPIConnection(**settings, token=token, **kwargs)
