"""标的池分类与过滤规则（首版约定，2026-12-26 用户确认）。

- 股票：沪深主板为主选池；创业板独立为参考池；不做科创板；剔除北交所、ST/*ST、退市整理。
- ETF：仅纳入 宽基 / 行业主题 / 跨境(T+0)；剔除债券、货币、黄金、商品、科创/双创、北证等。
- 次新股：按上市后交易日数量过滤（MIN_LISTED_TRADING_DAYS），在打分阶段按 bars 数量执行。
"""
from __future__ import annotations

import pandas as pd

MAIN_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")
CHINEXT_PREFIXES = ("300", "301", "302")
STAR_PREFIXES = ("688", "689")
BJ_PREFIXES = ("4", "8", "920")

# ETF 分类关键词（先排除，再按 跨境 -> 宽基 -> 行业主题 归类）
ETF_EXCLUDE_KEYWORDS = (
    "债",
    "货币",
    "现金",
    "黄金",
    "白银",
    "豆粕",
    "原油",
    "商品",
    "能源化工",
    "科创",
    "双创",
    "北证",
    "联接",
    "国开",
    "政金",
    "短融",
    # 交易型货币基金/保证金理财 ETF（价格通常 ~100 元，名称不含“货币”）
    "日利",
    "添益",
    "天天金",
    "日日鑫",
    "财富宝",
    "快线",
    "快钱",
    "添利",
    "保证金",
    "理财",
)
ETF_CROSS_BORDER_KEYWORDS = (
    "纳指",
    "纳斯达克",
    "标普",
    "道琼斯",
    "恒生",
    "港股",
    "香港",
    "中概",
    "日经",
    "日本",
    "德国",
    "法国",
    "东南亚",
    "沙特",
    "美国",
    "全球",
    "海外",
    "亚太",
    "越南",
    "印度",
    "巴西",
    "欧洲",
    "英国",
    "中韩",
    "中日",
    "恒指",
    "H股",
    "韩国",
    "沪港深",
)
ETF_BROAD_KEYWORDS = (
    "沪深300",
    "上证50",
    "上证180",
    "上证380",
    "上证综指",
    "上证指数",
    "中证500",
    "中证1000",
    "中证2000",
    "中证800",
    "中证100",
    "中证200",
    "中证A500",
    "中证A50",
    "中证全指",
    "创业板",
    "深证100",
    "深证成指",
    "MSCI",
    "富时",
    "全指",
    "深证1000",
    "A500",
    "A50",
    # 宽基风格/策略指数（仍属宽基范畴，不按行业主题处理）
    "责任",
    "治理",
    "ESG",
    "价值",
    "成长",
    "红利",
    "低波",
    "质量",
    "等权",
    "基本面",
)

# 行业主题关键词：命中时优先归为行业主题（例如“创业板人工智能ETF”不应被“创业板”误判为宽基）
ETF_THEME_KEYWORDS = (
    "人工智能",
    "AI",
    "半导体",
    "芯片",
    "机器人",
    "通信",
    "证券",
    "券商",
    "银行",
    "保险",
    "医药",
    "医疗",
    "创新药",
    "生物",
    "中药",
    "新能源",
    "光伏",
    "电池",
    "储能",
    "军工",
    "国防",
    "白酒",
    "食品",
    "消费",
    "汽车",
    "家电",
    "地产",
    "房地产",
    "有色",
    "煤炭",
    "钢铁",
    "化工",
    "电力",
    "农业",
    "养殖",
    "传媒",
    "游戏",
    "计算机",
    "电子",
    "软件",
    "云计算",
    "大数据",
    "5G",
    "稀土",
    "环保",
    "机械",
    "建材",
    "石油",
    "天然气",
    "物流",
    "港口",
    "旅游",
    "纺织",
    "科技",
    "互联网",
    "数字经济",
)


def classify_stock(code: str, name: str) -> tuple[str, bool]:
    """返回 (board, is_excluded)。

    board ∈ main / chinext / star / bj / other。
    is_excluded 表示是否因 ST、退市整理、板块不在允许范围而剔除。
    """
    code = str(code).zfill(6)
    name = str(name or "")
    if code.startswith(MAIN_PREFIXES):
        board = "main"
    elif code.startswith(CHINEXT_PREFIXES):
        board = "chinext"
    elif code.startswith(STAR_PREFIXES):
        board = "star"
    elif code.startswith(BJ_PREFIXES):
        board = "bj"
    else:
        board = "other"
    is_st_flag = ("ST" in name.upper()) or ("退" in name)
    excluded = board not in ("main", "chinext") or is_st_flag
    return board, excluded


