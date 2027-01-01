/* 本地 AI 桥（web/assets/ai-local.js）单元测试（node tests/test_ai_local_js.js）
 * 覆盖：本地环境判定、设置校验/掩码/脱敏、复盘载荷与提示词、JSON 提取、callChat 成功/各类错误、
 *      连接测试、摘要字段校验、错误信息不含完整密钥。
 */
const assert = require("assert");
const AI = require("../web/assets/ai-local.js");

const KEY = "sk" + "-local-0123456789abcdef";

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

function fakeFetch(handler) {
  const calls = [];
  const f = async (url, opts) => {
    calls.push({ url, opts });
    return handler(url, opts, calls.length);
  };
  f.calls = calls;
  return f;
}

function resp(status, data, text) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => {
      if (data === undefined) throw new Error("no json");
      return data;
    },
    text: async () => (text !== undefined ? text : JSON.stringify(data === undefined ? "" : data)),
  };
}

function sampleData() {
  return {
    meta: { trade_date: "2026-12-25" },
    market: {
      breadth: { total: 4421, up: 615, down: 3756, flat: 50, up_ratio: 0.1391, median_pct: -3.1 },
      by_board: { main: { total: 3000 }, chinext: { total: 1421 } },
      limit_up_count: 24,
      limit_down_count: 70,
      max_streak: 4,
      amount_total_yi: 8765.4,
      sectors: {
        available: true,
        top_rotation: Array.from({ length: 10 }, (_, i) => ({
          n: "概念" + i, p1: 3.1 - i * 0.2, r5: 9.9 - i, r10: 12 - i, nf1: 4.2 - i * 0.3, rot: 90 - i, ld: "龙头" + i,
        })),
      },
      limit_up_ladder: Array.from({ length: 12 }, (_, i) => ({ code: "00" + String(i).padStart(4, "0"), name: "涨停" + i, streak: (i % 4) + 1, pct_chg: 10.0 })),
      limit_down: Array.from({ length: 9 }, (_, i) => ({ code: "30" + String(i).padStart(4, "0"), name: "跌停" + i, pct_chg: -10.0 })),
    },
    monitor: {
      stats: {
        limit_up: 24, limit_down: 70, max_streak: 4, broken: 25, surge: 30,
        tier_changes: { new_buy: 28, new_sell: 21 }, tier_counts: { 强买: 32, 买: 574, 观望: 2681, 卖: 2061, 强卖: 421 },
      },
    },
    signals: {
      universe: { label_counts: { 强买: 32, 买: 574, 观望: 2681, 卖: 2061, 强卖: 421 } },
      global: {
        tiers: {
          strong_buy: { label: "强买", full: { "5": { n: 81172, hit_rate: 0.4189, cost_adj_hit_rate: 0.3951 } } },
          buy: { label: "买", full: { "5": { n: 542976, hit_rate: 0.4656, cost_adj_hit_rate: 0.4296 } } },
          sell: { label: "卖", full: { "5": { n: 687770, hit_rate: 0.5217, cost_adj_hit_rate: 0.4829 } } },
          strong_sell: { label: "强卖", full: { "5": { n: 111119, hit_rate: 0.535, cost_adj_hit_rate: 0.5038 } } },
        },
      },
    },
  };
}

test("isLocalLocation：仅 file://、localhost、127.0.0.1、[::1] 为本地", () => {
  assert.strictEqual(AI.isLocalLocation({ protocol: "file:", hostname: "" }), true);
  assert.strictEqual(AI.isLocalLocation({ protocol: "http:", hostname: "localhost" }), true);
  assert.strictEqual(AI.isLocalLocation({ protocol: "http:", hostname: "127.0.0.1" }), true);
  assert.strictEqual(AI.isLocalLocation({ protocol: "http:", hostname: "[::1]" }), true);
  assert.strictEqual(AI.isLocalLocation({ protocol: "http:", hostname: "::1" }), true);
  assert.strictEqual(AI.isLocalLocation({ protocol: "https:", hostname: "long-delight.github.io" }), false);
  assert.strictEqual(AI.isLocalLocation({ protocol: "http:", hostname: "192.168.1.5" }), false);
  assert.strictEqual(AI.isLocalLocation({ protocol: "https:", hostname: "localhost.example.com" }), false);
  assert.strictEqual(AI.isLocalLocation(null), false);
});

