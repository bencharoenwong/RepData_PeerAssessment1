"""Every tunable parameter of the pipeline, grouped by stage.

Each output row carries ``config_id``, a short hash of the full configuration, so a
number can always be traced back to the settings that produced it.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from typing import Any


def _check_choice(name: str, value: str, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {allowed}, got {value!r}")


def _check_positive(obj: Any, *names: str) -> None:
    for name in names:
        if not getattr(obj, name) > 0:
            raise ValueError(f"{type(obj).__name__}.{name} must be > 0, got {getattr(obj, name)!r}")


@dataclass(frozen=True)
class DataConfig:
    """How raw records become the canonical, cleaned tables."""

    # 'broker' matches I/B/E/S v2 (TREDETPER is keyed by BROKERID) and StarMine;
    # 'analyst' keys skill by broker + analyst where the source has analyst codes.
    estimator_level: str = "broker"
    # Keep only this measure when the source has a 'measure' column (e.g. "EPS").
    measure: str | None = None
    # Conservative report lags used when an actual has no announcement date. Late on
    # purpose: guessing too early would leak the actual into earlier as-of dates.
    impute_report_lag_days: dict[str, int] = field(
        default_factory=lambda: {"FQ": 90, "FS": 120, "FY": 120}
    )
    default_report_lag_days: int = 120
    # Estimates made this long after the period end, with no actual, are dropped.
    max_report_lag_days: int = 180

    def __post_init__(self) -> None:
        _check_choice("estimator_level", self.estimator_level, ("broker", "analyst"))
        _check_positive(self, "default_report_lag_days", "max_report_lag_days")


@dataclass(frozen=True)
class FilterConfig:
    """Which estimates count at an as-of date. Reasons mirror StarMine: age, cluster, outlier."""

    # StarMine drops estimates more than 120 days old ("X-Age").
    max_age_days: int = 120
    # 'last_update': age counts from the latest record, including point-in-time
    # confirmations. 'estimate_date': age counts from when the number was made.
    age_basis: str = "last_update"
    # The vendor-style consensus follows I/B/E/S's own rule: an estimate leaves the mean
    # after 180 days without an update or confirmation.
    consensus_max_age_days: int = 180
    # StarMine's cluster rule (QA Direct schema docs): analysts each revise by >= 1%,
    # in the same direction, within 4 days; LSEG describes it as "most analysts".
    # Estimates made before the latest cluster are stale until their broker updates.
    cluster_enabled: bool = True
    cluster_window_days: int = 4
    cluster_min_revision: float = 0.01
    cluster_min_count: int = 3
    cluster_min_fraction: float = 0.5
    # Outliers are meant to be data errors (unadjusted splits, decimal shifts, sign flips),
    # not bold calls. An estimate must sit outlier_k robust deviations (MAD) from the
    # median AND either be outlier_min_rel scales away from it or, when the median is not
    # near zero, differ from it by a factor of outlier_ratio or more.
    outlier_k: float = 5.0
    outlier_min_estimates: int = 3
    outlier_min_rel: float = 1.0
    outlier_ratio: float = 2.5
    # ...or sit within outlier_split_tol of a common split factor of the median (2:1, 3:2,
    # 3:1, 4:1, 5:1, 10:1 or the inverse): the signature of an unadjusted share-count change.
    outlier_split_tol: float = 0.03
    # With fewer than outlier_min_estimates estimates there is no dispersion to judge by:
    # exclude an estimate more than history_k typical levels away from recent actuals.
    history_k: float = 10.0
    # Targets whose period ended this long ago and still have no actual are dropped.
    max_unreported_days: int = 365

    def __post_init__(self) -> None:
        _check_choice("age_basis", self.age_basis, ("last_update", "estimate_date"))
        _check_positive(
            self, "max_age_days", "consensus_max_age_days", "cluster_window_days", "cluster_min_revision",
            "cluster_min_count", "outlier_k", "outlier_min_estimates", "outlier_min_rel", "max_unreported_days",
            "outlier_ratio", "history_k", "outlier_split_tol",
        )
        if self.consensus_max_age_days < self.max_age_days:
            raise ValueError("consensus_max_age_days must be >= max_age_days")
        if not 0 <= self.cluster_min_fraction <= 1:
            raise ValueError("cluster_min_fraction must be in [0, 1]")


@dataclass(frozen=True)
class ScaleConfig:
    """How forecast errors are put on a common scale across companies."""

    # 'level': max(|median estimate|, floor_frac * trailing typical |actual|,
    #              vol_mult * trailing typical |change in actual|).
    # The volatility floor keeps firms whose EPS sits near zero from dominating.
    # 'price': the latest share price on or before the as-of date (needs a prices table).
    method: str = "level"
    floor_frac: float = 0.5
    vol_mult: float = 1.0
    trailing_periods: int = 4
    abs_floor: float = 1e-6
    # Scaled errors are clipped to +/- this when they feed skill estimates.
    error_clip: float = 2.0

    def __post_init__(self) -> None:
        _check_choice("method", self.method, ("level", "price"))
        _check_positive(self, "trailing_periods", "abs_floor", "error_clip")
        if self.floor_frac < 0 or self.vol_mult < 0:
            raise ValueError("floor_frac and vol_mult must be >= 0")


@dataclass(frozen=True)
class SkillConfig:
    """How each estimator's industry-level and firm-specific accuracy is measured."""

    # Skill is measured on the estimate each estimator had this many days before every
    # reported actual, so revising early and being right is rewarded (as StarMine does).
    eval_offsets_days: tuple[int, ...] = (1, 30, 60, 90)
    halflife_days: int = 365
    # Evidence (in reporting periods) needed before a skill estimate moves halfway off its
    # prior. Industry skill is noisier, so it is shrunk harder.
    prior_strength: float = 4.0
    prior_strength_industry: float = 8.0
    prior_strength_firm: float = 4.0
    rel_cap: float = 10.0
    eps: float = 1e-4
    min_peers: int = 2
    # Firms an estimator must cover in an industry-period to measure industry vs firm skill.
    min_coverage: int = 2
    # Skill records for a fiscal period close this many days after the period ends: only
    # actuals reported by then count, and the record is usable from that date. A fixed
    # close date keeps skill strictly point-in-time even when it pools firms and peers.
    close_days: dict[str, int] = field(default_factory=lambda: {"FQ": 120, "FS": 150, "FY": 150})
    default_close_days: int = 150
    # An actual is usable (e.g. as a trailing level) from announce_date + this many days.
    actual_lag_days: int = 1

    def __post_init__(self) -> None:
        if not self.eval_offsets_days or any(d < 1 for d in self.eval_offsets_days):
            raise ValueError("eval_offsets_days must be non-empty and >= 1 (strictly before the actual)")
        if self.halflife_days < 30:
            raise ValueError("halflife_days must be >= 30")
        _check_positive(
            self, "prior_strength", "prior_strength_industry", "prior_strength_firm",
            "rel_cap", "eps", "min_peers", "min_coverage",
        )
        if self.actual_lag_days < 0:
            raise ValueError("actual_lag_days must be >= 0")


