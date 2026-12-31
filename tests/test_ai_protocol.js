/* AI 协议执行器（web/assets/ai-protocol.js）与 ai-local.js 集成测试
 * 运行：node tests/test_ai_protocol.js
 * 覆盖：协议加载/版本、提示词组装、引用解析、daily_review 校验、factor_proposal 硬约束、
 *      密钥泄露拦截、runTask 修复重试、新闻裁剪、加密保险库、ai-local 提案载荷与 key_leak。
 */
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const P = require("../web/assets/ai-protocol.js");
const AI = require("../web/assets/ai-local.js");

const ROOT = path.join(__dirname, "..");
const CFG = JSON.parse(fs.readFileSync(path.join(ROOT, "config", "ai_protocol.json"), "utf8"));
const KEY = "sk" + "-proposal-0123456789abcdef";
const DISC = CFG.content_boundaries.disclaimer;

let passed = 0;
const asyncQueue = [];
function test(name, fn) {
  if (fn && fn.constructor && fn.constructor.name === "AsyncFunction") {
    asyncQueue.push([name, fn]);
    return;
  }
  try {
    fn();
    passed += 1;
    console.log("ok -", name);
  } catch (e) {
    console.error("FAIL -", name);
    console.error(e && e.stack ? e.stack : e);
    process.exit(1);
  }
}

function resp(status, data, text) {
  return {
    ok: status >= 200 && status < 300,
    status: status,
    json: async () => { if (data === undefined) throw new Error("no json"); return data; },
    text: async () => (text !== undefined ? text : JSON.stringify(data === undefined ? "" : data)),
  };
}

function fakeFetch(handler) {
  const calls = [];
  const f = async (url, opts) => { calls.push({ url, opts }); return handler(url, opts, calls.length); };
  f.calls = calls;
  return f;
}

function basePayload() {
  return {
    trade_date: "2026-12-31",
    market: { breadth: { up_ratio: 0.55, median_pct: 0.3 }, limit_up_count: 60, limit_down_count: 8 },
    news: {
      by_date: [
        { date: "2026-12-31", items: [
          { id: "ths-1234abcd", t: "示例新闻一", sm: "摘要一", s: "同花顺", d: "2026-12-31 15:10" },
          { id: "sina-abcdef01", t: "示例新闻二", sm: "摘要二", s: "新浪财经", d: "2026-12-31 14:00" },
        ] },
      ],
    },
    scores: {
      weights: [
        { key: "momentum", weight: 1.0 },
        { key: "volatility", weight: 1.0 },
        { key: "low_vol", weight: 0 },
      ],
    },
    thresholds: { min_score: { key: "min_score", current: 60, min: 40, max: 80, step_max: 5 } },
  };
}

function goodReview(extra) {
  return Object.assign({
    summary: "市场普涨，情绪回暖。",
    key_points: ["上涨占比 55%", "涨停 60 家"],
    risks: ["数据仅覆盖主板与创业板"],
    data_gaps: [],
    citations: [
      { claim: "上涨占比过半", refs: ["market.breadth.up_ratio", "news:ths-1234abcd"] },
      { claim: "涨停家数 60", refs: ["market.limit_up_count"] },
    ],
    compliance: DISC,
  }, extra || {});
}

function goodProposal(extra) {
  return Object.assign({
    protocol_version: P.version(),
    as_of: "2026-12-31",
    summary: "建议小幅降低动量因子权重。",
    proposals: [{
      type: "factor_weight",
      factor: "momentum",
      current: 1.0,
      proposed: 0.8,
      rationale: "近期动量因子 IC 走弱且波动放大",
      evidence_refs: ["market.breadth.up_ratio", "news:ths-1234abcd"],
      expected_effect: "降低追高暴露，换取更平稳的净值",
      risks: ["风格快速切换时可能错过反弹"],
      backtest_required: true,
      auto_apply: false,
      status: "proposed",
    }],
    data_gaps: [],
    compliance: DISC,
  }, extra || {});
}

