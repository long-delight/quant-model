/* 手动更新中心（update-center-v1）：触发 GitHub Actions refresh、解析运行进度、汇总更新结果差异。
 * UMD：浏览器 window.UpdateCenter / Node module.exports。
 * 安全：GitHub Token 只来自调用方传入（页面存本机 localStorage），本模块不写死任何凭据、不落盘。 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.UpdateCenter = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var VERSION = "update-center-v1";
  var REPO = { owner: "long-delight", name: "quant-model", workflow: "refresh.yml", ref: "main" };
  var API_BASE = "https://api.github.com";
  var CFG_KEY = "quantlab.update.v1";          // localStorage：只存 GitHub Token（本机浏览器）
  var RESULT_KEY = "quantlab.update.lastResult"; // sessionStorage：最近一次更新摘要
  var BUNDLE_KEY = "quantlab.bundle.v1";         // sessionStorage：新数据包覆盖（刷新后载入新数据）
  var POLL_MS = 4000;

  /* 阶段计划：权重合计 100；expected 为预计耗时（秒），用于长阶段内插值与 ETA 估算。 */
  var STEP_PLAN = [
    { key: "setup", job: "refresh", test: /set up job/i, label: "准备运行环境", weight: 2, expected: 4 },
    { key: "checkout", job: "refresh", test: /^checkout/i, label: "拉取仓库代码", weight: 2, expected: 4 },
    { key: "cache", job: "refresh", test: /restore local sqlite cache/i, label: "恢复数据缓存（约 300MB）", weight: 4, expected: 25 },
    { key: "gate", job: "refresh", test: /freshness gate/i, label: "检查当日是否已更新", weight: 1, expected: 3 },
    { key: "python", job: "refresh", test: /setup python/i, label: "准备 Python 环境", weight: 3, expected: 6 },
    { key: "deps", job: "refresh", test: /install dependencies/i, label: "安装 Python 依赖", weight: 4, expected: 20 },
    { key: "refresh", job: "refresh", test: /refresh data/i, label: "更新行情 / 概念 / 打分 / 回测 / 买卖点 / 构建页面", weight: 72, expected: 1260, long: true },
    { key: "mark", job: "refresh", test: /mark refresh day/i, label: "写入刷新标记", weight: 1, expected: 3 },
    { key: "upload", job: "refresh", test: /upload pages artifact/i, label: "上传页面产物", weight: 4, expected: 10 },
    { key: "deploy", job: "deploy", test: /deploy to github pages/i, label: "发布到 GitHub Pages", weight: 7, expected: 15 },
  ];

  var CONCLUSION_LABEL = {
    success: "成功",
    failure: "失败",
    cancelled: "已取消",
    timed_out: "超时",
    action_required: "需要人工确认",
    startup_failure: "启动失败",
    skipped: "已跳过",
    neutral: "完成（中性）",
  };

  var TAG = { NEW: "新增", CHG: "变化", NONE: "无影响", WARN: "需关注" };

  /* ================= 小工具 ================= */
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }
  function isNum(v) { return v !== null && v !== undefined && v !== "" && isFinite(Number(v)); }
  function num(v, dflt) { return isNum(v) ? Number(v) : (dflt === undefined ? null : dflt); }
  function fmtInt(v) {
    if (!isNum(v)) return "—";
    var n = Math.round(Number(v));
    var s = String(Math.abs(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    return (n < 0 ? "-" : "") + s;
  }
  function fmtSigned(v) {
    if (!isNum(v)) return "—";
    var n = Number(v);
    return (n > 0 ? "+" : "") + (Math.round(n * 10) / 10 === n ? String(n) : n.toFixed(1));
  }
  function fmtPct(v, digits) {
    if (!isNum(v)) return "—";
    return (Number(v) * 100).toFixed(digits === undefined ? 1 : digits) + "%";
  }
  function fmtSignedPct(v, digits) {
    if (!isNum(v)) return "—";
    var n = Number(v) * 100;
    return (n > 0 ? "+" : "") + n.toFixed(digits === undefined ? 1 : digits) + "%";
  }
  function ov(a, b) {
    var sa = a === null || a === undefined || a === "" ? "—" : String(a);
    var sb = b === null || b === undefined || b === "" ? "—" : String(b);
    return sa === sb ? sb : sa + " → " + sb;
  }
  function dig(obj, path, dflt) {
    var cur = obj;
    var keys = String(path).split(".");
    for (var i = 0; i < keys.length; i++) {
      if (cur && typeof cur === "object" && keys[i] in cur) cur = cur[keys[i]];
      else return dflt;
    }
    return cur === undefined ? dflt : cur;
  }
  function parseTime(s) {
    if (!s) return null;
    var t = Date.parse(s);
    return isNaN(t) ? null : t;
  }

  /* ================= Token 设置（只由页面持有；这里只做规范化/校验/掩码） ================= */
  function normalizeSettings(raw) {
    var obj = raw;
    if (typeof raw === "string") {
      try { obj = JSON.parse(raw); } catch (e) { obj = null; }
    }
    if (!obj || typeof obj !== "object") obj = {};
    return {
      token: typeof obj.token === "string" ? obj.token.trim() : "",
      saved_at: obj.saved_at ? String(obj.saved_at) : "",
    };
  }

  function maskToken(token) {
    var t = String(token || "");
    if (!t) return "未设置";
    if (t.length <= 10) return "***";
    return t.slice(0, 7) + "…" + t.slice(-4);
  }

  function validateSettings(raw) {
    var s = normalizeSettings(raw);
    if (!s.token) return { ok: false, error: "请填写 GitHub Token（细粒度 PAT，需开启该仓库 Actions: Read and write 权限）。", settings: s };
    if (/\s/.test(s.token)) return { ok: false, error: "Token 中不能包含空格或换行。", settings: s };
    if (s.token.length < 20) return { ok: false, error: "Token 长度不足（GitHub Token 通常 20 位以上）。", settings: s };
    if (!/^(github_pat_|ghp_|gho_|ghu_|ghs_|ghr_)/.test(s.token)) {
      return { ok: false, error: "Token 格式不像 GitHub Token（应为 github_pat_ 或 ghp_ 开头）。", settings: s };
    }
    return { ok: true, error: "", settings: s };
  }

  function redact(text, token) {
    var t = String(text == null ? "" : text);
    var tk = String(token || "");
    if (tk && tk.length >= 6) t = t.split(tk).join("***");
    t = t.replace(/github_pat_[A-Za-z0-9_]+/g, "github_pat_***").replace(/\bgh[pousr]_[A-Za-z0-9]+\b/g, "gh*_***");
    return t;
  }

  /* ================= GitHub API ================= */
  function makeError(code, message, status) {
    var e = new Error(message);
    e.code = code;
    if (status !== undefined) e.status = status;
    return e;
  }

  function mapHttpError(status, detail) {
    var d = String(detail == null ? "" : detail).replace(/\s+/g, " ").slice(0, 160);
    var tail = d ? "（" + d + "）" : "";
    if (status === 401) return { code: "auth", message: "GitHub Token 无效或已过期（HTTP 401），请到「更新设置」重新填写" + tail };
    if (status === 403) {
      if (/rate limit/i.test(d)) return { code: "rate_limit", message: "GitHub API 触发限流（HTTP 403），请稍后再试；并确认 Token 具备 Actions 读写权限" + tail };
      return { code: "forbidden", message: "Token 权限不足（HTTP 403）：请确认细粒度 Token 对该仓库开启 Actions: Read and write" + tail };
    }
    if (status === 404) return { code: "not_found", message: "仓库或工作流不可见（HTTP 404）：请确认 Token 可访问 long-delight/quant-model 且 refresh.yml 存在" + tail };
    if (status === 422) return { code: "unprocessable", message: "触发被拒绝（HTTP 422）：请确认 main 分支存在且工作流支持手动触发" + tail };
    if (status >= 500) return { code: "server", message: "GitHub 服务暂时异常（HTTP " + status + "），请稍后重试" + tail };
    return { code: "http", message: "GitHub API 返回 HTTP " + status + tail };
  }

  function getFetch(fetchImpl) {
    if (typeof fetchImpl === "function") return fetchImpl;
    if (typeof fetch === "function") return fetch.bind(typeof globalThis !== "undefined" ? globalThis : this);
    throw makeError("network", "当前环境不支持网络请求");
  }

  function apiUrl(path) {
    return API_BASE + "/repos/" + REPO.owner + "/" + REPO.name + path;
  }

  async function ghRequest(url, opts, init) {
    var options = opts || {};
    var f = getFetch(options.fetchImpl);
    var token = options.token || "";
    var method = (init && init.method) || "GET";
    var headers = {
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
    };
    if (token) headers.Authorization = "Bearer " + token;
    var req = { method: method, headers: headers, cache: "no-store" };
    if (init && init.body !== undefined) {
      headers["Content-Type"] = "application/json";
      req.body = JSON.stringify(init.body);
    }
    var resp;
    try {
      resp = await f(url, req);
    } catch (e) {
      throw makeError("network", "网络请求失败（可能断网、代理拦截或接口不允许浏览器跨域）：" + redact(e && e.message ? e.message : String(e), token));
    }
    if (resp.status === 204) return null;
    var text = "";
    try { text = await resp.text(); } catch (e) { text = ""; }
    if (!resp.ok) {
      var detail = "";
      try {
        var parsed = JSON.parse(text);
        detail = parsed && parsed.message ? parsed.message : text;
      } catch (e) { detail = text; }
      var mapped = mapHttpError(resp.status, redact(detail, token));
      throw makeError(mapped.code, mapped.message, resp.status);
    }
    if (!text) return null;
    try {
      return JSON.parse(text);
    } catch (e) {
      throw makeError("response", "GitHub API 返回了无法解析的内容");
    }
  }

  async function listWorkflowRuns(workflow, opts) {
    var wf = encodeURIComponent(String(workflow || REPO.workflow));
    var data = await ghRequest(apiUrl("/actions/workflows/" + wf + "/runs?per_page=15"), opts);
    return (data && Array.isArray(data.workflow_runs)) ? data.workflow_runs : [];
  }

  async function listRuns(opts) {
    var data = await ghRequest(apiUrl("/actions/runs?per_page=15"), opts);
    return (data && Array.isArray(data.workflow_runs)) ? data.workflow_runs : [];
  }

  async function dispatchWorkflow(workflow, inputs, opts) {
    var wf = encodeURIComponent(String(workflow || REPO.workflow));
    var url = apiUrl("/actions/workflows/" + wf + "/dispatches");
    var body = { ref: (opts && opts.ref) || REPO.ref };
    if (inputs && typeof inputs === "object") body.inputs = inputs;
    await ghRequest(url, opts, { method: "POST", body: body });
    return true;
  }

  async function dispatchUpdate(opts) {
    return dispatchWorkflow(REPO.workflow, null, opts);
  }

  async function getRun(runId, opts) {
    return await ghRequest(apiUrl("/actions/runs/" + encodeURIComponent(runId)), opts);
  }

  async function getJobs(runId, opts) {
    var data = await ghRequest(apiUrl("/actions/runs/" + encodeURIComponent(runId) + "/jobs?per_page=10"), opts);
    return (data && Array.isArray(data.jobs)) ? data.jobs : [];
  }

  function pickActiveRun(runs) {
    var list = Array.isArray(runs) ? runs : [];
    for (var i = 0; i < list.length; i++) {
      var st = String(list[i] && list[i].status || "");
      if (st === "queued" || st === "in_progress" || st === "waiting" || st === "pending" || st === "requested") return list[i];
    }
    return null;
  }

  function findNewRun(runs, prevLatestId) {
    var base = Number(prevLatestId || 0);
    var cands = (Array.isArray(runs) ? runs : []).filter(function (r) { return r && Number(r.id) > base; });
    cands.sort(function (a, b) { return Number(b.id) - Number(a.id); });
    return cands.length ? cands[0] : null;
  }

  /* ================= 进度 / 阶段 / ETA ================= */
  function conclusionLabel(c) {
    return CONCLUSION_LABEL[String(c || "").toLowerCase()] || String(c || "未知");
  }

  function matchSteps(jobs) {
    var byJob = {};
    (Array.isArray(jobs) ? jobs : []).forEach(function (j) {
      var nm = String(j && j.name || "").toLowerCase();
      if (nm === "refresh" || nm === "deploy") byJob[nm] = j;
    });
    return STEP_PLAN.map(function (plan) {
      var job = byJob[plan.job] || null;
      var step = null;
      if (job && Array.isArray(job.steps)) {
        for (var i = 0; i < job.steps.length; i++) {
          var s = job.steps[i];
          var nm = String(s && s.name || "");
          if (/^Post\s/i.test(nm) || /^Complete job/i.test(nm)) continue;
          if (plan.test.test(nm)) { step = s; break; }
        }
      }
      return { plan: plan, step: step, job: job };
    });
  }

  function expectedTotalSec() {
    var t = 0;
    for (var i = 0; i < STEP_PLAN.length; i++) t += STEP_PLAN[i].expected;
    return t;
  }

  function computeProgress(run, jobs, nowMs) {
    var now = isNum(nowMs) ? Number(nowMs) : Date.now();
    var status = String(run && run.status || "queued");
    var conclusion = run && run.conclusion ? String(run.conclusion) : null;
    var stages = matchSteps(jobs);
    var totalExp = expectedTotalSec();

    if (status === "completed") {
      if (conclusion === "success") {
        return { percent: 100, stage: "更新完成", stageKey: "done", etaSec: 0, elapsedSec: 0, currentStep: "完成", done: true, failed: false, conclusion: "success", runStatus: status, runId: run && run.id };
      }
      return { percent: 99, stage: "更新失败（" + conclusionLabel(conclusion) + "）", stageKey: "failed", etaSec: 0, elapsedSec: 0, currentStep: "失败", done: true, failed: true, conclusion: conclusion, runStatus: status, runId: run && run.id };
    }

    var queuedLike = (status === "queued" || status === "waiting" || status === "pending" || status === "requested");
    var acc = 0;
    var eta = 0;
    var current = null;
    var sawStarted = false;

    for (var i = 0; i < stages.length; i++) {
      var item = stages[i];
      var p = item.plan;
      var step = item.step;
      var sStatus = step ? String(step.status || "") : "pending";
      if (sStatus === "completed") {
        acc += p.weight;
        sawStarted = true;
        continue;
      }
      if (sStatus === "in_progress" && !current) {
        sawStarted = true;
        var started = parseTime(step.started_at);
        var elapsed = started ? Math.max(0, (now - started) / 1000) : 0;
        var frac = p.long ? clamp(elapsed / p.expected, 0.02, 0.965) : clamp(elapsed / p.expected, 0.05, 0.9);
        acc += p.weight * frac;
        var remain = Math.max(0, p.expected - elapsed);
        current = { key: p.key, label: p.label, stepName: String(step.name || "") };
        eta += remain;
        continue;
      }
      if (sStatus === "in_progress" && current) {
        // 理论不会出现在有序计划内；忽略
        eta += p.expected;
        continue;
      }
      eta += p.expected;
    }

    // 兜底：run 已 in_progress 但还没有匹配到任何计划步骤（如新增了未识别步骤）
    if (!current && !queuedLike) {
      var raw = [];
      (Array.isArray(jobs) ? jobs : []).forEach(function (j) {
        (Array.isArray(j && j.steps) ? j.steps : []).forEach(function (s) {
          if (s && String(s.status) === "in_progress") raw.push(s);
        });
      });
      if (raw.length) current = { key: "other", label: String(raw[0].name || "执行中"), stepName: String(raw[0].name || "") };
    }

    var percent;
    if (queuedLike && !sawStarted) {
      percent = 0;
      eta = totalExp + 30;
      current = { key: "queued", label: "排队中：等待 GitHub 分配运行器", stepName: "" };
    } else {
      percent = clamp(Math.round(acc), 0, 99);
    }

    return {
      percent: percent,
      stage: current ? current.label : "排队中：等待 GitHub 分配运行器",
      stageKey: current ? current.key : "queued",
      currentStep: current ? current.stepName : "",
      etaSec: Math.max(0, Math.round(eta)),
      elapsedSec: 0,
      done: false,
      failed: false,
      conclusion: conclusion,
      runStatus: status,
      runId: run && run.id,
    };
  }

  function formatDuration(sec) {
    if (!isNum(sec) || Number(sec) < 0) return "—";
    var s = Math.round(Number(sec));
    if (s < 60) return s + " 秒";
    var m = Math.floor(s / 60);
    var r = s % 60;
    if (m < 60) return r ? m + " 分 " + r + " 秒" : m + " 分钟";
    var h = Math.floor(m / 60);
    var mm = m % 60;
    return mm ? h + " 小时 " + mm + " 分" : h + " 小时";
  }

  function formatEta(sec) {
    if (!isNum(sec) || Number(sec) <= 0) return "即将完成";
    var s = Number(sec);
    if (s < 45) return "不到 1 分钟";
    var m = Math.round(s / 60);
    if (m < 1) m = 1;
    if (m < 60) return "约 " + m + " 分钟";
    var h = Math.floor(m / 60);
    var mm = m % 60;
    return mm ? "约 " + h + " 小时 " + mm + " 分钟" : "约 " + h + " 小时";
  }

  /* ================= 新数据包读取与差异汇总 ================= */
  function parseBundleText(text) {
    if (!text) return null;
    var s = String(text);
    var start = s.indexOf("{");
    if (start < 0) return null;
    var body = s.slice(start).trim();
    if (body.charAt(body.length - 1) === ";") body = body.slice(0, -1);
    try { return JSON.parse(body); } catch (e) { return null; }
  }

  function isNewerBundle(oldData, newData) {
    if (!newData || !newData.meta) return false;
    var ng = String(newData.meta.generated_at || "");
    var nd = String(newData.meta.trade_date || "");
    if (!oldData || !oldData.meta) return true;
    var og = String(oldData.meta.generated_at || "");
    var od = String(oldData.meta.trade_date || "");
    if (nd && od && nd !== od) return nd > od;
    return !!ng && ng > og;
  }

  /* ================= 点击更新前的时段 / 最新数据守卫 ================= */
  var READY_MINUTES = 15 * 60 + 30;      // 北京时间 15:30 后才把当日视为应完成交易日
  var RECOMMEND_MINUTES = 18 * 60 + 30;  // 建议 18:30 后再更新（腾讯日线基本补齐）

  function p2(n) { return (n < 10 ? "0" : "") + n; }

  function bjClock(now) {
    var d = now instanceof Date ? now : new Date(now == null ? Date.now() : now);
    var t = isFinite(d.getTime()) ? d.getTime() : Date.now();
    var bj = new Date(t + 8 * 3600 * 1000);
    var y = bj.getUTCFullYear(), mo = bj.getUTCMonth() + 1, day = bj.getUTCDate();
    return {
      date: y + "-" + p2(mo) + "-" + p2(day),
      minutes: bj.getUTCHours() * 60 + bj.getUTCMinutes(),
      hhmm: p2(bj.getUTCHours()) + ":" + p2(bj.getUTCMinutes()),
      weekday: new Date(Date.UTC(y, mo - 1, day)).getUTCDay(),
      y: y, mo: mo, day: day,
    };
  }

  function prevWeekday(info) {
    var dt = new Date(Date.UTC(info.y, info.mo - 1, info.day));
    do { dt.setUTCDate(dt.getUTCDate() - 1); } while (dt.getUTCDay() === 0 || dt.getUTCDay() === 6);
    return dt.getUTCFullYear() + "-" + p2(dt.getUTCMonth() + 1) + "-" + p2(dt.getUTCDate());
  }

  function latestExpectedTradeDate(now, calendar) {
    var info = bjClock(now);
    var today = info.date;
    var cal = [];
    if (Array.isArray(calendar)) {
      for (var i = 0; i < calendar.length; i++) {
        if (typeof calendar[i] === "string" && /^\d{4}-\d{2}-\d{2}$/.test(calendar[i])) cal.push(calendar[i]);
      }
      cal.sort();
    }
    if (cal.length && today <= cal[cal.length - 1]) {
      if (cal.indexOf(today) >= 0) {
        if (info.minutes < READY_MINUTES) {
          var prev = cal.filter(function (x) { return x < today; });
          return { date: prev.length ? prev[prev.length - 1] : today, isTradingDay: true, clock: info };
        }
        return { date: today, isTradingDay: true, clock: info };
      }
      var before = cal.filter(function (x) { return x <= today; });
      return { date: before.length ? before[before.length - 1] : today, isTradingDay: false, clock: info };
    }
    var weekday = info.weekday >= 1 && info.weekday <= 5;
    if (weekday && info.minutes >= READY_MINUTES) return { date: today, isTradingDay: true, clock: info };
    return { date: prevWeekday(info), isTradingDay: weekday, clock: info };
  }

  function updateGuard(now, data) {
    var d = data || {};
    var meta = d.meta || {};
    var cov = meta.coverage || {};
    var gate = cov.coverage_gate || {};
    var eff = gate.effective || {};
    var cur = String(meta.trade_date || "");
    var exp = latestExpectedTradeDate(now, meta.trade_calendar);
    var info = exp.clock;
    var isLatest = !!cur && cur === exp.date && !gate.data_incomplete;
    var readyWindow = !!exp.isTradingDay && info.minutes >= RECOMMEND_MINUTES;
    // 非交易日没有当日数据要等，不阻塞提示；但交易日 18:30 前都建议稍后再更新。
    var covText = "";
    if (eff.stock_total != null && eff.stock_with_bar != null) {
      covText = "，股票覆盖率 " + eff.stock_with_bar + "/" + eff.stock_total + "（" + fmtPct(eff.stock_ratio) + "）";
    }
    var activePhase = info.minutes < READY_MINUTES ? "盘中/尚未收盘" : "收盘后数据陆续更新中";
    var base = {
      currentDate: cur, expectedDate: exp.date, bjTime: info.hhmm,
      isTradingDay: exp.isTradingDay, readyWindow: readyWindow, isLatest: isLatest,
    };
    if (isLatest) {
      var lines = ["当前数据已经是最新的一天数据了（交易日 " + cur + covText + "）。"];
      var kind = "latest", title = "当前已是最新数据";
      if (!readyWindow) {
        if (exp.isTradingDay) {
          kind = "latest_timing";
          title = "当前已是最新数据 · 建议 18:30 后再更新";
          lines.push("当前为" + activePhase + "（北京时间 " + info.hhmm + "），今日行情可能尚未就绪，建议 18:30 后再更新。");
        } else {
          lines.push("今日为非交易日（北京时间 " + info.hhmm + "），最新交易日为 " + exp.date + "，无需更新。");
        }
      }
      lines.push("确定还要重新更新吗？");
      return Object.assign(base, { needConfirm: true, kind: kind, title: title, message: lines.join("") });
    }
    if (!readyWindow) {
      var lines2 = [];
      var title2;
      if (exp.isTradingDay) {
        title2 = "建议 18:30 后再更新";
        lines2.push("当前数据为 " + (cur || "—") + "，最新应完成交易日为 " + exp.date + "。");
        lines2.push("当前为" + activePhase + "（北京时间 " + info.hhmm + "），建议 18:30 后再更新；否则今日行情可能尚未完整（系统会自动回退上一完整交易日）。");
      } else {
        title2 = "非交易日 · 建议交易日 18:30 后再更新";
        lines2.push("今日为非交易日（北京时间 " + info.hhmm + "），最新交易日应为 " + exp.date + "，当前数据为 " + (cur || "—") + "。");
        lines2.push("建议在交易日 18:30 后再更新。");
      }
      lines2.push("确定还要继续更新吗？");
      return Object.assign(base, { needConfirm: true, kind: "timing", title: title2, message: lines2.join("") });
    }
    return Object.assign(base, { needConfirm: false, kind: "", title: "", message: "" });
  }

  function snapshot(data) {
    var d = data || {};
    var meta = d.meta || {};
    var cov = meta.coverage || {};
    var score = d.scores || {};
    var market = d.market || {};
    var sectors = market.sectors || {};
    var deep = market.concept_deep || {};
    var mon = d.monitor || {};
    var mstats = mon.stats || {};
    var sig = d.signals || {};
    var suni = sig.universe || {};
    var bt = d.backtest || {};
    var btSum = (bt.summary && (bt.summary.full || bt.summary)) || {};
    var btData = bt.data || {};
    var paper = d.paper || {};
    var pdates = Array.isArray(paper.dates) ? paper.dates : [];
    var labels = suni.label_counts && Object.keys(suni.label_counts).length ? suni.label_counts : (mstats.tier_counts || {});
    return {
      version: meta.version || "",
      generated_at: meta.generated_at || "",
      trade_date: meta.trade_date || "",
      bar_rows: num(cov.bar_rows),
      bar_dates: num(cov.bar_dates),
      bar_max: cov.bar_max_date || "",
      cov_min_required: num(dig(cov, "coverage_gate.min_required")),
      cov_complete: cov.coverage_gate ? !!cov.coverage_gate.complete : null,
      cov_effective_date: dig(cov, "coverage_gate.effective.trade_date", "") || "",
      cov_stock_total: num(dig(cov, "coverage_gate.effective.stock_total")),
      cov_stock_with: num(dig(cov, "coverage_gate.effective.stock_with_bar")),
      cov_stock_ratio: num(dig(cov, "coverage_gate.effective.stock_ratio")),
      cov_etf_total: num(dig(cov, "coverage_gate.effective.etf_total")),
      cov_etf_with: num(dig(cov, "coverage_gate.effective.etf_with_bar")),
      cov_etf_ratio: num(dig(cov, "coverage_gate.effective.etf_ratio")),
      cov_data_incomplete: !!(cov.coverage_gate && cov.coverage_gate.data_incomplete),
      cov_pending_date: dig(cov, "coverage_gate.pending.trade_date", "") || "",
      cov_pending_stock_with: num(dig(cov, "coverage_gate.pending.stock_with_bar")),
      cov_pending_stock_total: num(dig(cov, "coverage_gate.pending.stock_total")),
      cov_pending_stock_ratio: num(dig(cov, "coverage_gate.pending.stock_ratio")),
      scored_n: Array.isArray(score.stocks) ? score.stocks.length : 0,
      score_date: score.date || "",
      market_date: market.date || "",
      limit_up: num(market.limit_up_count),
      limit_down: num(market.limit_down_count),
      max_streak: num(market.max_streak),
      up_ratio: num(dig(market, "breadth.up_ratio")),
      median_pct: num(dig(market, "breadth.median_pct")),
      sectors_available: !!sectors.available,
      sectors_date: sectors.date || "",
      sectors_boards: num(sectors.board_count, 0),
      sector_theme: num(sectors.theme_count, 0),
      sector_special: num(sectors.special_count, 0),
      rotation_n: num(dig(market, "concept_deep.rotation_history.n_dates"), 0),
      deep_available: !!deep.available,
      deep_date: deep.date || "",
      deep_rows: num(dig(deep, "coverage.member_rows"), 0),
      deep_codes: num(dig(deep, "coverage.unique_codes"), 0),
      deep_focus: num(dig(deep, "coverage.focus_boards"), 0),
      deep_grabbed: num(dig(deep, "coverage.grabbed_boards"), 0),
      deep_failed_pages: num(dig(deep, "coverage.failed_pages"), 0),
      ladder_boards: Array.isArray(dig(deep, "ladders.boards")) ? deep.ladders.boards.length : 0,
      monitor_date: mon.date || "",
      monitor_limit_up: num(mstats.limit_up),
      monitor_limit_down: num(mstats.limit_down),
      monitor_broken: num(mstats.broken),
      monitor_surge: num(mstats.surge),
      monitor_candidates: num(mstats.candidates),
      monitor_watch: num(mstats.watch),
      tier_changes: mstats.tier_changes || {},
      signals_available: !!sig.available,
      signals_date: sig.trade_date || "",
      signals_scanned: num(suni.scanned_stocks),
      labels: labels || {},
      watchlist_n: Array.isArray(sig.stocks) ? sig.stocks.length : 0,
      backtest_available: !!bt.available,
      bt_end: btData.end || "",
      bt_annual: num(btSum.annualized_return),
      bt_excess: num(btSum.excess_annualized_return),
      bt_mdd: num(btSum.max_drawdown),
      paper_available: !!paper.available,
      paper_date: paper.trade_date || (pdates.length ? pdates[pdates.length - 1] : ""),
      paper_days: pdates.length,
      paper_universe: Array.isArray(paper.universe) ? paper.universe.length : 0,
    };
  }

  function summarizeUpdate(oldData, newData) {
    var o = snapshot(oldData);
    var n = snapshot(newData);
    var newDay = !!n.trade_date && n.trade_date !== o.trade_date;
    var hasNew = !!n.trade_date;

    var covWarn = n.cov_data_incomplete
      ? "；注意：日历交易日 " + (n.cov_pending_date || "—") + " 行情未齐（股票 " + n.cov_pending_stock_with + "/" + n.cov_pending_stock_total + "，" + fmtPct(n.cov_pending_stock_ratio) + "），本次已回退该完整交易日"
      : "";
    var items = [];
    items.push({
      k: "交易日",
      v: (newDay
        ? (o.trade_date || "—") + " → " + n.trade_date + "（新增 1 个交易日；页面生成于 " + (n.generated_at || "—") + "）"
        : "未变化（" + (n.trade_date || "—") + "）；本次为同一交易日重算，页面生成于 " + (n.generated_at || "—")) + covWarn,
    });
    if (n.cov_complete !== null && n.cov_stock_total != null) {
      var covVal = "股票 " + n.cov_stock_with + "/" + n.cov_stock_total + "（" + fmtPct(n.cov_stock_ratio) + "，门槛 " + fmtPct(n.cov_min_required) + "）";
      if (n.cov_etf_total != null) {
        covVal += "；ETF " + n.cov_etf_with + "/" + n.cov_etf_total + "（" + fmtPct(n.cov_etf_ratio) + "）";
      }
      covVal += n.cov_data_incomplete
        ? "；当日数据未齐，已回退上一完整交易日"
        : "；当日行情覆盖率达标，数据完整";
      items.push({ k: "股票覆盖率", v: covVal });
    }
    if (o.version !== n.version && (o.version || n.version)) {
      items.push({ k: "页面版本", v: (o.version || "—") + " → " + (n.version || "—") });
    }
    if (n.bar_rows != null) {
      var rowsDelta = o.bar_rows != null ? fmtSigned(n.bar_rows - o.bar_rows) : "—";
      items.push({
        k: "行情日线",
        v: "共 " + fmtInt(n.bar_rows) + " 行（较上次 " + rowsDelta + " 行）；" + fmtInt(n.bar_dates) + " 个交易日，最新 " + (n.bar_max || n.trade_date || "—"),
      });
    }
    items.push({
      k: "选股打分",
      v: "参与打分 " + (o.scored_n || 0) + " → " + n.scored_n + " 只（" + fmtSigned(n.scored_n - (o.scored_n || 0)) + "）；多因子排名按最新收盘重算",
    });
    if (n.limit_up != null) {
      items.push({
        k: "市场复盘",
        v: "涨停 " + ov(o.limit_up, n.limit_up) + "、跌停 " + ov(o.limit_down, n.limit_down) + "、最高连板 " + ov(o.max_streak, n.max_streak) + " 板；涨家占比 " + fmtPct(o.up_ratio) + " → " + fmtPct(n.up_ratio),
      });
    }
    items.push({
      k: "概念板块",
      v: (n.sectors_boards ? "概念快照 " + n.sectors_boards + " 个（主题 " + n.sector_theme + " / 风格 " + n.sector_special + "）" : "概念快照缺失")
        + "；轮动序列快照 " + (o.rotation_n || 0) + " → " + (n.rotation_n || 0) + " 日，数据日 " + (n.sectors_date || "—"),
    });
    items.push({
      k: "概念深度",
      v: n.deep_available
        ? "数据日 " + ov(o.deep_date, n.deep_date) + "；重点概念 " + n.deep_focus + " 个、成功 " + n.deep_grabbed + " 个；成分 " + n.deep_rows + " 行 / " + n.deep_codes + " 只；板块梯队 " + n.ladder_boards + " 个" + (n.deep_failed_pages ? "（" + n.deep_failed_pages + " 页抓取失败）" : "")
        : "不可用（未生成）",
    });
    if (n.monitor_date) {
      var tc = n.tier_changes || {};
      items.push({
        k: "盘后监控",
        v: "快照日 " + ov(o.monitor_date, n.monitor_date) + "；涨停 " + n.monitor_limit_up + " / 跌停 " + n.monitor_limit_down + " / 炸板 " + n.monitor_broken + " / 放量 " + n.monitor_surge + "；候选池 " + ov(o.monitor_candidates, n.monitor_candidates) + " 只（观察池 " + n.monitor_watch + " 只）；档位变化 转强 " + (tc.new_buy || 0) + " / 转弱 " + (tc.new_sell || 0),
      });
    }
    var L = n.labels || {};
    items.push({
      k: "个股买卖点",
      v: n.signals_available
        ? "扫描 " + n.signals_scanned + " 只；信号分布 强买 " + (L["强买"] || 0) + " / 买 " + (L["买"] || 0) + " / 观望 " + (L["观望"] || 0) + " / 卖 " + (L["卖"] || 0) + " / 强卖 " + (L["强卖"] || 0) + "；观察池 K 线 " + n.watchlist_n + " 只"
        : "未生成（信号数据不可用）",
    });
    if (n.backtest_available) {
      items.push({
        k: "回测 / 因子复核",
        v: "回测区间至 " + (n.bt_end || "—") + "：主板等权年化 " + fmtSignedPct(o.bt_annual) + " → " + fmtSignedPct(n.bt_annual) + "，超额 " + fmtSignedPct(o.bt_excess) + " → " + fmtSignedPct(n.bt_excess) + "，最大回撤 " + fmtPct(o.bt_mdd) + " → " + fmtPct(n.bt_mdd) + "；因子 IC / 参数网格 / 相位敏感性同步重算",
      });
    } else {
      items.push({ k: "回测 / 因子复核", v: "未生成" });
    }
    items.push({
      k: "离线模拟盘",
      v: n.paper_available
        ? "K 线窗口 " + (o.paper_days || 0) + " → " + n.paper_days + " 日（最新 " + ov(o.paper_date, n.paper_date) + "），标的池 " + n.paper_universe + " 只"
        : "未生成",
    });

    /* ---------- 七个功能分区的受影响说明 ---------- */
    var tabs = [];
    var T = n.trade_date || "—";

    // Tab1 选股打分
    if (!hasNew || !n.scored_n) {
      tabs.push({ key: "tab-1", name: "Tab1 选股打分", tag: TAG.WARN, text: "未读取到打分数据（0 只），请查看 Actions 刷新日志。" });
    } else if (newDay) {
      tabs.push({ key: "tab-1", name: "Tab1 选股打分", tag: TAG.NEW, text: "新增 " + T + " 交易日打分：参与 " + n.scored_n + " 只（" + fmtSigned(n.scored_n - (o.scored_n || 0)) + "），多因子排名与头部 Top10 / 风险标记按最新收盘重算。" });
    } else {
      tabs.push({ key: "tab-1", name: "Tab1 选股打分", tag: TAG.CHG, text: "无新增交易日（" + T + "），按同一交易日数据重算：参与 " + n.scored_n + " 只（" + fmtSigned(n.scored_n - (o.scored_n || 0)) + "），排名可能微调。" });
    }

    // Tab2 大盘广度 & 板块
    if (!n.sectors_boards) {
      tabs.push({ key: "tab-2", name: "Tab2 大盘广度 & 板块", tag: TAG.WARN, text: "概念板块快照缺失（可能数据源限流或抓取失败），三榜暂不可用；市场广度" + (n.market_date ? "已更新至 " + n.market_date : "未更新") + "。" });
    } else if (n.sectors_date && n.trade_date && n.sectors_date !== n.trade_date) {
      tabs.push({ key: "tab-2", name: "Tab2 大盘广度 & 板块", tag: TAG.WARN, text: "市场广度更新至 " + ov(o.market_date, n.market_date) + "，但概念快照日期为 " + n.sectors_date + "（未跟上交易日 " + T + "），可能为数据源降级，三榜有滞后。" });
    } else if (newDay) {
      tabs.push({ key: "tab-2", name: "Tab2 大盘广度 & 板块", tag: TAG.NEW, text: "市场广度 / 涨停跌停更新至 " + T + "（涨停 " + n.limit_up + " / 跌停 " + n.limit_down + " / 最高 " + n.max_streak + " 板）；概念快照 " + n.sectors_boards + " 个、轮动序列快照 " + (n.rotation_n || 0) + " 日（新增 1 日快照）。" });
    } else {
      tabs.push({ key: "tab-2", name: "Tab2 大盘广度 & 板块", tag: TAG.CHG, text: "同日重算：市场广度（涨停 " + ov(o.limit_up, n.limit_up) + " / 跌停 " + ov(o.limit_down, n.limit_down) + "）；概念快照 " + n.sectors_boards + " 个、轮动序列 " + (n.rotation_n || 0) + " 日。" });
    }

    // Tab3 个股K线 & 买卖点
    if (!n.signals_available) {
      tabs.push({ key: "tab-3", name: "Tab3 个股K线 & 买卖点", tag: TAG.WARN, text: "买卖点扫描数据不可用（signals 缺失或刷新被跳过），K 线与信号暂未更新。" });
    } else {
      var oL = o.labels || {};
      var dist = "强买 " + (L["强买"] || 0) + "（" + fmtSigned((L["强买"] || 0) - (oL["强买"] || 0)) + "） / 买 " + (L["买"] || 0) + " / 观望 " + (L["观望"] || 0) + " / 卖 " + (L["卖"] || 0) + " / 强卖 " + (L["强卖"] || 0);
      tabs.push({
        key: "tab-3", name: "Tab3 个股K线 & 买卖点", tag: newDay ? TAG.NEW : TAG.CHG,
        text: (newDay ? "新增 " + T + " 一根 K 线并重算买卖点" : "同日重算买卖点") + "：扫描 " + n.signals_scanned + " 只，信号分布 " + dist + "；观察池 K 线 " + n.watchlist_n + " 只（含历史胜率重算）。",
      });
    }

    // Tab4 滚动回测 & 因子优化
    if (!n.backtest_available) {
      tabs.push({ key: "tab-4", name: "Tab4 滚动回测 & 因子优化", tag: TAG.WARN, text: "回测报告不可用（backtest 缺失或刷新时被跳过），回测/因子复核暂未更新。" });
    } else {
      tabs.push({
        key: "tab-4", name: "Tab4 滚动回测 & 因子优化", tag: TAG.CHG,
        text: "回测与因子复核区间延至 " + (n.bt_end || "—") + "：主板等权年化 " + fmtSignedPct(o.bt_annual) + " → " + fmtSignedPct(n.bt_annual) + "，超额 " + fmtSignedPct(o.bt_excess) + " → " + fmtSignedPct(n.bt_excess) + "，最大回撤 " + fmtPct(o.bt_mdd) + " → " + fmtPct(n.bt_mdd) + "；因子 IC、参数网格、相位敏感性同步重算。",
      });
    }

    // Tab5 盘后监控 & 告警
    if (!n.monitor_date) {
      tabs.push({ key: "tab-5", name: "Tab5 盘后监控 & 告警", tag: TAG.WARN, text: "盘后监控快照未生成，监控清单暂无法按新数据评估。" });
    } else if (n.trade_date && n.monitor_date !== n.trade_date) {
      tabs.push({ key: "tab-5", name: "Tab5 盘后监控 & 告警", tag: TAG.WARN, text: "盘后监控快照日期为 " + n.monitor_date + "，未跟上交易日 " + T + "，候选池与信号档位有滞后。" });
    } else {
      tabs.push({
        key: "tab-5", name: "Tab5 盘后监控 & 告警", tag: newDay ? TAG.NEW : TAG.CHG,
        text: "监控快照" + (newDay ? "新增 " + T + " 交易日" : "同日重算") + "：涨停 " + n.monitor_limit_up + " / 跌停 " + n.monitor_limit_down + " / 炸板 " + n.monitor_broken + " / 放量 " + n.monitor_surge + "，候选池 " + n.monitor_candidates + " 只（观察池 " + n.monitor_watch + " 只）；打开 Tab5 时你本机保存的监控清单与告警会按新快照重新评估（同天同标的同规则不重复记录）。",
      });
    }

    // Tab6 离线模拟盘
    if (!n.paper_available) {
      tabs.push({ key: "tab-6", name: "Tab6 当日研判模拟", tag: TAG.WARN, text: "模拟盘数据不可用（paper 缺失），K 线窗口未推进。" });
    } else {
      tabs.push({
        key: "tab-6", name: "Tab6 当日研判模拟", tag: TAG.CHG,
        text: (newDay ? "新增 " + T + " 交易日 K 线" : "同日重算 K 线窗口") + "：窗口 " + (o.paper_days || 0) + " → " + n.paper_days + " 日（最新 " + n.paper_date + "），标的池 " + n.paper_universe + " 只；打开 Tab6 时持仓按新交易日推进（T+1 解锁、限价单撮合、净值追加）。",
      });
    }

    // Tab7 涨停梯队 & 概念深度
    if (!n.deep_available) {
      tabs.push({ key: "tab-7", name: "Tab7 涨停梯队 & 概念深度", tag: TAG.WARN, text: "概念深度数据不可用（未抓取到成分），板块梯队 / 老龙追踪暂未更新。" });
    } else if (n.trade_date && n.deep_date && n.deep_date !== n.trade_date) {
      tabs.push({ key: "tab-7", name: "Tab7 涨停梯队 & 概念深度", tag: TAG.WARN, text: "概念深度数据日仍为 " + n.deep_date + "（未跟上 " + T + "），成分梯队与老龙追踪滞后一日；涨停梯队随复盘更新。" });
    } else if (!n.deep_grabbed) {
      tabs.push({ key: "tab-7", name: "Tab7 涨停梯队 & 概念深度", tag: TAG.WARN, text: "概念深度按 " + n.deep_date + " 重建但全部板块抓取失败，仅保留旧成分 / 涨停梯队。" });
    } else {
      tabs.push({
        key: "tab-7", name: "Tab7 涨停梯队 & 概念深度", tag: TAG.CHG,
        text: "概念深度按 " + n.deep_date + " 重建：重点概念 " + n.deep_focus + " 个、成功 " + n.deep_grabbed + " 个，成分 " + n.deep_rows + " 行 / " + n.deep_codes + " 只、梯队 " + n.ladder_boards + " 个板块；成分梯队与老龙标签已更新" + (n.deep_failed_pages ? "（" + n.deep_failed_pages + " 页抓取失败）。" : "。"),
      });
    }

    return {
      version: 1,
      at: new Date().toISOString(),
      trade_date_changed: newDay,
      old_trade_date: o.trade_date || "",
      new_trade_date: n.trade_date || "",
      headline: newDay ? "数据已更新：" + (o.trade_date || "—") + " → " + n.trade_date : "数据已重算（交易日 " + (n.trade_date || "—") + " 未变）",
      sub: "版本 " + (n.version || "—") + " · 页面数据生成于 " + (n.generated_at || "—") + "（北京时间）",
      items: items,
      tabs: tabs,
    };
  }

  return {
    VERSION: VERSION,
    REPO: REPO,
    CFG_KEY: CFG_KEY,
    RESULT_KEY: RESULT_KEY,
    BUNDLE_KEY: BUNDLE_KEY,
    POLL_MS: POLL_MS,
    STEP_PLAN: STEP_PLAN,
    TAG: TAG,
    normalizeSettings: normalizeSettings,
    maskToken: maskToken,
    validateSettings: validateSettings,
    redact: redact,
    mapHttpError: mapHttpError,
    listRuns: listRuns,
    listWorkflowRuns: listWorkflowRuns,
    dispatchWorkflow: dispatchWorkflow,
    dispatchUpdate: dispatchUpdate,
    getRun: getRun,
    getJobs: getJobs,
    pickActiveRun: pickActiveRun,
    findNewRun: findNewRun,
    matchSteps: matchSteps,
    computeProgress: computeProgress,
    formatDuration: formatDuration,
    formatEta: formatEta,
    conclusionLabel: conclusionLabel,
    parseBundleText: parseBundleText,
    isNewerBundle: isNewerBundle,
    bjClock: bjClock,
    latestExpectedTradeDate: latestExpectedTradeDate,
    updateGuard: updateGuard,
    snapshot: snapshot,
    summarizeUpdate: summarizeUpdate,
  };
});
