/* AI 浏览器直连桥（local-ai-v1，v0.21.1 起线上 https 页面也开放）
 * 可用环境：file:// 打开、http://localhost / 127.0.0.1 / [::1]（python -m quantlab serve）、
 * 以及 https:// 线上页面（GitHub Pages 等）。http 非本地域名不开放。
 *
 * 安全约定：
 * - API 密钥只保存在你当前浏览器的 sessionStorage（默认）或加密保险库（localStorage 仅密文），
 *   按页面来源分存，不上传、不写库、不进 bundle/源码/仓库；
 * - 浏览器直接请求用户填写的 OpenAI 兼容 API 地址（默认 DeepSeek；已确认其 CORS 允许 localhost、
 *   file:// 的 Origin: null 与 https 页面来源）；
 * - 线上公开页面的密钥保存与本机方案同等（仅本浏览器），但页面本身是公开可访问的，
 *   安全性略弱于纯本机环境：请勿在共享/公共设备上保存密钥；
 * - 所有错误文本经 redact() 去除密钥；不 console.log 密钥；不在 URL 里带密钥；
 * - 怀疑泄露请到供应商控制台作废重发。
 * 本文件同时支持浏览器（window.LocalAI）与 Node（module.exports）以便单测。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.LocalAI = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const VERSION = "local-ai-v1";
  const CFG_KEY = "quantlab.ai.ui.v1";
  // AI 协议执行器（浏览器由 index.html 先加载 assets/ai-protocol.js；Node 单测按相对路径 require）
  let Proto = (typeof self !== "undefined" && self.AIProtocol) || (typeof globalThis !== "undefined" && globalThis.AIProtocol) || null;
  if (!Proto && typeof require === "function") {
    try { Proto = require("./ai-protocol.js"); } catch (e) { Proto = null; }
  }
  const DEFAULTS = {
    provider: "openai_compatible",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
  };
  const LOCAL_HOSTS = { localhost: 1, "127.0.0.1": 1, "[::1]": 1, "::1": 1 };
  const MAX_PAYLOAD_CHARS = 6000;
  const SUMMARY_FIELDS = ["summary", "key_points", "risks", "data_gaps", "compliance"];

  const SYSTEM_PROMPT =
    "你是个人 A 股量化研究工作台的盘后复盘助手。硬性规则：只使用用户提供的数据，不编造数字、事件或个股；" +
    "数据不足时在对应字段明确写出；不荐股、不给买卖指令/目标价/仓位建议、不承诺收益；" +
    "遇到投资决策问题只做研究性说明并提示风险；简体中文；不输出与任务无关的内容。";

  const OUTPUT_SPEC =
    "只返回一个 JSON 对象（不要输出 JSON 之外的文字），字段：\n" +
    "- summary：字符串，≤180 字，概括当日市场状态、情绪与主要线索；\n" +
    "- key_points：字符串数组，3~6 条，每条 ≤60 字，必须是数据中能看到的客观事实；\n" +
    "- risks：字符串数组，≤4 条，指出数据反映的风险或不确定性；\n" +
    "- data_gaps：字符串数组，≤4 条，指出数据缺口或口径限制；\n" +
    "- compliance：固定为「本内容仅基于给定数据的研究摘要，不构成投资建议」。\n" +
    "不要给出个股买卖建议、目标价或收益预测。";

  function aiErr(code, message, extra) {
    const e = new Error(message);
    e.code = code;
    if (extra) Object.keys(extra).forEach((k) => { e[k] = extra[k]; });
    return e;
  }

  function now() {
    if (typeof performance !== "undefined" && performance && typeof performance.now === "function") return performance.now();
    return Date.now();
  }

  function numOrNull(v) {
    if (v === null || v === undefined || v === "") return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function asArray(v) {
    return Array.isArray(v) ? v : [];
  }

  function isLocalLocation(loc) {
    const l = loc || (typeof window !== "undefined" ? window.location : null);
    if (!l) return false;
    if (l.protocol === "file:") return true;
    const host = String(l.hostname || "").toLowerCase();
    return Object.prototype.hasOwnProperty.call(LOCAL_HOSTS, host);
  }

  /**
   * AI 功能可用的页面环境：file://、本机 localhost 系、以及 https 线上页面（密钥仅存本浏览器）。
   * http 非本地域名不开放（明文页面不发起 AI 请求）。
   */
  function isAiAllowedLocation(loc) {
    const l = loc || (typeof window !== "undefined" ? window.location : null);
    if (!l) return false;
    if (l.protocol === "https:") return true;
    return isLocalLocation(l);
  }

  function maskKey(key) {
    if (!key) return "(未设置)";
    const s = String(key);
    if (s.length <= 8) return "***";
    return s.slice(0, 3) + "***" + s.slice(-4);
  }

  function redact(text, key) {
    let s = String(text == null ? "" : text);
    if (!key || String(key).length < 6) return s;
    return s.split(String(key)).join("***");
  }

  function normalizeSettings(raw) {
    let r = raw;
    if (typeof r === "string") {
      try { r = JSON.parse(r); } catch (e) { r = null; }
    }
    r = r && typeof r === "object" ? r : {};
    // 仅“未提供”（undefined/null）时用默认值；显式空串保留为空，便于 validateSettings 给出明确报错
    const base = r.base_url === undefined || r.base_url === null ? DEFAULTS.base_url : String(r.base_url).trim();
    const model = r.model === undefined || r.model === null ? DEFAULTS.model : String(r.model).trim();
    return {
      provider: "openai_compatible",
      base_url: base,
      model: model,
      api_key: typeof r.api_key === "string" ? r.api_key.trim() : "",
      saved_at: r.saved_at ? String(r.saved_at) : "",
    };
  }

  function validateSettings(settings) {
    const n = normalizeSettings(settings);
    const errs = [];
    const key = n.api_key;
    if (!key) errs.push("请填写 API Key");
    else if (key.length < 8 || /\s/.test(key)) errs.push("API Key 格式看起来不对（过短或含空白）");
    else if (/^(YOUR|REPLACE)_/i.test(key) || key.toUpperCase() === "CHANGEME") errs.push("请填写真实 API Key，而不是占位符");
    const url = n.base_url;
    const httpsOk = /^https:\/\/[^\s]+$/i.test(url);
    const localHttp = /^http:\/\/(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(\/|$)/i.test(url);
    if (!(httpsOk || localHttp)) errs.push("Base URL 必须是 https://（仅本机 localhost / 127.0.0.1 允许 http://）");
    if (!n.model) errs.push("请填写模型名");
    return { ok: errs.length === 0, errors: errs, error: errs.join("；"), settings: n };
  }

  function truncateText(s, limit) {
    const t = String(s == null ? "" : s);
    if (t.length <= limit) return t;
    return t.slice(0, limit) + "\n…（内容过长，已截断）";
  }

  function jsonForPrompt(payload) {
    let t;
    try { t = JSON.stringify(payload, null, 1); } catch (e) { t = String(payload); }
    return truncateText(t == null ? "" : t, MAX_PAYLOAD_CHARS);
  }

  /** 外部数据管道（v0.18）：抓取规则、覆盖与最近一次抓取状态（供 AI 分析引用与数据缺口标注）。 */
  function dataPipelineSection(d) {
    const auto = d.autodata || {};
    const rules = auto.rules || {};
    const summary = auto.summary || {};
    const sum = summary.datasets || {};
    const imports = d.imports || {};
    const datasets = {};
    Object.keys(rules.datasets || {}).forEach((k) => {
      const r = rules.datasets[k] || {};
      const s = sum[k] || {};
      const cov = imports[k] || {};
      datasets[k] = {
        source: r.source || (r.sources || []).join(" / ") || null,
        enabled: r.enabled !== false,
        rows: numOrNull(cov.rows) || 0,
        coverage: cov.date_min ? cov.date_min + "~" + (cov.date_max || "") : null,
        last_fetch: s.status || null,
        last_fetch_detail: s.rows != null || s.backfilled != null ? (s.rows != null ? "rows=" + s.rows : "backfilled=" + s.backfilled) : null,
      };
    });
    return {
      rules_version: rules.version || null,
      degrade_policy: (rules.policy || {}).degrade || null,
      updated_at: summary.updated_at || null,
      datasets: datasets,
      note: "外部数据按 config/data_rules.json 自动抓取入库；coverage 为入库行数与日期范围；抓取失败时保留旧数据（keep_old），因子按有效覆盖自动降级。分析中引用外部数据集时需注明其覆盖范围，缺失时在 data_gaps 中说明。",
    };
  }

  /** 从页面 QUANT_DATA 提取盘后复盘所需的最小聚合数据（不含任何密钥/个人数据）。 */
  function buildDailyReviewPayload(data) {
    const d = data && typeof data === "object" ? data : {};
    const news = Proto && typeof Proto.newsForPrompt === "function"
      ? Proto.newsForPrompt(d.news, { maxDates: 2, perDate: 5, summaryChars: 56 })
      : [];
    const meta = d.meta || {};
    const mkt = d.market || {};
    const mon = (d.monitor && d.monitor.stats) || {};
    const sig = d.signals || {};
    const sec = mkt.sectors || {};
    const tiers = (sig.global && sig.global.tiers) || {};
    const tiers5 = {};
    ["strong_buy", "buy", "sell", "strong_sell"].forEach((k) => {
      const t = tiers[k];
      const x = t && t.full && t.full["5"];
      if (x) {
        tiers5[k] = {
          label: t.label || k,
          n: numOrNull(x.n),
          hit_rate: numOrNull(x.hit_rate),
          cost_adj_hit_rate: numOrNull(x.cost_adj_hit_rate),
        };
      }
    });
    return {
      trade_date: meta.trade_date || null,
      market: {
        breadth: mkt.breadth || null,
        by_board: mkt.by_board || null,
        limit_up_count: numOrNull(mkt.limit_up_count),
        limit_down_count: numOrNull(mkt.limit_down_count),
        max_streak: numOrNull(mkt.max_streak),
        amount_total_yi: numOrNull(mkt.amount_total_yi),
        top_sectors: asArray(sec.top_rotation).slice(0, 6).map((b) => ({
          name: b.n || null,
          pct_1d: numOrNull(b.p1),
          ret_5d: numOrNull(b.r5),
          ret_10d: numOrNull(b.r10),
          net_flow_1d: numOrNull(b.nf1),
          rotation: numOrNull(b.rot),
          leader: b.ld || null,
        })),
        limit_up_sample: asArray(mkt.limit_up_ladder).slice(0, 8).map((x) => ({
          name: x.name || null,
          code: x.code || null,
          streak: numOrNull(x.streak),
          pct_chg: numOrNull(x.pct_chg),
        })),
        limit_down_sample: asArray(mkt.limit_down).slice(0, 6).map((x) => ({
          name: x.name || null,
          code: x.code || null,
          pct_chg: numOrNull(x.pct_chg),
        })),
      },
      monitor: {
        limit_up: numOrNull(mon.limit_up),
        limit_down: numOrNull(mon.limit_down),
        max_streak: numOrNull(mon.max_streak),
        broken: numOrNull(mon.broken),
        surge: numOrNull(mon.surge),
        tier_changes: mon.tier_changes || null,
        tier_counts: mon.tier_counts || null,
      },
      signals: {
        tier_label_counts: (sig.universe && sig.universe.label_counts) || null,
        tiers_5d: tiers5,
        note: "tiers_5d 为信号后第 5 个交易日相对沪深300 的命中率（历史统计；cost_adj_hit_rate 为扣往返成本后的口径）。",
      },
      news: news,
      news_note: news.length
        ? "公开新闻/公告（按日期；可能发布于 trade_date 之后，引用需带日期，格式 news:<id>）"
        : "本次数据包无可用新闻/公告（data_gaps 需注明）",
      data_pipeline: dataPipelineSection(d),
    };
  }

  function buildDailyReviewMessages(payload) {
    // 优先使用 AI 协议（config/ai_protocol.json）的系统提示词与输出契约，保证生成内容遵循协议
    if (Proto && typeof Proto.buildMessages === "function") {
      try { return Proto.buildMessages("daily_review", payload); } catch (e) { /* 协议缺失时回退内置提示词 */ }
    }
    const user =
      "以下是 A 股某个交易日收盘后的结构化复盘数据（JSON，可能因长度被截断）。\n" +
      "请只依据这些数据写盘后复盘摘要。\n\n" +
      "```json\n" + jsonForPrompt(payload) + "\n```\n\n" + OUTPUT_SPEC;
    return [
      { role: "system", content: SYSTEM_PROMPT },
      { role: "user", content: user },
    ];
  }

  function buildProposalMessages(payload) {
    if (Proto && typeof Proto.buildMessages === "function") return Proto.buildMessages("factor_proposal", payload);
    throw aiErr("config", "AI 协议未加载，无法构造因子提案请求");
  }

  /** 从页面 QUANT_DATA 提取因子调整提案所需的最小上下文（权重、IC、回测、市场、新闻）。 */
  function buildProposalPayload(data) {
    const d = data && typeof data === "object" ? data : {};
    const meta = d.meta || {};
    const scores = d.scores || {};
    const factors = ((d.factors || {}).implemented) || [];
    const byKey = {};
    factors.forEach((f) => { if (f && f.key) byKey[f.key] = f; });
    const weights = asArray(scores.weights).map((w) => {
      const f = byKey[w && w.key] || {};
      return { key: w && w.key, label: f.label || (w && w.key), weight: numOrNull(w && w.weight) };
    });
    const bt = d.backtest || {};
    const pickPerf = (o) => (o && typeof o === "object" ? {
      ann: numOrNull(o.annualized_return),
      excess: numOrNull(o.excess_annualized_return),
      mdd: numOrNull(o.max_drawdown),
      sharpe: numOrNull(o.sharpe),
      ir: numOrNull(o.information_ratio),
    } : null);
    const bs = bt.summary || {};
    const backtest = bt.available ? {
      period: bt.data ? { start: bt.data.start || null, end: bt.data.end || null, oos_start: bt.data.split_date || bt.data.oos_start || null } : null,
      full: pickPerf(bs.full),
      out_of_sample: pickPerf(bs.out_of_sample || bs.oos),
    } : { available: false };

    const ic = {};
    const icRows = (((bt.factor_ic || {}).factors) || []);
    icRows.forEach((r) => {
      const h = (r && r.by_h && (r.by_h["5"] || r.by_h[5])) || null;
      if (r && r.key && h) {
        ic[r.key] = [
          numOrNull(h.mean_ic),
          numOrNull(h.t_stat),
          numOrNull(h.positive_ratio == null ? null : h.positive_ratio),
        ];
      }
    });
    const f2 = d.factor_v2 || {};
    const v2 = f2.available ? {
      verdict: (f2.verdict && { result: f2.verdict.result || null, label: f2.verdict.label || null }) || null,
      conclusions: asArray(f2.conclusions).slice(0, 3),
    } : null;

    const mkt = d.market || {};
    const sec = mkt.sectors || {};
    const market = {
      breadth: mkt.breadth ? {
        up_ratio: numOrNull(mkt.breadth.up_ratio),
        median_pct: numOrNull(mkt.breadth.median_pct),
        total: numOrNull(mkt.breadth.total),
      } : null,
      limit_up_count: numOrNull(mkt.limit_up_count),
      limit_down_count: numOrNull(mkt.limit_down_count),
      max_streak: numOrNull(mkt.max_streak),
      amount_total_yi: numOrNull(mkt.amount_total_yi),
      top_sectors: asArray(sec.top_rotation).slice(0, 5).map((b) => ({
        name: b.n || null, pct_1d: numOrNull(b.p1), net_flow_1d: numOrNull(b.nf1), rotation: numOrNull(b.rot),
      })),
    };
    const news = Proto && typeof Proto.newsForPrompt === "function"
      ? Proto.newsForPrompt(d.news, { maxDates: 1, perDate: 6, summaryChars: 44 })
      : [];
    return {
      as_of: meta.trade_date || null,
      trade_date: meta.trade_date || null,
      weights: weights,
      factor_ic_5d: ic,
      backtest: backtest,
      factor_v2: v2,
      market: market,
      news: news,
      data_pipeline: dataPipelineSection(d),
      constraints: {
        allowed_types: ["factor_weight", "factor_enable", "factor_disable", "threshold"],
        weight_min: 0,
        weight_max: 2,
        weight_step_max: 0.2,
        max_proposals: 5,
      },
    };
  }

  function parseJsonText(text) {
    let t = String(text == null ? "" : text).trim();
    if (!t) throw aiErr("response", "模型返回为空，无法解析 JSON");
    const m = t.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i);
    if (m) t = m[1].trim();
    try { return JSON.parse(t); } catch (e) { /* 继续尝试截取 */ }
    const i = t.indexOf("{");
    const j = t.lastIndexOf("}");
    if (i >= 0 && j > i) {
      try { return JSON.parse(t.slice(i, j + 1)); } catch (e2) { /* 放弃 */ }
    }
    throw aiErr("response", "模型返回不是合法 JSON（可检查 json_mode 兼容性或稍后重试）");
  }

  function validateSummary(parsed) {
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, missing: SUMMARY_FIELDS.slice(), parsed: null };
    }
    const missing = SUMMARY_FIELDS.filter((k) => !(k in parsed));
    return { ok: missing.length === 0, missing: missing, parsed: parsed };
  }

  /**
   * 浏览器直连 OpenAI 兼容 /chat/completions。
   * 返回 {text, parsed, model, provider, usage, requestId, finishReason}；失败抛 Error（带 code）。
   * code ∈ config | timeout | network | auth | rate_limit | request | provider | response
   */
  async function callChat(settings, messages, opts, fetchImpl) {
    const o = opts || {};
    const v = validateSettings(settings);
    if (!v.ok) throw aiErr("config", v.error);
    const s = v.settings;
    const f = fetchImpl || (typeof fetch === "function" ? fetch : null);
    if (!f) throw aiErr("network", "当前环境不支持 fetch，无法调用 API");
    const url = s.base_url.replace(/\/+$/, "") + "/chat/completions";
    const body = {
      model: s.model,
      messages: messages,
      temperature: o.temperature == null ? 0.2 : Number(o.temperature),
      max_tokens: o.maxTokens == null ? 900 : Number(o.maxTokens),
      stream: false,
    };
    if (o.jsonMode) body.response_format = { type: "json_object" };
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timeoutMs = Math.max(1000, Number(o.timeoutMs) || 30000);
    let timer = null;
    if (controller) {
      timer = setTimeout(function () { try { controller.abort(); } catch (e) { /* ignore */ } }, timeoutMs);
    }
    let resp;
    try {
      resp = await f(url, {
        method: "POST",
        headers: {
          "Authorization": "Bearer " + s.api_key,
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
        signal: controller ? controller.signal : undefined,
      });
    } catch (e) {
      if (timer) clearTimeout(timer);
      const aborted = e && (e.name === "AbortError" || e.code === 20);
      if (aborted) throw aiErr("timeout", "AI 请求超时（>" + Math.round(timeoutMs / 1000) + "s）");
      throw aiErr("network", "无法连接 AI 服务（网络错误，或该服务未允许浏览器跨域直连）");
    }
    if (timer) clearTimeout(timer);
    const status = Number(resp && resp.status) || 0;
    if (!resp || !resp.ok) {
      let detail = "";
      try {
        const j = await resp.json();
        detail = j && j.error ? (j.error.message || j.error.code || JSON.stringify(j.error)) : (j && (j.message || j.detail)) || "";
      } catch (e) {
        try { detail = await resp.text(); } catch (e2) { detail = ""; }
      }
      detail = truncateText(redact(String(detail || "").replace(/\s+/g, " ").trim(), s.api_key), 200);
      const suffix = detail ? "；" + detail : "";
      if (status === 401 || status === 403) throw aiErr("auth", "AI 鉴权失败（HTTP " + status + "）：请检查密钥是否有效/有权限/余额充足" + suffix, { status: status });
      if (status === 429) throw aiErr("rate_limit", "AI 触发限流或配额上限（HTTP 429）" + suffix, { status: status });
      if (status === 400 || status === 404 || status === 422) throw aiErr("request", "AI 请求被拒绝（HTTP " + status + "）：请检查模型名/参数/接口地址" + suffix, { status: status });
      throw aiErr("provider", "AI 服务返回异常（HTTP " + status + "）" + suffix, { status: status });
    }
    let data;
    try { data = await resp.json(); } catch (e) { throw aiErr("response", "AI 服务返回的不是 JSON"); }
    const choices = data && data.choices;
    if (!Array.isArray(choices) || !choices.length || !choices[0] || !choices[0].message) {
      throw aiErr("response", "AI 响应缺少 choices/message");
    }
    const text = choices[0].message.content == null ? "" : String(choices[0].message.content);
    // 协议：模型输出若回显完整 API Key（或疑似密钥片段），拒绝展示并提示轮换
    if ((Proto && typeof Proto.containsSecret === "function" && Proto.containsSecret(text, s.api_key)) ||
        (!Proto && (text.indexOf(s.api_key) >= 0 || /(?:sk-[A-Za-z0-9_\-]{20,}|github_pat_[A-Za-z0-9_]{30,})/.test(text)))) {
      throw aiErr("key_leak", "AI 响应包含疑似 API 密钥片段，已拒绝展示；请立即到供应商控制台作废并重新生成密钥", { status: status });
    }
    let parsed = null;
    if (o.jsonMode) parsed = parseJsonText(text);
    const u = (data && data.usage) || {};
    return {
      text: text,
      parsed: parsed,
      model: String((data && data.model) || s.model),
      provider: "openai_compatible",
      usage: {
        prompt_tokens: numOrNull(u.prompt_tokens),
        completion_tokens: numOrNull(u.completion_tokens),
        total_tokens: numOrNull(u.total_tokens),
      },
      requestId: data && data.id ? String(data.id) : null,
      finishReason: choices[0].finish_reason || null,
    };
  }

  async function testConnection(settings, fetchImpl) {
    const v = validateSettings(settings);
    if (!v.ok) throw aiErr("config", v.error);
    const t0 = now();
    const res = await callChat(
      v.settings,
      [{ role: "system", content: "你是连通性测试助手，只回复 OK。" }, { role: "user", content: "ping" }],
      { jsonMode: false, maxTokens: 8, temperature: 0, timeoutMs: 20000 },
      fetchImpl
    );
    return { ok: true, model: res.model, latencyMs: Math.round(now() - t0), sample: String(res.text || "").slice(0, 40) };
  }

  return {
    VERSION: VERSION,
    CFG_KEY: CFG_KEY,
    DEFAULTS: DEFAULTS,
    MAX_PAYLOAD_CHARS: MAX_PAYLOAD_CHARS,
    SUMMARY_FIELDS: SUMMARY_FIELDS,
    SYSTEM_PROMPT: SYSTEM_PROMPT,
    isLocalLocation: isLocalLocation,
    isAiAllowedLocation: isAiAllowedLocation,
    normalizeSettings: normalizeSettings,
    validateSettings: validateSettings,
    maskKey: maskKey,
    redact: redact,
    buildDailyReviewPayload: buildDailyReviewPayload,
    buildDailyReviewMessages: buildDailyReviewMessages,
    buildProposalPayload: buildProposalPayload,
    buildProposalMessages: buildProposalMessages,
    dataPipelineSection: dataPipelineSection,
    parseJsonText: parseJsonText,
    validateSummary: validateSummary,
    callChat: callChat,
    testConnection: testConnection,
  };
});