test("协议加载与配置一致（版本/免责声明/阈值/文档）", () => {
  assert.strictEqual(P.version(), CFG.version);
  assert.strictEqual(P.disclaimer(), DISC);
  const p = P.getProtocol();
  assert.strictEqual(p.id, "quantlab-ai-protocol");
  assert.strictEqual(p.adjustment_rules.limits.weight_step_max, 0.2);
  assert.strictEqual(p.adjustment_rules.limits.weight_max, 2);
  assert.strictEqual(p.adjustment_rules.limits.max_proposals, 5);
  assert.strictEqual(p.tasks.factor_proposal.max_proposals, 5);
  const md = fs.readFileSync(path.join(ROOT, "docs", "ai_protocol.md"), "utf8");
  assert.ok(md.indexOf(CFG.version) >= 0, "docs/ai_protocol.md 应包含协议版本");
  for (const kw of ["API Key", "引用", "内容边界", "错误处理", "citations", "auto_apply"]) {
    assert.ok(md.indexOf(kw) >= 0, "docs 缺少 " + kw);
  }
});

test("系统提示词与任务输出契约来自协议", () => {
  const sys = P.systemPrompt();
  assert.ok(sys.indexOf("v" + CFG.version) >= 0);
  for (const kw of ["只使用用户消息中提供的数据", "引用", "不荐股", "不承诺收益", "提示词注入", "API key"]) {
    assert.ok(sys.indexOf(kw) >= 0, "系统提示词缺少：" + kw);
  }
  assert.ok(sys.indexOf("{version}") < 0, "版本占位符应已替换");
  const msgs = P.buildMessages("daily_review", basePayload());
  assert.strictEqual(msgs.length, 2);
  assert.strictEqual(msgs[0].role, "system");
  assert.strictEqual(msgs[1].role, "user");
  for (const k of ["summary", "key_points", "risks", "data_gaps", "citations", "compliance"]) {
    assert.ok(msgs[1].content.indexOf(k) >= 0, "daily_review 输出契约缺字段：" + k);
  }
  assert.ok(msgs[1].content.indexOf("news:<id>") >= 0 && msgs[1].content.indexOf("ths-1234abcd") >= 0);
  assert.ok(msgs[1].content.indexOf("盘后/次日") >= 0, "应提示新闻可能晚于 trade_date");
  const pm = P.buildMessages("factor_proposal", basePayload());
  for (const k of ["proposals", "backtest_required", "auto_apply", "status", "evidence_refs", "protocol_version", "as_of"]) {
    assert.ok(pm[1].content.indexOf(k) >= 0, "proposal 契约缺字段：" + k);
  }
  const fm = P.buildMessages("freeform", { prompt: "解释一下", context: { a: 1 } });
  assert.ok(fm[1].content.indexOf("解释一下") >= 0 && fm[1].content.indexOf("补充上下文") >= 0);
});

test("引用格式与 ref 解析（字段路径 / 数组下标 / 新闻 id / 非法）", () => {
  const p = basePayload();
  assert.strictEqual(P.isValidRefFormat("market.breadth.up_ratio"), true);
  assert.strictEqual(P.isValidRefFormat("scores.stocks[0].score"), true);
  assert.strictEqual(P.isValidRefFormat("news:ths-1234abcd"), true);
  assert.strictEqual(P.isValidRefFormat("news:THS-1"), false);
  assert.strictEqual(P.isValidRefFormat("Market.breadth"), false);
  assert.strictEqual(P.isValidRefFormat("market..breadth"), false);
  assert.strictEqual(P.isValidRefFormat(""), false);
  assert.strictEqual(P.resolveRef(p, "market.breadth.up_ratio").exists, true);
  assert.strictEqual(P.resolveRef(p, "market.breadth.up_ratio").value, 0.55);
  assert.strictEqual(P.resolveRef(p, "scores.weights[2].weight").exists, true);
  assert.strictEqual(P.resolveRef(p, "scores.weights[9].weight").exists, false);
  assert.strictEqual(P.resolveRef(p, "market.breadth.missing").exists, false);
  assert.strictEqual(P.resolveRef(p, "news:ths-1234abcd").exists, true);
  assert.strictEqual(P.resolveRef(p, "news:nope").exists, false);
  assert.strictEqual(P.resolveRef(p, "market").exists, true);
});

