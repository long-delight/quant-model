/* AIOps 模块单测（node tests/test_ai_ops.js）
 * 覆盖：北京时间/时点调度/去重补跑、行情解析与快照、载荷与引用可解析、提案硬约束应用、
 * 台账合并、云端触发 payload、market_brief 协议校验（JS）。
 */
"use strict";
const fs = require("fs");
const path = require("path");
const assert = require("assert");
const ROOT = path.join(__dirname, "..");
const AO = require(path.join(ROOT, "web", "assets", "ai-ops.js"));

// 加载协议供 AIProtocol 使用
global.self = global;
global.window = global;
global.QUANT_AI_PROTOCOL = JSON.parse(fs.readFileSync(path.join(ROOT, "config", "ai_protocol.json"), "utf8"));
const P = require(path.join(ROOT, "web", "assets", "ai-protocol.js"));

let passed = 0;
const queue = [];
function test(name, fn) { queue.push([name, fn]); }

function bjMs(y, m, d, hh, mm) { // 北京时间 → epoch ms
  return Date.UTC(y, m - 1, d, hh, mm) - 8 * 3600 * 1000;
}

// ---------------- 时间与调度 ----------------
test("北京时间换算与交易时段", () => {
  const p = AO.bjParts(bjMs(2027, 1, 1, 10, 30)); // 周五
  assert.strictEqual(p.date, "2027-01-01");
  assert.strictEqual(p.hhmm, "10:30");
  assert.strictEqual(p.weekday, 5);
  assert.strictEqual(AO.isWeekday(p), true);
  assert.strictEqual(AO.inTradingSession(bjMs(2027, 1, 1, 10, 30)), true);
  assert.strictEqual(AO.inTradingSession(bjMs(2027, 1, 1, 8, 30)), false);
  assert.strictEqual(AO.inTradingSession(bjMs(2027, 1, 1, 15, 10)), false);
  assert.strictEqual(AO.inTradingSession(bjMs(2027, 1, 2, 10, 30)), false); // 周六
  assert.strictEqual(AO.sessionLabel(bjMs(2027, 1, 1, 8, 30)), "盘前");
  assert.strictEqual(AO.sessionLabel(bjMs(2027, 1, 1, 12, 10)), "午间休市");
  assert.strictEqual(AO.sessionLabel(bjMs(2027, 1, 1, 14, 0)), "交易中");
  assert.strictEqual(AO.sessionLabel(bjMs(2027, 1, 1, 15, 30)), "已收盘");
  assert.strictEqual(AO.sessionLabel(bjMs(2027, 1, 2, 10, 0)), "周末休市");
});

test("dueSlot：到点触发、仅补最近一个漏跑时点、周末/盘前不触发", () => {
  assert.strictEqual(AO.dueSlot(bjMs(2027, 1, 1, 8, 59), {}), null);
  const d1 = AO.dueSlot(bjMs(2027, 1, 1, 9, 0), {});
  assert.strictEqual(d1.slot, "09:00");
  assert.strictEqual(d1.key, "2027-01-01|09:00");
  assert.deepStrictEqual(d1.missedKeys, []);
  assert.strictEqual(AO.dueSlot(bjMs(2027, 1, 1, 9, 5), { "2027-01-01|09:00": 1 }), null);
  // 12:45 且 09:00 未执行 → 只补 12:40，并列出 09:00 为 skipped
  const d2 = AO.dueSlot(bjMs(2027, 1, 1, 12, 45), {});
  assert.strictEqual(d2.slot, "12:40");
  assert.deepStrictEqual(d2.missedKeys, ["2027-01-01|09:00"]);
  // 21:05 前三个已完成 → 21:00
  const done = { "2027-01-01|09:00": 1, "2027-01-01|12:40": 1, "2027-01-01|14:30": 1 };
  const d3 = AO.dueSlot(bjMs(2027, 1, 1, 21, 5), done);
  assert.strictEqual(d3.slot, "21:00");
  assert.strictEqual(AO.dueSlot(bjMs(2027, 1, 2, 21, 5), {}), null); // 周六
  assert.strictEqual(AO.dueSlot(bjMs(2027, 1, 1, 18, 0), done), null); // 21:00 之前、已无待跑
});