METHODS = ("mean", "median", "recency", "accuracy", "decomposed")


@dataclass(frozen=True)
class CombineConfig:
    """How included estimates are combined into one number per target."""

    # Published as smart_estimate. Every method is computed anyway, for comparison.
    method: str = "decomposed"
    # StarMine's decay shape is not public; 45 days fits LSEG's worked examples.
    recency_halflife_days: int = 45
    accuracy_power: float = 1.0
    accuracy_cap: float = 4.0
    min_industry_coverage: int = 2
    # The industry tilt is multiplied by n / (n + tilt_shrink), n = firms it is averaged over.
    tilt_shrink: float = 1.0
    # Deviations are clipped to +/- this (in scale units) before they enter the tilt, so a
    # bad record on one firm cannot leak into the broker's estimates for other firms.
    tilt_clip: float = 0.5
    surprise_threshold_pct: float = 2.0
    # Fewer included estimates than this: published, but flagged and no surprise signal.
    min_estimates: int = 3
    # Detail flag (+1 / -1 / 0) for estimates this far from consensus, as a fraction of
    # the level scale. StarMine publishes a bold-call flag but not its rule.
    bold_threshold: float = 0.05

    def __post_init__(self) -> None:
        _check_choice("method", self.method, METHODS)
        _check_positive(
            self, "recency_halflife_days", "accuracy_cap", "min_industry_coverage", "bold_threshold", "min_estimates",
            "tilt_clip",
        )
        if self.accuracy_power < 0 or self.tilt_shrink < 0 or self.surprise_threshold_pct < 0:
            raise ValueError("accuracy_power, tilt_shrink and surprise_threshold_pct must be >= 0")


_SECTIONS = {
    "data": DataConfig,
    "filters": FilterConfig,
    "scale": ScaleConfig,
    "skill": SkillConfig,
    "combine": CombineConfig,
}


@dataclass(frozen=True)
class EngineConfig:
    data: DataConfig = field(default_factory=DataConfig)
    filters: FilterConfig = field(default_factory=FilterConfig)
    scale: ScaleConfig = field(default_factory=ScaleConfig)
    skill: SkillConfig = field(default_factory=SkillConfig)
    combine: CombineConfig = field(default_factory=CombineConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "EngineConfig":
        raw = raw or {}
        unknown = set(raw) - set(_SECTIONS)
        if unknown:
            raise ValueError(f"unknown config sections: {sorted(unknown)}")
        sections = {}
        for name, section_cls in _SECTIONS.items():
            values = dict(raw.get(name, {}))
            known = {f.name: f for f in fields(section_cls)}
            bad = set(values) - set(known)
            if bad:
                raise ValueError(f"unknown keys in config section {name!r}: {sorted(bad)}")
            for key, value in values.items():
                if isinstance(value, list):
                    values[key] = tuple(value)
            sections[name] = section_cls(**values)
        return cls(**sections)

    @classmethod
    def from_file(cls, path: str) -> "EngineConfig":
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        if path.endswith((".yaml", ".yml")):
            import yaml

            raw = yaml.safe_load(text)
        else:
            raw = json.loads(text)
        return cls.from_dict(raw.get("engine", raw) if isinstance(raw, dict) else raw)

    @property
    def config_id(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, default=str)
        return hashlib.sha1(payload.encode()).hexdigest()[:12]
