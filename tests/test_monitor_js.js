/* Tab5 盘后监控规则引擎单元测试（node tests/test_monitor_js.js）
 * 覆盖：状态归一化、清单增删、规则开关/阈值、8 条规则命中边界、同天去重、跨天新增、
 *      全候选扫描、已读/清空、告警上限裁剪。
 */
const assert = require("assert");
const M = require("../web/assets/monitor.js");

const PAYLOAD = {
  date: "2026-12-25",
  candidates: [
    // 甲：涨停(估) 2 连板 + 放量 2.5x + 信号转强 观望→强买
    { c: "000001", n: "甲股份", b: "main", cl: 11.0, pc: 10.0, am: 3.2, amr: 2.5, r5: 12.0, lab: 2, tier: "强买", pt: "观望", chg: true, net: 21.0, lu: 1, ld: 0, br: 0, st: 2, src: ["观察池", "涨停"], tags: ["2连板", "放量 2.5x"] },
    // 乙：炸板(估)，非观察池，无信号档位
    { c: "000002", n: "乙科技", b: "main", cl: 10.5, pc: 5.0, am: 1.0, amr: 1.0, r5: 3.0, lab: null, tier: null, pt: null, chg: null, net: null, lu: 0, ld: 0, br: 1, st: null, src: ["炸板"], tags: ["炸板 高+10.0%/收+5.0%"] },
    // 丙：跌停(估) + 放量 3.0x + 信号转弱 卖→强卖
    { c: "000003", n: "丙实业", b: "chinext", cl: 8.0, pc: -10.0, am: 0.8, amr: 3.0, r5: -14.0, lab: -2, tier: "强卖", pt: "卖", chg: true, net: -25.0, lu: 0, ld: 1, br: 0, st: null, src: ["观察池", "跌停", "放量"], tags: ["跌停"] },
  ],
};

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

test("normalizeState：空/坏输入回退默认值，非法字段被清理", () => {
  let s = M.normalizeState(null);
  assert.deepStrictEqual(s.watchlist, []);
  assert.strictEqual(s.rules.volume_surge, true);
  assert.strictEqual(s.rules.limit_down, false);
  assert.strictEqual(s.params.volume_surge_ratio, 2.0);
  s = M.normalizeState("{bad json");
  assert.deepStrictEqual(s.watchlist, []);
  s = M.normalizeState({
    watchlist: ["000001", "000001", "abc", "12345", "000002", 123456],
    rules: { limit_down: true, nope: true },
    params: { volume_surge_ratio: 99, pct_threshold: -5 },
    alerts: [{ id: "d|000001|limit_up", date: "d", code: "000001", rule: "limit_up", detail: "x", read: false }, null, { id: "d|000001|limit_up" }, { foo: 1 }],
  });
  assert.deepStrictEqual(s.watchlist, ["000001", "000002", "123456"]);
  assert.strictEqual(s.rules.limit_down, true);
  assert.strictEqual(s.rules.limit_up, true);
  assert.strictEqual(s.params.volume_surge_ratio, 20);
  assert.strictEqual(s.params.pct_threshold, 0.5);
  assert.strictEqual(s.alerts.length, 1);
  assert.strictEqual(s.alerts[0].id, "d|000001|limit_up");
});

test("addWatch / removeWatch / setRule / setParam", () => {
  let s = M.createState();
  let r = M.addWatch(s, "000001");
  assert.strictEqual(r.added, true);
  s = r.state;
  r = M.addWatch(s, "000001");
  assert.strictEqual(r.added, false);
  assert.ok(r.error.indexOf("已在") >= 0);
  r = M.addWatch(s, "abc");
  assert.strictEqual(r.added, false);
  s = M.removeWatch(s, "000001");
  assert.deepStrictEqual(s.watchlist, []);
  s = M.setRule(s, "pct_up", true);
  assert.strictEqual(s.rules.pct_up, true);
  s = M.setRule(s, "not_a_rule", true);
  assert.strictEqual(s.rules.not_a_rule, undefined);
  s = M.setParam(s, "volume_surge_ratio", "3.5");
  assert.strictEqual(s.params.volume_surge_ratio, 3.5);
  s = M.setParam(s, "pct_threshold", 7);
  assert.strictEqual(s.params.pct_threshold, 7);
  // 上限
  let full = M.createState();
  for (let i = 0; i < M.WATCH_LIMIT; i += 1) {
    full = M.addWatch(full, String(600000 + i)).state;
  }
  assert.strictEqual(full.watchlist.length, M.WATCH_LIMIT);
  const over = M.addWatch(full, "000999");
  assert.strictEqual(over.added, false);
  assert.ok(over.error.indexOf("上限") >= 0);
});

