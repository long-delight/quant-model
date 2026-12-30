"""概念板块完整成分股（v0.14）：板块 → 全部个股列表。

背景：
- 现有 `concept_members` 只抓「重点概念」同花顺成分页前 2 页（20 只/板块），用于梯队/老龙；
  板块表（Tab2）里的 380+ 个概念没有完整成分清单，无法“点击板块展开全部个股”。
- 同花顺概念详情页每页仅 10 只且匿名访问易被限流（387 个板块约需 7000+ 次请求），不适合全量抓取。
- 东方财富 push2 在本项目 GitHub Actions（海外 runner）上大量返回 502，不稳定。
- 改用**腾讯概念板块**（`proxy.finance.qq.com`，与日线主源同域、国内外均可稳定访问）：
  概念列表 `rank/pt/getRank?board_type=gn`（约 800+ 个，200/页），
  板块成分 `rank/hs/getBoardRankList?board_code=pt...`（200 只/页，按 `data.total` 翻页）。
  按板块名称匹配腾讯同名概念（归一化 / 词根）或人工确认的近义别名，每个板块 1~8 次请求取全量成分。

诚实约束（页面同步标注）：
- 成分来自腾讯概念板块，与同花顺概念口径可能略有差异（因此记录匹配来源 src_name 与匹配方式）；
- 匹配不到同名/近义腾讯概念的同花顺概念没有成分数据，页面明确提示「暂无成分数据」；
- 成分变动较慢，按 TTL（默认 7 天）缓存；每次刷新只补抓缺失/过期且按轮动排名优先的板块，
  单次抓取有时间上限（默认 300 秒）；单板块失败保留旧缓存，下次刷新自动重试；
- 成分只做展示/排序（推荐分、涨跌幅、成交额、换手率、最新价均来自库内当日行情与打分），不构成推荐。
"""
from __future__ import annotations

import json
import random
import re
import sqlite3
import time
import unicodedata
from datetime import date
from typing import Callable

from .data import providers, store
from .timeutil import now_str, today_bj

Progress = Callable[[str], None]

TTL_DAYS = 7             # 成分缓存有效期（自然日）
DEFAULT_MAX_PER_RUN = 0  # 每次刷新最多抓取的板块数（0=不限，由 MAX_RUN_SECONDS 兜底）
REQUEST_DELAY = 0.2      # 板块间礼貌间隔（秒；腾讯接口与日线主源同域，稳定性好）
REQUEST_JITTER = 0.1     # 随机抖动上限（秒）
MAX_RUN_SECONDS = 300    # 单次刷新用于抓取成分的时间上限（秒）；超时后停止，剩余板块下次续抓
MAX_CONSECUTIVE_FAILS = 5  # 连续失败达到阈值视为异常/限流，提前结束本次抓取（下次续跑）

SOURCE_LABEL = "腾讯概念板块成分（proxy.finance.qq.com getBoardRankList；按板块名匹配同名/近义腾讯概念，全量成分）"

