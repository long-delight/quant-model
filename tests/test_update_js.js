/* 手动更新中心（web/assets/update.js）单元测试（node tests/test_update_js.js）
 * 覆盖：Token 校验/掩码/脱敏、GitHub API 封装与错误映射、运行匹配、进度/阶段/ETA 计算、
 *      数据包解析/新旧判断、更新差异汇总与七个功能分区影响（新增/变化/无影响/需关注）。
 */
const assert = require("assert");
const UC = require("../web/assets/update.js");

const TOKEN = "github_pat_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4";

let passed = 0;
const tests = [];
function test(name, fn) { tests.push([name, fn]); }

function resp(status, data) {
  const text = data === undefined ? "" : JSON.stringify(data);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
  };
}

function fakeFetch(handler) {
  const calls = [];
  const f = async (url, opts) => {
    calls.push({ url, opts });
    return handler(url, opts, calls.length);
  };
  f.calls = calls;
  return f;
}

function arr(n, v) {
  return Array.from({ length: n }, () => v);
}

function makeData(opt) {
  const o = opt || {};
  const trade = o.trade_date || "2026-12-28";
  return {
    meta: {
      version: o.version || "0.11.0",
      generated_at: o.generated_at || "2026-12-28 13:25:15",
      trade_date: trade,
      coverage: {
        bar_rows: o.bar_rows == null ? 10280569 : o.bar_rows,
        bar_dates: o.bar_dates == null ? 2425 : o.bar_dates,
        bar_max_date: o.bar_max_date || trade,
        coverage_gate: o.coverage_gate,
      },
      scoring: {},
    },
    scores: { date: trade, stocks: arr(o.scored_n == null ? 5798 : o.scored_n, {}) },
    market: {
      date: o.market_date === undefined ? trade : o.market_date,
      limit_up_count: o.limit_up == null ? 44 : o.limit_up,
      limit_down_count: o.limit_down == null ? 42 : o.limit_down,
      max_streak: o.max_streak == null ? 3 : o.max_streak,
      breadth: { up_ratio: o.up_ratio == null ? 0.512 : o.up_ratio, median_pct: 0.12 },
      sectors: o.sectors === null ? { available: false, date: "", board_count: 0, theme_count: 0, special_count: 0 } : {
        available: true,
        date: o.sectors_date === undefined ? trade : o.sectors_date,
        board_count: o.sectors_boards == null ? 386 : o.sectors_boards,
        theme_count: o.sectors_theme == null ? 370 : o.sectors_theme,
        special_count: o.sectors_special == null ? 16 : o.sectors_special,
      },
      concept_deep: o.deep === null ? { available: false, date: "", coverage: {}, ladders: {}, rotation_history: { n_dates: 0 } } : {
        available: true,
        date: o.deep_date === undefined ? trade : o.deep_date,
        coverage: {
          focus_boards: 12,
          grabbed_boards: o.deep_grabbed == null ? 9 : o.deep_grabbed,
          member_rows: o.deep_rows == null ? 180 : o.deep_rows,
          unique_codes: o.deep_codes == null ? 149 : o.deep_codes,
          failed_pages: o.deep_failed == null ? 3 : o.deep_failed,
        },
        ladders: { boards: arr(o.ladder_boards == null ? 9 : o.ladder_boards, {}) },
        rotation_history: { n_dates: o.rotation_n == null ? 2 : o.rotation_n, dates: [] },
      },
    },
    signals: o.signals === null ? { available: false } : {
      available: true,
      trade_date: trade,
      universe: {
        scanned_stocks: o.scanned == null ? 5780 : o.scanned,
        label_counts: o.labels || { "强买": 46, "买": 429, "观望": 1973, "卖": 2346, "强卖": 976 },
      },
      stocks: arr(o.watchlist_n == null ? 109 : o.watchlist_n, {}),
    },
    backtest: o.backtest === null ? { available: false } : {
      available: true,
      summary: { full: { annualized_return: o.bt_annual == null ? 0.087 : o.bt_annual, excess_annualized_return: o.bt_excess == null ? 0.071 : o.bt_excess, max_drawdown: o.bt_mdd == null ? -0.352 : o.bt_mdd } },
      data: { end: o.bt_end || trade },
    },
    paper: o.paper === null ? { available: false } : {
      available: true,
      trade_date: trade,
      dates: arr(o.paper_days == null ? 140 : o.paper_days, trade),
      universe: arr(o.paper_universe == null ? 109 : o.paper_universe, "000001"),
    },
    monitor: o.monitor === null ? { available: false } : {
      available: true,
      date: o.monitor_date === undefined ? trade : o.monitor_date,
      stats: {
        limit_up: 44, limit_down: 42, broken: o.broken == null ? 23 : o.broken, surge: 30,
        candidates: o.candidates == null ? 223 : o.candidates, watch: 109,
        tier_counts: o.labels || { "强买": 46, "买": 429, "观望": 1973, "卖": 2346, "强卖": 976 },
        tier_changes: { new_buy: 28, new_sell: 21, strengthen: 0, weaken: 6 },
      },
      candidates: [],
    },
  };
}