test("ruleHit：8 条规则命中与边界", () => {
  const [a, b, c] = PAYLOAD.candidates;
  const p = M.DEFAULT_PARAMS;
  assert.ok(M.ruleHit(a, "limit_up", p));
  assert.strictEqual(M.ruleHit(a, "limit_up", p).value, 2);
  assert.ok(M.ruleHit({ c: "x", lu: 1, st: 1 }, "limit_up", p).detail.indexOf("首板") >= 0);
  assert.strictEqual(M.ruleHit(a, "limit_down", p), null);
  assert.ok(M.ruleHit(b, "broken", p));
  assert.ok(M.ruleHit(c, "limit_down", p));
  assert.ok(M.ruleHit(a, "volume_surge", p));
  assert.ok(M.ruleHit({ c: "y", amr: 2.0 }, "volume_surge", p), "等于阈值应命中");
  assert.strictEqual(M.ruleHit({ c: "y", amr: 1.999 }, "volume_surge", p), null);
  assert.strictEqual(M.ruleHit(a, "volume_surge", { volume_surge_ratio: 3.0, pct_threshold: 5 }), null);
  assert.ok(M.ruleHit(a, "pct_up", { volume_surge_ratio: 2, pct_threshold: 10.0 }), "等于阈值应命中");
  assert.strictEqual(M.ruleHit(a, "pct_up", { volume_surge_ratio: 2, pct_threshold: 10.5 }), null);
  assert.ok(M.ruleHit(c, "pct_down", { volume_surge_ratio: 2, pct_threshold: 10.0 }));
  assert.ok(M.ruleHit({ c: "z", chg: true, tier: "强买", pt: "买" }, "new_buy", p), "买→强买属于买档加强，应命中");
  assert.strictEqual(M.ruleHit({ c: "z", chg: true, tier: "买", pt: "强买" }, "new_buy", p), null, "强买→买属于减弱，不算转强");
  assert.ok(M.ruleHit(a, "new_buy", p));
  assert.strictEqual(M.ruleHit({ c: "z", chg: false, tier: "强买", pt: "观望" }, "new_buy", p), null);
  assert.strictEqual(M.ruleHit({ c: "z", chg: true, tier: "买", pt: "强买" }, "new_buy", p), null, "买→强买同属买档不算新进");
  assert.ok(M.ruleHit(c, "new_sell", p));
  assert.strictEqual(M.ruleHit(b, "new_sell", p), null, "无信号档位不命中");
});

test("evaluate：监控清单命中、同天去重、跨天新增", () => {
  let s = M.createState();
  ["000001", "000002", "000003"].forEach((c) => { s = M.addWatch(s, c).state; });
  // 默认规则：limit_up / broken / volume_surge / new_buy / new_sell 开启
  // 甲：limit_up + volume_surge + new_buy = 3；乙：broken = 1；丙：volume_surge + new_sell = 2（limit_down 默认关）
  const r1 = M.evaluate(s, PAYLOAD, { now: "2026-12-27T10:00:00Z" });
  assert.strictEqual(r1.newAlerts.length, 6);
  assert.strictEqual(r1.hits.length, 6);
  assert.strictEqual(r1.state.alerts.length, 6);
  assert.ok(r1.newAlerts.every((x) => x.date === "2026-12-25" && x.read === false && x.ts === "2026-12-27T10:00:00Z"));
  assert.ok(r1.newAlerts.some((x) => x.id === "2026-12-25|000001|limit_up"));
  assert.ok(r1.newAlerts.some((x) => x.id === "2026-12-25|000003|new_sell"));
  // 同日重复评估：不新增
  const r2 = M.evaluate(r1.state, PAYLOAD, { now: "2026-12-27T11:00:00Z" });
  assert.strictEqual(r2.newAlerts.length, 0);
  assert.strictEqual(r2.hits.length, 6);
  assert.strictEqual(r2.state.alerts.length, 6);
  // 次日评估：同规则重新生成
  const r3 = M.evaluate(r2.state, Object.assign({}, PAYLOAD, { date: "2026-12-26" }));
  assert.strictEqual(r3.newAlerts.length, 6);
  assert.strictEqual(r3.state.alerts.length, 12);
  assert.strictEqual(r3.state.last_eval_date, "2026-12-26");
});

