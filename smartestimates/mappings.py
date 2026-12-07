"""Raw-to-canonical mappings for the sources the team uses, plus Snowflake SQL templates.

A ``TableMap`` renames raw columns to canonical ones, derives a few (period_type from FPI
or PERTYPE, exclusion flags) and can filter rows. SQL templates return raw vendor
columns; the matching mapping then applies, so file extracts and Snowflake go through
identical code.

Vendor facts below come from the team's QA Direct schema docs (IBES Estimates v2 v1.8.6,
IBES v1.1.6, IBES PIT, TRBC) and their Snowflake SmartEstimate SQL. Anything the docs did
not settle is marked UNVERIFIED: check it with one query before relying on it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Mapping

import numpy as np
import pandas as pd

from .schema import DataBundle, SchemaError

Derive = Callable[[pd.DataFrame], pd.Series]


@dataclass(frozen=True)
class TableMap:
    columns: dict[str, str]                                   # canonical -> raw (required)
    optional: dict[str, str] = field(default_factory=dict)    # canonical -> raw (used if present)
    derive: dict[str, Derive] = field(default_factory=dict)   # canonical -> fn(raw frame)
    constants: dict[str, object] = field(default_factory=dict)
    keep: Derive | None = None                                # row filter on the raw frame

    def apply(self, raw: pd.DataFrame, table: str = "table") -> pd.DataFrame:
        df = raw.rename(columns=lambda c: str(c).upper())
        if self.keep is not None:
            df = df.loc[np.asarray(self.keep(df).fillna(False), dtype=bool)]
        missing = [r for r in self.columns.values() if r.upper() not in df.columns]
        if missing:
            raise SchemaError(f"{table}: raw columns {missing} not found (have {sorted(df.columns)[:20]})")
        out = pd.DataFrame(index=df.index)
        for canon, rawc in self.columns.items():
            out[canon] = df[rawc.upper()].to_numpy()
        for canon, rawc in self.optional.items():
            if rawc.upper() in df.columns:
                out[canon] = df[rawc.upper()].to_numpy()
        for canon, fn in self.derive.items():
            out[canon] = np.asarray(fn(df))
        for canon, value in self.constants.items():
            out[canon] = value
        return out.reset_index(drop=True)


@dataclass(frozen=True)
class SourceMap:
    estimates: TableMap
    actuals: TableMap
    securities: TableMap | None = None
    stops: TableMap | None = None
    exclusions: TableMap | None = None
    prices: TableMap | None = None

    def apply(self, raw: Mapping[str, pd.DataFrame]) -> DataBundle:
        def get(name: str):
            tm, df = getattr(self, name), raw.get(name)
            return None if tm is None or df is None else tm.apply(df, name)

        est, act = get("estimates"), get("actuals")
        if est is None or act is None:
            raise SchemaError("both 'estimates' and 'actuals' tables are required")
        return DataBundle(est, act, get("securities"), get("stops"), get("exclusions"), get("prices"))


def _col(df: pd.DataFrame, name: str, default=np.nan) -> pd.Series:
    return df[name] if name in df.columns else pd.Series(default, index=df.index)


# --- canonical (already in canonical column names) ---------------------------------------

def _identity(cols: list[str], optional: list[str]) -> TableMap:
    return TableMap(columns={c: c for c in cols}, optional={c: c for c in optional})


CANONICAL = SourceMap(
    estimates=_identity(
        ["security_id", "broker_id", "period_type", "period_end", "value", "estimate_date"],
        ["analyst_id", "available_date", "currency", "basis", "measure", "vendor_excluded"],
    ),
    actuals=_identity(["security_id", "period_type", "period_end", "actual_value"],
                      ["announce_date", "currency", "basis", "measure"]),
    securities=_identity(["security_id"], ["industry"]),
    stops=_identity(["security_id", "broker_id", "stop_start"], ["stop_end", "period_type", "period_end"]),
    exclusions=_identity(["security_id", "broker_id", "period_type", "period_end", "estimate_date", "exclude_start"],
                         ["exclude_end"]),
    prices=_identity(["security_id", "date", "price"], []),
)


# --- WRDS I/B/E/S (detail history ibes.det_epsus / det_epsint, actuals ibes.act_epsus) ----

def _fpi_type(df: pd.DataFrame) -> pd.Series:
    """FPI 1-5 = fiscal years ahead, 6-9 = quarters ahead (I/B/E/S convention)."""
    f = df["FPI"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    return pd.Series(np.select([f.isin(list("12345")), f.isin(list("6789"))], ["FY", "FQ"], default=None),
                     index=df.index, dtype=object)


def _pdicity_type(df: pd.DataFrame) -> pd.Series:
    p = df["PDICITY"].astype(str).str.strip().str.upper()
    return pd.Series(p.map({"ANN": "FY", "QTR": "FQ", "SAN": "FS"}), index=df.index, dtype=object)


def wrds(industry_col: str = "INDUSTRY") -> SourceMap:
    """WRDS column names. ANNDATS = estimate date; ACTDATS (when LSEG recorded it) bounds availability.

    REVDATS is overwritten as estimates are reconfirmed (it can even fall after the actual),
    so it is not point-in-time and is not used. Stops come from the stop_* tables (ASTPDATS,
    broker level), exclusions from exc_* (EXCDATS to EXCENDS). Industry is not in the
    detail file: supply a securities table with TICKER and ``industry_col`` (e.g. TRBC from
    tr_ibes.trbc, or dated GICS via ICLINK -> CCM -> comp.co_hgic).
    """
    return SourceMap(
        estimates=TableMap(
            columns={"security_id": "TICKER", "broker_id": "ESTIMATOR", "period_end": "FPEDATS",
                     "value": "VALUE", "estimate_date": "ANNDATS"},
            optional={"analyst_id": "ANALYS", "available_date": "ACTDATS", "measure": "MEASURE",
                      "currency": "CURR", "basis": "PDF", "vendor_excluded": "EXCLUDED"},
            derive={"period_type": _fpi_type},
        ),
        actuals=TableMap(
            columns={"security_id": "TICKER", "period_end": "PENDS", "actual_value": "VALUE",
                     "announce_date": "ANNDATS"},
            optional={"measure": "MEASURE", "currency": "CURR_ACT", "basis": "PDF"},
            derive={"period_type": _pdicity_type},
        ),
        securities=TableMap(columns={"security_id": "TICKER", "industry": industry_col}),
        stops=TableMap(
            columns={"security_id": "TICKER", "broker_id": "ESTIMATOR", "stop_start": "ASTPDATS"},
            optional={"period_end": "FPEDATS"},
            derive={"period_type": lambda df: _fpi_type(df) if "FPI" in df.columns else pd.Series(np.nan, index=df.index)},
        ),
        exclusions=TableMap(
            columns={"security_id": "TICKER", "broker_id": "ESTIMATOR", "period_end": "FPEDATS",
                     "estimate_date": "ANNDATS", "exclude_start": "EXCDATS"},
            optional={"exclude_end": "EXCENDS"},
            derive={"period_type": _fpi_type},
        ),
        prices=TableMap(columns={"security_id": "TICKER", "date": "DATE", "price": "PRICE"}),
    )


def wrds_actuals_from_detail(detail: pd.DataFrame) -> pd.DataFrame:
    """Actuals table (act_epsus layout) from the detail-with-actuals file's ACTUAL/ANNDATS_ACT."""
    d = detail.rename(columns=str.upper)
    a = pd.DataFrame({
        "TICKER": d["TICKER"], "PENDS": d["FPEDATS"], "VALUE": d["ACTUAL"], "ANNDATS": d["ANNDATS_ACT"],
        "PDICITY": _fpi_type(d).map({"FY": "ANN", "FQ": "QTR"}),
    })
    return a.dropna(subset=["VALUE"]).drop_duplicates(["TICKER", "PENDS", "PDICITY"])