/* ================= 1. Token 设置 ================= */
test("normalizeSettings：空/字符串/对象均容错", () => {
  assert.deepStrictEqual(UC.normalizeSettings(null), { token: "", saved_at: "" });
  assert.strictEqual(UC.normalizeSettings('{"token":"  abc  ","saved_at":"2026-12-28"}').token, "abc");
  assert.strictEqual(UC.normalizeSettings("not-json").token, "");
  assert.strictEqual(UC.normalizeSettings({ token: 123 }).token, "");
});

test("maskToken：只显示前 7 后 4", () => {
  assert.strictEqual(UC.maskToken(""), "未设置");
  assert.strictEqual(UC.maskToken("short"), "***");
  const m = UC.maskToken(TOKEN);
  assert.ok(m.startsWith("github_"));
  assert.ok(m.endsWith("M3n4"));
  assert.ok(!m.includes("A1b2C3d4E5f6"));
});

test("validateSettings：合法/空/空白/过短/前缀不对", () => {
  const ok = UC.validateSettings({ token: TOKEN });
  assert.strictEqual(ok.ok, true);
  assert.strictEqual(UC.validateSettings({ token: "" }).ok, false);
  assert.match(UC.validateSettings({ token: "" }).error, /Token/);
  assert.strictEqual(UC.validateSettings({ token: "github_pat_abc def" }).ok, false);
  assert.strictEqual(UC.validateSettings({ token: "github_pat_short" }).ok, false);
  assert.strictEqual(UC.validateSettings({ token: "openai-style-key-invalid-for-github-0000" }).ok, false);
  assert.strictEqual(UC.validateSettings({ token: "ghp_" + "a".repeat(20) }).ok, true);
});

test("redact：去除完整 Token 与 github_pat_/ghp_ 片段", () => {
  const msg = "bad token " + TOKEN + " and ghp_abcdefghijklmnopqrstuvwxyz";
  const r = UC.redact(msg, TOKEN);
  assert.ok(!r.includes(TOKEN));
  assert.ok(!r.includes("ghp_abcdefghijklmnopqrstuvwxyz"));
  assert.ok(r.includes("***"));
});

test("mapHttpError：401/403/404/422/5xx 映射中文提示", () => {
  assert.strictEqual(UC.mapHttpError(401, "Bad credentials").code, "auth");
  assert.match(UC.mapHttpError(401, "Bad credentials").message, /无效或已过期/);
  assert.match(UC.mapHttpError(403, "API rate limit exceeded").message, /限流/);
  assert.match(UC.mapHttpError(403, "Resource not accessible").message, /权限不足/);
  assert.strictEqual(UC.mapHttpError(404, "Not Found").code, "not_found");
  assert.strictEqual(UC.mapHttpError(422, "Invalid").code, "unprocessable");
  assert.strictEqual(UC.mapHttpError(502, "Bad gateway").code, "server");
});

/* ================= 2. GitHub API 封装 ================= */
test("listRuns：GET /actions/runs 并解析 workflow_runs", async () => {
  const f = fakeFetch(() => resp(200, { workflow_runs: [{ id: 11, status: "completed" }] }));
  const runs = await UC.listRuns({ token: TOKEN, fetchImpl: f });
  assert.strictEqual(runs.length, 1);
  assert.ok(f.calls[0].url.includes("/repos/long-delight/quant-model/actions/runs?per_page=15"));
  assert.strictEqual(f.calls[0].opts.headers.Authorization, "Bearer " + TOKEN);
});