test("isAiAllowedLocation：v0.21.1 起线上 https 页面也开放 AI（http 非本地仍禁止）", () => {
  // 本机环境一律放行
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "file:", hostname: "" }), true);
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "http:", hostname: "localhost" }), true);
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "http:", hostname: "127.0.0.1" }), true);
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "http:", hostname: "[::1]" }), true);
  // 线上 https 页面放行（密钥仅存本浏览器）
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "https:", hostname: "long-delight.github.io" }), true);
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "https:", hostname: "localhost.example.com" }), true);
  // 明文 http 非本地域名仍禁止
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "http:", hostname: "192.168.1.5" }), false);
  assert.strictEqual(AI.isAiAllowedLocation({ protocol: "http:", hostname: "example.com" }), false);
  assert.strictEqual(AI.isAiAllowedLocation(null), false);
});

test("normalizeSettings / validateSettings", () => {
  const d = AI.normalizeSettings(null);
  assert.strictEqual(d.base_url, AI.DEFAULTS.base_url);
  assert.strictEqual(d.model, "deepseek-chat");
  assert.strictEqual(d.api_key, "");
  const fromStr = AI.normalizeSettings(JSON.stringify({ base_url: " https://api.example.com/v1 ", model: " m1 ", api_key: " " + KEY + " " }));
  assert.strictEqual(fromStr.base_url, "https://api.example.com/v1");
  assert.strictEqual(fromStr.model, "m1");
  assert.strictEqual(fromStr.api_key, KEY);
  let v = AI.validateSettings({ api_key: "", base_url: "https://a/v1", model: "m" });
  assert.strictEqual(v.ok, false);
  assert.ok(v.error.indexOf("API Key") >= 0);
  v = AI.validateSettings({ api_key: "short", base_url: "https://a/v1", model: "m" });
  assert.strictEqual(v.ok, false);
  v = AI.validateSettings({ api_key: KEY, base_url: "http://api.example.com/v1", model: "m" });
  assert.strictEqual(v.ok, false);
  assert.ok(v.error.indexOf("https") >= 0);
  v = AI.validateSettings({ api_key: KEY, base_url: "http://localhost:8787/v1", model: "m" });
  assert.strictEqual(v.ok, true);
  v = AI.validateSettings({ api_key: KEY, base_url: "https://api.example.com/v1", model: "" });
  assert.strictEqual(v.ok, false);
  v = AI.validateSettings({ api_key: "YOUR_API_KEY_12345", base_url: "https://a/v1", model: "m" });
  assert.strictEqual(v.ok, false);
  assert.ok(v.error.indexOf("占位符") >= 0);
  v = AI.validateSettings({ api_key: "has space key", base_url: "https://a/v1", model: "m" });
  assert.strictEqual(v.ok, false);
});

test("maskKey / redact", () => {
  assert.strictEqual(AI.maskKey(""), "(未设置)");
  assert.strictEqual(AI.maskKey("short"), "***");
  assert.strictEqual(AI.maskKey(KEY), "sk-***cdef");
  assert.strictEqual(AI.redact("err " + KEY + " end", KEY), "err *** end");
  assert.strictEqual(AI.redact("no key", KEY), "no key");
});

