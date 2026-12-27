"""因子注册与因子元数据。

后续扩展因子的方式：在 quantlab/factors/library.py 中用 @register_factor 注册函数，
在 config/factor_weights.json 增加权重即可；打分与前端会自动读取新因子。
"""
from .registry import (  # noqa: F401
    FactorDef,
    REGISTRY,
    compute_factors,
    factor_metadata,
    get_factors,
    register_factor,
)
from . import library  # noqa: F401,E402  (导入即注册首批因子)