test("dispatchUpdate：POST dispatches，body {ref:main}，204 返回 true", async () => {
  const f = fakeFetch(() => resp(204));
  const r = await UC.dispatchUpdate({ token: TOKEN, fetchImpl: f });
  assert.strictEqual(r, true);
  const c = f.calls[0];
  assert.strictEqual(c.opts.method, "POST");
  assert.ok(c.url.includes("/actions/workflows/refresh.yml/dispatches"));
  assert.strictEqual(c.opts.headers["Content-Type"], "application/json");
  assert.deepStrictEqual(JSON.parse(c.opts.body), { ref: "main" });
});

test("getRun / getJobs：返回对象与 jobs 数组", async () => {
  const f = fakeFetch((url) => {
    if (url.includes("/jobs")) return resp(200, { jobs: [{ name: "refresh", steps: [] }] });
    return resp(200, { id: 99, status: "in_progress" });
  });
  const run = await UC.getRun(99, { token: TOKEN, fetchImpl: f });
  assert.strictEqual(run.status, "in_progress");
  const jobs = await UC.getJobs(99, { token: TOKEN, fetchImpl: f });
  assert.strictEqual(jobs.length, 1);
  assert.ok(f.calls[1].url.includes("/runs/99/jobs"));
});

test("401 错误：抛出 auth 且消息已脱敏、不含完整 Token", async () => {
  const f = fakeFetch(() => resp(401, { message: "Bad credentials for " + TOKEN }));
  let e = null;
  try { await UC.listRuns({ token: TOKEN, fetchImpl: f }); } catch (x) { e = x; }
  assert.ok(e);
  assert.strictEqual(e.code, "auth");
  assert.ok(!e.message.includes(TOKEN));
  assert.match(e.message, /401/);
});

test("网络异常：映射为 network 错误并带原因", async () => {
  const f = async () => { throw new Error("Failed to fetch"); };
  let e = null;
  try { await UC.dispatchUpdate({ token: TOKEN, fetchImpl: f }); } catch (x) { e = x; }
  assert.strictEqual(e.code, "network");
  assert.match(e.message, /Failed to fetch/);
});

test("无响应体 200 / 非法 JSON：response 错误", async () => {
  const f = fakeFetch(() => ({ ok: true, status: 200, text: async () => "{not-json" }));
  let e = null;
  try { await UC.listRuns({ token: TOKEN, fetchImpl: f }); } catch (x) { e = x; }
  assert.strictEqual(e.code, "response");
});

/* ================= 3. 运行选择 ================= */
test("pickActiveRun / findNewRun", () => {
  const runs = [
    { id: 30, status: "in_progress" },
    { id: 29, status: "completed" },
  ];
  assert.strictEqual(UC.pickActiveRun(runs).id, 30);
  assert.strictEqual(UC.pickActiveRun([{ id: 29, status: "completed" }]), null);
  assert.strictEqual(UC.findNewRun(runs, 29).id, 30);
  assert.strictEqual(UC.findNewRun(runs, 30), null);
  assert.strictEqual(UC.findNewRun([{ id: 9 }, { id: 12 }], 0).id, 12);
});

/* ================= 4. 进度 / 阶段 / ETA ================= */
function stepsUpTo(nowSec, inProgressIdx, opts) {
  const names = [
    "Set up job", "Checkout", "Restore local SQLite cache",
    "Freshness gate (skip when today already refreshed; manual dispatch always runs)",
    "Setup Python", "Install dependencies", "Refresh data / score / build static site",
    "Mark refresh day (Beijing date)", "Upload Pages artifact",
  ];
  return names.map((nm, i) => {
    const s = { name: nm, status: i < inProgressIdx ? "completed" : i === inProgressIdx ? "in_progress" : "pending", conclusion: null };
    if (i < inProgressIdx) s.conclusion = "success";
    if (i === inProgressIdx) s.started_at = new Date((nowSec - (opts.elapsed || 0)) * 1000).toISOString();
    return s;
  });
}

test("computeProgress：queued → 0% · 排队中 · ETA 约为全流程", () => {
  const p = UC.computeProgress({ id: 1, status: "queued" }, [], Date.now());
  assert.strictEqual(p.percent, 0);
  assert.match(p.stage, /排队中/);
  assert.ok(p.etaSec > 1200);
  assert.strictEqual(p.done, false);
});

