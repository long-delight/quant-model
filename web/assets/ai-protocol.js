/* AI 研究协议执行器（浏览器 / Node 通用，UMD：window.AIProtocol）
 *
 * 职责：
 * 1) 读取协议（浏览器：window.QUANT_AI_PROTOCOL，由 web/data/ai_protocol.js 生成；
 *    Node：require config/ai_protocol.json）；
 * 2) 按协议组装系统提示词 / 用户消息 / 修复提示；
 * 3) 按协议校验任务输出（daily_review / factor_proposal / freeform）：结构、引用真实性、
 *    提案硬约束（权重范围/步长/白名单/必填标志）、合规声明、密钥泄露；
 * 4) runTask：调用注入的 callChat（ai-local.js），校验失败按协议最多修复 1 次；
 * 5) 加密保险库：PBKDF2-SHA256 + AES-GCM 加密「记住」的 API Key（磁盘无明文）；
 * 6) 新闻按日期裁剪，供 AI 提示词引用。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory(root);
  else root.AIProtocol = factory(root);
})(typeof self !== "undefined" ? self : this, function (root) {
  "use strict";

  const G = typeof globalThis !== "undefined" ? globalThis : root;
  const NEWS_REF_RE = /^news:[a-z0-9_-]+$/;
  const FIELD_REF_RE = /^[a-z][a-z0-9_]*(\.[a-z0-9_]+|\[[0-9]+\])*$/;
  const SECRET_RE = /(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{20,}|sk-ant-[A-Za-z0-9_\-]{20,}|github_pat_[A-Za-z0-9_]{30,}|gh[pousr]_[A-Za-z0-9]{30,})/;
  const REF_TOKEN_RE = /([a-z0-9_]+)|\[([0-9]+)\]/g;
  const PBKDF2_ITER = 150000;

  function loadProtocol() {
    if (root && root.QUANT_AI_PROTOCOL && typeof root.QUANT_AI_PROTOCOL === "object") return root.QUANT_AI_PROTOCOL;
    if (typeof G !== "undefined" && G.QUANT_AI_PROTOCOL && typeof G.QUANT_AI_PROTOCOL === "object") return G.QUANT_AI_PROTOCOL;
    if (typeof require === "function") {
      try { return require("../../config/ai_protocol.json"); } catch (e) { /* 浏览器环境忽略 */ }
    }
    return null;
  }

  let PROTOCOL = loadProtocol();

  function getProtocol(p) { return p || PROTOCOL; }
  function version(p) { const x = getProtocol(p); return x ? String(x.version || "") : ""; }
  function disclaimer(p) { const x = getProtocol(p); return x ? String((x.content_boundaries || {}).disclaimer || "") : ""; }
  function systemPrompt(p) {
    const x = getProtocol(p);
    if (!x) return "";
    return (x.system_prompt || []).join("\n").replace(/\{version\}/g, version(x));
  }
  function taskSpec(task, p) { const x = getProtocol(p); return x && x.tasks ? x.tasks[task] || null : null; }

  function repairPrompt(errors, p) {
    const x = getProtocol(p);
    const lines = (x && x.error_handling && x.error_handling.repair_prompt) || [];
    const errs = (errors || []).slice(0, 8).map((e) => String(e)).join("；") || "输出不符合协议";
    return lines.map((s) => String(s).replace(/\{errors\}/g, errs)).join("\n");
  }

  function maxPayloadChars(p) {
    const x = getProtocol(p);
    const n = x && x.validation && Number(x.validation.max_payload_chars);
    return Number.isFinite(n) && n > 0 ? n : 6000;
  }

  function truncateText(s, limit) {
    const t = String(s == null ? "" : s);
    if (t.length <= limit) return t;
    return t.slice(0, limit) + "\n…（内容过长，已截断）";
  }

  function jsonForPrompt(payload, limit) {
    let t;
    try { t = JSON.stringify(payload, null, 1); } catch (e) { t = String(payload); }
    return truncateText(t == null ? "" : t, limit || maxPayloadChars());
  }

  /** 按协议构造消息：system = 协议系统提示词；user = 任务说明 + 数据 + 输出契约。 */
  function buildMessages(task, payload, p) {
    const x = getProtocol(p);
    if (!x) throw new Error("AI 协议未加载（缺少 config/ai_protocol.json / data/ai_protocol.js）");
    const spec = taskSpec(task, x);
    if (!spec) throw new Error("协议未定义任务：" + task);
    const sys = systemPrompt(x);
    const specText = (spec.output_spec || []).join("\n");
    const data = payload && typeof payload === "object" ? payload : {};
    const payloadLimit = Number(spec.max_payload_chars) > 0 ? Number(spec.max_payload_chars) : maxPayloadChars(x);
    let user = "";
    if (task === "daily_review") {
      user = "以下是 A 股某个交易日收盘后的结构化复盘数据（JSON，可能因长度被截断）。\n" +
        "news 为按日期整理的公开新闻/公告（id 形如 ths-xxxx / sina-xxxx / cninfo-xxxx，引用格式 news:<id>）；" +
        "新闻可能发布于 trade_date 之后（盘后/次日），引用须写明日期，不得倒推为 trade_date 当日已知。\n" +
        "请只依据这些数据写盘后复盘摘要，事实性结论必须给出 citations 引用。\n\n" +
        "```json\n" + jsonForPrompt(data, payloadLimit) + "\n```\n\n" + specText;
    } else if (task === "factor_proposal") {
      user = "以下是当前因子权重、因子 IC/验证/回测摘要、近期市场与新闻（JSON，可能因长度被截断；新闻引用格式 news:<id>）。\n" +
        "请只依据这些数据提出受约束的因子调整提案；你只能提案（status=proposed、auto_apply=false），不得声称已生效。\n" +
        "proposals 为空数组是允许的（没有把握时不要硬提）。\n\n" +
        "```json\n" + jsonForPrompt(data, payloadLimit) + "\n```\n\n" + specText;
    } else if (task === "market_brief") {
      const sess = (data.session && typeof data.session === "object") ? data.session : {};
      user = "以下是 A 股某个时点的自动分析数据（JSON，可能因长度被截断）：realtime 为实时行情快照" +
        "（指数、涨跌家数、成交额、领涨/领跌行业板块、7x24 快讯），market 为最近交易日复盘数据，news 为公开新闻/公告" +
        "（引用格式 news:<id>，须写明日期）。session 标明当前时点：" + (sess.slot_label || sess.slot || "未标注") +
        "，请按该时点口径分析（盘前/午间/盘中/盘后）。\n" +
        "请只依据这些数据输出该时点的市场分析、关键要点、关注建议与风险提示；事实性结论必须给出 citations 引用。\n\n" +
        "```json\n" + jsonForPrompt(data, payloadLimit) + "\n```\n\n" + specText;
    } else if (task === "freeform") {
      const prompt = String(data.prompt || "").trim();
      const ctx = data.context;
      let ctxText = "";
      if (ctx !== undefined && ctx !== null && ctx !== "") {
        if (typeof ctx === "string") ctxText = truncateText(ctx, 4000);
        else {
          let s;
          try { s = JSON.stringify(ctx, null, 1); } catch (e) { s = String(ctx); }
          ctxText = truncateText(s, 4000);
        }
      }
      user = prompt + (ctxText ? "\n\n补充上下文（可能已截断）：\n" + ctxText : "") + (specText ? "\n\n" + specText : "");
    } else {
      user = "```json\n" + jsonForPrompt(data, payloadLimit) + "\n```\n\n" + specText;
    }
    return [
      { role: "system", content: sys },
      { role: "user", content: user },
    ];
  }

  function buildRepairMessages(task, payload, prevText, errors, p) {
    const base = buildMessages(task, payload, p);
    return base.concat([
      { role: "assistant", content: truncateText(String(prevText == null ? "" : prevText), 3000) },
      { role: "user", content: repairPrompt(errors, p) },
    ]);
  }

  // ------------------------------------------------------------ 引用与密钥

  function isValidRefFormat(ref) {
    if (typeof ref !== "string") return false;
    const r = ref.trim();
    return NEWS_REF_RE.test(r) || FIELD_REF_RE.test(r);
  }

  function newsIds(payload) {
    const out = {};
    const news = payload && typeof payload === "object" ? payload.news : null;
    if (!news || typeof news !== "object") return out;
    if (Array.isArray(news)) {
      news.forEach((it) => { if (it && it.id) out[String(it.id)] = 1; });
      return out;
    }
    (Array.isArray(news.by_date) ? news.by_date : []).forEach((g) => {
      ((g && g.items) || []).forEach((it) => { if (it && it.id) out[String(it.id)] = 1; });
    });
    (Array.isArray(news.items) ? news.items : []).forEach((it) => { if (it && it.id) out[String(it.id)] = 1; });
    return out;
  }

  function resolveRef(payload, ref) {
    if (!payload || typeof payload !== "object" || typeof ref !== "string") return { exists: false, value: undefined };
    const r = ref.trim();
    if (r.indexOf("news:") === 0) {
      if (!NEWS_REF_RE.test(r)) return { exists: false, value: undefined };
      return { exists: !!newsIds(payload)[r.slice(5)], value: undefined };
    }
    if (!FIELD_REF_RE.test(r)) return { exists: false, value: undefined };
    let cur = payload;
    let pos = 0;
    let m;
    REF_TOKEN_RE.lastIndex = 0;
    while ((m = REF_TOKEN_RE.exec(r)) !== null) {
      if (m.index !== pos && r.slice(pos, m.index) !== ".") return { exists: false, value: undefined };
      pos = REF_TOKEN_RE.lastIndex;
      if (m[1] !== undefined) {
        if (cur === null || typeof cur !== "object" || Array.isArray(cur) || !Object.prototype.hasOwnProperty.call(cur, m[1])) return { exists: false, value: undefined };
        cur = cur[m[1]];
      } else {
        const i = Number(m[2]);
        if (!Array.isArray(cur) || i >= cur.length) return { exists: false, value: undefined };
        cur = cur[i];
      }
    }
    if (pos !== r.length) return { exists: false, value: undefined };
    if (cur === undefined || cur === null) return { exists: false, value: undefined };
    return { exists: true, value: cur };
  }

  function containsSecret(text, secret) {
    const t = String(text == null ? "" : text);
    if (secret && String(secret).length >= 8 && t.indexOf(String(secret)) >= 0) return true;
    return SECRET_RE.test(t);
  }

  function redactKey(text, secret) {
    let t = String(text == null ? "" : text);
    if (secret && String(secret).length >= 6) t = t.split(String(secret)).join("***");
    return t.replace(SECRET_RE, "***");
  }

  // ------------------------------------------------------------ 校验

  function numOrNull(v) {
    if (typeof v === "number" && Number.isFinite(v)) return v;
    return null;
  }
  function isStrArray(v) { return Array.isArray(v) && v.every((x) => typeof x === "string" && x.trim() !== ""); }

  function checkStringList(obj, key, maxItems, errors) {
    const val = obj[key];
    if (!Array.isArray(val)) { errors.push(key + " 必须是字符串数组"); return; }
    if (val.length > maxItems) errors.push(key + " 最多 " + maxItems + " 条（当前 " + val.length + "）");
    val.forEach((x, i) => { if (typeof x !== "string" || !x.trim()) errors.push(key + "[" + i + "] 必须是非空字符串"); });
  }

  function checkCitations(citations, payload, protocol, errors) {
    const rules = protocol.citation_rules || {};
    const maxC = Number(rules.max_citations) || 12;
    const maxRefs = Number(rules.max_refs_per_claim) || 3;
    if (!Array.isArray(citations)) { errors.push("citations 必须是数组"); return; }
    if (citations.length > maxC) errors.push("citations 最多 " + maxC + " 条（当前 " + citations.length + "）");
    citations.forEach((c, i) => {
      if (!c || typeof c !== "object" || Array.isArray(c)) { errors.push("citations[" + i + "] 必须是对象"); return; }
      if (typeof c.claim !== "string" || !c.claim.trim()) errors.push("citations[" + i + "].claim 必须是非空字符串");
      if (!Array.isArray(c.refs) || !c.refs.length) { errors.push("citations[" + i + "].refs 必须是非空数组"); return; }
      if (c.refs.length > maxRefs) errors.push("citations[" + i + "].refs 最多 " + maxRefs + " 个");
      c.refs.forEach((r) => {
        if (!isValidRefFormat(r)) errors.push("citations[" + i + "].refs 含非法引用格式：" + String(r).slice(0, 40));
        else if (payload && !resolveRef(payload, r).exists) errors.push("citations[" + i + "].refs 引用了本次 payload 中不存在的内容：" + String(r).slice(0, 60));
      });
    });
  }

  function validateDailyReview(parsed, payload, protocol, errors) {
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) { errors.push("输出必须是 JSON 对象"); return; }
    const spec = (protocol.tasks || {}).daily_review || {};
    const limits = spec.max_items || {};
    const disc = disclaimer(protocol);
    const summary = parsed.summary;
    if (typeof summary !== "string" || !summary.trim()) errors.push("summary 必须是非空字符串");
    else if (summary.length > (Number(limits.summary) || 180)) errors.push("summary 超过 " + limits.summary + " 字");
    const kp = parsed.key_points;
    if (!Array.isArray(kp)) errors.push("key_points 必须是字符串数组");
    else {
      if (kp.length > (Number(limits.key_points) || 6)) errors.push("key_points 最多 " + limits.key_points + " 条");
      const kpMax = Number(limits.key_point_chars) || 80;
      kp.forEach((x, i) => {
        if (typeof x !== "string" || !x.trim()) errors.push("key_points[" + i + "] 必须是非空字符串");
        else if (x.length > kpMax) errors.push("key_points[" + i + "] 超过 " + kpMax + " 字");
      });
    }
    checkStringList(parsed, "risks", Number(limits.risks) || 4, errors);
    checkStringList(parsed, "data_gaps", Number(limits.data_gaps) || 4, errors);
    if (!("citations" in parsed)) errors.push("缺少 citations 字段（事实性结论需给出数据/新闻引用）");
    else {
      checkCitations(parsed.citations, payload, protocol, errors);
      if (Array.isArray(parsed.citations) && parsed.citations.length === 0) {
        if (!(Array.isArray(parsed.data_gaps) && parsed.data_gaps.length > 0)) errors.push("citations 为空时必须在 data_gaps 说明原因");
      }
    }
    if (parsed.compliance !== disc) errors.push("compliance 必须为固定文本「" + disc + "」");
  }

  function validateMarketBrief(parsed, payload, protocol, errors) {
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) { errors.push("输出必须是 JSON 对象"); return; }
    const spec = (protocol.tasks || {}).market_brief || {};
    const limits = spec.max_items || {};
    const disc = disclaimer(protocol);
    const summary = parsed.summary;
    if (typeof summary !== "string" || !summary.trim()) errors.push("summary 必须是非空字符串");
    else if (summary.length > (Number(limits.summary) || 180)) errors.push("summary 超过 " + (limits.summary || 180) + " 字");
    const kp = parsed.key_points;
    if (!Array.isArray(kp)) errors.push("key_points 必须是字符串数组");
    else {
      if (kp.length > (Number(limits.key_points) || 6)) errors.push("key_points 最多 " + (limits.key_points || 6) + " 条");
      const kpMax = Number(limits.key_point_chars) || 90;
      kp.forEach((x, i) => {
        if (typeof x !== "string" || !x.trim()) errors.push("key_points[" + i + "] 必须是非空字符串");
        else if (x.length > kpMax) errors.push("key_points[" + i + "] 超过 " + kpMax + " 字");
      });
    }
    const sug = parsed.suggestions;
    if (!Array.isArray(sug)) errors.push("suggestions 必须是字符串数组");
    else {
      if (sug.length > (Number(limits.suggestions) || 5)) errors.push("suggestions 最多 " + (limits.suggestions || 5) + " 条");
      const sgMax = Number(limits.suggestion_chars) || 90;
      sug.forEach((x, i) => {
        if (typeof x !== "string" || !x.trim()) errors.push("suggestions[" + i + "] 必须是非空字符串");
        else if (x.length > sgMax) errors.push("suggestions[" + i + "] 超过 " + sgMax + " 字");
      });
      if (!sug.length) errors.push("suggestions 至少 1 条（若无建议请在 risks 说明，不能留空）");
    }
    checkStringList(parsed, "risks", Number(limits.risks) || 4, errors);
    checkStringList(parsed, "data_gaps", Number(limits.data_gaps) || 4, errors);
    if (!("citations" in parsed)) errors.push("缺少 citations 字段（事实性结论需给出数据/新闻引用）");
    else {
      checkCitations(parsed.citations, payload, protocol, errors);
      if (Array.isArray(parsed.citations) && parsed.citations.length === 0) {
        if (!(Array.isArray(parsed.data_gaps) && parsed.data_gaps.length > 0)) errors.push("citations 为空时必须在 data_gaps 说明原因");
      }
    }
    if (parsed.compliance !== disc) errors.push("compliance 必须为固定文本「" + disc + "」");
  }

  function weightMap(payload) {
    const out = {};
    if (!payload || typeof payload !== "object") return out;
    const w = (payload.scores && payload.scores.weights) || (Array.isArray(payload.weights) ? payload.weights : null);
    const rows = Array.isArray(w) ? w : (w && typeof w === "object" ? Object.keys(w).map((k) => ({ key: k, weight: w[k] })) : []);
    rows.forEach((r) => { if (r && r.key != null && numOrNull(r.weight) != null) out[String(r.key)] = r.weight; });
    if (!Object.keys(out).length && payload.factors && Array.isArray(payload.factors.implemented)) {
      payload.factors.implemented.forEach((r) => { if (r && r.key != null && numOrNull(r.weight) != null) out[String(r.key)] = r.weight; });
    }
    return out;
  }

  function thresholdMap(payload) {
    const out = {};
    if (!payload || typeof payload !== "object") return out;
    const th = payload.thresholds;
    if (Array.isArray(th)) th.forEach((x) => { if (x && x.key != null) out[String(x.key)] = x; });
    else if (th && typeof th === "object") Object.keys(th).forEach((k) => { if (th[k] && typeof th[k] === "object") out[k] = th[k]; });
    return out;
  }

  function validateFactorProposal(parsed, payload, protocol, errors) {
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) { errors.push("输出必须是 JSON 对象"); return; }
    const rules = protocol.adjustment_rules || {};
    const limits = rules.limits || {};
    const spec = (protocol.tasks || {}).factor_proposal || {};
    const cons = spec.constraints || {};
    const disc = disclaimer(protocol);
    (cons.required_output_fields || ["protocol_version", "as_of", "summary", "proposals", "data_gaps", "compliance"]).forEach((k) => {
      if (!(k in parsed)) errors.push("缺少字段 " + k);
    });
    if (parsed.protocol_version !== undefined && parsed.protocol_version !== "" && String(parsed.protocol_version) !== version(protocol)) {
      errors.push("protocol_version 应为 " + version(protocol));
    }
    if (typeof parsed.as_of !== "string" || !parsed.as_of.trim()) errors.push("as_of 必须是非空日期字符串");
    else if (payload && (payload.as_of || payload.trade_date) && String(parsed.as_of) !== String(payload.as_of || payload.trade_date)) {
      errors.push("as_of 应与输入数据日一致（" + (payload.as_of || payload.trade_date) + "）");
    }
    if (typeof parsed.summary !== "string" || !parsed.summary.trim()) errors.push("summary 必须是非空字符串");
    else if (parsed.summary.length > 220) errors.push("summary 超过 220 字");
    checkStringList(parsed, "data_gaps", 4, errors);
    if (parsed.compliance !== disc) errors.push("compliance 必须为固定文本「" + disc + "」");

    const props = parsed.proposals;
    if (!Array.isArray(props)) { errors.push("proposals 必须是数组"); return; }
    const maxP = Number(spec.max_proposals || limits.max_proposals) || 5;
    if (props.length > maxP) errors.push("proposals 最多 " + maxP + " 条（当前 " + props.length + "）");
    const wmin = Number(limits.weight_min == null ? 0 : limits.weight_min);
    const wmax = Number(limits.weight_max == null ? 2 : limits.weight_max);
    const step = Number(limits.weight_step_max == null ? 0.2 : limits.weight_step_max);
    const allowed = cons.types || ["factor_weight", "factor_enable", "factor_disable", "threshold"];
    const reqFields = cons.required_proposal_fields || ["type", "factor", "current", "proposed", "rationale", "evidence_refs", "expected_effect", "risks", "backtest_required", "auto_apply", "status"];
    const wmap = weightMap(payload);
    const tmap = thresholdMap(payload);
    const hasPayload = !!(payload && typeof payload === "object");
    const seen = {};
    props.forEach((pr, i) => {
      const pre = "proposals[" + i + "]";
      if (!pr || typeof pr !== "object" || Array.isArray(pr)) { errors.push(pre + " 必须是对象"); return; }
      reqFields.forEach((k) => { if (!(k in pr)) errors.push(pre + " 缺少字段 " + k); });
      const ptype = String(pr.type || "");
      const factor = String(pr.factor || "");
      if (allowed.indexOf(ptype) < 0) errors.push(pre + ".type 非法：" + (ptype || "(空)") + "（仅允许 " + allowed.join(", ") + "）");
      if (!factor) errors.push(pre + ".factor 不能为空");
      else if (seen[factor]) errors.push(pre + ".factor 重复提案：" + factor);
      seen[factor] = 1;
      const cur = numOrNull(pr.current), prop = numOrNull(pr.proposed);
      if (cur === null || prop === null) errors.push(pre + ".current / proposed 必须是数字");
      if (String(pr.rationale || "").trim().length < (Number(limits.min_rationale_chars) || 12)) errors.push(pre + ".rationale 至少 " + (limits.min_rationale_chars || 12) + " 字");
      if (!String(pr.expected_effect || "").trim()) errors.push(pre + ".expected_effect 不能为空");
      if (!isStrArray(pr.risks) || !pr.risks.length) errors.push(pre + ".risks 至少 1 条非空风险说明");
      if (!Array.isArray(pr.evidence_refs) || pr.evidence_refs.length < (Number(limits.min_evidence_refs) || 1)) errors.push(pre + ".evidence_refs 至少 " + (limits.min_evidence_refs || 1) + " 个引用");
      else {
        if (pr.evidence_refs.length > 4) errors.push(pre + ".evidence_refs 最多 4 个");
        pr.evidence_refs.forEach((r) => {
          if (!isValidRefFormat(r)) errors.push(pre + ".evidence_refs 含非法引用格式：" + String(r).slice(0, 40));
          else if (hasPayload && !resolveRef(payload, r).exists) errors.push(pre + ".evidence_refs 引用了本次 payload 中不存在的内容：" + String(r).slice(0, 60));
        });
      }
      const flags = limits.required_flags || {};
      if (pr.backtest_required !== true) errors.push(pre + ".backtest_required 必须为 true");
      if (pr.auto_apply !== false) errors.push(pre + ".auto_apply 必须为 false（提案不得自动生效）");
      if (String(pr.status || "") !== String(flags.status || "proposed")) errors.push(pre + ".status 必须为 proposed");

      if (ptype === "factor_weight" || ptype === "factor_enable" || ptype === "factor_disable") {
        if (hasPayload && Object.keys(wmap).length && factor && !(factor in wmap)) errors.push(pre + ".factor 不在可调因子清单（payload.scores.weights / factors.implemented）中：" + factor);
        if (hasPayload && (factor in wmap) && cur !== null && Math.abs(cur - wmap[factor]) > 1e-6) errors.push(pre + ".current 与当前权重不一致（当前 " + wmap[factor] + "）");
        if (cur !== null && prop !== null) {
          if (prop < wmin - 1e-9 || prop > wmax + 1e-9) errors.push(pre + ".proposed 超出权重范围 " + wmin + "~" + wmax);
          if (Math.abs(prop - cur) > step + 1e-9) errors.push(pre + " 单次变化幅度超过 " + step + "（" + cur + "→" + prop + "）；请分步或缩小幅度");
        }
        if (ptype === "factor_enable" && cur !== null && cur > 0) errors.push(pre + " factor_enable 要求 current=0（当前 " + cur + "）");
        if (ptype === "factor_disable" && prop !== null && Math.abs(prop) > 1e-9) errors.push(pre + " factor_disable 的 proposed 应为 0");
      } else if (ptype === "threshold") {
        const info = tmap[factor];
        if (hasPayload && !info) errors.push(pre + " 阈值未在 payload.thresholds 白名单中：" + factor);
        else if (info) {
          const tmin = numOrNull(info.min), tmax = numOrNull(info.max), tstep = numOrNull(info.step_max);
          if (info.current != null && cur !== null && Math.abs(cur - Number(info.current)) > 1e-6) errors.push(pre + ".current 与白名单当前值不一致（当前 " + info.current + "）");
          if (prop !== null) {
            if (tmin !== null && prop < tmin) errors.push(pre + ".proposed 低于阈值下限 " + tmin);
            if (tmax !== null && prop > tmax) errors.push(pre + ".proposed 高于阈值上限 " + tmax);
            if (cur !== null && tstep !== null && Math.abs(prop - cur) > tstep + 1e-9) errors.push(pre + " 单次阈值变化超过 " + tstep);
          }
        }
      }
    });
  }

  function softWarnings(parsed, protocol) {
    let text;
    try { text = JSON.stringify(parsed); } catch (e) { text = String(parsed); }
    const phrases = (protocol.validation && protocol.validation.soft_risk_phrases) || [];
    return phrases.filter((w) => text.indexOf(w) >= 0).map((w) => "出现需复核表述：" + w);
  }

  /** 按协议校验输出；返回 { ok, errors, warnings, code }，code ∈ ok|protocol|key_leak */
  function validate(task, parsed, payload, opts, protocol) {
    const o = opts || {};
    const p = getProtocol(protocol);
    if (!p) return { ok: false, errors: ["AI 协议未加载"], warnings: [], code: "protocol" };
    const text = o.text != null ? String(o.text) : (typeof parsed === "string" ? parsed : "");
    if (text && containsSecret(text, o.secret)) {
      return { ok: false, errors: ["输出包含疑似 API 密钥片段，已拒绝展示"], warnings: [], code: "key_leak" };
    }
    const errors = [];
    if (task === "daily_review") validateDailyReview(parsed, payload, p, errors);
    else if (task === "market_brief") validateMarketBrief(parsed, payload, p, errors);
    else if (task === "factor_proposal") validateFactorProposal(parsed, payload, p, errors);
    else if (task === "freeform") {
      const raw = text || (typeof parsed === "string" ? parsed : "");
      const maxChars = Number((taskSpec("freeform", p) || {}).max_chars) || 1200;
      if (!raw.trim()) errors.push("输出必须是非空文本");
      else if (raw.length > maxChars) errors.push("输出超过 " + maxChars + " 字");
    }
    const warnings = softWarnings(parsed, p);
    return { ok: errors.length === 0, errors: errors, warnings: warnings, code: errors.length ? "protocol" : "ok" };
  }

  const TASK_OPTS = {
    daily_review: { jsonMode: true, maxTokens: 1000, temperature: 0.2, timeoutMs: 30000 },
    market_brief: { jsonMode: true, maxTokens: 1200, temperature: 0.25, timeoutMs: 35000 },
    factor_proposal: { jsonMode: true, maxTokens: 1400, temperature: 0.3, timeoutMs: 35000 },
    freeform: { jsonMode: false, maxTokens: 900, temperature: 0.3, timeoutMs: 30000 },
  };

  /**
   * 按协议执行任务：构造消息 → callChat → 校验；protocol 失败时按协议最多修复 1 次。
   * 返回 { res, validation, attempts, repaired, messages }；网络/鉴权等错误由 callChat 抛出（带 code）。
   */
  async function runTask(o) {
    const opts = o || {};
    const task = String(opts.task || "");
    const p = getProtocol(opts.protocol);
    if (!p) throw new Error("AI 协议未加载");
    const payload = opts.payload || {};
    const callChat = opts.callChat;
    if (typeof callChat !== "function") throw new Error("runTask 需要注入 callChat");
    const secret = opts.secret || (opts.settings && opts.settings.api_key) || "";
    const baseOpts = Object.assign({}, TASK_OPTS[task] || TASK_OPTS.freeform, opts.callOpts || {});
    const messages = buildMessages(task, payload, p);
    let res = await callChat(opts.settings, messages, baseOpts, opts.fetchImpl);
    const check = (r) => validate(task, task === "freeform" ? r.text : r.parsed, payload, { secret: secret, text: r.text }, p);
    let validation = check(res);
    let attempts = 1;
    let repaired = false;
    const maxRepair = Number((p.error_handling || {}).max_repair_attempts) || 0;
    if (validation.code === "key_leak") return { res: res, validation: validation, attempts: attempts, repaired: repaired, messages: messages };
    while (!validation.ok && validation.code === "protocol" && task !== "freeform" && repaired === false && maxRepair > 0) {
      repaired = true;
      attempts += 1;
      const fixMsgs = buildRepairMessages(task, payload, res.text, validation.errors, p);
      res = await callChat(opts.settings, fixMsgs, baseOpts, opts.fetchImpl);
      validation = check(res);
    }
    return { res: res, validation: validation, attempts: attempts, repaired: repaired, messages: messages };
  }

  // ------------------------------------------------------------ 新闻（供 AI 引用）

  /** 从 data.news 裁剪给 AI 的精简列表：默认最近 2 个日期、每日 5 条、摘要 ≤56 字。 */
  function newsForPrompt(news, opts) {
    const o = opts || {};
    const maxDates = Number(o.maxDates) || 2;
    const perDate = Number(o.perDate) || 5;
    const sumChars = Number(o.summaryChars) || 56;
    const out = [];
    if (!news || typeof news !== "object") return out;
    (Array.isArray(news.by_date) ? news.by_date : []).slice(0, maxDates).forEach((g) => {
      ((g && g.items) || []).slice(0, perDate).forEach((it) => {
        if (!it || !it.id) return;
        out.push({
          id: it.id,
          date: it.d || null,
          source: it.s || null,
          title: it.t || null,
          summary: String(it.sm || "").slice(0, sumChars),
        });
      });
    });
    return out;
  }

  // ------------------------------------------------------------ 加密保险库（WebCrypto，磁盘无明文）

  function vaultErr(code, message) { const e = new Error(message); e.code = code; return e; }

  function cryptoApi() {
    const c = G && G.crypto ? G.crypto : (root && root.crypto ? root.crypto : null);
    if (!c || !c.subtle || typeof c.getRandomValues !== "function") return null;
    return c;
  }
  function cryptoAvailable() { return !!(cryptoApi() && typeof TextEncoder !== "undefined"); }

  function bytesToB64(bytes) {
    let bin = "";
    const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
    for (let i = 0; i < arr.length; i += 1) bin += String.fromCharCode(arr[i]);
    if (typeof btoa === "function") return btoa(bin);
    return Buffer.from(bin, "binary").toString("base64");
  }
  function b64ToBytes(b64) {
    if (typeof atob === "function") {
      const bin = atob(String(b64 || ""));
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
      return out;
    }
    return new Uint8Array(Buffer.from(String(b64 || ""), "base64"));
  }

  async function deriveKey(passphrase, salt, iterations) {
    const c = cryptoApi();
    const enc = new TextEncoder();
    const base = await c.subtle.importKey("raw", enc.encode(String(passphrase)), { name: "PBKDF2" }, false, ["deriveKey"]);
    return c.subtle.deriveKey(
      { name: "PBKDF2", salt: salt, iterations: iterations, hash: "SHA-256" },
      base,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"]
    );
  }

  /** 用口令加密密钥：返回 {v, alg, kdf, iter, salt, iv, ct}（全部 base64，不含明文）。 */
  async function encryptSecret(plain, passphrase, opts) {
    const c = cryptoApi();
    if (!c) throw vaultErr("crypto", "当前浏览器不支持 WebCrypto，无法加密保存（可改用「仅本次会话」）");
    const p = String(passphrase || "");
    if (p.length < 6) throw vaultErr("passphrase", "解锁口令至少 6 位");
    const text = String(plain == null ? "" : plain);
    if (!text) throw vaultErr("config", "密钥为空");
    const iterations = (opts && Number(opts.iterations)) || PBKDF2_ITER;
    const salt = c.getRandomValues(new Uint8Array(16));
    const iv = c.getRandomValues(new Uint8Array(12));
    const key = await deriveKey(p, salt, iterations);
    const ct = await c.subtle.encrypt({ name: "AES-GCM", iv: iv }, key, new TextEncoder().encode(text));
    const blob = {
      v: 1, alg: "AES-GCM", kdf: "PBKDF2-SHA256", iter: iterations,
      salt: bytesToB64(salt), iv: bytesToB64(iv), ct: bytesToB64(new Uint8Array(ct)),
    };
    return blob;
  }

  /** 解密；口令错误或密文损坏时抛错 code=passphrase。 */
  async function decryptSecret(blob, passphrase) {
    const c = cryptoApi();
    if (!c) throw vaultErr("crypto", "当前浏览器不支持 WebCrypto，无法解锁");
    const b = blob && typeof blob === "object" ? blob : null;
    if (!b || !b.ct || !b.salt || !b.iv) throw vaultErr("vault", "本机保存的密文格式不正确");
    const iterations = Number(b.iter) || PBKDF2_ITER;
    const key = await deriveKey(String(passphrase || ""), b64ToBytes(b.salt), iterations);
    let pt;
    try {
      pt = await c.subtle.decrypt({ name: "AES-GCM", iv: b64ToBytes(b.iv) }, key, b64ToBytes(b.ct));
    } catch (e) {
      throw vaultErr("passphrase", "解锁口令错误或密文已损坏");
    }
    return new TextDecoder().decode(new Uint8Array(pt));
  }

  return {
    version: version,
    getProtocol: getProtocol,
    setProtocol: function (p) { if (p && typeof p === "object") PROTOCOL = p; return PROTOCOL; },
    disclaimer: disclaimer,
    systemPrompt: systemPrompt,
    taskSpec: taskSpec,
    repairPrompt: repairPrompt,
    maxPayloadChars: maxPayloadChars,
    truncateText: truncateText,
    jsonForPrompt: jsonForPrompt,
    buildMessages: buildMessages,
    buildRepairMessages: buildRepairMessages,
    isValidRefFormat: isValidRefFormat,
    resolveRef: resolveRef,
    containsSecret: containsSecret,
    redactKey: redactKey,
    validate: validate,
    softWarnings: softWarnings,
    runTask: runTask,
    newsForPrompt: newsForPrompt,
    cryptoAvailable: cryptoAvailable,
    encryptSecret: encryptSecret,
    decryptSecret: decryptSecret,
    PBKDF2_ITER: PBKDF2_ITER,
  };
});
