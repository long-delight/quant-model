"""个股 K 线 + 多指标加权买卖点（signal-v1）。

口径（与既有回测/胜率框架保持一致，详见页面与 README）：
- 指标：买入侧 8 个、卖出侧 8 个，每个指标先归一化为 0~1 分（连续值，非 0/1 开关），
  各自按 `config/signal_weights.json` 的权重加权平均得到 0~100 分的买入分/卖出分；
  净分 net = 买入分 - 卖出分，按阈值分为 强买 / 买 / 观望 / 卖 / 强卖。
- 指标仅用当日及之前的数据（无未来函数）；上市后前 65 根 K 线视为预热，不出信号。
- 历史胜率：与组合回测同一套口径——信号当日收盘为基准，观察其后第 5/10/20 个交易日
  收盘的个股收益，减去同期沪深300收益；按方向判定命中（看多=超额>0，看空=超额<0），
  给出 Wilson 95% 置信区间、绝对胜率、平均超额、以及扣除一次往返成本后的命中率。
- 事件口径：按信号进入买入/卖出区域的首日计为 1 次信号（不是每天都重复计），
  单个指标按得分首次达到 >= trigger_score（默认 0.6）计为 1 次触发。
- 成本：默认单次往返 0.35%（佣金万2.5最低5元按 1 万元委托近似 0.05%/边 + 印花税0.05%
  + 过户费0.001%/边 + 滑点0.1%/边；ETF 免印花税按 0.30%）。胜率表的“成本调整后命中率”
  即从超额中扣掉该成本。
- 样本内/外切分：与因子复核一致，2017-01-01 ~ 2022-12-30 为前段（样本内），
  2023-01-03 起为后段（样本外）。
- K 线导出范围：各池头部可执行标的（主板前 50 / 创业板前 15 / ETF 前 10）与近期
  多空信号股（最多 25 买 + 10 卖），每只导出最近 140 个交易日的日线、均线、买卖分。

局限（页面会明示）：
- 信号是规则打分，不是收益保证；历史胜率未考虑涨跌停无法成交、停牌、盘中滑点差异等细节；
  同一指标在单边行情里会连续触发/聚集，事件口径只取首次进入区域，仍有时间聚集。
- 只导出部分标的的 K 线，以控制静态数据包体积；其余标的可在选股页查看综合分。
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from .config import SIGNAL_WEIGHTS_PATH
from .data import store

Progress = Callable[[str], None]
BENCHMARK_SYMBOL = "sh000300"
BENCHMARK_NAME = "沪深300"
WARMUP = 65
STAMP_DUTY = 0.0005


def _noop(msg: str) -> None:
    return None


# ---------------------------------------------------------------- 指标元数据
BUY_INDICATORS = [
    {
        "key": "trend_align",
        "label": "均线多头排列",
        "formula": "[(MA5>MA10)+(MA10>MA20)+(MA20>MA60)+(收盘>MA20)] / 4",
        "description": "趋势确认：均线由短到长依次多头排列且价格站上 MA20 的程度。",
    },
    {
        "key": "macd_golden",
        "label": "MACD 金叉/红柱",
        "formula": "0.5 + ((DIF-DEA)/收盘*100)/0.8（截断 0~1）；近 3 日金叉则至少 0.9",
        "description": "MACD 柱由负转正或维持红柱，金叉后短期加分。",
    },
    {
        "key": "rsi_oversold",
        "label": "RSI 超卖/回升",
        "formula": "clip((45-RSI14)/20, 0, 1)；RSI 上穿 30 时至少 0.7",
        "description": "RSI 越低代表超卖程度越深，刚脱离超卖区视为反弹起步。",
    },
    {
        "key": "kdj_low_cross",
        "label": "KDJ 低位金叉",
        "formula": "clip((40-K)/40, 0, 1) × (0.4+0.6×(K>D))；低位金叉 3 日内且 K<40 至少 0.85",
        "description": "KDJ 在低位拐头向上或形成金叉。",
    },
    {
        "key": "boll_lower",
        "label": "布林下轨支撑",
        "formula": "clip((MA20-收盘)/(2×STD20), 0, 1)",
        "description": "价格接近或跌破布林下轨的程度，越接近 1 越超跌。",
    },
    {
        "key": "vol_breakout",
        "label": "放量上涨",
        "formula": "clip((量/前5日均量-1)/1.5, 0, 1) × clip(涨幅/3%, 0, 1)，仅收盘>MA20 时计分",
        "description": "成交量相对前 5 日均量放大且价格上涨，同时站上 MA20。",
    },
    {
        "key": "ma_reversion",
        "label": "乖离超跌回归",
        "formula": "clip(-(收盘/MA20-1)×100/12, 0, 1)",
        "description": "价格低于 MA20 的幅度越大，均值回归买分越高。",
    },
    {
        "key": "high_breakout",
        "label": "20 日新高突破",
        "formula": "clip((收盘/前20日最高价-0.96)/0.05, 0, 1)",
        "description": "收盘逼近或突破前 20 日最高价。",
    },
]

SELL_INDICATORS = [
    {
        "key": "trend_break",
        "label": "均线空头破位",
        "formula": "[(MA5<MA10)+(MA10<MA20)+(收盘<MA20)+(收盘<MA60)] / 4",
        "description": "均线空头排列且价格跌破 MA20/MA60 的程度。",
    },
    {
        "key": "macd_dead",
        "label": "MACD 死叉/绿柱",
        "formula": "0.5 - ((DIF-DEA)/收盘*100)/0.8（截断 0~1）；近 3 日死叉则至少 0.9",
        "description": "MACD 柱由正转负或维持绿柱，死叉后短期减分。",
    },
    {
        "key": "rsi_overbought",
        "label": "RSI 超买",
        "formula": "clip((RSI14-55)/25, 0, 1)",
        "description": "RSI 越高代表超买越严重。",
    },
    {
        "key": "kdj_high_dead",
        "label": "KDJ 高位死叉",
        "formula": "clip((K-60)/30, 0, 1) × (0.4+0.6×(K<D))；高位死叉 3 日内且 K>60 至少 0.85",
        "description": "KDJ 在高位拐头向下或形成死叉。",
    },
    {
        "key": "boll_upper",
        "label": "布林上轨压力",
        "formula": "clip((收盘-MA20)/(2×STD20), 0, 1)",
        "description": "价格接近或突破布林上轨的程度。",
    },
    {
        "key": "vol_distribution",
        "label": "放量下跌",
        "formula": "clip((量/前5日均量-1)/1.5, 0, 1) × clip(-涨幅/3%, 0, 1)，仅收盘<MA20 时计分",
        "description": "成交量放大且价格下跌，同时位于 MA20 下方。",
    },
    {
        "key": "ma5_pressure",
        "label": "MA5 连续压制",
        "formula": "clip(连续收盘<MA5 的天数/5, 0, 1)",
        "description": "连续多日收在 MA5 下方，短线走弱；与模板“MA5压制天数”一致。",
    },
    {
        "key": "drawdown_20",
        "label": "20 日高点回撤",
        "formula": "clip((1 - 收盘/20日最高收盘)/0.12, 0, 1)",
        "description": "从近 20 日最高收盘回撤的幅度，越大代表趋势破坏越重。",
    },
]
BUY_KEYS = [x["key"] for x in BUY_INDICATORS]
SELL_KEYS = [x["key"] for x in SELL_INDICATORS]
LABELS = {2: "强买", 1: "买", 0: "观望", -1: "卖", -2: "强卖"}


@dataclass
class SignalConfig:
    version: str = "signal-v1"
    horizons: tuple[int, ...] = (5, 10, 20)
    thresholds: dict = field(default_factory=lambda: {"strong_buy": 20, "buy": 10, "sell": -10, "strong_sell": -20})
    trigger_score: float = 0.6
    min_coverage: float = 0.6
    round_trip_cost: float = 0.0035
    split_date: str = "2022-12-30"
    watchlist: dict = field(
        default_factory=lambda: {
            "main": 50,
            "chinext": 15,
            "etf": 10,
            "signal_extra": 25,
            "signal_extra_sell": 10,
            "kline_bars": 140,
        }
    )
    buy_weights: dict = field(default_factory=lambda: {k: 1.0 for k in BUY_KEYS})
    sell_weights: dict = field(default_factory=lambda: {k: 1.0 for k in SELL_KEYS})

    def public(self) -> dict:
        return {
            "version": self.version,
            "horizons": list(self.horizons),
            "thresholds": dict(self.thresholds),
            "trigger_score": float(self.trigger_score),
            "min_coverage": float(self.min_coverage),
            "round_trip_cost": float(self.round_trip_cost),
            "split_date": self.split_date,
            "watchlist": dict(self.watchlist),
            "buy_weights": {k: float(self.buy_weights.get(k, 0.0)) for k in BUY_KEYS},
            "sell_weights": {k: float(self.sell_weights.get(k, 0.0)) for k in SELL_KEYS},
        }


def load_signal_config(path: Path | None = None) -> SignalConfig:
    p = Path(path) if path is not None else SIGNAL_WEIGHTS_PATH
    cfg = SignalConfig()
    if not p.exists():
        return cfg
    raw = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return cfg
    cfg.version = str(raw.get("version", cfg.version))
    if isinstance(raw.get("horizons"), (list, tuple)):
        cfg.horizons = tuple(int(x) for x in raw["horizons"] if int(x) > 0)
    if isinstance(raw.get("thresholds"), dict):
        th = dict(cfg.thresholds)
        for k in th:
            if k in raw["thresholds"]:
                th[k] = float(raw["thresholds"][k])
        cfg.thresholds = th
    for key in ("trigger_score", "min_coverage", "round_trip_cost"):
        if key in raw:
            try:
                setattr(cfg, key, float(raw[key]))
            except (TypeError, ValueError):
                pass
    if raw.get("split_date"):
        cfg.split_date = str(raw["split_date"])
    if isinstance(raw.get("watchlist"), dict):
        wl = dict(cfg.watchlist)
        for k, v in raw["watchlist"].items():
            try:
                wl[k] = int(v)
            except (TypeError, ValueError):
                pass
        cfg.watchlist = wl
    if isinstance(raw.get("buy_weights"), dict):
        cfg.buy_weights = {k: float(raw["buy_weights"].get(k, 0.0) or 0.0) for k in BUY_KEYS}
    if isinstance(raw.get("sell_weights"), dict):
        cfg.sell_weights = {k: float(raw["sell_weights"].get(k, 0.0) or 0.0) for k in SELL_KEYS}
    return cfg


# ---------------------------------------------------------------- 基础指标
def _s(x: np.ndarray) -> pd.Series:
    return pd.Series(np.asarray(x, dtype=np.float64))


def _roll_mean(x: np.ndarray, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).mean().to_numpy(dtype=np.float64)


def _roll_std(x: np.ndarray, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).std(ddof=0).to_numpy(dtype=np.float64)


def _roll_max(x: np.ndarray, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).max().to_numpy(dtype=np.float64)


def _roll_min(x: np.ndarray, n: int) -> np.ndarray:
    return _s(x).rolling(n, min_periods=n).min().to_numpy(dtype=np.float64)


def _ema(x: np.ndarray, span: float) -> np.ndarray:
    return _s(x).ewm(span=span, adjust=False).mean().to_numpy(dtype=np.float64)


def _shift(x: np.ndarray, n: int = 1) -> np.ndarray:
    return _s(x).shift(n).to_numpy(dtype=np.float64)


def _recent_cross(fast: np.ndarray, slow: np.ndarray, window: int = 3) -> np.ndarray:
    cross = (fast > slow) & (_shift(fast) <= _shift(slow))
    return _s(cross.astype(float)).rolling(window, min_periods=1).max().fillna(0.0).to_numpy() > 0


def _weighted(scores: dict[str, np.ndarray], weights: dict[str, float], min_cov: float):
    keys = [k for k in scores]
    arr = np.vstack([scores[k] for k in keys])
    w = np.array([max(0.0, float(weights.get(k, 0.0))) for k in keys], dtype=np.float64)[:, None]
    total_w = float(w.sum())
    if total_w <= 0:
        return np.full(arr.shape[1], np.nan), np.zeros(arr.shape[1])
    mask = np.isfinite(arr)
    den = (mask * w).sum(axis=0)
    num = np.where(mask, arr * w, 0.0).sum(axis=0)
    cov = den / total_w
    out = np.full(arr.shape[1], np.nan, dtype=np.float64)
    ok = (cov >= min_cov - 1e-12) & (den > 0)
    out[ok] = 100.0 * num[ok] / den[ok]
    return out, cov


def _label_codes(net: np.ndarray, thresholds: dict) -> np.ndarray:
    lab = np.zeros(len(net), dtype=np.int8)
    with np.errstate(invalid="ignore"):
        lab[net >= thresholds["buy"]] = 1
        lab[net >= thresholds["strong_buy"]] = 2
        lab[net <= thresholds["sell"]] = -1
        lab[net <= thresholds["strong_sell"]] = -2
    lab[~np.isfinite(net)] = 0
    return lab


def compute_stock_signals(
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    cfg: SignalConfig | None = None,
) -> dict:
    """对单只标的按日计算指标与买卖分（无未来函数）。返回 numpy 数组字典。"""
    cfg = cfg or load_signal_config()
    o, h, l, c, v = (np.asarray(x, dtype=np.float64) for x in (open_, high, low, close, volume))
    n = len(c)
    empty = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return {
            "ma5": empty,
            "ma10": empty,
            "ma20": empty,
            "ma60": empty,
            "bs": empty,
            "ss": empty,
            "net": empty,
            "label": np.zeros(0, dtype=np.int8),
            "buy_ind": {k: empty for k in BUY_KEYS},
            "sell_ind": {k: empty for k in SELL_KEYS},
        }

    ma5 = _roll_mean(c, 5)
    ma10 = _roll_mean(c, 10)
    ma20 = _roll_mean(c, 20)
    ma60 = _roll_mean(c, 60)
    std20 = _roll_std(c, 20)

    ema12 = _ema(c, 12)
    ema26 = _ema(c, 26)
    dif = ema12 - ema26
    dea = _ema(dif, 9)
    hist = dif - dea

    delta = np.diff(c, prepend=np.nan)
    gain = np.where(delta > 0, delta, 0.0)
    loss = np.where(delta < 0, -delta, 0.0)
    gain[0] = np.nan
    loss[0] = np.nan
    avg_g = pd.Series(gain).ewm(alpha=1.0 / 14.0, adjust=False).mean().to_numpy(dtype=np.float64)
    avg_l = pd.Series(loss).ewm(alpha=1.0 / 14.0, adjust=False).mean().to_numpy(dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = avg_g / avg_l
        rsi = 100.0 - 100.0 / (1.0 + rs)
    rsi = np.where(avg_l == 0, np.where(avg_g > 0, 100.0, 50.0), rsi)
    rsi[:2] = np.nan

    low9 = _roll_min(l, 9)
    high9 = _roll_max(h, 9)
    den9 = high9 - low9
    with np.errstate(divide="ignore", invalid="ignore"):
        rsv = np.where(den9 > 0, (c - low9) / den9 * 100.0, 50.0)
    rsv = np.where(np.isfinite(den9), rsv, 50.0)
    k = pd.Series(rsv).ewm(alpha=1.0 / 3.0, adjust=False).mean().to_numpy(dtype=np.float64)
    d = pd.Series(k).ewm(alpha=1.0 / 3.0, adjust=False).mean().to_numpy(dtype=np.float64)

    prev_close = _shift(c, 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        pct = c / prev_close - 1.0
        vol_ma5_prev = _shift(_roll_mean(v, 5), 1)
        vol_ratio = np.where(vol_ma5_prev > 0, v / vol_ma5_prev, np.nan)
        bias20 = (c / ma20 - 1.0) * 100.0
        half_band = 2.0 * std20
        z_band = np.where(half_band > 0, (c - ma20) / half_band, np.nan)
    prev_high20 = _shift(_roll_max(h, 20), 1)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio_high = np.where(prev_high20 > 0, c / prev_high20, np.nan)

    valid_ma = np.isfinite(ma5) & np.isfinite(ma10) & np.isfinite(ma20) & np.isfinite(ma60)
    # ---- 买入侧 8 指标 ----
    trend_align = np.where(
        valid_ma,
        ((ma5 > ma10).astype(float) + (ma10 > ma20).astype(float) + (ma20 > ma60).astype(float) + (c > ma20).astype(float)) / 4.0,
        np.nan,
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        hist_norm = hist / c * 100.0
    macd_base = np.clip(0.5 + hist_norm / 0.8, 0.0, 1.0)
    macd_golden = np.where(_recent_cross(dif, dea, 3), np.maximum(macd_base, 0.9), macd_base)
    rsi_oversold = np.clip((45.0 - rsi) / 20.0, 0.0, 1.0)
    rebound = (rsi > 30.0) & (_shift(rsi) < 30.0) & np.isfinite(rsi)
    rsi_oversold = np.where(rebound, np.maximum(rsi_oversold, 0.7), rsi_oversold)
    kdj_low = np.clip((40.0 - k) / 40.0, 0.0, 1.0) * (0.4 + 0.6 * (k > d))
    kdj_low = np.where(_recent_cross(k, d, 3) & (k < 40.0), np.maximum(kdj_low, 0.85), kdj_low)
    boll_lower = np.clip(-z_band, 0.0, 1.0)
    vr_score = np.clip((vol_ratio - 1.0) / 1.5, 0.0, 1.0)
    up_score = np.clip(pct / 0.03, 0.0, 1.0)
    vol_breakout = np.where(np.isfinite(ma20) & (c > ma20), vr_score * up_score, 0.0)
    vol_breakout = np.where(np.isfinite(vol_ratio) & np.isfinite(pct) & np.isfinite(ma20), vol_breakout, np.nan)
    ma_reversion = np.clip(-bias20 / 12.0, 0.0, 1.0)
    high_breakout = np.clip((ratio_high - 0.96) / 0.05, 0.0, 1.0)

    buy_ind = {
        "trend_align": trend_align,
        "macd_golden": macd_golden,
        "rsi_oversold": rsi_oversold,
        "kdj_low_cross": kdj_low,
        "boll_lower": boll_lower,
        "vol_breakout": vol_breakout,
        "ma_reversion": ma_reversion,
        "high_breakout": high_breakout,
    }

    # ---- 卖出侧 8 指标 ----
    trend_break = np.where(
        valid_ma,
        ((ma5 < ma10).astype(float) + (ma10 < ma20).astype(float) + (c < ma20).astype(float) + (c < ma60).astype(float)) / 4.0,
        np.nan,
    )
    macd_base_s = np.clip(0.5 - hist_norm / 0.8, 0.0, 1.0)
    macd_dead = np.where(_recent_cross(dea, dif, 3), np.maximum(macd_base_s, 0.9), macd_base_s)
    rsi_over = np.clip((rsi - 55.0) / 25.0, 0.0, 1.0)
    kdj_high = np.clip((k - 60.0) / 30.0, 0.0, 1.0) * (0.4 + 0.6 * (k < d))
    kdj_high = np.where(_recent_cross(d, k, 3) & (k > 60.0), np.maximum(kdj_high, 0.85), kdj_high)
    boll_upper = np.clip(z_band, 0.0, 1.0)
    down_score = np.clip(-pct / 0.03, 0.0, 1.0)
    vol_dist = np.where(np.isfinite(ma20) & (c < ma20), vr_score * down_score, 0.0)
    vol_dist = np.where(np.isfinite(vol_ratio) & np.isfinite(pct) & np.isfinite(ma20), vol_dist, np.nan)
    below5 = c < ma5
    idx = np.where(~below5, np.arange(n), -1)
    last_above = np.maximum.accumulate(idx)
    days_below = np.where(below5, np.arange(n) - last_above, 0).astype(float)
    ma5_pressure = np.where(np.isfinite(ma5), np.clip(days_below / 5.0, 0.0, 1.0), np.nan)
    run_max20 = _roll_max(c, 20)
    with np.errstate(divide="ignore", invalid="ignore"):
        dd20 = 1.0 - c / np.where(run_max20 > 0, run_max20, np.nan)
    drawdown_20 = np.clip(dd20 / 0.12, 0.0, 1.0)

    sell_ind = {
        "trend_break": trend_break,
        "macd_dead": macd_dead,
        "rsi_overbought": rsi_over,
        "kdj_high_dead": kdj_high,
        "boll_upper": boll_upper,
        "vol_distribution": vol_dist,
        "ma5_pressure": ma5_pressure,
        "drawdown_20": drawdown_20,
    }

    # 预热期内全部置 NaN
    def _mask_warmup(a: np.ndarray) -> np.ndarray:
        out = np.asarray(a, dtype=np.float64).copy()
        if n > 0:
            out[: min(WARMUP, n)] = np.nan
        return out

    buy_ind = {kk: _mask_warmup(vv) for kk, vv in buy_ind.items()}
    sell_ind = {kk: _mask_warmup(vv) for kk, vv in sell_ind.items()}

    bs, _ = _weighted(buy_ind, cfg.buy_weights, cfg.min_coverage)
    ss, _ = _weighted(sell_ind, cfg.sell_weights, cfg.min_coverage)
    net = bs - ss
    lab = _label_codes(net, cfg.thresholds)
    return {
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "ma60": ma60,
        "bs": bs,
        "ss": ss,
        "net": net,
        "label": lab,
        "buy_ind": buy_ind,
        "sell_ind": sell_ind,
    }


# ---------------------------------------------------------------- 统计累积
def _new_acc() -> dict:
    return {"n": 0, "wins": 0, "sum_ex": 0.0, "abs_wins": 0, "sum_abs": 0.0, "cost_wins": 0}


def _acc_add(acc: dict, ex: np.ndarray, ar: np.ndarray, cost: float, side: int) -> None:
    n = int(ex.size)
    if n == 0:
        return
    acc["n"] += n
    acc["sum_ex"] += float(np.sum(ex))
    acc["sum_abs"] += float(np.sum(ar))
    acc["abs_wins"] += int(np.sum(ar > 0))
    if side > 0:
        acc["wins"] += int(np.sum(ex > 0))
        acc["cost_wins"] += int(np.sum(ex > cost))
    else:
        acc["wins"] += int(np.sum(ex < 0))
        acc["cost_wins"] += int(np.sum(-ex > cost))


def _stat_from_acc(acc: dict, side: int) -> dict:
    """把累积计数转为统计字典；命中率按方向：看多=超额>0，看空=超额<0。"""
    n = int(acc.get("n", 0))
    if n <= 0:
        return {"n": 0}
    hits = int(acc["wins"])
    hit = hits / n
    lo, hi = _wilson(hits, n)
    return {
        "n": n,
        "hit_rate": round(hit, 4),
        "ci_low": round(lo, 4),
        "ci_high": round(hi, 4),
        "abs_win_rate": round(acc["abs_wins"] / n, 4),
        "mean_excess": round(acc["sum_ex"] / n * 100.0, 3),
        "mean_abs_return": round(acc["sum_abs"] / n * 100.0, 3),
        "cost_adj_hit_rate": round(acc["cost_wins"] / n, 4),
    }


def _wilson(successes: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Wilson 置信区间（与 quantlab.backtest.wilson_interval 同公式，避免重依赖）。"""
    if n <= 0:
        return (float("nan"), float("nan"))
    p = successes / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def _periods() -> tuple[str, ...]:
    return ("full", "in_sample", "out_of_sample")


