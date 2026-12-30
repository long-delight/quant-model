/* 板块成分股展开（v0.14）：纯逻辑（UMD，可在浏览器与 Node 测试中共用）
 *
 * 数据来源：window.QUANT_BOARD_MEMBERS（懒加载的 web/data/board_members.js）
 *   { date, snapshot, boards: {板块名: {c: 东财代码, e: 东财概念名, d: 快照日, m: [成分代码...]}},
 *     extra: {代码: [名称, 收盘, 涨跌幅, 成交额亿, 换手率%, 市场]}, meta }
 * 打分池内个股的行情与推荐分（综合分）直接复用 bundle 的 scores.stocks；extra 为不在打分池的成分股。
 *
 * 口径：
 *   - 分页：默认每页 30 只（PAGE_SIZE），"展开更多" 每次再显示 30 只；
 *   - 排序：每个维度分别提供 倒序(高→低) 与 正序(低→高) 两个独立选项；
 *   - 缺失值（无该字段，例如非打分池个股没有推荐分）无论正序/倒序都排在最后，同值按代码升序稳定排列。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.BoardMembers = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var PAGE_SIZE = 30;

  var SORT_OPTIONS = [
    { key: "score", dir: "desc", field: "sc", label: "推荐分 高→低", short: "推荐分", arrow: "↓" },
    { key: "score", dir: "asc", field: "sc", label: "推荐分 低→高", short: "推荐分", arrow: "↑" },
    { key: "pct", dir: "desc", field: "pc", label: "涨跌幅 高→低", short: "涨跌幅", arrow: "↓" },
    { key: "pct", dir: "asc", field: "pc", label: "涨跌幅 低→高", short: "涨跌幅", arrow: "↑" },
    { key: "amount", dir: "desc", field: "am", label: "成交额 高→低", short: "成交额", arrow: "↓" },
    { key: "amount", dir: "asc", field: "am", label: "成交额 低→高", short: "成交额", arrow: "↑" },
    { key: "turnover", dir: "desc", field: "to", label: "换手率 高→低", short: "换手率", arrow: "↓" },
    { key: "turnover", dir: "asc", field: "to", label: "换手率 低→高", short: "换手率", arrow: "↑" },
    { key: "price", dir: "desc", field: "cl", label: "最新价 高→低", short: "最新价", arrow: "↓" },
    { key: "price", dir: "asc", field: "cl", label: "最新价 低→高", short: "最新价", arrow: "↑" },
  ];
  var DEFAULT_SORT = { key: "score", dir: "desc" };

  function optionId(key, dir) {
    return String(key) + ":" + String(dir);
  }

  function findOption(key, dir) {
    var id = optionId(key, dir);
    for (var i = 0; i < SORT_OPTIONS.length; i++) {
      if (optionId(SORT_OPTIONS[i].key, SORT_OPTIONS[i].dir) === id) return SORT_OPTIONS[i];
    }
    return null;
  }

  function normalizeSort(sort) {
    var s = sort || {};
    var hit = findOption(s.key, s.dir);
    if (hit) return { key: hit.key, dir: hit.dir, field: hit.field };
    return { key: DEFAULT_SORT.key, dir: DEFAULT_SORT.dir, field: "sc" };
  }

  function toNum(v) {
    if (v === null || v === undefined || v === "") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }

  // bundle scores.stocks（{c,n,p,b,cl,pc,am,to,sc,rk,el,...}）+ extra → 代码索引
  function buildStockIndex(scoresStocks, extra) {
    var idx = {};
    (scoresStocks || []).forEach(function (s) {
      if (!s || !s.c) return;
      idx[s.c] = {
        c: s.c,
        n: s.n || s.c,
        cl: toNum(s.cl),
        pc: toNum(s.pc),
        am: toNum(s.am),
        to: toNum(s.to),
        sc: toNum(s.sc),
        rk: toNum(s.rk),
        el: s.el === undefined || s.el === null ? null : Number(s.el),
        pool: s.p || null,
        board: s.b || null,
        pooled: true,
        hasScore: toNum(s.sc) !== null,
      };
    });
    var ex = extra || {};
    Object.keys(ex).forEach(function (code) {
      if (idx[code]) return;
      var e = ex[code] || [];
      idx[code] = {
        c: code,
        n: e[0] || code,
        cl: toNum(e[1]),
        pc: toNum(e[2]),
        am: toNum(e[3]),
        to: toNum(e[4]),
        sc: null,
        rk: null,
        el: null,
        pool: null,
        board: e[5] || null,
        pooled: false,
        hasScore: false,
      };
    });
    return idx;
  }

  function buildMembers(codes, index) {
    var idx = index || {};
    var out = [];
    (codes || []).forEach(function (raw) {
      var code = String(raw == null ? "" : raw).trim();
      if (!code) return;
      var hit = idx[code];
      if (hit) {
        out.push(hit);
      } else {
        out.push({
          c: code, n: code, cl: null, pc: null, am: null, to: null,
          sc: null, rk: null, el: null, pool: null, board: null, pooled: false, hasScore: false, missing: true,
        });
      }
    });
    return out;
  }

  // 排序：缺失值恒排最后；同值按代码升序（稳定、可预期）
  function sortMembers(rows, key, dir) {
    var opt = normalizeSort({ key: key, dir: dir });
    var field = opt.field;
    var sign = opt.dir === "asc" ? 1 : -1;
    var arr = (rows || []).slice();
    arr.sort(function (a, b) {
      var va = a ? toNum(a[field]) : null;
      var vb = b ? toNum(b[field]) : null;
      if (va === null && vb === null) return String(a.c).localeCompare(String(b.c));
      if (va === null) return 1;
      if (vb === null) return -1;
      if (va !== vb) return (va - vb) * sign;
      return String(a.c).localeCompare(String(b.c));
    });
    return arr;
  }

  function pageSlice(rows, limit) {
    var n = toNum(limit);
    if (n === null || n < 0) n = PAGE_SIZE;
    return (rows || []).slice(0, Math.floor(n));
  }

  function nextLimit(limit, total) {
    var cur = toNum(limit);
    if (cur === null || cur < 0) cur = 0;
    var t = toNum(total);
    if (t === null || t < 0) t = 0;
    return Math.min(Math.floor(t), Math.floor(cur) + PAGE_SIZE);
  }

  function hasMore(limit, total) {
    var t = toNum(total);
    if (t === null) return false;
    return (toNum(limit) || 0) < t;
  }

  return {
    PAGE_SIZE: PAGE_SIZE,
    SORT_OPTIONS: SORT_OPTIONS,
    DEFAULT_SORT: DEFAULT_SORT,
    optionId: optionId,
    findOption: findOption,
    normalizeSort: normalizeSort,
    buildStockIndex: buildStockIndex,
    buildMembers: buildMembers,
    sortMembers: sortMembers,
    pageSlice: pageSlice,
    nextLimit: nextLimit,
    hasMore: hasMore,
  };
});