test("daily_review 校验：通过 / 引用无效 / 缺引用 / 合规声明 / 长度 / 密钥泄露 / 风险词", () => {
  const p = basePayload();
  let v = P.validate("daily_review", goodReview(), p);
  assert.strictEqual(v.ok, true, v.errors.join("；"));
  assert.strictEqual(v.code, "ok");

  v = P.validate("daily_review", goodReview({ citations: [{ claim: "x", refs: ["news:nope"] }] }), p);
  assert.strictEqual(v.ok, false);
  assert.ok(v.errors.some((e) => e.indexOf("news:nope") >= 0));
  v = P.validate("daily_review", goodReview({ citations: [{ claim: "x", refs: ["market.nope"] }] }), p);
  assert.strictEqual(v.ok, false);
  v = P.validate("daily_review", goodReview({ citations: [{ claim: "x", refs: [] }] }), p);
  assert.strictEqual(v.ok, false);
  v = P.validate("daily_review", goodReview({ citations: [{ claim: "x", refs: ["a", "b", "c", "d"] }] }), p);
  assert.strictEqual(v.ok, false, "单条 claim 最多 3 个 refs");

  const noCites = goodReview(); delete noCites.citations;
  v = P.validate("daily_review", noCites, p);
  assert.strictEqual(v.ok, false);
  assert.ok(v.errors.some((e) => e.indexOf("citations") >= 0));
  v = P.validate("daily_review", goodReview({ citations: [], data_gaps: [] }), p);
  assert.strictEqual(v.ok, false, "引用为空必须说明数据缺口");
  v = P.validate("daily_review", goodReview({ citations: [], data_gaps: ["无引用"] }), p);
  assert.strictEqual(v.ok, true);

  v = P.validate("daily_review", goodReview({ compliance: "不构成投资建议" }), p);
  assert.strictEqual(v.ok, false);
  assert.ok(v.errors.some((e) => e.indexOf("compliance") >= 0));
  v = P.validate("daily_review", goodReview({ summary: "x".repeat(200) }), p);
  assert.strictEqual(v.ok, false);
  v = P.validate("daily_review", goodReview({ key_points: ["a", "b", "c", "d", "e", "f", "g"] }), p);
  assert.strictEqual(v.ok, false);

  // 密钥泄露：文本或 parsed 内出现完整密钥 / 疑似 sk- 片段
  const leaked = Object.assign(goodReview(), { summary: "debug " + KEY });
  v = P.validate("daily_review", leaked, p, { secret: KEY, text: JSON.stringify(leaked) });
  assert.strictEqual(v.ok, false);
  assert.strictEqual(v.code, "key_leak");
  v = P.validate("daily_review", goodReview(), p, { text: JSON.stringify(goodReview()) + " " + ("s" + "k-" + "abcdefghijklmnopqrstuvwxyz012345") });
  assert.strictEqual(v.code, "key_leak");
  v = P.validate("freeform", null, p, { text: "key is " + KEY, secret: KEY });
  assert.strictEqual(v.code, "key_leak");

  // 软风险词 → 警告但不直接拒绝
  v = P.validate("daily_review", goodReview({ risks: ["模型错误示例：保证收益"] }), p);
  assert.strictEqual(v.ok, true);
  assert.ok(v.warnings.some((w) => w.indexOf("保证收益") >= 0));
});