# --- LSEG QA Direct, I/B/E/S Estimates v2 (TRE* tables) ----------------------------------

_V2_PERTYPE = {3: "FQ", 4: "FY", 5: "FS"}  # 1 LTG and 2 FM are not EPS periods we forecast


def _v2_type(df: pd.DataFrame) -> pd.Series:
    return pd.to_numeric(df["PERTYPE"], errors="coerce").map(_V2_PERTYPE).astype(object)


def _truthy(s: pd.Series) -> pd.Series:
    return s.astype(object).map(lambda v: str(v).strip().lower() in {"1", "true", "t", "y", "yes", "1.0"})


def qa_v2(strict_pit: bool = False) -> SourceMap:
    """Mapping for the QA_V2_QUERIES result sets.

    ActivationDate is when a record entered the database (strict point-in-time), but for
    backfilled history it is the load date, which would hide old estimates from a backtest.
    Default: EffectiveDate (UTC) as availability, as the team's SQL does.
    ``strict_pit=True``: availability = ActivationDate.
    """
    avail = "ACTIVATION_UTC" if strict_pit else "EFFECTIVE_UTC"
    return SourceMap(
        estimates=TableMap(
            columns={"security_id": "ESTPERMID", "broker_id": "BROKERID", "period_end": "PERENDDATE",
                     "value": "VALUE", "estimate_date": "ANNOUNCE_UTC", "available_date": avail},
            optional={"currency": "CURRENCY", "measure": "MEASURE"},
            derive={
                "period_type": _v2_type,
                # IsExcluded: left out of the I/B/E/S consensus. IsOpen = 0: no longer live.
                "vendor_excluded": lambda df: _truthy(_col(df, "ISEXCLUDED", 0)) | ~_truthy(_col(df, "ISOPEN", 1)),
            },
        ),
        actuals=TableMap(
            columns={"security_id": "ESTPERMID", "period_end": "PERENDDATE", "actual_value": "ACTUAL"},
            optional={"currency": "CURRENCY", "measure": "MEASURE"},
            derive={
                "period_type": _v2_type,
                "announce_date": (lambda df: pd.concat([pd.to_datetime(df["ANNOUNCE_UTC"]),
                                                        pd.to_datetime(_col(df, "ACTIVATION_UTC", pd.NaT))], axis=1).max(axis=1))
                if strict_pit else (lambda df: df["ANNOUNCE_UTC"]),
            },
        ),
        securities=TableMap(columns={"security_id": "ESTPERMID", "industry": "INDUSTRY"}),
        stops=TableMap(columns={"security_id": "ESTPERMID", "broker_id": "BROKERID", "stop_start": "RESTR_START_UTC"},
                       optional={"stop_end": "RESTR_END_UTC"}),
    )


