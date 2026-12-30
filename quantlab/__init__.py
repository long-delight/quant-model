"""个人 A 股量化工作台（首版）。

模块划分：
- quantlab.data    数据源适配、SQLite 存储、标的池过滤
- quantlab.factors 因子注册表与首批日线量价因子
- quantlab.scoring 截面标准化、多因子打分与排名
- quantlab.review  市场广度、涨停/连板梯队估算、每日复盘数据
- quantlab.backtest 历史因子面板、严谨滚动回测、历史胜率与过拟合检验
- quantlab.factor_review 因子复核：方向判定/后段验证、年度与市场状态、定义诊断
- quantlab.factor_v2_eval 因子定义 v2 消融验证（不覆盖 v1 基线）
- quantlab.concept_members 概念成分归属、历史轮动序列、板块梯队与老龙追踪（v0.8）
- quantlab.monitor 盘后监控快照：炸板/放量/观察池档位变化/可监控候选池（v0.9，Tab5 非 AI 版）
- quantlab.ai    AI 模型 API 统一调用入口（v0.10：配置/密钥安全、Provider、任务注册、错误分层）
- web/assets/ai-local.js 网页本地 AI 桥（v0.11：仅 localhost/file:// 可见的 AI 设置与盘后复盘摘要）
- web/assets/update.js  手动更新中心（v0.12：页头下方「手动更新」按钮触发 GitHub Actions，进度/预计剩余/结果摘要与七分区影响）
- quantlab.web_build 生成静态站点数据（bundle.js，可 file:// 直接打开）
"""

__version__ = "0.13.0"