test("computeProgress：刷新长步骤进行 600s → 约 50% / 更新数据 / ETA≈688s", () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const jobs = [
    { name: "refresh", status: "in_progress", steps: stepsUpTo(nowSec, 6, { elapsed: 600 }).concat([
      { name: "Post Restore local SQLite cache", status: "pending" },
      { name: "Post Setup Python", status: "pending" },
      { name: "Post Checkout", status: "pending" },
      { name: "Complete job", status: "pending" },
    ]) },
    { name: "deploy", status: "queued", steps: [] },
  ];
  const p = UC.computeProgress({ id: 2, status: "in_progress" }, jobs, nowSec * 1000);
  assert.strictEqual(p.percent, 50);
  assert.match(p.stage, /更新行情/);
  assert.strictEqual(p.stageKey, "refresh");
  assert.ok(Math.abs(p.etaSec - 688) <= 3, "eta=" + p.etaSec);
  assert.strictEqual(UC.formatEta(p.etaSec), "约 11 分钟");
});

test("computeProgress：全部 refresh 步骤完成、待 deploy → 93% / ETA 15s", () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const steps = stepsUpTo(nowSec, 6, { elapsed: 100 }).map((s) => ({ ...s, status: "completed", conclusion: "success" }));
  const jobs = [
    { name: "refresh", status: "completed", conclusion: "success", steps },
    { name: "deploy", status: "queued", steps: [] },
  ];
  const p = UC.computeProgress({ id: 3, status: "in_progress" }, jobs, nowSec * 1000);
  assert.strictEqual(p.percent, 93);
  assert.strictEqual(p.etaSec, 15);
  assert.strictEqual(UC.formatEta(p.etaSec), "不到 1 分钟");
});

test("computeProgress：长步骤超时也不到 99%；单调夹紧", () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const jobs = [{ name: "refresh", status: "in_progress", steps: stepsUpTo(nowSec, 6, { elapsed: 5000 }) }, { name: "deploy", status: "queued", steps: [] }];
  const p = UC.computeProgress({ id: 4, status: "in_progress" }, jobs, nowSec * 1000);
  assert.strictEqual(p.percent, 85);
  assert.ok(p.percent < 99);
});

test("computeProgress：completed success → 100% 更新完成；failure → failed", () => {
  const ps = UC.computeProgress({ id: 5, status: "completed", conclusion: "success" }, [], Date.now());
  assert.strictEqual(ps.percent, 100);
  assert.strictEqual(ps.done, true);
  assert.strictEqual(ps.failed, false);
  const pf = UC.computeProgress({ id: 6, status: "completed", conclusion: "failure" }, [], Date.now());
  assert.strictEqual(pf.failed, true);
  assert.match(pf.stage, /更新失败（失败）/);
  assert.strictEqual(UC.conclusionLabel ? UC.conclusionLabel("timed_out") : "超时", "超时");
});

test("computeProgress：deploy 步骤在 deploy job 内单独映射", () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const refreshSteps = stepsUpTo(nowSec, 6, { elapsed: 100 }).map((s) => ({ ...s, status: "completed", conclusion: "success" }));
  const jobs = [
    { name: "refresh", status: "completed", conclusion: "success", steps: refreshSteps },
    { name: "deploy", status: "in_progress", steps: [
      { name: "Set up job", status: "completed", conclusion: "success" },
      { name: "Deploy to GitHub Pages", status: "in_progress", started_at: new Date((nowSec - 3) * 1000).toISOString() },
    ] },
  ];
  const pg = UC.computeProgress({ id: 7, status: "in_progress" }, jobs, nowSec * 1000);
  assert.strictEqual(pg.stageKey, "deploy");
  assert.ok(pg.percent >= 93 && pg.percent <= 99, "percent=" + pg.percent);
});

test("formatEta / formatDuration 边界", () => {
  assert.strictEqual(UC.formatEta(0), "即将完成");
  assert.strictEqual(UC.formatEta(20), "不到 1 分钟");
  assert.strictEqual(UC.formatEta(600), "约 10 分钟");
  assert.strictEqual(UC.formatEta(3900), "约 1 小时 5 分钟");
  assert.strictEqual(UC.formatDuration(75), "1 分 15 秒");
  assert.strictEqual(UC.formatDuration(3720), "1 小时 2 分");
});

/* ================= 5. 数据包解析 / 新旧判断 ================= */
test("parseBundleText：剥离 window.QUANT_DATA 前缀与分号", () => {
  const d = UC.parseBundleText('window.QUANT_DATA = {"meta":{"trade_date":"2026-12-28"}};\n');
  assert.strictEqual(d.meta.trade_date, "2026-12-28");
  assert.strictEqual(UC.parseBundleText("garbage"), null);
  assert.strictEqual(UC.parseBundleText(""), null);
});

