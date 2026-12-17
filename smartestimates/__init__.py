"""SmartEstimates with an industry vs firm-specific skill decomposition, and trading signals.

Pipeline: source (files / frames / Snowflake) -> mapping -> prepare -> engine or consensus
panel -> signals -> research (does a signal predict surprises and returns?).

    from smartestimates import FileSource, wrds, prepare, SmartEstimateEngine
    data = prepare(FileSource({"estimates": "det.csv", "actuals": "act.csv",
                               "securities": "industry.csv"}, wrds()).load())
    engine = SmartEstimateEngine(data)
    today = engine.estimate("2026-12-04").summary          # production: one date
    history = engine.run(pd.date_range(..., freq="W-FRI"))  # backtest: same code path
    signals = build_signals(history.summary, data)          # or build_signals(consensus_panel(data, dates), data)
"""
from .combine import METHOD_COLUMNS
from .config import (
    CombineConfig, DataConfig, EngineConfig, FilterConfig, ScaleConfig, SkillConfig,
)
from .engine import EstimateResult, SmartEstimateEngine
from .discover import Discovery, discover
from .mappings import (
    CANONICAL, MAPPINGS, QA_V2_QUERIES, QA_V2_REFERENCE_QUERIES, SourceMap, TableMap,
    qa_legacy_us, qa_v2, qa_v2_consensus_query, source_map_from_spec, wrds, wrds_actuals_from_detail,
)
from .prepare import PreparedData, prepare
from .schema import DataBundle, SchemaError
from .research import (
    DEFAULT_REGRESSIONS, add_forward_returns, add_forward_surprise, event_sample, neutralize, one_per_security,
    panel_regression, pooled_rank_test, quantile_spread, rank_ic, signal_report, signal_tests, thin_dates,
)
from .signals import SIGNALS, attach_vendor_smart, build_signals, consensus_panel, history_dates
from .simulate import SimConfig, SimResult, simulate
from .skill import SkillModel
from .sources import FileSource, FrameSource, SQLSource, snowflake_connector, snowflake_source

__version__ = "2.1.0"

__all__ = [
    "CANONICAL", "CombineConfig", "DEFAULT_REGRESSIONS", "DataBundle", "DataConfig", "Discovery", "EngineConfig", "EstimateResult",
    "FileSource", "FilterConfig", "FrameSource", "MAPPINGS", "METHOD_COLUMNS", "PreparedData",
    "QA_V2_QUERIES", "QA_V2_REFERENCE_QUERIES", "SIGNALS", "SQLSource", "ScaleConfig", "SchemaError",
    "SimConfig", "SimResult", "SkillConfig", "SkillModel", "SmartEstimateEngine", "SourceMap",
    "TableMap", "add_forward_returns", "add_forward_surprise", "attach_vendor_smart", "build_signals",
    "consensus_panel", "discover", "event_sample", "history_dates", "neutralize", "one_per_security",
    "panel_regression", "pooled_rank_test", "prepare",
    "qa_legacy_us", "qa_v2", "qa_v2_consensus_query", "quantile_spread", "rank_ic", "signal_report", "signal_tests", "simulate",
    "snowflake_connector", "snowflake_source", "source_map_from_spec", "thin_dates", "wrds",
    "wrds_actuals_from_detail",
]
