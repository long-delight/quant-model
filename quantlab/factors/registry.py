"""因子注册表与计算入口。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import pandas as pd

FactorFunc = Callable[[pd.DataFrame], float | None]


@dataclass(frozen=True)
class FactorDef:
    key: str
    label: str
    category: str
    direction: int            # +1: raw 越高越好；-1: raw 越低越好
    source: str               # 模板因子 / 图4因子 / 本地扩展
    description: str          # 通俗含义
    formula: str              # 首版实现口径（暂定口径需标注）
    provisional: bool = True
    min_bars: int = 65
    func: FactorFunc | None = None

    def meta(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "category": self.category,
            "direction": self.direction,
            "source": self.source,
            "description": self.description,
            "formula": self.formula,
            "provisional": self.provisional,
            "min_bars": self.min_bars,
        }


REGISTRY: dict[str, FactorDef] = {}


def register_factor(
    *,
    key: str,
    label: str,
    category: str,
    direction: int,
    source: str,
    description: str,
    formula: str,
    provisional: bool = True,
    min_bars: int = 65,
) -> Callable[[FactorFunc], FactorFunc]:
    def deco(fn: FactorFunc) -> FactorFunc:
        if key in REGISTRY:
            raise ValueError(f"重复注册因子: {key}")
        REGISTRY[key] = FactorDef(
            key=key,
            label=label,
            category=category,
            direction=direction,
            source=source,
            description=description,
            formula=formula,
            provisional=provisional,
            min_bars=min_bars,
            func=fn,
        )
        return fn

    return deco


def get_factors(version: str = "v1") -> list[FactorDef]:
    """返回因子定义列表；version="v2" 时返回去饱和连续化的修订版（不覆盖 v1）。"""
    if str(version).lower() in ("v2", "2"):
        from .library_v2 import V2_FACTORS

        return list(V2_FACTORS)
    return list(REGISTRY.values())


def factor_metadata(version: str = "v1") -> list[dict]:
    return [f.meta() for f in get_factors(version)]


def compute_factors(df: pd.DataFrame) -> dict[str, float | None]:
    """对单只标的的日线 DataFrame（按日期升序）计算全部已注册因子的最新原始值。"""
    out: dict[str, float | None] = {}
    if df is None or df.empty:
        return {k: None for k in REGISTRY}
    for key, fdef in REGISTRY.items():
        if len(df) < fdef.min_bars or fdef.func is None:
            out[key] = None
            continue
        try:
            val = fdef.func(df)
        except Exception:  # noqa: BLE001 - 单因子异常不应拖垮整只标的
            val = None
        if val is None:
            out[key] = None
            continue
        try:
            v = float(val)
        except (TypeError, ValueError):
            out[key] = None
            continue
        out[key] = v if pd.notna(v) and abs(v) != float("inf") else None
    return out
