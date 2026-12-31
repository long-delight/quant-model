# 外部数据资源与自动抓取管道（v0.18）

> 目标：为「资金流 / 财务 / 龙虎榜 / 融资 / 涨停历史 / 概念板块历史」六类因子补齐数据来源。
> **v0.18 起主路径为自动抓取**（`python -m quantlab autodata`，规则见 `config/data_rules.json`），
> 手动 CSV 导入降级为备选（写入同一张表、同一套因子映射）。所有渠道均为免费公开数据，个人研究用途。

## 0. 自动抓取规则（config/data_rules.json）

| 数据集 | 标识 | 自动源 | 范围/频率 | PIT 处理 | 关联因子 |
|---|---|---|---|---|---|
| 个股资金流 | `moneyflow` | 新浪 `MoneyFlow.ssl_qsfx_lscjfb`（按个股，num≤100） | 打分池前 1000 只 · 每 20h 增量 | 当日收盘后可用 | `fund_flow` |
| 龙虎榜明细 | `lhb` | 东财 datacenter `RPT_DAILYBILLBOARD_DETAILSNEW` | 全市场 · 回填 250 天 · 每 20h 增量 | 当晚披露 | `lhb_count`、`lhb_net_buy` |
| 融资融券 | `margin` | 东财 datacenter `RPTA_WEB_RZRQ_GGMX` | 全市场 · 回填 130 天 · 每 20h 增量 | **入库日 = 数据日+1**（T+1 披露） | `margin_mood` |
| 财务指标 | `finance` | 东财 datacenter `RPT_LICO_FN_CPD` | 全市场 8 个报告期 · 每 120h | 公告日+1 自然日（`load_finance_asof`） | `growth`、`quality` |
| 概念板块历史 | `concept_history` | 离线回填（daily_bars+board_members 等权自算）+ concept_daily 快照镜像 | 354 板块 × 420 天 | 历史成分映射近似 | `concept_heat` |

**策略**：各数据集独立抓取、任一失败保留旧数据（keep_old）；依赖因子按有效覆盖自动降级。
东财 push2/datacenter 在 GitHub Actions 海外 runner 可能 502——龙虎榜/融资/财务届时自动降级，
新浪资金流与离线概念回填不依赖东财。字段映射、限速、重试等参数都在 `config/data_rules.json`。

手动 CSV 备选与字段要求见文末第 7 节；以下为各数据集的口径说明。

## 1. 个股资金流（moneyflow）

**字段**（单位自定，同一数据集内必须一致；推荐万元）：
- `main_net` 主力净流入（必需）——主力 = 超大单 + 大单
- `super_net` 超大单净流入 / `big_net` 大单净流入（可选）
- `main_pct` 主力净占比%（可选，与净额二选一也能用）
- `amount` 成交额（可选；提供时因子用「累计净流入/累计成交额」占比口径，更抗单位与规模差异）

**获取渠道**：
- akshare：`stock_individual_fund_flow(stock="600000", market="sh")`，单次仅返回**近约 100 个交易日**，
  必须每日收盘后（≥16:10）增量保存；东财接口晚间偶发限流，失败次日重试。
- 东方财富网页 `data.eastmoney.com/zjlx/{code}.html` 右上角导出；同花顺 i问财按天导出。

**导入要求**：主键（代码，日期）；同日多行会去重保留一行。

## 2. 龙虎榜（lhb）

**字段**：`net_buy` 净买额（可选）、`buy` 买入额、`sell` 卖出额、`reason` 上榜原因（文本）。
只需要「是否上榜」时至少给一列（净买额或原因）。

**获取渠道**：
- akshare：`stock_lhb_detail_em(start_date, end_date)`（注意：不带日期会返回全量历史，务必带日期段）
- 上交所「交易公开信息查询」（自 2017-01-01 起）、深交所「竞价交易公开信息」（每日 16:30–17:30 发布）

**口径提示**：净买额为交易所披露的前五席位口径，非全市场资金；同一股票同日多个上榜原因
（如同时触发涨幅偏离与换手率）会产生多行，导入按（数据集，代码，日期）去重。
因子口径：`lhb_count` = 近 120 日上榜次数（方向为负：频繁上榜→高波动博弈）；
`lhb_net_buy` = 近 20 日累计净买额。

## 3. 融资融券（margin）

**字段**：`margin_balance` 融资余额（推荐必需）、`margin_buy` 融资买入额、`margin_repay` 融资偿还额（深市无此列）、`short_balance` 融券余额。