def classify_etf(name: str) -> tuple[str | None, bool]:
    """返回 (etf_category, included)。category ∈ broad / industry_theme / cross_border。

    分类顺序：剔除 → 跨境 → 行业主题 → 宽基 → 兜底行业主题。
    行业主题优先于宽基，避免“创业板人工智能ETF”“创业板成长ETF”被“创业板”误判为宽基。
    """
    n = str(name or "").replace(" ", "")
    if any(k in n for k in ETF_EXCLUDE_KEYWORDS):
        return None, False
    if any(k in n for k in ETF_CROSS_BORDER_KEYWORDS):
        return "cross_border", True
    if any(k in n for k in ETF_THEME_KEYWORDS):
        return "industry_theme", True
    if any(k in n for k in ETF_BROAD_KEYWORDS):
        return "broad", True
    return "industry_theme", True


def build_stock_records(spot: pd.DataFrame) -> tuple[list[dict], dict]:
    """从新浪 A 股快照生成证券主表记录与统计。"""
    records: list[dict] = []
    stats = {
        "total": int(len(spot)),
        "main": 0,
        "chinext": 0,
        "star_excluded": 0,
        "bj_excluded": 0,
        "other_excluded": 0,
        "st_excluded": 0,
        "in_pool": 0,
    }
    for row in spot.itertuples(index=False):
        code = str(row.code).zfill(6)
        name = str(row.name)
        board, excluded = classify_stock(code, name)
        is_st = 1 if ("ST" in name.upper() or "退" in name) else 0
        if board == "star":
            stats["star_excluded"] += 1
        elif board == "bj":
            stats["bj_excluded"] += 1
        elif board == "other":
            stats["other_excluded"] += 1
        elif is_st:
            stats["st_excluded"] += 1
        else:
            stats[board] += 1
        records.append(
            {
                "code": code,
                "symbol": str(row.symbol),
                "name": name,
                "sec_type": "stock",
                "board": board,
                "etf_category": None,
                "is_st": is_st,
                "in_pool": 0 if excluded else 1,
                "latest_close": float(row.price) if pd.notna(getattr(row, "price", None)) else None,
                "pct_chg": float(row.pct_chg) if pd.notna(getattr(row, "pct_chg", None)) else None,
                "volume": float(row.volume) if pd.notna(getattr(row, "volume", None)) else None,
                "amount": float(row.amount) if pd.notna(getattr(row, "amount", None)) else None,
            }
        )
    stats["in_pool"] = stats["main"] + stats["chinext"]
    return records, stats


def build_etf_records(etf_spot: pd.DataFrame) -> tuple[list[dict], dict]:
    """从新浪 ETF 列表生成证券主表记录与统计。"""
    records: list[dict] = []
    stats = {
        "total": int(len(etf_spot)),
        "broad": 0,
        "industry_theme": 0,
        "cross_border": 0,
        "excluded": 0,
        "in_pool": 0,
    }
    for row in etf_spot.itertuples(index=False):
        name = str(row.name)
        category, included = classify_etf(name)
        if not included:
            stats["excluded"] += 1
        else:
            stats[category] += 1
        code = str(row.code).zfill(6)
        records.append(
            {
                "code": code,
                "symbol": str(row.symbol),
                "name": name,
                "sec_type": "etf",
                "board": "etf",
                "etf_category": category,
                "is_st": 0,
                "in_pool": 1 if included else 0,
                "latest_close": float(row.price) if pd.notna(getattr(row, "price", None)) else None,
                "pct_chg": float(row.pct_chg) if pd.notna(getattr(row, "pct_chg", None)) else None,
                "volume": float(row.volume) if pd.notna(getattr(row, "volume", None)) else None,
                "amount": float(row.amount) if pd.notna(getattr(row, "amount", None)) else None,
            }
        )
    stats["in_pool"] = stats["broad"] + stats["industry_theme"] + stats["cross_border"]
    return records, stats
