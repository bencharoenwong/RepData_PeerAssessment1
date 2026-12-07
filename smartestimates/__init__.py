"""SmartEstimates with an industry vs firm-specific skill decomposition.

Pipeline: source (files / frames / Snowflake) -> mapping -> prepare -> engine -> evaluate.

    from smartestimates import FileSource, wrds, prepare, SmartEstimateEngine
    data = prepare(FileSource({"estimates": "det.csv", "actuals": "act.csv",
                               "securities": "industry.csv"}, wrds()).load())
    engine = SmartEstimateEngine(data)
    today = engine.estimate("2026-12-04").summary          # production: one date
    history = engine.run(pd.date_range(..., freq="W-FRI"))  # backtest: same code path
"""
from .combine import METHOD_COLUMNS
from .config import (
    CombineConfig, DataConfig, EngineConfig, FilterConfig, ScaleConfig, SkillConfig,
)
from .engine import EstimateResult, SmartEstimateEngine
from .mappings import (
    CANONICAL, MAPPINGS, QA_V2_QUERIES, QA_V2_REFERENCE_QUERIES, SourceMap, TableMap,
    qa_legacy_us, qa_v2, wrds, wrds_actuals_from_detail,
)
from .prepare import PreparedData, prepare
from .schema import DataBundle, SchemaError
from .simulate import SimConfig, SimResult, simulate
from .skill import SkillModel
from .sources import FileSource, FrameSource, SQLSource, snowflake_source

__version__ = "2.0.0"

__all__ = [
    "CANONICAL", "CombineConfig", "DataBundle", "DataConfig", "EngineConfig", "EstimateResult",
    "FileSource", "FilterConfig", "FrameSource", "MAPPINGS", "METHOD_COLUMNS", "PreparedData",
    "QA_V2_QUERIES", "QA_V2_REFERENCE_QUERIES", "SQLSource", "ScaleConfig", "SchemaError",
    "SimConfig", "SimResult", "SkillConfig", "SkillModel", "SmartEstimateEngine", "SourceMap",
    "TableMap", "prepare", "qa_legacy_us", "qa_v2", "simulate", "snowflake_source", "wrds",
    "wrds_actuals_from_detail",
]