test("factor_proposal 校验：合法权重提案 / 启用停用 / 阈值白名单", () => {
  const p = basePayload();
  let v = P.validate("factor_proposal", goodProposal(), p);
  assert.strictEqual(v.ok, true, v.errors.join("；"));

  // 步长边界 0.2 合法；超过 0.2 非法
  const p2 = goodProposal();
  p2.proposals[0].proposed = 0.8;
  assert.strictEqual(P.validate("factor_proposal", p2, p).ok, true);
  const p3 = goodProposal();
  p3.proposals[0].proposed = 0.79;
  v = P.validate("factor_proposal", p3, p);
  assert.strictEqual(v.ok, false);
  assert.ok(v.errors.some((e) => e.indexOf("幅度") >= 0));

  // 启用权重为 0 的因子
  const en = goodProposal();
  en.proposals = [{ type: "factor_enable", factor: "low_vol", current: 0, proposed: 0.2, rationale: "低波因子近期在震荡市中防御性有效", evidence_refs: ["market.breadth.up_ratio"], expected_effect: "降低组合波动", risks: ["牛市跑输"], backtest_required: true, auto_apply: false, status: "proposed" }];
  assert.strictEqual(P.validate("factor_proposal", en, p).ok, true);
  // enable 要求 current=0
  const en2 = JSON.parse(JSON.stringify(en));
  en2.proposals[0].factor = "momentum"; en2.proposals[0].current = 1.0; en2.proposals[0].proposed = 1.0;
  assert.strictEqual(P.validate("factor_proposal", en2, p).ok, false);
  // disable 要求 proposed=0 且降幅 ≤ 0.2
  const dis = goodProposal();
  dis.proposals = [{ type: "factor_disable", factor: "low_vol", current: 0, proposed: 0, rationale: "当前权重为零，示范停用提案格式", evidence_refs: ["market.breadth.up_ratio"], expected_effect: "无变化", risks: ["无"], backtest_required: true, auto_apply: false, status: "proposed" }];
  assert.strictEqual(P.validate("factor_proposal", dis, p).ok, true);
  dis.proposals[0].proposed = 0.2;
  assert.strictEqual(P.validate("factor_proposal", dis, p).ok, false);

  // 阈值：白名单内且步长合法
  const th = goodProposal();
  th.proposals = [{ type: "threshold", factor: "min_score", current: 60, proposed: 65, rationale: "提高门槛以减少边缘信号数量", evidence_refs: ["market.limit_up_count"], expected_effect: "提升信号质量但减少数量", risks: ["可能错过部分反弹"], backtest_required: true, auto_apply: false, status: "proposed" }];
  assert.strictEqual(P.validate("factor_proposal", th, p).ok, true);
  th.proposals[0].factor = "not_listed";
  v = P.validate("factor_proposal", th, p);
  assert.strictEqual(v.ok, false);
  assert.ok(v.errors.some((e) => e.indexOf("白名单") >= 0));
  th.proposals[0].factor = "min_score"; th.proposals[0].proposed = 70;
  assert.strictEqual(P.validate("factor_proposal", th, p).ok, false, "阈值单次变化超过 step_max");
});

