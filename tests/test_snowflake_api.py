"""The read-only guard and the Snowflake SQL API client, against a fake HTTP session."""
import json

import numpy as np
import pandas as pd
import pytest

from smartestimates.snowflake_api import (ReadOnlyConnection, ReadOnlyError, SQLAPIConnection, SQLAPIError,
                                          assert_read_only, bind, result_frame)
from smartestimates.sources import SQLSource


@pytest.mark.parametrize("sql", [
    "SELECT 1", "  select * from DBO.TREDETPER where X = ?;", "WITH a AS (SELECT 1) SELECT * FROM a",
    "(SELECT 1) UNION ALL (SELECT 2)", "SHOW TABLES IN SCHEMA DBO", "DESCRIBE TABLE DBO.TRESUMPER",
    "SELECT 'DROP TABLE x; DELETE' AS note -- INSERT INTO y\n FROM t",
    "SELECT \"UPDATE\" FROM t /* CREATE TABLE z */", "SELECT UPDATEDATE, DELETED FROM t",
])
def test_reads_pass_the_guard(sql):
    assert_read_only(sql)


@pytest.mark.parametrize("sql", [
    "INSERT INTO t VALUES (1)", "CREATE TABLE t AS SELECT 1", "DROP TABLE t", "  -- comment\n DELETE FROM t",
    "SELECT 1; DROP TABLE t", "SELECT 1; SELECT 2", "WITH a AS (SELECT 1) INSERT INTO t SELECT * FROM a",
    "PUT file:///tmp/x @stage", "COPY INTO t FROM @stage", "CALL proc()", "MERGE INTO t USING s ON 1=1",
    "USE ROLE ACCOUNTADMIN", "", "GRANT SELECT ON t TO ROLE r",
])
def test_writes_and_extra_statements_are_refused(sql):
    with pytest.raises(ReadOnlyError):
        assert_read_only(sql)


def test_the_connector_is_wrapped_read_only():
    class Cur:
        def __init__(self):
            self.ran = []
        def execute(self, sql, params=None):
            self.ran.append(sql)
        description = [("A",)]

    class Conn:
        def __init__(self):
            self.cur = Cur()
        def cursor(self):
            return self.cur
        def close(self):
            pass

    raw = Conn()
    conn = ReadOnlyConnection(raw)
    conn.cursor().execute("SELECT 1")
    with pytest.raises(ReadOnlyError):
        conn.cursor().execute("DELETE FROM t")
    assert raw.cur.ran == ["SELECT 1"] and conn.cursor().description == [("A",)]


def test_bindings_from_pyformat_or_qmark():
    sql, b = bind("SELECT * FROM t WHERE d >= %(start)s AND m = %(measure)s AND n LIKE 'x%%' AND e < %(start)s",
                  {"start": "2021-01-01", "measure": 9})
    assert sql == "SELECT * FROM t WHERE d >= ? AND m = ? AND n LIKE 'x%' AND e < ?"
    assert b == {"1": {"type": "TEXT", "value": "2021-01-01"}, "2": {"type": "FIXED", "value": "9"},
                 "3": {"type": "TEXT", "value": "2021-01-01"}}
    assert bind("SELECT ?, ?", [1.5, True])[1] == {"1": {"type": "REAL", "value": "1.5"}, "2": {"type": "BOOLEAN", "value": "true"}}
    assert bind("SELECT '100%'", None) == ("SELECT '100%'", None)


ROW_TYPE = [
    {"name": "ESTPERMID", "type": "fixed", "scale": 0}, {"name": "VALUE", "type": "fixed", "scale": 4},
    {"name": "STD", "type": "real"}, {"name": "CURRENCY", "type": "text"}, {"name": "ISEXCLUDED", "type": "boolean"},
    {"name": "PERENDDATE", "type": "date"}, {"name": "EFFECTIVE_UTC", "type": "timestamp_ntz"},
    {"name": "STAMP_TZ", "type": "timestamp_tz"},
]