test("isNewerBundle：按交易日 / generated_at 比较", () => {
  const a = makeData({ trade_date: "2026-12-28", generated_at: "2026-12-28 13:25:15" });
  const b = makeData({ trade_date: "2026-12-28", generated_at: "2026-12-28 13:30:00" });
  const c = makeData({ trade_date: "2026-12-29", generated_at: "2026-12-29 10:00:00" });
  assert.strictEqual(UC.isNewerBundle(a, b), true);
  assert.strictEqual(UC.isNewerBundle(a, a), false);
  assert.strictEqual(UC.isNewerBundle(b, a), false);
  assert.strictEqual(UC.isNewerBundle(a, c), true);
  assert.strictEqual(UC.isNewerBundle(null, a), true);
});

/* ================= 6. 差异汇总与七个功能影响 ================= */
test("summarizeUpdate：新交易日 → 7 个分区标签与内容正确", () => {
  const oldD = makeData({ trade_date: "2026-12-25", generated_at: "2026-12-25 10:00:00", bar_rows: 10280569 - 14837, bar_dates: 2424, scored_n: 5796, limit_up: 24, limit_down: 70, max_streak: 4, sectors_date: "2026-12-25", rotation_n: 1, deep_date: "2026-12-25", deep_rows: 148, deep_codes: 131, deep_grabbed: 8, ladder_boards: 8, monitor_date: "2026-12-25", candidates: 201, scanned: 5776, labels: { "强买": 32, "买": 574, "观望": 2681, "卖": 2061, "强卖": 421 }, bt_annual: 0.080, bt_excess: 0.065, bt_mdd: -0.3524, bt_end: "2026-12-25", paper_days: 139 });
  const newD = makeData({ trade_date: "2026-12-28", generated_at: "2026-12-28 13:25:15" });
  const s = UC.summarizeUpdate(oldD, newD);
  assert.strictEqual(s.trade_date_changed, true);
  assert.match(s.headline, /2026-12-25 → 2026-12-28/);
  assert.ok(s.items.length >= 10);
  const item = (k) => s.items.find((x) => x.k === k).v;
  assert.match(item("交易日"), /2026-12-25 → 2026-12-28（新增 1 个交易日/);
  assert.match(item("行情日线"), /较上次 \+14837 行/);
  assert.match(item("概念深度"), /2026-12-25 → 2026-12-28/);
  assert.match(item("离线模拟盘"), /139 → 140 日/);
  assert.strictEqual(s.tabs.length, 7);
  const tab = (k) => s.tabs.find((x) => x.key === k);
  assert.deepStrictEqual(s.tabs.map((x) => x.key), ["tab-1", "tab-2", "tab-3", "tab-4", "tab-5", "tab-6", "tab-7"]);
  assert.strictEqual(tab("tab-1").tag, "新增");
  assert.match(tab("tab-1").text, /新增 2026-12-28 交易日打分：参与 5798 只（\+2）/);
  assert.strictEqual(tab("tab-2").tag, "新增");
  assert.match(tab("tab-2").text, /涨停 44 \/ 跌停 42/);
  assert.strictEqual(tab("tab-3").tag, "新增");
  assert.match(tab("tab-3").text, /新增 2026-12-28 一根 K 线并重算买卖点/);
  assert.match(tab("tab-3").text, /强买 46（\+14）/);
  assert.strictEqual(tab("tab-4").tag, "变化");
  assert.match(tab("tab-4").text, /年化 \+8\.0% → \+8\.7%/);
  assert.match(tab("tab-4").text, /超额 \+6\.5% → \+7\.1%/);
  assert.strictEqual(tab("tab-5").tag, "新增");
  assert.match(tab("tab-5").text, /候选池 223 只/);
  assert.strictEqual(tab("tab-6").tag, "变化");
  assert.match(tab("tab-6").text, /窗口 139 → 140 日/);
  assert.strictEqual(tab("tab-7").tag, "变化");
  assert.match(tab("tab-7").text, /按 2026-12-28 重建：重点概念 12 个、成功 9 个/);
});