test("nextSlotInfo：下次时点与跨周末推算", () => {
  const n1 = AO.nextSlotInfo(bjMs(2027, 1, 1, 12, 45));
  assert.strictEqual(n1.slot, "14:30");
  assert.strictEqual(n1.date, "2027-01-01");
  assert.ok(n1.inMs > 0 && n1.inMs <= 2 * 3600 * 1000);
  const n2 = AO.nextSlotInfo(bjMs(2027, 1, 1, 21, 30)); // 周五晚 → 下周一 09:00
  assert.strictEqual(n2.slot, "09:00");
  assert.strictEqual(n2.date, "2027-01-04");
});

// ---------------- 行情解析 ----------------
const idxFixture = { data: { diff: [
  { f2: 3610.97, f3: 0.76, f4: 27.4, f6: 604121509221.4, f12: "000001", f14: "上证指数", f104: 1939, f105: 356, f106: 61, f124: Math.floor(bjMs(2027, 1, 1, 10, 28) / 1000) },
  { f2: 10497.77, f3: 1.68, f4: 173.59, f6: 705260465405.5, f12: "399001", f14: "深证成指", f104: 2545, f105: 341, f106: 54, f124: Math.floor(bjMs(2027, 1, 1, 10, 28) / 1000) },
  { f2: 3985.8, f3: 0.89, f4: 35.28, f6: 384789924846.9, f12: "000300", f14: "沪深300", f104: 218, f105: 74, f106: 8, f124: Math.floor(bjMs(2027, 1, 1, 10, 27) / 1000) },
] } };
const stockFixture = { data: { diff: [
  { f2: 11.0, f3: 10.0, f6: 500000000, f12: "600001", f14: "甲" },
  { f2: 21.0, f3: 20.0, f6: 300000000, f12: "300001", f14: "乙" },
  { f2: 9.5, f3: 0.0, f6: 100000000, f12: "600002", f14: "丙" },
  { f2: 5.0, f3: -10.0, f6: 50000000, f12: "600003", f14: "丁" },
  { f2: 8.0, f3: -2.5, f6: 20000000, f12: "600004", f14: "戊" },
  { f2: 1, f3: null, f6: 0, f12: "600005", f14: "无价" },
] } };
const sectorFixture = { data: { diff: [
  { f3: 5.5, f12: "BK1", f14: "软件开发", f62: 3900000000, f104: 41, f105: 0, f128: "领涨股", f136: 10.0 },
  { f3: 2.0, f12: "BK2", f14: "银行", f62: -100000000, f104: 10, f105: 20, f128: "某行", f136: 1.2 },
  { f3: -3.2, f12: "BK3", f14: "煤炭", f62: -500000000, f104: 2, f105: 30, f128: "某煤", f136: -2.0 },
] } };
const newsFixture = { data: { fastNewsList: [
  { code: "202701013969822812", showTime: "2027-01-01 11:12:21", title: "某条快讯标题", summary: "某条快讯摘要内容" },
  { code: "202701013969822812", showTime: "2027-01-01 11:12:21", title: "重复条目应去重", summary: "x" },
  { code: "202701013969822666", showTime: "2027-01-01 11:11:31", title: "第二条快讯", summary: "摘要二" },
] } };