# 同花顺概念名 -> 腾讯概念名（近义/别名映射，仅收录人工确认的同义命名；键会做归一化比较）
BOARD_ALIASES: dict[str, str] = {
    "金属钴": "钴概念",
    "金属镍": "镍概念",
    "金属铜": "铜概念",
    "同花顺中特估100": "中特估",
    "央企国企改革": "国企改革",
    "深圳国企改革": "深圳国资改革",
    "上海国企改革": "上海国资改革",
    "一体化压铸": "汽车压铸一体化",
    "云办公": "远程办公",
    "鸿蒙概念": "华为鸿蒙",
    "NMN概念": "长寿药NMN",
    "国产航母": "航母概念",
    "参股银行": "银行概念",
    "新能源汽车": "新能源车",
    "阿里巴巴概念": "阿里概念",
    "新型烟草(电子烟)": "电子烟",
    "网红经济": "网红直播",
    "水利": "水利建设",
    "露营经济": "户外用品(露营)",
    "有机硅概念": "有机硅类",
    "冰雪产业": "冰雪概念",
    "空气能热泵": "热泵",
    "生物质能发电": "生物质能",
    "星闪概念": "华为星闪概念",
    "高压快充": "快充概念",
    "脑机接口": "脑科学(脑机接口)",
    "手机游戏": "手游概念",
    "消费电子概念": "消费电子产业",
    "液冷服务器": "液冷概念",
    "东数西算(算力)": "东数西算/算力",
    "短剧游戏": "短剧/互动游戏",
    "新型城镇化": "新型城镇化建设",
    "PET铜箔": "复合集流体(PET铜箔)",
    "HJT电池": "HJT/HIT电池",
    "铜缆高速连接": "铜缆高速连接器",
    "MR(混合现实)": "MR头显",
    "共封装光学(CPO)": "共封装光模块(CPO)",
    "染料": "分散染料",
    "PPP概念": "PPP模式",
    "玻璃基板": "玻璃基板封装",
    "光伏建筑一体化": "BIPV概念(光伏建筑一体化)",
    "注册制次新股": "新股与次新股",
    "蚂蚁集团概念": "蚂蚁金服概念",
    "卫星导航": "北斗导航",
    "雅下水电概念": "雅鲁藏布江水电站",
    "消毒剂": "消毒液",
}


def _noop(msg: str) -> None:
    return None


def _f(v, nd: int = 2):
    if v is None:
        return None
    try:
        if v != v:  # NaN
            return None
    except (TypeError, ValueError):
        pass
    try:
        return round(float(v), nd)
    except (TypeError, ValueError):
        return None


def normalize_board_name(name: str) -> str:
    """板块名归一化：全半角统一、小写、去空白与分隔符。"""
    s = unicodedata.normalize("NFKC", str(name or "")).strip().lower()
    s = re.sub(r"[\s\-_·•/]+", "", s)
    return s


def base_board_name(name: str) -> str:
    """再进一步的「词根」：去「同花顺」前缀、尾部括号说明、常见后缀（概念/概念股/股票/板块/指数）。"""
    s = re.sub(r"^同花顺", "", normalize_board_name(name))
    s = re.sub(r"\([^()]*\)$", "", s)
    s = re.sub(r"(概念股|概念|股票|板块|指数)$", "", s)
    s = re.sub(r"\([^()]*\)$", "", s)
    return s


_ALIAS_NORM: dict[str, str] = {normalize_board_name(k): v for k, v in BOARD_ALIASES.items()}


class BoardMatcher:
    """按名称把板块（同花顺概念）匹配到腾讯概念板块。"""

    def __init__(self, src_boards: list[dict]):
        self.src_rows: list[dict] = []
        self.by_norm: dict[str, dict] = {}
        self.by_base: dict[str, dict] = {}
        self.by_code: dict[str, dict] = {}
        for row in src_boards or []:
            code = str(row.get("code") or row.get("f12") or "").strip()
            name = str(row.get("name") or row.get("f14") or "").strip()
            if not code or not name:
                continue
            item = {"code": code, "name": name}
            self.src_rows.append(item)
            self.by_code.setdefault(code, item)
            n = normalize_board_name(name)
            if n:
                self.by_norm.setdefault(n, item)
            b = base_board_name(name)
            if b:
                self.by_base.setdefault(b, item)

    def _lookup_name(self, name: str) -> dict | None:
        n = normalize_board_name(name)
        if not n:
            return None
        if n in self.by_norm:
            return self.by_norm[n]
        b = base_board_name(name)
        if b and b in self.by_base:
            return self.by_base[b]
        return None

    def match(self, name: str, board_code: str | None = None) -> dict | None:
        """返回 {"code","name","via"} 或 None。via ∈ code/exact/alias/base。"""
        code = str(board_code or "").strip()
        if re.fullmatch(r"pt[0-9A-Za-z]+", code) and code in self.by_code:
            src = self.by_code[code]
            return {"code": src["code"], "name": src["name"], "via": "code"}
        n = normalize_board_name(name)
        if not n:
            return None
        if n in self.by_norm:
            src = self.by_norm[n]
            return {"code": src["code"], "name": src["name"], "via": "exact"}
        alias = _ALIAS_NORM.get(n)
        if alias:
            src = self._lookup_name(alias)
            if src:
                return {"code": src["code"], "name": src["name"], "via": "alias"}
        src = self._lookup_name(name)
        if src:
            return {"code": src["code"], "name": src["name"], "via": "base"}
        return None