test("summarizeUpdate：同一交易日重算 → 标签为 变化，标题提示未变", () => {
  const oldD = makeData({ trade_date: "2026-12-28", generated_at: "2026-12-28 13:25:15", scored_n: 5798 });
  const newD = makeData({ trade_date: "2026-12-28", generated_at: "2026-12-28 14:00:00", scored_n: 5799 });
  const s = UC.summarizeUpdate(oldD, newD);
  assert.strictEqual(s.trade_date_changed, false);
  assert.match(s.headline, /未变/);
  assert.strictEqual(s.tabs.find((x) => x.key === "tab-1").tag, "变化");
  assert.match(s.tabs.find((x) => x.key === "tab-1").text, /无新增交易日（2026-12-28）/);
  assert.strictEqual(s.tabs.find((x) => x.key === "tab-2").tag, "变化");
  assert.strictEqual(s.tabs.find((x) => x.key === "tab-3").tag, "变化");
});

test("summarizeUpdate：模块滞后/缺失 → 需关注", () => {
  const oldD = makeData({ trade_date: "2026-12-25" });
  const newD = makeData({
    trade_date: "2026-12-28",
    monitor_date: "2026-12-25",
    deep_date: "2026-12-25",
    sectors: null,
  });
  const s = UC.summarizeUpdate(oldD, newD);
  const tab = (k) => s.tabs.find((x) => x.key === k);
  assert.strictEqual(tab("tab-2").tag, "需关注");
  assert.match(tab("tab-2").text, /概念板块快照缺失/);
  assert.strictEqual(tab("tab-5").tag, "需关注");
  assert.match(tab("tab-5").text, /未跟上交易日 2026-12-28/);
  assert.strictEqual(tab("tab-7").tag, "需关注");
  assert.match(tab("tab-7").text, /仍为 2026-12-25/);
});

test("summarizeUpdate：signals / backtest / paper 缺失 → 需关注", () => {
  const oldD = makeData({ trade_date: "2026-12-25" });
  const newD = makeData({ trade_date: "2026-12-28", signals: null, backtest: null, paper: null });
  const s = UC.summarizeUpdate(oldD, newD);
  const tab = (k) => s.tabs.find((x) => x.key === k);
  assert.strictEqual(tab("tab-3").tag, "需关注");
  assert.strictEqual(tab("tab-4").tag, "需关注");
  assert.strictEqual(tab("tab-6").tag, "需关注");
});

test("summarizeUpdate：概念深度全部抓取失败 → Tab7 需关注；板块滞后 → Tab2 需关注", () => {
  const oldD = makeData({ trade_date: "2026-12-25" });
  const newD = makeData({ trade_date: "2026-12-28", deep_grabbed: 0, deep_rows: 0, sectors_date: "2026-12-25" });
  const s = UC.summarizeUpdate(oldD, newD);
  const tab = (k) => s.tabs.find((x) => x.key === k);
  assert.strictEqual(tab("tab-2").tag, "需关注");
  assert.match(tab("tab-2").text, /概念快照日期为 2026-12-25/);
  assert.strictEqual(tab("tab-7").tag, "需关注");
});

test("snapshot：兼容空对象 / 缺失字段不抛错", () => {
  const sn = UC.snapshot({});
  assert.strictEqual(sn.trade_date, "");
  assert.strictEqual(sn.scored_n, 0);
  assert.strictEqual(sn.cov_complete, null);
  const s = UC.summarizeUpdate({}, {});
  assert.strictEqual(s.tabs.length, 7);
  assert.ok(s.tabs.every((t) => t.tag === "需关注"));
});

test("summarizeUpdate：展示本次股票覆盖率（完整）与北京时间标注", () => {
  const oldD = makeData({ trade_date: "2026-12-28" });
  const newD = makeData({
    trade_date: "2026-12-29",
    generated_at: "2026-12-29 19:05:00",
    coverage_gate: {
      status: "complete",
      complete: true,
      data_incomplete: false,
      min_required: 0.9,
      effective: {
        trade_date: "2026-12-29", stock_total: 4424, stock_with_bar: 4424, stock_ratio: 1,
        etf_total: 1469, etf_with_bar: 1469, etf_ratio: 1, complete: true, ratio: 1,
      },
      pending: null,
    },
  });
  const s = UC.summarizeUpdate(oldD, newD);
  const item = (k) => s.items.find((x) => x.k === k).v;
  assert.match(item("股票覆盖率"), /股票 4424\/4424（100\.0%，门槛 90\.0%）/);
  assert.match(item("股票覆盖率"), /ETF 1469\/1469（100\.0%）/);
  assert.match(item("股票覆盖率"), /当日行情覆盖率达标，数据完整/);
  assert.ok(s.sub.indexOf("（北京时间）") > 0);
});