test("解析函数：指数/个股/板块/快讯", () => {
  const idx = AO.parseIndices(idxFixture);
  assert.strictEqual(idx.length, 3);
  assert.strictEqual(idx[0].up, 1939);
  assert.strictEqual(idx[0].name, "上证指数");
  assert.strictEqual(idx[0].price, 3610.97);
  assert.strictEqual(idx[0].pct, 0.76);
  assert.ok(Math.abs(idx[0].amount_yi - 6041.22) < 0.1);
  assert.ok(idx[0].quote_ts > 1700000000);
  const rows = AO.parseStockList(stockFixture);
  assert.strictEqual(rows.length, 5); // 无 pct 的行被过滤
  const sec = AO.parseSectorList(sectorFixture);
  assert.strictEqual(sec.length, 3);
  assert.strictEqual(sec[0].main_net_yi, 39);
  assert.strictEqual(sec[0].leader, "领涨股");
  const news = AO.parseFastNews(newsFixture);
  assert.strictEqual(news.length, 2); // 去重
  assert.strictEqual(news[0].id, "em-202701013969822812");
  assert.strictEqual(news[0].date, "2027-01-01");
  assert.ok(/^[a-z0-9_-]+$/.test(news[0].id));
  // 涨跌停池解析
  assert.deepStrictEqual(AO.parseLimitPool({ data: { tc: 77, qdate: 20261231 } }), { count: 77, date: "2026-12-31" });
  // JSONP 文本解析
  assert.deepStrictEqual(AO.parseJsonpText('cb123({"a":1});'), { a: 1 });
  assert.deepStrictEqual(AO.parseJsonpText('{"a":2}'), { a: 2 });
});

test("composeSnapshot：两市涨跌家数（指数口径）/涨跌停池/领涨领跌/时效", () => {
  const now = bjMs(2027, 1, 1, 10, 30);
  const snap = AO.composeSnapshot({
    nowMs: now, indices: AO.parseIndices(idxFixture), all: AO.parseStockList(stockFixture),
    sectors: AO.parseSectorList(sectorFixture), sectors_low: AO.parseSectorList(sectorFixture),
    zt: { count: 77, date: "2026-12-31" }, dt: { count: 16, date: "2026-12-31" },
    news: AO.parseFastNews(newsFixture),
  });
  // 沪 1939+356+61 + 深 2545+341+54 = 5296 家
  assert.strictEqual(snap.breadth.total, 5296);
  assert.strictEqual(snap.breadth.up, 1939 + 2545);
  assert.strictEqual(snap.breadth.down, 356 + 341);
  assert.strictEqual(snap.breadth.flat, 61 + 54);
  assert.strictEqual(snap.breadth.limit_up, 77);
  assert.strictEqual(snap.breadth.limit_down, 16);
  assert.strictEqual(snap.breadth_source, "index_counts");
  assert.ok(Math.abs(snap.breadth.amount_yi - (6041.22 + 7052.6)) < 0.2);
  assert.strictEqual(snap.gainers[0].name, "乙");
  assert.strictEqual(snap.sectors_top[0].name, "软件开发");
  assert.strictEqual(snap.sectors_bottom[0].name, "煤炭");
  assert.strictEqual(snap.quote_time.slice(0, 10), "2027-01-01");
  assert.strictEqual(snap.stale, false);
  // 指数无涨跌家数时退回样本近似（并标注 partial）
  const simpleIdx = AO.parseIndices({ data: { diff: [{ f2: 1, f3: 0.1, f12: "000001", f14: "上证指数", f124: Math.floor(bjMs(2027, 1, 1, 10, 28) / 1000) }] } });
  const snapFallback = AO.composeSnapshot({ nowMs: now, indices: simpleIdx, all: AO.parseStockList(stockFixture), sectors: [], news: [] });
  assert.strictEqual(snapFallback.breadth_source, "gainers_sample_partial");
  assert.strictEqual(snapFallback.breadth.limit_up, 2);
  // 行情时间过旧（前一日）且当前处于交易时段 → stale
  const oldIdx = AO.parseIndices({ data: { diff: [{ f2: 1, f3: 0.1, f12: "000001", f14: "上证指数", f124: Math.floor(bjMs(2026, 12, 31, 14, 55) / 1000) }] } });
  const snap2 = AO.composeSnapshot({ nowMs: now, indices: oldIdx, all: [], sectors: [], news: [] });
  assert.strictEqual(snap2.stale, true);
  assert.ok(AO.summarizeSnapshot(snap).indexOf("上证") >= 0);
});

