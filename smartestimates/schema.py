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


def asof_rows(frame: pd.DataFrame, keys: list[str], start_col: str, dates, until: pd.Series | None = None) -> pd.DataFrame:
    """For every key and every date from the key's first ``start_col`` onward, the key's
    latest row that started on or before the date (``frame`` columns plus ``as_of``).

    ``until``: optional last date per key, aligned with ``frame``'s rows (the per-key
    maximum is used); default the last date in ``dates``. Only (key, date) pairs inside each
    key's span are built, so the work grows with the rows returned, not keys x dates.
    Whether a row is still valid at the date is the caller's rule.
    """
    grid_dates = pd.DatetimeIndex(sorted({as_of_day(d) for d in dates}))
    if frame.empty or not len(grid_dates):
        return frame.iloc[:0].assign(as_of=pd.Series(dtype="datetime64[ns]"))
    f = frame.assign(_until=until if until is not None else grid_dates[-1])
    f[start_col] = f[start_col].astype("datetime64[ns]")      # merge_asof needs the grid's unit
    span = f.groupby(keys, sort=False, dropna=False).agg(first=(start_col, "min"), last=("_until", "max")).reset_index()
    lo = grid_dates.searchsorted(span["first"].to_numpy(), side="left")
    hi = grid_dates.searchsorted(span["last"].to_numpy(), side="right")
    n = np.clip(hi - lo, 0, None)
    rows = np.repeat(np.arange(len(n)), n)
    pos = np.repeat(lo, n) + np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    grid = object_ids(span.iloc[rows][keys].reset_index(drop=True))
    grid["as_of"] = grid_dates[pos]
    right = object_ids(f.drop(columns="_until").sort_values(start_col, kind="mergesort"))
    return pd.merge_asof(grid.sort_values("as_of", kind="mergesort"), right, left_on="as_of", right_on=start_col,
                         by=keys, direction="backward")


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
    Dates outside 1677-2262 become NaT: vendors write "no end" as 9999-12-31, which means
    the same as an empty end date here.
    """
    out = _parse_dates(values).dt.normalize()
    if out.dtype != "datetime64[ns]":
        out = out.where((out >= pd.Timestamp.min.ceil("D")) & (out <= pd.Timestamp.max.floor("D")))
    return out.astype("datetime64[ns]")


def _by_unique(values: pd.Series, fn) -> np.ndarray:
    """Apply ``fn`` (array of distinct values -> object array) once per distinct value.

    Ids repeat millions of times: working on the distinct values is fast, and every row
    points to one shared result object, so a column costs 8 bytes per row instead of a
    Python string each. Missing values map to NaN.
    """
    codes, uniques = pd.factorize(values, use_na_sentinel=True)
    mapped = np.asarray(fn(np.asarray(uniques, dtype=object)), dtype=object)
    out = np.full(len(codes), np.nan, dtype=object)
    hit = codes >= 0
    out[hit] = mapped[codes[hit]]
    return out


def intern_strings(values: pd.Series) -> pd.Series:
    """The same strings, one shared object per distinct value (object dtype, NaN for missing)."""
    return pd.Series(_by_unique(values, lambda u: u), index=values.index, dtype=object)


def _clean_ids(uniques: np.ndarray) -> np.ndarray:
    text = pd.Series(uniques, dtype=object).astype(str).str.strip().str.replace(r"^(-?\d+)\.0+$", r"\1", regex=True)
    return text.where(text != "", np.nan).to_numpy(dtype=object)


def as_id(values: pd.Series) -> pd.Series:
    """String keys with NaN for missing; integral numbers lose their '.0' (123.0 and "123.0" -> "123")."""
    s = values
    if pd.api.types.is_float_dtype(s):
        finite = s.dropna()
        if len(finite) and bool((finite % 1 == 0).all()):
            s = s.astype("Int64")
    return pd.Series(_by_unique(s, _clean_ids), index=values.index, dtype=object)


def _float(value) -> float:
    try:
        return float(value)           # text, Decimal, int: the nearest double, exactly
    except (TypeError, ValueError):
        return np.nan


def _as_float(values: pd.Series) -> pd.Series:
    """Numbers as float64. Text is parsed with Python's float, which returns the nearest
    double; pandas' text parser can be one unit off in the last place, so the same number
    read from a database (as a Decimal) and from a file would differ."""
    if values.dtype == object or isinstance(values.dtype, pd.StringDtype):
        floats = _by_unique(values, lambda u: np.array([_float(v) for v in u], dtype=object))
        return pd.Series(floats, index=values.index).astype("float64")
    return pd.to_numeric(values, errors="coerce").astype("float64")


_TRUTHY = {"true", "t", "y", "yes"}


def _flag(value) -> bool:
    text = str(value).strip().lower()
    if text in _TRUTHY:
        return True
    try:
        number = float(text)          # 1, 1.0, "1.00", Decimal("1"), -1
    except ValueError:
        return False
    return number == number and number != 0


def truthy(values: pd.Series) -> pd.Series:
    """Flags as bool: Y/T/yes/true or a non-zero number is true; missing and anything else is
    false. Decided once per distinct value."""
    if pd.api.types.is_bool_dtype(values):
        return values.fillna(False).astype(bool)
    codes, uniques = pd.factorize(values, use_na_sentinel=True)
    mapped = np.array([_flag(v) for v in uniques], dtype=bool)
    out = np.zeros(len(codes), dtype=bool)
    hit = codes >= 0
    out[hit] = mapped[codes[hit]]
    return pd.Series(out, index=values.index)


_as_bool = truthy


_CASTS = {"id": as_id, "date": to_day, "float": _as_float, "bool": _as_bool}


# Columns that order versions of a record, most significant first, compared as full
# timestamps (time of day included) before dates are cut to days.
VERSION_ORDER = {
    "estimates": ("available_date", "estimate_date"),
    "actuals": ("announce_date",),
    "consensus": ("as_of", "valid_to"),
    "stops": ("stop_start",),
    "exclusions": ("exclude_start",),
    "prices": ("date",),              # a same-day correction printed later wins
}
# Tables that keep the order they were supplied in. Securities carry no date: when one has
# several industries, the last row supplied wins, so a file or query listing them in date
# order keeps the latest. The default queries return one row per security.
KEEP_INPUT_ORDER = {"securities"}


def _timestamps(values: pd.Series) -> pd.Series:
    """Full timestamps (UTC, naive), keeping the time of day."""
    return _parse_dates(values)


def conform(df: pd.DataFrame | None, table: str) -> pd.DataFrame | None:
    """Check required columns, add missing optional ones, cast types, drop extras.

    Rows come out in one total order: versions by full timestamp, then every canonical
    column. Databases return rows in no particular order, so "the later of two same-time
    records" must never depend on it: the same data in any row order gives the same table,
    and therefore the same results (securities excepted: see ``KEEP_INPUT_ORDER``).
    """
    if df is None:
        return None
    spec = SPECS[table]
    missing = [c for c, (_, required, _) in spec.items() if required and c not in df.columns]
    if missing:
        raise SchemaError(f"{table} table is missing required columns {missing}")
    df = df.reset_index(drop=True)            # a repeated index label must not multiply rows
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
    if len(out) > 1 and table not in KEEP_INPUT_ORDER:
        version = [c for c in VERSION_ORDER.get(table, ()) if c in df.columns]
        stamps = pd.DataFrame({f"_v{i}": _timestamps(df[c]) for i, c in enumerate(version)}, index=df.index)
        if version == ["available_date", "estimate_date"]:        # a record is seen when made, at the earliest
            stamps["_v0"] = stamps["_v0"].fillna(stamps["_v1"])
        keys = pd.concat([stamps, out], axis=1)
        order = keys.sort_values(list(stamps.columns) + list(spec), kind="mergesort", na_position="last").index
        out = out.loc[order]
    return out.reset_index(drop=True)


def empty(table: str) -> pd.DataFrame:
    """An empty, correctly typed canonical table."""
    return conform(pd.DataFrame({c: [] for c in SPECS[table]}), table)