test("evaluate：未在清单不生成；规则开关与阈值生效；无 watchlist 无告警", () => {
  let s = M.createState();
  s = M.addWatch(s, "000002").state; // 只有乙（炸板）
  let r = M.evaluate(s, PAYLOAD);
  assert.strictEqual(r.newAlerts.length, 1);
  assert.strictEqual(r.newAlerts[0].rule, "broken");
  // 关掉 broken 后同日不再算命中（已存告警保留）
  s = M.setRule(r.state, "broken", false);
  r = M.evaluate(s, PAYLOAD);
  assert.strictEqual(r.hits.length, 0);
  assert.strictEqual(r.state.alerts.length, 1);
  // 开 pct_up + 阈值 5 → 甲 10% 命中；阈值 11 → 不命中
  let s2 = M.createState();
  s2 = M.addWatch(s2, "000001").state;
  s2 = M.setRule(s2, "pct_up", true);
  r = M.evaluate(s2, PAYLOAD);
  assert.ok(r.newAlerts.some((x) => x.rule === "pct_up"));
  r = M.evaluate(M.setParam(r.state, "pct_threshold", 11), PAYLOAD);
  assert.ok(!r.hits.some((x) => x.rule === "pct_up"));
  // 空清单
  const empty = M.evaluate(M.createState(), PAYLOAD);
  assert.strictEqual(empty.newAlerts.length, 0);
  assert.strictEqual(empty.hits.length, 0);
});

test("marketScan：对全部候选扫描，不受监控清单限制", () => {
  const all = M.marketScan(PAYLOAD, M.DEFAULT_RULES, M.DEFAULT_PARAMS);
  // 甲 3（limit_up/volume_surge/new_buy）+ 乙 1（broken）+ 丙 2（volume_surge/new_sell）= 6
  assert.strictEqual(all.length, 6);
  const byRule = {};
  all.forEach((x) => { byRule[x.rule] = (byRule[x.rule] || 0) + 1; });
  assert.deepStrictEqual(byRule, { limit_up: 1, broken: 1, volume_surge: 2, new_buy: 1, new_sell: 1 });
  // 只开涨幅规则（阈值 6%：甲 +10% 命中，乙 +5% 不命中）
  const onlyUp = M.marketScan(PAYLOAD, { pct_up: true }, { volume_surge_ratio: 2, pct_threshold: 6 });
  assert.strictEqual(onlyUp.length, 1);
  assert.strictEqual(onlyUp[0].code, "000001");
  assert.strictEqual(onlyUp[0].rule_label, "涨幅超阈值");
});

test("已读 / 清空 / 告警上限裁剪", () => {
  let s = M.createState();
  s = M.addWatch(s, "000002").state;
  let r = M.evaluate(s, PAYLOAD);
  s = M.markAllRead(r.state);
  assert.ok(s.alerts.every((a) => a.read));
  s = M.clearAlerts(s, "2026-12-25");
  assert.strictEqual(s.alerts.length, 0);
  assert.strictEqual(s.last_eval_date, "2026-12-25");
  // 清空后同日重新评估：仍会按当前清单/规则重新生成（app.js 用 last_eval_date 控制自动评估时机）
  s = M.clearAlerts(r.state);
  assert.strictEqual(s.alerts.length, 0);
  assert.strictEqual(s.last_eval_date, r.state.last_eval_date);
  // 250 个交易日循环：最多保留 ALERT_LIMIT 条
  let st = r.state;
  for (let i = 0; i < 250; i += 1) {
    const day = "2027-" + String(Math.floor(i / 28) + 1).padStart(2, "0") + "-" + String((i % 28) + 1).padStart(2, "0");
    st = M.evaluate(st, Object.assign({}, PAYLOAD, { date: day })).state;
  }
  assert.strictEqual(st.alerts.length, M.ALERT_LIMIT);
  assert.strictEqual(st.alerts[0].date, "2027-09-26");
});

test("alertId 格式与规则定义完整", () => {
  assert.strictEqual(M.alertId("2026-12-25", "000001", "limit_up"), "2026-12-25|000001|limit_up");
  const keys = M.RULE_DEFS.map((d) => d.key);
  assert.deepStrictEqual(keys, ["limit_up", "limit_down", "broken", "volume_surge", "pct_up", "pct_down", "new_buy", "new_sell"]);
  assert.ok(M.RULE_DEFS.every((d) => d.label && d.desc));
});

console.log(`\n${passed} tests passed (monitor.js)`);