# Snowflake SQL for QA Direct I/B/E/S v2. Placeholders: {schema} (e.g. DBO), and bind
# parameters {{measure}} (9 = EPS), {{start}} and {{end}}. Load from at least
# consensus_max_age_days (3 years by default) before the first as-of date you will run.
QA_V2_QUERIES: dict[str, str] = {
    # Detail estimates, consolidated basis, sell-side only, plus broker confirmations as
    # later records of the same number (joined exactly as the team's SMART_EST_DET query).
    "estimates": """
SELECT D.ESTPERMID, D.BROKERID, D.PERTYPE, D.PERENDDATE, D.MEASURE,
       D.DEFESTVALUE * COALESCE(D.DEFSCALE, 1) AS VALUE,
       D.DEFCURRPERMID AS CURRENCY,
       DATEADD(MINUTE, -COALESCE(D.ANNOUNCEOFFSET, 0), D.ANNOUNCEDATE) AS ANNOUNCE_UTC,
       DATEADD(MINUTE, -COALESCE(D.EFFECTIVEOFFSET, 0), D.EFFECTIVEDATE) AS EFFECTIVE_UTC,
       D.ACTIVATIONDATE AS ACTIVATION_UTC,
       D.ISEXCLUDED, D.ISOPEN
FROM {schema}.TREDETPER D
WHERE D.MEASURE = {{measure}} AND D.ISPARENT = FALSE AND COALESCE(D.ISPUBLIC, TRUE)
  AND D.PERTYPE IN (3, 4, 5)
  AND D.EFFECTIVEDATE >= {{start}} AND D.EFFECTIVEDATE < {{end}}
UNION ALL
SELECT D.ESTPERMID, D.BROKERID, D.PERTYPE, D.PERENDDATE, D.MEASURE,
       D.DEFESTVALUE * COALESCE(D.DEFSCALE, 1),
       D.DEFCURRPERMID,
       DATEADD(MINUTE, -COALESCE(D.ANNOUNCEOFFSET, 0), D.ANNOUNCEDATE),
       C.CONFIRMDATE,
       C.ACTIVATIONDATE,
       D.ISEXCLUDED, D.ISOPEN
FROM {schema}.TREDETCONFPER C
JOIN {schema}.TREDETPER D
  ON C.ESTPERMID = D.ESTPERMID AND C.MEASURE = D.MEASURE AND C.ISPARENT = D.ISPARENT
 AND C.PERTYPE = D.PERTYPE AND C.PERENDDATE = D.PERENDDATE AND C.FYEMONTH = D.FYEMONTH
 AND C.BROKERID = D.BROKERID
 AND DATEADD(MINUTE, -C.ESTEFFECTIVEOFFSET, C.ESTEFFECTIVEDATE) = DATEADD(MINUTE, -D.EFFECTIVEOFFSET, D.EFFECTIVEDATE)
 AND C.DOMAINACTION = 5 AND D.DOMAINACTION = 4
WHERE D.MEASURE = {{measure}} AND D.ISPARENT = FALSE AND COALESCE(D.ISPUBLIC, TRUE)
  AND D.PERTYPE IN (3, 4, 5)
  AND C.CONFIRMDATE >= {{start}} AND C.CONFIRMDATE < {{end}}
""",
    # Reported actuals. UNVERIFIED: DEFSCALE / DEFCURRPERMID / ANNOUNCEOFFSET names on TREACTRPT.
    "actuals": """
SELECT A.ESTPERMID, A.PERTYPE, A.PERENDDATE, A.MEASURE,
       A.DEFACTVALUE * COALESCE(A.DEFSCALE, 1) AS ACTUAL,
       A.DEFCURRPERMID AS CURRENCY,
       DATEADD(MINUTE, -COALESCE(A.ANNOUNCEOFFSET, 0), A.ANNOUNCEDATE) AS ANNOUNCE_UTC,
       A.ACTIVATIONDATE AS ACTIVATION_UTC
FROM {schema}.TREACTRPT A
WHERE A.MEASURE = {{measure}} AND A.ISPARENT = FALSE AND A.PERTYPE IN (3, 4, 5)
  AND A.PERENDDATE >= {{start}} AND A.PERENDDATE < {{end}}
""",
    # Broker restrictions ("stops"). The docs describe RESTRTYPE as Full or Partial;
    # the team's query filters RESTRTYPE = 'FR', which the docs do not list (UNVERIFIED):
    # run SELECT DISTINCT RESTRTYPE before adding a filter.
    "stops": """
SELECT R.ESTPERMID, R.BROKERID, R.RESTRTYPE,
       DATEADD(MINUTE, -COALESCE(R.EFFECTIVEOFFSET, 0), R.EFFECTIVEDATE) AS RESTR_START_UTC,
       DATEADD(MINUTE, -COALESCE(R.RESTREXPIREOFFSET, 0), R.RESTREXPIREDATE) AS RESTR_END_UTC
FROM {schema}.TREDETRESTR R
WHERE R.EFFECTIVEDATE < {{end}}
""",
    # TRBC industry group of the issuer, current classification. UNVERIFIED: joining
    # TREINFO.ORGPERMID (bigint) to RDCTRBCDATA.ORGID (int); the documented path goes via
    # the security master (VenType 49) and vw_IBES2Mapping. IBESPITIssue.TRBC is the
    # point-in-time alternative.
    "securities": """
SELECT I.ESTPERMID, M.INDGRPTRBCID AS INDUSTRY
FROM {schema}.TREINFO I
JOIN {schema}.RDCTRBCDATA T ON T.ORGID = I.ORGPERMID AND T.ISPRIMARY = 1 AND T.ENDDATE IS NULL
JOIN {schema}.RDCTRBCMAP M ON M.ACTTRBCID = T.TRBCID
""",
}