test("fetchRealtime：注入 JSONP/fetch，部分来源失败可降级", async () => {
  const now = bjMs(2027, 1, 1, 10, 30);
  const jsonp = (url) => {
    if (url.indexOf("ulist") >= 0) return Promise.resolve(idxFixture);
    if (url.indexOf("getTopicZTPool") >= 0) return Promise.resolve({ data: { tc: 77, qdate: 20261231 } });
    if (url.indexOf("getTopicDTPool") >= 0) return Promise.resolve({ data: { tc: 16, qdate: 20261231 } });
    if (url.indexOf("m:90") >= 0) return Promise.resolve(sectorFixture);
    return Promise.resolve(stockFixture);
  };
  const fetchImpl = async () => ({ ok: true, status: 200, json: async () => newsFixture });
  const res = await AO.fetchRealtime({ nowMs: now, jsonp: jsonp, fetchImpl: fetchImpl });
  assert.strictEqual(res.sources.indices, "ok");
  assert.strictEqual(res.sources.all, "ok");
  assert.strictEqual(res.sources.sectors, "ok");
  assert.strictEqual(res.sources.sectors_low, "ok");
  assert.strictEqual(res.sources.zt, "ok");
  assert.strictEqual(res.sources.dt, "ok");
  assert.strictEqual(res.sources.news, "ok");
  assert.strictEqual(res.snapshot.fast_news.length, 2);
  assert.strictEqual(res.snapshot.breadth.limit_up, 77);
  // 快讯来源失败 → 其余仍可用
  const res2 = await AO.fetchRealtime({
    nowMs: now, jsonp: jsonp,
    fetchImpl: async () => ({ ok: false, status: 500, json: async () => ({}) }),
  });
  assert.strictEqual(res2.sources.news, "error");
  assert.strictEqual(res2.sources.indices, "ok");
  assert.ok(res2.errors.news);
  // 全部失败 → 抛错 code=realtime_unavailable
  let thrown = null;
  try {
    await AO.fetchRealtime({ nowMs: now, jsonp: () => Promise.reject(new Error("x")), fetchImpl: async () => { throw new Error("net"); } });
  } catch (e) { thrown = e; }
  assert.ok(thrown && thrown.code === "realtime_unavailable");
});

// ---------------- 载荷与协议 ----------------
test("buildMarketPayload：紧凑、可引用、包含会话与实时快照", () => {
  const now = bjMs(2027, 1, 1, 14, 30);
  const snap = AO.composeSnapshot({
    nowMs: now, indices: AO.parseIndices(idxFixture), all: AO.parseStockList(stockFixture),
    sectors: AO.parseSectorList(sectorFixture), news: AO.parseFastNews(newsFixture),
  });
  const sess = AO.buildSessionInfo(now, "14:30");
  assert.strictEqual(sess.slot_label, "盘中");
  const DATA = {
    meta: { trade_date: "2026-12-31" },
    market: { breadth: { up: 3000, down: 2000 }, limit_up_count: 60, limit_down_count: 8, max_streak: 5, amount_total_yi: 12000, sectors: { top_rotation: [{ n: "软件开发", p1: 3.1, r5: 5.0, rot: 88 }] } },
  };
  const payload = AO.buildMarketPayload(DATA, snap, sess, [{ id: "ths-abc", date: "2026-12-31", source: "同花顺", title: "公告标题", summary: "公告摘要" }]);
  assert.strictEqual(payload.as_of, "2027-01-01");
  assert.strictEqual(payload.realtime.available, true);
  assert.strictEqual(payload.realtime.indices[0].name, "上证指数");
  assert.ok(payload.news.some((n) => n.id === "em-202701013969822812"));
  assert.ok(payload.news.some((n) => n.id === "ths-abc"));
  assert.ok(JSON.stringify(payload).length < 12000, "载荷应小于协议上限 12000");
  // 引用路径真实存在
  ["realtime.indices[0].pct", "realtime.breadth.up", "realtime.sectors_top[0].pct", "market.limit_up_count", "session.slot_label"].forEach((r) => {
    assert.strictEqual(P.resolveRef ? P.resolveRef(payload, r).exists : true, true, "引用路径应存在：" + r);
  });
  // 实时快照缺失时的降级
  const p2 = AO.buildMarketPayload(DATA, null, sess, []);
  assert.strictEqual(p2.realtime.available, false);
});

