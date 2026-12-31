/* 自动数据管道（v0.18）：数据源规则、字段映射、PIT/降级策略与最近一次抓取摘要。
 * 依赖 window.QUANT_DATA.autodata = {rules, summary}（由 web_build 从 config/data_rules.json 与 meta.autodata_summary 导出）。
 */
(function () {
  "use strict";

  var DATA = window.QUANT_DATA;
  if (!DATA) return;
  var auto = DATA.autodata || {};
  var $ = function (id) { return document.getElementById(id); };
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  var DS_LABEL = { moneyflow: "个股资金流", lhb: "龙虎榜明细", margin: "融资融券", finance: "财务指标（季度）", concept_history: "概念板块历史" };

  function statusTag(res) {
    if (!res) return '<span class="tag muted">未运行</span>';
    var s = res.status;
    if (s === "error") return '<span class="tag warn">失败·保留旧数据</span>';
    if (s === "skipped_fresh") return '<span class="tag ok">新鲜·跳过</span>';
    if (s === "up_to_date" || s === "ok") return '<span class="tag ok">成功</span>';
    if (s === "disabled") return '<span class="tag muted">已停用</span>';
    return '<span class="tag muted">' + esc(s) + "</span>";
  }
  function resDetail(name, res) {
    if (!res) return "—";
    var bits = [];
    if (res.rows != null) bits.push("新增行 " + res.rows);
    if (res.backfilled != null) bits.push("回填行 " + res.backfilled);
    if (res.mirrored != null) bits.push("快照镜像 " + res.mirrored);
    if (res.symbols != null) bits.push("个股 " + res.symbols);
    if (res.failed != null && res.failed > 0) bits.push("失败个股 " + res.failed);
    if (res.dates != null) bits.push("交易日 " + res.dates);
    if (res.elapsed_sec != null) bits.push(res.elapsed_sec + "s");
    return bits.join(" · ") || "—";
  }

  function renderAutoPipe() {
    var box = $("autodata-box");
    if (!box) return;
    var rules = auto.rules, summary = auto.summary;
    if (!rules) {
      box.innerHTML = '<div class="notice">暂无数据管道规则（请先 build-web 导出 config/data_rules.json）。</div>';
      return;
    }
    var datasets = rules.datasets || {};
    var sum = (summary && summary.datasets) || {};
    var rows = [];
    Object.keys(datasets).forEach(function (name) {
      var d = datasets[name];
      var s = sum[name];
      var src = d.source || (d.sources || []).join(" / ") || "—";
      var fmap = d.fields_map || {};
      var fmHtml = Object.keys(fmap).map(function (k) { return "<code>" + esc(k) + "</code>=" + esc(fmap[k]); }).join("；");
      var pit = d.pit_note ? '<div class="muted small">PIT：' + esc(d.pit_note) + "</div>" : "";
      var srcHtml = esc(src) + (fmHtml ? '<div class="muted small">' + fmHtml + "</div>" : "") + pit;
      rows.push(
        '<tr><td><b>' + esc(DS_LABEL[name] || name) + "</b><div class='muted small'>" + esc(name) + "</div></td>" +
        "<td>" + srcHtml + "</td>" +
        "<td>" + statusTag(s) + '<div class="muted small">' + resDetail(name, s) + "</div></td>" +
        "<td>" + (d.refresh_interval_hours ? "每 " + d.refresh_interval_hours + "h" : "—") + (d.max_symbols ? " · ≤" + d.max_symbols + " 只" : "") + (d.backfill_days ? " · 回填 " + d.backfill_days + " 天" : "") + "</td></tr>"
      );
    });
    var policy = rules.policy || {};
    var summaryBits = [];
    if (summary) {
      summaryBits.push("规则 " + esc(summary.rules_version || rules.version || "—"));
      summaryBits.push("更新 " + esc(summary.updated_at || "—"));
      summaryBits.push("策略 " + esc(summary.degrade || policy.degrade || "keep_old"));
    }
    box.innerHTML =
      '<div class="card imp-card">' +
      '<div class="section-head compact"><div><h3>自动抓取规则（config/data_rules.json）</h3>' +
      '<p class="muted small">' + esc(policy.note || "") + "</p></div>" +
      '<div class="head-chips">' + summaryBits.map(function (b) { return '<span class="status-pill">' + b + "</span>"; }).join("") + "</div></div>" +
      '<div class="table-wrap"><table class="data-table imp-fields-table"><thead><tr><th>数据集</th><th>数据源 / 字段映射</th><th>最近一次抓取</th><th>频率 / 范围</th></tr></thead><tbody>' +
      rows.join("") +
      "</tbody></table></div>" +
      '<p class="muted small" style="margin:8px 0 0 4px">' + esc(rules.ci_note || "") + "</p>" +
      '<div class="imp-actions"><button class="btn ghost" type="button" data-autodata-cmd="run">复制抓取命令</button></div>' +
      "</div>";
  }

  function bindAuto() {
    var btn = document.querySelector("[data-autodata-cmd]");
    if (btn) btn.addEventListener("click", function () {
      var text = "python -m quantlab autodata";
      var done = function () {
        var el = $("imp-global-msg");
        if (el) el.textContent = "已复制：" + text + "（在项目目录执行；refresh 流程会自动调用）";
      };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, done);
      else { var ta = document.createElement("textarea"); ta.value = text; document.body.appendChild(ta); ta.select(); try { document.execCommand("copy"); } catch (e) {} ta.remove(); done(); }
    });
  }

  function renderAll() {
    renderAutoPipe();
    if (window.__impRenderDatasets) window.__impRenderDatasets();
    if (window.__impBind) window.__impBind();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", renderAll);
  else renderAll();
})();

