"""SQLite 存储层：表结构、读写辅助。"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from ..config import DB_PATH
from ..timeutil import now_str

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS securities (
    code TEXT PRIMARY KEY,
    symbol TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    sec_type TEXT NOT NULL,            -- stock | etf
    board TEXT NOT NULL,               -- main | chinext | etf | star | bj | other
    etf_category TEXT,                 -- broad | industry_theme | cross_border | NULL
    is_st INTEGER NOT NULL DEFAULT 0,
    in_pool INTEGER NOT NULL DEFAULT 0,
    listed_bars INTEGER NOT NULL DEFAULT 0,
    latest_trade_date TEXT,
    latest_close REAL,
    prev_close REAL,
    pct_chg REAL,
    volume REAL,
    amount REAL,
    turnover REAL,
    updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_securities_pool ON securities (in_pool, board);

CREATE TABLE IF NOT EXISTS daily_bars (
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume REAL,
    amount REAL,
    turnover REAL,
    PRIMARY KEY (code, trade_date)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_bars_date ON daily_bars (trade_date);

CREATE TABLE IF NOT EXISTS scores (
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    pool TEXT NOT NULL,                -- main | chinext | etf
    composite REAL NOT NULL,
    rank INTEGER NOT NULL,
    n_factors INTEGER NOT NULL,
    weight_coverage REAL NOT NULL,
    flags TEXT NOT NULL DEFAULT '',
    eligible INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (trade_date, code)
);

CREATE INDEX IF NOT EXISTS idx_scores_pool ON scores (trade_date, pool, rank);

CREATE TABLE IF NOT EXISTS factor_values (
    trade_date TEXT NOT NULL,
    code TEXT NOT NULL,
    factor TEXT NOT NULL,
    raw REAL,
    score REAL,
    PRIMARY KEY (trade_date, code, factor)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_factor_values_code ON factor_values (trade_date, code);

-- 概念板块每日快照（来源：同花顺概念资金流排行，降级：东方财富概念板块列表）
CREATE TABLE IF NOT EXISTS concept_daily (
    trade_date TEXT NOT NULL,
    name TEXT NOT NULL,
    board_code TEXT,
    pct_1d REAL,
    ret_5d REAL,
    ret_10d REAL,
    ret_20d REAL,
    ret_60d REAL,
    rank_1d INTEGER,
    rank_5d INTEGER,
    rank_10d INTEGER,
    rank_20d INTEGER,
    net_flow_1d REAL,           -- 亿元
    net_flow_5d REAL,
    net_flow_10d REAL,
    net_flow_20d REAL,
    flow_rank_1d INTEGER,
    flow_rank_5d INTEGER,
    flow_rank_10d INTEGER,
    inflow_1d REAL,
    outflow_1d REAL,
    index_value REAL,
    company_count INTEGER,
    up_count INTEGER,
    down_count INTEGER,
    turnover REAL,
    leader TEXT,
    leader_pct REAL,
    rotation_score REAL,
    rotation_rank INTEGER,
    rotation_delta INTEGER,     -- 5日排名 - 20日排名的改善值（正=短周期排名提升）；降级时用 10日
    special INTEGER NOT NULL DEFAULT 0,  -- 风格/情绪/事件类板块（默认过滤）
    updated_at TEXT,
    PRIMARY KEY (trade_date, name)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_concept_rotation ON concept_daily (trade_date, rotation_rank);

-- 基准指数日线（当前用于沪深300：回测与历史胜率的超额基准）
CREATE TABLE IF NOT EXISTS benchmark_daily (
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL NOT NULL,
    PRIMARY KEY (symbol, trade_date)
) WITHOUT ROWID;

-- 重点概念板块成分股快照（同花顺概念详情页「成分股涨跌排行榜」前 N 页，非完整成分清单）
CREATE TABLE IF NOT EXISTS concept_members (
    trade_date TEXT NOT NULL,
    board_name TEXT NOT NULL,
    board_code TEXT,
    code TEXT NOT NULL,
    name TEXT,
    rank_in_board INTEGER,          -- 详情页排行榜名次（按当日涨跌幅降序）
    pct_1d REAL,
    price REAL,
    amount_label TEXT,              -- 详情页成交额原样（如 16.59亿）
    source TEXT,
    updated_at TEXT,
    PRIMARY KEY (trade_date, board_name, code)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_concept_members_code ON concept_members (trade_date, code);
CREATE INDEX IF NOT EXISTS idx_concept_members_board ON concept_members (trade_date, board_name, rank_in_board);

-- 概念板块完整成分股（v0.14：按板块名匹配的腾讯同名/近义概念成分；每板块全量，长期缓存按 TTL 刷新）
CREATE TABLE IF NOT EXISTS board_members (
    board_name TEXT NOT NULL,       -- 板块名（与 concept_daily.name / 前端板块表一致，通常为同花顺概念名）
    src_code TEXT NOT NULL,         -- 来源概念板块代码（腾讯 pt...）
    src_name TEXT,                  -- 来源概念板块名称（同名或近义映射来源）
    code TEXT NOT NULL,             -- 成分股代码（6 位）
    name TEXT,                      -- 成分股名称（抓取时）
    snapshot_date TEXT NOT NULL,    -- 成分快照对应的交易日（抓取时的数据日）
    updated_at TEXT,                -- 抓取时间（北京时间）
    PRIMARY KEY (board_name, code)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_board_members_code ON board_members (code);

-- 导入数据集（v0.17）：用户从外部渠道（akshare / 东方财富 / 交易所）导出的 CSV，
-- 经 CLI 或页面规范化后入库，供资金流/龙虎榜/融资/财务/概念历史等因子读取。
CREATE TABLE IF NOT EXISTS imported_datasets (
    name TEXT PRIMARY KEY,             -- 数据集标识：moneyflow / lhb / margin / finance / concept_history
    label TEXT,                        -- 显示名
    fields_json TEXT,                  -- 字段定义 JSON（key/label/aliases/unit）
    notes TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    date_min TEXT,
    date_max TEXT,
    updated_at TEXT
);

-- 导入明细行：kind=stock 时 code 为 6 位代码；kind=board 时 code 为板块名。
CREATE TABLE IF NOT EXISTS imported_data (
    dataset TEXT NOT NULL,
    code TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    values_json TEXT NOT NULL,         -- {"field_key": 数值或文本, ...}
    updated_at TEXT,
    PRIMARY KEY (dataset, code, trade_date)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_imported_data_date ON imported_data (dataset, trade_date);

-- 公开新闻/公告（v0.15：多源抓取、按发布日期归档，供页面 AI 分析引用；失败保留旧数据）
CREATE TABLE IF NOT EXISTS news_items (
    id TEXT PRIMARY KEY,             -- 稳定 id：<source_id>-<8位hash>（新闻引用格式 news:<id>）
    source_id TEXT NOT NULL,         -- 来源标识：ths / sina / cninfo
    source TEXT NOT NULL,            -- 来源显示名（同花顺 / 新浪财经·媒体 / 巨潮资讯）
    category TEXT,                   -- 新闻 / 公告
    title TEXT NOT NULL,
    summary TEXT,                    -- 来源提供的摘要（已去 HTML、截断）
    url TEXT,
    related TEXT,                    -- 关联股票/标签（可选）
    published_at TEXT NOT NULL,      -- 发布日期时间（北京时间 YYYY-MM-DD HH:MM）
    published_date TEXT NOT NULL,    -- 发布日期（北京时间 YYYY-MM-DD）
    fetched_at TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_news_items_date ON news_items (published_date, published_at);
"""

