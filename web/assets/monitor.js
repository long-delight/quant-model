/* 盘后监控本地告警引擎（monitor-v1）
 * 纯前端运行：监控清单 / 规则开关 / 阈值 / 告警记录保存在浏览器 localStorage（由 app.js 管理），
 * 不接实时行情、不接 AI、不推送。评估基于 DATA.monitor.candidates（最近交易日收盘快照）。
 * 同一天同一标的同一规则只生成一条告警（id = date|code|rule）；告警只保留最近 ALERT_LIMIT 条。
 * 本文件同时支持浏览器（window.MonitorEngine）与 Node（module.exports）以便单测。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.MonitorEngine = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const VERSION = "monitor-v1";
  const ALERT_LIMIT = 200;
  const WATCH_LIMIT = 100;

  const RULE_DEFS = [
    { key: "limit_up", label: "涨停(估)", desc: "当日按阈值估算为涨停（含连板）" },
    { key: "limit_down", label: "跌停(估)", desc: "当日按阈值估算为跌停" },
    { key: "broken", label: "炸板(估)", desc: "盘中最高触及涨停阈值但收盘未封板" },
    { key: "volume_surge", label: "放量异动", desc: "当日成交额 / 前20日均额 ≥ 阈值倍数", param: "volume_surge_ratio" },
    { key: "pct_up", label: "涨幅超阈值", desc: "当日涨幅 ≥ 阈值（%）", param: "pct_threshold" },
    { key: "pct_down", label: "跌幅超阈值", desc: "当日跌幅 ≥ 阈值（%）", param: "pct_threshold" },
    { key: "new_buy", label: "信号转强", desc: "信号档位进入或加强至「买 / 强买」（仅观察池个股有档位）" },
    { key: "new_sell", label: "信号转弱", desc: "信号档位进入或加强至「卖 / 强卖」（仅观察池个股有档位）" },
  ];
  const RULE_KEYS = RULE_DEFS.map((d) => d.key);
  const DEFAULT_RULES = {
    limit_up: true,
    limit_down: false,
    broken: true,
    volume_surge: true,
    pct_up: false,
    pct_down: false,
    new_buy: true,
    new_sell: true,
  };
  const DEFAULT_PARAMS = { volume_surge_ratio: 2.0, pct_threshold: 5.0 };
  const BUY_LABELS = ["买", "强买"];
  const SELL_LABELS = ["卖", "强卖"];
  const TIER_NUM = { "强卖": -2, "卖": -1, "观望": 0, "买": 1, "强买": 2 };

  function clamp(v, lo, hi, fallback) {
    const n = Number(v);
    if (!Number.isFinite(n)) return fallback;
    return Math.min(hi, Math.max(lo, n));
  }
  function fmtPct(v) {
    if (v == null || !Number.isFinite(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  }

  function createState() {
    return {
      version: VERSION,
      watchlist: [],
      rules: Object.assign({}, DEFAULT_RULES),
      params: Object.assign({}, DEFAULT_PARAMS),
      alerts: [],
      last_eval_date: null,
    };
  }

  function normalizeAlert(a) {
    if (!a || typeof a !== "object" || !a.id) return null;
    return {
      id: String(a.id),
      date: a.date ? String(a.date) : "",
      code: a.code ? String(a.code) : "",
      name: a.name ? String(a.name) : "",
      rule: RULE_KEYS.indexOf(a.rule) >= 0 ? a.rule : "volume_surge",
      rule_label: a.rule_label ? String(a.rule_label) : "",
      detail: a.detail ? String(a.detail) : "",
      value: a.value == null || !Number.isFinite(Number(a.value)) ? null : Number(a.value),
      read: !!a.read,
      ts: a.ts ? String(a.ts) : "",
    };
  }

  function normalizeState(raw) {
    const out = createState();
    let src = raw;
    if (typeof src === "string") {
      try { src = JSON.parse(src); } catch (e) { return out; }
    }
    if (!src || typeof src !== "object") return out;
    if (Array.isArray(src.watchlist)) {
      const seen = {};
      src.watchlist.forEach((c) => {
        const code = String(c || "").trim();
        if (/^\d{6}$/.test(code) && !seen[code] && out.watchlist.length < WATCH_LIMIT) {
          seen[code] = 1;
          out.watchlist.push(code);
        }
      });
    }
    if (src.rules && typeof src.rules === "object") {
      RULE_KEYS.forEach((k) => { if (k in src.rules) out.rules[k] = !!src.rules[k]; });
    }
    if (src.params && typeof src.params === "object") {
      out.params.volume_surge_ratio = Math.round(clamp(src.params.volume_surge_ratio, 0.5, 20, DEFAULT_PARAMS.volume_surge_ratio) * 10) / 10;
      out.params.pct_threshold = Math.round(clamp(src.params.pct_threshold, 0.5, 30, DEFAULT_PARAMS.pct_threshold) * 10) / 10;
    }
    if (Array.isArray(src.alerts)) {
      const ids = {};
      src.alerts.forEach((a) => {
        const n = normalizeAlert(a);
        if (n && !ids[n.id] && out.alerts.length < ALERT_LIMIT) {
          ids[n.id] = 1;
          out.alerts.push(n);
        }
      });
    }
    out.last_eval_date = src.last_eval_date ? String(src.last_eval_date) : null;
    return out;
  }

  function addWatch(state, code) {
    const c = String(code || "").trim();
    if (!/^\d{6}$/.test(c)) return { state, added: false, error: "请输入 6 位股票/ETF 代码" };
    if (state.watchlist.indexOf(c) >= 0) return { state, added: false, error: "已在监控清单中" };
    if (state.watchlist.length >= WATCH_LIMIT) return { state, added: false, error: "监控清单已达上限（" + WATCH_LIMIT + " 只）" };
    return { state: Object.assign({}, state, { watchlist: state.watchlist.concat([c]) }), added: true };
  }

  function removeWatch(state, code) {
    const c = String(code || "");
    return Object.assign({}, state, { watchlist: state.watchlist.filter((x) => x !== c) });
  }

  function setRule(state, key, on) {
    if (RULE_KEYS.indexOf(key) < 0) return state;
    const rules = Object.assign({}, state.rules);
    rules[key] = !!on;
    return Object.assign({}, state, { rules });
  }

  function setParam(state, key, value) {
    if (!(key in DEFAULT_PARAMS)) return state;
    const lim = key === "volume_surge_ratio" ? [0.5, 20] : [0.5, 30];
    const v = Math.round(clamp(value, lim[0], lim[1], DEFAULT_PARAMS[key]) * 10) / 10;
    return Object.assign({}, state, { params: Object.assign({}, state.params, { [key]: v }) });
  }

  function ruleHit(c, rule, params) {
    const p = params || DEFAULT_PARAMS;
    if (!c) return null;
    if (rule === "limit_up") {
      if (!c.lu) return null;
      const st = Number(c.st) || 1;
      return { detail: st > 1 ? "涨停(估) " + st + " 连板" : "涨停(估) 首板", value: st };
    }
    if (rule === "limit_down") {
      if (!c.ld) return null;
      return { detail: "跌停(估) " + fmtPct(c.pc), value: c.pc == null ? null : Number(c.pc) };
    }
    if (rule === "broken") {
      if (!c.br) return null;
      return { detail: "炸板(估) 盘中触及涨停未封（" + fmtPct(c.pc) + "）", value: c.pc == null ? null : Number(c.pc) };
    }
    if (rule === "volume_surge") {
      const r = Number(c.amr);
      if (c.amr == null || !Number.isFinite(r) || r < Number(p.volume_surge_ratio)) return null;
      return {
        detail: "放量 " + r.toFixed(1) + "x（成交 " + (c.am == null ? "—" : Number(c.am).toFixed(2) + " 亿") + "，前20日均额倍数）",
        value: Math.round(r * 100) / 100,
      };
    }
    if (rule === "pct_up") {
      const pc = Number(c.pc);
      if (c.pc == null || !Number.isFinite(pc) || pc < Number(p.pct_threshold)) return null;
      return { detail: "当日涨幅 " + fmtPct(pc), value: pc };
    }
    if (rule === "pct_down") {
      const pc = Number(c.pc);
      if (c.pc == null || !Number.isFinite(pc) || pc > -Number(p.pct_threshold)) return null;
      return { detail: "当日跌幅 " + fmtPct(pc), value: pc };
    }
    if (rule === "new_buy") {
      const t = TIER_NUM[c.tier];
      const prev = TIER_NUM[c.pt];
      if (!c.chg || BUY_LABELS.indexOf(c.tier) < 0 || t == null || !(prev < 1 || t > prev)) return null;
      return { detail: "信号转强 " + (c.pt || "—") + " → " + c.tier + (c.net == null ? "" : "（net " + Number(c.net).toFixed(1) + "）"), value: c.net == null ? null : Number(c.net) };
    }
    if (rule === "new_sell") {
      const t = TIER_NUM[c.tier];
      const prev = TIER_NUM[c.pt];
      if (!c.chg || SELL_LABELS.indexOf(c.tier) < 0 || t == null || !(prev > -1 || t < prev)) return null;
      return { detail: "信号转弱 " + (c.pt || "—") + " → " + c.tier + (c.net == null ? "" : "（net " + Number(c.net).toFixed(1) + "）"), value: c.net == null ? null : Number(c.net) };
    }
    return null;
  }

  function alertId(date, code, rule) {
    return String(date) + "|" + String(code) + "|" + String(rule);
  }

  function evaluate(state, payload, opts) {
    const s = state || createState();
    const list = (payload && payload.candidates) || [];
    const date = (payload && payload.date) || "";
    if (!date) return { state: s, newAlerts: [], hits: [] };
    const now = (opts && opts.now) || new Date().toISOString();
    const byCode = {};
    list.forEach((c) => { if (c && c.c) byCode[c.c] = c; });
    const existing = {};
    s.alerts.forEach((a) => { existing[a.id] = 1; });
    const newAlerts = [];
    const hits = [];
    s.watchlist.forEach((code) => {
      const c = byCode[code];
      if (!c) return;
      RULE_DEFS.forEach((def) => {
        if (!s.rules[def.key]) return;
        const hit = ruleHit(c, def.key, s.params);
        if (!hit) return;
        const id = alertId(date, code, def.key);
        hits.push({ id, code, name: c.n || code, rule: def.key, rule_label: def.label, detail: hit.detail, value: hit.value == null ? null : hit.value });
        if (!existing[id]) {
          existing[id] = 1;
          newAlerts.push({
            id,
            date,
            code,
            name: c.n || code,
            rule: def.key,
            rule_label: def.label,
            detail: hit.detail,
            value: hit.value == null ? null : hit.value,
            read: false,
            ts: now,
          });
        }
      });
    });
    const alerts = newAlerts.length ? newAlerts.concat(s.alerts).slice(0, ALERT_LIMIT) : s.alerts;
    return { state: Object.assign({}, s, { alerts, last_eval_date: date }), newAlerts, hits };
  }

  function marketScan(payload, rules, params) {
    const list = (payload && payload.candidates) || [];
    const rl = rules || DEFAULT_RULES;
    const out = [];
    list.forEach((c) => {
      if (!c || !c.c) return;
      RULE_DEFS.forEach((def) => {
        if (!rl[def.key]) return;
        const hit = ruleHit(c, def.key, params || DEFAULT_PARAMS);
        if (!hit) return;
        out.push({
          code: c.c, name: c.n || c.c, rule: def.key, rule_label: def.label,
          detail: hit.detail, value: hit.value == null ? null : hit.value,
          tier: c.tier || null, net: c.net == null ? null : Number(c.net),
          pc: c.pc == null ? null : Number(c.pc), src: c.src || [],
        });
      });
    });
    return out;
  }

  function markAllRead(state) {
    const alerts = state.alerts.map((a) => (a.read ? a : Object.assign({}, a, { read: true })));
    return Object.assign({}, state, { alerts });
  }

  function clearAlerts(state, date) {
    return Object.assign({}, state, { alerts: [], last_eval_date: date ? String(date) : state.last_eval_date });
  }

  function ruleDefs() {
    return RULE_DEFS.map((d) => Object.assign({}, d));
  }

  return {
    VERSION,
    ALERT_LIMIT,
    WATCH_LIMIT,
    RULE_DEFS: ruleDefs(),
    DEFAULT_RULES,
    DEFAULT_PARAMS,
    createState,
    normalizeState,
    addWatch,
    removeWatch,
    setRule,
    setParam,
    ruleHit,
    alertId,
    evaluate,
    marketScan,
    markAllRead,
    clearAlerts,
  };
});