test("buildDailyReviewPayload：聚合数据、裁剪样本、大小受限", () => {
  const p = AI.buildDailyReviewPayload(sampleData());
  assert.strictEqual(p.trade_date, "2026-12-25");
  assert.strictEqual(p.market.limit_up_count, 24);
  assert.strictEqual(p.market.limit_down_count, 70);
  assert.strictEqual(p.market.top_sectors.length, 6);
  assert.strictEqual(p.market.limit_up_sample.length, 8);
  assert.strictEqual(p.market.limit_down_sample.length, 6);
  assert.strictEqual(p.market.top_sectors[0].name, "概念0");
  assert.strictEqual(p.monitor.broken, 25);
  assert.strictEqual(p.signals.tiers_5d.strong_buy.hit_rate, 0.4189);
  assert.strictEqual(p.signals.tiers_5d.strong_sell.cost_adj_hit_rate, 0.5038);
  assert.ok(Array.isArray(p.signals.tiers_5d) === false);
  const raw = JSON.stringify(p);
  assert.ok(raw.length < 6000, "payload 应小于 6000 字符: " + raw.length);
  assert.ok(raw.indexOf("api_key") < 0);
  // 空/缺失数据不报错
  const empty = AI.buildDailyReviewPayload({});
  assert.strictEqual(empty.trade_date, null);
  assert.deepStrictEqual(empty.market.top_sectors, []);
  assert.deepStrictEqual(empty.signals.tiers_5d, {});
});

test("buildDailyReviewMessages：系统/用户提示词与输出字段约定", () => {
  const payload = AI.buildDailyReviewPayload(sampleData());
  const msgs = AI.buildDailyReviewMessages(payload);
  assert.strictEqual(msgs.length, 2);
  assert.strictEqual(msgs[0].role, "system");
  assert.ok(msgs[0].content.indexOf("不荐股") >= 0);
  assert.ok(msgs[0].content.indexOf("不承诺收益") >= 0);
  assert.strictEqual(msgs[1].role, "user");
  assert.ok(msgs[1].content.indexOf("2026-12-25") >= 0);
  for (const k of ["summary", "key_points", "risks", "data_gaps", "compliance"]) {
    assert.ok(msgs[1].content.indexOf(k) >= 0, "提示词缺字段：" + k);
  }
  // 超长 payload 被截断
  const huge = { trade_date: "2026-12-25", market: { blob: "x".repeat(20000) } };
  const msgs2 = AI.buildDailyReviewMessages(huge);
  assert.ok(msgs2[1].content.length < 8000);
  assert.ok(msgs2[1].content.indexOf("已截断") >= 0);
});

test("parseJsonText / validateSummary", () => {
  assert.deepStrictEqual(AI.parseJsonText('{"a": 1}'), { a: 1 });
  assert.deepStrictEqual(AI.parseJsonText('```json\n{"a": 2}\n```'), { a: 2 });
  assert.deepStrictEqual(AI.parseJsonText('结果如下：{"a": 3} 完'), { a: 3 });
  assert.throws(() => AI.parseJsonText(""), (e) => e.code === "response");
  assert.throws(() => AI.parseJsonText("not json"), (e) => e.code === "response");
  const ok = AI.validateSummary({ summary: "s", key_points: ["a"], risks: [], data_gaps: [], compliance: "c" });
  assert.strictEqual(ok.ok, true);
  const miss = AI.validateSummary({ summary: "s", key_points: [] });
  assert.strictEqual(miss.ok, false);
  assert.deepStrictEqual(miss.missing, ["risks", "data_gaps", "compliance"]);
  assert.strictEqual(AI.validateSummary([1, 2]).ok, false);
  assert.strictEqual(AI.validateSummary(null).ok, false);
});