SECURITY_COLUMNS = (
    "code",
    "symbol",
    "name",
    "sec_type",
    "board",
    "etf_category",
    "is_st",
    "in_pool",
    "listed_bars",
    "latest_trade_date",
    "latest_close",
    "prev_close",
    "pct_chg",
    "volume",
    "amount",
    "turnover",
    "updated_at",
)


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    # 迁移：v0.14 早期草稿（未上线）board_members 用 em_code/em_name 列，且为纯缓存表 → 直接重建
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(board_members)").fetchall()]
        if cols and "src_code" not in cols:
            conn.execute("DROP TABLE board_members")
    except sqlite3.OperationalError:
        pass
    conn.executescript(SCHEMA)
    conn.commit()


def set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, default=str)
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def upsert_securities(conn: sqlite3.Connection, records: Iterable[dict[str, Any]]) -> int:
    cols = ",".join(SECURITY_COLUMNS)
    placeholders = ",".join(["?"] * len(SECURITY_COLUMNS))
    sql = (
        f"INSERT INTO securities ({cols}) VALUES ({placeholders}) "
        "ON CONFLICT(code) DO UPDATE SET "
        + ",".join(f"{c}=excluded.{c}" for c in SECURITY_COLUMNS if c != "code")
    )
    now = now_str()
    rows = []
    for rec in records:
        base = {
            "etf_category": None,
            "is_st": 0,
            "in_pool": 0,
            "listed_bars": 0,
            "latest_trade_date": None,
            "latest_close": None,
            "prev_close": None,
            "pct_chg": None,
            "volume": None,
            "amount": None,
            "turnover": None,
            "updated_at": now,
        }
        base.update(rec)
        rows.append(tuple(base.get(c) for c in SECURITY_COLUMNS))
    conn.executemany(sql, rows)
    conn.commit()
    return len(rows)


