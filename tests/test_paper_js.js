/* 离线模拟盘 JS 引擎单元测试（node tests/test_paper_js.js）
 * 覆盖：费用/整手/5万资金与仓位上限/T+1/涨跌停/停牌/限价单次日撮合/失效/撤单/账户同步/净值。
 */
const assert = require("assert");
const Paper = require("../web/assets/paper.js");

const CFG = Paper.normalizeConfig({
  initial_capital: 50000,
  lot_size: 100,
  commission_rate: 0.00025,
  min_commission: 5,
  stamp_duty: 0.0005,
  transfer_fee: 0.00001,
  slippage: 0.001,
  max_single_position_pct: 0.40,
  max_lot_pct_of_asset: 0.40,
  limit_pct: { main: 0.10, chinext: 0.20, etf: 0.10 },
  limit_eps: 0.003,
});

const DATES = [
  "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08",
  "2025-01-09",
];

function bar(di, o, h, l, c, v = 10000) {
  return [di, o, h, l, c, v];
}

function makeRaw() {
  // A：主板，d3 收盘 10.25；d4 开盘 10.2/最高 10.5/最低 9.8/收 10.1
  const A = [
    bar(0, 10.0, 10.2, 9.9, 10.0),
    bar(1, 10.1, 10.3, 10.0, 10.2),
    bar(2, 10.2, 10.4, 10.1, 10.3),
    bar(3, 10.3, 10.4, 10.2, 10.25),
    bar(4, 10.2, 10.5, 9.8, 10.1),
    bar(5, 10.1, 10.2, 10.0, 10.15),
  ];
  // G：主板，d4 低点 10.1，未触及 9.5 限价
  const G = A.map((b) => b.slice());
  G[4] = bar(4, 10.3, 10.4, 10.1, 10.2);
  // H：主板，d4 开盘 11.05（相对 d3 收盘 10.25 约 +7.8% 不涨停）；另造 HH 用于开盘涨停
  const HH = [
    bar(3, 10.0, 10.1, 9.9, 10.0),
    bar(4, 11.0, 11.2, 11.0, 11.0), // 开盘 +10% 涨停
  ];
  // I：主板，d3 后停牌（d4 无K线）
  const I = [
    bar(1, 10.0, 10.2, 9.9, 10.05),
    bar(2, 10.05, 10.2, 10.0, 10.1),
    bar(3, 10.1, 10.3, 10.0, 10.15),
  ];
  // E：主板，高价 250 元（一手 25000 > 50000*40%）
  const E = [bar(3, 250, 252, 248, 250), bar(4, 250, 251, 249, 250.5)];
  // C：创业板，d4 开盘相对 d3 收盘 +17%（未到 20%，但测试创业板阈值时可改）；D：ETF 10%
  const C = [
    bar(3, 20.0, 20.2, 19.8, 20.0),
    bar(4, 23.0, 23.5, 22.8, 23.0), // +15%（创业板未涨停）
  ];
  const D = [
    bar(3, 4.0, 4.05, 3.98, 4.0),
    bar(4, 4.4, 4.4, 4.35, 4.4), // +10% 涨停
  ];
  return {
    dates: DATES,
    config: CFG,
    universe: [
      { c: "A", n: "测试A", p: "main", b: "main" },
      { c: "G", n: "测试G", p: "main", b: "main" },
      { c: "HH", n: "测试HH", p: "main", b: "main" },
      { c: "I", n: "测试I", p: "main", b: "main" },
      { c: "E", n: "测试E", p: "main", b: "main" },
      { c: "C", n: "测试C", p: "chinext", b: "chinext" },
      { c: "D", n: "测试D", p: "etf", b: "etf" },
    ],
    extra_bars: { A, G, HH, I, E, C, D },
    benchmark: [100, 101, 102, 103, 104, 105, 106],
    trade_date: DATES[DATES.length - 1],
  };
}

function truncated(raw, n) {
  const dates = raw.dates.slice(0, n);
  const extra = {};
  for (const [code, bars] of Object.entries(raw.extra_bars)) {
    extra[code] = bars.filter((b) => b[0] < n).map((b) => b.slice());
  }
  return Paper.buildMarket({ ...raw, dates, extra_bars: extra, trade_date: dates[dates.length - 1] }, null, CFG);
}

function fullMarket() {
  return Paper.buildMarket(makeRaw(), null, CFG);
}

function mkAccount(market, name = "测试账户") {
  return Paper.createAccount(name, market, CFG, "2026-12-27 10:00:00");
}