test("summarizeUpdate：当日数据未齐回退上一交易日 → 覆盖率行与交易日行标注", () => {
  const oldD = makeData({ trade_date: "2026-12-28" });
  const newD = makeData({
    trade_date: "2026-12-28",
    coverage_gate: {
      status: "incomplete_fallback",
      complete: false,
      data_incomplete: true,
      min_required: 0.9,
      effective: {
        trade_date: "2026-12-28", stock_total: 4424, stock_with_bar: 4424, stock_ratio: 1,
        etf_total: 1469, etf_with_bar: 1469, etf_ratio: 1, complete: true, ratio: 1,
      },
      pending: {
        trade_date: "2026-12-29", stock_total: 4424, stock_with_bar: 185, stock_ratio: 0.042,
        etf_total: 1469, etf_with_bar: 1281, etf_ratio: 0.872, complete: false,
      },
    },
  });
  const s = UC.summarizeUpdate(oldD, newD);
  const item = (k) => s.items.find((x) => x.k === k).v;
  assert.match(item("交易日"), /2026-12-29 行情未齐（股票 185\/4424，4\.2%）/);
  assert.match(item("交易日"), /本次已回退该完整交易日/);
  assert.match(item("股票覆盖率"), /股票 4424\/4424（100\.0%，门槛 90\.0%）/);
  assert.match(item("股票覆盖率"), /当日数据未齐，已回退上一完整交易日/);
});

/* ================= 7. 点击更新前守卫（最新数据确认 / 时段提示） ================= */
function guardData(trade, opt) {
  const o = opt || {};
  const meta = {
    generated_at: "2026-12-29 19:42:52",
    trade_date: trade,
    trade_calendar: o.calendar,
    coverage: {
      coverage_gate: o.gate || {
        complete: true, data_incomplete: false,
        effective: { trade_date: trade, stock_total: 4424, stock_with_bar: 4420, stock_ratio: 0.9991, etf_total: 1469, etf_with_bar: 1463, etf_ratio: 0.9959 },
      },
    },
  };
  return { meta };
}

test("latestExpectedTradeDate：北京时间 15:30 切换 / 交易日历节假日 / 周末", () => {
  const cal = ["2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29", "2026-12-31"];
  // UTC 02:00 = 北京 10:00（盘中）→ 上一交易日
  let r = UC.latestExpectedTradeDate(Date.UTC(2026, 11, 29, 2, 0), cal);
  assert.strictEqual(r.date, "2026-12-28");
  assert.strictEqual(r.isTradingDay, true);
  assert.strictEqual(r.clock.hhmm, "10:00");
  // UTC 08:00 = 北京 16:00（已收盘）→ 当日
  r = UC.latestExpectedTradeDate(Date.UTC(2026, 11, 29, 8, 0), cal);
  assert.strictEqual(r.date, "2026-12-29");
  // 12-30 不在日历（休市）→ 12-29
  r = UC.latestExpectedTradeDate(Date.UTC(2026, 11, 30, 12, 0), cal);
  assert.strictEqual(r.date, "2026-12-29");
  assert.strictEqual(r.isTradingDay, false);
  // 无日历：周六北京 12:00 → 周五
  r = UC.latestExpectedTradeDate(Date.UTC(2026, 11, 26, 4, 0), null);
  assert.strictEqual(r.date, "2026-12-25");
  assert.strictEqual(r.isTradingDay, false);
});

test("updateGuard：交易日 18:30 后且数据已最新 → 弹出“已经是最新数据”确认", () => {
  const now = Date.UTC(2026, 11, 29, 12, 0); // 北京 20:00
  const g = UC.updateGuard(now, guardData("2026-12-29", { calendar: ["2026-12-28", "2026-12-29"] }));
  assert.strictEqual(g.needConfirm, true);
  assert.strictEqual(g.kind, "latest");
  assert.match(g.title, /当前已是最新数据/);
  assert.match(g.message, /当前数据已经是最新的一天数据了/);
  assert.match(g.message, /4420\/4424（99\.9%）/);
  assert.match(g.message, /确定还要重新更新吗/);
});