test("factor_proposal 校验：越界 / 白名单外因子 / 当前值不符 / 强制标志 / 必填 / 数量上限", () => {
  const p = basePayload();
  const check = (mut, needle) => {
    const x = goodProposal();
    mut(x);
    const v = P.validate("factor_proposal", x, p);
    assert.strictEqual(v.ok, false, "应失败：" + needle);
    assert.ok(v.errors.some((e) => e.indexOf(needle) >= 0), "错误应包含 " + needle + "，实际：" + v.errors.join("；"));
  };
  check((x) => { x.proposals[0].proposed = 2.5; }, "超出权重范围");
  check((x) => { x.proposals[0].proposed = -0.1; }, "超出权重范围");
  check((x) => { x.proposals[0].factor = "not_a_factor"; }, "不在可调因子清单");
  check((x) => { x.proposals[0].current = 0.9; }, "current 与当前权重不一致");
  check((x) => { x.proposals[0].auto_apply = true; }, "auto_apply 必须为 false");
  check((x) => { x.proposals[0].backtest_required = false; }, "backtest_required 必须为 true");
  check((x) => { x.proposals[0].status = "applied"; }, "status 必须为 proposed");
  check((x) => { x.proposals[0].rationale = "太短"; }, "rationale 至少");
  check((x) => { x.proposals[0].evidence_refs = []; }, "evidence_refs 至少");
  check((x) => { x.proposals[0].evidence_refs = ["news:nope"]; }, "不存在");
  check((x) => { x.proposals[0].risks = []; }, "risks 至少");
  check((x) => { x.proposals[0].expected_effect = ""; }, "expected_effect");
  check((x) => { x.compliance = "随便写"; }, "compliance");
  check((x) => { x.as_of = "2026-12-30"; }, "as_of 应与输入数据日一致");
  check((x) => { x.protocol_version = "0.9.0"; }, "protocol_version");
  check((x) => { delete x.proposals; }, "proposals 必须是数组");
  check((x) => { x.proposals = [x.proposals[0], JSON.parse(JSON.stringify(x.proposals[0]))]; }, "重复提案");
  check((x) => {
    const base = x.proposals[0];
    x.proposals = Array.from({ length: 6 }, (_, i) => Object.assign({}, base, { factor: ["momentum", "volatility", "low_vol"][i % 3], current: i % 3 === 2 ? 0 : 1.0, proposed: i % 3 === 2 ? 0.2 : 0.9 }));
  }, "最多 5 条");
  // 空 proposals 合法（没把握时不硬提）
  const empty = goodProposal({ proposals: [] });
  assert.strictEqual(P.validate("factor_proposal", empty, p).ok, true);
  // 缺少 payload 权重时跳过因子白名单，但引用仍需存在于 payload（离线校验仍检查步长）
  const noWeights = { as_of: "2026-12-31", market: { breadth: { up_ratio: 0.5 } }, news: { by_date: [{ items: [{ id: "ths-1234abcd" }] }] } };
  assert.strictEqual(P.validate("factor_proposal", goodProposal(), noWeights).ok, true);
});

test("runTask：首次不合协议 → 自动修复 1 次成功（校验错误进入修复提示）", async () => {
  const payload = basePayload();
  const bad = Object.assign(goodReview(), { citations: [] });
  const f = fakeFetch((url, opts, n) => resp(200, {
    model: "m",
    choices: [{ message: { content: JSON.stringify(n === 1 ? bad : goodReview()) }, finish_reason: "stop" }],
    usage: { total_tokens: 100 },
  }));
  const out = await P.runTask({ task: "daily_review", payload: payload, settings: { api_key: KEY, base_url: "https://api.example.com/v1", model: "m" }, callChat: AI.callChat, fetchImpl: f });
  assert.strictEqual(out.validation.ok, true, JSON.stringify(out.validation));
  assert.strictEqual(out.attempts, 2);
  assert.strictEqual(out.repaired, true);
  assert.strictEqual(f.calls.length, 2);
  const firstBody = JSON.parse(f.calls[0].opts.body);
  assert.ok(firstBody.messages[0].content.indexOf("AI 研究协议") >= 0);
  assert.strictEqual(firstBody.response_format.type, "json_object");
  const secondBody = JSON.parse(f.calls[1].opts.body);
  assert.strictEqual(secondBody.messages.length, 4);
  assert.strictEqual(secondBody.messages[2].role, "assistant");
  assert.ok(secondBody.messages[3].content.indexOf("citations") >= 0, "修复提示应包含校验错误");
  assert.ok(secondBody.messages[3].content.indexOf("协议校验") >= 0);
});

test("runTask：两次都不合协议 → 拒绝（ok=false，不再继续重试）", async () => {
  const payload = basePayload();
  const bad = JSON.stringify(Object.assign(goodReview(), { citations: [{ claim: "x", refs: ["news:nope"] }] }));
  const f = fakeFetch(() => resp(200, { model: "m", choices: [{ message: { content: bad } }] }));
  const out = await P.runTask({ task: "daily_review", payload: payload, settings: { api_key: KEY, base_url: "https://api.example.com/v1", model: "m" }, callChat: AI.callChat, fetchImpl: f });
  assert.strictEqual(out.validation.ok, false);
  assert.strictEqual(out.attempts, 2);
  assert.strictEqual(f.calls.length, 2);
  assert.ok(out.validation.errors.some((e) => e.indexOf("不存在") >= 0));
  // 模型回显密钥 → callChat 直接抛 key_leak，runTask 不吞掉
  const leaky = JSON.stringify(goodReview({ summary: "err " + KEY }));
  const f2 = fakeFetch(() => resp(200, { model: "m", choices: [{ message: { content: leaky } }] }));
  let err = null;
  try { await P.runTask({ task: "daily_review", payload: payload, settings: { api_key: KEY, base_url: "https://api.example.com/v1", model: "m" }, callChat: AI.callChat, fetchImpl: f2 }); } catch (e) { err = e; }
  assert.ok(err, "应抛出 key_leak");
  assert.strictEqual(err.code, "key_leak");
  assert.ok(String(err.message).indexOf(KEY) < 0);
});