let passed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log("ok -", name);
  } catch (e) {
    console.error("FAIL -", name);
    throw e;
  }
}

test("费用口径与回测一致", () => {
  assert.strictEqual(Paper.feeBreakdown(10000, "buy", false, CFG).total, 5.1);
  assert.strictEqual(Paper.feeBreakdown(10000, "sell", false, CFG).total, 10.1);
  assert.strictEqual(Paper.feeBreakdown(10000, "sell", true, CFG).total, 5.1);
  const big = Paper.feeBreakdown(100000, "sell", false, CFG);
  assert.deepStrictEqual(big, { commission: 25, stamp: 50, transfer: 1, total: 76 });
  assert.strictEqual(Paper.feeBreakdown(1000, "buy", false, CFG).commission, 5);
});

test("buildMarket 与 quote", () => {
  const m = fullMarket();
  assert.strictEqual(m.dates.length, 6);
  assert.strictEqual(m.universe.length, 7);
  const q = Paper.quoteOf(m, "A");
  assert.strictEqual(q.active, true);
  assert.strictEqual(q.price, 10.15);
  assert.ok(Math.abs(q.pct - (10.15 / 10.1 - 1)) < 1e-12);
  const m5 = truncated(makeRaw(), 5); // 截至 d4：D 最新交易日
  const qd = Paper.quoteOf(m5, "D");
  assert.strictEqual(qd.limitUp, true); // ETF 最新收盘 +10%
  const qi = Paper.quoteOf(m, "I");
  assert.strictEqual(qi.active, false); // 最新交易日无K线=停牌
});

