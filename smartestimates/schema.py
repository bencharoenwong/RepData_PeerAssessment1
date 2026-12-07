"""Canonical table layouts. Every data source is mapped into these before anything else runs.

Column kinds: ``id`` (string key), ``date`` (day resolution), ``float``, ``bool``.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

TARGET = ["security_id", "period_type", "period_end"]

# name -> (kind, required, default for optional columns)
SPECS: dict[str, dict[str, tuple[str, bool, object]]] = {
    "estimates": {
        "security_id": ("id", True, None),
        "broker_id": ("id", True, None),
        "analyst_id": ("id", False, np.nan),
        "period_type": ("id", True, None),
        "period_end": ("date", True, None),
        "value": ("float", True, None),
        # When the estimate was made (information date; drives recency).
        "estimate_date": ("date", True, None),
        # When this record could first be seen (point-in-time). Defaults to estimate_date.
        # A confirmation of an unchanged estimate is a later record with the same
        # estimate_date and a later available_date.
        "available_date": ("date", False, pd.NaT),
        "currency": ("id", False, np.nan),
        "basis": ("id", False, np.nan),
        "measure": ("id", False, np.nan),
        "vendor_excluded": ("bool", False, False),
    },
    "actuals": {
        "security_id": ("id", True, None),
        "period_type": ("id", True, None),
        "period_end": ("date", True, None),
        "actual_value": ("float", True, None),
        "announce_date": ("date", False, pd.NaT),
        "currency": ("id", False, np.nan),
        "basis": ("id", False, np.nan),
        "measure": ("id", False, np.nan),
    },
    "securities": {
        "security_id": ("id", True, None),
        "industry": ("id", False, np.nan),
    },
    # A coverage stop (WRDS stop files) excludes the broker's estimates made before
    # stop_start from stop_start onward; a new estimate resumes coverage. A restriction
    # (is_restriction, QA v2 TREDETRESTR) excludes every estimate of the broker while it is
    # active, from stop_start until stop_end (empty = still active).
    # period_type / period_end empty = the stop covers every period of the security.
    "stops": {
        "security_id": ("id", True, None),
        "broker_id": ("id", True, None),
        "stop_start": ("date", True, None),
        "stop_end": ("date", False, pd.NaT),
        "period_type": ("id", False, np.nan),
        "period_end": ("date", False, pd.NaT),
        "is_restriction": ("bool", False, False),
    },
    # Vendor exclusion of one estimate record for a window of time.
    "exclusions": {
        "security_id": ("id", True, None),
        "broker_id": ("id", True, None),
        "period_type": ("id", True, None),
        "period_end": ("date", True, None),
        "estimate_date": ("date", True, None),
        "exclude_start": ("date", True, None),
        "exclude_end": ("date", False, pd.NaT),
    },
    "prices": {
        "security_id": ("id", True, None),
        "date": ("date", True, None),
        "price": ("float", True, None),
    },
    # Vendor consensus history (I/B/E/S summary statistics), for the consensus-only path.
    # One row per (target, as_of): the statistics as published on that date. valid_to is
    # for slowly-changing tables (e.g. TRESUMPER EXPIREDATE); empty = valid until replaced.
    "consensus": {
        "security_id": ("id", True, None),
        "period_type": ("id", True, None),
        "period_end": ("date", True, None),
        "as_of": ("date", True, None),
        "mean": ("float", True, None),
        "median": ("float", False, np.nan),
        "std": ("float", False, np.nan),
        "high": ("float", False, np.nan),
        "low": ("float", False, np.nan),
        "n_estimates": ("float", False, np.nan),
        "n_up": ("float", False, np.nan),
        "n_down": ("float", False, np.nan),
        "currency": ("id", False, np.nan),
        "valid_to": ("date", False, pd.NaT),
    },
}


class SchemaError(ValueError):
    """Raised when a table is missing required canonical columns."""


@dataclass
class DataBundle:
    """Raw-but-canonically-named tables, as produced by a source mapping."""

    estimates: pd.DataFrame | None
    actuals: pd.DataFrame
    securities: pd.DataFrame | None = None
    stops: pd.DataFrame | None = None
    exclusions: pd.DataFrame | None = None
    prices: pd.DataFrame | None = None
    consensus: pd.DataFrame | None = None


ID_COLUMNS = ("security_id", "broker_id", "analyst_id", "estimator_id", "period_type", "relative_period",
              "industry", "ind_key", "currency", "basis", "measure", "period_bucket")


def object_ids(df: pd.DataFrame) -> pd.DataFrame:
    """Key columns back to plain object dtype, in place.

    pandas 3 turns string keys into its ``str`` dtype after a groupby or reset_index, and
    ``merge_asof`` refuses to match ``str`` keys against object keys.
    """
    for c in df.columns.intersection(ID_COLUMNS):
        if df[c].dtype != object:
            df[c] = df[c].astype(object)
    return df


def normalize_keys(df: pd.DataFrame) -> pd.DataFrame:
    """Key columns as canonical string ids and every datetime column as naive datetime64[ns], in place.

    Frames read from CSV or built by hand carry other types: numeric ids (123 or 123.0 for
    "123"), other datetime units (pandas 3 parses strings to datetime64[us]), time zones.
    Merges on mismatched keys either fail or silently match nothing.
    """
    for c in df.columns.intersection(ID_COLUMNS):
        df[c] = as_id(df[c])
    for c in df.columns:
        col = df[c]
        if pd.api.types.is_datetime64_any_dtype(col):
            if getattr(col.dt, "tz", None) is not None:
                col = col.dt.tz_convert("UTC").dt.tz_localize(None)
            if col.dtype != "datetime64[ns]":
                df[c] = col.astype("datetime64[ns]")
            elif col is not df[c]:
                df[c] = col
    return df


def as_of_day(value) -> pd.Timestamp:
    """An as-of date at day resolution, naive (time zones converted to UTC), nanosecond unit."""
    t = pd.Timestamp(value)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t.normalize().as_unit("ns")


def _parse_dates(values) -> pd.Series:
    """Naive UTC datetimes from strings (any mix of UTC offsets, e.g. across a DST change),
    datetimes or YYYYMMDD integers (never seconds since 1970). Naive input is taken as UTC."""
    s = values if isinstance(values, pd.Series) else pd.Series(values)
    if pd.api.types.is_datetime64_any_dtype(s):
        out = s
    elif pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s):
        num = pd.to_numeric(s, errors="coerce")
        whole = num.notna() & (num % 1 == 0)
        text = num.where(whole).astype("Int64").astype(str).where(whole, None)
        out = pd.to_datetime(text, errors="coerce", format="%Y%m%d")
    else:
        text = s.astype(object).where(s.notna(), None)
        compact = (text.astype(str).str.fullmatch(r"\d{8}(\.0+)?") & s.notna()).to_numpy()
        out = pd.to_datetime(text.where(~compact, None), errors="coerce", format="mixed", utc=True)
        if compact.any():
            out = out.copy()
            out[compact] = pd.to_datetime(text[compact].astype(str).str[:8], errors="coerce",
                                          format="%Y%m%d").dt.tz_localize("UTC")
    if getattr(out.dt, "tz", None) is not None:
        out = out.dt.tz_convert("UTC").dt.tz_localize(None)
    return out


def to_day(values) -> pd.Series:
    """Parse to datetime64[ns] at day resolution; unparseable values become NaT.

    Accepts strings, datetimes (time zones are converted to UTC) and YYYYMMDD integers.
    """
    return _parse_dates(values).dt.normalize().astype("datetime64[ns]")


def as_id(values: pd.Series) -> pd.Series:
    """String keys with NaN for missing; integral numbers lose their '.0' (123.0 and "123.0" -> "123")."""
    s = values
    if pd.api.types.is_float_dtype(s):
        finite = s.dropna()
        if len(finite) and bool((finite % 1 == 0).all()):
            s = s.astype("Int64")
    out = s.astype(object)
    mask = pd.isna(out).to_numpy()
    text = out.astype(str).str.strip().str.replace(r"^(-?\d+)\.0+$", r"\1", regex=True)
    out = text.astype(object)
    out[mask | (text == "").to_numpy()] = np.nan          # missing is always np.nan, never pd.NA
    return out


def _as_float(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce").astype("float64")


def _as_bool(values: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(values):
        return values.fillna(False).astype(bool)
    text = values.astype(object).map(lambda v: str(v).strip().lower() if pd.notna(v) else "")
    return text.isin({"1", "true", "t", "y", "yes", "1.0"})


_CASTS = {"id": as_id, "date": to_day, "float": _as_float, "bool": _as_bool}


# Columns that order versions of a record, most significant first. Rows are sorted by
# their full timestamps (time of day included) before dates are cut to days, so "the later
# of two same-day versions" never depends on the order a query returned them.
VERSION_ORDER = {
    "estimates": ("available_date", "estimate_date"),
    "actuals": ("announce_date",),
    "consensus": ("as_of", "valid_to"),
    "stops": ("stop_start",),
    "exclusions": ("exclude_start",),
}


def _timestamps(values: pd.Series) -> pd.Series:
    """Full timestamps (UTC, naive), keeping the time of day."""
    return _parse_dates(values)


def _version_order(df: pd.DataFrame, table: str) -> pd.Index:
    cols = [c for c in VERSION_ORDER.get(table, ()) if c in df.columns]
    if not cols or not len(df):
        return df.index
    keys = pd.DataFrame({c: _timestamps(df[c]) for c in cols}, index=df.index)
    if table == "estimates" and "estimate_date" in keys:
        keys["available_date"] = keys.get("available_date", keys["estimate_date"]).fillna(keys["estimate_date"])
    return keys.sort_values(cols, kind="mergesort", na_position="last").index


def conform(df: pd.DataFrame | None, table: str) -> pd.DataFrame | None:
    """Check required columns, add missing optional ones, cast types, drop extras."""
    if df is None:
        return None
    spec = SPECS[table]
    missing = [c for c, (_, required, _) in spec.items() if required and c not in df.columns]
    if missing:
        raise SchemaError(f"{table} table is missing required columns {missing}")
    df = df.reset_index(drop=True)            # a repeated index label must not multiply rows
    df = df.loc[_version_order(df, table)]
    out = pd.DataFrame(index=df.index)
    for col, (kind, _, default) in spec.items():
        if col in df.columns:
            out[col] = _CASTS[kind](df[col])
        elif kind == "date":
            out[col] = pd.Series(pd.NaT, index=df.index, dtype="datetime64[ns]")
        elif kind == "bool":
            out[col] = bool(default)
        elif kind == "float":
            out[col] = np.nan
        else:
            out[col] = pd.Series(default, index=df.index, dtype=object)
    return out.reset_index(drop=True)


def empty(table: str) -> pd.DataFrame:
    """An empty, correctly typed canonical table."""
    return conform(pd.DataFrame({c: [] for c in SPECS[table]}), table)