def _load_summary(conn: sqlite3.Connection) -> dict:
    raw = store.get_meta(conn, "board_members_summary")
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
    except Exception:  # noqa: BLE001
        return {}
    return obj if isinstance(obj, dict) else {}


def _board_list(conn: sqlite3.Connection, trade_date: str) -> list[dict]:
    """当日概念板块（按轮动排名升序，靠前优先抓取；含来源 board_code 时可直接用代码匹配）。"""
    try:
        rows = conn.execute(
            "SELECT name, board_code FROM concept_daily WHERE trade_date=? "
            "ORDER BY CASE WHEN rotation_rank IS NULL THEN 1 ELSE 0 END, rotation_rank, name",
            (trade_date,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [{"n": str(r["name"]), "code": r["board_code"]} for r in rows if str(r["name"] or "").strip()]


def _freshness(conn: sqlite3.Connection) -> dict[tuple[str, str], dict]:
    """各板块现有成分缓存的 (板块, 来源板块代码) -> {date, n}。"""
    out: dict[tuple[str, str], dict] = {}
    try:
        rows = conn.execute(
            "SELECT board_name, src_code, MAX(snapshot_date) AS d, COUNT(*) AS n "
            "FROM board_members GROUP BY board_name, src_code"
        ).fetchall()
    except sqlite3.OperationalError:
        return out
    for r in rows:
        out[(str(r["board_name"]), str(r["src_code"]))] = {"date": str(r["d"] or ""), "n": int(r["n"] or 0)}
    return out


def _age_days(snapshot_date: str, today_d: date) -> int | None:
    try:
        d = date.fromisoformat(str(snapshot_date)[:10])
    except (TypeError, ValueError):
        return None
    return (today_d - d).days


def _is_fresh(entry: dict | None, today_d: date, ttl_days: int) -> bool:
    if not entry or entry.get("n", 0) <= 0:
        return False
    age = _age_days(entry.get("date", ""), today_d)
    if age is None:
        return False
    return 0 <= age < max(1, int(ttl_days))


def refresh_board_members(
    conn: sqlite3.Connection,
    trade_date: str | None = None,
    *,
    force: bool = False,
    ttl_days: int = TTL_DAYS,
    max_boards: int | None = None,
    delay: float = REQUEST_DELAY,
    jitter: float = REQUEST_JITTER,
    today: date | None = None,
    max_seconds: float = MAX_RUN_SECONDS,
    progress: Progress = _noop,
) -> dict:
    """抓取/刷新板块完整成分（腾讯同名概念），写入 board_members 并返回摘要。

    - 仅抓取「缺失或超过 TTL」的板块，按轮动排名优先；max_boards=None 用默认值（0=不限制），<=0 不限制；
    - 单板块失败保留旧缓存并记录，不中断其他板块；连续失败 ≥ MAX_CONSECUTIVE_FAILS 提前结束（疑似限流/异常）；
    - 单次抓取超过 max_seconds（默认 300s）提前结束，剩余板块下次刷新续抓；
    - 腾讯概念列表不可用时保留旧缓存，摘要 available 反映库内是否仍有可用成分。
    """
    started = time.time()
    trade_date = (
        str(trade_date)
        if trade_date
        else str(
            store.get_meta(conn, "latest_trade_date")
            or store.get_meta(conn, "scoring_trade_date")
            or store.max_bar_date(conn)
            or ""
        )
    )
    now = now_str()
    today_d = today or today_bj()
    budget = DEFAULT_MAX_PER_RUN if max_boards is None else int(max_boards)
    existing = _freshness(conn)

    def _totals() -> dict:
        try:
            r = conn.execute(
                "SELECT COUNT(*) AS rows, COUNT(DISTINCT board_name) AS boards, COUNT(DISTINCT code) AS codes FROM board_members"
            ).fetchone()
            return {"rows": int(r["rows"] or 0), "boards": int(r["boards"] or 0), "codes": int(r["codes"] or 0)}
        except sqlite3.OperationalError:
            return {"rows": 0, "boards": 0, "codes": 0}

    if not trade_date:
        return {"available": False, "reason": "缺少交易日，无法匹配板块成分"}
    boards = _board_list(conn, trade_date)
    if not boards:
        tot = _totals()
        return {
            "available": bool(tot["boards"]),
            "trade_date": trade_date,
            "reason": "当日无概念板块快照（无法匹配成分）",
            "rows_total": tot["rows"],
        }

    try:
        src_raw = providers.fetch_qq_concept_boards()
    except Exception as exc:  # noqa: BLE001
        tot = _totals()
        summary = {
            "updated_at": now,
            "trade_date": trade_date,
            "available": bool(tot["boards"]),
            "source": "tencent_concept_cons",
            "source_label": SOURCE_LABEL,
            "boards_total": len(boards),
            "reason": "腾讯概念板块列表不可用（保留已有成分缓存，下次刷新重试）",
            "error": f"{type(exc).__name__}: {exc}"[:200],
            "fetched_ok": 0,
            "fetched_failed": 0,
            "rows_total": tot["rows"],
            "boards_with_members": tot["boards"],
            "unique_codes": tot["codes"],
            "elapsed_sec": round(time.time() - started, 1),
        }
        store.set_meta(conn, "board_members_summary", summary)
        conn.commit()
        progress(f"      腾讯概念板块列表不可用，保留已有成分缓存：{summary['error'][:100]}")
        return summary

    matcher = BoardMatcher(src_raw)
    matched: list[dict] = []
    unmatched: list[str] = []
    via_counts: dict[str, int] = {}
    for b in boards:
        m = matcher.match(b["n"], b.get("code"))
        if not m:
            unmatched.append(b["n"])
            continue
        via_counts[m["via"]] = via_counts.get(m["via"], 0) + 1
        matched.append({"n": b["n"], "src_code": m["code"], "src_name": m["name"], "via": m["via"]})

    fresh_boards: list[str] = []
    targets: list[dict] = []
    for m in matched:
        entry = existing.get((m["n"], m["src_code"]))
        if not force and _is_fresh(entry, today_d, ttl_days):
            fresh_boards.append(m["n"])
        else:
            targets.append(m)

    if budget > 0:
        targets = targets[:budget]

    ok = 0
    failed: list[dict] = []
    consec = 0
    aborted = False
    stopped = ""
    if targets:
        progress(
            f"      板块成分：待抓 {len(targets)} 个（已匹配腾讯概念 {len(matched)} 个、未匹配 {len(unmatched)} 个、"
            f"缓存仍有效 {len(fresh_boards)} 个）"
        )
    for i, t in enumerate(targets):
        if i:
            if max_seconds and max_seconds > 0 and (time.time() - started) > float(max_seconds):
                stopped = "time_budget"
                progress(f"      板块成分抓取已达单次时间上限 {int(max_seconds)}s，剩余板块下次刷新续抓")
                break
            wait = max(0.0, float(delay))
            if jitter > 0:
                wait += random.uniform(0.0, max(0.0, float(jitter)))
            if wait > 0:
                time.sleep(wait)
        try:
            items = providers.fetch_qq_board_cons(t["src_code"])
        except Exception as exc:  # noqa: BLE001
            kind = getattr(exc, "kind", "") or ("network" if isinstance(exc, TimeoutError) else "provider")
            failed.append(
                {
                    "board": t["n"],
                    "src": t["src_name"],
                    "src_code": t["src_code"],
                    "kind": str(kind),
                    "error": f"{type(exc).__name__}: {exc}"[:160],
                }
            )
            consec += 1
            progress(f"      {t['n']}: 抓取失败（{kind}），保留旧缓存")
            if consec >= MAX_CONSECUTIVE_FAILS:
                aborted = True
                stopped = "rate_limit"
                progress(f"      连续 {consec} 个板块失败（疑似异常/限流），本次提前结束，剩余板块下次刷新续抓")
                break
            continue
        consec = 0
        if not items:
            failed.append(
                {
                    "board": t["n"],
                    "src": t["src_name"],
                    "src_code": t["src_code"],
                    "kind": "no_data",
                    "error": "腾讯返回成分空列表",
                }
            )
            continue
        conn.execute("DELETE FROM board_members WHERE board_name=?", (t["n"],))
        conn.executemany(
            "INSERT OR REPLACE INTO board_members "
            "(board_name, src_code, src_name, code, name, snapshot_date, updated_at) VALUES (?,?,?,?,?,?,?)",
            [(t["n"], t["src_code"], t["src_name"], it["code"], it.get("name"), trade_date, now) for it in items],
        )
        conn.commit()
        ok += 1
        progress(f"      {t['n']}: 成分 {len(items)} 只（腾讯「{t['src_name']}」，匹配方式 {t['via']}）")

    tot = _totals()
    after = _freshness(conn)
    pending = [m["n"] for m in matched if not _is_fresh(after.get((m["n"], m["src_code"])), today_d, ttl_days)]
    summary = {
        "updated_at": now,
        "trade_date": trade_date,
        "available": bool(tot["boards"]),
        "source": "tencent_concept_cons",
        "source_label": SOURCE_LABEL,
        "boards_total": len(boards),
        "mapped_boards": len(matched),
        "mapped_by": via_counts,
        "unmatched_count": len(unmatched),
        "unmatched_boards": unmatched[:80],
        "fresh_skipped": len(fresh_boards),
        "fetched_ok": ok,
        "fetched_failed": len(failed),
        "failed": failed[:30],
        "aborted": aborted,
        "stopped": stopped,
        "pending_boards": len(pending),
        "pending_sample": pending[:30],
        "rows_total": tot["rows"],
        "boards_with_members": tot["boards"],
        "unique_codes": tot["codes"],
        "ttl_days": int(ttl_days),
        "max_per_run": budget,
        "elapsed_sec": round(time.time() - started, 1),
    }
    if not summary["available"]:
        summary["reason"] = "尚无板块成分缓存（首次抓取未成功，下次刷新重试）"
    store.set_meta(conn, "board_members_summary", summary)
    conn.commit()
    progress(
        f"      板块成分缓存：{summary['boards_with_members']}/{len(boards)} 个板块有成分"
        f"（{summary['rows_total']} 行 / {summary['unique_codes']} 只），本次成功 {ok} 个、失败 {len(failed)} 个、"
        f"待补 {len(pending)} 个"
    )
    return summary


def build_board_members_payload(
    conn: sqlite3.Connection,
    trade_date: str | None = None,
    board_names: list[str] | None = None,
    quotes_fetcher: Callable[[list[str]], dict] | None = None,
) -> dict:
    """导出前端懒加载的板块成分数据（web/data/board_members.js 的 window.QUANT_BOARD_MEMBERS）。

    结构：
      {date, snapshot, src, boards: {板块名: {c: 来源板块代码, e: 来源概念名, d: 快照日, m: [成分代码...]}},
       extra: {代码: [名称, 收盘, 涨跌幅, 成交额亿, 换手率%, 市场]}, meta: {...}}
    打分池内个股的行情/推荐分直接复用 bundle 的 scores.stocks（不重复导出）；extra 仅收录不在打分池的成分股
    （科创板/北交所/ST 等，库内 securities 无当日行情）；quotes_fetcher 传入时用它（如腾讯 qt 快照）
    补齐这些个股的最新价/涨跌幅/成交额/换手率，失败静默降级为空字段。
    """
    try:
        trade_date = (
            str(trade_date)
            if trade_date
            else str(
                store.get_meta(conn, "latest_trade_date")
                or store.get_meta(conn, "scoring_trade_date")
                or store.max_bar_date(conn)
                or ""
            )
        )
    except sqlite3.OperationalError:
        trade_date = str(trade_date or "")
    if not trade_date:
        return {
            "date": None,
            "snapshot": None,
            "src": "tencent_concept_cons",
            "boards": {},
            "extra": {},
            "meta": {"boards": 0, "stocks": 0, "rows": 0, "extra": 0, "board_names_total": 0},
        }
    if board_names is None:
        try:
            board_names = [
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM concept_daily WHERE trade_date=? ORDER BY rotation_rank", (trade_date,)
                ).fetchall()
            ]
        except sqlite3.OperationalError:
            board_names = []
    board_names = [str(n) for n in (board_names or []) if str(n or "").strip()]
    order = {n: i for i, n in enumerate(board_names)}

    rows: list[sqlite3.Row] = []
    try:
        rows = conn.execute(
            "SELECT board_name, src_code, src_name, code, snapshot_date FROM board_members"
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []

    by_board: dict[str, dict] = {}
    for r in rows:
        b = str(r["board_name"])
        if b not in order:
            continue
        item = by_board.get(b)
        if item is None:
            item = {
                "c": str(r["src_code"] or ""),
                "e": str(r["src_name"] or ""),
                "d": str(r["snapshot_date"] or ""),
                "m": [],
            }
            by_board[b] = item
        item["m"].append(str(r["code"]))
    for item in by_board.values():
        item["m"] = sorted(set(c for c in item["m"] if c))

    try:
        scored_codes = {
            str(r["code"])
            for r in conn.execute("SELECT code FROM scores WHERE trade_date=?", (trade_date,)).fetchall()
        }
    except sqlite3.OperationalError:
        scored_codes = set()

    extra: dict[str, list] = {}
    all_codes = sorted({c for item in by_board.values() for c in item["m"]})
    if all_codes:
        try:
            sec_rows = conn.execute(
                "SELECT code, name, board, latest_trade_date, latest_close, pct_chg, amount, turnover FROM securities"
            ).fetchall()
        except sqlite3.OperationalError:
            sec_rows = []
        sec = {str(r["code"]): r for r in sec_rows}
        for c in all_codes:
            if c in scored_codes:
                continue
            s = sec.get(c)
            if s is None:
                extra[c] = [None, None, None, None, None, None]
                continue
            same_day = str(s["latest_trade_date"] or "") == trade_date
            extra[c] = [
                (str(s["name"]) if s["name"] else None),
                _f(s["latest_close"], 2) if same_day else None,
                _f(s["pct_chg"], 2) if same_day else None,
                _f(float(s["amount"]) / 1e8, 2) if same_day and s["amount"] is not None else None,
                _f(float(s["turnover"]) * 100.0, 2) if same_day and s["turnover"] is not None else None,
                (str(s["board"]) if s["board"] else None),
            ]

    if quotes_fetcher is not None and extra:
        need = [c for c, arr in extra.items() if arr[1] is None or arr[2] is None]
        if need:
            try:
                quotes = quotes_fetcher(need) or {}
            except Exception:  # noqa: BLE001 - 行情补充失败不影响板块成分导出
                quotes = {}
            for c in need:
                q = quotes.get(c)
                if not isinstance(q, dict):
                    continue
                arr = extra[c]
                if arr[0] is None and q.get("name"):
                    arr[0] = str(q["name"])
                if arr[1] is None and q.get("close") is not None:
                    arr[1] = _f(q["close"], 2)
                if arr[2] is None and q.get("pct") is not None:
                    arr[2] = _f(q["pct"], 2)
                if arr[3] is None and q.get("amount") is not None:
                    arr[3] = _f(q["amount"], 2)
                if arr[4] is None and q.get("turnover") is not None:
                    arr[4] = _f(q["turnover"], 2)

    boards_sorted = {k: by_board[k] for k in sorted(by_board, key=lambda x: order[x])}
    snapshots = [item["d"] for item in boards_sorted.values() if item.get("d")]
    return {
        "date": trade_date,
        "snapshot": max(snapshots) if snapshots else None,
        "src": "tencent_concept_cons",
        "boards": boards_sorted,
        "extra": extra,
        "meta": {
            "boards": len(boards_sorted),
            "stocks": len(all_codes),
            "rows": sum(len(item["m"]) for item in boards_sorted.values()),
            "extra": len(extra),
            "board_names_total": len(board_names),
        },
    }