def _r(v, digits: int = 3):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _forward_returns(rows_close, rows_ti, close_ffill, bench, T, horizons):
    """计算每根 K 线在 h 日后相对沪深300 的超额与绝对收益（缺失为 NaN）。"""
    n = len(rows_ti)
    out = {}
    entry = np.asarray(rows_close, dtype=np.float64)
    ti = np.asarray(rows_ti, dtype=np.int64)
    for h in horizons:
        target = ti + h
        ok = (target < T)
        ex = np.full(n, np.nan, dtype=np.float64)
        ar = np.full(n, np.nan, dtype=np.float64)
        if ok.any():
            tgt = target[ok]
            exit_ = close_ffill[tgt]
            base = entry[ok]
            with np.errstate(divide="ignore", invalid="ignore"):
                r = exit_ / base - 1.0
                br = bench[tgt] / bench[ti[ok]] - 1.0
            good = np.isfinite(r) & np.isfinite(br) & (base > 0)
            idx = np.where(ok)[0][good]
            ar[idx] = r[good]
            ex[idx] = r[good] - br[good]
        out[h] = (ex, ar)
    return out


def _accumulate_events(acc_full, acc_in, acc_oos, mask, ti, ex, ar, cost, side, split_pos):
    if not mask.any():
        return
    base = mask & np.isfinite(ex) & np.isfinite(ar)
    if not base.any():
        return
    _acc_add(acc_full, ex[base], ar[base], cost, side)
    m_in = base & (ti < split_pos)
    if m_in.any():
        _acc_add(acc_in, ex[m_in], ar[m_in], cost, side)
    m_oos = base & (ti >= split_pos)
    if m_oos.any():
        _acc_add(acc_oos, ex[m_oos], ar[m_oos], cost, side)