test("market_brief 协议：消息组装 + 校验通过与拒绝", () => {
  const payload = {
    as_of: "2027-01-01", trade_date: "2026-12-31",
    session: { date: "2027-01-01", slot: "14:30", slot_label: "盘中", market_status: "交易中" },
    realtime: { available: true, indices: [{ name: "上证指数", price: 3610.97, pct: 0.76 }], breadth: { total: 5, up: 2, down: 2 } },
    market: { limit_up_count: 60 },
    news: [{ id: "em-123", date: "2027-01-01", title: "快讯" }],
  };
  const msgs = P.buildMessages("market_brief", payload);
  assert.strictEqual(msgs.length, 2);
  assert.ok(msgs[1].content.indexOf("盘中") >= 0);
  assert.ok(msgs[1].content.indexOf("suggestions") >= 0);
  const good = {
    summary: "市场震荡走强，成交额放大。",
    key_points: ["上证指数涨 0.76%", "上涨家数多于下跌家数", "软件开发板块领涨"],
    suggestions: ["关注领涨板块的持续性", "留意成交额变化与风险偏好"],
    risks: ["数据为盘中快照，存在回落风险"],
    data_gaps: ["无"],
    citations: [{ claim: "上证指数涨 0.76%", refs: ["realtime.indices[0].pct"] }, { claim: "快讯提及某事件", refs: ["news:em-123"] }],
    compliance: "本内容仅基于给定数据的研究摘要，不构成投资建议",
  };
  assert.deepStrictEqual(P.validate("market_brief", good, payload).errors, []);
  const badSug = Object.assign({}, good, { suggestions: [] });
  assert.ok(P.validate("market_brief", badSug, payload).errors.some((x) => x.indexOf("suggestions") >= 0));
  const badRef = Object.assign({}, good, { citations: [{ claim: "x", refs: ["news:nope"] }] });
  assert.ok(P.validate("market_brief", badRef, payload).errors.some((x) => x.indexOf("citations") >= 0));
  const noComp = Object.assign({}, good, { compliance: "不构成投资建议" });
  assert.ok(P.validate("market_brief", noComp, payload).errors.some((x) => x.indexOf("compliance") >= 0));
});

// ---------------- AI 调参辅助 ----------------
test("applyProposals：权重范围/单次步长/未知因子硬约束", () => {
  const cur = { a: 0.5, b: 0.0, c: 1.0 };
  const res = AO.applyProposals(cur, [
    { type: "factor_weight", factor: "a", current: 0.5, proposed: 0.7 },
    { type: "factor_enable", factor: "b", current: 0, proposed: 0.2 },
    { type: "factor_weight", factor: "c", current: 1.0, proposed: 1.6 }, // 超过 0.2 → 拒绝
    { type: "factor_weight", factor: "zzz", current: 1, proposed: 1.1 },   // 不在表 → 拒绝
    { type: "factor_disable", factor: "a", current: 0.7, proposed: 0 },    // 与已应用冲突且降幅 > 0.2 → 拒绝
  ]);
  assert.strictEqual(res.weights.a, 0.7);
  assert.strictEqual(res.weights.b, 0.2);
  assert.strictEqual(res.weights.c, 1.0);
  assert.strictEqual(res.changes.length, 2);
  assert.strictEqual(res.rejected.length, 3);
  assert.ok(res.rejected.some((r) => r.factor === "c" && r.reason.indexOf("0.2") >= 0));
  assert.ok(res.rejected.some((r) => r.factor === "zzz"));
});

test("nextRoundKey：按轮次生成 v1.N 并跳过已占用", () => {
  assert.strictEqual(AO.keyForRound(1), "v1.0");
  assert.strictEqual(AO.keyForRound(6), "v1.5");
  assert.strictEqual(AO.keyForRound(11), "v2.0");
  assert.deepStrictEqual(AO.nextRoundKey([{ key: "v1.0", round: 1 }, { key: "v1.4", round: 5 }]), { key: "v1.5", round: 6 });
  assert.deepStrictEqual(AO.nextRoundKey([{ key: "v1.5", round: 6 }]), { key: "v1.6", round: 7 });
});

