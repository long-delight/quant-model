/* 个股详情弹窗引擎（v0.13）：数据合并、腾讯前复权日线解析与 K 线 SVG 渲染。
 * 无外部依赖，浏览器挂到 window.StockDetail，Node 可直接 require 做单元测试。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.StockDetail = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var RANGE = 100;       // 弹窗默认展示最近 100 个交易日
  var FETCH_LIMIT = 150; // 拉取 150 根，保证 MA60 在展示区间开头也有值
  var MA_PERIODS = [5, 10, 20, 60];

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (ch) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch];
    });
  }

  function num(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    return Number.isFinite(n) ? n : null;
  }

  function resolveSymbol(code) {
    var c = String(code == null ? "" : code).trim();
    if (!/^\d{6}$/.test(c)) return "";
    var p = c.charAt(0);
    if (p === "6" || p === "5" || p === "9") return "sh" + c;
    if (p === "0" || p === "1" || p === "2" || p === "3") return "sz" + c;
    if (p === "4" || p === "8") return "bj" + c;
    return "";
  }

  function tencentKlineUrl(code, limit) {
    var sym = resolveSymbol(code);
    if (!sym) return "";
    var n = Number(limit) > 0 ? Math.min(640, Math.max(2, Math.round(Number(limit)))) : FETCH_LIMIT;
    return "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=" + sym + ",day,,," + n + ",qfq";
  }

  function movingAverage(closes, i, period) {
    if (i < period - 1) return null;
    var sum = 0;
    for (var k = i - period + 1; k <= i; k += 1) sum += closes[k];
    return Math.round((sum / period) * 1000) / 1000;
  }

  /**
   * 解析腾讯前复权日线接口。
   * 返回 { ok:true, bars, dates, first, last, count, source } 或 { ok:false, reason, message }。
   * 行格式 [date, open, close, high, low, volume(手)]；内部 bars 与 signals 报告一致：
   * [idx, open, high, low, close, volume(万股), ma5, ma10, ma20, ma60, buy, sell]
   */
  function parseTencentKline(raw, code) {
    var sym = resolveSymbol(code);
    if (!sym) {
      return { ok: false, reason: "invalid_code", message: "代码格式不支持（仅支持 6 位沪深 A 股/ETF 代码）" };
    }
    var payload = raw;
    if (typeof raw === "string") {
      try { payload = JSON.parse(raw); } catch (e) {
        return { ok: false, reason: "bad_response", message: "行情接口返回内容无法解析" };
      }
    }
    if (!payload || typeof payload !== "object") {
      return { ok: false, reason: "bad_response", message: "行情接口返回为空" };
    }
    if (payload.code != null && Number(payload.code) !== 0) {
      return {
        ok: false, reason: "api_error",
        message: "行情接口返回错误：" + (payload.msg || ("code=" + payload.code)),
      };
    }
    var root = payload.data && payload.data[sym];
    if (!root || typeof root !== "object") {
      return { ok: false, reason: "empty", message: "行情接口未返回该标的的日线数据" };
    }
    var rows = null;
    var usedSource = "qfq";
    if (Array.isArray(root.qfqday) && root.qfqday.length) rows = root.qfqday;
    else if (Array.isArray(root.day) && root.day.length) { rows = root.day; usedSource = "day"; }
    if (!rows || !rows.length) {
      return { ok: false, reason: "empty", message: "行情接口未返回该标的的日线数据（可能为新股、长期停牌或代码无 K 线）" };
    }

    var parsed = [];
    rows.forEach(function (row) {
      if (!Array.isArray(row) || row.length < 6) return;
      var date = String(row[0] || "").slice(0, 10);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return;
      var o = num(row[1]), c = num(row[2]), h = num(row[3]), l = num(row[4]), v = num(row[5]);
      if (o == null || c == null || h == null || l == null) return;
      parsed.push({ date: date, o: o, h: h, l: l, c: c, v: v == null ? 0 : v });
    });
    if (!parsed.length) {
      return { ok: false, reason: "bad_response", message: "日线数据格式异常，无法解析" };
    }
    parsed.sort(function (a, b) { return a.date < b.date ? -1 : a.date > b.date ? 1 : 0; });
    var dedup = [];
    parsed.forEach(function (p) {
      if (dedup.length && dedup[dedup.length - 1].date === p.date) dedup[dedup.length - 1] = p;
      else dedup.push(p);
    });
    if (dedup.length < 2) {
      return { ok: false, reason: "insufficient", message: "日线数据不足（仅 " + dedup.length + " 根）" };
    }

    var dates = dedup.map(function (p) { return p.date; });
    var closes = dedup.map(function (p) { return p.c; });
    var bars = dedup.map(function (p, i) {
      // 腾讯 volume 单位为“手”，平台图表统一为“万股”（1 手 = 100 股 → /100）
      var volWan = Math.round((p.v / 100) * 100) / 100;
      return [
        i, p.o, p.h, p.l, p.c, volWan,
        movingAverage(closes, i, 5),
        movingAverage(closes, i, 10),
        movingAverage(closes, i, 20),
        movingAverage(closes, i, 60),
        null, null,
      ];
    });
    return {
      ok: true, bars: bars, dates: dates,
      first: dates[0], last: dates[dates.length - 1],
      count: dates.length, source: usedSource,
    };
  }

  /**
   * 从页面数据包中合并个股基本信息：scores → signals → monitor → 概念深度 → 涨跌停梯队 → 概念归属。
   * 仅使用已有字段，不虚构价格/评分。
   */
  function resolveInfo(data, code, nameHint) {
    var c = String(code == null ? "" : code).trim();
    var info = {
      code: c, name: nameHint ? String(nameHint) : "", pool: "", board: "", etfCategory: null,
      close: null, pct: null, amount: null, turnover: null, score: null, rank: null,
      nFactors: null, weightCoverage: null, eligible: null, flags: "",
      lab: null, buyScore: null, sellScore: null, netScore: null, tier: "",
      source: "", found: false, note: "",
    };
    function applySignal(sg) {
      if (!sg) return;
      if (sg.lab != null && num(sg.lab) != null) info.lab = num(sg.lab);
      if (num(sg.bs) != null) info.buyScore = num(sg.bs);
      if (num(sg.ss) != null) info.sellScore = num(sg.ss);
      if (num(sg.net) != null) info.netScore = num(sg.net);
      if (!info.tier && sg.tier) info.tier = String(sg.tier);
    }
    data = data || {};
    var scores = (data.scores && data.scores.stocks) || [];
    var s = null;
    for (var i = 0; i < scores.length; i += 1) {
      if (scores[i] && scores[i].c === c) { s = scores[i]; break; }
    }
    var sigMap = (data.signals && data.signals.stocks) || {};
    var sg = sigMap[c] || null;
    if (s) {
      info.name = s.n || info.name;
      info.pool = s.p || "";
      info.board = s.b || "";
      info.etfCategory = s.ec || null;
      info.close = num(s.cl);
      info.pct = num(s.pc);
      info.amount = num(s.am);
      info.turnover = num(s.to);
      info.score = num(s.sc);
      info.rank = num(s.rk);
      info.nFactors = num(s.nf);
      info.weightCoverage = num(s.wc);
      info.eligible = s.el;
      info.flags = s.fl || "";
      info.source = "scores";
      info.found = true;
      applySignal(sg);
      return info;
    }
    if (sg) {
      info.name = sg.n || info.name;
      info.pool = sg.p || "";
      info.board = sg.b || "";
      info.etfCategory = sg.ec || null;
      info.close = num(sg.cl);
      info.pct = num(sg.pc);
      info.amount = num(sg.am);
      info.turnover = num(sg.to);
      info.score = num(sg.sc);
      info.rank = num(sg.rk);
      info.eligible = sg.el;
      info.source = "signals";
      info.found = true;
      applySignal(sg);
      return info;
    }
    var candidates = (data.monitor && data.monitor.candidates) || [];
    for (var j = 0; j < candidates.length; j += 1) {
      var m = candidates[j];
      if (!m || m.c !== c) continue;
      info.name = m.n || info.name;
      info.board = m.b || "";
      info.close = num(m.cl);
      info.pct = num(m.pc);
      info.amount = num(m.am);
      info.turnover = null;
      info.note = "盘后监控候选";
      info.source = "monitor";
      info.found = true;
      applySignal(m);
      return info;
    }
    var cd = (data.market && data.market.concept_deep) || {};
    var boards = (cd.ladders && cd.ladders.boards) || [];
    for (var bi = 0; bi < boards.length; bi += 1) {
      var bd = boards[bi] || {};
      var rows = (bd.ladder || []).concat(bd.old_dragons || []);
      for (var ri = 0; ri < rows.length; ri += 1) {
        var z = rows[ri];
        if (!z || z.c !== c) continue;
        info.name = z.n || info.name;
        info.pct = num(z.p1 != null ? z.p1 : z.r3);
        info.source = "concept_deep";
        info.found = true;
        info.note = bd.b ? ("概念深度 · " + bd.b + (z.tier ? " / " + z.tier : "")) : "概念深度";
        return info;
      }
    }
    var ladders = [].concat(
      (data.market && data.market.limit_up_ladder) || [],
      (data.market && data.market.limit_down) || []
    );
    for (var li = 0; li < ladders.length; li += 1) {
      var x = ladders[li];
      if (!x || (x.code || x.c) !== c) continue;
      info.name = x.name || x.n || info.name;
      info.pct = num(x.pct_chg != null ? x.pct_chg : x.p1);
      info.amount = num(x.amount);
      info.source = "limit_ladder";
      info.found = true;
      info.note = x.streak ? ("涨停/连板梯队（估算）· " + x.streak + " 连板") : "涨跌停/连板梯队（估算）";
      return info;
    }
    var names = (cd.membership && cd.membership.names) || {};
    if (names[c]) {
      info.name = names[c];
      info.source = "membership";
      info.found = true;
      info.note = "重点概念成分股（仅名称/代码）";
      return info;
    }
    if (nameHint) info.name = String(nameHint);
    return info;
  }

  /**
   * 渲染 K 线 SVG 内部元素（蜡烛 + 成交量 + MA5/10/20/60，可选 B/S 标记）。
   * 复用 Tab3 的 .sig-* 样式；bars 索引 b[0] 对应 dates 下标。
   */
  function renderKlineSvg(opts) {
    opts = opts || {};
    var allBars = opts.bars || [];
    var dates = opts.dates || [];
    var range = Number(opts.range) > 0 ? Number(opts.range) : allBars.length;
    var bars = range > 0 && allBars.length > range ? allBars.slice(-range) : allBars;
    if (bars.length < 2) return '<text x="450" y="215" text-anchor="middle" class="sig-axis-text">K线数据不足</text>';
    var W = 900, H = 430, padL = 54, padR = 12, padT = 12, priceB = 300, volT = 322, volB = 386;
    var lo = Infinity, hi = -Infinity;
    bars.forEach(function (b) {
      lo = Math.min(lo, Number(b[3]));
      hi = Math.max(hi, Number(b[2]));
      [b[6], b[7], b[8], b[9]].forEach(function (m) {
        if (m != null && Number.isFinite(Number(m))) {
          lo = Math.min(lo, Number(m));
          hi = Math.max(hi, Number(m));
        }
      });
    });
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
      return '<text x="450" y="215" text-anchor="middle" class="sig-axis-text">K线数据不足</text>';
    }
    var pad = Math.max((hi - lo) * 0.06, Math.max(Math.abs(hi), 1) * 0.01);
    lo -= pad; hi += pad;
    var n = bars.length;
    var step = (W - padL - padR) / n;
    var xAt = function (i) { return padL + (i + 0.5) * step; };
    var yAt = function (v) { return padT + ((hi - Number(v)) / (hi - lo)) * (priceB - padT); };
    var out = "";
    for (var g = 0; g <= 4; g += 1) {
      var val = hi - ((hi - lo) * g) / 4;
      var y = yAt(val);
      out += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + y.toFixed(1) + '" class="sig-grid-line"/>';
      out += '<text x="' + (padL - 6) + '" y="' + (y + 3).toFixed(1) + '" text-anchor="end" class="sig-axis-text">' + val.toFixed(val >= 100 ? 1 : 2) + "</text>";
    }
    var maxV = Math.max.apply(null, bars.map(function (b) { return Number(b[5]) || 0; }).concat([1e-9]));
    var bodyW = Math.max(1.4, Math.min(8, step * 0.62));
    bars.forEach(function (b, i) {
      var o = b[1], h = b[2], l = b[3], c = b[4], v = b[5];
      var up = c >= o;
      var x = xAt(i);
      var cls = up ? "sig-candle-up" : "sig-candle-down";
      var yH = yAt(h), yL = yAt(l), yO = yAt(o), yC = yAt(c);
      out += '<line x1="' + x.toFixed(1) + '" y1="' + yH.toFixed(1) + '" x2="' + x.toFixed(1) + '" y2="' + yL.toFixed(1) + '" class="sig-wick ' + cls + '"/>';
      var top = Math.min(yO, yC), bh = Math.max(1, Math.abs(yC - yO));
      out += '<rect x="' + (x - bodyW / 2).toFixed(1) + '" y="' + top.toFixed(1) + '" width="' + bodyW.toFixed(1) + '" height="' + bh.toFixed(1) + '" class="' + cls + '"/>';
      var vh = ((Number(v) || 0) / maxV) * (volB - volT);
      out += '<rect x="' + (x - bodyW / 2).toFixed(1) + '" y="' + (volB - vh).toFixed(1) + '" width="' + bodyW.toFixed(1) + '" height="' + Math.max(0.5, vh).toFixed(1) + '" class="sig-vol ' + (up ? "up" : "down") + '"/>';
    });
    var maDefs = [[6, "sig-ma5"], [7, "sig-ma10"], [8, "sig-ma20"], [9, "sig-ma60"]];
    maDefs.forEach(function (def) {
      var idx = def[0], cls = def[1];
      var seg = "";
      var segs = [];
      bars.forEach(function (b, i) {
        var mv = b[idx];
        if (mv == null || !Number.isFinite(Number(mv))) {
          if (seg) { segs.push(seg); seg = ""; }
          return;
        }
        seg += (seg ? "L" : "M") + xAt(i).toFixed(1) + "," + yAt(mv).toFixed(1);
      });
      if (seg) segs.push(seg);
      if (segs.length) out += '<path d="' + segs.join(" ") + '" class="' + cls + '"/>';
    });
    if (opts.showMarks) {
      var th = opts.thresholds || { strong_buy: 20, buy: 10, sell: -10, strong_sell: -20 };
      var labOf = function (b) {
        if (b[10] == null || b[11] == null) return 0;
        var net = Number(b[10]) - Number(b[11]);
        if (net >= th.strong_buy) return 2;
        if (net >= th.buy) return 1;
        if (net <= th.strong_sell) return -2;
        if (net <= th.sell) return -1;
        return 0;
      };
      var prevLab = labOf(bars[0]);
      for (var k = 1; k < n; k += 1) {
        var bar = bars[k];
        var lab = labOf(bar);
        var xk = xAt(k);
        if (lab >= 1 && prevLab <= 0) {
          var yb = yAt(bar[3]) + 4;
          out += '<polygon points="' + (xk - 4).toFixed(1) + "," + (yb + 7).toFixed(1) + " " + (xk + 4).toFixed(1) + "," + (yb + 7).toFixed(1) + " " + xk.toFixed(1) + "," + yb.toFixed(1) + '" class="sig-mark-buy"/>';
          out += '<text x="' + xk.toFixed(1) + '" y="' + (yb + 18).toFixed(1) + '" text-anchor="middle" class="sig-mark-text buy">B</text>';
        } else if (lab <= -1 && prevLab >= 0) {
          var ys = yAt(bar[2]) - 4;
          out += '<polygon points="' + (xk - 4).toFixed(1) + "," + (ys - 7).toFixed(1) + " " + (xk + 4).toFixed(1) + "," + (ys - 7).toFixed(1) + " " + xk.toFixed(1) + "," + ys.toFixed(1) + '" class="sig-mark-sell"/>';
          out += '<text x="' + xk.toFixed(1) + '" y="' + (ys - 10).toFixed(1) + '" text-anchor="middle" class="sig-mark-text sell">S</text>';
        }
        prevLab = lab;
      }
    }
    var ticks = n <= 30 ? [0, n - 1] : [0, Math.floor((n - 1) / 4), Math.floor((n - 1) / 2), Math.floor((3 * (n - 1)) / 4), n - 1];
    ticks.forEach(function (i, k) {
      var b = bars[i];
      var dstr = dates[Number(b[0])];
      if (!dstr) return;
      var anchor = k === 0 ? "start" : k === ticks.length - 1 ? "end" : "middle";
      out += '<text x="' + xAt(i).toFixed(1) + '" y="' + (H - 16) + '" text-anchor="' + anchor + '" class="sig-axis-text">' + esc(dstr) + "</text>";
    });
    out += '<text x="' + padL + '" y="' + (volT - 7) + '" class="sig-axis-text">成交量(万股)</text>';
    return out;
  }

  return {
    RANGE: RANGE,
    FETCH_LIMIT: FETCH_LIMIT,
    resolveSymbol: resolveSymbol,
    tencentKlineUrl: tencentKlineUrl,
    parseTencentKline: parseTencentKline,
    resolveInfo: resolveInfo,
    renderKlineSvg: renderKlineSvg,
  };
});