test("runTask：factor_proposal 提案任务端到端（合法提案）", async () => {
  const payload = AI.buildProposalPayload({ meta: { trade_date: "2026-12-31" }, scores: { weights: [{ key: "momentum", weight: 1.0 }] }, factors: { implemented: [{ key: "momentum", label: "动量" }] }, market: { breadth: { up_ratio: 0.5 } }, news: { by_date: [{ date: "2026-12-31", items: [{ id: "ths-1234abcd", t: "t", sm: "s", s: "同花顺", d: "2026-12-31 15:00" }] }] } });
  const prop = goodProposal({ as_of: payload.as_of });
  const f = fakeFetch(() => resp(200, { model: "m", choices: [{ message: { content: JSON.stringify(prop) } }] }));
  const out = await P.runTask({ task: "factor_proposal", payload: payload, settings: { api_key: KEY, base_url: "https://api.example.com/v1", model: "m" }, callChat: AI.callChat, fetchImpl: f });
  assert.strictEqual(out.validation.ok, true, JSON.stringify(out.validation));
  assert.strictEqual(out.attempts, 1);
});

test("newsForPrompt：裁剪最近日期/条数/摘要长度，跳过无 id 项", () => {
  const news = {
    by_date: [
      { date: "2026-12-31", items: [
        { id: "ths-1", t: "A", sm: "x".repeat(100), s: "同花顺", d: "2026-12-31 15:00", u: "https://a" },
        { id: "sina-2", t: "B", sm: "b", s: "新浪", d: "2026-12-31 14:00" },
        { t: "无id", sm: "c" },
        { id: "cninfo-3", t: "C", sm: "c" },
      ] },
      { date: "2026-12-30", items: [{ id: "ths-4", t: "D", sm: "d" }, { id: "ths-5", t: "E", sm: "e" }, { id: "ths-6", t: "F", sm: "f" }] },
      { date: "2026-12-29", items: [{ id: "ths-7", t: "G", sm: "g" }] },
    ],
  };
  const out = P.newsForPrompt(news, { maxDates: 2, perDate: 2, summaryChars: 10 });
  assert.strictEqual(out.length, 4);
  assert.deepStrictEqual(out.map((x) => x.id), ["ths-1", "sina-2", "ths-4", "ths-5"]);
  assert.strictEqual(out[0].summary.length, 10);
  assert.strictEqual(out[0].url, undefined, "不应把链接塞进提示词（控制长度）");
  assert.deepStrictEqual(P.newsForPrompt(null), []);
  assert.deepStrictEqual(P.newsForPrompt({}), []);
});

test("加密保险库：加密/解密/错误口令/篡改/无明文/口令长度（WebCrypto）", async () => {
  assert.strictEqual(P.cryptoAvailable(), true, "Node 22 应具备 WebCrypto");
  const blob = await P.encryptSecret(KEY, "pass-1234", { iterations: 1000 });
  assert.strictEqual(blob.v, 1);
  assert.strictEqual(blob.alg, "AES-GCM");
  assert.strictEqual(blob.kdf, "PBKDF2-SHA256");
  assert.ok(blob.salt && blob.iv && blob.ct);
  const raw = JSON.stringify(blob);
  assert.ok(raw.indexOf(KEY) < 0, "密文不得包含明文密钥");
  assert.ok(raw.indexOf("pass-1234") < 0, "密文不得包含口令");
  assert.strictEqual(await P.decryptSecret(blob, "pass-1234"), KEY);
  let err = null;
  try { await P.decryptSecret(blob, "wrong-pass"); } catch (e) { err = e; }
  assert.ok(err && err.code === "passphrase");
  // 篡改密文 → 解密失败
  const bad = JSON.parse(raw);
  bad.ct = bad.ct.slice(0, -4) + "AAAA";
  err = null;
  try { await P.decryptSecret(bad, "pass-1234"); } catch (e) { err = e; }
  assert.ok(err && err.code === "passphrase");
  // 口令过短
  err = null;
  try { await P.encryptSecret(KEY, "12345"); } catch (e) { err = e; }
  assert.ok(err && err.code === "passphrase");
});