# ---------------------------------------------------------------- 全市场扫描
def run_signal_scan(
    conn: sqlite3.Connection,
    cfg: SignalConfig | None = None,
    *,
    progress: Progress = _noop,
) -> dict:
    cfg = cfg or load_signal_config()
    started = time.time()
    trade_date = store.get_meta(conn, "scoring_trade_date") or store.max_bar_date(conn)
    if not trade_date:
        raise RuntimeError("数据库为空：请先执行 refresh")

    calendar = [r["trade_date"] for r in conn.execute("SELECT DISTINCT trade_date FROM daily_bars ORDER BY trade_date")]
    if len(calendar) < WARMUP + 30:
        raise RuntimeError(f"交易日数量不足（{len(calendar)}），无法计算买卖点历史胜率")
    T = len(calendar)
    date_pos = {d: i for i, d in enumerate(calendar)}
    split_pos = int(np.searchsorted(np.array(calendar, dtype=object), cfg.split_date, side="right"))

    bench_df = store.load_benchmark(conn, BENCHMARK_SYMBOL)
    if bench_df.empty:
        raise RuntimeError("缺少沪深300基准数据，请先运行：python -m quantlab benchmark")
    bm = bench_df.set_index("trade_date")["close"].reindex(calendar).astype(float).ffill()
    if bm.isna().any():
        first_missing = bm[bm.isna()].index[0]
        raise RuntimeError(f"沪深300基准数据在 {first_missing} 之前缺失，请先重拉 benchmark")
    bench = bm.to_numpy(dtype=np.float64)

    sec_rows = conn.execute(
        "SELECT s.code, s.name, s.board, s.sec_type, s.etf_category, s.latest_close, s.pct_chg, "
        "s.amount, s.turnover, sc.composite, sc.rank, sc.eligible "
        "FROM securities s LEFT JOIN scores sc ON sc.code = s.code AND sc.trade_date = ? "
        "WHERE s.in_pool = 1 AND s.board IN ('main','chinext','etf') ORDER BY s.code",
        (trade_date,),
    ).fetchall()
    if not sec_rows:
        raise RuntimeError("证券池为空，无法计算买卖点")
    sec_by_code = {r["code"]: r for r in sec_rows}

    tier_acc = {
        tier: {str(h): {p: _new_acc() for p in _periods()} for h in cfg.horizons}
        for tier in ("strong_buy", "buy", "sell", "strong_sell")
    }
    ind_acc = {
        (side, item["key"]): {str(h): {p: _new_acc() for p in _periods()} for h in cfg.horizons}
        for side, items in ((1, BUY_INDICATORS), (-1, SELL_INDICATORS))
        for item in items
    }
    latest: dict[str, dict] = {}
    scanned = 0
    bars_scanned = 0
    progress(
        f"[买卖点] 全市场扫描 {len(sec_rows)} 只标的（{len(calendar)} 个交易日，预热 {WARMUP} 根）..."
    )

    for si, sec in enumerate(sec_rows):
        code = sec["code"]
        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, volume FROM daily_bars WHERE code=? ORDER BY trade_date",
            (code,),
        ).fetchall()
        n = len(rows)
        if n < WARMUP + 10:
            continue
        ti = np.fromiter((date_pos[r[0]] for r in rows), dtype=np.int64, count=n)
        o = np.fromiter((r[1] for r in rows), dtype=np.float64, count=n)
        h = np.fromiter((r[2] for r in rows), dtype=np.float64, count=n)
        l = np.fromiter((r[3] for r in rows), dtype=np.float64, count=n)
        c = np.fromiter((r[4] for r in rows), dtype=np.float64, count=n)
        v = np.fromiter((r[5] for r in rows), dtype=np.float64, count=n)
        sig = compute_stock_signals(o, h, l, c, v, cfg)
        labels = sig["label"]
        bs = sig["bs"]
        ss = sig["ss"]
        net = sig["net"]
        is_etf = sec["sec_type"] == "etf"
        cost = cfg.round_trip_cost - (STAMP_DUTY if is_etf else 0.0)
        scanned += 1
        bars_scanned += n

        # 前向收益（含停牌用最后收盘价前向填充，与组合回测一致）
        cf = np.full(T, np.nan, dtype=np.float64)
        cf[ti] = c
        last_idx = np.maximum.accumulate(np.where(np.isfinite(cf), np.arange(T), 0))
        cf = cf[last_idx]
        fwd = _forward_returns(c, ti, cf, bench, T, cfg.horizons)

        prev = np.concatenate(([0], labels[:-1]))
        buy_on = (labels >= 1) & (prev <= 0)
        sell_on = (labels <= -1) & (prev >= 0)
        if n > WARMUP + 1:
            buy_on[: WARMUP + 1] = False
            sell_on[: WARMUP + 1] = False
        tier_masks = {
            "strong_buy": (buy_on & (labels == 2), 1),
            "buy": (buy_on & (labels == 1), 1),
            "sell": (sell_on & (labels == -1), -1),
            "strong_sell": (sell_on & (labels == -2), -1),
        }
        trigger_masks = {}
        for side, items, ind_dict in ((1, BUY_INDICATORS, sig["buy_ind"]), (-1, SELL_INDICATORS, sig["sell_ind"])):
            for item in items:
                key = item["key"]
                arr = ind_dict[key]
                trig = np.isfinite(arr) & (arr >= cfg.trigger_score)
                onset = trig & ~np.concatenate(([False], trig[:-1]))
                if n > WARMUP:
                    onset[:WARMUP] = False
                trigger_masks[(side, key)] = onset

        for h in cfg.horizons:
            ex, ar = fwd[h]
            hk = str(h)
            for tier, (mask, side) in tier_masks.items():
                a = tier_acc[tier][hk]
                _accumulate_events(a["full"], a["in_sample"], a["out_of_sample"], mask, ti, ex, ar, cost, side, split_pos)
            for (side, key), mask in trigger_masks.items():
                a = ind_acc[(side, key)][hk]
                _accumulate_events(a["full"], a["in_sample"], a["out_of_sample"], mask, ti, ex, ar, cost, side, split_pos)

        last_date = rows[-1][0]
        if last_date == trade_date and np.isfinite(bs[-1]) and np.isfinite(ss[-1]):
            pool = sec["board"]
            latest[code] = {
                "c": code,
                "n": sec["name"],
                "p": pool,
                "b": pool,
                "ec": sec["etf_category"],
                "cl": _r(c[-1], 3),
                "pc": _r(sec["pct_chg"], 2),
                "am": _r((sec["amount"] or 0) / 1e8, 2) if sec["amount"] is not None else None,
                "to": _r((sec["turnover"] or 0) * 100.0, 2) if sec["turnover"] is not None else None,
                "sc": _r(sec["composite"], 2),
                "rk": int(sec["rank"]) if sec["rank"] is not None else None,
                "el": int(sec["eligible"]) if sec["eligible"] is not None else 0,
                "bs": _r(bs[-1], 1),
                "ss": _r(ss[-1], 1),
                "net": _r(net[-1], 1),
                "lab": int(labels[-1]),
            }

        if (si + 1) % 800 == 0:
            progress(f"        已扫描 {si + 1}/{len(sec_rows)} 只（{time.time() - started:.0f}s）")

    progress(f"[买卖点] 全市场扫描完成：{scanned} 只 / {bars_scanned} 根 K 线，最新交易日有信号 {len(latest)} 只，耗时 {time.time() - started:.1f}s")

    # ---- 观察池（K 线导出范围）
    wl_cfg = cfg.watchlist
    selected: list[str] = []
    for pool, n_take in (("main", wl_cfg.get("main", 50)), ("chinext", wl_cfg.get("chinext", 15)), ("etf", wl_cfg.get("etf", 10))):
        cand = [
            r for r in sec_rows
            if r["board"] == pool and r["eligible"] == 1 and r["rank"] is not None
        ]
        cand.sort(key=lambda r: int(r["rank"]))
        for r in cand[: max(0, int(n_take))]:
            if r["code"] not in selected:
                selected.append(r["code"])
    chosen = set(selected)
    buy_signals = [x for x in latest.values() if x["lab"] in (1, 2) and x["c"] not in chosen]
    buy_signals.sort(key=lambda x: (-x["lab"], -(x["net"] or 0)))
    for x in buy_signals[: max(0, int(wl_cfg.get("signal_extra", 25)))]:
        selected.append(x["c"])
        chosen.add(x["c"])
    sell_signals = [x for x in latest.values() if x["lab"] in (-1, -2) and x["c"] not in chosen]
    sell_signals.sort(key=lambda x: (x["lab"], x["net"] or 0))
    for x in sell_signals[: max(0, int(wl_cfg.get("signal_extra_sell", 10)))]:
        selected.append(x["c"])
        chosen.add(x["c"])

    # ---- 观察池第二遍：导出 K 线、当前指标拆解、本股历史信号胜率
    kline_bars = max(30, int(wl_cfg.get("kline_bars", 140)))
    widx0 = max(0, T - kline_bars)
    kline_dates = calendar[widx0:]
    detail_stocks: dict[str, dict] = {}
    progress(f"[买卖点] 导出观察池 {len(selected)} 只的 K 线与个股历史胜率 ...")

    for code in selected:
        sec = sec_by_code.get(code)
        if sec is None:
            continue
        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, volume FROM daily_bars WHERE code=? ORDER BY trade_date",
            (code,),
        ).fetchall()
        n = len(rows)
        if n < WARMUP + 10:
            continue
        ti = np.fromiter((date_pos[r[0]] for r in rows), dtype=np.int64, count=n)
        o = np.fromiter((r[1] for r in rows), dtype=np.float64, count=n)
        h = np.fromiter((r[2] for r in rows), dtype=np.float64, count=n)
        l = np.fromiter((r[3] for r in rows), dtype=np.float64, count=n)
        c = np.fromiter((r[4] for r in rows), dtype=np.float64, count=n)
        v = np.fromiter((r[5] for r in rows), dtype=np.float64, count=n)
        sig = compute_stock_signals(o, h, l, c, v, cfg)
        labels = sig["label"]
        bs = sig["bs"]
        ss = sig["ss"]
        net = sig["net"]
        is_etf = sec["sec_type"] == "etf"
        cost = cfg.round_trip_cost - (STAMP_DUTY if is_etf else 0.0)

        cf = np.full(T, np.nan, dtype=np.float64)
        cf[ti] = c
        last_idx = np.maximum.accumulate(np.where(np.isfinite(cf), np.arange(T), 0))
        cf = cf[last_idx]
        fwd = _forward_returns(c, ti, cf, bench, T, cfg.horizons)

        prev = np.concatenate(([0], labels[:-1]))
        buy_on = (labels >= 1) & (prev <= 0)
        sell_on = (labels <= -1) & (prev >= 0)
        if n > WARMUP + 1:
            buy_on[: WARMUP + 1] = False
            sell_on[: WARMUP + 1] = False
        own = {"buy": {}, "sell": {}}
        for hh in cfg.horizons:
            ex, ar = fwd[hh]
            ok = np.isfinite(ex) & np.isfinite(ar)
            mb = buy_on & ok
            ms = sell_on & ok
            ab, as_ = _new_acc(), _new_acc()
            _acc_add(ab, ex[mb], ar[mb], cost, 1)
            _acc_add(as_, ex[ms], ar[ms], cost, -1)
            own["buy"][str(hh)] = _stat_from_acc(ab, 1)
            own["sell"][str(hh)] = _stat_from_acc(as_, -1)

        onset_any = buy_on | sell_on
        ev_idx = np.where(onset_any)[0]
        recent = []
        for i in ev_idx[-10:][::-1]:
            item = {
                "d": rows[int(i)][0],
                "lab": int(labels[i]),
                "bs": _r(bs[i], 1),
                "ss": _r(ss[i], 1),
                "cl": _r(c[i], 3),
                "fwd": {},
            }
            for hh in cfg.horizons:
                ex, _ = fwd[hh]
                item["fwd"][str(hh)] = _r(ex[int(i)] * 100.0, 2) if np.isfinite(ex[int(i)]) else None
            recent.append(item)

        bars = []
        wmask = ti >= widx0
        for i in np.where(wmask)[0]:
            bars.append(
                [
                    int(ti[i] - widx0),
                    _r(o[i], 3),
                    _r(h[i], 3),
                    _r(l[i], 3),
                    _r(c[i], 3),
                    _r(v[i] / 1e4, 1),  # 成交量：万股
                    _r(sig["ma5"][i], 3),
                    _r(sig["ma10"][i], 3),
                    _r(sig["ma20"][i], 3),
                    _r(sig["ma60"][i], 3),
                    _r(bs[i], 1),
                    _r(ss[i], 1),
                ]
            )

        last_i = n - 1
        snap = latest.get(code)
        if snap is None:
            pool = sec["board"]
            snap = {
                "c": code,
                "n": sec["name"],
                "p": pool,
                "b": pool,
                "ec": sec["etf_category"],
                "cl": _r(c[last_i], 3),
                "pc": _r(sec["pct_chg"], 2),
                "am": _r((sec["amount"] or 0) / 1e8, 2) if sec["amount"] is not None else None,
                "to": _r((sec["turnover"] or 0) * 100.0, 2) if sec["turnover"] is not None else None,
                "sc": _r(sec["composite"], 2),
                "rk": int(sec["rank"]) if sec["rank"] is not None else None,
                "el": int(sec["eligible"]) if sec["eligible"] is not None else 0,
                "bs": _r(bs[last_i], 1),
                "ss": _r(ss[last_i], 1),
                "net": _r(net[last_i], 1),
                "lab": int(labels[last_i]),
            }
        detail = dict(snap)
        detail.update(
            {
                "ind": {
                    "buy": {k: _r(sig["buy_ind"][k][last_i], 3) for k in BUY_KEYS},
                    "sell": {k: _r(sig["sell_ind"][k][last_i], 3) for k in SELL_KEYS},
                },
                "own": own,
                "recent": recent,
                "bars": bars,
            }
        )
        detail_stocks[code] = detail

    ordered = [code for code in selected if code in detail_stocks]
    watchlist_payload = [detail_stocks[code] for code in ordered]

    # ---- 汇总输出
    tiers_out = {}
    for tier, side in (("strong_buy", 1), ("buy", 1), ("sell", -1), ("strong_sell", -1)):
        entry = {"side": "buy" if side > 0 else "sell", "label": LABELS[2 if tier == "strong_buy" else 1 if tier == "buy" else -1 if tier == "sell" else -2]}
        for period in _periods():
            entry[period] = {str(h): _stat_from_acc(tier_acc[tier][str(h)][period], side) for h in cfg.horizons}
        tiers_out[tier] = entry

    ind_out = []
    for side, items, weights in ((1, BUY_INDICATORS, cfg.buy_weights), (-1, SELL_INDICATORS, cfg.sell_weights)):
        for item in items:
            key = item["key"]
            row = {
                "key": key,
                "label": item["label"],
                "side": "buy" if side > 0 else "sell",
                "formula": item["formula"],
                "description": item["description"],
                "weight": float(weights.get(key, 0.0)),
            }
            for period in _periods():
                row[period] = {str(h): _stat_from_acc(ind_acc[(side, key)][str(h)][period], side) for h in cfg.horizons}
            ind_out.append(row)

    counts = Counter(int(x["lab"]) for x in latest.values())
    label_counts = {LABELS[k]: int(counts.get(k, 0)) for k in (2, 1, 0, -1, -2)}
    elapsed = round(time.time() - started, 1)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    report = {
        "available": True,
        "version": cfg.version,
        "trade_date": trade_date,
        "generated_at": generated_at,
        "elapsed_sec": elapsed,
        "config": cfg.public(),
        "universe": {
            "scanned_stocks": scanned,
            "bars_used": bars_scanned,
            "latest_stocks": len(latest),
            "split_date": cfg.split_date,
            "in_sample_end": cfg.split_date,
            "out_of_sample_start": calendar[split_pos] if split_pos < T else None,
            "benchmark": BENCHMARK_NAME,
            "warmup_bars": WARMUP,
            "label_counts": label_counts,
        },
        "indicators": [
            {**x, "side": "buy", "weight": float(cfg.buy_weights.get(x["key"], 0.0))} for x in BUY_INDICATORS
        ]
        + [{**x, "side": "sell", "weight": float(cfg.sell_weights.get(x["key"], 0.0))} for x in SELL_INDICATORS],
        "global": {
            "tiers": tiers_out,
            "indicators": ind_out,
        },
        "dates": kline_dates,
        "watchlist": ordered,
        "stocks": {code: detail_stocks[code] for code in ordered},
        "notes": [
            "买卖点为规则打分：买入侧 8 指标、卖出侧 8 指标各自加权均值（0~100），net=买入分-卖出分；阈值 强买≥20 / 买≥10 / 卖≤-10 / 强卖≤-20，可在 config/signal_weights.json 调整。",
            "信号仅用当日及之前日线数据；上市后前 65 根 K 线为预热期不出信号；全部指标为日线口径，5m 做T 后置。",
            "历史胜率口径与组合回测一致：信号当日收盘 → 其后第 5/10/20 个交易日收盘，个股等权收益减同期沪深300；看多命中=超额>0，看空命中=超额<0；给 Wilson 95% 区间。",
            "事件口径：进入买/卖区域的首日计 1 次（不按每天重复计）；单指标按首次达到 trigger_score≥0.6 计 1 次；按日期切分前段(≤2022-12-30)/后段(≥2023-01-03)。",
            "成本调整命中率：从超额中扣除一次往返成本 0.35%（ETF 免印花税 0.30%：佣金万2.5最低5元按1万元委托近似、印花税0.05%、过户费0.001%/边、滑点0.1%/边）。",
            "K 线仅导出观察池（各池头部 + 近期多空信号股）；观察池基于最新交易日综合分与买卖点机械选取，不代表推荐。",
            "历史胜率未处理涨跌停/停牌无法成交、盘中滑点差异与信号时间聚集；仅作历史统计，不构成投资建议，不承诺收益。",
        ],
    }
    return report