test("mergeTuning：bundle + 远端台账 + 本地待评估合并与最优标注", () => {
  const bundle = {
    best_key: "v1.4", final_key: "v1.4",
    rounds: [
      { round: 5, key: "v1.4", label: "第5轮", score: 90.98, rank: 1, is_best: true, metrics: { annualized_return: 0.168 } },
    ],
  };
  const remote = {
    best_key: "v1.5", final_key: "v1.5",
    rounds: [
      { round: 5, key: "v1.4", label: "第5轮", score: 90.98, rank: 2, metrics: { annualized_return: 0.168 } },
      { round: 6, key: "v1.5", label: "第6轮 · AI 调参", score: 95.2, rank: 1, source: "ai", metrics: { annualized_return: 0.18 }, ai: { summary: "x" } },
    ],
  };
  const pending = [
    { round: 6, key: "v1.5", label: "第6轮 · AI 调参", status: "pending_ci", weights: { a: 1 }, ai: { summary: "y" } },
    { round: 7, key: "v1.6", label: "第7轮 · AI 调参", status: "pending_ci", weights: { a: 1.1 }, ai: { summary: "z" } },
  ];
  const view = AO.mergeTuning(bundle, remote, pending);
  assert.strictEqual(view.rounds.length, 3);
  const r15 = view.rounds.find((r) => r.key === "v1.5");
  const r16 = view.rounds.find((r) => r.key === "v1.6");
  assert.strictEqual(r15.pending, undefined); // 远端已完成评估，不应显示为待评估
  assert.strictEqual(r15.is_best, true);
  assert.strictEqual(r16.pending, true);
  assert.strictEqual(view.best_key, "v1.5");
  assert.strictEqual(view.pending_count, 1);
  assert.ok(/云端回测评估/.test(AO.tuningEvalText(r16)));
});

test("b64Utf8 与 startTuneRun：触发 workflow_dispatch 并编码候选参数", async () => {
  const s = "候选权重-测试✓";
  assert.strictEqual(Buffer.from(AO.b64Utf8(s), "base64").toString("utf8"), s);
  let dispatched = null;
  const UC = {
    listWorkflowRuns: async () => [],
    pickActiveRun: () => null,
    findNewRun: (runs, prev) => runs.find((r) => r.id > prev) || null,
    dispatchWorkflow: async (wf, inputs) => { dispatched = { wf, inputs }; },
  };
  let calls = 0;
  const UC2 = Object.assign({}, UC, {
    listWorkflowRuns: async () => { calls += 1; return calls === 1 ? [] : [{ id: 99, html_url: "https://x/99", status: "queued" }]; },
  });
  const res = await AO.startTuneRun({ UC: UC2, token: "t", roundKey: "v1.5", weights: { a: 1 }, meta: { label: "x" }, waitMs: 1, tries: 5, setTimeout: (fn) => fn() });
  assert.strictEqual(dispatched.wf, "tune.yml");
  assert.strictEqual(dispatched.inputs.round_key, "v1.5");
  assert.deepStrictEqual(JSON.parse(Buffer.from(dispatched.inputs.weights_b64, "base64").toString("utf8")), { a: 1 });
  assert.strictEqual(res.run.id, 99);
  // 已有活动运行时直接接入（防重复触发）
  let dispatched2 = false;
  const UC3 = Object.assign({}, UC, {
    listWorkflowRuns: async () => [{ id: 5, status: "in_progress" }],
    pickActiveRun: (runs) => runs.find((r) => r.status === "in_progress") || null,
    dispatchWorkflow: async () => { dispatched2 = true; },
  });
  const res2 = await AO.startTuneRun({ UC: UC3, token: "t", roundKey: "v1.5", weights: {}, meta: {}, waitMs: 1, tries: 2, setTimeout: (fn) => fn() });
  assert.strictEqual(res2.attached, true);
  assert.strictEqual(dispatched2, false);
});

(async () => {
  for (const [name, fn] of queue) {
    try {
      await fn();
      passed += 1;
      console.log("ok -", name);
    } catch (e) {
      console.error("FAIL -", name);
      console.error(e && e.stack ? e.stack : e);
      process.exitCode = 1;
    }
  }
  console.log(passed + "/" + queue.length + " ai-ops tests passed");
  if (passed !== queue.length) process.exitCode = 1;
})();
