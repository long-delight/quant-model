"""外部数据导入（v0.17）：资金流 / 龙虎榜 / 融资 / 财务 / 概念板块历史。

设计目标：
- 免费渠道（akshare、东方财富网页导出、交易所披露）得到的 CSV 统一导入 SQLite，
  供「资金流 / 龙虎榜 / 融资 / 财务 / 概念热度」等因子读取并参与打分与回测；
- 列名映射：内置常见中文/英文列名别名（akshare 各接口的中文字段），也允许 --map 覆盖；
- 财务数据按「公告日期」做 PIT（point-in-time）对齐：公告日 + 1 个自然日后才可用于
  当日打分/回测，避免使用未来数据；缺失公告日期时退化为报告期 + 45 天（保守估计）；
- 数据缺失不影响原有功能：依赖导入数据的因子返回 None，权重按「有效覆盖」自动降级。

约定：
- 金额单位不强制（因子以截面排序为主，对单位不敏感），但同一数据集内必须单位一致；
- 涨跌幅/同比等比率统一为百分数（如 12.3 表示 12.3%）；
- 代码支持 6 位数字、带 sh/sz/bj 前缀或 .SH/.SZ/.BJ 后缀等多种写法，统一为 6 位。
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .data import store
from .timeutil import now_str

# ---------------------------------------------------------------------- 字段定义
@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    aliases: tuple[str, ...] = ()
    kind: str = "number"        # number | text | date
    required: bool = True


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    label: str
    kind: str                   # stock | board
    description: str
    fields: tuple[FieldSpec, ...]
    factors: tuple[str, ...]    # 依赖此数据集的因子 key
    sources: tuple[str, ...]    # 推荐获取渠道（akshare 接口 / 网页导出）
    notes: str = ""


MONEYFLOW_SPEC = DatasetSpec(
    name="moneyflow",
    label="个股资金流（主力净流入）",
    kind="stock",
    description="主力（超大单+大单）净流入与净占比日线数据。注意：仅东方财富/同花顺等自算口径，"
    "单次约可取近 100 个交易日历史，需每日增量保存；同一数据集内金额单位必须一致。",
    fields=(
        FieldSpec("main_net", "主力净流入", ("主力净流入-净额", "主力净流入", "主力净流入净额", "净额", "main_net_inflow", "main_net")),
        FieldSpec("super_net", "超大单净流入", ("超大单净流入-净额", "超大单净流入", "super_net"), required=False),
        FieldSpec("big_net", "大单净流入", ("大单净流入-净额", "大单净流入", "big_net"), required=False),
        FieldSpec("main_pct", "主力净占比%", ("主力净流入-净占比", "主力净占比", "main_pct"), required=False),
        FieldSpec("amount", "成交额", ("成交额", "总成交额", "成交金额", "amount"), required=False),
    ),
    factors=("fund_flow",),
    sources=(
        "akshare: stock_individual_fund_flow(stock=\"600000\", market=\"sh\")（近100个交易日）",
        "东方财富网页: data.eastmoney.com/zjlx/{code}.html 右上角导出",
        "同花顺 i问财: 按天导出主力净流入",
    ),
    notes="因子口径：近20日累计主力净流入占比（需 amount 或用 raw 累计值排序）。",
)

LHB_SPEC = DatasetSpec(
    name="lhb",
    label="龙虎榜明细",
    kind="stock",
    description="龙虎榜上榜明细：上榜日 + 净买额。同一股票同日多上榜原因会产生多行，导入按 "
    "(dataset, code, trade_date) 去重时合并净买额；只需「是否上榜」时 reason/net_buy 可缺省但至少给一列。",
    fields=(
        FieldSpec("net_buy", "龙虎榜净买额", ("龙虎榜净买额", "净买额", "net_buy", "net_buy_amount"), required=False),
        FieldSpec("buy", "龙虎榜买入额", ("龙虎榜买入额", "买入额", "buy_amount"), required=False),
        FieldSpec("sell", "龙虎榜卖出额", ("龙虎榜卖出额", "卖出额", "sell_amount"), required=False),
        FieldSpec("reason", "上榜原因", ("上榜原因", "解读", "reason"), kind="text", required=False),
    ),
    factors=("lhb_count", "lhb_net_buy"),
    sources=(
        "akshare: stock_lhb_detail_em(start_date, end_date)（按日期段）",
        "交易所: 上交所「交易公开信息查询」（2017 起）、深交所「竞价交易公开信息」（16:30-17:30 发布）",
    ),
    notes="净买额为交易所披露的前五席位口径，非全市场资金；因子：近120日上榜次数、近20日累计净买额。",
)

MARGIN_SPEC = DatasetSpec(
    name="margin",
    label="融资融券明细",
    kind="stock",
    description="个股融资余额/融资买入额日线。交易所 T 日数据 T+1 开市前公布（数据日期记为 T）。",
    fields=(
        FieldSpec("margin_balance", "融资余额", ("融资余额", "margin_balance", "rzye"), required=False),
        FieldSpec("margin_buy", "融资买入额", ("融资买入额", "margin_buy", "rmgre"), required=False),
        FieldSpec("margin_repay", "融资偿还额", ("融资偿还额", "margin_repay"), required=False),
        FieldSpec("short_balance", "融券余额", ("融券余额", "short_balance", "rqye"), required=False),
    ),
    factors=("margin_mood",),
    sources=(
        "akshare: stock_margin_detail_sse(date) / stock_margin_detail_szse(date)（按交易日循环）",
        "上交所: sse.com.cn 融资融券明细数据页下载；深交所: szse.cn ShowReport xlsx",
    ),
    notes="因子口径：融资余额5日变化率（杠杆情绪）；沪市无「融资融券余额」列可自算。",
)

FINANCE_SPEC = DatasetSpec(
    name="finance",
    label="财务指标（季度）",
    kind="stock",
    description="季度财务指标，必须提供「公告日期/最新公告日期」列用于 PIT 对齐（公告日次日起才可用）；"
    "缺失时退化为报告期+45天的保守估计。比率统一为百分数。",
    fields=(
        FieldSpec("ann_date", "公告日期", ("最新公告日期", "公告日期", "ann_date", "announce_date"), kind="date"),
        FieldSpec("report_date", "报告期", ("报告期", "截止日期", "report_date", "end_date"), kind="date", required=False),
        FieldSpec("roe", "净资产收益率%", ("净资产收益率", "ROE", "roe", "摊薄净资产收益率", "加权净资产收益率"), required=False),
        FieldSpec("profit_yoy", "净利润同比%", ("净利润-同比增长", "净利润同比增长", "净利润同比增速", "profit_yoy"), required=False),
        FieldSpec("revenue_yoy", "营收同比%", ("营业总收入-同比增长", "营业总收入同比增长", "营收同比", "revenue_yoy"), required=False),
        FieldSpec("eps", "每股收益", ("每股收益", "EPS", "eps"), required=False),
        FieldSpec("gross_margin", "毛利率%", ("销售毛利率", "毛利率", "gross_margin"), required=False),
        FieldSpec("debt_ratio", "资产负债率%", ("资产负债率", "debt_ratio"), required=False),
    ),
    factors=("growth", "quality"),
    sources=(
        "akshare: stock_yjbb_em(date=\"20240331\")（业绩报表，按报告期批量）",
        "akshare: stock_financial_analysis_indicator(symbol)（新浪 60+ 指标，季度）",
        "东方财富 F10 / 同花顺 F10 导出",
    ),
    notes="PIT：公告日+1 自然日起可用；因子：业绩增速（growth）、ROE（quality）。",
)

CONCEPT_SPEC = DatasetSpec(
    name="concept_history",
    label="概念板块历史行情",
    kind="board",
    description="板块级历史数据（代码列填板块名称，需与网站板块名一致）。随每日刷新可自动积累腾讯概念快照，"
    "也可导入历史；因子通过板块成分映射（board_members）聚合到个股。",
    fields=(
        FieldSpec("pct_5d", "板块5日涨幅%", ("5日涨跌幅", "5日涨幅", "pct_5d"), required=False),
        FieldSpec("pct_1d", "板块当日涨幅%", ("涨跌幅", "当日涨跌幅", "pct_1d"), required=False),
        FieldSpec("rank_5d", "5日涨幅排名", ("5日排名", "rank_5d"), required=False),
        FieldSpec("net_flow_5d", "5日主力净流入", ("5日主力净流入", "net_flow_5d"), required=False),
        FieldSpec("turnover", "板块换手率%", ("换手率", "turnover"), required=False),
    ),
    factors=("concept_heat",),
    sources=(
        "每日刷新自动积累：python -m quantlab concepts（腾讯概念板块快照，无历史回填）",
        "akshare: stock_board_concept_hist_em（东财，本地可用，CI 可能限流）",
    ),
    notes="board_members 提供板块→成分映射；历史不足时因子自动缺省。",
)

DATASET_SPECS: dict[str, DatasetSpec] = {
    s.name: s for s in (MONEYFLOW_SPEC, LHB_SPEC, MARGIN_SPEC, FINANCE_SPEC, CONCEPT_SPEC)
}

# 因子 key → (dataset, field) 依赖声明（供前端展示与校验）
FACTOR_DATA_REQUIREMENTS: dict[str, dict] = {
    "fund_flow": {"dataset": "moneyflow", "field": "main_net", "window": 20},
    "lhb_count": {"dataset": "lhb", "field": "__row__", "window": 120},
    "lhb_net_buy": {"dataset": "lhb", "field": "net_buy", "window": 20},
    "margin_mood": {"dataset": "margin", "field": "margin_balance", "window": 5},
    "growth": {"dataset": "finance", "field": "profit_yoy", "window": 1},
    "quality": {"dataset": "finance", "field": "roe", "window": 1},
    "concept_heat": {"dataset": "concept_history", "field": "pct_5d", "window": 5},
}

_PREFIX_MAP = (
    ("sh", ("6", "9", "5")),
    ("sz", ("0", "2", "3")),
    ("bj", ("4", "8", "92")),
)


def normalize_code(raw: str) -> str | None:
    """把 600000 / sh600000 / 600000.SH / 000001.SZ / 830799.BJ 等统一为 6 位代码。"""
    if raw is None:
        return None
    s = str(raw).strip().upper()
    if not s:
        return None
    m = re.match(r"^(SH|SZ|BJ)[\.]?(.+)$", s)
    if m:
        s = m.group(2)
    s = s.split(".")[0]
    s = re.sub(r"\D", "", s)
    if len(s) == 6 and s.isdigit():
        return s
    if len(s) == 5 and s.isdigit():
        return s  # 港股风格不处理，直接放弃6位校验
    if s.isdigit() and len(s) < 6:
        s = s.zfill(6)
        return s
    return None


def parse_date(raw) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    s = s.replace("/", "-").replace(".", "-")
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date().isoformat()
        except ValueError:
            return None
    m = re.match(r"^(\d{8})$", s)
    if m:
        try:
            return datetime.strptime(s, "%Y%m%d").date().isoformat()
        except ValueError:
            return None
    return None


def parse_num(raw) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace("%", "")
    if s in ("", "-", "--", "None", "nan", "NaN"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if v == v else None  # 过滤 NaN


# ---------------------------------------------------------------------- CSV 解析
def resolve_field_map(spec: DatasetSpec, csv_columns: list[str], field_map: dict[str, str] | None = None) -> dict[str, str]:
    """把数据集字段映射到 CSV 列名。优先级：显式 field_map > 别名 > 同名字段 key。"""
    cols = {c.strip(): c for c in csv_columns}
    out: dict[str, str] = {}
    for fs in spec.fields:
        chosen = None
        if field_map and fs.key in field_map:
            cand = field_map[fs.key]
            if cand in cols:
                chosen = cols[cand]
        if chosen is None and fs.key in cols:
            chosen = cols[fs.key]
        if chosen is None:
            for alias in fs.aliases:
                if alias in cols:
                    chosen = cols[alias]
                    break
        if chosen is not None:
            out[fs.key] = chosen
    return out


def parse_import_csv(
    spec: DatasetSpec,
    text: str,
    field_map: dict[str, str] | None = None,
) -> dict:
    """解析 CSV 文本 → 校验后的行。返回 {rows, errors, mapping, stats}。"""
    reader = csv.reader(io.StringIO(text))
    rows_raw = [r for r in reader if any((c or "").strip() for c in r)]
    if not rows_raw:
        raise ValueError("CSV 为空")
    header = [h.strip().lstrip("\ufeff") for h in rows_raw[0]]
    mapping = resolve_field_map(spec, header, field_map)
    required_missing = [fs.label for fs in spec.fields if fs.required and fs.key not in mapping]
    if required_missing:
        raise ValueError("缺少必需列: " + "、".join(required_missing) + "（可用 --map 覆盖列名映射）")

    code_col = None
    date_col = None
    for c in header:
        cl = c.lower()
        if code_col is None and cl in ("code", "代码", "股票代码", "证券代码", "symbol", "板块", "板块名称", "板块代码"):
            code_col = c
    if code_col is None:
        code_col = header[0]
    for c in header:
        cl = c.lower()
        if cl in (
            "trade_date", "日期", "交易日期", "date", "上榜日", "上榜日期",
            "报告期", "截止日期", "信用交易日期", "数据日期",
        ):
            date_col = c
            break
    if date_col is None:
        date_col = header[1] if len(header) > 1 else header[0]

    rows: list[dict] = []
    errors: list[str] = []
    skipped_code = skipped_date = skipped_required = 0
    seen: set[tuple[str, str]] = set()
    for ln, r in enumerate(rows_raw[1:], start=2):
        if len(r) > len(header):
            errors.append(f"第{ln}行列数超出表头，已截断")
            r = r[: len(header)]
        get = lambda name: (r[header.index(name)] if name in header and header.index(name) < len(r) else "")
        code = normalize_code(get(code_col)) if spec.kind == "stock" else (get(code_col).strip() or None)
        if not code:
            skipped_code += 1
            continue
        d = parse_date(get(date_col))
        if not d:
            skipped_date += 1
            continue
        vals: dict[str, Any] = {}
        miss_req = False
        for fs in spec.fields:
            if fs.key not in mapping:
                continue
            raw = get(mapping[fs.key])
            if fs.kind == "number":
                v = parse_num(raw)
                if v is None:
                    if fs.required:
                        miss_req = True
                    continue
                vals[fs.key] = v
            elif fs.kind == "date":
                v = parse_date(raw)
                if v is None:
                    if fs.required:
                        miss_req = True
                    continue
                vals[fs.key] = v
            else:
                v = str(raw).strip()
                if v:
                    vals[fs.key] = v
        if miss_req:
            skipped_required += 1
            continue
        if not vals:
            skipped_required += 1
            continue
        key = (code, d)
        if key in seen:
            continue
        seen.add(key)
        rows.append({"code": code, "trade_date": d, "values": vals})

    return {
        "rows": rows,
        "errors": errors[:20],
        "mapping": mapping,
        "stats": {
            "csv_rows": len(rows_raw) - 1,
            "imported": len(rows),
            "skipped_code": skipped_code,
            "skipped_date": skipped_date,
            "skipped_required": skipped_required,
            "duplicate_in_file": (len(rows_raw) - 1) - skipped_code - skipped_date - len(rows),
        },
    }


# ---------------------------------------------------------------------- 入库
def import_rows(conn: sqlite3.Connection, dataset: str, rows: list[dict], *, dry_run: bool = False) -> int:
    spec = DATASET_SPECS.get(dataset)
    if spec is None:
        raise ValueError(f"未知数据集: {dataset}")
    if dry_run:
        return len(rows)
    conn.execute("BEGIN")
    n = 0
    for r in rows:
        conn.execute(
            "INSERT INTO imported_data(dataset, code, trade_date, values_json, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(dataset, code, trade_date) DO UPDATE SET values_json=excluded.values_json, updated_at=excluded.updated_at",
            (dataset, r["code"], r["trade_date"], json.dumps(r["values"], ensure_ascii=False), now_str()),
        )
        n += 1
    conn.commit()
    update_dataset_meta(conn, dataset)
    return n


def update_dataset_meta(conn: sqlite3.Connection, dataset: str) -> None:
    spec = DATASET_SPECS.get(dataset)
    row = conn.execute(
        "SELECT COUNT(*) AS c, MIN(trade_date) AS mn, MAX(trade_date) AS mx FROM imported_data WHERE dataset=?",
        (dataset,),
    ).fetchone()
    conn.execute(
        "INSERT INTO imported_datasets(name, label, fields_json, notes, row_count, date_min, date_max, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET label=excluded.label, fields_json=excluded.fields_json, "
        "row_count=excluded.row_count, date_min=excluded.date_min, date_max=excluded.date_max, updated_at=excluded.updated_at",
        (
            dataset,
            spec.label if spec else dataset,
            json.dumps([{"key": f.key, "label": f.label, "required": f.required} for f in spec.fields], ensure_ascii=False) if spec else "[]",
            spec.notes if spec else "",
            row["c"],
            row["mn"],
            row["mx"],
            now_str(),
        ),
    )
    conn.commit()


def refresh_all_dataset_meta(conn: sqlite3.Connection) -> None:
    for name in DATASET_SPECS:
        try:
            update_dataset_meta(conn, name)
        except Exception:  # noqa: BLE001
            pass


def import_status(conn: sqlite3.Connection) -> dict:
    """数据集覆盖状态（供 CLI status 与前端导出）。"""
    out: dict[str, dict] = {}
    for name, spec in DATASET_SPECS.items():
        row = conn.execute(
            "SELECT COUNT(*) AS c, MIN(trade_date) AS mn, MAX(trade_date) AS mx FROM imported_data WHERE dataset=?",
            (name,),
        ).fetchone()
        fields_avail: dict[str, int] = {}
        for r in conn.execute("SELECT values_json FROM imported_data WHERE dataset=? LIMIT 200000", (name,)):
            try:
                vals = json.loads(r["values_json"])
            except Exception:  # noqa: BLE001
                continue
            for k in vals:
                fields_avail[k] = fields_avail.get(k, 0) + 1
        out[name] = {
            "name": name,
            "label": spec.label,
            "kind": spec.kind,
            "rows": row["c"],
            "date_min": row["mn"],
            "date_max": row["mx"],
            "fields": [
                {
                    "key": f.key,
                    "label": f.label,
                    "required": f.required,
                    "rows": fields_avail.get(f.key, 0),
                }
                for f in spec.fields
            ],
            "factors": list(spec.factors),
            "sources": list(spec.sources),
            "notes": spec.notes,
        }
    return out


# ---------------------------------------------------------------------- 读取与对齐
def load_stock_field(conn: sqlite3.Connection, dataset: str, field_key: str, codes: Iterable[str]) -> dict[str, dict[str, float]]:
    """stock 类数据集：返回 {code: {trade_date: value}}（仅含该字段非空的行）。"""
    out: dict[str, dict[str, float]] = {}
    codes = list(codes)
    if not codes:
        return out
    ph = ",".join("?" * len(codes))
    for r in conn.execute(
        f"SELECT code, trade_date, values_json FROM imported_data WHERE dataset=? AND code IN ({ph})",
        (dataset, *codes),
    ):
        try:
            vals = json.loads(r["values_json"])
        except Exception:  # noqa: BLE001
            continue
        v = vals.get(field_key)
        if isinstance(v, (int, float)):
            out.setdefault(r["code"], {})[r["trade_date"]] = float(v)
    return out


def load_rows_presence(conn: sqlite3.Connection, dataset: str, codes: Iterable[str], field_key: str | None = None) -> dict[str, dict[str, float]]:
    """返回 {code: {trade_date: 1.0}}（出现该行即记 1）；field_key 给定时要求该字段存在。"""
    out: dict[str, dict[str, float]] = {}
    codes = list(codes)
    if not codes:
        return out
    ph = ",".join("?" * len(codes))
    for r in conn.execute(
        f"SELECT code, trade_date, values_json FROM imported_data WHERE dataset=? AND code IN ({ph})",
        (dataset, *codes),
    ):
        if field_key is not None:
            try:
                vals = json.loads(r["values_json"])
            except Exception:  # noqa: BLE001
                continue
            if vals.get(field_key) is None:
                continue
        out.setdefault(r["code"], {})[r["trade_date"]] = 1.0
    return out


FINANCE_FALLBACK_LAG_DAYS = 45  # 无公告日期时的保守可用日（报告期+45天）
PIT_LAG_DAYS = 1                # 公告日期次日起可用（公告多为盘后发布）


def load_finance_asof(conn: sqlite3.Connection, field_key: str, codes: Iterable[str]) -> dict[str, list[tuple[str, float]]]:
    """finance 数据集 PIT 序列：{code: [(可用日期, value), ...]} 按可用日期升序。

    可用日期 = 公告日期 + PIT_LAG_DAYS 自然日；缺失公告日期时 = 报告期 + 45 天。
    """
    out: dict[str, list[tuple[str, float]]] = {}
    codes = list(codes)
    if not codes:
        return out
    ph = ",".join("?" * len(codes))
    for r in conn.execute(
        f"SELECT code, trade_date, values_json FROM imported_data WHERE dataset='finance' AND code IN ({ph})",
        tuple(codes),
    ):
        try:
            vals = json.loads(r["values_json"])
        except Exception:  # noqa: BLE001
            continue
        v = vals.get(field_key)
        if not isinstance(v, (int, float)):
            continue
        base = vals.get("ann_date") or vals.get("report_date")
        d = parse_date(base)
        if not d:
            continue
        if not vals.get("ann_date"):
            d = (datetime.fromisoformat(d) + timedelta(days=FINANCE_FALLBACK_LAG_DAYS)).date().isoformat()
        else:
            d = (datetime.fromisoformat(d) + timedelta(days=PIT_LAG_DAYS)).date().isoformat()
        out.setdefault(r["code"], []).append((d, float(v)))
    for lst in out.values():
        lst.sort(key=lambda x: x[0])
    return out


def finance_asof_array(asof_list: list[tuple[str, float]], dates: list[str]) -> list[float]:
    """按日期列表（升序）对 PIT 序列做 as-of 取值：每个日期取可用日期 ≤ 该日期的最新值。"""
    import bisect

    keys = [x[0] for x in asof_list]
    out: list[float] = []
    for d in dates:
        idx = bisect.bisect_right(keys, d) - 1
        out.append(asof_list[idx][1] if idx >= 0 else float("nan"))
    return out


def load_board_field(conn: sqlite3.Connection, field_key: str) -> dict[str, dict[str, float]]:
    """board 类数据集（concept_history）：{board_name: {trade_date: value}}。"""
    out: dict[str, dict[str, float]] = {}
    for r in conn.execute("SELECT code, trade_date, values_json FROM imported_data WHERE dataset='concept_history'"):
        try:
            vals = json.loads(r["values_json"])
        except Exception:  # noqa: BLE001
            continue
        v = vals.get(field_key)
        if isinstance(v, (int, float)):
            out.setdefault(r["code"], {})[r["trade_date"]] = float(v)
    return out


# 打分/回测侧附加列名（imp_<dataset>_<field>）
def imp_column(dataset: str, field_key: str) -> str:
    return f"imp_{dataset}_{field_key}"


def attach_imported_columns(conn: sqlite3.Connection, bars: "Any", codes: list[str], trade_date: str) -> list[str]:
    """给打分用的 bars DataFrame 附加导入数据列（最新可用值，≤ trade_date）。

    返回附加的列名列表。缺失数据时不加列（对应因子返回 None，权重自动降级）。
    """
    import pandas as pd  # 局部导入

    added: list[str] = []
    dates = sorted(set(bars["trade_date"].tolist())) if len(bars) else []
    if not dates:
        return added

    # stock 类：逐字段构建 (code,date)->value
    plans = [
        ("moneyflow", "main_net"),
        ("moneyflow", "amount"),
        ("lhb", None),  # None → 行存在性
        ("lhb", "net_buy"),
        ("margin", "margin_balance"),
    ]
    code_set = set(codes)
    for dataset, field_key in plans:
        if dataset not in DATASET_SPECS:
            continue
        try:
            data = (
                load_stock_field(conn, dataset, field_key, code_set)
                if field_key
                else load_rows_presence(conn, dataset, code_set)
            )
        except Exception:  # noqa: BLE001
            continue
        if not data:
            continue
        col = imp_column(dataset, field_key or "__row__")
        series: dict[tuple[str, str], float] = {}
        for code, m in data.items():
            for d, v in m.items():
                if d <= trade_date:
                    series[(code, d)] = v
        if not series:
            continue
        bars[col] = [series.get((c, d)) for c, d in zip(bars["code"], bars["trade_date"])]
        bars[col] = pd.to_numeric(bars[col], errors="coerce")
        added.append(col)

    # finance PIT as-of
    for field_key in ("profit_yoy", "roe"):
        try:
            asof = load_finance_asof(conn, field_key, code_set)
        except Exception:  # noqa: BLE001
            continue
        if not asof:
            continue
        col = imp_column("finance", field_key)
        dates_by_code: dict[str, list[str]] = {}
        for c, d in zip(bars["code"], bars["trade_date"]):
            dates_by_code.setdefault(str(c), []).append(str(d))
        asof_map: dict[tuple[str, str], float] = {}
        for c, ds in dates_by_code.items():
            lst = asof.get(c)
            if not lst:
                continue
            arr = finance_asof_array(lst, sorted(set(ds)))
            asof_map.update({(c, d): v for d, v in zip(sorted(set(ds)), arr)})
        vals = [asof_map.get((str(c), str(d)), float("nan")) for c, d in zip(bars["code"], bars["trade_date"])]
        bars[col] = pd.to_numeric(pd.Series(vals), errors="coerce")
        added.append(col)

    # concept_history（板块→成分聚合，用 board_members 静态映射；数据不足时不加列）
    try:
        board_data = load_board_field(conn, "pct_5d")
    except Exception:  # noqa: BLE001
        board_data = {}
    if board_data:
        member_rows = conn.execute(
            "SELECT board_name, code FROM board_members WHERE code IN (" + ",".join("?" * min(len(code_set), 900)) + ")",
            tuple(list(code_set)[:900]),
        ).fetchall()
        stock_boards: dict[str, list[str]] = {}
        for r in member_rows:
            stock_boards.setdefault(r["code"], []).append(r["board_name"])
        col = imp_column("concept_history", "pct_5d")
        vals: list[float] = []
        for c, d in zip(bars["code"], bars["trade_date"]):
            boards = stock_boards.get(c)
            v = float("nan")
            if boards:
                xs = [board_data[b][d] for b in boards if b in board_data and d in board_data[b]]
                if xs:
                    v = sum(xs) / len(xs)
            vals.append(v)
        bars[col] = pd.to_numeric(pd.Series(vals), errors="coerce")
        added.append(col)
    return added