def test_values_are_converted_by_type():
    rows = [["30064817552", "1.2345", "0.30000000000000004", "USD", "true", "19723", "1704412800.123456000",
             "1704412800.000000000 1500"],
            [None, None, None, None, None, None, None, None],
            ["9007199254740993", "-0.5000", "1e-300", "EUR", "false", "2932896", "-86400.500000000", None]]
    df = result_frame(rows, ROW_TYPE)
    assert df["ESTPERMID"].dtype == "Int64" and df["ESTPERMID"].tolist()[::2] == [30064817552, 9007199254740993]
    assert df["VALUE"].tolist()[0] == 1.2345 and np.isnan(df["VALUE"].iloc[1])
    assert df["STD"].iloc[0] == 0.30000000000000004                           # exact, not rounded by a parser
    assert df["ISEXCLUDED"].tolist() == [True, pd.NA, False]
    assert df["PERENDDATE"].iloc[0] == pd.Timestamp("2024-01-01") and pd.isna(df["PERENDDATE"].iloc[1])
    assert str(df["PERENDDATE"].iloc[2].date()) == "9999-12-31"              # "no end" survives the transport
    assert df["EFFECTIVE_UTC"].iloc[0] == pd.Timestamp("2024-01-05 00:00:00.123456")
    assert df["EFFECTIVE_UTC"].iloc[2] == pd.Timestamp("1969-12-30 23:59:59.500")
    assert df["STAMP_TZ"].iloc[0] == pd.Timestamp("2024-01-05")              # the UTC instant
    assert result_frame([], ROW_TYPE).columns.tolist() == [m["name"] for m in ROW_TYPE]


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeSnowflake:
    """Answers like the SQL API: a slow statement (202, then 200) with two partitions."""

    def __init__(self, rows=None, status=200, row_type=None):
        self.calls, self.rows, self.status = [], rows or [["1", "a"], ["2", "b"], ["3", "c"]], status
        self.row_type = row_type or [{"name": "ID", "type": "fixed", "scale": 0}, {"name": "NAME", "type": "text"}]

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params, "json": json})
        if self.status != 200:
            return FakeResponse(self.status, {"code": "390303", "message": "Invalid OAuth access token."})
        if method == "POST":
            return FakeResponse(202, {"statementHandle": "h-1", "code": "333334"})
        if params and "partition" in params:
            return FakeResponse(200, {"data": self.rows[2:]})
        meta = {"rowType": self.row_type, "partitionInfo": [{"rowCount": 2}, {"rowCount": len(self.rows) - 2}]}
        return FakeResponse(200, {"statementHandle": "h-1", "resultSetMetaData": meta, "data": self.rows[:2]})

    def close(self):
        pass


def test_a_slow_statement_with_two_partitions():
    fake = FakeSnowflake()
    conn = SQLAPIConnection("myorg-myacct", warehouse="WH", database="QA", role="READER", session=fake, poll_seconds=0)
    cur = conn.cursor().execute("SELECT ID, NAME FROM {x} WHERE D >= %(start)s".replace("{x}", "DBO.T"),
                                {"start": "2021-01-01"})
    df = cur.fetch_pandas_all()
    assert df["ID"].tolist() == [1, 2, 3] and df["NAME"].tolist() == ["a", "b", "c"]
    assert cur.fetchall()[0] == (1, "a") and [d[0] for d in cur.description] == ["ID", "NAME"]
    post, poll, part = fake.calls
    assert post["url"] == "https://myorg-myacct.snowflakecomputing.com/api/v2/statements"
    assert post["json"]["statement"] == "SELECT ID, NAME FROM DBO.T WHERE D >= ?"
    assert post["json"]["bindings"] == {"1": {"type": "TEXT", "value": "2021-01-01"}}
    assert {k: post["json"][k] for k in ("warehouse", "database", "role")} == {"warehouse": "WH", "database": "QA", "role": "READER"}
    assert post["json"]["parameters"]["query_tag"] == "smartestimates"
    assert "Authorization" not in post["headers"]               # the session's proxy adds the token
    assert post["headers"]["X-Snowflake-Authorization-Token-Type"] == "PROGRAMMATIC_ACCESS_TOKEN"
    assert poll["url"].endswith("/api/v2/statements/h-1") and part["params"] == {"partition": 1}


def test_refusals_are_explained():
    conn = SQLAPIConnection("myorg-myacct.snowflakecomputing.com", session=FakeSnowflake(status=401))
    with pytest.raises(SQLAPIError, match="refused the credentials"):
        conn.run("SELECT 1")
    with pytest.raises(ReadOnlyError):
        SQLAPIConnection("acct", session=FakeSnowflake()).run("DELETE FROM t")
    with pytest.raises(ValueError, match="not a Snowflake account"):
        SQLAPIConnection("evil.example.com/x", session=FakeSnowflake())


def test_a_sql_source_runs_over_the_sql_api_and_refuses_duplicate_columns():
    from smartestimates.mappings import CANONICAL

    rows = [["S1", "FQ", "19813", "1.5", "19830"]]
    row_type = [{"name": n, "type": t} for n, t in (("SECURITY_ID", "text"), ("PERIOD_TYPE", "text"),
                                                    ("PERIOD_END", "date"), ("ACTUAL_VALUE", "real"),
                                                    ("ANNOUNCE_DATE", "date"))]
    fake = FakeSnowflake(rows=rows * 3, row_type=row_type)
    src = SQLSource(lambda: SQLAPIConnection("acct", session=fake, poll_seconds=0),
                    {"actuals": "SELECT * FROM {schema}.A WHERE X <= {{end}}", "consensus": "SELECT * FROM {schema}.C"},
                    CANONICAL, paramstyle="pyformat", schema="DBO", workers=2)
    raw = src.fetch(end="2026-12-31")
    assert len(raw["actuals"]) == 3 and raw["actuals"]["PERIOD_END"].iloc[0] == pd.Timestamp("2024-03-31")
    dup = FakeSnowflake(rows=[["1", "2"]], row_type=[{"name": "ID", "type": "text"}, {"name": "id", "type": "text"}])
    with pytest.raises(RuntimeError, match="duplicate column names"):
        SQLSource(lambda: SQLAPIConnection("acct", session=dup, poll_seconds=0), {"actuals": "SELECT 1"},
                  CANONICAL).fetch()