# Vendor numbers to reconcile against (see compare.py). Each row is valid from
# EFFECTIVE_UTC until EXPIRE_UTC (NULL = still current).
QA_V2_REFERENCE_QUERIES: dict[str, str] = {
    "consensus": """
SELECT S.ESTPERMID, S.PERTYPE, S.PERENDDATE,
       S.DEFMEANEST AS MEAN, S.DEFMEDIANEST AS MEDIAN, S.NUMESTS, S.NUMINCESTS,
       DATEADD(MINUTE, -COALESCE(S.EFFECTIVEOFFSET, 0), S.EFFECTIVEDATE) AS EFFECTIVE_UTC,
       DATEADD(MINUTE, -COALESCE(S.EXPIREOFFSET, 0), S.EXPIREDATE) AS EXPIRE_UTC
FROM {schema}.TRESUMPER S
WHERE S.MEASURE = {{measure}} AND S.ISPARENT = FALSE AND S.PERTYPE IN (3, 4, 5)
  AND S.EFFECTIVEDATE < {{end}} AND COALESCE(S.EXPIREDATE, '2079-09-09') >= {{start}}
""",
    "smart": """
SELECT S.ESTPERMID, S.PERTYPE, S.PERENDDATE,
       S.DEFSMARTEST AS SMART, S.PRESURPRISEPCT, S.PRESURPRISEFLAG, S.NUMINCESTS,
       DATEADD(MINUTE, -COALESCE(S.EFFECTIVEOFFSET, 0), S.EFFECTIVEDATE) AS EFFECTIVE_UTC,
       DATEADD(MINUTE, -COALESCE(S.EXPIREOFFSET, 0), S.EXPIREDATE) AS EXPIRE_UTC
FROM {schema}.TRESMARTSUMPER S
WHERE S.MEASURE = {{measure}} AND S.ISPARENT = FALSE AND S.PERTYPE IN (3, 4, 5)
  AND S.EFFECTIVEDATE < {{end}} AND COALESCE(S.EXPIREDATE, '2079-09-09') >= {{start}}
""",
    "smart_detail": """
SELECT S.ESTPERMID, S.PERTYPE, S.PERENDDATE, S.BROKERID, S.ESTEFFECTIVEDATE,
       S.SMARTISEXCLUDED, S.SMARTEXCLUDEDNOTE, S.SMARTESTWEIGHT, S.ACCURACYSCORE, S.STARRATING, S.BOLDCALLFLAG,
       DATEADD(MINUTE, -COALESCE(S.EFFECTIVEOFFSET, 0), S.EFFECTIVEDATE) AS EFFECTIVE_UTC,
       DATEADD(MINUTE, -COALESCE(S.EXPIREOFFSET, 0), S.EXPIREDATE) AS EXPIRE_UTC
FROM {schema}.TRESMARTDETPER S
WHERE S.MEASURE = {{measure}} AND S.ISPARENT = FALSE AND S.PERTYPE IN (3, 4, 5)
  AND S.EFFECTIVEDATE < {{end}} AND COALESCE(S.EXPIREDATE, '2079-09-09') >= {{start}}
""",
}


