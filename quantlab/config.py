"""项目配置与路径。"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "quant.db"
CONFIG_DIR = ROOT / "config"
WEIGHTS_PATH = CONFIG_DIR / "factor_weights.json"
V2_WEIGHTS_PATH = CONFIG_DIR / "factor_weights_v2.json"
SIGNAL_WEIGHTS_PATH = CONFIG_DIR / "signal_weights.json"
PAPER_CONFIG_PATH = CONFIG_DIR / "paper_config.json"
PAPER_UNIVERSE_PATH = CONFIG_DIR / "paper_universe.json"
WEB_DIR = ROOT / "web"
WEB_DATA_DIR = WEB_DIR / "data"

# 数据区间：v0.4 起扩展至 2017-01-01，覆盖 2018 熊市、2019-2021 结构牛、2022-2024 调整与 2025-2026 修复，
# 并预留 60 个交易日以上的因子预热窗口。
HISTORY_START = "2017-01-01"
# 增量更新时回看天数（覆盖节假日与复权修正）
INCREMENTAL_LOOKBACK_DAYS = 12

# 标的池约束（用户已确认）
EXCLUDED_BOARDS = ("star", "bj")          # 科创板、北交所
MIN_LISTED_TRADING_DAYS = 60              # 上市不足 60 个交易日的次新股过滤
ST_PATTERN = "ST"                         # 名称含 ST / *ST
DELIST_PATTERN = "退"                     # 退市整理

# 回测/资金默认参数（首版仅展示，后续回测模块沿用）
DEFAULT_CAPITAL = 50000.0
LOT_SIZE = 100
MAX_LOT_PCT_OF_CAPITAL = 0.40

# 因子打分
MIN_FACTOR_WEIGHT_COVERAGE = 0.60
RISK_MA5_PRESSURE_DAYS = 5

# 静态站点导出条数
TOP_MAIN = 200
TOP_CHINEXT = 60
TOP_ETF = 40


def load_weights(path: Path | None = None) -> dict[str, float]:
    """读取因子权重配置；文件不存在时返回空字典（由打分模块按等权处理）。"""
    p = Path(path) if path is not None else WEIGHTS_PATH
    if not p.exists():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    # 允许 {"factors": {...}} 或直接 {factor: weight}
    factors = raw.get("factors", raw) if isinstance(raw, dict) else {}
    out: dict[str, float] = {}
    for k, v in factors.items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return out