/* ---------------- 手动 CSV 导入（降级备选，与自动管道写入同一张表） ----------------
 * 依赖 window.QUANT_DATA.imports（由 web_build 导出）与 DATA.factors.implemented[].requires。
 * 浏览器只做：格式说明 / 模板下载 / 上传校验 / 列映射 / 规范化 CSV 下载 / 生成 CLI 命令。
 * 入库统一走 CLI：python -m quantlab import-csv --dataset <name> --file <path>
 */
(function () {
  "use strict";

  var DATA = window.QUANT_DATA;
  if (!DATA) return;
  var imports = DATA.imports || {};
  var $ = function (id) { return document.getElementById(id); };
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* ---------------- CSV 解析（够用版：支持引号包裹与逗号转义） ---------------- */
  function parseCsvLine(line) {
    var out = [], cur = "", q = false;
    for (var i = 0; i < line.length; i++) {
      var ch = line[i];
      if (q) {
        if (ch === '"') {
          if (line[i + 1] === '"') { cur += '"'; i++; } else { q = false; }
        } else cur += ch;
      } else if (ch === '"') { q = true; }
      else if (ch === ",") { out.push(cur); cur = ""; }
      else cur += ch;
    }
    out.push(cur);
    return out;
  }
  function parseCsv(text) {
    var lines = String(text || "").replace(/^\uFEFF/, "").split(/\r\n|\r|\n/);
    var rows = [];
    for (var i = 0; i < lines.length; i++) {
      if (!lines[i].trim()) continue;
      rows.push(parseCsvLine(lines[i]));
    }
    return rows;
  }
  function parseDate(s) {
    s = String(s || "").trim().replace(/\./g, "-").replace(/\//g, "-");
    var m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})/);
    if (m) return m[1] + "-" + String(+m[2]).padStart(2, "0") + "-" + String(+m[3]).padStart(2, "0");
    m = s.match(/^(\d{8})$/);
    if (m) return m[1].slice(0, 4) + "-" + m[1].slice(4, 6) + "-" + m[1].slice(6, 8);
    return null;
  }
  function parseNum(s) {
    s = String(s == null ? "" : s).trim().replace(/,/g, "").replace(/%$/, "");
    if (!s || s === "-" || s === "--") return null;
    var v = parseFloat(s);
    return isFinite(v) ? v : null;
  }
  function normCode(raw) {
    var s = String(raw || "").trim().toUpperCase();
    var m = s.match(/^(SH|SZ|BJ)[\.]?(.+)$/);
    if (m) s = m[2];
    s = s.split(".")[0].replace(/\D/g, "");
    if (s.length >= 6) return s.slice(0, 6);
    if (s.length > 0 && s.length < 6) return null; // 不猜测补零，避免误导入
    return null;
  }

  /* ---------------- 渲染数据集卡片 ---------------- */
  function renderDatasets() {
    var box = $("imp-datasets");
    if (!box) return;
    var order = ["moneyflow", "lhb", "margin", "finance", "concept_history"];
    var cards = [];
    var totalRows = 0, readyCount = 0;
    order.forEach(function (name) {
      var s = imports[name];
      if (!s) return;
      totalRows += s.rows || 0;
      var requiredOk = true;
      var fieldRows = (s.fields || []).map(function (f) {
        if (f.required && !(f.rows > 0)) requiredOk = false;
        return "<tr><td>" + esc(f.key) + "</td><td>" + esc(f.label) + "</td><td class=\"num\">" + (f.rows || 0) + "</td><td>" + (f.required ? "必需" : "可选") + "</td></tr>";
      }).join("");
      if (requiredOk && s.rows > 0) readyCount++;
      var status = s.rows > 0 ? (requiredOk ? "ok" : "warn") : "idle";
      var statusText = s.rows > 0
        ? (requiredOk ? "已导入 " + s.rows + " 行（" + (s.date_min || "") + " ~ " + (s.date_max || "") + "）" : "已导入但缺必需字段")
        : "尚未导入";
      var factorTags = (s.factors || []).map(function (k) { return "<code>" + esc(k) + "</code>"; }).join(" ");
      var src = (s.sources || []).map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("");
      cards.push(
        '<div class="card imp-card" id="imp-card-' + esc(name) + '">' +
        '<div class="section-head compact"><div><h3>' + esc(s.label) + ' <span class="tag ' + (status === "ok" ? "ok" : status === "warn" ? "warn" : "muted") + '">' + esc(statusText) + '</span></h3>' +
        '<p class="muted small">' + esc(s.notes || "") + '</p></div>' +
        '<div class="head-chips"><span class="status-pill">' + (s.kind === "board" ? "板块级" : "个股级") + '</span></div></div>' +
        '<div class="imp-grid"><div><b>字段</b><div class="table-wrap"><table class="data-table imp-fields-table"><thead><tr><th>键</th><th>字段</th><th class="num">行数</th><th>要求</th></tr></thead><tbody>' + fieldRows + '</tbody></table></div></div>' +
        '<div><b>关联因子</b><p>' + (factorTags || "—") + '</p><b>推荐获取渠道</b><ul class="imp-src">' + src + '</ul></div></div>' +
        '<div class="imp-actions"><button class="btn ghost" type="button" data-imp-tpl="' + esc(name) + '">下载 CSV 模板</button>' +
        '<button class="btn ghost" type="button" data-imp-cmd="' + esc(name) + '">复制导入命令</button></div>' +
        '</div>'
      );
    });
    box.innerHTML = cards.join("") || '<div class="notice">暂无数据集定义（请先 build-web）。</div>';
    var sum = $("imp-summary");
    if (sum) sum.innerHTML = "<span class=\"status-pill\">数据集 <b>" + order.filter(function (n) { return imports[n]; }).length + "</b></span>" +
      "<span class=\"status-pill\">导入总行数 <b>" + totalRows + "</b></span>" +
      "<span class=\"status-pill ok\">可用数据集 <b>" + readyCount + "</b></span>";
  }

  /* ---------------- 模板与命令 ---------------- */
  var DATE_HEADER = { moneyflow: "日期", lhb: "上榜日", margin: "信用交易日期", finance: "报告期", concept_history: "日期" };
  function templateFor(name) {
    var s = imports[name];
    if (!s) return null;
    var head = [DATE_HEADER[name] || "日期", s.kind === "board" ? "板块名称" : "证券代码"];
    (s.fields || []).forEach(function (f) {
      if (f.key === "ann_date" || f.key === "report_date") return;
      head.push(f.label);
    });
    if (name === "finance") head.splice(2, 0, "最新公告日期");
    var example = name === "finance" ? "2026-09-30" : "2026-12-25";
    var codeEx = s.kind === "board" ? "机器人概念" : "600000";
    var row = [example, codeEx];
    (s.fields || []).forEach(function (f) {
      if (f.key === "ann_date" || f.key === "report_date") return;
      if (name === "finance" && f.key === "roe") { row.push("11.2"); return; }
      row.push(f.kind === "number" ? "0" : "");
    });
    if (name === "finance") row.splice(2, 0, "2026-10-28");
    return head.join(",") + "\n" + row.join(",") + "\n";
  }
  function download(name, text) {
    var blob = new Blob(["\uFEFF" + text], { type: "text/csv;charset=utf-8" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 300);
  }
  function copyText(text, cb) {
    var done = function () { if (cb) cb(); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, done);
    } else {
      var ta = document.createElement("textarea");
      ta.value = text; document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch (e) {}
      ta.remove(); done();
    }
  }

  /* ---------------- 上传校验与规范化 ---------------- */
  var impState = { dataset: "moneyflow", text: "", file: "", parsed: null };

  function autoMap(header, fields) {
    // 返回 {fieldKey: csv列名}；别名（含 akshare 中文列名）→ 同名 → null
    var map = {}, used = {};
    var canon = { ann_date: ["ann_date", "最新公告日期", "公告日期"], report_date: ["report_date", "报告期", "截止日期"] };
    fields.forEach(function (f) {
      var cands = [f.key].concat(f.label ? [f.label] : []);
      if (canon[f.key]) cands = canon[f.key].concat(cands);
      for (var i = 0; i < cands.length; i++) {
        for (var j = 0; j < header.length; j++) {
          if (!used[j] && header[j] && header[j].trim() === cands[i]) { map[f.key] = j; used[j] = 1; return; }
        }
      }
    });
    return map;
  }
  function findCol(header, names) {
    for (var i = 0; i < header.length; i++) {
      var h = (header[i] || "").trim().toLowerCase();
      if (names.indexOf(h) >= 0) return i;
    }
    return -1;
  }

  function validateAndPreview() {
    var msg = $("imp-parse-msg"), out = $("imp-parse-out");
    msg.innerHTML = ""; out.innerHTML = "";
    impState.parsed = null;
    if (!impState.text) { msg.textContent = "请先选择 CSV 文件。"; return; }
    var name = impState.dataset;
    var s = imports[name];
    if (!s) { msg.textContent = "未知数据集。"; return; }
    var rows = parseCsv(impState.text);
    if (rows.length < 2) { msg.textContent = "CSV 至少需要表头 + 1 行数据。"; return; }
    var header = rows[0];
    var codeIdx = findCol(header, ["code", "代码", "股票代码", "证券代码", "symbol", "板块", "板块名称", "板块代码"]);
    if (codeIdx < 0) codeIdx = 0;
    var dateIdx = findCol(header, ["trade_date", "日期", "交易日期", "date", "上榜日", "上榜日期", "报告期", "截止日期", "信用交易日期", "数据日期"]);
    if (dateIdx < 0) dateIdx = 1;
    var fmap = autoMap(header, s.fields || []);
    var missing = [];
    (s.fields || []).forEach(function (f) {
      if (f.required && fmap[f.key] === undefined) missing.push(f.label);
    });
    var stats = { ok: 0, badCode: 0, badDate: 0, missing: 0, dup: 0 }, normRows = [], seen = {};
    for (var i = 1; i < rows.length; i++) {
      var r = rows[i];
      var code = s.kind === "board" ? String(r[codeIdx] || "").trim() : normCode(r[codeIdx]);
      if (!code) { stats.badCode++; continue; }
      var d = parseDate(r[dateIdx]);
      if (!d) { stats.badDate++; continue; }
      var vals = {}, missReq = false;
      (s.fields || []).forEach(function (f) {
        var ci = fmap[f.key];
        if (ci === undefined) return;
        var raw = r[ci];
        if (f.kind === "number") {
          var v = parseNum(raw);
          if (v === null) { if (f.required) missReq = true; return; }
          vals[f.key] = v;
        } else if (f.kind === "date") {
          var dv = parseDate(raw);
          if (!dv) { if (f.required) missReq = true; return; }
          vals[f.key] = dv;
        } else {
          var tv = String(raw == null ? "" : raw).trim();
          if (tv) vals[f.key] = tv;
        }
      });
      if (missReq || Object.keys(vals).length === 0) { stats.missing++; continue; }
      var key = code + "|" + d;
      if (seen[key]) { stats.dup++; continue; }
      seen[key] = 1;
      normRows.push({ code: code, trade_date: d, vals: vals });
      stats.ok++;
    }
    impState.parsed = { name: name, normRows: normRows, fmap: fmap, header: header, codeIdx: codeIdx, dateIdx: dateIdx };
    var colName = function (idx) { return idx >= 0 ? esc(header[idx]) : "(未找到)"; };
    var mappingRows = (s.fields || []).map(function (f) {
      var ci = fmap[f.key];
      return "<tr><td>" + esc(f.label) + "</td><td>" + (ci === undefined ? '<span class="tag warn">未匹配</span>' : esc(header[ci])) + "</td></tr>";
    }).join("");
    msg.innerHTML = "文件 <b>" + esc(impState.file) + "</b> · 识别代码列 <b>" + colName(codeIdx) + "</b> · 日期列 <b>" + colName(dateIdx) + "</b>" +
      (missing.length ? ' · <span class="tag warn">缺必需列: ' + esc(missing.join("、")) + '</span>' : "");
    out.innerHTML =
      '<div class="imp-stats">' +
      '<span class="tag ok">可导入 ' + stats.ok + '</span>' +
      '<span class="tag muted">代码无效 ' + stats.badCode + '</span>' +
      '<span class="tag muted">日期无效 ' + stats.badDate + '</span>' +
      '<span class="tag muted">必需值缺失 ' + stats.missing + '</span>' +
      '<span class="tag muted">文件内重复 ' + stats.dup + '</span>' +
      '</div>' +
      (stats.ok > 0 ? '<div class="table-wrap"><table class="data-table imp-fields-table"><thead><tr><th>字段映射</th><th>CSV 列</th></tr></thead><tbody>' + mappingRows + '</tbody></table></div>' : "");
    $("imp-dl-btn").disabled = stats.ok === 0;
    $("imp-cmd-btn").disabled = stats.ok === 0;
  }

  function normalizedCsv() {
    var p = impState.parsed;
    if (!p) return null;
    var s = imports[p.name];
    var head = ["trade_date", "code"];
    (s.fields || []).forEach(function (f) { head.push(f.key); });
    var lines = [head.join(",")];
    p.normRows.slice(0, 200000).forEach(function (r) {
      var row = [r.trade_date, r.code];
      (s.fields || []).forEach(function (f) {
        var v = r.vals[f.key];
        row.push(v === undefined ? "" : (typeof v === "string" && v.indexOf(",") >= 0 ? '"' + v + '"' : v));
      });
      lines.push(row.join(","));
    });
    return lines.join("\n") + "\n";
  }

  /* ---------------- 事件绑定 ---------------- */
  function bind() {
    document.querySelectorAll("[data-imp-tpl]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var t = templateFor(btn.getAttribute("data-imp-tpl"));
        if (t) download("template_" + btn.getAttribute("data-imp-tpl") + ".csv", t);
      });
    });
    document.querySelectorAll("[data-imp-cmd]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var name = btn.getAttribute("data-imp-cmd");
        copyText("python -m quantlab import-csv --dataset " + name + " --file data/imports/" + name + ".csv", function () {
          var el = $("imp-global-msg");
          if (el) { el.textContent = "已复制命令：python -m quantlab import-csv --dataset " + name + " --file data/imports/" + name + ".csv（下载规范化 CSV 后保存到该路径即可）"; }
        });
      });
    });
    var fileInput = $("imp-file-input");
    if (fileInput) {
      fileInput.addEventListener("change", function () {
        var f = fileInput.files && fileInput.files[0];
        if (!f) return;
        impState.file = f.name;
        var reader = new FileReader();
        reader.onload = function () { impState.text = String(reader.result || ""); validateAndPreview(); };
        reader.readAsText(f, "utf-8");
      });
    }
    var dsSel = $("imp-dataset-select");
    if (dsSel) {
      dsSel.addEventListener("change", function () {
        impState.dataset = dsSel.value;
        if (impState.text) validateAndPreview();
      });
    }
    var dlBtn = $("imp-dl-btn");
    if (dlBtn) dlBtn.addEventListener("click", function () {
      var csv = normalizedCsv();
      if (csv) download(impState.dataset + "_normalized.csv", csv);
    });
    var cmdBtn = $("imp-cmd-btn");
    if (cmdBtn) cmdBtn.addEventListener("click", function () {
      copyText("python -m quantlab import-csv --dataset " + impState.dataset + " --file data/imports/" + impState.dataset + ".csv", function () {
        var el = $("imp-global-msg");
        if (el) el.textContent = "已复制导入命令。请把下载的规范化 CSV 保存为 data/imports/" + impState.dataset + ".csv 后在项目目录执行。";
      });
    });
  }

  /* 渲染由上方「自动数据管道」IIFE 编排（__impRenderDatasets / __impBind） */
  window.__impRenderDatasets = renderDatasets;
  window.__impBind = bind;
})();