# --- LSEG QA Direct, legacy I/B/E/S US detail (IBD* tables) -------------------------------

_LEGACY_PERTYPE = {1: "FY", 2: "FQ"}  # UNVERIFIED for 2: the docs only confirm 1 = annual


def qa_legacy_us() -> SourceMap:
    """IBDESTL1 / IBDACTL1 / IBDSTPL1 / IBDEXCL1 result sets, as raw columns.

    IBDESTL1.CURRENCY_ holds the parent flag ('P'), not a currency: parent-basis rows are
    dropped so estimates match consolidated actuals. Stored values are split-adjusted as of
    each monthly run; rows appended from the daily feed may not be (the outlier rule
    catches the worst cases).
    """
    return SourceMap(
        estimates=TableMap(
            columns={"security_id": "CODE", "broker_id": "BROKER", "period_end": "PERDATE",
                     "value": "VALUE_", "estimate_date": "ESTDATE"},
            optional={"analyst_id": "ANALYST", "measure": "MEASURE"},
            derive={"period_type": lambda df: pd.to_numeric(df["PERTYPE"], errors="coerce").map(_LEGACY_PERTYPE).astype(object)},
            keep=lambda df: _col(df, "CURRENCY_", "").astype(str).str.strip().str.upper().ne("P"),
        ),
        actuals=TableMap(
            columns={"security_id": "CODE", "period_end": "PERDATE", "actual_value": "VALUE_", "announce_date": "RPTDATE"},
            optional={"measure": "MEASURE"},
            derive={"period_type": lambda df: df["PERTYPE"].astype(str).str.strip().str.upper().map({"A": "FY", "Q": "FQ"})},
        ),
        securities=TableMap(columns={"security_id": "CODE", "industry": "INDUSTRY"}),
        stops=TableMap(
            columns={"security_id": "CODE", "broker_id": "BROKER", "stop_start": "STOPDATE", "period_end": "PERDATE"},
            derive={"period_type": lambda df: pd.to_numeric(df["PERTYPE"], errors="coerce").map(_LEGACY_PERTYPE).astype(object)},
        ),
        exclusions=TableMap(
            columns={"security_id": "CODE", "broker_id": "BROKER", "period_end": "PERDATE",
                     "estimate_date": "ESTDATE", "exclude_start": "EXCLUDEDATE"},
            optional={"exclude_end": "ENDEXCLUDEDATE"},
            derive={"period_type": lambda df: pd.to_numeric(df["PERTYPE"], errors="coerce").map(_LEGACY_PERTYPE).astype(object)},
        ),
    )


MAPPINGS: dict[str, Callable[..., SourceMap]] = {
    "canonical": lambda **_: CANONICAL,
    "wrds": wrds,
    "qa_v2": qa_v2,
    "qa_legacy_us": lambda **_: qa_legacy_us(),
}