def signal_summary(report: dict) -> dict:
    """紧凑摘要（用于 meta 与 CLI 状态展示，不含 K 线与大表）。"""
    tiers = report.get("global", {}).get("tiers", {})
    def _hit(tier, period="full", h="5"):
        s = (tiers.get(tier, {}).get(period, {}) or {}).get(h, {})
        return s.get("hit_rate") if s else None
    return {
        "trade_date": report.get("trade_date"),
        "generated_at": report.get("generated_at"),
        "version": report.get("version"),
        "scanned_stocks": report.get("universe", {}).get("scanned_stocks"),
        "watchlist_count": len(report.get("watchlist") or []),
        "label_counts": report.get("universe", {}).get("label_counts"),
        "strong_buy_5d_hit": _hit("strong_buy", "full", "5"),
        "buy_5d_hit": _hit("buy", "full", "5"),
        "strong_buy_oos_5d_hit": _hit("strong_buy", "out_of_sample", "5"),
        "buy_oos_5d_hit": _hit("buy", "out_of_sample", "5"),
        "sell_5d_hit": _hit("sell", "full", "5"),
        "elapsed_sec": report.get("elapsed_sec"),
    }


def run_signals(conn: sqlite3.Connection, cfg: SignalConfig | None = None, *, progress: Progress = _noop) -> dict:
    """执行全市场买卖点扫描并把报告写入 meta（signal_report / signal_summary）。"""
    report = run_signal_scan(conn, cfg, progress=progress)
    store.set_meta(conn, "signal_report", report)
    summary = signal_summary(report)
    store.set_meta(conn, "signal_summary", summary)
    conn.commit()
    progress(
        f"[买卖点] 完成：扫描 {summary['scanned_stocks']} 只，观察池 {summary['watchlist_count']} 只，"
        f"最新信号分布 {summary['label_counts']}，耗时 {summary['elapsed_sec']}s"
    )
    return report