**获取渠道**：
- akshare：`stock_margin_detail_sse(date)` / `stock_margin_detail_szse(date)`（按交易日循环，不支持一次全窗口）
- 上交所「融资融券明细数据」页（可下载）、深交所 ShowReport xlsx

**披露时点**：T 日数据 **T+1 开市前**公布（会员 22:00 前报送）；日期记为 T。
因子口径：`margin_mood` = 融资余额 5 日变化率取负（杠杆快速加仓→后续回调风险）。
质量校验可用恒等式：本日融资余额 = 前日余额 + 本日融资买入 − 本日融资偿还额（深市偿还额需推算）。

## 4. 财务指标（finance，季度）

**字段**：
- `ann_date` **公告日期（必需）**——PIT 对齐的依据：公告日 + 1 个自然日起才可用于当日打分/回测；
  缺失时退化为「报告期 + 45 天」保守估计
- `report_date` 报告期（2026-09-30 等季度末）
- `roe` 净资产收益率%、`profit_yoy` 净利润同比%、`revenue_yoy` 营收同比%、`eps` 每股收益、
  `gross_margin` 毛利率%、`debt_ratio` 资产负债率%（比率统一为百分数）

**获取渠道**：
- akshare：`stock_yjbb_em(date="20260331")`（东财业绩报表，按报告期批量；用「最新公告日期」列作 ann_date）
- akshare：`stock_financial_analysis_indicator(symbol)`（新浪 60+ 指标，季度）
- 东方财富/同花顺 F10 导出

**口径提示**：东财「净利润」含少数股东损益；如需归母口径改用利润表接口，不要混源混用。
因子口径：`growth` = 最近一期已披露净利润同比；`quality` = 最近一期 ROE。

## 5. 涨停历史 / 下行波动（无需导入）

- `limit_up_cnt`：近 60 日以涨停价收盘的次数。判定：`close/prev_close - 1 ≥ 板块阈值 - 0.3pp`
  （主板/ETF 10%、创业板 20%）。用前复权价近似，除权日可能误判，与回测执行层的近似口径一致。
- `limit_streak`：当前连续涨停天数（上限 10）。
- `low_downside_vol`：近 60 日仅统计下跌日的半标准差取负——直接对准「降低最大回撤」目标。

IC 证据（股票池周度锚点、截面 Spearman、已按打分方向调整，5 日主检验）：
- `limit_up_cnt` 5日 IC +0.051（t=11.8）、10日 +0.062（t=14.9）：**低涨停频次**显著更优（方向 -1 有效）
- `low_downside_vol` 5日 IC +0.038（t=4.0）、20日 +0.066（t≈7）：方向 +1 有效
- `limit_streak` 5日 IC +0.015（t=8.1）弱有效（方向 -1）

## 6. 概念板块历史（concept_history，板块级）

**导入格式**：代码列填**板块名称**（与网站板块表一致），日期列 + 数值字段。
- `pct_5d` 板块5日涨幅%（推荐）、`pct_1d`、`rank_5d`、`net_flow_5d`、`turnover`

**获取渠道**：
- 自动积累：每日 `python -m quantlab concepts`（腾讯概念板块快照，**无历史回填**，从启用日起逐日积累）
- akshare：`stock_board_concept_hist_em`（东财概念历史，本地可用；东财接口在 CI 海外 runner 被限流，勿在 CI 用）

**因子口径**：`concept_heat` = 个股所属概念板块（board_members 映射）5 日涨幅均值。
历史不足 5 日时因子缺省。

## 7. 导入操作

```bash
# 校验（不入库）
python -m quantlab import-csv --dataset moneyflow --file data/imports/moneyflow.csv --dry-run
# 导入
python -m quantlab import-csv --dataset moneyflow --file data/imports/moneyflow.csv
# 覆盖内置列名别名（akshare 中文列名通常无需手动映射）
python -m quantlab import-csv --dataset finance --file fin.csv --map "净利润同比%=净利润同比增长"
# 查看覆盖状态
python -m quantlab import-status
```

网页端（08 数据导入 & 因子映射）提供：数据集说明与覆盖状态、CSV 模板下载、
上传校验（代码/日期/必需列）、列映射预览、规范化 CSV 下载与导入命令复制（浏览器本地完成，不上传）。

**通用要求**：日期 `YYYY-MM-DD` 或 `YYYYMMDD`；代码 6 位或带 sh/sz/bj 前后缀；
同一数据集内单位一致；入库为 UPSERT（同主键覆盖旧值），可重复导入修正数据。