test("updateGuard：交易日 20:00 但数据还是旧一天 → 直接进入更新（不确认）", () => {
  const now = Date.UTC(2026, 11, 29, 12, 0);
  const g = UC.updateGuard(now, guardData("2026-12-28", { calendar: ["2026-12-28", "2026-12-29"] }));
  assert.strictEqual(g.needConfirm, false);
  assert.strictEqual(g.kind, "");
  assert.strictEqual(g.isLatest, false);
});

test("updateGuard：盘中 10:00 且数据已是上一交易日 → 提示已最新并建议 18:30 后再更新", () => {
  const now = Date.UTC(2026, 11, 29, 2, 0); // 北京 10:00
  const g = UC.updateGuard(now, guardData("2026-12-28", { calendar: ["2026-12-28", "2026-12-29"] }));
  assert.strictEqual(g.needConfirm, true);
  assert.strictEqual(g.kind, "latest_timing");
  assert.match(g.title, /当前已是最新数据 · 建议 18:30 后再更新/);
  assert.match(g.message, /当前数据已经是最新的一天数据了/);
  assert.match(g.message, /盘中\/尚未收盘（北京时间 10:00）/);
  assert.match(g.message, /建议 18:30 后再更新/);
});

test("updateGuard：盘中/收盘后未到 18:30 且数据落后 → 提示建议 18:30 后再更新", () => {
  const cal = ["2026-12-25", "2026-12-28", "2026-12-29"];
  const g1 = UC.updateGuard(Date.UTC(2026, 11, 29, 2, 0), guardData("2026-12-25", { calendar: cal }));
  assert.strictEqual(g1.needConfirm, true);
  assert.strictEqual(g1.kind, "timing");
  assert.match(g1.title, /建议 18:30 后再更新/);
  assert.match(g1.message, /盘中\/尚未收盘（北京时间 10:00）/);
  const g2 = UC.updateGuard(Date.UTC(2026, 11, 29, 8, 0), guardData("2026-12-28", { calendar: cal })); // 北京 16:00
  assert.strictEqual(g2.needConfirm, true);
  assert.strictEqual(g2.kind, "timing");
  assert.match(g2.message, /收盘后数据陆续更新中（北京时间 16:00）/);
  assert.match(g2.message, /建议 18:30 后再更新/);
});

test("updateGuard：非交易日 → 数据已最新提示最新；数据落后提示非交易日建议交易日 18:30 后", () => {
  const cal = ["2026-12-24", "2026-12-25", "2026-12-28"];
  const sat = Date.UTC(2026, 11, 26, 4, 0); // 北京 12-26 周六 12:00
  const g1 = UC.updateGuard(sat, guardData("2026-12-25", { calendar: cal }));
  assert.strictEqual(g1.needConfirm, true);
  assert.strictEqual(g1.kind, "latest");
  assert.match(g1.message, /今日为非交易日/);
  assert.match(g1.message, /当前数据已经是最新的一天数据了/);
  const g2 = UC.updateGuard(sat, guardData("2026-12-24", { calendar: cal }));
  assert.strictEqual(g2.needConfirm, true);
  assert.strictEqual(g2.kind, "timing");
  assert.match(g2.title, /非交易日 · 建议交易日 18:30 后再更新/);
  assert.match(g2.message, /今日为非交易日/);
});

test("updateGuard：数据不完整（gate.data_incomplete）不算最新；18:30 后直接更新", () => {
  const now = Date.UTC(2026, 11, 29, 12, 0);
  const g = UC.updateGuard(now, guardData("2026-12-28", {
    calendar: ["2026-12-28", "2026-12-29"],
    gate: {
      complete: false, data_incomplete: true,
      effective: { trade_date: "2026-12-28", stock_total: 4424, stock_with_bar: 4424, stock_ratio: 1 },
      pending: { trade_date: "2026-12-29", stock_total: 4424, stock_with_bar: 185, stock_ratio: 0.042 },
    },
  }));
  assert.strictEqual(g.needConfirm, false);
  assert.strictEqual(g.isLatest, false);
});

(async () => {
  for (const [name, fn] of tests) {
    try {
      await fn();
      passed += 1;
      console.log("ok -", name);
    } catch (e) {
      console.error("FAIL -", name);
      console.error(e && e.stack ? e.stack : e);
      process.exit(1);
    }
  }
  console.log(`\n${passed} tests passed (update.js)`);
})();