test("ai-local 集成：callChat 拦截 key_leak；提案载荷紧凑且不含密钥字段", async () => {
  const leaked = JSON.stringify({ summary: "x", key_points: [], risks: [], data_gaps: [], compliance: DISC }) + " " + KEY;
  const f = fakeFetch(() => resp(200, { choices: [{ message: { content: leaked } }] }));
  let err = null;
  try {
    await AI.callChat({ api_key: KEY, base_url: "https://api.example.com/v1", model: "m" }, [{ role: "user", content: "hi" }], { jsonMode: false }, f);
  } catch (e) { err = e; }
  assert.ok(err && err.code === "key_leak");
  assert.ok(String(err.message).indexOf(KEY) < 0);

  const data = {
    meta: { trade_date: "2026-12-31" },
    scores: { weights: Array.from({ length: 18 }, (_, i) => ({ key: "f" + i, weight: 1.0 })) },
    factors: { implemented: Array.from({ length: 18 }, (_, i) => ({ key: "f" + i, label: "因子" + i })) },
    backtest: { available: true, summary: { full: { annualized_return: 0.08, excess_annualized_return: 0.07, max_drawdown: -0.3, sharpe: 0.5 }, out_of_sample: { annualized_return: 0.07, excess_annualized_return: 0.08, max_drawdown: -0.24 } }, factor_ic: { factors: [{ key: "f0", by_h: { "5": { mean_ic: 0.04, t_stat: 5.0, positive_ratio: 0.6 } } }] } },
    factor_v2: { available: true, verdict: { result: "reject", label: "未通过" }, conclusions: ["a", "b", "c", "d"] },
    market: { breadth: { up_ratio: 0.5, median_pct: 0.1, total: 4000 }, limit_up_count: 60, limit_down_count: 5, max_streak: 5, amount_total_yi: 9000, sectors: { top_rotation: [{ n: "A", p1: 3, nf1: 2, rot: 90 }] } },
    news: { by_date: [{ date: "2026-12-31", items: Array.from({ length: 8 }, (_, i) => ({ id: "ths-" + i, t: "标题" + i, sm: "摘要".repeat(30), s: "同花顺", d: "2026-12-31 15:00" })) }] },
  };
  const pp = AI.buildProposalPayload(data);
  const raw = JSON.stringify(pp);
  assert.strictEqual(pp.as_of, "2026-12-31");
  assert.strictEqual(pp.weights.length, 18);
  assert.strictEqual(pp.factor_ic_5d.f0[0], 0.04);
  assert.strictEqual(pp.backtest.full.ann, 0.08);
  assert.strictEqual(pp.factor_v2.conclusions.length, 3);
  assert.ok(pp.news.length <= 6);
  assert.ok(raw.length < P.maxPayloadChars(), "提案 payload 应小于上限：" + raw.length);
  assert.ok(raw.indexOf("api_key") < 0);
  assert.ok(raw.indexOf("sk-") < 0);
  // 提案提示词由协议组装
  const msgs = AI.buildProposalMessages(pp);
  assert.strictEqual(msgs[0].role, "system");
  assert.ok(msgs[0].content.indexOf("只提案") >= 0 || msgs[0].content.indexOf("提案") >= 0);
});

(async () => {
  for (const [name, fn] of asyncQueue) {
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
  console.log(`\n${passed} tests passed (ai-protocol.js)`);
})();