// 顺序执行异步测试
(async () => {
  const asyncTests = [
    ["callChat：成功请求（URL/头/体）与 JSON 解析", async () => {
      const content = JSON.stringify({ summary: "摘要", key_points: ["a"], risks: [], data_gaps: [], compliance: "不构成投资建议" });
      const f = fakeFetch(() => resp(200, { id: "chatcmpl-1", model: "deepseek-chat", choices: [{ message: { role: "assistant", content }, finish_reason: "stop" }], usage: { prompt_tokens: 300, completion_tokens: 120, total_tokens: 420 } }));
      const r = await AI.callChat({ api_key: KEY, base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" }, AI.buildDailyReviewMessages(AI.buildDailyReviewPayload(sampleData())), { jsonMode: true, maxTokens: 900, temperature: 0.2 }, f);
      assert.strictEqual(f.calls[0].url, "https://api.deepseek.com/v1/chat/completions");
      assert.strictEqual(f.calls[0].opts.headers.Authorization, "Bearer " + KEY);
      const body = JSON.parse(f.calls[0].opts.body);
      assert.strictEqual(body.response_format.type, "json_object");
      assert.strictEqual(r.parsed.summary, "摘要");
      assert.strictEqual(r.usage.total_tokens, 420);
      assert.strictEqual(r.model, "deepseek-chat");
      assert.strictEqual(r.finishReason, "stop");
      const f2 = fakeFetch(() => resp(200, { choices: [{ message: { content: "OK" } }] }));
      const r2 = await AI.callChat({ api_key: KEY, base_url: "https://api.deepseek.com/v1", model: "m" }, [{ role: "user", content: "ping" }], { jsonMode: false, maxTokens: 8 }, f2);
      assert.strictEqual(r2.parsed, null);
      assert.strictEqual(r2.text, "OK");
      assert.strictEqual(JSON.parse(f2.calls[0].opts.body).response_format, undefined);
    }],
    ["callChat：401/429/400/500 错误码与密钥脱敏", async () => {
      const settings = { api_key: KEY, base_url: "https://api.deepseek.com/v1", model: "m" };
      for (const [status, code, withKey] of [[401, "auth", true], [429, "rate_limit", false], [400, "request", false], [500, "provider", false]]) {
        const detail = withKey ? "invalid key " + KEY : "detail";
        let err = null;
        try { await AI.callChat(settings, [{ role: "user", content: "hi" }], { jsonMode: false }, fakeFetch(() => resp(status, { error: { message: detail } }))); } catch (e) { err = e; }
        assert.ok(err, "应抛错 " + status);
        assert.strictEqual(err.code, code, status + " -> " + err.code);
        assert.ok(String(err.message).indexOf(KEY) < 0);
        if (withKey) assert.ok(String(err.message).indexOf("***") >= 0);
      }
    }],
    ["callChat：网络/超时/非JSON/缺choices/非法JSON/配置错误", async () => {
      const settings = { api_key: KEY, base_url: "https://api.deepseek.com/v1", model: "m" };
      const msgs = [{ role: "user", content: "hi" }];
      const run = async (opts, f) => { try { await AI.callChat(settings, msgs, opts, f); return null; } catch (e) { return e; } };
      let e = await run({ jsonMode: false }, async () => { throw new Error("boom"); });
      assert.strictEqual(e.code, "network");
      e = await run({ jsonMode: false }, async () => { const x = new Error("aborted"); x.name = "AbortError"; throw x; });
      assert.strictEqual(e.code, "timeout");
      e = await run({ jsonMode: false }, fakeFetch(() => resp(200, undefined, "<html>")));
      assert.strictEqual(e.code, "response");
      e = await run({ jsonMode: false }, fakeFetch(() => resp(200, { choices: [] })));
      assert.strictEqual(e.code, "response");
      e = await run({ jsonMode: true }, fakeFetch(() => resp(200, { choices: [{ message: { content: "nope" } }] })));
      assert.strictEqual(e.code, "response");
      e = await run({ jsonMode: false }, fakeFetch(() => resp(200, { choices: [{ message: { content: "OK" } }] })));
      assert.strictEqual(e, null);
      let e2 = null;
      try { await AI.callChat({ api_key: "", base_url: "https://a/v1", model: "m" }, msgs, { jsonMode: false }, fakeFetch(() => resp(200, {}))); } catch (x) { e2 = x; }
      assert.strictEqual(e2.code, "config");
    }],
    ["testConnection", async () => {
      const f = fakeFetch(() => resp(200, { model: "deepseek-chat", choices: [{ message: { content: "OK" } }] }));
      const r = await AI.testConnection({ api_key: KEY, base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" }, f);
      assert.strictEqual(r.ok, true);
      assert.strictEqual(r.model, "deepseek-chat");
      assert.strictEqual(r.sample, "OK");
      assert.strictEqual(JSON.parse(f.calls[0].opts.body).max_tokens, 8);
    }],
  ];
  for (const [name, fn] of asyncTests) {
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
  console.log(`\n${passed} tests passed (ai-local.js)`);
})();