def upsert_bars(conn: sqlite3.Connection, rows: Iterable[tuple]) -> int:
    """rows: (code, trade_date, open, high, low, close, volume, amount, turnover)."""
    sql = (
        "INSERT INTO daily_bars(code, trade_date, open, high, low, close, volume, amount, turnover) "
        "VALUES (?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(code, trade_date) DO UPDATE SET "
        "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, "
        "volume=excluded.volume, amount=excluded.amount, turnover=excluded.turnover"
    )
    rows = list(rows)
    if rows:
        conn.executemany(sql, rows)
        conn.commit()
    return len(rows)


def max_bar_date(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_bars").fetchone()
    return row["d"] if row and row["d"] else None


def existing_codes(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    out = {}
    for r in conn.execute(
        "SELECT code, MAX(trade_date) AS last_date, COUNT(*) AS n FROM daily_bars GROUP BY code"
    ):
        out[r["code"]] = {"last_date": r["last_date"], "n": r["n"]}
    return out


def refresh_security_stats(conn: sqlite3.Connection) -> None:
    """按每只证券的最后两根日线刷新最新价、涨跌幅、成交额等展示字段。"""
    sql = """
    WITH ranked AS (
      SELECT code, trade_date, close, volume, amount, turnover,
             ROW_NUMBER() OVER (PARTITION BY code ORDER BY trade_date DESC) AS rn
      FROM daily_bars
    ),
    agg AS (
      SELECT code, MAX(CASE WHEN rn=1 THEN trade_date END) AS latest_trade_date,
             MAX(CASE WHEN rn=1 THEN close END) AS latest_close,
             MAX(CASE WHEN rn=2 THEN close END) AS prev_close,
             MAX(CASE WHEN rn=1 THEN volume END) AS volume,
             MAX(CASE WHEN rn=1 THEN amount END) AS amount,
             MAX(CASE WHEN rn=1 THEN turnover END) AS turnover
      FROM ranked WHERE rn<=2 GROUP BY code
    ),
    cnt AS (SELECT code, COUNT(*) AS listed_bars FROM daily_bars GROUP BY code)
    SELECT agg.code, agg.latest_trade_date, agg.latest_close, agg.prev_close,
           agg.volume, agg.amount, agg.turnover, cnt.listed_bars
    FROM agg JOIN cnt ON cnt.code=agg.code
    """
    rows = []
    now = now_str()
    for r in conn.execute(sql):
        prev = r["prev_close"]
        pct = (r["latest_close"] / prev - 1.0) * 100.0 if prev and r["latest_close"] else None
        rows.append(
            (
                r["latest_trade_date"],
                r["latest_close"],
                prev,
                pct,
                r["volume"],
                r["amount"],
                r["turnover"],
                r["listed_bars"],
                now,
                r["code"],
            )
        )
    conn.executemany(
        "UPDATE securities SET latest_trade_date=?, latest_close=?, prev_close=?, pct_chg=?, "
        "volume=?, amount=?, turnover=?, listed_bars=?, updated_at=? WHERE code=?",
        rows,
    )
    conn.commit()


def load_bars_window(conn: sqlite3.Connection, trade_date: str, n_dates: int = 170):
    """载入截至 trade_date（含）的最近 n_dates 个交易日的日线（DataFrame）。"""
    import pandas as pd

    dates = [
        r["trade_date"]
        for r in conn.execute(
            "SELECT DISTINCT trade_date FROM daily_bars WHERE trade_date<=? "
            "ORDER BY trade_date DESC LIMIT ?",
            (trade_date, n_dates),
        )
    ]
    if not dates:
        return pd.DataFrame()
    start = min(dates)
    q = (
        "SELECT code, trade_date, open, high, low, close, volume, amount, turnover "
        "FROM daily_bars WHERE trade_date>=? AND trade_date<=? ORDER BY code, trade_date"
    )
    df = pd.read_sql_query(q, conn, params=(start, trade_date))
    return df


def load_securities(conn: sqlite3.Connection):
    import pandas as pd

    return pd.read_sql_query("SELECT * FROM securities", conn)


def upsert_benchmark(conn: sqlite3.Connection, symbol: str, rows: Iterable[tuple[str, float]]) -> int:
    """rows: (trade_date, close)。"""
    data = [(symbol, str(d), float(c)) for d, c in rows if c is not None]
    if data:
        conn.executemany(
            "INSERT INTO benchmark_daily(symbol, trade_date, close) VALUES (?,?,?) "
            "ON CONFLICT(symbol, trade_date) DO UPDATE SET close=excluded.close",
            data,
        )
        conn.commit()
    return len(data)


def load_benchmark(conn: sqlite3.Connection, symbol: str = "sh000300"):
    import pandas as pd

    return pd.read_sql_query(
        "SELECT trade_date, close FROM benchmark_daily WHERE symbol=? ORDER BY trade_date",
        conn,
        params=(symbol,),
    )