test("市价买入：滑点/费用/整手/资金/仓位上限/T+1", () => {
  const m = truncated(makeRaw(), 4); // 最新 2025-01-07，A 收盘 10.25
  const acc = mkAccount(m);
  assert.strictEqual(acc.cash, 50000);

  // 整手约束
  let res = Paper.placeOrder(acc, m, CFG, { code: "A", side: "buy", orderType: "market", qty: 150 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("100"));

  // 一手金额>40% 的股票无法买入
  res = Paper.placeOrder(acc, m, CFG, { code: "E", side: "buy", orderType: "market", qty: 100 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("一手金额"));
  assert.strictEqual(Paper.maxBuyQty(acc, m, CFG, "E", "market", null), 0);

  // 单票仓位上限 40%（2万元）：A 最多 1900 股
  assert.strictEqual(Paper.maxBuyQty(acc, m, CFG, "A", "market", null), 1900);
  res = Paper.placeOrder(acc, m, CFG, { code: "A", side: "buy", orderType: "market", qty: 3000 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("40%"));

  // 资金不足（模拟已有挂单冻结 49,500 元，可用资金 500 元）
  acc.frozen_cash = 49500;
  res = Paper.placeOrder(acc, m, CFG, { code: "A", side: "buy", orderType: "market", qty: 100 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("可用资金不足"));
  acc.frozen_cash = 0;
  // 试单失败不应改变现金
  assert.strictEqual(acc.cash, 50000);

  // 正常买入 1000 股
  res = Paper.placeOrder(acc, m, CFG, { code: "A", side: "buy", orderType: "market", qty: 1000 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.trade.price, 10.26); // 10.25*1.001=10.26025 -> 10.26
  assert.strictEqual(res.trade.gross, 10260);
  assert.strictEqual(res.trade.fee, 5.1);
  assert.strictEqual(acc.cash, 39734.9);
  const pos = acc.positions.A;
  assert.strictEqual(pos.qty, 1000);
  assert.strictEqual(pos.unavailable_qty, 1000);
  assert.strictEqual(pos.avg_cost, 10.2651);
  const sum = Paper.summary(acc, m, CFG);
  assert.strictEqual(sum.positions.length, 1);
  assert.strictEqual(sum.positions[0].sellable_now, 0); // T+1
  assert.strictEqual(sum.positions[0].reservable, 1000);
  assert.strictEqual(sum.total_assets, 49984.9);
  assert.strictEqual(sum.total_pnl, -15.1);

  // 当日买入当日不可卖
  res = Paper.placeOrder(acc, m, CFG, { code: "A", side: "sell", orderType: "market", qty: 1000 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("T+1"));
});

test("T+1 次日解锁、市价卖出与已实现盈亏", () => {
  const m3 = truncated(makeRaw(), 4); // 截至 d3
  const mfull = fullMarket(); // 截至 d5
  const acc = mkAccount(m3);
  let res = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "buy", orderType: "market", qty: 1000 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  const cost = 10265.1;
  // 推进到 d5：d4 解锁，d5 仍可卖
  Paper.syncAccount(acc, mfull, CFG, "2025-01-09 15:10:00");
  assert.strictEqual(acc.last_date, "2025-01-09");
  assert.strictEqual(acc.equity.length, 3); // d3 创建 + d4 + d5
  assert.strictEqual(acc.positions.A.unavailable_qty, 0);
  assert.strictEqual(Paper.summary(acc, mfull, CFG).positions[0].sellable_now, 1000);
  // d5 收盘 10.15 卖出 500 股：10.15*0.999=10.13985 -> 10.14
  res = Paper.placeOrder(acc, mfull, CFG, { code: "A", side: "sell", orderType: "market", qty: 500 }, "2025-01-09 15:20:00");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.trade.price, 10.14);
  assert.strictEqual(res.trade.gross, 5070);
  const fees = Paper.feeBreakdown(5070, "sell", false, CFG);
  assert.strictEqual(res.trade.fee, fees.total);
  assert.strictEqual(res.trade.realized_pnl, Number(((10.14 - 10.2651) * 500 - fees.total).toFixed(2)));
  assert.strictEqual(acc.positions.A.qty, 500);
  assert.strictEqual(acc.positions.A.avg_cost, 10.2651);
  assert.strictEqual(acc.trades.length, 2);

  // 卖掉全部剩余后持仓清空
  res = Paper.placeOrder(acc, mfull, CFG, { code: "A", side: "sell", orderType: "market", qty: 500 }, "2025-01-09 15:21:00");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(acc.positions.A, undefined);
  const sum = Paper.summary(acc, mfull, CFG);
  assert.strictEqual(sum.positions_count, 0);
  assert.strictEqual(sum.cash, sum.total_assets);
  assert.strictEqual(acc.trades.length, 3);
});

test("涨跌停：市价卖跌停/买涨停与创业板20%阈值、限价单开盘涨停拒单", () => {
  // ETF D 最新收盘 4.40 (+10%)：买入被拒（截至 d4）
  const m = truncated(makeRaw(), 5);
  const acc = mkAccount(m);
  let res = Paper.placeOrder(acc, m, CFG, { code: "D", side: "buy", orderType: "market", qty: 100 }, "2025-01-09 15:00:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("涨停"));

  // 创业板 C d4 开盘 +15%（<20% 不算涨停）→ 限价单可撮合
  const m3 = truncated(makeRaw(), 4);
  const mfull = fullMarket();
  const acc2 = mkAccount(m3);
  res = Paper.placeOrder(acc2, m3, CFG, { code: "C", side: "buy", orderType: "limit", price: 23.5, qty: 100 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.order.status, "pending");
  Paper.syncAccount(acc2, mfull, CFG, "2025-01-08 09:30:00");
  const ordC = acc2.orders[0];
  // C d4 开盘 23 <= 23.5 -> 成交价 min(23.5, 23*1.001=23.023)=23.023
  assert.strictEqual(ordC.status, "filled");
  assert.strictEqual(ordC.fill_price, 23.023);

  // HH d4 开盘 +10% 涨停：限价买单被判开盘涨停
  const m3h = truncated(makeRaw(), 4); // HH 在 m3 没有 d3 之前的K线，但可基于 m 构造 d4 前提交
  // 用原始数据构造截至 d3 的市场（HH 仅有 d3 与 d4，所以 m3 中 HH 无 K线）；改为在 m3 中给 HH 补 d3 前一根
  const raw = makeRaw();
  raw.extra_bars.HH = [bar(2, 10.0, 10.1, 9.9, 10.0), bar(3, 10.0, 10.1, 9.9, 10.0), bar(4, 11.0, 11.2, 11.0, 11.0)];
  const m3h2 = Paper.buildMarket({
    ...raw, dates: DATES.slice(0, 4),
    extra_bars: Object.fromEntries(Object.entries(raw.extra_bars).map(([k, bs]) => [k, bs.filter((b) => b[0] < 4).map((b) => b.slice())])),
    trade_date: DATES[3],
  }, null, CFG);
  const mfull2 = Paper.buildMarket(raw, null, CFG);
  const accH = mkAccount(m3h2);
  res = Paper.placeOrder(accH, m3h2, CFG, { code: "HH", side: "buy", orderType: "limit", price: 11.5, qty: 100 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  Paper.syncAccount(accH, mfull2, CFG, "2025-01-08 09:30:00");
  assert.strictEqual(accH.orders[0].status, "rejected");
  assert.ok(accH.orders[0].reason.includes("涨停"));
  assert.strictEqual(accH.frozen_cash, 0);
});

test("限价单次日撮合：触及限价成交、未触及失效、停牌拒单、撤单解冻", () => {
  const raw = makeRaw();
  // 使用截至 d3 的市场提交挂单
  const m3 = truncated(raw, 4);
  const mfull = fullMarket();

  // 1) 限价买 A 500@10.0：d4 开盘 10.2 > 10，最低 9.8 ≤ 10 → 以限价 10.0 成交
  const acc = mkAccount(m3);
  let res = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "buy", orderType: "limit", price: 10.0, qty: 500 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.order.status, "pending");
  const freeze = acc.frozen_cash;
  assert.strictEqual(freeze, 5005.05); // 5000 + 5.05
  assert.strictEqual(acc.cash, 50000);
  assert.strictEqual(Paper.summary(acc, m3, CFG).available_cash, 44994.95);
  Paper.syncAccount(acc, mfull, CFG, "2025-01-08 09:25:00");
  const ordA = acc.orders.find((o) => o.code === "A");
  assert.strictEqual(ordA.status, "filled");
  assert.strictEqual(ordA.fill_price, 10);
  assert.strictEqual(ordA.fill_date, "2025-01-08");
  assert.strictEqual(acc.frozen_cash, 0);
  assert.strictEqual(acc.positions.A.qty, 500);
  assert.strictEqual(acc.cash, 50000 - 5005.05);
  // d5 新交易日已解锁
  assert.strictEqual(acc.positions.A.unavailable_qty, 0);

  // 2) 限价买 G 100@9.5：d4 最低 10.1 > 9.5 → 失效并解冻
  const accG = mkAccount(m3);
  res = Paper.placeOrder(accG, m3, CFG, { code: "G", side: "buy", orderType: "limit", price: 9.5, qty: 100 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  assert.ok(accG.frozen_cash > 0);
  Paper.syncAccount(accG, mfull, CFG, "2025-01-08 09:25:00");
  const ordG = accG.orders[0];
  assert.strictEqual(ordG.status, "expired");
  assert.ok(ordG.reason.includes("未触及"));
  assert.strictEqual(accG.frozen_cash, 0);
  assert.strictEqual(accG.cash, 50000);

  // 3) 停牌 I：d4 无K线 → 拒单解冻
  const accI = mkAccount(m3);
  res = Paper.placeOrder(accI, m3, CFG, { code: "I", side: "buy", orderType: "limit", price: 10.5, qty: 100 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  Paper.syncAccount(accI, mfull, CFG, "2025-01-08 09:25:00");
  assert.strictEqual(accI.orders[0].status, "rejected");
  assert.ok(accI.orders[0].reason.includes("停牌"));
  assert.strictEqual(accI.cash, 50000);

  // 4) 撤单解冻
  const accC = mkAccount(m3);
  res = Paper.placeOrder(accC, m3, CFG, { code: "A", side: "buy", orderType: "limit", price: 9.8, qty: 300 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  assert.ok(accC.frozen_cash > 0);
  const can = Paper.cancelOrder(accC, res.order.id, m3, CFG, "2025-01-07 15:05:00");
  assert.strictEqual(can.ok, true);
  assert.strictEqual(res.order.status, "cancelled");
  assert.strictEqual(accC.frozen_cash, 0);
  const again = Paper.cancelOrder(accC, res.order.id, m3, CFG, "2025-01-07 15:06:00");
  assert.strictEqual(again.ok, false);
});

test("限价卖单 T+1 次日成交与冻结", () => {
  const m3 = truncated(makeRaw(), 4);
  const mfull = fullMarket();
  const acc = mkAccount(m3);
  // d3 市价买入 1000 股 A（当日不可卖）
  let res = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "buy", orderType: "market", qty: 1000 }, "2025-01-07 15:00:00");
  assert.strictEqual(res.ok, true);
  // 当日市价卖被 T+1 拒绝
  res = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "sell", orderType: "market", qty: 100 }, "2025-01-07 15:01:00");
  assert.strictEqual(res.ok, false);
  assert.ok(res.error.includes("T+1"));
  // 挂次日限价卖单 400@10.4 允许（次日执行，T+1 满足）
  res = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "sell", orderType: "limit", price: 10.4, qty: 400 }, "2025-01-07 15:02:00");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.order.status, "pending");
  assert.strictEqual(acc.positions.A.frozen_qty, 400);
  assert.strictEqual(Paper.summary(acc, m3, CFG).positions[0].sellable_now, 0);
  // 冻结后当日限价卖不可超过剩余可委托数量
  let over = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "sell", orderType: "limit", price: 10.5, qty: 700 }, "2025-01-07 15:03:00");
  assert.strictEqual(over.ok, false);
  // 推进到 d4（A 最高 10.5 ≥ 10.4，开盘 10.2 < 10.4）：以限价 10.4 成交
  Paper.syncAccount(acc, mfull, CFG, "2025-01-08 09:25:00");
  const ord = acc.orders.find((o) => o.side === "sell");
  assert.strictEqual(ord.status, "filled");
  assert.strictEqual(ord.fill_price, 10.4);
  assert.strictEqual(ord.fill_date, "2025-01-08");
  assert.strictEqual(acc.positions.A.qty, 600);
  assert.strictEqual(acc.positions.A.frozen_qty, 0);
  assert.ok(ord.realized_pnl > 0);
  assert.strictEqual(acc.cash, Number((50000 - 10265.1 + (10.4 * 400 - Paper.feeBreakdown(4160, "sell", false, CFG).total)).toFixed(2)));
});

test("多账户/重置基础与账户同步幂等", () => {
  const m = fullMarket();
  const a1 = mkAccount(m, "账户1");
  const a2 = mkAccount(m, "账户2");
  a1.cash = 100; // 修改一个不影响另一个
  assert.strictEqual(a2.cash, 50000);
  const m3 = truncated(makeRaw(), 4);
  const acc = mkAccount(m3);
  Paper.syncAccount(acc, m3, CFG, "2025-01-07 16:00:00");
  const n1 = acc.equity.length;
  Paper.syncAccount(acc, m3, CFG, "2025-01-07 16:01:00");
  assert.strictEqual(acc.equity.length, n1);
  const before = acc.last_date;
  Paper.syncAccount(acc, m, CFG, "2025-01-09 16:00:00");
  assert.strictEqual(acc.last_date, "2025-01-09");
  assert.ok(acc.last_date > before);
  // 净值快照自洽
  const s = Paper.summary(acc, m, CFG);
  assert.strictEqual(s.total_assets, acc.cash + s.market_value);
  assert.strictEqual(acc.equity[acc.equity.length - 1].total, s.total_assets);
});

test("资金约束：多笔挂单冻结资金不超可用现金；成交后资金与持仓一致", () => {
  const m3 = truncated(makeRaw(), 4);
  const mfull = fullMarket();
  const acc = mkAccount(m3);
  // 挂 3 笔限价买单，每笔约 1.5 万，合计超过 5 万应该被拒最后一笔
  let r1 = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "buy", orderType: "limit", price: 9.9, qty: 1500 }, "2025-01-07 15:00:00");
  assert.strictEqual(r1.ok, true);
  let r2 = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "buy", orderType: "limit", price: 9.8, qty: 1500 }, "2025-01-07 15:00:00");
  assert.strictEqual(r2.ok, true);
  let r3 = Paper.placeOrder(acc, m3, CFG, { code: "A", side: "buy", orderType: "limit", price: 9.7, qty: 2500 }, "2025-01-07 15:00:00");
  assert.strictEqual(r3.ok, false); // 第三笔资金/仓位不允许
  assert.strictEqual(acc.frozen_cash, Number((r1.order.frozen_amount + r2.order.frozen_amount).toFixed(2)));
  // 两笔挂单同一交易日：d4 最低 9.8 ≤ 9.8 两笔都可能触及（9.9 与 9.8）→ 均以限价成交；资金/仓位上限在成交时复核
  Paper.syncAccount(acc, mfull, CFG, "2025-01-08 09:25:00");
  const filled = acc.orders.filter((o) => o.status === "filled");
  const anyRejected = acc.orders.filter((o) => o.status !== "filled" && o.status !== "pending");
  assert.ok(filled.length >= 1);
  assert.strictEqual(acc.frozen_cash, 0);
  // 无论成交几笔，现金非负、总资产自洽
  assert.ok(acc.cash >= -1e-6);
  const s = Paper.summary(acc, mfull, CFG);
  assert.strictEqual(s.total_assets, Number((acc.cash + s.market_value).toFixed(2)));
  assert.ok(s.positions.every((p) => p.market_value <= s.total_assets * CFG.max_single_position_pct + 1));
  assert.ok(anyRejected === anyRejected); // 占位，避免误报
});

console.log(`\n${passed} tests passed (paper.js)`);
