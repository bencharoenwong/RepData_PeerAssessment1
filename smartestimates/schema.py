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
    # A stop (broker restriction) excludes the broker's estimates made before stop_start
    # from stop_start onward, and any estimate while the stop is active (until stop_end).
    # period_type / period_end empty = the stop covers every period of the security.
    "stops": {
        "security_id": ("id", True, None),
        "broker_id": ("id", True, None),
        "stop_start": ("date", True, None),
        "stop_end": ("date", False, pd.NaT),
        "period_type": ("id", False, np.nan),
        "period_end": ("date", False, pd.NaT),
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
}


class SchemaError(ValueError):
    """Raised when a table is missing required canonical columns."""


@dataclass
class DataBundle:
    """Raw-but-canonically-named tables, as produced by a source mapping."""

    estimates: pd.DataFrame
    actuals: pd.DataFrame
    securities: pd.DataFrame | None = None
    stops: pd.DataFrame | None = None
    exclusions: pd.DataFrame | None = None
    prices: pd.DataFrame | None = None


def as_of_day(value) -> pd.Timestamp:
    """An as-of date at day resolution with nanosecond unit (pandas 3 parses strings to coarser units)."""
    return pd.Timestamp(value).normalize().as_unit("ns")


def to_day(values) -> pd.Series:
    """Parse to datetime64[ns] at day resolution; unparseable values become NaT."""
    s = values if isinstance(values, pd.Series) else pd.Series(values)
    if not pd.api.types.is_datetime64_any_dtype(s):
        s = pd.to_datetime(s, errors="coerce", format="mixed")
    if getattr(s.dt, "tz", None) is not None:
        s = s.dt.tz_convert("UTC").dt.tz_localize(None)
    return s.dt.normalize().astype("datetime64[ns]")


def as_id(values: pd.Series) -> pd.Series:
    """String keys with NaN for missing; integral floats lose their '.0'."""
    s = values
    if pd.api.types.is_float_dtype(s):
        finite = s.dropna()
        if len(finite) and bool((finite % 1 == 0).all()):
            s = s.astype("Int64")
    out = s.astype(object)
    mask = pd.isna(out)
    out = out.where(mask, out.astype(str).str.strip())
    out[out == ""] = np.nan
    return out.astype(object)


def _as_float(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce").astype("float64")


def _as_bool(values: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(values):
        return values.fillna(False).astype(bool)
    text = values.astype(object).map(lambda v: str(v).strip().lower() if pd.notna(v) else "")
    return text.isin({"1", "true", "t", "y", "yes", "1.0"})


_CASTS = {"id": as_id, "date": to_day, "float": _as_float, "bool": _as_bool}


def conform(df: pd.DataFrame | None, table: str) -> pd.DataFrame | None:
    """Check required columns, add missing optional ones, cast types, drop extras."""
    if df is None:
        return None
    spec = SPECS[table]
    missing = [c for c, (_, required, _) in spec.items() if required and c not in df.columns]
    if missing:
        raise SchemaError(f"{table} table is missing required columns {missing}")
    if table == "estimates" and len(df):
        # Order by full timestamps (time of day included) before dates are cut to days, so
        # "the later of two same-day records" never depends on the order a query returned them.
        made = pd.to_datetime(df["estimate_date"], errors="coerce", format="mixed")
        seen = pd.to_datetime(df["available_date"], errors="coerce", format="mixed") if "available_date" in df else made
        if getattr(made.dt, "tz", None) is not None:
            made = made.dt.tz_convert("UTC").dt.tz_localize(None)
        if getattr(seen.dt, "tz", None) is not None:
            seen = seen.dt.tz_convert("UTC").dt.tz_localize(None)
        order = pd.DataFrame({"seen": seen.fillna(made), "made": made}).sort_values(["seen", "made"], kind="mergesort").index
        df = df.loc[order]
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
