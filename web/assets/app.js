/* 大A个人量化工作台 · 首版前端（无外部依赖，可 file:// 直接打开） */
(function () {
  "use strict";

  const DATA = window.QUANT_DATA;
  const $ = (id) => document.getElementById(id);

  const esc = (v) =>
    String(v == null ? "" : v).replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));

  const fmt = (v, digits) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    return Number(v).toFixed(digits == null ? 2 : digits);
  };
  const fmtSignedPct = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  };
  const pctClass = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "flat";
    const n = Number(v);
    return n > 0 ? "up" : n < 0 ? "down" : "flat";
  };
  const nv = (v) => (v == null || Number.isNaN(Number(v)) ? -Infinity : Number(v));
  const fmtFlow = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(2) + " 亿";
  };
  const fmtDelta = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n;
  };

  const POOL_LABEL = { main: "主板", chinext: "创业板", etf: "ETF" };
  const FLAG_FALLBACK = {
    ma5_pressure_gt5: "MA5压制>5天",
    lot_over_40pct: "一手金额>账户40%",
  };

  if (!DATA) {
    const box = $("data-error");
    box.classList.remove("hidden");
    box.innerHTML = "未找到数据文件 <code>web/data/bundle.js</code>。请先在项目目录运行 <code>python -m quantlab refresh</code>，然后刷新本页面。";
    return;
  }

  const meta = DATA.meta || {};
  const scoresData = DATA.scores || { stocks: [], details: {}, weights: [] };
  const factorsData = DATA.factors || { implemented: [], planned: [] };
  const market = DATA.market || {};
  const review = DATA.review || {};
  const backtest = DATA.backtest || { available: false, reason: "尚未运行回测" };
  const factorV2 = DATA.factor_v2 || { available: false, reason: "尚未运行 v2 因子定义验证" };
  const signalsData = DATA.signals || { available: false, reason: "尚未运行个股 K 线与买卖点扫描" };
  const flagLabels = Object.assign({}, FLAG_FALLBACK, meta.flag_labels || {});
  const factorMeta = {};
  (factorsData.implemented || []).forEach((f) => { factorMeta[f.key] = f; });

  // ================= 标签页切换 =================
  const tabButtons = Array.from(document.querySelectorAll(".tab"));
  const panels = Array.from(document.querySelectorAll(".panel"));
  function activateTab(tabId, pushHash) {
    tabButtons.forEach((b) => {
      const on = b.dataset.tab === tabId;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    panels.forEach((p) => p.classList.toggle("active", p.id === tabId));
    if (pushHash && history.replaceState) {
      history.replaceState(null, "", "#" + tabId);
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
  tabButtons.forEach((btn) => btn.addEventListener("click", () => activateTab(btn.dataset.tab, true)));
  if (location.hash && /^#tab-\d$/.test(location.hash)) {
    activateTab(location.hash.slice(1), false);
    // 浏览器对 #tab-x 的默认锚点滚动会把页头滚出视口；加载完成后回到顶部
    const resetTop = () => window.scrollTo(0, 0);
    resetTop();
    setTimeout(resetTop, 200);
    window.addEventListener("load", () => { resetTop(); setTimeout(resetTop, 200); }, { once: true });
  }

  // ================= 顶栏 / 页脚 =================
  function renderTop() {
    const sc = meta.scoring || {};
    const pc = sc.pool_counts || {};
    const mainN = (pc.main || {}).scored || 0;
    const chN = (pc.chinext || {}).scored || 0;
    const etfN = (pc.etf || {}).scored || 0;
    const items = [
      `<span class="status-pill"><span class="dot"></span>数据 <b>${esc(meta.trade_date || "—")}</b></span>`,
      `<span class="status-pill hide-mobile">主板 <b>${mainN}</b> · 创业板 <b>${chN}</b> · ETF <b>${etfN}</b></span>`,
      `<span class="status-pill hide-mobile">因子 <b>${(factorsData.implemented || []).length}</b></span>`,
      `<span class="status-pill warn">离线 · 未接AI/实盘</span>`,
    ];
    $("top-status").innerHTML = items.join("");

    const sources = (meta.coverage || {}).sources || {};
    const srcText = Object.values(sources).join("；") || "—";
    $("footer").innerHTML =
      `<b>免责声明：</b>${esc(meta.disclaimer || "仅用于个人研究，不构成投资建议。")}<br/>` +
      `<b>数据与口径：</b>${esc(srcText)}。数据为前复权日线；涨停/连板为阈值估算；概念板块来自同花顺（东财降级）；回测为样本外评估、含交易成本与A股成交约束与弱市状态过滤（详见「04 滚动回测」）；个股K线买卖点为日线规则信号（signal-v1，16 指标加权，历史胜率相对沪深300、含成本调整口径，详见「03 个股K线」）。资金流/龙虎榜/融资/财务/概念历史按 config/data_rules.json 规则自动抓取入库（单数据集失败保留旧缓存，未覆盖时因子缺省、权重降级，详见「08 数据管道」）；离线模拟盘为浏览器本地演练（localStorage，不接券商/实盘，详见「06 模拟盘」）；盘后监控与本地告警（非实时/非 AI，monitor-v1，详见「05 盘后监控」）。<br/>` +
      `<b>版本：</b>v${esc(meta.version || "0.1.0")} · 页面数据生成于 ${esc(meta.generated_at || "—")}（北京时间） · ` +
      `本页面仅读取本地 <code>web/data/bundle.js</code>，不上传任何数据。`;
  }

  // ================= Tab 01 选股打分 =================
  const state = { pool: "main", onlyEligible: true, search: "", sort: "rank", limit: 80 };
  // v0.19：Tab01 分栏（今日选股打分 / 昨日Top30 / 自选）
  const t1State = { mode: "today" };
  const FAV_KEY = "quantlab_watchlist_v1";
  const favStore = { list: [], loaded: false };

  function favLoad() {
    if (favStore.loaded) return;
    favStore.loaded = true;
    try {
      const raw = window.localStorage ? window.localStorage.getItem(FAV_KEY) : null;
      const arr = raw ? JSON.parse(raw) : [];
      favStore.list = Array.isArray(arr) ? arr.filter((x) => x && /^\d{6}$/.test(String(x.c))) : [];
    } catch (e) { favStore.list = []; }
  }
  function favSave() {
    try { if (window.localStorage) window.localStorage.setItem(FAV_KEY, JSON.stringify(favStore.list)); } catch (e) { /* 忽略 */ }
  }
  function favHas(code) {
    favLoad();
    return favStore.list.some((x) => String(x.c) === String(code));
  }
  function favResolve(code) {
    code = String(code || "");
    const s = (scoresData.stocks || []).find((x) => String(x.c) === code);
    if (s) return { c: code, n: s.n, pool: s.p, board: s.b, cl: s.cl, pc: s.pc, am: s.am, to: s.to, sc: s.sc, rk: s.rk, el: s.el, src: "scores" };
    const bmD = bmData();
    const ex = bmD && bmD.extra ? bmD.extra[code] : null;
    if (Array.isArray(ex) && (ex[0] || ex[1] != null)) {
      return {
        c: code, n: ex[0] || code, pool: null, board: ex[5] || "",
        cl: ex[1] == null ? null : Number(ex[1]), pc: ex[2] == null ? null : Number(ex[2]),
        am: ex[3] == null ? null : Number(ex[3]), to: ex[4] == null ? null : Number(ex[4]),
        sc: null, rk: null, src: "board_members",
      };
    }
    const sig = signalsData && signalsData.stocks ? signalsData.stocks[code] : null;
    if (sig && sig.n) {
      return {
        c: code, n: sig.n, pool: sig.p || null, board: null,
        cl: sig.cl == null ? null : Number(sig.cl), pc: sig.pc == null ? null : Number(sig.pc),
        am: sig.am == null ? null : Number(sig.am), to: null, sc: null, rk: null, src: "signals",
      };
    }
    return { c: code, n: code, pool: null, board: null, cl: null, pc: null, am: null, to: null, sc: null, rk: null, src: "none" };
  }
  function favBtnHtml(code, name) {
    const on = favHas(code);
    return `<button class="fav-btn${on ? " on" : ""}" type="button" data-fav-toggle="${esc(code)}" data-fav-name="${esc(name || "")}" title="${on ? "移出自选" : "加入自选"}" aria-label="${on ? "移出自选" : "加入自选"}">${on ? "★" : "☆"}</button>`;
  }
  function syncFavUI() {
    favLoad();
    document.querySelectorAll("[data-fav-toggle]").forEach((btn) => {
      const on = favHas(btn.getAttribute("data-fav-toggle"));
      if (btn.classList.contains("btn")) {
        btn.textContent = on ? "★ 已加自选（点击移出）" : "☆ 加入自选";
        btn.classList.toggle("fav-on", on);
        return;
      }
      btn.classList.toggle("on", on);
      btn.textContent = on ? "★" : "☆";
      btn.title = on ? "移出自选" : "加入自选";
      btn.setAttribute("aria-label", on ? "移出自选" : "加入自选");
    });
    const cnt = $("fav-count-inline");
    if (cnt) cnt.textContent = String(favStore.list.length);
    const chips = $("fav-chips");
    if (chips) chips.innerHTML = `<span class="chip accent">自选 <b>${favStore.list.length}</b> 只</span><span class="chip">仅保存在本浏览器</span>`;
  }
  function favToggle(code, name) {
    favLoad();
    code = String(code || "").trim();
    if (!/^\d{6}$/.test(code)) return;
    const i = favStore.list.findIndex((x) => String(x.c) === code);
    if (i >= 0) {
      favStore.list.splice(i, 1);
    } else {
      const d = favResolve(code);
      favStore.list.unshift({ c: code, n: name || d.n || code, ts: Date.now() });
    }
    favSave();
    syncFavUI();
    if (t1State.mode === "fav") renderFavTable();
  }
  // 全局捕获：点击 ☆/移除按钮时不触发所在行的详情弹窗
  document.addEventListener("click", (e) => {
    const fb = e.target && e.target.closest ? e.target.closest("[data-fav-toggle]") : null;
    if (!fb) return;
    e.preventDefault();
    e.stopPropagation();
    favToggle(fb.getAttribute("data-fav-toggle"), fb.getAttribute("data-fav-name"));
  }, true);

  function stocksInPool(pool) {
    return (scoresData.stocks || []).filter((s) => s.p === pool);
  }

  function filteredStocks() {
    let arr = stocksInPool(state.pool);
    if (state.onlyEligible) arr = arr.filter((s) => !!s.el);
    const q = state.search.trim().toLowerCase();
    if (q) {
      arr = arr.filter((s) => String(s.c).toLowerCase().includes(q) || String(s.n).toLowerCase().includes(q));
    }
    const cmp = {
      rank: (a, b) => a.rk - b.rk,
      score: (a, b) => b.sc - a.sc || a.rk - b.rk,
      pct_desc: (a, b) => (b.pc || 0) - (a.pc || 0),
      pct_asc: (a, b) => (a.pc || 0) - (b.pc || 0),
      amount: (a, b) => (b.am || 0) - (a.am || 0),
    }[state.sort] || ((a, b) => a.rk - b.rk);
    return arr.slice().sort(cmp);
  }

  function flagHtml(flags) {
    const list = String(flags || "").split(",").filter(Boolean);
    if (!list.length) return '<span class="tag ok">可执行</span>';
    return list.map((f) => `<span class="flag">${esc(flagLabels[f] || f)}</span>`).join("");
  }

  function renderScoreSummary() {
    const sc = meta.scoring || {};
    const poolCounts = sc.pool_counts || {};
    const stocks = scoresData.stocks || [];
    const mainEligible = (stocks.filter((s) => s.p === "main" && s.el)).length;
    const chEligible = (stocks.filter((s) => s.p === "chinext" && s.el)).length;
    const etfEligible = (stocks.filter((s) => s.p === "etf" && s.el)).length;
    const riskCount = stocks.filter((s) => !s.el).length;
    const cards = [
      { label: "主板 · 可执行", value: mainEligible, cls: "accent", note: `参与打分 ${(poolCounts.main || {}).scored || 0} 只` },
      { label: "创业板 · 参考", value: chEligible, cls: "", note: `单独排名，不与主板混排` },
      { label: "ETF 池 · 可执行", value: etfEligible, cls: "", note: `宽基 / 行业主题 / 跨境` },
      { label: "风险/资金剔除", value: riskCount, cls: "", note: "MA5压制>5天 或 一手>账户40%" },
      { label: "已实现因子", value: (factorsData.implemented || []).length, cls: "", note: "证据权重 v1.1 · 可配置" },
    ];
    $("score-summary").innerHTML = cards.map((c) => `
      <div class="sum-card">
        <div class="sum-label">${esc(c.label)}</div>
        <div class="sum-value ${c.cls}">${esc(c.value)}</div>
        <div class="sum-note">${esc(c.note)}</div>
      </div>`).join("");

    $("scores-head-chips").innerHTML = [
      `<span class="chip accent">交易日 <b>${esc(scoresData.date || "—")}</b></span>`,
      `<span class="chip">口径 <b>前复权日线</b></span>`,
      `<span class="chip">权重 <b>等权起步</b></span>`,
    ].join("");
    $("scores-subtitle").textContent =
      `数据日 ${scoresData.date || "—"} · 因子为截面百分位标准分（0~100）；主板为主选池，创业板单独作参考池；综合分不代表未来收益。`;
  }

  function renderTopPicks() {
    const pool = state.pool;
    const top = stocksInPool(pool).filter((s) => !!s.el).sort((a, b) => a.rk - b.rk).slice(0, 3);
    const label = POOL_LABEL[pool] || pool;
    if (!top.length) {
      $("top-picks").innerHTML = "";
      return;
    }
    $("top-picks").innerHTML = top.map((s) => `
      <div class="pick-card" data-code="${esc(s.c)}" role="button" tabindex="0" aria-label="查看 ${esc(s.n)} 详情与 K 线图" title="点击查看 ${esc(s.n)} 详情与 K 线">
        <div class="pick-top">
          <span class="pick-rank">${esc(label)} · 排名 ${esc(s.rk)}</span>
          <span class="pick-score">${fmt(s.sc, 1)}</span>
        </div>
        <div class="pick-name">${esc(s.n)}<span class="pick-code">${esc(s.c)}</span></div>
        <div class="pick-meta">
          <span class="${pctClass(s.pc)}">${fmtSignedPct(s.pc)}</span>
          <span>收盘 ${fmt(s.cl, 2)}</span>
          <span>成交 ${fmt(s.am, 2)} 亿</span>
          <span>${esc(s.nf)}/(${(factorsData.implemented || []).length}) 因子</span>
        </div>
        <div class="pick-badges">${flagHtml(s.fl)}</div>
      </div>`).join("");
  }

  function renderScoreTable() {
    const arr = filteredStocks();
    const shown = arr.slice(0, state.limit);
    const poolLabel = POOL_LABEL[state.pool] || state.pool;
    if (!shown.length) {
      $("scores-tbody").innerHTML = `<tr><td colspan="10"><div class="notice" style="margin:0">当前筛选下没有标的。可取消“仅显示可执行”或切换标的池。</div></td></tr>`;
    } else {
      $("scores-tbody").innerHTML = shown.map((s) => {
        const tagCls = s.p === "etf" ? "etf" : s.b === "chinext" ? "chinext" : "main";
        const tagLabel = s.p === "etf" ? (s.ec ? ({ broad: "宽基ETF", industry_theme: "行业主题ETF", cross_border: "跨境ETF" }[s.ec] || "ETF") : "ETF") : (s.b === "chinext" ? "创业板" : "主板");
        const rankCls = s.rk <= 10 ? "rank-cell top" : "rank-cell";
        return `<tr data-code="${esc(s.c)}" title="点击查看 ${esc(s.n)} 详情与 K 线">
          <td class="${rankCls}">${esc(s.rk)}</td>
          <td class="stock-cell"><span class="nm">${esc(s.n)}</span><span class="cd">${esc(s.c)}</span></td>
          <td class="hide-sm"><span class="tag ${tagCls}">${esc(tagLabel)}</span></td>
          <td class="num hide-sm">${fmt(s.cl, 2)}</td>
          <td class="num ${pctClass(s.pc)}">${fmtSignedPct(s.pc)}</td>
          <td class="num hide-sm">${fmt(s.am, 2)} 亿</td>
          <td class="num hide-sm">${s.to == null ? "—" : fmt(s.to, 2) + "%"}</td>
          <td>
            <div class="score-cell-wrap">
              <div class="score-bar"><span style="width:${Math.max(0, Math.min(100, Number(s.sc) || 0))}%"></span></div>
              <span class="score-num">${fmt(s.sc, 1)}</span>
            </div>
          </td>
          <td>${flagHtml(s.fl)}</td>
          <td>${favBtnHtml(s.c, s.n)}</td>
        </tr>`;
      }).join("");
    }
    $("scores-count").textContent =
      `${poolLabel} 共 ${arr.length} 条符合筛选，已显示 ${shown.length} 条（当前池参与打分 ${stocksInPool(state.pool).length} 只）`;
    const more = $("load-more");
    if (arr.length > shown.length) {
      more.classList.remove("hidden");
      more.textContent = `加载更多（剩余 ${arr.length - shown.length} 条）`;
    } else {
      more.classList.add("hidden");
    }
  }

  function renderFactorList() {
    const impl = factorsData.implemented || [];
    $("factor-count-inline").textContent = `${impl.length} 个`;
    $("factor-list").innerHTML = impl.map((f) => {
      const wpct = ((Number(f.weight_norm) || 0) * 100).toFixed(1);
      const dir = f.direction < 0 ? "原始值越低越好" : "原始值越高越好";
      return `<div class="factor-card">
        <div class="fc-top">
          <div><span class="fc-name">${esc(f.label)}</span> <span class="fc-key">${esc(f.key)}</span></div>
          <span class="fc-weight">${wpct}%</span>
        </div>
        <div class="fc-desc">${esc(f.description)}</div>
        <div class="fc-formula">口径：${esc(f.formula)}</div>
        <div class="fc-meta">
          <span class="tag">${esc(f.category || "")}</span>
          <span class="tag">${esc(f.source || "")}</span>
          <span class="tag">${esc(dir)}</span>
          ${f.provisional ? '<span class="tag warn">口径暂定</span>' : ""}
        </div>
      </div>`;
    }).join("");
    $("planned-list").innerHTML = (factorsData.planned || []).map((f) =>
      `<span class="planned-item" title="${esc(f.note || "")}"><b>${esc(f.label)}</b> ${esc(f.key)} · 需 ${esc(f.needs || "待定")}</span>`
    ).join("");
    // Tab 4 的当前权重
    $("weights-mini").innerHTML = impl.map((f) =>
      `<span class="w-chip">${esc(f.label)} <b>${((Number(f.weight_norm) || 0) * 100).toFixed(1)}%</b></span>`
    ).join("");
  }

  function fmtRaw(key, v) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    if (key === "ma5_pressure_days") return String(Math.round(Number(v)));
    const n = Number(v);
    if (Math.abs(n) >= 100) return n.toFixed(1);
    return n.toFixed(3);
  }

  // ---- 个股详情弹层（基本信息 + K线图 + 因子明细） ----
  const STOCK_DETAIL_ETF = { broad: "宽基ETF", industry_theme: "行业主题ETF", cross_border: "跨境ETF" };
  const sdState = { seq: 0, code: null, controller: null, timer: null };
  const sdModule = () => window.StockDetail || null;

  function sdAbortKline() {
    if (sdState.timer) { clearTimeout(sdState.timer); sdState.timer = null; }
    if (sdState.controller) {
      try { sdState.controller.abort(); } catch (e) {}
      sdState.controller = null;
    }
  }

  function sdSignalStock(code) {
    if (!signalsData || !signalsData.available) return null;
    const map = signalsData.stocks || {};
    return map[code] || null;
  }

  function sdLegendHtml(showMarks) {
    const base = [
      '<span><i class="lg-k up-c"></i>阳线</span>',
      '<span><i class="lg-k down-c"></i>阴线</span>',
      '<span><i class="lg-ma ma5"></i>MA5</span>',
      '<span><i class="lg-ma ma10"></i>MA10</span>',
      '<span><i class="lg-ma ma20"></i>MA20</span>',
      '<span><i class="lg-ma ma60"></i>MA60</span>',
    ];
    if (showMarks) {
      base.push('<span><i class="lg-mark buy">B</i>买点标记</span>');
      base.push('<span><i class="lg-mark sell">S</i>卖点标记</span>');
    }
    return base.join("");
  }

  function sdKlineStateHtml(kind, title, msg, retryCode) {
    const icon = kind === "loading"
      ? '<span class="sd-spinner" aria-hidden="true"></span>'
      : kind === "error"
        ? '<span class="sd-state-icon sd-error" aria-hidden="true">!</span>'
        : '<span class="sd-state-icon" aria-hidden="true">—</span>';
    const retry = retryCode
      ? `<button class="btn ghost sd-retry-btn" type="button" data-stock-kline-retry="${esc(retryCode)}">重新获取 K 线</button>`
      : "";
    return `<div class="sd-kline-state sd-${esc(kind)}" role="${kind === "error" ? "alert" : "status"}">
      ${icon}<div class="sd-state-text"><b>${esc(title)}</b><div class="muted small">${esc(msg)}</div>${retry}</div>
    </div>`;
  }

  function sdFillLocalKline(code) {
    const SD = sdModule();
    const sg = sdSignalStock(code);
    const box = $("sd-kline-box");
    if (!SD || !sg || !box) return false;
    const metaEl = $("sd-kline-meta");
    const legendEl = $("sd-kline-legend");
    const bars = sg.bars || [];
    const dates = (signalsData && signalsData.dates) || [];
    if (bars.length < 2) {
      if (metaEl) metaEl.textContent = "数据源：页面离线数据包 · 数据不足";
      box.innerHTML = sdKlineStateHtml("empty", "暂无 K 线数据", "该股在观察池中，但离线数据包未包含足够的日线序列。");
      if (legendEl) legendEl.innerHTML = sdLegendHtml(false);
      return true;
    }
    const range = Math.min(SD.RANGE || 100, bars.length);
    const firstBar = bars[bars.length - range];
    const lastBar = bars[bars.length - 1];
    const startDate = dates[firstBar[0]] || "—";
    const endDate = dates[lastBar[0]] || "—";
    if (metaEl) metaEl.textContent = `数据源：页面离线数据包（含 B/S 买卖点标记，离线可用）· 显示近 ${range} 个交易日（${startDate} ~ ${endDate}）`;
    box.innerHTML = `<svg viewBox="0 0 900 430" class="sd-kline-svg" role="img" aria-label="${esc((sg.n || code) + " K线图")}">${
      SD.renderKlineSvg({ bars, dates, range, showMarks: true, thresholds: (signalsData.config || {}).thresholds })
    }</svg>`;
    if (legendEl) legendEl.innerHTML = sdLegendHtml(true);
    return true;
  }

  function sdLoadRemoteKline(code, seq) {
    const SD = sdModule();
    const box = $("sd-kline-box");
    const metaEl = $("sd-kline-meta");
    const legendEl = $("sd-kline-legend");
    if (!box || seq !== sdState.seq) return;
    if (legendEl) legendEl.innerHTML = sdLegendHtml(false);
    if (!SD) {
      if (metaEl) metaEl.textContent = "数据源：—";
      box.innerHTML = sdKlineStateHtml("error", "K 线组件未加载", "缺少 assets/stock-detail.js，请刷新页面或检查部署是否完整。");
      return;
    }
    const url = SD.tencentKlineUrl(code, SD.FETCH_LIMIT || 150);
    if (!url) {
      if (metaEl) metaEl.textContent = "数据源：—";
      box.innerHTML = sdKlineStateHtml("empty", "暂无 K 线数据", "代码格式不支持（仅支持 6 位沪深 A 股/ETF 代码）。");
      return;
    }
    sdAbortKline();
    const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
    sdState.controller = ctrl;
    let timedOut = false;
    if (metaEl) metaEl.textContent = "数据源：腾讯行情（按需拉取前复权日线）· 加载中…";
    box.innerHTML = sdKlineStateHtml("loading", "K 线加载中…", `正在按需获取 ${code} 的前复权日线，通常 1~2 秒完成`);
    const timer = setTimeout(() => {
      timedOut = true;
      if (ctrl) ctrl.abort();
    }, 9000);
    sdState.timer = timer;
    const done = () => {
      if (sdState.timer === timer) { clearTimeout(timer); sdState.timer = null; }
    };
    fetch(url, { signal: ctrl ? ctrl.signal : undefined, cache: "no-store" })
      .then((r) => {
        if (!r.ok) { const err = new Error("HTTP " + r.status); err.type = "http"; throw err; }
        return r.json();
      })
      .then((payload) => {
        if (seq !== sdState.seq) return;
        const res = SD.parseTencentKline(payload, code);
        if (!res.ok) {
          if (res.reason === "empty" || res.reason === "insufficient") {
            box.innerHTML = sdKlineStateHtml("empty", "暂无 K 线数据", (res.message || "行情接口未返回日线") + "。基本信息来自页面数据包，可稍后重试。", code);
            if (metaEl) metaEl.textContent = "数据源：腾讯行情 · 无数据";
          } else {
            box.innerHTML = sdKlineStateHtml("error", "K 线加载失败", res.message || "行情数据解析失败", code);
            if (metaEl) metaEl.textContent = "数据源：腾讯行情 · 加载失败";
          }
          return;
        }
        const range = Math.min(SD.RANGE || 100, res.bars.length);
        const startDate = res.dates[res.bars[res.bars.length - range][0]] || res.first;
        const srcLabel = res.source === "qfq" ? "腾讯行情前复权日线" : "腾讯行情日线";
        if (metaEl) metaEl.textContent = `数据源：${srcLabel}（按需拉取）· 显示近 ${range} 个交易日（${startDate} ~ ${res.last}）`;
        box.innerHTML = `<svg viewBox="0 0 900 430" class="sd-kline-svg" role="img" aria-label="${esc(code + " K线图")}">${
          SD.renderKlineSvg({ bars: res.bars, dates: res.dates, range })
        }</svg>`;
        if (legendEl) legendEl.innerHTML = sdLegendHtml(false);
      })
      .catch((err) => {
        if (seq !== sdState.seq) return;
        if (err && err.name === "AbortError" && !timedOut) return;
        let reason = "";
        if (timedOut) reason = "请求超时（9 秒未返回），请检查网络后重试。";
        else if (err && err.type === "http") reason = `行情接口返回异常（${err.message}），请稍后重试。`;
        else reason = `网络错误或行情接口暂不可用（${(err && err.message) || "fetch failed"}），请稍后重试。`;
        box.innerHTML = sdKlineStateHtml("error", "K 线加载失败", reason, code);
        if (metaEl) metaEl.textContent = "数据源：腾讯行情 · 加载失败";
      })
      .then(done, done);
  }

  // ---- 所属板块 / 所属概念（概念板块成分反向索引，v0.19） ----
  let bmRevCache = null;
  function bmReverseIndex() {
    if (bmRevCache) return bmRevCache;
    const idx = {};
    const d = bmData();
    const boardsArr = ((market.sectors || {}).boards || []);
    const spSet = {};
    const order = {};
    boardsArr.forEach((b, i) => {
      if (b && b.n) {
        order[b.n] = i;
        if (b.sp) spSet[b.n] = true;
      }
    });
    if (d && d.boards) {
      Object.keys(d.boards).forEach((name) => {
        const arr = (d.boards[name] && d.boards[name].m) || [];
        const sp = !!spSet[name];
        arr.forEach((code) => {
          const e = idx[code] || (idx[code] = { boards: [], concepts: [] });
          (sp ? e.boards : e.concepts).push(name);
        });
      });
    }
    const ord = (n) => (order[n] == null ? 1e9 : order[n]);
    Object.keys(idx).forEach((code) => {
      idx[code].boards.sort((a, b) => ord(a) - ord(b));
      idx[code].concepts.sort((a, b) => ord(a) - ord(b));
    });
    bmRevCache = idx;
    return idx;
  }
  function stockMembership(code) {
    const idx = bmReverseIndex();
    return idx[String(code)] || { boards: [], concepts: [] };
  }

  function openStockDetail(code, nameHint) {
    code = String(code == null ? "" : code).trim();
    if (!code) return;
    const SD = sdModule();
    let info = SD ? SD.resolveInfo(DATA, code, nameHint) : {
      code, name: nameHint || code, found: false, source: "", pool: "", board: "", etfCategory: null,
      close: null, pct: null, amount: null, turnover: null, score: null, rank: null,
      nFactors: null, flags: "", note: "",
    };
    // 板块成分里的非打分池个股（科创板/北交所/ST 等）：数据包无基础信息时，用板块成分附带的腾讯快照兜底
    if (!info.found) {
      const bmD = bmData();
      const ex = bmD && bmD.extra ? bmD.extra[String(code)] : null;
      if (Array.isArray(ex) && (ex[0] || ex[1] != null)) {
        info = Object.assign({}, info, {
          found: true,
          name: info.name || ex[0] || code,
          source: "board_members",
          note: "板块成分股（腾讯 qt 快照；非打分池无推荐分）",
          close: ex[1] == null ? null : Number(ex[1]),
          pct: ex[2] == null ? null : Number(ex[2]),
          amount: ex[3] == null ? null : Number(ex[3]),
          turnover: ex[4] == null ? null : Number(ex[4]),
          board: info.board || ex[5] || "",
        });
      }
    }
    sdState.seq += 1;
    const seq = sdState.seq;
    sdAbortKline();
    sdState.code = code;

    const boardLabel = ({ main: "主板", chinext: "创业板", etf: "ETF", star: "科创板", bj: "北交所" }[info.board] || info.board || "");
    const poolLabel = info.pool ? (POOL_LABEL[info.pool] || info.pool) : boardLabel;
    const typeSuffix = info.pool === "etf" && info.etfCategory ? (" / " + (STOCK_DETAIL_ETF[info.etfCategory] || info.etfCategory)) : "";
    $("modal-title").textContent = info.name ? `${info.name}（${code}）` : code;
    const subParts = [];
    if (poolLabel) subParts.push(poolLabel + typeSuffix);
    if (info.source === "scores" && info.rank != null) subParts.push(`同池排名 ${info.rank} / ${stocksInPool(info.pool).length}`);
    subParts.push(`数据日 ${scoresData.date || meta.trade_date || "—"}`);
    $("modal-sub").textContent = subParts.join(" · ");

    const totalFactors = (factorsData.implemented || []).length;
    let body = "";
    if (!info.found) {
      body += `<div class="notice" style="margin:0 0 12px">页面数据包中未找到 <b>${esc(code)}</b> 的基础信息（可能为未入池、停牌、非 A 股/ETF 代码或数据尚未覆盖）。下方仍会尝试按代码获取 K 线。</div>`;
    } else if (info.source !== "scores") {
      body += `<div class="notice" style="margin:0 0 12px">该股不在当日选股打分池（来源：${esc(info.note || "页面其他数据")}）；以下为可获取的基本信息，K 线按代码获取。</div>`;
    } else if (info.eligible === 0) {
      body += `<div class="notice" style="margin:0 0 12px">该股当日被标记为风险/不可执行（见风险标记）；仍有综合分与 K 线供研究参考。</div>`;
    }

    if (info.found) {
      const stats = [
        { k: "最新价", v: fmt(info.close, 2) },
        { k: "涨跌幅", v: fmtSignedPct(info.pct), cls: pctClass(info.pct) },
        { k: "成交额", v: info.amount == null ? "—" : fmt(info.amount, 2) + " 亿" },
        { k: "换手率", v: info.turnover == null ? "—" : fmt(info.turnover, 2) + "%" },
        { k: "综合分", v: info.score == null ? "—" : fmt(info.score, 2), cls: info.score == null ? "" : "accent" },
        { k: "同池排名", v: info.rank == null ? "—" : ("第 " + Math.round(info.rank)) },
      ];
      const statsHtml = `<div class="detail-stats">${stats.map((x) =>
        `<div class="detail-stat"><div class="k">${esc(x.k)}</div><div class="v ${x.cls || ""}">${esc(x.v)}</div></div>`).join("")}</div>`;
      const metaBits = [];
      if (info.pool) metaBits.push(sigPoolTag(info.pool));
      if (info.source === "scores") {
        metaBits.push(`<span>因子覆盖 <b>${info.nFactors == null ? "—" : `${info.nFactors}/${totalFactors}`}</b></span>`);
        metaBits.push(`<span class="small muted">风险标记：</span>${flagHtml(info.flags)}`);
      }
      if (info.note) metaBits.push(`<span class="muted small">${esc(info.note)}</span>`);
      body += statsHtml + (metaBits.length ? `<div class="sd-meta-line">${metaBits.join("")}</div>` : "");
    }

    // v0.19：所属板块（上市板块 + 风格/指数类板块）与所属概念（多个，点击可跳转板块页展开）
    const mem = stockMembership(code);
    const boardCn = ({ main: "主板", chinext: "创业板", star: "科创板", bj: "北交所", etf: "ETF" }[info.board] || info.board || "—")
      + (info.pool === "etf" && info.etfCategory ? ("（" + (STOCK_DETAIL_ETF[info.etfCategory] || info.etfCategory) + "）") : "");
    const boardTagBtn = (b) => `<button type="button" class="tag board-link-tag" data-sd-board-jump="${esc(b)}" title="点击到「02 大盘广度 & 板块」查看 ${esc(b)}">${esc(b)}</button>`;
    const spTags = mem.boards.map(boardTagBtn).join("");
    const conTags = mem.concepts.map(boardTagBtn).join("");
    const favOn = favHas(code);
    body += `<div class="sd-members">
        <div class="sd-mem-row"><span class="sd-mem-k">上市板块</span><span class="sd-mem-v">
          <span class="tag ${info.pool === "etf" ? "etf" : info.board === "chinext" ? "chinext" : "main"}">${esc(boardCn || "—")}</span>
          <button class="btn ghost sd-fav-btn${favOn ? " fav-on" : ""}" type="button" data-fav-toggle="${esc(code)}" data-fav-name="${esc(info.name || "")}">${favOn ? "★ 已加自选（点击移出）" : "☆ 加入自选"}</button>
        </span></div>
        <div class="sd-mem-row"><span class="sd-mem-k">所属板块（风格/指数类）</span><span class="sd-mem-v">${spTags || '<span class="muted small">暂无风格/指数类板块匹配</span>'}</span></div>
        <div class="sd-mem-row"><span class="sd-mem-k">所属概念（${mem.concepts.length} 个）</span><span class="sd-mem-v">${conTags || '<span class="muted small">暂无概念板块匹配（成分来自概念板块映射，未覆盖个股不显示）</span>'}</span></div>
      </div>`;

    const sg = sdSignalStock(code);
    if (sg) {
      body += `<div class="sd-signal-line">
        <span class="sd-signal-label">买卖点信号（规则信号，非投资建议）</span>
        ${sigLabTag(sg.lab)}
        <span class="small">买入分 <b class="sig-buy-text">${fmt(sg.bs, 1)}</b></span>
        <span class="small">卖出分 <b class="sig-sell-text">${fmt(sg.ss, 1)}</b></span>
        <span class="small">净分 <b>${fmtSignedNum(sg.net, 1)}</b></span>
        <button class="btn ghost sd-tab3-btn" type="button" data-sd-open-tab3="${esc(code)}">在「03 个股K线」查看买卖点详情 →</button>
      </div>`;
    } else if (info.found) {
      body += `<div class="sd-signal-line muted small">该股不在观察池（K 线买卖点扫描范围），暂无买卖点信号；以下展示 K 线与基础信息。</div>`;
    }

    body += `<div class="sd-section-head">
        <div class="modal-section-title">K 线图（日线）</div>
        <div class="muted small" id="sd-kline-meta">—</div>
      </div>
      <div class="sd-kline-box" id="sd-kline-box">${sdKlineStateHtml("loading", "K线加载中…", "正在准备 K 线数据")}</div>
      <div class="sig-legend sd-kline-legend" id="sd-kline-legend">${sdLegendHtml(false)}</div>`;

    const det = (scoresData.details || {})[code] || null;
    if (det) {
      const keys = (factorsData.implemented || []).map((f) => f.key).filter((k) => det[k]);
      keys.sort((a, b) => {
        const fa = factorMeta[a] || {}, fb = factorMeta[b] || {};
        return (fb.weight_norm || 0) - (fa.weight_norm || 0);
      });
      const rows = keys.map((k) => {
        const f = factorMeta[k] || { key: k, label: k, formula: "", source: "", provisional: false, weight_norm: 0 };
        const item = det[k] || {};
        const wNorm = Number(f.weight_norm) || 0;
        const contrib = item.score == null ? null : item.score * wNorm;
        return `<tr>
          <td><span class="fname">${esc(f.label || k)}</span><span class="fkey">${esc(k)}</span>
            <div class="fnote">${esc(f.formula || "")}${f.provisional ? "（暂定口径）" : ""}</div></td>
          <td class="num">${fmtRaw(k, item.raw)}</td>
          <td class="num">${item.score == null ? "—" : fmt(item.score, 1)}</td>
          <td class="num">${(wNorm * 100).toFixed(1)}%</td>
          <td class="num">${contrib == null ? "—" : fmt(contrib, 2)}</td>
        </tr>`;
      }).join("");
      body += `<div class="modal-section-title">因子明细（原始值 → 截面百分位标准分 → 加权贡献）</div>
        <div class="table-wrap"><table class="detail-table">
          <thead><tr><th>因子 / 口径</th><th class="num">原始值</th><th class="num">标准分</th><th class="num">权重</th><th class="num">贡献分</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>`;
    } else if (info.found && info.score != null) {
      body += `<div class="notice" style="margin-top:12px">因子明细仅随静态包导出各池头部可执行标的（主板前 ${scoresData.top.main} / 创业板前 ${scoresData.top.chinext} / ETF 前 ${scoresData.top.etf}）。该标的综合分已计算，但未导出逐因子明细。</div>`;
    }

    body += `<div class="modal-tip">基本信息来自页面数据包（数据日 ${esc(scoresData.date || meta.trade_date || "—")}）；观察池个股的 K 线来自离线数据包（含 B/S 标记），其余个股按代码从腾讯行情拉取前复权日线。综合分、信号与 K 线均为规则统计，仅作研究参考，不构成投资建议。点击其他个股会同步刷新本弹窗内容。</div>`;
    $("modal-body").innerHTML = body;
    $("modal-backdrop").classList.remove("hidden");
    document.body.style.overflow = "hidden";
    const scroller = $("modal-body");
    if (scroller) scroller.scrollTop = 0;

    if (sdFillLocalKline(code)) return;
    sdLoadRemoteKline(code, seq);
  }

  function openDetail(code, nameHint) { openStockDetail(code, nameHint); }

  $("modal-body").addEventListener("click", (e) => {
    const bj = e.target.closest("[data-sd-board-jump]");
    if (bj) {
      const bname = bj.getAttribute("data-sd-board-jump");
      closeModal();
      activateTab("tab-2", true);
      sectorJumpToBoard(bname);
      return;
    }
    const tab3 = e.target.closest("[data-sd-open-tab3]");
    if (tab3) {
      const code = tab3.getAttribute("data-sd-open-tab3");
      closeModal();
      openStockKline(code);
      return;
    }
    const retry = e.target.closest("[data-stock-kline-retry]");
    if (retry) {
      const code = retry.getAttribute("data-stock-kline-retry") || sdState.code;
      if (code && code === sdState.code) sdLoadRemoteKline(code, sdState.seq);
    }
  });

  function closeModal() {
    const wasOpen = !$("modal-backdrop").classList.contains("hidden");
    $("modal-backdrop").classList.add("hidden");
    document.body.style.overflow = "";
    if (wasOpen) {
      sdState.seq += 1;
      sdState.code = null;
      sdAbortKline();
    }
  }
  $("modal-close").addEventListener("click", closeModal);
  $("modal-backdrop").addEventListener("click", (e) => { if (e.target === $("modal-backdrop")) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

  // 全站个股点击委托：任何带 data-stock-detail 的列表行/卡片/标签都打开统一详情弹窗。
  document.addEventListener("click", (e) => {
    const el = e.target && e.target.closest ? e.target.closest("[data-stock-detail]") : null;
    if (!el) return;
    if (e.target.closest("button, a, input, select, textarea, label")) return;
    if (window.getSelection && String(window.getSelection()).trim()) return;
    openStockDetail(el.getAttribute("data-stock-detail"), el.getAttribute("data-stock-name") || "");
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    if ($("modal-backdrop") && !$("modal-backdrop").classList.contains("hidden")) return;
    const el = e.target && e.target.closest ? e.target.closest("[data-stock-detail]") : null;
    if (!el || String(el.tagName || "").toUpperCase() === "TR") return;
    if (e.target.closest("button, a, input, select, textarea")) return;
    e.preventDefault();
    openStockDetail(el.getAttribute("data-stock-detail"), el.getAttribute("data-stock-name") || "");
  });

  // ---- Tab 01 事件绑定 ----
  $("pool-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn");
    if (!btn) return;
    state.pool = btn.dataset.pool;
    document.querySelectorAll("#pool-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    state.limit = 80;
    renderTopPicks();
    renderScoreTable();
  });
  $("only-eligible").addEventListener("change", (e) => { state.onlyEligible = e.target.checked; state.limit = 80; renderScoreTable(); });
  $("search-input").addEventListener("input", (e) => { state.search = e.target.value; state.limit = 80; renderScoreTable(); });
  $("sort-select").addEventListener("change", (e) => { state.sort = e.target.value; state.limit = 80; renderScoreTable(); });
  $("load-more").addEventListener("click", () => { state.limit += 80; renderScoreTable(); });
  $("scores-tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-code]");
    if (tr) openDetail(tr.dataset.code);
  });
  $("top-picks").addEventListener("click", (e) => {
    const card = e.target.closest(".pick-card[data-code]");
    if (card) openDetail(card.dataset.code);
  });
  $("top-picks").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const card = e.target.closest(".pick-card[data-code]");
    if (card) { e.preventDefault(); openDetail(card.dataset.code); }
  });

  // ---- Tab01 分栏：今日 / 昨日Top30 / 自选 ----
  function renderYestTable() {
    const yt = scoresData.yesterday_top || {};
    const tb = $("yest-tbody");
    const note = $("yest-note");
    const chips = $("yest-chips");
    if (!tb) return;
    if (!yt.available) {
      note.textContent = (yt.reason || "昨日 Top30 数据尚未生成") + "。请重新运行 build-web（或等待下一次刷新流水线）后查看。";
      chips.innerHTML = "";
      tb.innerHTML = `<tr><td colspan="8"><div class="notice" style="margin:0">${esc(yt.reason || "昨日 Top30 暂不可用")}</div></td></tr>`;
      return;
    }
    note.textContent = yt.note || "";
    chips.innerHTML = [
      `<span class="chip accent">昨日 <b>${esc(yt.prev_date || "—")}</b></span>`,
      `<span class="chip accent">今日 <b>${esc(yt.latest_date || "—")}</b></span>`,
      `<span class="chip">口径 <b>主板池 · 现行权重回溯</b></span>`,
    ].join("");
    const rows = (yt.rows || []).slice().sort((a, b) => (a.rk || 0) - (b.rk || 0));
    if (!rows.length) {
      tb.innerHTML = `<tr><td colspan="8"><div class="notice" style="margin:0">昨日 Top30 列表为空</div></td></tr>`;
      return;
    }
    tb.innerHTML = rows.map((r) => {
      const rankCls = r.rk <= 10 ? "rank-cell top" : "rank-cell";
      return `<tr data-code="${esc(r.c)}" data-stock-detail="${esc(r.c)}" data-stock-name="${esc(r.n)}" title="点击查看 ${esc(r.n)} 详情与 K 线">
        <td class="${rankCls}">${esc(r.rk)}</td>
        <td class="stock-cell"><span class="nm">${esc(r.n)}</span><span class="cd">${esc(r.c)}</span></td>
        <td class="num">${fmt(r.sc, 2)}</td>
        <td class="num hide-sm ${pctClass(r.pc_y)}">${fmtSignedPct(r.pc_y)}</td>
        <td class="num ${pctClass(r.pc_t)}"><b>${fmtSignedPct(r.pc_t)}</b></td>
        <td class="num hide-sm">${r.today_sc == null ? "—" : fmt(r.today_sc, 2)}</td>
        <td class="num hide-sm">${r.today_rk == null ? "—" : "第 " + esc(r.today_rk) + " 名"}</td>
        <td>${favBtnHtml(r.c, r.n)}</td>
      </tr>`;
    }).join("");
  }

  function renderFavTable() {
    favLoad();
    const tb = $("fav-tbody");
    if (!tb) return;
    const list = favStore.list || [];
    if (!list.length) {
      tb.innerHTML = `<tr><td colspan="8"><div class="notice" style="margin:0">暂无自选。在「今日选股打分」或「昨日Top30」列表中点击任意行的 ☆，或在个股详情弹窗点击「加入自选」，也可在上方输入 6 位代码添加。</div></td></tr>`;
      return;
    }
    const BOARD_CN = { main: "主板", chinext: "创业板", etf: "ETF", star: "科创板", bj: "北交所" };
    tb.innerHTML = list.map((it) => {
      const d = favResolve(it.c);
      const nm = d.n || it.n || it.c;
      const poolTag = d.pool
        ? `<span class="tag ${d.pool === "etf" ? "etf" : d.pool === "chinext" ? "chinext" : "main"}">${esc(POOL_LABEL[d.pool] || d.pool)}</span>`
        : (d.board ? `<span class="tag">${esc(BOARD_CN[d.board] || d.board)}</span>` : `<span class="tag">${d.src === "signals" ? "观察池" : "—"}</span>`);
      return `<tr data-code="${esc(it.c)}" data-stock-detail="${esc(it.c)}" data-stock-name="${esc(nm)}" title="点击查看 ${esc(nm)} 详情与 K 线">
        <td class="stock-cell"><span class="nm">${esc(nm)}</span><span class="cd">${esc(it.c)}</span></td>
        <td class="hide-sm">${poolTag}</td>
        <td class="num hide-sm">${fmt(d.cl, 2)}</td>
        <td class="num ${pctClass(d.pc)}">${fmtSignedPct(d.pc)}</td>
        <td class="num hide-sm">${d.am == null ? "—" : fmt(d.am, 2) + " 亿"}</td>
        <td class="num hide-sm">${d.sc == null ? "—" : fmt(d.sc, 1)}</td>
        <td class="num hide-sm">${d.rk == null ? "—" : "第 " + esc(d.rk) + " 名"}</td>
        <td><button class="btn ghost fav-remove-btn" type="button" data-fav-toggle="${esc(it.c)}" data-fav-name="${esc(nm)}">移出自选</button></td>
      </tr>`;
    }).join("");
  }

  function t1ApplyMode() {
    document.querySelectorAll("#t1-mode-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.t1Mode === t1State.mode));
    const vToday = $("t1-view-today");
    const vYest = $("t1-view-yest");
    const vFav = $("t1-view-fav");
    if (vToday) vToday.classList.toggle("hidden", t1State.mode !== "today");
    if (vYest) vYest.classList.toggle("hidden", t1State.mode !== "yest");
    if (vFav) vFav.classList.toggle("hidden", t1State.mode !== "fav");
    if (t1State.mode === "yest") renderYestTable();
    if (t1State.mode === "fav") renderFavTable();
    syncFavUI();
  }
  $("t1-mode-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-t1-mode]");
    if (!btn) return;
    t1State.mode = btn.dataset.t1Mode;
    t1ApplyMode();
  });
  $("fav-add-btn").addEventListener("click", () => {
    const inp = $("fav-add-input");
    const code = String(inp ? inp.value : "").trim();
    if (!/^\d{6}$/.test(code)) {
      const note = $("fav-chips");
      if (note) note.innerHTML = '<span class="chip" style="color:var(--danger)">请输入 6 位代码，如 600519</span>';
      return;
    }
    if (!favHas(code)) favToggle(code, favResolve(code).n || code);
    if (inp) inp.value = "";
    if (t1State.mode !== "fav") { t1State.mode = "fav"; t1ApplyMode(); }
    else renderFavTable();
  });
  $("fav-add-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); $("fav-add-btn").click(); }
  });

  // ================= Tab 02 大盘广度 & 板块 =================
  function breadthBar(b) {
    const total = Math.max(1, b.total || 1);
    const up = ((b.up || 0) / total * 100).toFixed(1);
    const flat = ((b.flat || 0) / total * 100).toFixed(1);
    const down = ((b.down || 0) / total * 100).toFixed(1);
    return `<div class="breadth-bar">
      <span class="up-part" style="width:${up}%"></span>
      <span class="flat-part" style="width:${flat}%"></span>
      <span class="down-part" style="width:${down}%"></span>
    </div>`;
  }

  function renderMarket() {
    if (!market.available) {
      $("market-summary").innerHTML = `<div class="notice">暂无行情复盘数据：请先运行数据刷新。</div>`;
      return;
    }
    const b = market.breadth || {};
    $("market-subtitle").textContent =
      `数据日 ${market.date || "—"} · 口径：主板+创业板、剔除 ST/退市整理与科创/北交所；涨跌停与连板为阈值估算，非交易所官方数据。`;
    const sec = market.sectors || {};
    $("market-head-chips").innerHTML = [
      `<span class="chip accent">交易日 <b>${esc(market.date || "—")}</b></span>`,
      `<span class="chip">最高连板 <b>${esc(market.max_streak || 0)}</b> 板（估）</span>`,
      sec.available
        ? `<span class="chip">概念板块 <b>${esc(sec.board_count || 0)}</b> 个</span>`
        : `<span class="chip">概念板块 <b>暂不可用</b></span>`,
    ].join("");

    const cards = [
      { label: "上涨家数", value: b.up == null ? "—" : b.up, cls: "up", note: b.up_ratio == null ? "" : `上涨占比 ${(b.up_ratio * 100).toFixed(1)}%` },
      { label: "下跌家数", value: b.down == null ? "—" : b.down, cls: "down", note: `样本 ${b.total || 0} 只` },
      { label: "涨停 / 跌停（估）", value: `${market.limit_up_count || 0} / ${market.limit_down_count || 0}`, cls: "", note: "阈值：主板9.8% 创业板19.8%（ST另算）" },
      { label: "中位涨跌幅", value: fmtSignedPct(b.median_pct), cls: pctClass(b.median_pct), note: "全样本中位数" },
      { label: "股票池成交额", value: `${market.amount_total_yi == null ? "—" : market.amount_total_yi} 亿`, cls: "", note: "口径：入池主板+创业板" },
      { label: "最高连板（估）", value: `${market.max_streak || 0} 板`, cls: "accent", note: "按复权收盘连涨估算" },
    ];
    $("market-summary").innerHTML = cards.map((c) => `
      <div class="sum-card"><div class="sum-label">${esc(c.label)}</div>
        <div class="sum-value ${c.cls}">${esc(c.value)}</div>
        <div class="sum-note">${esc(c.note)}</div></div>`).join("");

    const bd = market.by_board || {};
    $("breadth-by-board").innerHTML = ["main", "chinext"].map((key) => {
      const x = bd[key] || {};
      return `<div style="margin-bottom:10px">
        <div class="breadth-row">
          <span class="tag ${key === "main" ? "main" : "chinext"}">${key === "main" ? "主板" : "创业板（参考）"}</span>
          <span class="br-item"><span class="muted">涨</span><b class="up">${x.up == null ? "—" : x.up}</b></span>
          <span class="br-item"><span class="muted">平</span><b>${x.flat == null ? "—" : x.flat}</b></span>
          <span class="br-item"><span class="muted">跌</span><b class="down">${x.down == null ? "—" : x.down}</b></span>
          <span class="br-item muted">中位 ${fmtSignedPct(x.median_pct)}</span>
        </div>${breadthBar(x)}</div>`;
    }).join("");

    $("sentiment-read").innerHTML = `<div class="kv-list">
      <div class="kv-item"><div class="k">上涨占比</div><div class="v ${(b.up_ratio || 0) >= 0.5 ? "up" : "down"}">${b.up_ratio == null ? "—" : (b.up_ratio * 100).toFixed(1) + "%"}</div></div>
      <div class="kv-item"><div class="k">涨停 / 跌停</div><div class="v">${market.limit_up_count || 0} / ${market.limit_down_count || 0}</div></div>
      <div class="kv-item"><div class="k">最高连板</div><div class="v accent">${market.max_streak || 0}</div></div>
      <div class="kv-item"><div class="k">样本数</div><div class="v">${b.total || 0}</div></div>
    </div>
    <p class="small muted" style="margin:10px 0 0">情绪读数为机械统计口径，不含主观判断；不构成交易建议。</p>`;

    const notes = market.method_notes || [];
    $("market-notes").innerHTML = notes.length ? `<p><b>口径说明</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";

    renderSectors();
  }

  // ================= 概念板块：三榜 + 全量表 =================
  // v0.14：点击板块行展开该板块全部成分股（懒加载 board_members.js；30 只一页可展开更多；
  // 每个排序维度提供正序/倒序两个独立选项；点击成分股打开统一个股详情弹窗）。
  const sectorState = {
    sort: "rotation",
    includeSpecial: false,
    search: "",
    limit: 50,
    expanded: null,                       // 当前展开成分股的板块名（null=全部收起）
    memberSort: { key: "score", dir: "desc" }, // 成分股排序：key + dir（高→低/低→高 为两个独立选项）
    memberLimit: 30,                      // 当前展开板块已显示条数（起始 30，可展开更多）
  };
  const bmStore = { state: "idle", error: "", retry: false, data: null };
  let bmIndexCache = null;

  function bmData() {
    if (bmStore.data) return bmStore.data;
    const g = window.QUANT_BOARD_MEMBERS;
    if (g && typeof g === "object" && g.boards) {
      bmStore.data = g;
      bmStore.state = "ready";
      return g;
    }
    return null;
  }

  function bmEnsureLoaded() {
    if (bmData()) return;
    if (bmStore.state === "loading") return;
    bmStore.state = "loading";
    bmStore.error = "";
    const s = document.createElement("script");
    s.src = "data/board_members.js" + (bmStore.retry ? ("?t=" + Date.now()) : "");
    s.async = true;
    s.onload = () => {
      if (bmData()) {
        bmStore.state = "ready";
      } else {
        bmStore.state = "error";
        bmStore.error = "成分数据文件已加载，但内容为空或格式不正确";
      }
      if (sectorState.expanded) renderSectorTable();
    };
    s.onerror = () => {
      bmStore.state = "error";
      bmStore.error = "成分数据文件 data/board_members.js 加载失败（尚未生成或网络不可用）";
      if (sectorState.expanded) renderSectorTable();
    };
    document.head.appendChild(s);
  }

  function bmIndex() {
    if (!bmIndexCache) {
      const BM = window.BoardMembers;
      const data = bmData() || {};
      bmIndexCache = BM ? BM.buildStockIndex(scoresData.stocks || [], data.extra || {}) : {};
    }
    return bmIndexCache;
  }

  function sectorExpandRow(board) {
    const BM = window.BoardMembers;
    const name = board.n;
    if (!BM) return "";
    const data = bmData();
    let inner = "";
    if (!data) {
      if (bmStore.state === "error") {
        inner = `<div class="bm-state bm-error"><b>成分数据加载失败：</b>${esc(bmStore.error)}
          <button class="btn ghost bm-mini-btn" type="button" data-bm-retry="1">重试</button></div>`;
      } else {
        if (bmStore.state !== "loading") bmEnsureLoaded();
        inner = `<div class="bm-state bm-loading"><span class="sd-spinner"></span>正在加载板块成分数据…</div>`;
      }
    } else {
      const b = (data.boards || {})[name];
      if (!b) {
        inner = `<div class="bm-state bm-empty"><b>暂无成分数据</b>：板块「${esc(name)}」暂未匹配到腾讯同名/近义概念（或尚未抓取到）。
          <div class="muted small" style="margin-top:4px">成分按腾讯概念（同名/近义映射）匹配；未匹配到腾讯概念的同花顺概念不展示个股列表。刷新时按轮动排名分批补齐缺失/过期板块。</div></div>`;
      } else {
        const rowsAll = BM.buildMembers(b.m || [], bmIndex());
        const sortKey = sectorState.memberSort.key;
        const sortDir = sectorState.memberSort.dir;
        const sorted = BM.sortMembers(rowsAll, sortKey, sortDir);
        const total = sorted.length;
        const limit = Math.max(BM.PAGE_SIZE, Number(sectorState.memberLimit) || BM.PAGE_SIZE);
        const shown = BM.pageSlice(sorted, limit);
        const remain = total - shown.length;
        const more = BM.hasMore(limit, total);
        const emLabel = b.e && b.e !== name ? `近义概念「${esc(b.e)}」` : `同名概念「${esc(b.e || name)}」`;
        const sortBtns = BM.SORT_OPTIONS.map((o) => {
          const on = o.key === sortKey && o.dir === sortDir;
          const tip = `${o.short}${o.dir === "desc" ? "从高到低（倒序）" : "从低到高（正序）"}`
            + (o.key === "score" ? "；推荐分 = 多因子综合分（0~100），非打分池个股无推荐分，排在最后" : "；缺失该字段的个股始终排在最后");
          return `<button type="button" class="bm-sort-btn${on ? " active" : ""}" data-bm-sort="${esc(o.key)}" data-bm-dir="${esc(o.dir)}" aria-pressed="${on ? "true" : "false"}" title="${esc(tip)}">${esc(o.short)}<span class="bm-arrow">${o.arrow}</span><span class="bm-dir-text">${o.dir === "desc" ? "高→低" : "低→高"}</span></button>`;
        }).join("");
        const body = shown.map((r) => {
          const scHtml = r.sc == null ? '<span class="muted">—</span>' : `<b class="accent">${fmt(r.sc, 2)}</b>`;
          const poolTag = r.pooled ? "" : '<span class="bm-tag" title="不在主板/创业板选股打分池（如科创板、北交所、ST 等），无推荐分">非打分池</span>';
          return `<tr class="bm-stock" data-stock-detail="${esc(r.c)}" data-stock-name="${esc(r.n)}" tabindex="0" title="点击查看 ${esc(r.n)}（${esc(r.c)}）详情与 K 线">
            <td class="bm-name"><span class="bm-caret-dot">›</span><span class="bm-stock-name">${esc(r.n)}</span>${poolTag}<span class="bm-code">${esc(r.c)}</span></td>
            <td class="num">${fmt(r.cl, 2)}</td>
            <td class="num ${pctClass(r.pc)}">${fmtSignedPct(r.pc)}</td>
            <td class="num">${scHtml}</td>
            <td class="num hide-sm">${r.rk == null ? '<span class="muted">—</span>' : esc(r.rk)}</td>
            <td class="num hide-sm">${r.am == null ? '<span class="muted">—</span>' : fmt(r.am, 2)}</td>
            <td class="num hide-sm">${r.to == null ? '<span class="muted">—</span>' : fmt(r.to, 2) + "%"}</td>
          </tr>`;
        }).join("");
        inner = `<div class="bm-panel" data-bm-board="${esc(name)}">
          <div class="bm-head">
            <div class="bm-title">${esc(name)} · 成分股 <b>${total}</b> 只<span class="muted small">（已显示 ${shown.length}/${total}）</span>${more ? `<button type="button" class="bm-top-more" data-bm-more="1" title="再显示 ${Math.min(BM.PAGE_SIZE, remain)} 只">展开更多 +${Math.min(BM.PAGE_SIZE, remain)}</button>` : ""}</div>
            <div class="bm-src muted small">成分来源：腾讯${emLabel}（快照 ${esc(b.d || "—")}；按板块名匹配同名/近义腾讯概念，与同花顺概念口径可能略有差异）；行情 / 推荐分为 ${esc(data.date || scoresData.date || "—")} 数据</div>
          </div>
          <div class="bm-sort" role="group" aria-label="成分股排序（每个维度独立的从高到低 / 从低到高）">
            <span class="bm-sort-label">排序</span>${sortBtns}
          </div>
          <div class="bm-table-wrap"><table class="data-table bm-table">
            <thead><tr>
              <th>股票（点击看详情与 K 线）</th><th class="num">最新价</th><th class="num">涨跌幅</th>
              <th class="num" title="推荐分 = 多因子综合分（0~100），当日全池截面">推荐分</th>
              <th class="num hide-sm" title="同池排名（主板 / 创业板 / ETF 各自池内排名）">同池排名</th>
              <th class="num hide-sm">成交额(亿)</th><th class="num hide-sm">换手率</th>
            </tr></thead>
            <tbody>${body || '<tr><td colspan="7" class="muted small">暂无成分明细</td></tr>'}</tbody>
          </table></div>
          <div class="bm-foot">
            <span class="muted small">共 ${total} 只，当前显示 ${shown.length} 只 · 点击任一个股查看详情与 K 线${more ? "" : " · 已全部显示"}</span>
            <span class="bm-actions">
              ${more ? `<button type="button" class="btn ghost bm-more-btn" data-bm-more="1">展开更多（再显示 ${Math.min(BM.PAGE_SIZE, remain)} 只，剩余 ${remain} 只）</button>` : ""}
              <button type="button" class="btn ghost bm-mini-btn" data-bm-collapse="1">收起</button>
            </span>
          </div>
        </div>`;
      }
    }
    return `<tr class="sector-expand-row" data-expand-for="${esc(name)}"><td colspan="11">${inner}</td></tr>`;
  }

  function sectorJumpToBoard(name) {
    if (!name) return;
    let arr = sectorFiltered();
    if (!arr.some((b) => b.n === name)) {
      // 三榜点击的板块可能被搜索/筛选/分页隐藏：放宽筛选并定位到该行
      sectorState.search = "";
      sectorState.includeSpecial = true;
      const inp = $("sector-search"); if (inp) inp.value = "";
      const chk = $("sector-include-special"); if (chk) chk.checked = true;
      arr = sectorFiltered();
    }
    const idx = arr.findIndex((b) => b.n === name);
    if (idx < 0) return;
    if (idx + 1 > sectorState.limit) sectorState.limit = idx + 1;
    sectorState.expanded = name;
    sectorState.memberLimit = window.BoardMembers ? window.BoardMembers.PAGE_SIZE : 30;
    renderSectorTable();
    const panel = $("sector-tbody").querySelector(".sector-expand-row");
    if (panel && panel.scrollIntoView) { try { panel.scrollIntoView({ block: "nearest" }); } catch (err) {} }
  }

  const sectorSortFns = {
    rotation: (a, b) => (a.rr == null ? 1e9 : a.rr) - (b.rr == null ? 1e9 : b.rr),
    gainers: (a, b) => nv(b.p1) - nv(a.p1),
    fund1: (a, b) => nv(b.nf1) - nv(a.nf1),
    fund5: (a, b) => nv(b.nf5) - nv(a.nf5),
    ret5: (a, b) => nv(b.r5) - nv(a.r5),
    delta: (a, b) => nv(b.dlt) - nv(a.dlt),
  };

  function sectorFiltered() {
    const sec = market.sectors || {};
    let arr = Array.isArray(sec.boards) ? sec.boards.slice() : [];
    if (!sectorState.includeSpecial) arr = arr.filter((b) => !b.sp);
    const q = sectorState.search.trim().toLowerCase();
    if (q) {
      arr = arr.filter((b) =>
        String(b.n || "").toLowerCase().includes(q) ||
        String(b.ld || "").toLowerCase().includes(q) ||
        String(b.c || "").toLowerCase().includes(q));
    }
    const cmp = sectorSortFns[sectorState.sort] || sectorSortFns.rotation;
    return arr.sort(cmp);
  }

  function renderSectorLeaders(sec) {
    const fmtRows = (rows, valFn, valClassFn, subFn) => (rows || []).slice(0, 5).map((r, i) => `
      <div class="sl-row sl-click" data-board-jump="${esc(r.n)}" role="button" tabindex="0" title="点击在下方板块表展开「${esc(r.n)}」的成分股">
        <span class="sl-rank ${i < 3 ? "top3" : ""}">${i + 1}</span>
        <span class="sl-name" title="${esc(r.n)}">${esc(r.n)}</span>
        <span class="sl-val ${valClassFn ? valClassFn(r) : ""}">${esc(valFn(r))}</span>
      </div>
      <div class="sl-sub">${esc(subFn(r))}</div>`).join("");

    const cards = [
      {
        title: "今日涨幅榜", hint: "按今日涨跌幅 · 剔除风格/情绪类",
        html: fmtRows(
          sec.top_gainers,
          (r) => fmtSignedPct(r.p1),
          (r) => pctClass(r.p1),
          (r) => `今日净额 ${fmtFlow(r.nf1)} · 5日 ${fmtSignedPct(r.r5)}`
        ),
      },
      {
        title: "今日资金净流入榜", hint: "净额单位：亿元",
        html: fmtRows(
          sec.top_fund_flow,
          (r) => fmtFlow(r.nf1),
          (r) => pctClass(r.nf1),
          (r) => `今日 ${fmtSignedPct(r.p1)} · 5日 ${fmtSignedPct(r.r5)} · ${r.ld || "—"}`
        ),
      },
      {
        title: "轮动强度榜", hint: "0~100 · 综合5/10/20日与加速度",
        html: fmtRows(
          sec.top_rotation,
          (r) => `#${r.rr == null ? "—" : r.rr} · ${fmt(r.rot, 1)}`,
          () => "accent",
          (r) => `5日 ${fmtSignedPct(r.r5)} · 5→20日名次 ${fmtDelta(r.dlt)} · 领涨 ${r.ld || "—"}`
        ),
      },
    ];
    const html = cards.map((c) => `
      <div class="sector-list-card">
        <div class="sector-list-title">${esc(c.title)}<span>${esc(c.hint)}</span></div>
        ${c.html || '<p class="muted small" style="margin:4px 0">暂无</p>'}
      </div>`).join("");
    $("sector-leaders").innerHTML = html;
  }

  function renderSectorTable() {
    const sec = market.sectors || {};
    const arr = sectorFiltered();
    if (sectorState.expanded && !arr.some((b) => b.n === sectorState.expanded)) {
      sectorState.expanded = null;
    }
    const shown = arr.slice(0, sectorState.limit);
    if (!shown.length) {
      $("sector-tbody").innerHTML = `<tr><td colspan="11"><div class="notice" style="margin:0">当前筛选下没有概念板块。可勾选“含风格/情绪类板块”或清空搜索。</div></td></tr>`;
    } else {
      $("sector-tbody").innerHTML = shown.map((b) => {
        const rankCls = b.rr != null && b.rr <= 10 ? "rank-cell top" : "rank-cell";
        const dltCls = b.dlt == null ? "flat" : b.dlt > 0 ? "up" : b.dlt < 0 ? "down" : "flat";
        const open = sectorState.expanded === b.n;
        const rowHtml = `<tr class="sector-row${open ? " expanded" : ""}" data-board="${esc(b.n)}" tabindex="0" role="button" aria-expanded="${open ? "true" : "false"}" title="点击${open ? "收起" : "展开"}「${esc(b.n)}」的成分股列表">
          <td class="${rankCls}">${b.rr == null ? "—" : esc(b.rr)}</td>
          <td class="sector-name"><span class="bm-caret">${open ? "▾" : "▸"}</span>${esc(b.n)}${b.c ? `<span class="cd" style="color:var(--faint);font-family:var(--mono);font-size:10.5px;margin-left:4px">${esc(b.c)}</span>` : ""}${b.sp ? '<span class="sp-tag">风格/情绪</span>' : ""}</td>
          <td class="num ${pctClass(b.p1)}">${fmtSignedPct(b.p1)}</td>
          <td class="num ${pctClass(b.r5)}">${fmtSignedPct(b.r5)}</td>
          <td class="num hide-md ${pctClass(b.r10)}">${fmtSignedPct(b.r10)}</td>
          <td class="num hide-md ${pctClass(b.r20)}">${fmtSignedPct(b.r20)}</td>
          <td class="num ${pctClass(b.nf1)}">${fmtFlow(b.nf1)}</td>
          <td class="num hide-md ${pctClass(b.nf5)}">${fmtFlow(b.nf5)}</td>
          <td>
            <div class="score-cell-wrap">
              <div class="score-bar"><span style="width:${Math.max(0, Math.min(100, Number(b.rot) || 0))}%"></span></div>
              <span class="score-num">${fmt(b.rot, 1)}</span>
            </div>
          </td>
          <td class="num hide-sm ${dltCls}">${fmtDelta(b.dlt)}</td>
          <td class="hide-md leader-cell">${b.ld ? esc(b.ld) : "—"}${b.lp == null ? "" : `<span class="lp ${pctClass(b.lp)}">${fmtSignedPct(b.lp)}</span>`}</td>
        </tr>`;
        return open ? rowHtml + sectorExpandRow(b) : rowHtml;
      }).join("");
    }
    const total = (sec.boards || []).length;
    const themeN = (sec.boards || []).filter((b) => !b.sp).length;
    $("sector-count").textContent =
      `当前显示 ${shown.length} / 符合筛选 ${arr.length} 个（主题 ${themeN} · 全部 ${total}）`;
    const btn = $("sector-load-more");
    if (arr.length > shown.length) {
      btn.classList.remove("hidden");
      btn.textContent = `加载更多（剩余 ${arr.length - shown.length} 个）`;
    } else {
      btn.classList.add("hidden");
    }
  }

  function renderSectors() {
    const sec = market.sectors || {};
    const sub = $("sector-subtitle");
    const unavail = $("sector-unavailable");
    const body = $("sector-body");
    const chips = $("sector-chips");
    if (!sec.available) {
      body.classList.add("hidden");
      unavail.classList.remove("hidden");
      chips.innerHTML = "";
      sub.textContent = "概念板块数据暂不可用（不影响选股打分与行情复盘）";
      unavail.innerHTML = `<span class="badge plan">暂无数据</span>
        <span style="margin-left:6px">${esc(sec.reason || "概念板块数据尚未生成，下个刷新周期将自动重试。")}</span>`;
      return;
    }
    unavail.classList.add("hidden");
    body.classList.remove("hidden");
    sub.textContent =
      `数据日 ${sec.date || "—"} · ${sec.source_label || "概念板块"} · 主题 ${sec.theme_count || 0} 个 / 全部 ${sec.board_count || 0} 个；轮动强度 0~100（截面分位合成）。`;
    chips.innerHTML = [
      `<span class="chip accent">轮动强度 0~100</span>`,
      `<span class="chip">净额 亿元</span>`,
      sec.ret20_available ? `<span class="chip">5 / 10 / 20日</span>` : `<span class="chip">20日缺失 · 10日代理</span>`,
    ].join("");
    renderSectorLeaders(sec);
    renderSectorTable();
    const notes = sec.notes || [];
    $("sector-notes").innerHTML = notes.length
      ? `<p><b>口径与来源</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}`
      : "";
  }

  // ================= Tab 07 涨停梯队 =================
  function renderLadder() {
    if (!market.available) {
      $("ladder-groups").innerHTML = `<div class="notice">暂无涨停复盘数据：请先运行数据刷新。</div>`;
      return;
    }
    const ladder = market.limit_up_ladder || [];
    $("ladder-subtitle").textContent = `数据日 ${market.date || "—"} · 按涨跌幅阈值估算的涨停股，按连板高度分组；非交易所官方涨停池。`;
    $("ladder-head-chips").innerHTML = [
      `<span class="chip accent">涨停（估）<b>${market.limit_up_count || 0}</b> 只</span>`,
      `<span class="chip">最高 <b>${market.max_streak || 0}</b> 板</span>`,
      `<span class="chip">跌停（估）<b>${market.limit_down_count || 0}</b> 只</span>`,
    ].join("");

    if (!ladder.length) {
      $("ladder-groups").innerHTML = `<div class="notice" style="margin:0">当日没有按阈值识别到涨停股（或数据未更新）。</div>`;
    } else {
      const groups = {};
      ladder.forEach((x) => { (groups[x.streak] = groups[x.streak] || []).push(x); });
      const streaks = Object.keys(groups).map(Number).sort((a, b) => b - a);
      $("ladder-groups").innerHTML = streaks.map((st) => {
        const arr = groups[st];
        const title = st >= 2 ? `${st} 连板` : "首板";
        return `<div class="ladder-group">
          <div class="ladder-title"><span class="streak">${esc(title)}</span><span class="muted">${arr.length} 只</span></div>
          <div class="ladder-chips">${arr.map((x) => `
            <span class="ladder-chip ladder-click" data-stock-detail="${esc(x.code)}" data-stock-name="${esc(x.name)}" role="button" tabindex="0" title="点击查看 ${esc(x.name)} ${esc(x.code)} 详情与 K 线 · 成交 ${esc(x.amount)} 亿">
              <span>${esc(x.name)}</span><span class="code">${esc(x.code)}</span>
              <span class="pc">${fmtSignedPct(x.pct_chg)}</span>
              <span class="amt">${x.amount == null ? "" : esc(fmt(x.amount, 1)) + "亿"}</span>
            </span>`).join("")}</div>
        </div>`;
      }).join("");
    }

    const downs = market.limit_down || [];
    $("limit-down-count").textContent = downs.length;
    $("limit-down-list").innerHTML = downs.length
      ? `<div class="limit-down-chips" style="margin-top:8px">${downs.map((x) => `
          <span class="ladder-chip ladder-click" data-stock-detail="${esc(x.code)}" data-stock-name="${esc(x.name)}" role="button" tabindex="0" title="点击查看 ${esc(x.name)} ${esc(x.code)} 详情与 K 线"><span>${esc(x.name)}</span><span class="code">${esc(x.code)}</span>
          <span class="pc">${fmtSignedPct(x.pct_chg)}</span></span>`).join("")}</div>`
      : `<p class="muted small" style="margin:8px 0 0">无</p>`;

    renderLadderSector();

    const notes = market.method_notes || [];
    $("ladder-notes").innerHTML = notes.length ? `<p><b>口径说明</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";
  }

  function renderLadderSector() {
    const box = $("ladder-sector-body");
    const sec = market.sectors || {};
    if (!sec.available) {
      box.innerHTML = `<div class="placeholder-inline"><span class="badge plan">暂无数据</span>
        <span style="margin-left:6px">${esc(sec.reason || "概念板块数据尚未生成，下个刷新周期会自动重试。")}</span></div>`;
      return;
    }
    const top = (sec.top_rotation || []).slice(0, 8);
    if (!top.length) {
      box.innerHTML = '<p class="muted small" style="margin:0">暂无概念板块轮动数据。</p>';
      return;
    }
    box.innerHTML = `<p class="muted small" style="margin:0 0 8px">按轮动强度取前 ${top.length} 个主题概念板块；展示板块当前领涨股（数据字段，不是历史“老龙”追踪，也不构成推荐）；完整榜单见「02 大盘广度 &amp; 板块」。</p>
      <div class="ladder-chips">${top.map((r) => `
        <span class="ladder-chip" title="${esc(r.n)} · 5日 ${fmtSignedPct(r.r5)} · 20日 ${fmtSignedPct(r.r20)} · 领涨 ${esc(r.ld || "—")}">
          <span>${esc(r.n)}</span>
          <span class="code">轮动 ${fmt(r.rot, 1)}</span>
          <span class="pc ${pctClass(r.p1)}">${fmtSignedPct(r.p1)}</span>
          ${r.ld ? `<span class="amt">领涨 ${esc(r.ld)}${r.lp == null ? "" : " " + fmtSignedPct(r.lp)}</span>` : ""}
        </span>`).join("")}</div>`;
  }

  // ================= v0.8 概念深度：轮动序列 / 归属 / 成分梯队 / 老龙 =================
  const cdState = { board: null };

  function cdSpark(points) {
    const vals = (points || []).map((p) => p.rr).filter((v) => v != null && !Number.isNaN(Number(v)));
    if (!vals.length) return '<span class="muted small">—</span>';
    const w = 118, h = 30, pad = 3;
    const mx = Math.max.apply(null, vals.concat([10]));
    const mn = Math.min.apply(null, vals.concat([1]));
    const span = Math.max(1, mx - mn);
    const xs = (i) => (vals.length > 1 ? pad + (i * (w - 2 * pad)) / (vals.length - 1) : w / 2);
    const ys = (v) => pad + ((v - mn) / span) * (h - 2 * pad);
    const pts = vals.map((v, i) => `${xs(i).toFixed(1)},${ys(v).toFixed(1)}`).join(" ");
    const last = vals[vals.length - 1];
    return `<svg class="cd-spark" viewBox="0 0 ${w} ${h}" role="img" aria-label="轮动排名轨迹">
      <line x1="0" y1="${h / 2}" x2="${w}" y2="${h / 2}" stroke="var(--line)" stroke-width="1"/>
      <polyline points="${pts}" fill="none" stroke="var(--accent)" stroke-width="1.8" stroke-linejoin="round"/>
      <circle cx="${xs(vals.length - 1).toFixed(1)}" cy="${ys(last).toFixed(1)}" r="2.4" fill="var(--accent)"/>
    </svg>`;
  }

  function cdTierTag(t) {
    const cls = t === "涨停/领涨" ? "t-lead" : t === "强势接力" ? "t-strong" : "t-follow";
    return `<span class="cd-tier ${cls}">${esc(t || "—")}</span>`;
  }

  function renderCdBoard() {
    const cd = market.concept_deep || {};
    const lad = cd.ladders || {};
    const boards = lad.boards || [];
    const b = boards.find((x) => x.b === cdState.board) || boards[0];
    if (!b) return;
    cdState.board = b.b;
    $("cd-board-info").textContent =
      `成分 ${b.n} 只 · 当日涨停(估) ${b.lu} 只 · 老龙候选 ${b.od} 只 · 平均涨幅 ${fmtSignedPct(b.avg)}`;
    $("cd-ladder-tbody").innerHTML = (b.ladder || []).map((x) => `
      <tr data-stock-detail="${esc(x.c)}" data-stock-name="${esc(x.n)}" title="点击查看 ${esc(x.n)} 详情与 K 线">
        <td>${cdTierTag(x.tier)}</td>
        <td class="sector-name">${esc(x.n)}<span class="cd" style="color:var(--faint);font-family:var(--mono);font-size:10.5px;margin-left:5px">${esc(x.c)}</span></td>
        <td class="num ${pctClass(x.p1)}">${fmtSignedPct(x.p1)}</td>
        <td class="num ${pctClass(x.r5)}">${fmtSignedPct(x.r5)}</td>
        <td class="num hide-md ${pctClass(x.r20)}">${fmtSignedPct(x.r20)}</td>
        <td class="num">${x.ld == null ? "—" : esc(x.ld)}</td>
        <td class="num hide-sm">${x.st == null ? "—" : esc(x.st)}</td>
        <td class="hide-md">${esc(x.ll || "—")}</td>
        <td>${x.old ? '<span class="cd-old-tag">老龙回踩</span>' : (x.lu ? '<span class="cd-lu-tag">涨停(估)</span>' : '<span class="muted small">—</span>')}</td>
      </tr>`).join("");
    const olds = b.old_dragons || [];
    $("cd-old-dragons").innerHTML = olds.length
      ? `<div class="cd-old-grid">${olds.map((x) => `
          <div class="cd-old-card" data-stock-detail="${esc(x.c)}" data-stock-name="${esc(x.n)}" role="button" tabindex="0" title="点击查看 ${esc(x.n)} 详情与 K 线">
            <div><span class="nm">${esc(x.n)}</span><span class="cd">${esc(x.c)}</span> <span class="cd-old-tag">老龙回踩</span></div>
            <div class="kv">
              <span>20日涨幅 <b>${fmtSignedPct(x.r20)}</b></span>
              <span>近3日 <b>${fmtSignedPct(x.r3)}</b></span>
              <span>涨停(估) <b>${esc(x.ld)}</b> 天</span>
              <span>最大连板 <b>${esc(x.st)}</b></span>
              <span>最近涨停 <b>${esc(x.ll || "—")}</b></span>
            </div>
          </div>`).join("")}</div>`
      : `<p class="muted small" style="margin:0">该板块当前没有符合规则的「老龙回踩」候选。</p>`;
  }

  function cdMembershipLookup() {
    const cd = market.concept_deep || {};
    const mem = cd.membership || { index: {}, names: {}, count: 0 };
    const box = $("cd-membership-result");
    const q = ($("cd-membership-input").value || "").trim().toLowerCase();
    if (!q) {
      box.innerHTML = `<div class="notice" style="margin:0">输入 6 位代码或股票名称后点「查询」。</div>`;
      return;
    }
    let codes = [];
    if (/^\d{6}$/.test(q)) codes = [q];
    else codes = Object.keys(mem.names || {}).filter((c) => String(mem.names[c] || "").toLowerCase().indexOf(q) >= 0);
    codes = codes.filter((c) => (mem.index || {})[c]);
    if (!codes.length) {
      box.innerHTML = `<div class="notice" style="margin:0">未命中：当前快照仅覆盖 ${mem.count || 0} 只重点概念成分股（前 2 页/板块），未命中不代表该股不属于任何概念。</div>`;
      return;
    }
    box.innerHTML = codes.slice(0, 8).map((c) => `
      <div class="cd-member-item" style="margin-bottom:6px" data-stock-detail="${esc(c)}" data-stock-name="${esc(mem.names[c] || c)}" role="button" tabindex="0" title="点击查看 ${esc(mem.names[c] || c)} 详情与 K 线"><b>${esc(mem.names[c] || c)}</b>
        <span class="cd" style="color:var(--faint);font-family:var(--mono);font-size:11px;margin-left:5px">${esc(c)}</span>
        <span class="muted small">（命中 ${mem.index[c].length} 个重点概念 · 点击查看详情与 K 线）</span></div>
      <div>${mem.index[c].map((h) => `
        <span class="cd-hit-chip" title="榜单名次 ${esc(h.rk == null ? "—" : h.rk)}">${esc(h.b)}
          <span class="cd">#${esc(h.rk == null ? "—" : h.rk)}</span>
          <span class="${pctClass(h.p1)}">${fmtSignedPct(h.p1)}</span></span>`).join("")}</div>`).join('<div style="height:8px"></div>');
  }

  function renderConceptDeep() {
    const cd = market.concept_deep || {};
    const hist = cd.rotation_history || {};
    const lad = cd.ladders || {};
    const cov = cd.coverage || {};
    const boards = lad.boards || [];

    // Tab7：板块成分梯队 + 老龙
    $("cd-deep-sub").textContent =
      `数据日 ${cd.date || "—"} · 重点概念 ${cov.grabbed_boards || 0}/${cov.focus_boards || 0} 个，成分 ${cov.member_rows || 0} 行 / ${cov.unique_codes || 0} 只，来源 ${cd.source_label || "—"}`;
    $("cd-deep-chips").innerHTML = [
      `<span class="chip accent">梯队板块 <b>${boards.length}</b></span>`,
      `<span class="chip">抓取失败 <b>${cov.failed_pages || 0}</b> 页</span>`,
      `<span class="chip">更新 <b>${esc((cov.updated_at || "—").slice(5, 16))}</b></span>`,
    ].join("");
    const alertEl = $("cd-deep-alert");
    if (alertEl) {
      const kindLabels = {
        index_unmatched: "名称未匹配", parse_empty: "解析为空", blocked: "限流/验证",
        network: "网络错误", http: "HTTP异常", provider: "抓取异常", partial: "部分页失败",
        no_data: "无成分数据", failed: "失败",
      };
      const failedMap = {};
      (cov.board_statuses || []).forEach((st) => {
        if (st && st.status && st.status !== "ok") {
          failedMap[st.board] = (kindLabels[st.status] || st.status) + (st.code ? " " + st.code : "");
        }
      });
      (cov.errors || []).forEach((e) => {
        if (e && e.board && !failedMap[e.board]) {
          failedMap[e.board] = (kindLabels[e.kind] || e.kind || "抓取失败") + (e.page ? " 第" + e.page + "页" : "");
        }
      });
      const failedBoards = Object.keys(failedMap);
      const focusN = Number(cov.focus_boards || 0);
      const gotN = Number(cov.captured_boards != null ? cov.captured_boards : cov.grabbed_boards || 0);
      const parts = [];
      if (cd.degraded_reason) parts.push(`<b>已回退快照：</b>${esc(cd.degraded_reason)}`);
      if (focusN && gotN < focusN) {
        parts.push(`<b>本次覆盖 ${gotN}/${focusN} 个重点概念</b>，失败板块：${failedBoards.length ? failedBoards.map((b) => `${esc(b)}（${esc(failedMap[b])}）`).join("、") : "详见抓取错误"}`);
      } else if (failedBoards.length) {
        parts.push(`<b>部分板块未完整抓取：</b>${failedBoards.map((b) => `${esc(b)}（${esc(failedMap[b])}）`).join("、")}`);
      }
      if (parts.length) {
        alertEl.innerHTML = parts.join("<br>");
        alertEl.classList.remove("hidden");
      } else {
        alertEl.innerHTML = "";
        alertEl.classList.add("hidden");
      }
    }
    if (!cd.available || !lad.available || !boards.length) {
      $("cd-deep-unavailable").classList.remove("hidden");
      $("cd-deep-unavailable").innerHTML =
        `<span class="badge plan">暂无数据</span> <span style="margin-left:6px">${esc(cd.reason || "重点概念成分尚未抓取，运行 python -m quantlab concept-deep 后刷新页面。")}</span>`;
      $("cd-deep-body").classList.add("hidden");
    } else {
      $("cd-deep-unavailable").classList.add("hidden");
      $("cd-deep-body").classList.remove("hidden");
      $("cd-board-select").innerHTML = boards.map((b) =>
        `<option value="${esc(b.b)}">${esc(b.b)}（涨停估 ${b.lu} / 老龙 ${b.od}）</option>`).join("");
      cdState.board = boards[0].b;
      $("cd-board-select").value = cdState.board;
      renderCdBoard();
      const notes = (lad.notes || []).concat(cd.notes || []);
      $("cd-deep-notes").innerHTML = notes.length ? `<p><b>口径说明</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";
    }

    // Tab2：概念历史轮动序列
    const hdates = hist.dates || [];
    $("cd-history-sub").textContent =
      `库内快照 ${hist.n_dates || 0} 个交易日${hdates.length ? `（${esc(hdates[0])} ~ ${esc(hdates[hdates.length - 1])}）` : ""}；按当日轮动强度前 ${(hist.series || []).length} 个概念展示。`;
    $("cd-history-chips").innerHTML = [
      `<span class="chip ${hist.available ? "accent" : ""}">快照 <b>${hist.n_dates || 0}</b> 日</span>`,
      `<span class="chip">展示 <b>${(hist.series || []).length}</b> 个概念</span>`,
    ].join("");
    const series = hist.series || [];
    $("cd-history-body").innerHTML = series.length
      ? `<div class="table-wrap"><table class="data-table sector-table cd-history-table">
          <thead><tr><th>概念板块</th><th class="num">最新轮动排名</th><th class="num">轮动强度</th>
          <th class="num">连续前10(次)</th><th class="num">名次变化</th><th class="num">区间净额</th><th>轮动排名轨迹</th></tr></thead>
          <tbody>${series.map((s) => `
            <tr><td class="sector-name">${esc(s.n)}</td>
            <td class="num">${s.rr == null ? "—" : esc(s.rr)}</td>
            <td class="num">${fmt(s.rot, 1)}</td>
            <td class="num">${esc(s.streak_top10)}</td>
            <td class="num ${s.rank_delta > 0 ? "up" : s.rank_delta < 0 ? "down" : ""}">${fmtDelta(s.rank_delta)}</td>
            <td class="num">${fmtFlow(s.flow_sum)}</td>
            <td>${cdSpark(s.points)}<span class="muted small" style="font-size:10px">${s.n_points} 个快照点</span></td></tr>`).join("")}</tbody></table></div>`
      : `<div class="notice" style="margin:0">暂无概念快照序列。</div>`;
    $("cd-history-notes").innerHTML = (hist.notes || []).length
      ? `<p><b>口径说明</b></p>${hist.notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";

    // Tab2：个股 → 概念归属
    const mem = cd.membership || { index: {}, names: {}, count: 0 };
    $("cd-membership-sub").textContent =
      `覆盖 ${mem.count || 0} 只个股 / ${boards.length} 个重点概念；仅含概念详情页成分股涨跌排行榜前 ${cov.pages_per_board || 2} 页，不是完整成分清单。`;
    $("cd-membership-notes").innerHTML = `<p><b>口径说明</b></p>
      <p>· 归属仅来自已抓取的重点概念成分快照，未命中不代表该股不属于任何概念。</p>
      <p>· 榜内名次为同花顺概念详情页「成分股涨跌排行榜」名次（按当日涨跌幅降序）。</p>
      <p>· 概念板块口径与个股归属仅作研究参考，不构成推荐或买卖建议。</p>`;
    cdMembershipLookup();
  }

  $("cd-board-select").addEventListener("change", (e) => {
    cdState.board = e.target.value;
    renderCdBoard();
  });
  $("cd-membership-btn").addEventListener("click", cdMembershipLookup);
  $("cd-membership-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") cdMembershipLookup();
  });

  // ================= 概念板块筛选交互 =================
  $("sector-sort").addEventListener("change", (e) => {
    sectorState.sort = e.target.value;
    sectorState.limit = 50;
    renderSectorTable();
  });
  $("sector-include-special").addEventListener("change", (e) => {
    sectorState.includeSpecial = e.target.checked;
    sectorState.limit = 50;
    renderSectorTable();
  });
  $("sector-search").addEventListener("input", (e) => {
    sectorState.search = e.target.value;
    sectorState.limit = 50;
    renderSectorTable();
  });
  $("sector-load-more").addEventListener("click", () => {
    sectorState.limit += 50;
    renderSectorTable();
  });

  // ---- 板块展开成分股交互（v0.14） ----
  function sectorToggleBoard(name) {
    if (!name) return;
    if (sectorState.expanded === name) {
      sectorState.expanded = null;
      renderSectorTable();
      return;
    }
    sectorState.expanded = name;
    sectorState.memberLimit = window.BoardMembers ? window.BoardMembers.PAGE_SIZE : 30;
    renderSectorTable();
    const panel = $("sector-tbody").querySelector(".sector-expand-row");
    if (panel && panel.scrollIntoView) {
      try { panel.scrollIntoView({ block: "nearest" }); } catch (err) { /* 忽略 */ }
    }
  }

  $("sector-tbody").addEventListener("click", (e) => {
    const t = e.target;
    if (!t || !t.closest) return;
    const sortBtn = t.closest("[data-bm-sort]");
    if (sortBtn) {
      sectorState.memberSort = {
        key: sortBtn.getAttribute("data-bm-sort"),
        dir: sortBtn.getAttribute("data-bm-dir"),
      };
      renderSectorTable();
      return;
    }
    if (t.closest("[data-bm-more]")) {
      const BM = window.BoardMembers;
      const data = bmData();
      const b = sectorState.expanded && data && data.boards ? data.boards[sectorState.expanded] : null;
      const total = b ? (b.m || []).length : 0;
      sectorState.memberLimit = BM ? BM.nextLimit(sectorState.memberLimit || BM.PAGE_SIZE, total) : (sectorState.memberLimit || 30) + 30;
      renderSectorTable();
      return;
    }
    if (t.closest("[data-bm-collapse]")) {
      sectorState.expanded = null;
      renderSectorTable();
      return;
    }
    if (t.closest("[data-bm-retry]")) {
      bmStore.retry = true;
      bmStore.state = "idle";
      bmStore.error = "";
      bmEnsureLoaded();
      renderSectorTable();
      return;
    }
    // 成分股行由全站 data-stock-detail 点击委托打开详情弹窗，这里不拦截
    if (t.closest("[data-stock-detail]")) return;
    if (t.closest("button, a, input, select, textarea, label")) return;
    const row = t.closest("tr.sector-row");
    if (row) {
      if (window.getSelection && String(window.getSelection()).trim()) return;
      sectorToggleBoard(row.getAttribute("data-board"));
    }
  });

  $("sector-tbody").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const t = e.target;
    if (!t || !t.closest) return;
    if (t.closest("button, a, input, select, textarea")) return;
    const stockRow = t.closest("tr.bm-stock[data-stock-detail]");
    if (stockRow) {
      e.preventDefault();
      openStockDetail(stockRow.getAttribute("data-stock-detail"), stockRow.getAttribute("data-stock-name") || "");
      return;
    }
    const row = t.closest("tr.sector-row");
    if (row) {
      e.preventDefault();
      sectorToggleBoard(row.getAttribute("data-board"));
    }
  });

  $("sector-leaders").addEventListener("click", (e) => {
    const el = e.target && e.target.closest ? e.target.closest("[data-board-jump]") : null;
    if (el) sectorJumpToBoard(el.getAttribute("data-board-jump"));
  });
  $("sector-leaders").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const el = e.target && e.target.closest ? e.target.closest("[data-board-jump]") : null;
    if (!el) return;
    e.preventDefault();
    sectorJumpToBoard(el.getAttribute("data-board-jump"));
  });

  // ================= Tab 04 滚动回测 & 因子优化 =================
  const BT_POOL_LABEL = { main: "主板", chinext: "创业板", etf: "ETF" };
  const BT_STRATEGY_LABEL = { equal: "等权（现行）", icir: "滚动 IC/IR" };
  // v0.19：展示与计算统一采用「近三年」窗口，窗口首日归一为 100% 基准
  const BT_WINDOW_YEARS = 3;
  const BT_WINDOW_LABEL = "近3年";
  const btState = { pool: "main", strategy: "equal", history: "off" };

  const fmtRatioPct = (v, digits = 2) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    return (Number(v) * 100).toFixed(digits) + "%";
  };
  const fmtSignedRatioPct = (v, digits = 2) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v) * 100;
    return (n > 0 ? "+" : "") + n.toFixed(digits) + "%";
  };
  const clsRatio = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "flat";
    const n = Number(v);
    return n > 0 ? "up" : n < 0 ? "down" : "flat";
  };
  const fmtSignedNum = (v, digits = 2) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(digits);
  };

  function btWindowStartDate(endDate, years) {
    if (!endDate) return null;
    const d = new Date(String(endDate) + "T00:00:00Z");
    if (Number.isNaN(d.getTime())) return null;
    d.setUTCFullYear(d.getUTCFullYear() - years);
    return d.toISOString().slice(0, 10);
  }

  // 规整百分比刻度：选最小步长使刻度数 ≤ 6，返回等间隔的整数百分比刻度（如 80/100/120/140/160%）
  function nicePctTicks(lo, hi) {
    const span = Math.max(Number(hi) - Number(lo), 1e-6);
    const steps = [5, 10, 20, 25, 50, 100, 200, 250, 500];
    let step = steps[steps.length - 1];
    for (const s of steps) {
      if (span / s <= 6) { step = s; break; }
    }
    const tLo = Math.floor(lo / step) * step;
    const tHi = Math.ceil(hi / step) * step;
    return { lo: tLo, hi: tHi, step };
  }

  // 由一维净值序列估算年化（5 日采样，用于调参历史图例与叠加曲线）
  function annFromVals(vals) {
    const ok = vals.filter((x) => Number.isFinite(Number(x)) && Number(x) > 0);
    if (ok.length < 4) return null;
    const first = Number(ok[0]);
    const last = Number(ok[ok.length - 1]);
    const total = last / first - 1;
    const days = (ok.length - 1) * 5;
    return Math.pow(1 + total, 245 / days) - 1;
  }

  // 按 5 日采样净值估算窗口指标（几何年化 / 年化波动 / Sharpe / 最大回撤）
  function estMetrics(pts, col) {
    const n = pts.length;
    if (n < 4) return null;
    const first = Number(pts[0][col]);
    const last = Number(pts[n - 1][col]);
    if (!(first > 0) || !(last > 0)) return null;
    const total = last / first - 1;
    const stepDays = 5;
    const days = (n - 1) * stepDays;
    const ann = Math.pow(1 + total, 245 / days) - 1;
    const rets = [];
    for (let i = 1; i < n; i += 1) {
      const a = Number(pts[i - 1][col]);
      const b = Number(pts[i][col]);
      if (a > 0 && b > 0) rets.push(b / a - 1);
    }
    let vol = null;
    let sharpe = null;
    if (rets.length >= 4) {
      const mean = rets.reduce((s, x) => s + x, 0) / rets.length;
      const sd = Math.sqrt(rets.reduce((s, x) => s + (x - mean) * (x - mean), 0) / (rets.length - 1));
      vol = sd * Math.sqrt(245 / stepDays);
      sharpe = vol > 0 ? ann / vol : null;
    }
    let peak = -Infinity;
    let mdd = 0;
    for (let i = 0; i < n; i += 1) {
      const v = Number(pts[i][col]);
      if (v > peak) peak = v;
      if (peak > 0) mdd = Math.min(mdd, v / peak - 1);
    }
    return { total, ann, vol, sharpe, mdd, days };
  }

  function btCurveSvg(item, opts = {}) {
    // pts 已归一为百分比净值（窗口首日 = 100%）；overlays.vals 同为百分比
    const pts = opts.pts || (item && item.curve) || [];
    const overlays = opts.overlays || [];
    const splitDate = ((item && item.stats) || {}).split_date;
    if (pts.length < 2) return '<text x="380" y="150" text-anchor="middle" class="bt-axis-text">暂无净值曲线</text>';
    const W = 760, H = 300;
    const padL = 56, padR = 16, padT = 14, padB = 40;
    const vals = pts.flatMap((p) => [Number(p[1]), Number(p[2])]).filter((v) => Number.isFinite(v));
    overlays.forEach((ov) => (ov.vals || []).forEach((v) => { if (Number.isFinite(Number(v))) vals.push(Number(v)); }));
    let vLo = Math.min(...vals), vHi = Math.max(...vals);
    if (!Number.isFinite(vLo) || !Number.isFinite(vHi)) return "";
    const pad = Math.max((vHi - vLo) * 0.06, 1.5);
    const ticks = nicePctTicks(vLo - pad, vHi + pad);
    const lo = ticks.lo, hi = ticks.hi;
    const n = pts.length;
    const xAt = (i) => padL + (i / (n - 1)) * (W - padL - padR);
    const yAt = (v) => padT + (hi - Number(v)) / (hi - lo) * (H - padT - padB);
    let out = "";
    // 纵轴：等间隔规整百分比刻度（整数百分比，100% 基准线加粗强调）
    for (let v = lo; v <= hi + 1e-6; v += ticks.step) {
      const y = yAt(v);
      const isBase = Math.abs(v - 100) < 1e-6;
      out += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" class="bt-grid-line${isBase ? " bt-grid-base" : ""}"/>`;
      out += `<text x="${padL - 7}" y="${(y + 3.2).toFixed(1)}" text-anchor="end" class="bt-axis-text${isBase ? " bt-axis-one" : ""}">${Math.round(v)}%</text>`;
    }
    const xIdx = [0, Math.floor((n - 1) / 3), Math.floor(2 * (n - 1) / 3), n - 1];
    xIdx.forEach((i, k) => {
      const anchor = k === 0 ? "start" : k === xIdx.length - 1 ? "end" : "middle";
      out += `<text x="${xAt(i).toFixed(1)}" y="${H - padB + 14}" text-anchor="${anchor}" class="bt-axis-text">${esc(pts[i][0])}</text>`;
    });
    // 轴标题：纵轴=窗口百分比净值（首日=100%），横轴=交易日（日期）
    out += `<text class="bt-axis-title" x="${padL - 6}" y="${padT + 2}" text-anchor="start">净值（%，窗口首日=100%）</text>`;
    out += `<text class="bt-axis-title" transform="rotate(-90 11 ${((H - padB + padT) / 2).toFixed(1)})" x="11" y="${((H - padB + padT) / 2).toFixed(1)}" text-anchor="middle">累计净值（%，100%=起点）</text>`;
    out += `<text class="bt-axis-title" x="${W - padR}" y="${H - 2}" text-anchor="end">交易日（日期）</text>`;
    if (splitDate) {
      const si = pts.findIndex((p) => p[0] >= splitDate);
      if (si > 0) {
        const sx = xAt(si);
        out += `<line x1="${sx.toFixed(1)}" y1="${padT}" x2="${sx.toFixed(1)}" y2="${H - padB}" class="bt-split-line"/>`;
        out += `<text x="${(sx + 5).toFixed(1)}" y="${padT + 11}" class="bt-split-text">样本外起点</text>`;
      }
    }
    // 叠加：最近几次调参版本的历史净值（虚线，颜色区分轮次；断点分段绘制；同为窗口首日=100%口径）
    overlays.forEach((ov) => {
      let seg = null;
      const parts = [];
      for (let i = 0; i < n; i += 1) {
        const v = Number((ov.vals || [])[i]);
        if (Number.isFinite(v)) {
          if (!seg) seg = [];
          seg.push(`${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`);
        } else if (seg) {
          if (seg.length >= 2) parts.push(seg);
          seg = null;
        }
      }
      if (seg && seg.length >= 2) parts.push(seg);
      parts.forEach((ps) => { out += `<polyline class="bt-line-hist ${ov.cls}" points="${ps.join(" ")}"/>`; });
    });
    const line = (idx, cls) => `<polyline class="${cls}" points="${pts.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p[idx]).toFixed(1)}`).join(" ")}"/>`;
    out += line(2, "bt-line-bench");
    out += line(1, "bt-line-strategy");
    const last = pts[n - 1];
    out += `<circle cx="${xAt(n - 1).toFixed(1)}" cy="${yAt(last[1]).toFixed(1)}" r="3" class="bt-dot-strategy"/>`;
    return out;
  }

  function btHighlightRow() {
    document.querySelectorAll("#bt-split-table tbody tr").forEach((tr) => {
      tr.classList.toggle("bt-row-active", tr.dataset.pool === btState.pool && tr.dataset.strategy === btState.strategy);
    });
  }

  function renderBtSelection() {
    const strat = (backtest.strategies || {})[btState.pool] || {};
    const item = strat[btState.strategy];
    if (!item) return;
    const st = item.stats || {};
    const wh = backtest.weight_history || null;
    // v0.19：图表、期限选项与全部指标统一以「近3年」窗口为准，窗口首日归一为 100% 基准
    const curveAll = item.curve || [];
    const winStart = btWindowStartDate(st.end_date, BT_WINDOW_YEARS);
    let startIdx = winStart ? curveAll.findIndex((p) => String(p[0]) >= winStart) : 0;
    if (startIdx < 0) startIdx = 0;
    const rawWin = curveAll.slice(startIdx);
    const usePts = rawWin.length >= 4 ? rawWin : curveAll; // 极端情况（样本过短）回退全期
    const usedStartIdx = rawWin.length >= 4 ? startIdx : 0;
    const s0 = Number(usePts[0][1]) || 1;
    const b0 = Number(usePts[0][2]) || 1;
    const pts = usePts.map((p) => [p[0], (Number(p[1]) / s0) * 100, (Number(p[2]) / b0) * 100]);
    const winStartDate = String(pts[0][0]);
    const winEndDate = String(pts[pts.length - 1][0]);
    const estS = estMetrics(usePts, 1);
    const estB = estMetrics(usePts, 2);
    // 样本外段（分界日之后的窗口切片；近3年窗口整体位于样本外时与窗口一致）
    const splitDate = st.split_date || null;
    const oosRaw = splitDate ? usePts.filter((p) => String(p[0]) >= splitDate) : usePts;
    const oosPts = oosRaw.length >= 4 ? oosRaw : usePts;
    const oosEst = estMetrics(oosPts, 1);
    const oosEstB = estMetrics(oosPts, 2);
    const initCap = Number(st.initial_capital) || 0;
    // 窗口交易成本：全期累计成本曲线在窗口首/末点的差值
    let winCosts = null;
    const cc = item.cost_curve || [];
    const ccEnd = usedStartIdx + usePts.length - 1;
    if (cc.length === curveAll.length && cc[ccEnd] != null) {
      winCosts = Math.max(Number(cc[ccEnd]) - Number(cc[usedStartIdx] || 0), 0);
    }
    const excessAnn = estS && estB ? estS.ann - estB.ann : null;
    const oosExcess = oosEst && oosEstB ? oosEst.ann - oosEstB.ann : null;
    // v0.21：KPI 卡与调参评估统一使用后端「近3年窗口（日频）」指标（无该字段时回退 5 日采样估算）
    const wm = (item.metrics && item.metrics.window && Object.keys(item.metrics.window).length) ? item.metrics.window : null;
    const winAnn = wm ? wm.annualized_return : (estS && estS.ann);
    const winTotal = wm ? wm.total_return : (estS && estS.total);
    const winVol = wm ? wm.annualized_vol : (estS && estS.vol);
    const winSharpe = wm ? wm.sharpe : (estS && estS.sharpe);
    const winMdd = wm ? wm.max_drawdown : (estS && estS.mdd);
    const winExcess = wm ? wm.excess_annualized_return : excessAnn;
    const winBenchAnn = wm ? wm.benchmark_annualized_return : (estB && estB.ann);
    const winBenchTotal = wm ? wm.benchmark_total_return : (estB && estB.total);
    const winDailyWin = wm ? wm.daily_win_rate : null;
    const winExcessWin = wm ? wm.excess_daily_win_rate : null;
    const winSourceNote = wm ? "后端日频净值重算（与调参评估同口径）" : "5 日采样曲线估算";
    const startWmDate = st.window_start_date || winStartDate;
    const winIncome = initCap != null && winTotal != null ? initCap * winTotal : null;
    const winFullyOos = splitDate ? winStartDate >= splitDate : false;
    // 调参历史叠加（每轮在窗口内同样以窗口首日=100% 归一；最终执行权重即当前策略主线，不重复画线；最多叠加最近 5 轮）
    const tuneView = (typeof tuningEnsure === "function") ? tuningEnsure() : null;
    const finalKey = (tuneView && tuneView.final_key) || (wh && wh.current_key) || null;
    let overlays = [];
    let overlayRounds = [];
    if (wh && wh.available && Array.isArray(wh.versions) && wh.dates) {
      const wIdx = {};
      wh.dates.forEach((d, i) => { wIdx[String(d)] = i; });
      const sortedVersions = wh.versions.slice().sort((a, b) => (Number(a.round) || 0) - (Number(b.round) || 0));
      const recent = sortedVersions.slice(-5); // 最近 5 轮
      let overlayIdx = 0;
      recent.forEach((v) => {
        if (v.key === finalKey) return;
        const raw = usePts.map((p) => {
          const i = wIdx[String(p[0])];
          return i == null ? NaN : Number((v.nav || [])[i]);
        });
        const firstFin = raw.find((x) => Number.isFinite(x) && x > 0);
        const vals = raw.map((x) => (Number.isFinite(x) && firstFin > 0 ? (x / firstFin) * 100 : NaN));
        if (btState.history === "on") {
          overlays.push({ label: `${v.label}（${v.key}）`, cls: `bt-line-h${(overlayIdx % 5) + 1}`, vals });
        }
        overlayRounds.push({ v, cls: `h${(overlayIdx % 5) + 1}`, ann: annFromVals(vals) });
        overlayIdx += 1;
      });
      const curV = recent.find((v) => v.key === finalKey) || recent[recent.length - 1];
      if (curV && curV.key === finalKey) overlayRounds.push({ v: curV, cls: "strategy", ann: winAnn });
      overlayRounds.sort((a, b) => (Number(a.v.round) || 0) - (Number(b.v.round) || 0));
    }
    // v0.21：优先按「综合评分最高（调参台账评估）」标注最优轮次；台账缺失时回退为窗口年化最高
    let bestRoundInfo = null;
    const tuneBestRow = tuneView && tuneView.best_row ? tuneView.best_row : null;
    if (tuneBestRow) {
      const hit = overlayRounds.find((r) => r.v && r.v.key === tuneBestRow.key);
      const ann = hit && hit.ann != null ? hit.ann : (tuneBestRow.metrics ? tuneBestRow.metrics.annualized_return : null);
      bestRoundInfo = {
        ann: ann, round: tuneBestRow.round, key: tuneBestRow.key, label: tuneBestRow.label,
        score: tuneBestRow.score, composite: true,
      };
    } else {
      overlayRounds.forEach((r) => {
        if (r.ann != null && (bestRoundInfo == null || r.ann > bestRoundInfo.ann)) {
          bestRoundInfo = { ann: r.ann, round: r.v.round, key: r.v.key, label: r.v.label };
        }
      });
    }
    const cards = [
      { label: `${BT_WINDOW_LABEL} · ${BT_POOL_LABEL[btState.pool]} · ${BT_STRATEGY_LABEL[btState.strategy]} 年化收益`, value: fmtSignedRatioPct(winAnn), cls: clsRatio(winAnn), note: `窗口 ${startWmDate} 起 累计 ${fmtSignedRatioPct(winTotal)} · 年化波动 ${fmtRatioPct(winVol)}`, tip: `含义：近3年窗口内的几何年化收益率（窗口首日=100%基准）。口径：窗口末值/首值复利年化（${winSourceNote}），已扣全部交易成本。解读：与基准同窗年化同看，配合回撤与 Sharpe。` },
      { label: `年化超额（相对沪深300，${BT_WINDOW_LABEL}）`, value: fmtSignedRatioPct(winExcess), cls: clsRatio(winExcess), note: `基准同窗年化 ${fmtSignedRatioPct(winBenchAnn)} · 基准同窗累计 ${fmtSignedRatioPct(winBenchTotal)}`, tip: "含义：策略年化−沪深300同窗年化，主动管理增量。口径：两条净值各自在近3年窗口内几何年化后相减。解读：>0 跑赢大盘。" },
      { label: `${BT_WINDOW_LABEL}最大回撤`, value: fmtSignedRatioPct(winMdd), cls: clsRatio(winMdd), note: wm && winDailyWin != null ? `日胜率 ${fmtRatioPct(winDailyWin, 1)} · 超额日胜率 ${fmtRatioPct(winExcessWin, 1)} · 后端日频口径` : `按 ${BT_WINDOW_LABEL}窗口内 5 日采样净值计算`, tip: "含义：窗口内净值从高点到最低点的最大跌幅。口径：max(1−净值/窗口内历史最高)；日胜率=日收益为正的交易日占比，超额日胜率=相对沪深300 跑赢的交易日占比（日频，历史统计不代表未来）。解读：−20% 即最坏时缩水两成；对照自身风险承受力。" },
      { label: `Sharpe（${BT_WINDOW_LABEL}，年化 rf=0）`, value: fmt(winSharpe, 2), cls: clsRatio(winSharpe), note: `年化波动 ${fmtRatioPct(winVol)} · ${winSourceNote}`, tip: "含义：窗口内每单位波动换来的收益。口径：窗口年化收益 ÷ 年化波动率。解读：>1 优秀、0.5~1 可接受、<0.5 偏弱。" },
      { label: "样本外年化超额", value: fmtSignedRatioPct(oosExcess), cls: clsRatio(oosExcess), note: winFullyOos ? `${BT_WINDOW_LABEL}窗口全部位于样本外（分界 ${splitDate}）· 样本外累计 ${fmtSignedRatioPct(oosEst && oosEst.total)} · 最大回撤 ${fmtSignedRatioPct(oosEst && oosEst.mdd)}` : `样本外段 ${splitDate} 起 · 累计 ${fmtSignedRatioPct(oosEst && oosEst.total)} · 最大回撤 ${fmtSignedRatioPct(oosEst && oosEst.mdd)}`, tip: "含义：样本外区间（未参与调参）的窗口年化超额，最接近真实未来表现。口径：窗口内分界日之后的切片重算。解读：样本外仍为正且回撤可控→参数可信度较高。" },
      { label: `${BT_WINDOW_LABEL}累计交易成本`, value: winCosts == null ? "—" : "¥" + fmt(winCosts, 0), cls: "", note: initCap && winCosts != null ? `约为初始资金 ${fmtRatioPct(winCosts / initCap)} · 按窗口内累计成本差值计` : "", tip: "含义：近3年窗口内支付的佣金+印花税+过户费+滑点总额。口径：累计成本曲线窗口首末差值（佣金万2.5/最低5元、卖出印花税0.05%、过户费0.001%、滑点0.1%）。" },
      { label: `${BT_WINDOW_LABEL}累计净收入`, value: winIncome == null ? "—" : "¥" + fmt(winIncome, 0), cls: winIncome != null && winIncome >= 0 ? "up" : "down", note: `初始 ¥${fmt(initCap, 0)} × 窗口累计 ${fmtSignedRatioPct(winTotal)} = 期末 ¥${fmt(initCap + Number(winIncome || 0), 0)}（已扣全部成本）`, tip: "含义：按近3年窗口重算的净赚金额（窗口首日=100% 基准，实际资金 ¥50,000 计）。口径：初始资金 × 窗口累计收益率（净值已扣成本）。解读：绝对金额只对本资金规模有效。" },
    ];
    $("bt-summary").innerHTML = cards.map((c) => `
      <div class="sum-card">
        <div class="sum-label">${esc(c.label)}${c.tip ? `<span class="info-tip" tabindex="0" data-tip="${esc(c.tip)}" aria-label="指标说明">i</span>` : ""}</div>
        <div class="sum-value ${c.cls}">${esc(c.value)}</div>
        <div class="sum-note">${esc(c.note)}</div>
      </div>`).join("");
    $("bt-curve-note").textContent =
      `数据 ${st.start_date || "—"} ~ ${st.end_date || "—"} · 调仓 ${st.rebalances == null ? "—" : st.rebalances} 次 · 成交 ${st.trades == null ? "—" : st.trades} 笔；展示与计算统一采用 ${BT_WINDOW_LABEL}窗口（${winStartDate} ~ ${winEndDate}），窗口首日归一为 100% 基准，每 5 个交易日采样。` +
      (tuneView && tuneView.rounds && tuneView.rounds.length
        ? `当前为第 ${tuneView.rounds.length} 次调参（最终执行权重 ${finalKey || "—"}，综合最优轮次 ${tuneView.best_key || "—"}）`
        : (wh && wh.available ? `当前为第 ${wh.current_round} 次调参（权重 ${finalKey || wh.current_key}）` : "")) +
      (bestRoundInfo
        ? `；调参评估：综合最优为第 ${bestRoundInfo.round} 轮（${bestRoundInfo.key}）` +
          (bestRoundInfo.score != null ? `综合评分 ${fmt(bestRoundInfo.score, 1)}` : "") +
          (bestRoundInfo.ann != null ? ` · 窗口年化 ${fmtSignedRatioPct(bestRoundInfo.ann)}` : "") + "，其参数即最终执行参数。"
        : (wh && wh.available ? "。" : ""));
    $("bt-split-label").textContent = st.split_date || "—";
    $("bt-chart").innerHTML = btCurveSvg(item, { pts, overlays });
    const estEl = $("bt-span-est");
    if (estEl) estEl.innerHTML = "";
    // 调参历史图例（窗口重算年化；标注年化最高的轮次）
    const histLegendEl = $("bt-history-legend");
    if (btState.history === "on" && overlayRounds.length) {
      const bestKey = bestRoundInfo ? bestRoundInfo.key : null;
      histLegendEl.innerHTML =
        (bestRoundInfo
          ? `<span class="lg-best-summary">★ 综合最优${bestRoundInfo.score != null ? `（评分 ${fmt(bestRoundInfo.score, 1)}）` : ""}：第 ${esc(bestRoundInfo.round)} 轮（${esc(bestRoundInfo.key)}）${bestRoundInfo.ann != null ? fmtSignedRatioPct(bestRoundInfo.ann) : ""} · 最终执行参数</span>`
          : "") +
        overlayRounds.map((r) => {
          const mm = r.v.metrics || {};
          const annTxt = r.ann != null ? fmtSignedRatioPct(r.ann) : fmtSignedRatioPct(mm.annualized_return);
          const isBest = r.v.key === bestKey;
          return `<span class="lg-hist-item${isBest ? " lg-hist-best" : ""}"><i class="lg-line ${r.cls}"></i>${esc(r.v.label)}（${esc(r.v.key)}） 年化 ${annTxt}${isBest ? ' <b class="lg-best-badge">★ 最优</b>' : ""}</span>`;
        }).join("");
    } else {
      histLegendEl.innerHTML = "";
    }
    btHighlightRow();
  }

  function renderBtHeadChips() {
    if (!backtest || !backtest.available) { $("bt-head-chips").innerHTML = ""; return; }
    const d = backtest.data || {};
    const cfg = backtest.config || {};
    const tune = (typeof tuningEnsure === "function" && tuningEnsure()) || null;
    const wh = backtest.weight_history || null;
    const totalRounds = tune && tune.rounds ? tune.rounds.length : (wh && wh.available ? wh.current_round : null);
    const finalKey = (tune && tune.final_key) || (wh && wh.available ? wh.current_key : null);
    $("bt-head-chips").innerHTML = [
      totalRounds
        ? `<span class="chip accent">AI 调参次数 <b>第 ${esc(totalRounds)} 次</b>（最终执行权重 ${esc(finalKey || "—")}）</span>`
        : "",
      `<span class="chip accent">统计口径 <b>近3年窗口（窗口首日=100% 基准）</b></span>`,
      `<span class="chip accent">回测数据区间 <b>${esc(d.backtest_start || "—")} ~ ${esc(d.backtest_end || "—")}</b></span>`,
      `<span class="chip">调仓信号 <b>${esc(d.rebalance_anchors || "—")}</b> 次</span>`,
      `<span class="chip">样本外起点 <b>${esc(d.split_date || "—")}</b></span>`,
      `<span class="chip">基准 <b>${esc(d.benchmark || "沪深300")}</b></span>`,
      `<span class="chip">成本 <b>佣金万2.5/最低5元 · 印花税0.05% · 滑点0.1%</b></span>`,
    ].join("");
  }

  function renderBacktest() {
    const unavail = $("bt-unavailable");
    const body = $("bt-body");
    if (!backtest || !backtest.available) {
      body.classList.add("hidden");
      unavail.classList.remove("hidden");
      $("bt-subtitle").textContent = "回测尚未生成";
      $("bt-head-chips").innerHTML = "";
      unavail.innerHTML = `<b>回测暂不可用</b>：${esc(backtest && backtest.reason ? backtest.reason : "尚未运行回测")}。请在项目目录运行 <code>python -m quantlab benchmark</code> 与 <code>python -m quantlab backtest</code>（或 <code>refresh</code>）。`;
      if (typeof tuningRender === "function") tuningRender();
      return;
    }
    unavail.classList.add("hidden");
    body.classList.remove("hidden");
    const d = backtest.data || {};
    const cfg = backtest.config || {};
    const pm = backtest.factor_ic && backtest.factor_ic.multiple_testing ? backtest.factor_ic.multiple_testing : {};
    $("bt-subtitle").textContent =
      `回测 ${d.backtest_start || "—"} ~ ${d.backtest_end || "—"} · 信号在收盘生成、次日开盘成交 · 每 ${cfg.rebalance_days || "—"} 个交易日调仓 · 各池等权持有前 ${cfg.top_k || "—"} 名 · 初始资金 ¥${Number(cfg.initial_capital || 0).toLocaleString("zh-CN")}`;
    renderBtHeadChips();

    // 1) 样本内/外对比表
    const splitRows = [];
    ["main", "chinext", "etf"].forEach((pool) => {
      ["equal", "icir"].forEach((stratKey) => {
        const item = ((backtest.strategies || {})[pool] || {})[stratKey];
        if (!item) return;
        const mm = item.metrics || {};
        const f = mm.full || {}, ins = mm.in_sample || {}, oos = mm.out_of_sample || {};
        const st = item.stats || {};
        splitRows.push(`<tr data-pool="${pool}" data-strategy="${stratKey}">
          <td><span class="tag ${pool === "etf" ? "etf" : pool === "chinext" ? "chinext" : "main"}">${esc(BT_POOL_LABEL[pool])}</span></td>
          <td>${esc(BT_STRATEGY_LABEL[stratKey])}</td>
          <td class="num">${fmtRatioPct(f.total_return)}</td>
          <td class="num">${fmtSignedRatioPct(f.annualized_return)}</td>
          <td class="num ${clsRatio(f.excess_annualized_return)}">${fmtSignedRatioPct(f.excess_annualized_return)}</td>
          <td class="num hide-sm ${clsRatio(ins.excess_annualized_return)}">${fmtSignedRatioPct(ins.excess_annualized_return)}</td>
          <td class="num">${fmtSignedRatioPct(oos.annualized_return)}</td>
          <td class="num ${clsRatio(oos.excess_annualized_return)}">${fmtSignedRatioPct(oos.excess_annualized_return)}</td>
          <td class="num hide-sm">${fmt(oos.sharpe, 2)}</td>
          <td class="num">${fmtSignedRatioPct(f.max_drawdown)}</td>
          <td class="num hide-sm">${fmtRatioPct(st.costs_pct)}</td>
          <td class="num hide-sm">${st.ending_equity != null ? "¥" + fmt(st.ending_equity - (st.initial_capital || 0), 0) : "—"}</td>
        </tr>`);
      });
    });
    $("bt-split-table").innerHTML = `<thead><tr>
        <th>池</th><th>策略</th><th class="num">全区间累计</th><th class="num">全区间年化</th><th class="num">全区间超额</th>
        <th class="num hide-sm">样本内超额</th><th class="num">样本外年化</th><th class="num">样本外超额</th>
        <th class="num hide-sm">样本外Sharpe</th><th class="num">最大回撤</th><th class="num hide-sm">成本/初始资金</th>
        <th class="num hide-sm">累计净收入</th>
      </tr></thead><tbody>${splitRows.join("")}</tbody>`;
    $("bt-split-note").textContent =
      `按调仓日时间前 ${Math.round((Number(cfg.sample_split) || 0.6) * 100)}% 为样本内评估、后 40% 为样本外评估（${d.split_date || "—"} 起）；等权=现行配置权重；滚动 IC/IR 权重只使用信号日已实现的过去 20 日 IC，并以 50% 收缩到等权。点击上方池/策略切换，会高亮对应行。`;

    // 2) 历史胜率表
    const wrRows = [];
    ["main", "chinext", "etf"].forEach((pool) => {
      (backtest.win_rate || {})[pool] && backtest.win_rate[pool].forEach((r) => {
        if (!r || !r.n_dates) return;
        const wrCls = r.win_rate >= 0.5 ? "up" : "down";
        wrRows.push(`<tr>
          <td><span class="tag ${pool === "etf" ? "etf" : pool === "chinext" ? "chinext" : "main"}">${esc(BT_POOL_LABEL[pool])}</span></td>
          <td>${esc(r.h)} 日</td>
          <td class="num ${wrCls}"><b>${fmtRatioPct(r.win_rate, 1)}</b></td>
          <td class="num">${fmtRatioPct(r.ci_low, 1)} ~ ${fmtRatioPct(r.ci_high, 1)}</td>
          <td class="num hide-sm">${fmtRatioPct(r.ind_win_rate, 1)} <span class="muted">(${esc(r.ind_n_dates)})</span></td>
          <td class="num hide-sm">${fmtRatioPct(r.abs_win_rate, 1)}</td>
          <td class="num ${clsRatio(r.mean_excess)}">${fmtSignedPct(r.mean_excess)}</td>
          <td class="num hide-sm">${fmtSignedPct(r.median_excess)}</td>
          <td class="num hide-sm">${fmtRatioPct(r.stock_win_rate, 1)}</td>
          <td class="num">${esc(r.n_dates)} 日 / ${esc(r.n_stock_obs)} 股</td>
        </tr>`);
      });
    });
    $("bt-winrate-table").innerHTML = `<thead><tr>
        <th>池</th><th>持有期</th><th class="num">信号日胜率</th><th class="num">95% Wilson区间</th>
        <th class="num hide-sm">非重叠子样本</th><th class="num hide-sm">绝对胜率</th><th class="num">平均超额</th>
        <th class="num hide-sm">中位超额</th><th class="num hide-sm">个股胜率</th><th class="num">样本</th>
      </tr></thead><tbody>${wrRows.join("")}</tbody>`;
    $("bt-winrate-note").textContent =
      `周度锚点（每 5 个交易日）各池前 ${cfg.top_k || 5} 名；信号日收盘 → 第 h 个交易日收盘的等权收益，减去同期沪深300；超额 > 0 记为胜。胜率是信号统计、未扣交易成本，且周度信号与月度组合调仓不同，不能直接当作组合收益。非重叠子样本：10 日每 2 个锚点、20 日每 4 个锚点，括号内为信号日数。`;

    // 3) 参数敏感性表
    const gridRows = ((backtest.parameter_sensitivity || {}).rows || []).map((r) => {
      const f = r.full || {}, o = r.oos || {};
      return `<tr class="${r.is_baseline ? "bt-row-active" : ""}">
        <td>Top ${esc(r.top_k)}</td>
        <td>${esc(r.rebalance_days)} 个交易日</td>
        <td class="num">${fmtSignedRatioPct(f.annualized_return)}</td>
        <td class="num ${clsRatio(f.excess_annualized_return)}">${fmtSignedRatioPct(f.excess_annualized_return)}</td>
        <td class="num">${fmtSignedRatioPct(o.annualized_return)}</td>
        <td class="num ${clsRatio(o.excess_annualized_return)}">${fmtSignedRatioPct(o.excess_annualized_return)}</td>
        <td class="num">${fmt(o.sharpe, 2)}</td>
        <td class="num">${fmtSignedRatioPct(f.max_drawdown)}</td>
        <td class="num hide-sm">¥${fmt(r.costs, 0)}</td>
        <td class="num">${esc(r.oos_rank)} / ${esc(((backtest.parameter_sensitivity || {}).rows || []).length)}</td>
      </tr>`;
    });
    const ps = backtest.parameter_sensitivity || {};
    const pss = ps.summary || {};
    const sensRows = ps.rows || [];
    $("bt-grid-table").innerHTML = `<thead><tr>
        <th>持仓数</th><th>调仓间隔</th><th class="num">全区间年化</th><th class="num">全区间超额</th>
        <th class="num">样本外年化</th><th class="num">样本外超额</th><th class="num">样本外Sharpe</th>
        <th class="num">最大回撤</th><th class="num hide-sm">累计成本</th><th class="num">样本外排名</th>
      </tr></thead><tbody>${gridRows.join("")}</tbody>`;
    $("bt-grid-note").textContent =
      `主板 · 等权 · ${pss.n_combinations || sensRows.length} 组参数：样本外年化超额为正 ${pss.oos_positive_count == null ? "—" : pss.oos_positive_count}/${pss.n_combinations || sensRows.length} 组；基准（Top${pss.baseline_top_k || 5} / ${pss.baseline_rebalance_days || 20} 日）排名 ${pss.baseline_oos_rank || "—"}/${pss.n_combinations || sensRows.length}；${pss.note || ""} 高亮行为基准。`;

    // 3.5) 调仓相位敏感性
    const phase = backtest.phase_sensitivity || {};
    const phaseRows = phase.rows || [];
    const phaseSum = phase.summary || {};
    const pVE = phaseSum.validation_excess || {};
    const pFE = phaseSum.full_excess || {};
    const phaseBody = phaseRows.map((r) => {
      const f = r.full || {};
      const v = r.validation || {};
      const vs = r.validation_stats || {};
      return `<tr class="${r.phase === 0 ? "bt-row-active" : ""}">
        <td>相位 ${Number(r.phase) + 1}${r.phase === 0 ? ' <span class="tag ok">默认</span>' : ""}</td>
        <td>${esc(r.first_signal || "—")}</td>
        <td class="num">${fmtSignedRatioPct(f.annualized_return)}</td>
        <td class="num ${clsRatio(f.excess_annualized_return)}">${fmtSignedRatioPct(f.excess_annualized_return)}</td>
        <td class="num">${fmtSignedRatioPct(f.max_drawdown)}</td>
        <td class="num">${fmtSignedRatioPct(v.annualized_return)}</td>
        <td class="num ${clsRatio(v.excess_annualized_return)}">${fmtSignedRatioPct(v.excess_annualized_return)}</td>
        <td class="num">${fmt(v.sharpe, 2)}</td>
        <td class="num">${fmtSignedRatioPct(v.max_drawdown)}</td>
        <td class="num hide-sm">${vs.start ? `${esc(vs.start)} · ${esc(vs.rebalances)} 次 · ¥${fmt(vs.costs, 0)}` : "—"}</td>
      </tr>`;
    });
    $("bt-phase-table").innerHTML = `<thead><tr>
        <th>调仓相位</th><th>首次信号日</th><th class="num">全区间年化</th><th class="num">全区间超额</th><th class="num">全区间最大回撤</th>
        <th class="num">后段年化</th><th class="num">后段超额</th><th class="num">后段Sharpe</th><th class="num">后段最大回撤</th><th class="num hide-sm">后段调仓 / 成本</th>
      </tr></thead><tbody>${phaseBody.join("")}</tbody>`;
    $("bt-phase-note").textContent =
      `每 ${phaseSum.rebalance_days || cfg.rebalance_days || 20} 个交易日调仓、Top${cfg.top_k || 5} 等权，仅将首次调仓锚点在 ${phaseSum.n_phases || phaseRows.length} 个周度锚点间平移。` +
      `后段（${phaseSum.validation_start_rule || "2023-01 起"}）年化超额 ${fmtSignedRatioPct(pVE.min)} ~ ${fmtSignedRatioPct(pVE.max)}（均值 ${fmtSignedRatioPct(pVE.mean)}，为正 ${pVE.positive_count == null ? "—" : pVE.positive_count}/${pVE.n == null ? "—" : pVE.n}）；` +
      `全区间年化超额范围 ${fmtSignedRatioPct(pFE.min)} ~ ${fmtSignedRatioPct(pFE.max)}。${phaseSum.note || ""}`;

    // 4) 因子 IC 衰减表
    const icRows = ((backtest.factor_ic || {}).factors || []).map((f) => {
      const h = f.by_h || {};
      const val = (key, field, digits) => {
        const o = h[key] || {};
        return o[field] == null ? "—" : fmt(o[field], digits == null ? 3 : digits);
      };
      const tClass = (v) => (v == null ? "" : Number(v) >= (pm.bonferroni_t_crit_two_sided || 2.99) ? "up" : Number(v) <= -(pm.bonferroni_t_crit_two_sided || 2.99) ? "down" : "");
      const verdict = f.pass_bonferroni_5d
        ? '<span class="tag ok">正向显著</span>'
        : f.wrong_direction_5d
          ? '<span class="tag warn">方向相反</span>'
          : '<span class="tag">未显著</span>';
      return `<tr>
        <td><span class="fw-name">${esc(f.label)}</span><span class="fw-key">${esc(f.key)}</span></td>
        <td class="num ${clsRatio((h["1"] || {}).mean_ic)}">${val("1", "mean_ic", 3)}</td>
        <td class="num ${clsRatio((h["5"] || {}).mean_ic)}">${val("5", "mean_ic", 3)}</td>
        <td class="num ${clsRatio((h["10"] || {}).mean_ic)}">${val("10", "mean_ic", 3)}</td>
        <td class="num ${clsRatio((h["20"] || {}).mean_ic)}">${val("20", "mean_ic", 3)}</td>
        <td class="num hide-sm">${val("5", "icir", 2)}</td>
        <td class="num hide-sm ${tClass((h["5"] || {}).t_stat)}">${val("5", "t_stat", 2)}</td>
        <td class="num hide-sm">${h["5"] && h["5"].positive_ratio != null ? fmtRatioPct(h["5"].positive_ratio, 0) : "—"}</td>
        <td class="num hide-sm ${tClass((h["20"] || {}).t_stat)}">${val("20", "t_stat", 2)}</td>
        <td>${verdict}</td>
      </tr>`;
    });
    $("bt-ic-table").innerHTML = `<thead><tr>
        <th>因子</th><th class="num">IC 1日</th><th class="num">IC 5日</th><th class="num">IC 10日</th><th class="num">IC 20日</th>
        <th class="num hide-sm">5日ICIR</th><th class="num hide-sm">5日t值</th><th class="num hide-sm">5日正IC占比</th>
        <th class="num hide-sm">20日t值</th><th>判定（5日/Bonferroni）</th>
      </tr></thead><tbody>${icRows.join("")}</tbody>`;
    $("bt-ic-note").textContent =
      `IC 已按打分方向调整（正值=按当前打分方向有效，负值=方向相反）。${pm.n_factors || 18} 个因子 × ${pm.n_horizons || 4} 个持有期共 ${pm.n_tests || 72} 项检验；Bonferroni 阈值 |t|≥${pm.bonferroni_t_crit_two_sided || "—"}（双侧 α=0.05/18）。5 日 IC 正向显著 ${pm.significant_5d_count == null ? "—" : pm.significant_5d_count} 个、方向相反显著 ${pm.wrong_direction_5d_count == null ? "—" : pm.wrong_direction_5d_count} 个。10/20 日窗口重叠，t 值仅作衰减参考。`;

    // 4.5) 因子复核（方向 / 年度 / 市场状态 / 定义诊断）
    const fr = backtest.factor_review || {};
    if (!fr.available) {
      $("bt-review-note").textContent = fr.reason || "本次刷新未生成因子复核结果。";
      $("bt-review-summary").innerHTML = "";
      $("bt-review-table").innerHTML = "";
      $("bt-yearly-table").innerHTML = "";
      $("bt-def-notes").innerHTML = "";
    } else {
      const fs = fr.summary || {};
      const fp = fr.first_period || {};
      const vp = fr.validation_period || {};
      const cand = fr.candidate_backtest || {};
      const ca = cand.current || {};
      const sa = cand.suggested || {};
      $("bt-review-note").textContent =
        `前段 ${fp.start || "—"} ~ ${fp.end || "—"}（${fp.n_anchors || "—"} 个周度锚点）用于判定方向；后段 ${vp.start || "—"} ~ ${vp.end || "—"}（${vp.n_anchors || "—"} 个锚点）只用于验证。${fr.direction_rule || ""}`;
      const reviewCards = [
        { label: "前段方向判定", value: `反向 ${fs.n_flip || 0} · 保持 ${(fs.n_keep_significant || 0) + (fs.n_keep_weak || 0)}`, note: `保持（显著）${fs.n_keep_significant || 0} / 保持（证据不足）${fs.n_keep_weak || 0}` },
        { label: "后段因子平均 5 日 IC", value: `${fmt(fs.validation_current_mean_ic, 4)} → ${fmt(fs.validation_suggested_mean_ic, 4)}`, note: `当前方向 → 按前段建议方向；正 IC 因子 ${fs.validation_current_positive_factors == null ? "—" : fs.validation_current_positive_factors}/${fs.n_factors || "—"} → ${fs.validation_suggested_positive_factors == null ? "—" : fs.validation_suggested_positive_factors}/${fs.n_factors || "—"}` },
        { label: "候选方向组合 · 后段年化（多相位均值）", value: cand.available ? `${fmtSignedRatioPct(ca.mean_annualized_return)} → ${fmtSignedRatioPct(sa.mean_annualized_return)}` : "—", note: cand.available ? `当前方向 → 前段建议方向；后段年化超额均值 ${fmtSignedRatioPct(ca.mean_excess)} → ${fmtSignedRatioPct(sa.mean_excess)}；为正相位 ${ca.positive_phases == null ? "—" : ca.positive_phases}/${ca.n_phases == null ? "—" : ca.n_phases} → ${sa.positive_phases == null ? "—" : sa.positive_phases}/${sa.n_phases == null ? "—" : sa.n_phases}` : "后段锚点不足" },
        { label: "候选方向组合 · 后段最大回撤", value: cand.available ? `${fmtSignedRatioPct(ca.mean_max_drawdown)} → ${fmtSignedRatioPct(sa.mean_max_drawdown)}` : "—", note: cand.available ? `多相位均值；年化收益范围 当前 ${fmtSignedRatioPct(ca.min_annualized_return)} ~ ${fmtSignedRatioPct(ca.max_annualized_return)} → 候选 ${fmtSignedRatioPct(sa.min_annualized_return)} ~ ${fmtSignedRatioPct(sa.max_annualized_return)}` : "" },
      ];
      $("bt-review-summary").innerHTML = reviewCards.map((c) => `
        <div class="sum-card">
          <div class="sum-label">${esc(c.label)}</div>
          <div class="sum-value" style="font-size:18px">${esc(c.value)}</div>
          <div class="sum-note">${esc(c.note)}</div>
        </div>`).join("");
      const dirLabel = (d) => (Number(d) > 0 ? "+1 越高越好" : "-1 越低越好");
      const cellIc = (v, t) => {
        if (v == null) return "—";
        return `<span class="${clsRatio(v)}">${fmt(v, 4)}</span>` + (t == null ? "" : `<span class="muted"> (t ${fmtSignedNum(t, 2)})</span>`);
      };
      const rvRows = (fr.factors || []).map((f) => {
        const actCls = f.action === "flip" ? "warn" : f.action === "keep_significant" ? "ok" : "";
        const flipTag = f.suggested_direction !== f.current_direction ? ` <span class="tag warn">→ ${esc(dirLabel(f.suggested_direction))}</span>` : "";
        return `<tr>
          <td><span class="fw-name">${esc(f.label)}</span><span class="fw-key">${esc(f.key)}</span></td>
          <td>${esc(dirLabel(f.current_direction))}${flipTag}</td>
          <td class="num">${cellIc(f.first_period.mean_ic, f.first_period.t_stat)}</td>
          <td class="num">${cellIc(f.second_period_current.mean_ic, f.second_period_current.t_stat)}</td>
          <td><span class="tag ${actCls}">${esc(f.action_label)}</span></td>
          <td class="num">${cellIc(f.validation_suggested.mean_ic, f.validation_suggested.t_stat)}</td>
          <td class="num">${f.saturation == null ? "—" : fmtRatioPct(f.saturation, 1)}</td>
          <td class="num hide-sm">${f.missing_ratio == null ? "—" : fmtRatioPct(f.missing_ratio, 1)}</td>
        </tr>`;
      });
      $("bt-review-table").innerHTML = `<thead><tr>
          <th>因子</th><th>当前方向 / 建议</th><th class="num">前段 IC (t)</th><th class="num">后段 IC (t) · 当前方向</th>
          <th>判定</th><th class="num">后段 IC (t) · 建议方向</th><th class="num">饱和占比</th><th class="num hide-sm">缺失率</th>
        </tr></thead><tbody>${rvRows.join("")}</tbody>`;
      const years = fr.years || [];
      const rl = fr.regime_labels || { up: "上行", side: "震荡", down: "下行" };
      const rc = fr.regime_counts || {};
      const yRows = (fr.factors || []).map((f) => {
        const cells = years.map((y) => {
          const v = (f.by_year || {})[y];
          return `<td class="num ${clsRatio(v)}">${v == null ? "—" : fmt(v, 3)}</td>`;
        }).join("");
        const regs = ["up", "side", "down"].map((r) => {
          const v = (f.by_regime || {})[r];
          return `<td class="num ${clsRatio(v)}">${v == null ? "—" : fmt(v, 3)}</td>`;
        }).join("");
        return `<tr><td><span class="fw-name">${esc(f.label)}</span><span class="fw-key">${esc(f.key)}</span></td>${cells}${regs}</tr>`;
      });
      const yearTh = years.map((y) => `<th class="num">${esc(y)}</th>`).join("");
      $("bt-yearly-table").innerHTML = `<thead><tr><th>因子</th>${yearTh}
          <th class="num">${esc(rl.up)} (${rc.up == null ? "—" : rc.up})</th>
          <th class="num">${esc(rl.side)} (${rc.side == null ? "—" : rc.side})</th>
          <th class="num">${esc(rl.down)} (${rc.down == null ? "—" : rc.down})</th>
        </tr></thead><tbody>${yRows.join("")}</tbody>`;
      const findings = (fr.definition_findings || []).map((x) => `<p>· ${esc(x)}</p>`).join("");
      const pairs = (((fr.correlation || {}).top_pairs) || []).slice(0, 6)
        .map((p) => `${p.a} ↔ ${p.b} ${fmt(p.corr, 2)}`).join("；");
      const corrLine = `<p>· 平均 |因子间秩相关| = ${fmt((fr.correlation || {}).avg_abs_corr, 3)}（抽样 ${esc((fr.correlation || {}).n_anchors_sampled == null ? "—" : (fr.correlation || {}).n_anchors_sampled)} 个锚点）；最高相关对：${esc(pairs || "—")}。</p>`;
      $("bt-def-notes").innerHTML =
        `<p><b>定义诊断</b></p>${findings}${corrLine}` +
        (fr.notes || []).map((x) => `<p>· ${esc(x)}</p>`).join("");
    }

    // 4.8) 因子定义 v2 验证（去饱和连续化，不替换 v1）
    const v2 = factorV2 || {};
    if (!v2.available) {
      $("bt-v2-note").textContent = v2.reason || "尚未生成 v2 因子定义验证。";
      $("bt-v2-badge").textContent = "暂无数据";
      $("bt-v2-badge").className = "tag";
      $("bt-v2-summary").innerHTML = "";
      $("bt-v2-table").innerHTML = "";
      $("bt-v2-defs").innerHTML = "";
      $("bt-v2-notes").innerHTML = "";
    } else {
      const cmp = v2.comparison || {};
      const dd = (cmp.default || {});
      const v1d = dd.v1 || {}, v2d = dd.v2 || {};
      const f1 = v1d.full || {}, f2 = v2d.full || {}, o1 = v1d.oos || {}, o2 = v2d.oos || {};
      const ph = cmp.phase || {};
      const pf1 = (ph.v1 || {}).full || {}, pf2 = (ph.v2 || {}).full || {};
      const pv1 = (ph.v1 || {}).validation || {}, pv2 = (ph.v2 || {}).validation || {};
      const icc = cmp.factor_ic || {};
      const ic1 = icc.v1 || {}, ic2 = icc.v2 || {};
      const sat1 = ((cmp.saturation_high || {}).v1) || [];
      const sat2 = ((cmp.saturation_high || {}).v2) || [];
      const cl1 = ((cmp.correlation_clusters || {}).v1) || [];
      const cl2 = ((cmp.correlation_clusters || {}).v2) || [];
      const verdict = v2.verdict || {};
      const pass = verdict.result === "pass";
      $("bt-v2-badge").textContent = verdict.label || "—";
      $("bt-v2-badge").className = `tag ${pass ? "ok" : "warn"}`;
      $("bt-v2-note").textContent = v2.design || "";
      const v2Cards = [
        { label: "默认路径 · 年化收益 v1 → v2", value: `${fmtSignedRatioPct(f1.annualized_return)} → ${fmtSignedRatioPct(f2.annualized_return)}`, note: `累计 ${fmtSignedRatioPct(f1.total_return)} → ${fmtSignedRatioPct(f2.total_return)}` },
        { label: "默认路径 · 年化超额 v1 → v2", value: `${fmtSignedRatioPct(f1.excess_annualized_return)} → ${fmtSignedRatioPct(f2.excess_annualized_return)}`, note: `最大回撤 ${fmtSignedRatioPct(f1.max_drawdown)} → ${fmtSignedRatioPct(f2.max_drawdown)}` },
        { label: "全区间相位平均超额 v1 → v2", value: `${fmtSignedRatioPct(pf1.mean)} → ${fmtSignedRatioPct(pf2.mean)}`, note: `为正相位 ${pf1.positive_count}/${pf1.n} → ${pf2.positive_count}/${pf2.n}；范围 ${fmtSignedRatioPct(pf1.min)}~${fmtSignedRatioPct(pf1.max)} → ${fmtSignedRatioPct(pf2.min)}~${fmtSignedRatioPct(pf2.max)}` },
        { label: "后段(2023起)相位平均超额 v1 → v2", value: `${fmtSignedRatioPct(pv1.mean)} → ${fmtSignedRatioPct(pv2.mean)}`, note: `为正相位 ${pv1.positive_count}/${pv1.n} → ${pv2.positive_count}/${pv2.n}；范围 ${fmtSignedRatioPct(pv1.min)}~${fmtSignedRatioPct(pv1.max)} → ${fmtSignedRatioPct(pv2.min)}~${fmtSignedRatioPct(pv2.max)}` },
      ];
      $("bt-v2-summary").innerHTML = v2Cards.map((c) => `
        <div class="sum-card">
          <div class="sum-label">${esc(c.label)}</div>
          <div class="sum-value" style="font-size:17px">${esc(c.value)}</div>
          <div class="sum-note">${esc(c.note)}</div>
        </div>`).join("");
      const pctCell = (v, signed = true) => {
        if (v == null || Number.isNaN(Number(v))) return "—";
        return `<span class="${clsRatio(v)}">${signed ? fmtSignedRatioPct(v) : fmtRatioPct(v)}</span>`;
      };
      const numCell = (v, d = 2) => (v == null ? "—" : fmt(v, d));
      const v2Rows = [
        ["默认路径 · 年化收益", pctCell(f1.annualized_return), pctCell(f2.annualized_return)],
        ["默认路径 · 年化超额", pctCell(f1.excess_annualized_return), pctCell(f2.excess_annualized_return)],
        ["默认路径 · 最大回撤", pctCell(f1.max_drawdown), pctCell(f2.max_drawdown)],
        ["默认路径 · Sharpe", numCell(f1.sharpe), numCell(f2.sharpe)],
        ["样本外 · 年化超额", pctCell(o1.excess_annualized_return), pctCell(o2.excess_annualized_return)],
        ["样本外 · 最大回撤", pctCell(o1.max_drawdown), pctCell(o2.max_drawdown)],
        ["全区间 · 相位平均超额", `${pctCell(pf1.mean)} <span class="muted">(${pf1.positive_count}/${pf1.n} 正)</span>`, `${pctCell(pf2.mean)} <span class="muted">(${pf2.positive_count}/${pf2.n} 正)</span>`],
        ["后段(2023起) · 相位平均超额", `${pctCell(pv1.mean)} <span class="muted">(${pv1.positive_count}/${pv1.n} 正)</span>`, `${pctCell(pv2.mean)} <span class="muted">(${pv2.positive_count}/${pv2.n} 正)</span>`],
        ["5日 IC 正向显著 / 方向相反", `${esc(ic1.significant_5d_count)} / ${esc(ic1.wrong_direction_5d_count)}`, `${esc(ic2.significant_5d_count)} / ${esc(ic2.wrong_direction_5d_count)}`],
        ["后段平均 5 日 IC（当前方向）", numCell(ic1.validation_mean_ic_current_dir, 4), numCell(ic2.validation_mean_ic_current_dir, 4)],
        ["0/100 饱和≥20% 的因子数", esc(sat1.length), esc(sat2.length)],
        ["高相关因子簇数量", esc(cl1.length), esc(cl2.length)],
      ];
      $("bt-v2-table").innerHTML = `<thead><tr><th>指标</th><th class="num">v1 基线</th><th class="num">v2 定义修订</th></tr></thead><tbody>${v2Rows.map((r) => `<tr><td>${r[0]}</td><td class="num">${r[1]}</td><td class="num">${r[2]}</td></tr>`).join("")}</tbody>`;
      const defRows = (v2.definitions || []).map((d) => `<tr>
        <td><span class="fw-name">${esc(d.label)}</span><span class="fw-key">${esc(d.key)}</span></td>
        <td>${Number(d.direction) > 0 ? "+1 越高越好" : "-1 越低越好"}</td>
        <td style="white-space:normal;min-width:260px">${esc(d.formula || "")}</td>
        <td style="white-space:normal;min-width:260px">${esc(d.description || "")}</td>
        <td>${d.provisional ? '<span class="tag warn">口径暂定</span>' : '<span class="tag ok">口径明确</span>'}</td>
      </tr>`).join("");
      $("bt-v2-defs").innerHTML = `<thead><tr><th>因子</th><th>方向</th><th>v2 公式 / 口径</th><th>说明</th><th>口径状态</th></tr></thead><tbody>${defRows}</tbody>`;
      $("bt-v2-notes").innerHTML =
        `<p><b>验证结论</b></p>${(v2.conclusions || []).map((x) => `<p>· ${esc(x)}</p>`).join("")}` +
        (v2.notes || []).map((x) => `<p>· ${esc(x)}</p>`).join("");
    }

    // 5) 方法说明与局限
    const notes = [];
    if ((backtest.method_notes || []).length) {
      notes.push(`<p><b>口径说明</b></p>${backtest.method_notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}`);
    }
    if ((backtest.limitations || []).length) {
      notes.push(`<p style="margin-top:6px"><b>已知局限（请先读）</b></p>${backtest.limitations.map((n) => `<p>· ${esc(n)}</p>`).join("")}`);
    }
    $("bt-notes").innerHTML = notes.join("");
    if (typeof tuningRender === "function") tuningRender();
    renderBtSelection();
  }

  // 回测交互：切换池 / 策略（仅切换展示，不重新计算）
  $("bt-pool-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-bt-pool]");
    if (!btn) return;
    btState.pool = btn.dataset.btPool;
    document.querySelectorAll("#bt-pool-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    renderBtSelection();
  });
  $("bt-strategy-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-bt-strategy]");
    if (!btn) return;
    btState.strategy = btn.dataset.btStrategy;
    document.querySelectorAll("#bt-strategy-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    renderBtSelection();
  });
  $("bt-history-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-bt-history]");
    if (!btn) return;
    btState.history = btn.dataset.btHistory;
    document.querySelectorAll("#bt-history-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    renderBtSelection();
  });

  // ================= Tab 03 个股K线 & 买卖点 =================
  const SIG_LABEL = { 2: "强买", 1: "买", 0: "观望", "-1": "卖", "-2": "强卖" };
  const sigState = { code: null, range: 100, period: "full", search: "" };

  const sigPct = (v) => (v == null || Number.isNaN(Number(v)) ? "—" : (Number(v) * 100).toFixed(1) + "%");
  const sigExPct = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  };
  const sigLabClass = (lab) => (Number(lab) > 0 ? "sig-buy" : Number(lab) < 0 ? "sig-sell" : "sig-watch");
  const sigLabTag = (lab) => `<span class="sig-badge ${sigLabClass(lab)}">${esc(SIG_LABEL[String(lab)] || "观望")}</span>`;
  const sigPoolTag = (p) => `<span class="tag ${p === "etf" ? "etf" : p === "chinext" ? "chinext" : "main"}">${esc(POOL_LABEL[p] || p)}</span>`;

  function sigStocks() {
    const map = signalsData.stocks || {};
    return (signalsData.watchlist || []).map((c) => map[c]).filter(Boolean);
  }
  function sigFilteredStocks() {
    const q = (sigState.search || "").trim().toLowerCase();
    let arr = sigStocks();
    if (q) arr = arr.filter((d) => String(d.c).toLowerCase().includes(q) || String(d.n).toLowerCase().includes(q));
    return arr;
  }
  function sigPeriodStats(obj, h) {
    return ((obj || {})[sigState.period] || {})[String(h)] || {};
  }

  function sigPopulateSelect() {
    const sel = $("sig-stock-select");
    if (!sel) return;
    const arr = sigFilteredStocks();
    sel.innerHTML = arr.map((d) =>
      `<option value="${esc(d.c)}">${esc(d.n)}（${esc(d.c)}） · ${esc(SIG_LABEL[String(d.lab)] || "观望")} · 净分 ${fmtSignedNum(d.net, 1)}</option>`
    ).join("");
    sel.value = sigState.code && arr.some((d) => d.c === sigState.code) ? sigState.code : (arr[0] ? arr[0].c : "");
  }

  function sigKlineSvg(d) {
    const SD = sdModule();
    if (!SD) return '<text x="450" y="215" text-anchor="middle" class="sig-axis-text">K线组件未加载</text>';
    return SD.renderKlineSvg({
      bars: d.bars || [],
      dates: signalsData.dates || [],
      range: sigState.range,
      showMarks: true,
      thresholds: ((signalsData.config || {}).thresholds) || { strong_buy: 20, buy: 10, sell: -10, strong_sell: -20 },
    });
  }

  function sigOwnRow(label, h, s) {
    const isSell = label === "卖点";
    const tag = `<span class="sig-badge ${isSell ? "sig-sell" : "sig-buy"}">${label}</span>`;
    if (!s || !s.n) {
      return `<tr><td>${tag}</td><td class="num">${h}日</td><td class="num">0</td><td colspan="4" class="muted">样本不足</td></tr>`;
    }
    return `<tr>
      <td>${tag}</td><td class="num">${h}日</td><td class="num">${Number(s.n).toLocaleString("zh-CN")}</td>
      <td class="num">${sigPct(s.hit_rate)}</td>
      <td class="num muted">${sigPct(s.ci_low)} ~ ${sigPct(s.ci_high)}</td>
      <td class="num ${Number(s.mean_excess) > 0 ? "up" : Number(s.mean_excess) < 0 ? "down" : ""}">${sigExPct(s.mean_excess)}</td>
      <td class="num">${sigPct(s.cost_adj_hit_rate)}</td>
    </tr>`;
  }

  function renderSigStock() {
    const f = sigFilteredStocks();
    const map = signalsData.stocks || {};
    let d = sigState.code ? map[sigState.code] : null;
    if (d && !f.some((x) => x.c === d.c)) d = null;
    if (!d && f.length) { d = f[0]; sigState.code = d.c; }
    const sel = $("sig-stock-select");
    if (sel) sel.value = d ? d.c : "";
    if (!d) {
      $("sig-stock-note").textContent = "—";
      $("sig-stock-head").innerHTML = `<div class="notice">未找到匹配的标的。观察池仅导出各池头部与近期多空信号股（当前共 ${sigStocks().length} 只）；其余标的可在「01 选股打分」中查看综合分。</div>`;
      $("sig-kline").innerHTML = "";
      $("sig-own-table").innerHTML = "";
      $("sig-recent-table").innerHTML = "";
      $("sig-buy-ind").innerHTML = "";
      $("sig-sell-ind").innerHTML = "";
      return;
    }
    const dates = signalsData.dates || [];
    $("sig-stock-note").textContent =
      `观察池 ${sigStocks().length} 只 · 数据日 ${signalsData.trade_date || "—"} · K 线窗口 ${dates[0] || "—"} ~ ${dates[dates.length - 1] || "—"} · 规则信号，非投资建议`;
    $("sig-stock-head").innerHTML = `
      <div class="sig-head">
        <div class="sig-head-main">
          <div class="sig-title">${esc(d.n)} <span class="sig-code">${esc(d.c)}</span> ${sigPoolTag(d.p)} ${sigLabTag(d.lab)}</div>
          <div class="muted small" style="margin-top:4px">最新价 <b>${fmt(d.cl, 2)}</b> · 涨跌 <span class="${pctClass(d.pc)}">${fmtSignedPct(d.pc)}</span> · 综合分 ${fmt(d.sc, 2)}${d.rk ? `（排名 ${d.rk}）` : ""} · 成交额 ${fmt(d.am, 2)} 亿</div>
        </div>
        <div class="sig-score-box">
          <div class="sig-score-item"><span class="k">买入分</span><b class="sig-buy-text">${fmt(d.bs, 1)}</b><span class="sig-mini-bar"><i style="width:${Math.max(0, Math.min(100, Number(d.bs) || 0))}%"></i></span></div>
          <div class="sig-score-item"><span class="k">卖出分</span><b class="sig-sell-text">${fmt(d.ss, 1)}</b><span class="sig-mini-bar sell"><i style="width:${Math.max(0, Math.min(100, Number(d.ss) || 0))}%"></i></span></div>
          <div class="sig-score-item"><span class="k">净分</span><b>${fmtSignedNum(d.net, 1)}</b></div>
        </div>
      </div>`;
    $("sig-kline").innerHTML = sigKlineSvg(d);
    const indMeta = signalsData.indicators || [];
    const buildInd = (side) => {
      const items = indMeta.filter((x) => x.side === side && Number(x.weight) > 0);
      const totalW = items.reduce((a, x) => a + Number(x.weight), 0) || 1;
      return items.map((x) => {
        const raw = ((d.ind || {})[side] || {})[x.key];
        const v = raw == null ? 0 : Math.max(0, Math.min(1, Number(raw)));
        const contrib = raw == null ? null : v * Number(x.weight) / totalW * 100;
        return `<div class="sig-ind-row" title="${esc(x.formula || "")}">
          <div class="sig-ind-top"><span>${esc(x.label)}</span><span class="mono muted">${raw == null ? "—" : v.toFixed(2)} · 贡献 ${contrib == null ? "—" : contrib.toFixed(1)}</span></div>
          <div class="sig-ind-bar"><span style="width:${(v * 100).toFixed(1)}%"></span></div>
        </div>`;
      }).join("");
    };
    $("sig-buy-ind").innerHTML = buildInd("buy");
    $("sig-sell-ind").innerHTML = buildInd("sell");
    const own = d.own || { buy: {}, sell: {} };
    let ownRows = "";
    [5, 10, 20].forEach((h) => { ownRows += sigOwnRow("买点", h, (own.buy || {})[String(h)]); });
    [5, 10, 20].forEach((h) => { ownRows += sigOwnRow("卖点", h, (own.sell || {})[String(h)]); });
    $("sig-own-table").innerHTML = `<thead><tr><th>信号</th><th class="num">周期</th><th class="num">样本</th><th class="num">命中率</th><th class="num">95% 区间</th><th class="num">平均超额</th><th class="num">成本调整后</th></tr></thead><tbody>${ownRows}</tbody>`;
    $("sig-own-note").textContent = "该股自身上市以来全部历史；买点=进入买/强买区域首日，卖点=进入卖/强卖区域首日；相对沪深300；样本少时置信区间很宽。";
    const recent = d.recent || [];
    if (!recent.length) {
      $("sig-recent-table").innerHTML = `<thead><tr><th>日期</th><th>信号</th><th class="num">买入分 / 卖出分</th><th class="num">收盘</th><th class="num">5日超额</th><th class="num">10日超额</th><th class="num">20日超额</th></tr></thead><tbody><tr><td colspan="7" class="muted">暂无历史信号</td></tr></tbody>`;
    } else {
      const exCell = (v) => {
        if (v == null || Number.isNaN(Number(v))) return '<span class="muted">—</span>';
        const n = Number(v);
        return `<span class="${n > 0 ? "up" : n < 0 ? "down" : "flat"}">${sigExPct(n)}</span>`;
      };
      const rRows = recent.map((r) => `<tr>
        <td>${esc(r.d)}</td><td>${sigLabTag(r.lab)}</td>
        <td class="num">${fmt(r.bs, 1)} / ${fmt(r.ss, 1)}</td>
        <td class="num">${fmt(r.cl, 2)}</td>
        <td class="num">${exCell(r.fwd && r.fwd["5"])}</td>
        <td class="num">${exCell(r.fwd && r.fwd["10"])}</td>
        <td class="num">${exCell(r.fwd && r.fwd["20"])}</td>
      </tr>`).join("");
      $("sig-recent-table").innerHTML = `<thead><tr><th>日期</th><th>信号</th><th class="num">买入分 / 卖出分</th><th class="num">收盘</th><th class="num">5日超额</th><th class="num">10日超额</th><th class="num">20日超额</th></tr></thead><tbody>${rRows}</tbody>`;
    }
  }

  function renderSigGlobal() {
    const g = signalsData.global || {};
    const cfg = signalsData.config || {};
    const u = signalsData.universe || {};
    const periodLabel = { full: "全样本 2017-2026", in_sample: "前段 ≤2022-12-30", out_of_sample: "后段 ≥2023-01-03" }[sigState.period] || sigState.period;
    const rt = Number(cfg.round_trip_cost || 0.0035);
    $("sig-global-note").textContent =
      `扫描 ${u.scanned_stocks || "—"} 只 / ${Number(u.bars_used || 0).toLocaleString("zh-CN")} 根K线 · 当前区间：${periodLabel} · 看多命中=超额>0，看空命中=超额<0 · 成本调整=从超额扣往返 ${(rt * 100).toFixed(2)}%（ETF 免印花税 ${(rt * 100 - 0.05).toFixed(2)}%）后仍命中`;
    const tierOrder = ["strong_buy", "buy", "sell", "strong_sell"];
    const tierLab = { strong_buy: 2, buy: 1, sell: -1, strong_sell: -2 };
    let rows = "";
    tierOrder.forEach((tier) => {
      const t = (g.tiers || {})[tier] || {};
      [5, 10, 20].forEach((h) => {
        const s = sigPeriodStats(t, h);
        const ok = s && s.n;
        rows += `<tr>
          <td>${sigLabTag(tierLab[tier])}</td>
          <td>${t.side === "buy" ? "看多" : "看空"}</td>
          <td class="num">${h}日</td>
          <td class="num">${ok ? Number(s.n).toLocaleString("zh-CN") : "0"}</td>
          <td class="num">${ok ? sigPct(s.hit_rate) : "—"}</td>
          <td class="num muted">${ok ? `${sigPct(s.ci_low)} ~ ${sigPct(s.ci_high)}` : "—"}</td>
          <td class="num">${ok ? sigPct(s.abs_win_rate) : "—"}</td>
          <td class="num ${ok && Number(s.mean_excess) > 0 ? "up" : ok && Number(s.mean_excess) < 0 ? "down" : ""}">${ok ? sigExPct(s.mean_excess) : "—"}</td>
          <td class="num">${ok ? sigPct(s.cost_adj_hit_rate) : "—"}</td>
        </tr>`;
      });
    });
    $("sig-tier-table").innerHTML = `<thead><tr><th>信号</th><th>方向</th><th class="num">周期</th><th class="num">事件数</th><th class="num">命中率</th><th class="num">95% 区间</th><th class="num">绝对胜率</th><th class="num">平均超额</th><th class="num">成本调整后</th></tr></thead><tbody>${rows}</tbody>`;
    let indRows = "";
    (g.indicators || []).forEach((row) => {
      const s5 = ((row[sigState.period] || {})["5"]) || {};
      const s10 = ((row[sigState.period] || {})["10"]) || {};
      const s20 = ((row[sigState.period] || {})["20"]) || {};
      const sideTag = row.side === "buy" ? '<span class="sig-badge sig-buy">买入侧</span>' : '<span class="sig-badge sig-sell">卖出侧</span>';
      indRows += `<tr>
        <td>${sideTag}</td>
        <td><span class="fw-name">${esc(row.label)}</span><span class="fw-key">${esc(row.key)}</span></td>
        <td class="num">${fmt(row.weight, 1)}</td>
        <td class="num">${s5.n ? Number(s5.n).toLocaleString("zh-CN") : 0}</td>
        <td class="num">${s5.n ? sigPct(s5.hit_rate) : "—"}</td>
        <td class="num ${s5.mean_excess > 0 ? "up" : s5.mean_excess < 0 ? "down" : ""}">${s5.n ? sigExPct(s5.mean_excess) : "—"}</td>
        <td class="num">${s10.n ? sigPct(s10.hit_rate) : "—"}</td>
        <td class="num">${s20.n ? sigPct(s20.hit_rate) : "—"}</td>
        <td class="num ${s20.mean_excess > 0 ? "up" : s20.mean_excess < 0 ? "down" : ""}">${s20.n ? sigExPct(s20.mean_excess) : "—"}</td>
      </tr>`;
    });
    $("sig-ind-table").innerHTML = `<thead><tr><th>侧</th><th>指标</th><th class="num">权重</th><th class="num">5日事件</th><th class="num">5日命中率</th><th class="num">5日均超额</th><th class="num">10日命中率</th><th class="num">20日命中率</th><th class="num">20日均超额</th></tr></thead><tbody>${indRows}</tbody>`;
  }

  function renderSignals() {
    const unavail = $("sig-unavailable");
    const body = $("sig-body");
    if (!signalsData || !signalsData.available) {
      body.classList.add("hidden");
      unavail.classList.remove("hidden");
      $("sig-subtitle").textContent = "个股 K 线与买卖点扫描尚未生成";
      $("sig-head-chips").innerHTML = "";
      unavail.innerHTML = `<b>个股 K 线买卖点暂不可用</b>：${esc((signalsData && signalsData.reason) || "尚未运行")}。请在项目目录运行 <code>python -m quantlab signals</code>（或 <code>refresh</code>）。`;
      return;
    }
    unavail.classList.add("hidden");
    body.classList.remove("hidden");
    const u = signalsData.universe || {};
    const cfg = signalsData.config || {};
    const th = cfg.thresholds || {};
    $("sig-subtitle").textContent =
      `日线 K 线 + 多指标加权买卖点（${signalsData.version || "signal-v1"}）· 信号日 ${signalsData.trade_date || "—"} · 规则打分，非投资建议`;
    $("sig-head-chips").innerHTML = [
      `<span class="chip accent">扫描 <b>${esc(u.scanned_stocks || "—")}</b> 只</span>`,
      `<span class="chip">阈值 <b>强买≥${esc(th.strong_buy)} / 买≥${esc(th.buy)} / 卖≤${esc(th.sell)} / 强卖≤${esc(th.strong_sell)}</b></span>`,
      `<span class="chip">基准 <b>${esc(u.benchmark || "沪深300")}</b></span>`,
      `<span class="chip">观察池 <b>${(signalsData.watchlist || []).length}</b> 只</span>`,
    ].join("");
    const tiers = (signalsData.global || {}).tiers || {};
    const getHit = (tier, period, h) => ((((tiers[tier] || {})[period] || {})[String(h)] || {}).hit_rate);
    const cnt = u.label_counts || {};
    const cards = [
      { label: "最新强买 / 买 / 卖 / 强卖", value: `${cnt["强买"] || 0} / ${cnt["买"] || 0} / ${cnt["卖"] || 0} / ${cnt["强卖"] || 0}`, note: `观望 ${cnt["观望"] || 0} 只 · 最新交易日 ${signalsData.trade_date || "—"}` },
      { label: "强买 5日历史命中率（全样本）", value: sigPct(getHit("strong_buy", "full", 5)), note: `后段(2023起) ${sigPct(getHit("strong_buy", "out_of_sample", 5))} · 看多命中=超额>0` },
      { label: "买点 5日历史命中率（全样本）", value: sigPct(getHit("buy", "full", 5)), note: `后段 ${sigPct(getHit("buy", "out_of_sample", 5))} · 10日 ${sigPct(getHit("buy", "full", 10))}` },
      { label: "卖点 5日看空命中率（全样本）", value: sigPct(getHit("sell", "full", 5)), note: `后段 ${sigPct(getHit("sell", "out_of_sample", 5))} · 看空命中=超额<0` },
      { label: "观察池 / K线窗口", value: `${(signalsData.watchlist || []).length} 只 / ${(signalsData.dates || []).length} 日`, note: `${(signalsData.dates || [])[0] || "—"} ~ ${(signalsData.dates || []).slice(-1)[0] || "—"} · 未含 5m` },
    ];
    $("sig-summary").innerHTML = cards.map((c) => `
      <div class="sum-card">
        <div class="sum-label">${esc(c.label)}</div>
        <div class="sum-value">${esc(c.value)}</div>
        <div class="sum-note">${esc(c.note)}</div>
      </div>`).join("");
    const all = sigStocks();
    if (!sigState.code || !(signalsData.stocks || {})[sigState.code]) {
      const sb = all.find((x) => x.lab === 2);
      sigState.code = sb ? sb.c : (all[0] ? all[0].c : null);
    }
    sigPopulateSelect();
    renderSigStock();
    renderSigGlobal();
    $("sig-notes").innerHTML = (signalsData.notes || []).map((n) => `<p>· ${esc(n)}</p>`).join("");
    const defRows = (signalsData.indicators || []).map((x) => `<tr>
      <td>${x.side === "buy" ? '<span class="sig-badge sig-buy">买入侧</span>' : '<span class="sig-badge sig-sell">卖出侧</span>'}</td>
      <td><span class="fw-name">${esc(x.label)}</span><span class="fw-key">${esc(x.key)}</span></td>
      <td class="num">${fmt(x.weight, 1)}</td>
      <td style="white-space:normal;min-width:280px">${esc(x.formula || "")}</td>
      <td style="white-space:normal;min-width:220px">${esc(x.description || "")}</td>
    </tr>`).join("");
    $("sig-def-table").innerHTML = `<thead><tr><th>侧</th><th>指标</th><th class="num">权重</th><th>公式 / 口径</th><th>说明</th></tr></thead><tbody>${defRows}</tbody>`;
  }

  function openStockKline(code) {
    activateTab("tab-3", true);
    if (!signalsData || !signalsData.available) return;
    const map = signalsData.stocks || {};
    if (map[code]) {
      sigState.code = code;
      sigState.search = "";
      if ($("sig-search")) $("sig-search").value = "";
      sigPopulateSelect();
      renderSigStock();
    } else {
      sigState.code = null;
      $("sig-stock-note").textContent = "该标的未在 K 线导出观察池中";
      $("sig-stock-head").innerHTML = `<div class="notice">${esc(code)} 未在 K 线导出观察池中（当前共 ${sigStocks().length} 只：各池头部 + 近期多空信号股）。请在上方观察池选择其他标的；全部标的综合分可在「01 选股打分」查看。</div>`;
      $("sig-kline").innerHTML = "";
      $("sig-own-table").innerHTML = "";
      $("sig-recent-table").innerHTML = "";
      $("sig-buy-ind").innerHTML = "";
      $("sig-sell-ind").innerHTML = "";
    }
  }

  $("sig-stock-select").addEventListener("change", (e) => { sigState.code = e.target.value; renderSigStock(); });
  $("sig-search").addEventListener("input", (e) => {
    sigState.search = e.target.value;
    const arr = sigFilteredStocks();
    if (arr.length && !arr.some((d) => d.c === sigState.code)) sigState.code = arr[0].c;
    sigPopulateSelect();
    renderSigStock();
  });
  $("sig-range-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-sig-range]");
    if (!btn) return;
    sigState.range = Number(btn.dataset.sigRange);
    document.querySelectorAll("#sig-range-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    renderSigStock();
  });
  $("sig-period-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-sig-period]");
    if (!btn) return;
    sigState.period = btn.dataset.sigPeriod;
    document.querySelectorAll("#sig-period-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
    renderSigGlobal();
  });

  // ================= Tab 06 离线模拟盘（浏览器本地） =================
  const paperData = DATA.paper || { available: false, reason: "尚未生成模拟盘数据" };
  const PAPER_STORAGE_KEY = "quantlab.paper.v1";
  const paperUI = {
    market: null,
    store: null,
    storageOk: true,
    form: { code: null, side: "buy", orderType: "market", price: "", qty: "100" },
  };

  const moneyFmt = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    return "¥" + Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };
  const moneySignedFmt = (v) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    return (n > 0 ? "+" : n < 0 ? "-" : "") + "¥" + Math.abs(n).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  };
  const ratioPctFmt = (v, d = 2) => (v == null || Number.isNaN(Number(v)) ? "—" : (Number(v) * 100).toFixed(d) + "%");
  const ratioSignedPctFmt = (v, d = 2) => {
    if (v == null || Number.isNaN(Number(v))) return "—";
    const n = Number(v) * 100;
    return (n > 0 ? "+" : "") + n.toFixed(d) + "%";
  };
  const paperCls = (v) => (v == null || Number.isNaN(Number(v)) ? "" : Number(v) > 0 ? "up" : Number(v) < 0 ? "down" : "");

  function paperSave() {
    if (!paperUI.store) return;
    try {
      localStorage.setItem(PAPER_STORAGE_KEY, JSON.stringify(paperUI.store));
      paperUI.storageOk = true;
    } catch (e) {
      paperUI.storageOk = false;
    }
  }

  function paperLoad() {
    let st = null;
    try {
      const raw = localStorage.getItem(PAPER_STORAGE_KEY);
      if (raw) st = JSON.parse(raw);
    } catch (e) {
      paperUI.storageOk = false;
    }
    if (!st || typeof st !== "object" || !st.accounts || typeof st.accounts !== "object") {
      st = { version: window.PaperEngine.VERSION, activeAccount: "默认模拟账户", accounts: {} };
    }
    const names = Object.keys(st.accounts);
    if (!names.length) {
      const name = "默认模拟账户";
      st.accounts[name] = window.PaperEngine.createAccount(name, paperUI.market, paperUI.market.config);
      st.activeAccount = name;
    } else if (!st.activeAccount || !st.accounts[st.activeAccount]) {
      st.activeAccount = names[0];
    }
    paperUI.store = st;
  }

  function paperAcct() {
    return paperUI.store && paperUI.store.accounts ? paperUI.store.accounts[paperUI.store.activeAccount] : null;
  }

  function paperSync() {
    const acc = paperAcct();
    if (!acc || !paperUI.market) return;
    const res = window.PaperEngine.syncAccount(acc, paperUI.market, paperUI.market.config);
    if (res.changed) paperSave();
  }

  function paperShowNotice(kind, text) {
    const el = $("paper-order-msg");
    if (!el) return;
    if (!text) {
      el.classList.add("hidden");
      el.innerHTML = "";
      return;
    }
    el.className = "notice " + (kind === "error" ? "danger" : kind === "ok" ? "ok" : "");
    el.innerHTML = esc(text);
    el.classList.remove("hidden");
  }

  function renderPaperHead() {
    const m = paperUI.market;
    const cfg = m.config;
    $("paper-subtitle").textContent =
      `离线模拟 · 不接券商/实盘 · 账户与委托只保存在当前浏览器本地（localStorage）· 数据日 ${m.trade_date || "—"} · 初始资金 ${moneyFmt(cfg.initial_capital)}`;
    $("paper-head-chips").innerHTML = [
      `<span class="chip accent">数据日 <b>${esc(m.trade_date || "—")}</b></span>`,
      `<span class="chip">模拟池 <b>${m.universe.length}</b> 只</span>`,
      `<span class="chip">T+1 · 整手 ${cfg.lot_size} 股</span>`,
      `<span class="chip">${paperUI.storageOk ? "本地 localStorage 保存" : "本地存储不可用，仅当前页面"}</span>`,
    ].join("");
  }

  function renderPaperRules() {
    const cfg = paperUI.market.config;
    const lp = cfg.limit_pct || {};
    const items = [
      ["佣金", `万 ${(cfg.commission_rate * 10000).toFixed(1)}，最低 ${moneyFmt(cfg.min_commission)}（双向）`],
      ["印花税", `${(cfg.stamp_duty * 100).toFixed(2)}%（仅卖出股票，ETF 免）`],
      ["过户费", `${(cfg.transfer_fee * 100).toFixed(3)}%（双向）`],
      ["滑点", `${(cfg.slippage * 100).toFixed(1)}%/边（市价买上浮/卖下浮；限价单成交不超限价）`],
      ["整手", `买入须 ${cfg.lot_size} 股整数倍；一手金额 > 总资产 ${(cfg.max_lot_pct_of_asset * 100).toFixed(0)}% 不可买`],
      ["仓位", `单票市值 ≤ 总资产 ${(cfg.max_single_position_pct * 100).toFixed(0)}%（买入与成交时复核）`],
      ["涨跌停", `主板/ETF ${(Number(lp.main || 0.1) * 100).toFixed(0)}% · 创业板 ${(Number(lp.chinext || 0.2) * 100).toFixed(0)}%（前复权近似，容差 0.3 个百分点）`],
      ["T+1", "当日买入股份次日才可卖出；限价卖单可当日挂、次日撮合"],
    ];
    $("paper-rules").innerHTML = items.map(([k, v]) => `<div class="paper-rule"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
  }

  function renderPaperAccounts() {
    const sel = $("paper-account-select");
    const names = Object.keys(paperUI.store.accounts);
    sel.innerHTML = names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
    sel.value = paperUI.store.activeAccount;
  }

  function paperInitStockOptions() {
    const m = paperUI.market;
    $("paper-stock-select").innerHTML = m.universe.map((u) =>
      `<option value="${esc(u.c)}">${esc(u.n)}（${esc(u.c)}）${u.p === "etf" ? " · ETF" : u.p === "chinext" ? " · 创业板" : ""}</option>`
    ).join("");
  }

  function renderPaperQuote() {
    const m = paperUI.market;
    const code = paperUI.form.code;
    const q = window.PaperEngine.quoteOf(m, code);
    const box = $("paper-quote");
    if (!q) {
      box.innerHTML = '<div class="notice">未找到该标的行情数据。</div>';
      return;
    }
    const acc = paperAcct();
    const pos = acc ? acc.positions[code] : null;
    const sellable = pos ? Math.max(0, pos.qty - (pos.frozen_qty || 0) - (pos.unavailable_qty || 0)) : 0;
    const sum = acc ? window.PaperEngine.summary(acc, m, m.config) : null;
    const total = sum ? sum.total_assets : (acc ? acc.cash : 0);
    const pctRaw = q.pct * 100;
    const badges = [];
    if (!q.active) badges.push('<span class="sig-badge sig-watch">停牌/无当日行情</span>');
    else if (q.limitUp) badges.push('<span class="sig-badge sig-buy">收盘涨停（近似）</span>');
    else if (q.limitDown) badges.push('<span class="sig-badge sig-sell">收盘跌停（近似）</span>');
    else badges.push('<span class="sig-badge sig-watch">正常交易</span>');
    const decimals = q.pool === "etf" ? 3 : 2;
    box.innerHTML = `
      <div class="paper-quote-head">
        <div><b>${esc(q.name)}</b> <span class="sig-code">${esc(q.code)}</span> ${sigPoolTag(q.pool)} ${badges.join(" ")}</div>
      </div>
      <div class="paper-quote-price">
        <span class="paper-big-price ${pctClass(pctRaw)}">${fmt(q.price, decimals)}</span>
        <span class="${pctClass(pctRaw)}">${fmtSignedPct(pctRaw)}</span>
        <span class="muted small">最新行情日 ${esc(q.date)}${q.date !== m.trade_date ? "（非最新交易日，停牌）" : ""}</span>
      </div>
      <div class="paper-quote-grid">
        <div><span>前收（前复权）</span><b>${fmt(q.prevClose, decimals)}</b></div>
        <div><span>涨跌停幅度</span><b>±${(q.limitPct * 100).toFixed(0)}%</b></div>
        <div><span>一手（${m.config.lot_size} 股）金额</span><b>${moneyFmt(q.price * m.config.lot_size)}</b></div>
        <div><span>一手 / 当前总资产</span><b>${total > 0 ? ratioPctFmt(q.price * m.config.lot_size / total, 1) : "—"}</b></div>
        <div><span>当前持仓</span><b>${pos ? Number(pos.qty).toLocaleString("zh-CN") + " 股" : "0 股"}</b></div>
        <div><span>可卖（T+1）</span><b>${pos ? sellable.toLocaleString("zh-CN") + " 股" : "0 股"}</b></div>
        <div><span>冻结（挂卖单）</span><b>${pos ? Number(pos.frozen_qty || 0).toLocaleString("zh-CN") + " 股" : "0 股"}</b></div>
        <div><span>当日买入锁定</span><b>${pos ? Number(pos.unavailable_qty || 0).toLocaleString("zh-CN") + " 股" : "0 股"}</b></div>
      </div>`;
  }

  function renderPaperFormControls() {
    const m = paperUI.market;
    const acc = paperAcct();
    const cfg = m.config;
    const f = paperUI.form;
    if (!f.code || !m.stocks[f.code]) f.code = m.universe.length ? m.universe[0].c : null;
    $("paper-stock-select").value = f.code || "";
    $("paper-type-select").value = f.orderType;
    document.querySelectorAll("#paper-side-toggle .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.paperSide === f.side));
    $("paper-price-wrap").classList.toggle("hidden", f.orderType !== "limit");
    const pEl = $("paper-price-input");
    if (pEl.value !== String(f.price == null ? "" : f.price)) pEl.value = f.price == null ? "" : f.price;
    const qEl = $("paper-qty-input");
    if (qEl.value !== String(f.qty == null ? "" : f.qty)) qEl.value = f.qty == null ? "" : f.qty;
    const quote = window.PaperEngine.quoteOf(m, f.code);
    const limitPx = f.orderType === "limit" ? Number(f.price) : null;
    const maxQty = f.side === "buy"
      ? window.PaperEngine.maxBuyQty(acc, m, cfg, f.code, f.orderType, limitPx)
      : window.PaperEngine.maxSellQty(acc, f.code, f.orderType);
    const quick = [100, 300, 500, 1000].map((q) => `<button class="btn ghost paper-quick-btn" type="button" data-qty="${q}">${q}</button>`).join("");
    $("paper-quick-qty").innerHTML =
      quick + `<button class="btn ghost paper-quick-btn" type="button" data-qty="${maxQty}" ${maxQty > 0 ? "" : "disabled"}>最大可${f.side === "buy" ? "买" : "卖"} ${maxQty}</button>`;
    $("paper-submit").textContent = f.side === "buy" ? "提交模拟买入" : "提交模拟卖出";
    if (!quote) return;
  }

  function renderPaperEstimate() {
    const m = paperUI.market;
    const acc = paperAcct();
    const cfg = m.config;
    const f = paperUI.form;
    const box = $("paper-estimate");
    const qty = Number(f.qty);
    const limitPx = Number(f.price);
    const empty = !f.code || !Number.isFinite(qty) || qty <= 0 || (f.orderType === "limit" && !(limitPx > 0));
    if (empty) {
      box.innerHTML = '<div class="paper-est-box"><b>输入数量（限价单还需填写限价）后显示费用、资金与仓位预估</b></div>';
      return;
    }
    const pv = window.PaperEngine.previewOrder(acc, m, cfg, {
      code: f.code, side: f.side, orderType: f.orderType,
      price: f.orderType === "limit" ? limitPx : null, qty,
    });
    if (!pv.ok) {
      box.innerHTML = `<div class="paper-est-box bad"><b>${esc(pv.error)}</b></div>`;
      return;
    }
    const maxQty = f.side === "buy"
      ? window.PaperEngine.maxBuyQty(acc, m, cfg, f.code, f.orderType, f.orderType === "limit" ? limitPx : null)
      : window.PaperEngine.maxSellQty(acc, f.code, f.orderType);
    const q = pv.quote;
    const dec = q.pool === "etf" ? 3 : 2;
    box.innerHTML = `<div class="paper-est-box ok">
      <div class="paper-est-grid">
        <div><span>预估成交价</span><b>¥${fmt(pv.price, 3)}</b></div>
        <div><span>成交金额</span><b>${moneyFmt(pv.gross)}</b></div>
        <div><span>费用（佣 ${moneyFmt(pv.fees.commission)} / 印 ${moneyFmt(pv.fees.stamp)} / 过 ${moneyFmt(pv.fees.transfer)}）</span><b>${moneyFmt(pv.fees.total)}</b></div>
        <div><span>${esc(pv.label)}</span><b>${moneyFmt(pv.total)}</b></div>
      </div>
      <div class="paper-est-note">
        可用资金 ${moneyFmt(pv.availableCash)} · 最大可${f.side === "buy" ? "买" : "卖"} ${maxQty} 股 · 单票上限 ${moneyFmt(cfg.max_single_position_pct * pv.totalAsset)}${f.side === "sell" ? ` · 卖出预计已实现盈亏 ${moneySignedFmt(pv.realizedEstimate)}` : ""}
      </div>
    </div>`;
  }

  function renderPaperSummary(sum) {
    const cards = [
      { label: "总资产", value: moneyFmt(sum.total_assets), cls: paperCls(sum.total_pnl), note: `初始 ${moneyFmt(sum.initial_capital)} · 累计 ${moneySignedFmt(sum.total_pnl)}（${ratioSignedPctFmt(sum.total_pnl_pct)}）` },
      { label: "可用资金", value: moneyFmt(sum.available_cash), cls: "", note: `现金 ${moneyFmt(sum.cash)} · 挂单冻结 ${moneyFmt(sum.frozen_cash)}` },
      { label: "持仓市值", value: moneyFmt(sum.market_value), cls: "", note: `${sum.positions_count} 只持仓 · 仓位 ${ratioPctFmt(sum.total_assets > 0 ? sum.market_value / sum.total_assets : 0, 1)}` },
      { label: "浮动盈亏", value: moneySignedFmt(sum.unrealized_pnl), cls: paperCls(sum.unrealized_pnl), note: `已实现 ${moneySignedFmt(sum.realized_pnl)} · 手续费合计 ${moneyFmt(sum.fees_total)}` },
      { label: "当日盈亏", value: sum.day_pnl == null ? "—" : moneySignedFmt(sum.day_pnl), cls: paperCls(sum.day_pnl), note: `最新交易日 ${sum.latest_date || "—"} · 待撮合 ${sum.pending_count} 笔 · 成交 ${sum.trades_count} 笔` },
    ];
    $("paper-summary").innerHTML = cards.map((c) => `
      <div class="sum-card">
        <div class="sum-label">${esc(c.label)}</div>
        <div class="sum-value ${c.cls}">${esc(c.value)}</div>
        <div class="sum-note">${esc(c.note)}</div>
      </div>`).join("");
  }

  function renderPaperPositions(sum) {
    const rows = sum.positions || [];
    if (!rows.length) {
      $("paper-positions-table").innerHTML = `<thead><tr><th>标的</th><th class="num">持仓</th><th class="num">可卖(T+1)</th><th class="num">成本价</th><th class="num">现价</th><th class="num">市值</th><th class="num">浮动盈亏</th><th class="num">仓位</th><th>操作</th></tr></thead>
        <tbody><tr><td colspan="9" class="muted">暂无持仓。请在上方选择标的与数量提交模拟买单（仅模拟演练，不构成投资建议）。</td></tr></tbody>`;
      $("paper-positions-note").textContent = "暂无持仓 · T+1 当日买入次日可卖 · 现价取最新交易日收盘（停牌用最后可得收盘）";
      return;
    }
    const body = rows.map((p) => {
      const pool = (paperUI.market.stocks[p.code] || {}).p || "main";
      const sellable = p.sellable_now || 0;
      const lockSub = p.unavailable_qty > 0 ? `<span class="cell-sub">当日买入锁定 ${Number(p.unavailable_qty).toLocaleString("zh-CN")}</span>` : "";
      const frozenSub = p.frozen_qty > 0 ? `<span class="cell-sub">挂单冻结 ${Number(p.frozen_qty).toLocaleString("zh-CN")}</span>` : "";
      return `<tr data-stock-detail="${esc(p.code)}" data-stock-name="${esc(p.name)}" title="点击查看 ${esc(p.name)} 详情与 K 线">
        <td><div class="stock-cell"><span class="nm">${esc(p.name)}</span><span class="cd">${esc(p.code)}</span> ${sigPoolTag(pool)}</div></td>
        <td class="num">${Number(p.qty).toLocaleString("zh-CN")}</td>
        <td class="num">${Number(sellable).toLocaleString("zh-CN")}${lockSub}</td>
        <td class="num">${fmt(p.avg_cost, 4)}</td>
        <td class="num">${fmt(p.price, 3)}</td>
        <td class="num">${moneyFmt(p.market_value)}</td>
        <td class="num ${paperCls(p.pnl)}">${moneySignedFmt(p.pnl)}</td>
        <td class="num ${paperCls(p.pnl_pct)}">${ratioSignedPctFmt(p.pnl_pct)}</td>
        <td class="num">${ratioPctFmt(p.weight, 1)}</td>
        <td class="paper-actions">
          <button class="btn ghost paper-mini-btn paper-pos-btn" type="button" data-code="${esc(p.code)}" data-side="buy">买</button>
          <button class="btn ghost paper-mini-btn paper-pos-btn" type="button" data-code="${esc(p.code)}" data-side="sell" ${sellable > 0 ? "" : "disabled title=\"T+1 或挂单冻结中，暂无可卖数量\""}>卖</button>
          ${frozenSub}
        </td>
      </tr>`;
    }).join("");
    $("paper-positions-table").innerHTML = `<thead><tr><th>标的</th><th class="num">持仓(股)</th><th class="num">可卖(T+1)</th><th class="num">成本价</th><th class="num">现价</th><th class="num">市值</th><th class="num">浮动盈亏</th><th class="num">盈亏%</th><th class="num">仓位</th><th>操作</th></tr></thead><tbody>${body}</tbody>`;
    $("paper-positions-note").textContent =
      `持仓 ${rows.length} 只 · 成本价含买入费用 · 现价取最新交易日收盘（停牌用最后可得收盘） · 可卖数量已扣除 T+1 锁定与挂单冻结 · 单票上限 ${(paperUI.market.config.max_single_position_pct * 100).toFixed(0)}%`;
  }

  function renderPaperOrders(acc) {
    const orders = (acc.orders || []).slice().sort((a, b) => b.id - a.id);
    const stLabel = { pending: "待成交", filled: "已成交", rejected: "已拒绝", expired: "已失效", cancelled: "已撤单" };
    if (!orders.length) {
      $("paper-orders-table").innerHTML = `<thead><tr><th>委托时间</th><th>标的</th><th>方向</th><th>类型</th><th class="num">委托价</th><th class="num">数量</th><th>状态</th><th>成交价 / 说明</th><th>操作</th></tr></thead>
        <tbody><tr><td colspan="9" class="muted">暂无委托记录。</td></tr></tbody>`;
      $("paper-orders-note").textContent = "限价单在下一交易日K线更新后自动撮合：触及限价成交，未触及自动失效；停牌/开盘涨跌停拒绝并解冻资金或股份；当日有效。";
      return;
    }
    const body = orders.map((o) => {
      const sideTxt = o.side === "buy" ? '<span class="sig-badge sig-buy">买入</span>' : '<span class="sig-badge sig-sell">卖出</span>';
      const typeTxt = o.order_type === "limit" ? "限价" : "市价";
      const priceTxt = o.order_type === "limit" ? fmt(o.price, 3) : "市价";
      const fillTxt = o.status === "filled"
        ? `¥${fmt(o.fill_price, 3)} · ${esc(o.fill_date || "")}`
        : esc(o.reason || (o.status === "pending" ? "等待下一交易日撮合" : "—"));
      return `<tr data-stock-detail="${esc(o.code)}" data-stock-name="${esc(o.name || "")}" title="点击查看 ${esc(o.name || o.code)} 详情与 K 线">
        <td>${esc(o.submit_at || o.submit_date || "—")}</td>
        <td><span class="nm">${esc(o.name || "")}</span><span class="cd">${esc(o.code)}</span></td>
        <td>${sideTxt}</td>
        <td>${typeTxt}</td>
        <td class="num">${priceTxt}</td>
        <td class="num">${Number(o.qty).toLocaleString("zh-CN")}</td>
        <td><span class="paper-status st-${esc(o.status)}">${esc(stLabel[o.status] || o.status)}</span></td>
        <td class="paper-reason">${fillTxt}</td>
        <td>${o.status === "pending" ? `<button class="btn ghost paper-mini-btn paper-cancel-btn" type="button" data-order-id="${o.id}">撤单</button>` : "—"}</td>
      </tr>`;
    }).join("");
    $("paper-orders-table").innerHTML = `<thead><tr><th>委托时间</th><th>标的</th><th>方向</th><th>类型</th><th class="num">委托价</th><th class="num">数量</th><th>状态</th><th>成交价 / 说明</th><th>操作</th></tr></thead><tbody>${body}</tbody>`;
    $("paper-orders-note").textContent =
      `共 ${orders.length} 笔（待成交 ${orders.filter((o) => o.status === "pending").length} 笔）· 限价单下一交易日有效；市价单即时按最新收盘模拟；拒绝/失效原因见说明列。`;
  }

  function renderPaperTrades(acc) {
    const trades = (acc.trades || []).slice().sort((a, b) => b.id - a.id);
    if (!trades.length) {
      $("paper-trades-table").innerHTML = `<thead><tr><th>成交时间</th><th>标的</th><th>方向</th><th>类型</th><th class="num">数量</th><th class="num">成交价</th><th class="num">成交额</th><th class="num">费用</th><th class="num">现金变动</th><th class="num">已实现盈亏</th></tr></thead>
        <tbody><tr><td colspan="10" class="muted">暂无成交记录。提交模拟委托后，成交会写入交易日志（不接券商、不产生真实委托）。</td></tr></tbody>`;
      $("paper-trades-note").textContent = "交易日志只记录本浏览器模拟成交；费用 = 佣金 + 印花税（卖股票） + 过户费；已实现盈亏仅卖出成交有值（含买卖费用）。";
      return;
    }
    const body = trades.map((t) => {
      const sideTxt = t.side === "buy" ? '<span class="sig-badge sig-buy">买入</span>' : '<span class="sig-badge sig-sell">卖出</span>';
      const feeTitle = `佣金 ${fmt(t.commission, 2)} + 印花税 ${fmt(t.stamp, 2)} + 过户费 ${fmt(t.transfer, 2)}`;
      const tstamp = t.date ? `${t.date}${t.time && t.time.length >= 19 ? " " + t.time.slice(11) : ""}` : (t.time || "—");
      return `<tr data-stock-detail="${esc(t.code)}" data-stock-name="${esc(t.name || "")}" title="点击查看 ${esc(t.name || t.code)} 详情与 K 线">
        <td>${esc(tstamp)}</td>
        <td><span class="nm">${esc(t.name || "")}</span><span class="cd">${esc(t.code)}</span></td>
        <td>${sideTxt}</td>
        <td>${t.order_type === "limit" ? "限价" : "市价"}</td>
        <td class="num">${Number(t.qty).toLocaleString("zh-CN")}</td>
        <td class="num">${fmt(t.price, 3)}</td>
        <td class="num">${moneyFmt(t.gross)}</td>
        <td class="num" title="${esc(feeTitle)}">${moneyFmt(t.fee)}</td>
        <td class="num ${paperCls(t.cash_change)}">${moneySignedFmt(t.cash_change)}</td>
        <td class="num ${paperCls(t.realized_pnl)}">${t.realized_pnl == null ? "—" : moneySignedFmt(t.realized_pnl)}</td>
      </tr>`;
    }).join("");
    $("paper-trades-table").innerHTML = `<thead><tr><th>成交时间</th><th>标的</th><th>方向</th><th>类型</th><th class="num">数量</th><th class="num">成交价</th><th class="num">成交额</th><th class="num">费用</th><th class="num">现金变动</th><th class="num">已实现盈亏</th></tr></thead><tbody>${body}</tbody>`;
    $("paper-trades-note").textContent =
      `共 ${trades.length} 笔成交 · 累计费用 ${moneyFmt(trades.reduce((a, t) => a + (Number(t.fee) || 0), 0))} · 鼠标悬停“费用”可见佣金/印花税/过户费明细。`;
  }

  function paperCurveSvg(acc) {
    const pts = (acc.equity || []).filter((e) => e && Number(e.total) > 0);
    const W = 900, H = 250;
    if (!pts.length) return `<text x="${W / 2}" y="${H / 2}" text-anchor="middle" class="bt-axis-text">暂无净值数据</text>`;
    const cfg = paperUI.market.config;
    const init = Number(acc.initial_capital) || cfg.initial_capital;
    const dates = paperUI.market.dates || [];
    const bench = paperUI.market.benchmark || [];
    const bmap = new Map(dates.map((d, i) => [d, bench[i]]));
    let baseBench = null;
    for (const p of pts) {
      const b = bmap.get(p.date);
      if (b != null && b > 0) { baseBench = b; break; }
    }
    const series = pts.map((p) => {
      const b = bmap.get(p.date);
      return {
        date: p.date,
        s: Number(p.total) / init,
        b: baseBench && b != null && b > 0 ? b / baseBench : null,
      };
    });
    const vals = [];
    series.forEach((x) => { vals.push(x.s); if (x.b != null) vals.push(x.b); });
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (!Number.isFinite(lo) || !Number.isFinite(hi)) return "";
    if (hi - lo < 1e-6) { hi += 0.01; lo -= 0.01; }
    const padV = (hi - lo) * 0.08;
    lo -= padV; hi += padV;
    const padL = 56, padR = 14, padT = 14, padB = 28;
    const n = series.length;
    const xAt = (i) => (n === 1 ? (padL + W - padR) / 2 : padL + (i / (n - 1)) * (W - padL - padR));
    const yAt = (v) => padT + (hi - v) / (hi - lo) * (H - padT - padB);
    let out = "";
    for (let g = 0; g <= 4; g += 1) {
      const val = hi - (hi - lo) * g / 4;
      const y = yAt(val);
      out += `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" class="bt-grid-line"/>`;
      out += `<text x="${padL - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" class="bt-axis-text">${val.toFixed(3)}</text>`;
    }
    const ticks = n === 1 ? [0] : Array.from(new Set([0, Math.floor((n - 1) / 2), n - 1]));
    ticks.forEach((i, k) => {
      const anchor = n === 1 ? "middle" : k === 0 ? "start" : k === ticks.length - 1 ? "end" : "middle";
      out += `<text x="${xAt(i).toFixed(1)}" y="${H - 8}" text-anchor="${anchor}" class="bt-axis-text">${esc(series[i].date)}</text>`;
    });
    // 基准线（分段处理缺失）
    let seg = "", segs = [];
    series.forEach((x, i) => {
      if (x.b == null) { if (seg) { segs.push(seg); seg = ""; } return; }
      seg += `${seg ? "L" : "M"}${xAt(i).toFixed(1)},${yAt(x.b).toFixed(1)}`;
    });
    if (seg) segs.push(seg);
    if (segs.length) out += `<path d="${segs.join(" ")}" class="bt-line-bench"/>`;
    out += `<polyline class="bt-line-strategy" points="${series.map((x, i) => `${xAt(i).toFixed(1)},${yAt(x.s).toFixed(1)}`).join(" ")}"/>`;
    const last = series[series.length - 1];
    out += `<circle cx="${xAt(n - 1).toFixed(1)}" cy="${yAt(last.s).toFixed(1)}" r="3" class="bt-dot-strategy"/>`;
    return out;
  }

  function renderPaperCurve(acc, sum) {
    const pts = (acc.equity || []).filter((e) => e && Number(e.total) > 0);
    $("paper-curve-svg").innerHTML = paperCurveSvg(acc);
    const first = pts.length ? pts[0].date : "—";
    const last = pts.length ? pts[pts.length - 1].date : "—";
    const hasBench = (paperUI.market.benchmark || []).some((x) => x != null && x > 0);
    $("paper-curve-note").textContent =
      `起始 ${first} ~ ${last} · ${pts.length} 个交易日 · 初始资金 ${moneyFmt(sum.initial_capital)} · 最新总资产 ${moneyFmt(sum.total_assets)}` +
      (pts.length <= 1 ? " · 目前仅 1 个交易日，后续数据更新后自动追加新交易日净值" : "") +
      (hasBench ? " · 基准：沪深300（同起点归一）" : " · 基准数据缺失");
  }

  function renderPaperAll() {
    if (!paperUI.market || !paperUI.store) return;
    paperSync();
    const m = paperUI.market;
    const acc = paperAcct();
    const sum = window.PaperEngine.summary(acc, m, m.config);
    renderPaperHead();
    renderPaperRules();
    renderPaperAccounts();
    renderPaperQuote();
    renderPaperFormControls();
    renderPaperEstimate();
    renderPaperSummary(sum);
    renderPaperPositions(sum);
    renderPaperOrders(acc);
    renderPaperTrades(acc);
    renderPaperCurve(acc, sum);
    $("paper-notes").innerHTML = (paperData.notes || []).map((n) => `<p>· ${esc(n)}</p>`).join("");
  }

  function renderPaper() {
    const unavail = $("paper-unavailable");
    const body = $("paper-body");
    if (!paperData || !paperData.available || !window.PaperEngine) {
      body.classList.add("hidden");
      unavail.classList.remove("hidden");
      $("paper-subtitle").textContent = "模拟盘数据尚未生成";
      $("paper-head-chips").innerHTML = "";
      unavail.innerHTML = `<b>离线模拟盘暂不可用</b>：${esc((paperData && paperData.reason) || "未找到模拟盘数据")}。请在项目目录运行 <code>python -m quantlab build-web</code>（或 refresh）重新生成页面数据；并确认已加载 <code>web/assets/paper.js</code>。`;
      return;
    }
    if (!paperUI.market) {
      const m = window.PaperEngine.buildMarket(paperData, signalsData, paperData.config || {});
      if (!m.universe.length) {
        body.classList.add("hidden");
        unavail.classList.remove("hidden");
        unavail.innerHTML = "<b>模拟盘标的池为空</b>：请检查 <code>config/paper_universe.json</code> 与本地日线库，然后重新运行 <code>python -m quantlab build-web</code>。";
        return;
      }
      paperUI.market = m;
      paperLoad();
      paperInitStockOptions();
      if (!paperUI.form.code || !m.stocks[paperUI.form.code]) paperUI.form.code = m.universe[0].c;
      // 首次渲染不自动写入（localStorage 不可用时仍可在内存中演练）
      const res = window.PaperEngine.syncAccount(paperAcct(), m, m.config);
      if (res.changed) paperSave();
      else if (paperUI.storageOk) paperSave();
    }
    unavail.classList.add("hidden");
    body.classList.remove("hidden");
    renderPaperAll();
  }

  // 模拟盘事件
  $("paper-account-select").addEventListener("change", (e) => {
    paperUI.store.activeAccount = e.target.value;
    paperSync();
    paperSave();
    renderPaperAll();
    paperShowNotice("", "");
  });
  $("paper-new-account").addEventListener("click", () => {
    if (!paperUI.store) return;
    const n = Object.keys(paperUI.store.accounts).length + 1;
    const cfg = paperUI.market.config;
    const name = (window.prompt(`新建模拟账户名称（初始资金按配置 ${moneyFmt(cfg.initial_capital)}）`, `模拟账户${n}`) || "").trim();
    if (!name) return;
    if (paperUI.store.accounts[name]) {
      paperShowNotice("error", "账户名已存在，请换一个名称。");
      return;
    }
    paperUI.store.accounts[name] = window.PaperEngine.createAccount(name, paperUI.market, cfg);
    paperUI.store.activeAccount = name;
    paperSave();
    renderPaperAll();
    paperShowNotice("ok", `已新建模拟账户「${name}」，初始资金 ${moneyFmt(cfg.initial_capital)}（仅保存在本浏览器）。`);
  });
  $("paper-reset-account").addEventListener("click", () => {
    const acc = paperAcct();
    if (!acc) return;
    const cfg = paperUI.market.config;
    if (!window.confirm(`确认重置「${acc.name}」？将清空该账户持仓、委托、成交与净值曲线，恢复初始资金 ${moneyFmt(cfg.initial_capital)}。此操作不可撤销（可先导出备份）。`)) return;
    const name = paperUI.store.activeAccount;
    paperUI.store.accounts[name] = window.PaperEngine.createAccount(name, paperUI.market, cfg);
    paperSave();
    renderPaperAll();
    paperShowNotice("ok", `已重置模拟账户「${name}」。`);
  });
  $("paper-export").addEventListener("click", () => {
    if (!paperUI.store) return;
    const payload = {
      app: "quantlab", type: "paper-state", version: window.PaperEngine.VERSION,
      exported_at: new Date().toISOString(), state: paperUI.store,
    };
    try {
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, "");
      a.href = url;
      a.download = `quantlab-paper-${stamp}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1500);
      paperShowNotice("ok", "模拟账户已导出为 JSON 备份（仅保存在你的设备）。");
    } catch (err) {
      paperShowNotice("error", "导出失败：" + (err && err.message ? err.message : "浏览器不支持"));
    }
  });
  $("paper-import-btn").addEventListener("click", () => $("paper-import-file").click());
  $("paper-import-file").addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      try {
        const parsed = JSON.parse(String(reader.result || ""));
        const st = parsed && parsed.state ? parsed.state : parsed;
        if (!st || typeof st !== "object" || !st.accounts || typeof st.accounts !== "object" || !Object.keys(st.accounts).length) {
          throw new Error("缺少 accounts 字段");
        }
        if (!window.confirm("导入将覆盖当前浏览器中的全部模拟账户（不会上传服务器），继续？")) return;
        paperUI.store = st;
        if (!paperUI.store.activeAccount || !paperUI.store.accounts[paperUI.store.activeAccount]) {
          paperUI.store.activeAccount = Object.keys(paperUI.store.accounts)[0];
        }
        paperSave();
        renderPaperAll();
        paperShowNotice("ok", "已导入模拟账户备份。");
      } catch (err) {
        paperShowNotice("error", "导入失败：文件不是有效的模拟盘备份 JSON（" + (err && err.message ? err.message : "解析错误") + "）");
      }
    };
    reader.readAsText(file);
    e.target.value = "";
  });
  $("paper-side-toggle").addEventListener("click", (e) => {
    const btn = e.target.closest(".seg-btn[data-paper-side]");
    if (!btn) return;
    paperUI.form.side = btn.dataset.paperSide === "sell" ? "sell" : "buy";
    renderPaperFormControls();
    renderPaperEstimate();
    paperShowNotice("", "");
  });
  $("paper-stock-select").addEventListener("change", (e) => {
    paperUI.form.code = e.target.value;
    if (paperUI.form.orderType === "limit") {
      const q = window.PaperEngine.quoteOf(paperUI.market, paperUI.form.code);
      if (q) paperUI.form.price = String(q.price);
    }
    renderPaperQuote();
    renderPaperFormControls();
    renderPaperEstimate();
    paperShowNotice("", "");
  });
  $("paper-type-select").addEventListener("change", (e) => {
    paperUI.form.orderType = e.target.value === "limit" ? "limit" : "market";
    if (paperUI.form.orderType === "limit" && !(Number(paperUI.form.price) > 0)) {
      const q = window.PaperEngine.quoteOf(paperUI.market, paperUI.form.code);
      if (q) paperUI.form.price = String(q.price);
    }
    renderPaperFormControls();
    renderPaperEstimate();
    paperShowNotice("", "");
  });
  $("paper-price-input").addEventListener("input", (e) => {
    paperUI.form.price = e.target.value;
    renderPaperFormControls();
    renderPaperEstimate();
  });
  $("paper-qty-input").addEventListener("input", (e) => {
    paperUI.form.qty = e.target.value;
    renderPaperEstimate();
  });
  $("paper-quick-qty").addEventListener("click", (e) => {
    const btn = e.target.closest(".paper-quick-btn");
    if (!btn || btn.disabled) return;
    paperUI.form.qty = String(btn.dataset.qty || "");
    $("paper-qty-input").value = paperUI.form.qty;
    renderPaperEstimate();
  });
  $("paper-submit").addEventListener("click", () => {
    const m = paperUI.market;
    const acc = paperAcct();
    const f = paperUI.form;
    const res = window.PaperEngine.placeOrder(acc, m, m.config, {
      code: f.code, side: f.side, orderType: f.orderType,
      price: f.orderType === "limit" ? Number(f.price) : null,
      qty: Number(f.qty),
    });
    if (!res.ok) {
      paperShowNotice("error", res.error || "委托失败");
      return;
    }
    let msg = res.message || "委托已提交";
    if (res.trade) {
      msg += `：${res.trade.name}（${res.trade.code}）${res.trade.side === "buy" ? "买入" : "卖出"} ${Number(res.trade.qty).toLocaleString("zh-CN")} 股 @ ${moneyFmt(res.trade.price)}，费用 ${moneyFmt(res.trade.fee)}，现金变动 ${moneySignedFmt(res.trade.cash_change)}` +
        (res.trade.realized_pnl == null ? "" : `，已实现盈亏 ${moneySignedFmt(res.trade.realized_pnl)}`);
    } else if (res.order) {
      msg += `：${res.order.name}（${res.order.code}）${res.order.side === "buy" ? "买入" : "卖出"} ${Number(res.order.qty).toLocaleString("zh-CN")} 股 @ 限价 ${moneyFmt(res.order.price)}，已冻结 ${res.order.side === "buy" ? moneyFmt(res.order.frozen_amount) : Number(res.order.qty).toLocaleString("zh-CN") + " 股"}`;
    }
    f.qty = "";
    paperSave();
    renderPaperAll();
    paperShowNotice("ok", msg);
  });
  $("paper-positions-table").addEventListener("click", (e) => {
    const btn = e.target.closest(".paper-pos-btn");
    if (!btn || btn.disabled) return;
    const code = btn.dataset.code;
    const side = btn.dataset.side === "sell" ? "sell" : "buy";
    const acc = paperAcct();
    paperUI.form.code = code;
    paperUI.form.side = side;
    paperUI.form.orderType = "market";
    paperUI.form.price = "";
    if (side === "sell") {
      const maxSell = window.PaperEngine.maxSellQty(acc, code, "market");
      paperUI.form.qty = String(Math.max(100, maxSell));
    } else {
      paperUI.form.qty = "100";
    }
    $("paper-stock-select").value = code;
    renderPaperQuote();
    renderPaperFormControls();
    renderPaperEstimate();
    paperShowNotice("", "");
    $("paper-order-card").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("paper-orders-table").addEventListener("click", (e) => {
    const btn = e.target.closest(".paper-cancel-btn");
    if (!btn) return;
    const acc = paperAcct();
    const res = window.PaperEngine.cancelOrder(acc, Number(btn.dataset.orderId), paperUI.market, paperUI.market.config);
    if (!res.ok) {
      paperShowNotice("error", res.error || "撤单失败");
      return;
    }
    paperSave();
    renderPaperAll();
    paperShowNotice("ok", `已撤单：${res.order.name}（${res.order.code}）${res.order.side === "buy" ? "买入" : "卖出"} ${Number(res.order.qty).toLocaleString("zh-CN")} 股，冻结资金/股份已释放。`);
  });

  // ================= Tab 05 盘后监控 & 本地告警（非实时 / 非 AI） =================
  const monitorData = DATA.monitor || { available: false, version: "monitor-v1", candidates: [], stats: {}, notes: [] };
  const MON_KEY = "quantlab.monitor.v1";
  const Mon = window.MonitorEngine || null;
  const monUI = { scanRule: "all", scanOnlyWatch: false, scanLimit: 60, hint: "", hintType: "muted", storageOk: true };
  let monState = null;

  function monLoad() {
    let raw = null;
    try { raw = localStorage.getItem(MON_KEY); } catch (e) { monUI.storageOk = false; }
    monState = Mon ? Mon.normalizeState(raw) : null;
  }
  function monSave() {
    if (!Mon || !monState) return;
    try { localStorage.setItem(MON_KEY, JSON.stringify(monState)); } catch (e) { monUI.storageOk = false; }
  }
  function monEval() {
    if (!Mon || !monState || !monitorData.available) return { newAlerts: [], hits: [] };
    const res = Mon.evaluate(monState, monitorData);
    monState = res.state;
    monSave();
    return res;
  }
  function monCand(code) {
    return (monitorData.candidates || []).find((x) => x.c === code) || null;
  }
  function monScanList() {
    if (!Mon || !monState || !monitorData.available) return [];
    let list = Mon.marketScan(monitorData, monState.rules, monState.params);
    if (monUI.scanRule !== "all") list = list.filter((x) => x.rule === monUI.scanRule);
    if (monUI.scanOnlyWatch) {
      const set = {};
      monState.watchlist.forEach((c) => { set[c] = 1; });
      list = list.filter((x) => set[x.code]);
    }
    return list;
  }
  function monTierCell(c) {
    if (!c || !c.tier) return '<span class="muted small">—（非观察池，无买卖点）</span>';
    let s = `<span class="mon-tier t-${c.lab > 0 ? "buy" : c.lab < 0 ? "sell" : "flat"}">${esc(c.tier)}</span>`;
    if (c.chg && c.pt) s += `<span class="muted small"> ${esc(c.pt)}→</span>`;
    if (c.net != null) s += `<span class="mon-net">net ${fmt(c.net, 1)}</span>`;
    return s;
  }
  function monTags(list) {
    return (list || []).map((t) => `<span class="mon-tag">${esc(t)}</span>`).join(" ") || '<span class="muted small">—</span>';
  }

  function renderMonScan() {
    const stats = monitorData.stats || {};
    const list = monScanList();
    const shown = list.slice(0, monUI.scanLimit);
    $("mon-scan-sub").textContent =
      `候选 ${stats.candidates || 0} 只（观察池 ${stats.watch || 0} + 涨停/跌停/炸板/放量去重）· 按当前规则开关与阈值扫描最近交易日的候选快照。`;
    $("mon-scan-chips").innerHTML = [
      `<span class="chip accent">命中 <b>${list.length}</b> 条</span>`,
      `<span class="chip">候选 <b>${stats.candidates || 0}</b> 只</span>`,
    ].join("");
    if (!list.length) {
      $("mon-scan-tbody").innerHTML = `<tr><td colspan="5"><div class="notice" style="margin:0">当前规则下没有命中：可调整「告警规则与阈值」里的开关/阈值，或勾选更多规则。</div></td></tr>`;
    } else {
      $("mon-scan-tbody").innerHTML = shown.map((x) => `
        <tr data-stock-detail="${esc(x.code)}" data-stock-name="${esc(x.name)}" title="点击查看 ${esc(x.name)} 详情与 K 线">
          <td><span class="mon-rule-tag r-${esc(x.rule)}">${esc(x.rule_label)}</span></td>
          <td class="sector-name">${esc(x.name)}<span class="cd" style="color:var(--faint);font-family:var(--mono);font-size:10.5px;margin-left:5px">${esc(x.code)}</span>
            ${(x.src || []).map((s) => `<span class="mon-src">${esc(s)}</span>`).join("")}</td>
          <td class="num ${pctClass(x.pc)}">${fmtSignedPct(x.pc)}</td>
          <td>${esc(x.detail)}</td>
          <td class="hide-md">${x.tier ? esc(x.tier) : '<span class="muted small">—</span>'}${x.net == null ? "" : `<span class="mon-net">net ${fmt(x.net, 1)}</span>`}</td>
        </tr>`).join("");
    }
    $("mon-scan-count").textContent = list.length ? `显示 ${shown.length} / 命中 ${list.length} 条` : "";
    $("mon-scan-more").classList.toggle("hidden", shown.length >= list.length);
  }

  function renderMonWatch() {
    const rows = (monState ? monState.watchlist : []).map((code) => {
      const c = monCand(code);
      if (!c) {
        return `<tr data-stock-detail="${esc(code)}" title="点击查看 ${esc(code)} 详情与 K 线"><td class="sector-name">${esc(code)}</td><td colspan="4" class="muted small">不在当前候选池（观察池 109 只 + 涨停/跌停/炸板/放量异动），暂无快照数据</td>
          <td><button class="btn ghost mon-remove" type="button" data-code="${esc(code)}">移除</button></td></tr>`;
      }
      return `<tr data-stock-detail="${esc(c.c)}" data-stock-name="${esc(c.n)}" title="点击查看 ${esc(c.n)} 详情与 K 线">
        <td class="sector-name">${esc(c.n)}<span class="cd" style="color:var(--faint);font-family:var(--mono);font-size:10.5px;margin-left:5px">${esc(c.c)}</span></td>
        <td class="num ${pctClass(c.pc)}">${fmtSignedPct(c.pc)}</td>
        <td>${monTierCell(c)}</td>
        <td class="num hide-sm">${c.amr == null ? "—" : fmt(c.amr, 1) + "x"}</td>
        <td class="hide-md">${monTags(c.tags)}</td>
        <td><button class="btn ghost mon-remove" type="button" data-code="${esc(c.c)}">移除</button></td>
      </tr>`;
    });
    $("mon-watch-tbody").innerHTML = rows.length
      ? rows.join("")
      : `<tr><td colspan="6"><div class="notice" style="margin:0">还没有监控标的：在上方输入 6 位代码或名称添加，或点「加入扫描命中」一键加入今日命中的标的。</div></td></tr>`;
    $("mon-watch-count").textContent = `已监控 ${monState ? monState.watchlist.length : 0} / ${Mon ? Mon.WATCH_LIMIT : 100} 只 · 保存于本机浏览器 localStorage`;
    $("mon-watch-clear").classList.toggle("hidden", !(monState && monState.watchlist.length));
  }

  function renderMonRules() {
    if (!Mon || !monState) { $("mon-rules").innerHTML = '<p class="muted small">告警引擎未加载。</p>'; return; }
    const rules = Mon.RULE_DEFS || [];
    $("mon-rules").innerHTML = rules.map((d) => `
      <label class="mon-rule">
        <input type="checkbox" data-rule="${esc(d.key)}" ${monState.rules[d.key] ? "checked" : ""} />
        <span class="mon-rule-label">${esc(d.label)}</span>
        <span class="mon-rule-desc">${esc(d.desc)}</span>
      </label>`).join("");
    $("mon-param-ratio").value = monState.params.volume_surge_ratio;
    $("mon-param-pct").value = monState.params.pct_threshold;
  }

  function renderMonAlerts() {
    const alerts = monState ? monState.alerts : [];
    const unread = alerts.filter((a) => !a.read).length;
    $("mon-alert-sub").textContent =
      alerts.length ? `共 ${alerts.length} 条 · 未读 ${unread} 条（最多保留 ${Mon ? Mon.ALERT_LIMIT : 200} 条；同一天同一标的同一规则只记一条）` : "暂无告警记录：把标的加入监控清单后，页面会按规则生成本交易日的告警。";
    $("mon-alert-chips").innerHTML = alerts.length
      ? `<span class="chip ${unread ? "accent" : ""}">未读 <b>${unread}</b></span><span class="chip">全部 <b>${alerts.length}</b></span>`
      : "";
    $("mon-alert-tbody").innerHTML = alerts.length
      ? alerts.map((a) => `<tr>
          <td>${a.read ? '<span class="mon-read">已读</span>' : '<span class="mon-unread">未读</span>'}</td>
          <td class="mon-mono">${esc(a.date)}</td>
          <td class="sector-name">${esc(a.name)}<span class="cd" style="color:var(--faint);font-family:var(--mono);font-size:10.5px;margin-left:5px">${esc(a.code)}</span></td>
          <td><span class="mon-rule-tag r-${esc(a.rule)}">${esc(a.rule_label || a.rule)}</span></td>
          <td>${esc(a.detail)}</td>
          <td class="hide-md mon-mono">${esc((a.ts || "").replace("T", " ").slice(5, 16))}</td>
        </tr>`).join("")
      : "";
    $("mon-alert-read").disabled = !alerts.some((a) => !a.read);
    $("mon-alert-clear").disabled = !alerts.length;
  }

  function renderMonitor() {
    const stats = monitorData.stats || {};
    const noteEl = $("mon-mode-note");
    const sumEl = $("mon-summary");
    if (!monitorData.available || !monState) {
      $("mon-subtitle").textContent = "监控快照尚未生成：请运行 python -m quantlab build-web（或 refresh）后刷新页面。";
      $("mon-head-chips").innerHTML = "";
      noteEl.innerHTML = "监控数据不可用：请先运行数据刷新与构建。";
      sumEl.innerHTML = "";
      $("mon-scan-tbody").innerHTML = `<tr><td colspan="5"><div class="notice" style="margin:0">${esc(monitorData.reason || "暂无监控快照数据。")}</div></td></tr>`;
      $("mon-watch-tbody").innerHTML = `<tr><td colspan="6"><div class="notice" style="margin:0">暂无监控数据。</div></td></tr>`;
      $("mon-rules").innerHTML = "";
      $("mon-alert-tbody").innerHTML = "";
      $("mon-notes").innerHTML = "";
      return;
    }
    // 新数据日（或首次打开）才自动评估一次；同一天内由用户操作（加清单/改规则）触发评估，
    // 这样「清空告警记录」后不会在重绘时被立刻重新生成
    if (monState.last_eval_date !== monitorData.date) monEval();
    const tc = stats.tier_changes || {};
    $("mon-subtitle").textContent =
      `数据日 ${monitorData.date || "—"} · ${monitorData.mode || "盘后快照 · 非实时 · 不接 AI"} · 候选 ${stats.candidates || 0} 只（${monitorData.version || "monitor-v1"}）`;
    const todayAlerts = (monState.alerts || []).filter((a) => a.date === monitorData.date).length;
    $("mon-head-chips").innerHTML = [
      `<span class="chip">盘后快照 <b>${esc(monitorData.date || "—")}</b></span>`,
      `<span class="chip accent">今日告警 <b>${todayAlerts}</b> 条</span>`,
      `<span class="chip">${monUI.storageOk ? "本地保存" : "本地存储不可用，仅当前页"}</span>`,
    ].join("");
    noteEl.innerHTML = `<b>非实时 · 非 AI · 不推送：</b>以下为最近交易日收盘后的日线快照（涨停/炸板/放量/信号均为阈值估算或日线规则）；规则在你的浏览器本地评估，监控清单与告警记录只存在本机 localStorage（<code>${MON_KEY}</code>），不上传、不写库。AI 研判仍为后续预留，不自动调参。`;

    sumEl.innerHTML = [
      `<div class="sum-card"><div class="sum-label">涨停(估)</div><div class="sum-value up">${stats.limit_up || 0}</div><div class="sum-note">最高 ${stats.max_streak || 0} 板（估算）</div></div>`,
      `<div class="sum-card"><div class="sum-label">炸板(估)</div><div class="sum-value">${stats.broken || 0}</div><div class="sum-note">盘中触涨停未封板</div></div>`,
      `<div class="sum-card"><div class="sum-label">放量异动</div><div class="sum-value accent">${stats.surge || 0}</div><div class="sum-note">成交额/20日均额 ≥ ${fmt(stats.surge_threshold, 1)}x</div></div>`,
      `<div class="sum-card"><div class="sum-label">观察池信号变化</div><div class="sum-value">${(tc.new_buy || 0) + (tc.new_sell || 0)}</div><div class="sum-note">转强 ${tc.new_buy || 0} · 转弱 ${tc.new_sell || 0}（共 ${stats.watch || 0} 只）</div></div>`,
      `<div class="sum-card"><div class="sum-label">我的监控</div><div class="sum-value">${monState.watchlist.length}</div><div class="sum-note">未读告警 ${monState.alerts.filter((a) => !a.read).length} 条</div></div>`,
    ].join("");

    // 规则下拉
    const defs = Mon.RULE_DEFS || [];
    $("mon-scan-rule").innerHTML = `<option value="all">全部规则</option>` +
      defs.map((d) => `<option value="${esc(d.key)}">${esc(d.label)}</option>`).join("");
    $("mon-scan-rule").value = monUI.scanRule;
    $("mon-scan-only-watch").checked = monUI.scanOnlyWatch;

    renderMonScan();
    renderMonWatch();
    renderMonRules();
    renderMonAlerts();
    $("mon-add-hint").innerHTML = monUI.hint ? `<span class="${monUI.hintType === "error" ? "mon-err" : "muted"}">${esc(monUI.hint)}</span>` : "";
    const notes = monitorData.notes || [];
    $("mon-notes").innerHTML = notes.length ? `<p><b>口径说明</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";
  }

  function monSetHint(msg, type) {
    monUI.hint = msg || "";
    monUI.hintType = type || "muted";
    $("mon-add-hint").innerHTML = monUI.hint ? `<span class="${monUI.hintType === "error" ? "mon-err" : "muted"}">${esc(monUI.hint)}</span>` : "";
  }

  function monAddByInput() {
    if (!Mon || !monState) return;
    const q = ($("mon-add-input").value || "").trim();
    if (!q) { monSetHint("请输入 6 位代码或名称", "error"); return; }
    const cands = monitorData.candidates || [];
    let code = null; let msg = "";
    if (/^\d{6}$/.test(q)) {
      const c = monCand(q);
      if (!c) { monSetHint("代码 " + q + " 不在当前候选池（观察池 109 只 + 涨停/跌停/炸板/放量异动），暂无法监控", "error"); return; }
      code = q;
    } else {
      const hits = cands.filter((x) => String(x.n || "").indexOf(q) >= 0);
      if (!hits.length) { monSetHint("候选池中未找到名称包含「" + q + "」的标的", "error"); return; }
      code = hits[0].c;
      msg = hits.length > 1 ? `匹配 ${hits.length} 只，已选第一只：${hits[0].n}（${hits[0].c}）；更精确可输入完整名称或代码` : "";
    }
    const res = Mon.addWatch(monState, code);
    if (!res.added) { monSetHint(res.error || "添加失败", "error"); return; }
    monState = res.state;
    monSave();
    monEval();
    $("mon-add-input").value = "";
    monUI.hint = "";
    renderMonitor();
    const c = monCand(code);
    const hitN = monState.alerts.filter((a) => a.date === monitorData.date && a.code === code).length;
    monSetHint(`已加入监控：${c ? c.n + "（" + code + "）" : code}` + (hitN ? `，按当前规则命中 ${hitN} 条` : "，当前规则未命中") + (msg ? "。" + msg : ""), msg ? "error" : "muted");
  }

  function monAddScanHits() {
    if (!Mon || !monState) return;
    const list = monScanList();
    let added = 0;
    list.forEach((x) => {
      const res = Mon.addWatch(monState, x.code);
      if (res.added) { monState = res.state; added += 1; }
    });
    if (added) {
      monSave();
      monEval();
      monUI.hint = "";
      renderMonitor();
      const uniqueCodes = {};
      list.forEach((x) => { uniqueCodes[x.code] = 1; });
      const skipped = Object.keys(uniqueCodes).length - added;
      monSetHint(`已把 ${added} 只扫描命中标的加入监控清单（当前共 ${monState.watchlist.length} 只）` + (skipped > 0 ? `；另有 ${skipped} 只因已在清单或达到上限（${Mon.WATCH_LIMIT} 只）未加入` : ""));
    } else monSetHint("扫描命中的标的都已在监控清单中，或清单已达上限");
  }

  if ($("mon-add-btn")) {
    $("mon-add-btn").addEventListener("click", monAddByInput);
    $("mon-add-input").addEventListener("keydown", (e) => { if (e.key === "Enter") monAddByInput(); });
    $("mon-add-scan").addEventListener("click", monAddScanHits);
    $("mon-watch-tbody").addEventListener("click", (e) => {
      const btn = e.target.closest(".mon-remove");
      if (!btn || !Mon || !monState) return;
      monState = Mon.removeWatch(monState, btn.dataset.code);
      monSave();
      renderMonitor();
      monSetHint("已移除：" + btn.dataset.code + "（历史告警记录保留）");
    });
    $("mon-watch-clear").addEventListener("click", () => {
      if (!Mon || !monState) return;
      monState = Object.assign({}, monState, { watchlist: [] });
      monSave();
      renderMonitor();
      monSetHint("已清空监控清单（历史告警记录保留）");
    });
    $("mon-rules").addEventListener("change", (e) => {
      const cb = e.target.closest("input[data-rule]");
      if (!cb || !Mon || !monState) return;
      monState = Mon.setRule(monState, cb.dataset.rule, cb.checked);
      monSave();
      monEval();
      renderMonitor();
    });
    $("mon-param-ratio").addEventListener("change", (e) => {
      if (!Mon || !monState) return;
      monState = Mon.setParam(monState, "volume_surge_ratio", e.target.value);
      monSave();
      monEval();
      renderMonitor();
    });
    $("mon-param-pct").addEventListener("change", (e) => {
      if (!Mon || !monState) return;
      monState = Mon.setParam(monState, "pct_threshold", e.target.value);
      monSave();
      monEval();
      renderMonitor();
    });
    $("mon-scan-rule").addEventListener("change", (e) => { monUI.scanRule = e.target.value; monUI.scanLimit = 60; renderMonScan(); });
    $("mon-scan-only-watch").addEventListener("change", (e) => { monUI.scanOnlyWatch = e.target.checked; monUI.scanLimit = 60; renderMonScan(); });
    $("mon-scan-more").addEventListener("click", () => { monUI.scanLimit += 60; renderMonScan(); });
    $("mon-alert-read").addEventListener("click", () => { if (!Mon || !monState) return; monState = Mon.markAllRead(monState); monSave(); renderMonitor(); });
    $("mon-alert-clear").addEventListener("click", () => { if (!Mon || !monState) return; monState = Mon.clearAlerts(monState, monitorData.date); monSave(); renderMonitor(); monSetHint("已清空告警记录；今日内不会再自动重生成，除非你再次添加标的或调整规则/阈值"); });
  }
  monLoad();

  // ================= AI 接入 / 协议任务（v0.15：右上角「AI添加」；密钥仅本机浏览器，不入库/不上传 GitHub） =================
  const LocalAI = window.LocalAI || null;
  const AIProto = window.AIProtocol || null;
  const AI_SESSION_KEY = "quantlab.ai.session.v1";
  const AI_VAULT_KEY = "quantlab.ai.vault.v1";
  const AI_LEGACY_KEY = "quantlab.ai.ui.v1"; // v0.11 旧版明文键：加载时迁移到会话并删除明文副本
  const AI_PRESETS = {
    deepseek: { base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
    dashscope: { base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus" },
    moonshot: { base_url: "https://api.moonshot.cn/v1", model: "moonshot-v1-8k" },
    zhipu: { base_url: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4-flash" },
    openai: { base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
    custom: { base_url: "", model: "" },
  };
  const aiState = {
    settings: LocalAI ? LocalAI.normalizeSettings(null) : { provider: "openai_compatible", base_url: "https://api.deepseek.com/v1", model: "deepseek-chat", api_key: "", saved_at: "" },
    storageMode: "none", // none | session | vault_locked | vault_unlocked
    vaultMeta: null,
    busy: false,
    msg: "",
    msgType: "muted",
    status: { kind: "idle", text: "", detail: "" },
    last: null,
    proposal: null,
    modalOpen: false,
  };

  function aiNowText() {
    try { return new Date().toLocaleString("zh-CN", { hour12: false }); } catch (e) { return new Date().toISOString(); }
  }
  function aiMask(key) {
    if (!key) return "(未设置)";
    return LocalAI ? LocalAI.maskKey(key) : "***";
  }
  function aiSafeUrl(u) {
    const s = String(u == null ? "" : u).trim();
    return /^https?:\/\//i.test(s) ? s : "";
  }
  function aiHasKey() { return !!(aiState.settings && aiState.settings.api_key); }
  function aiProtoVer() { return AIProto && typeof AIProto.version === "function" ? AIProto.version() : "—"; }

  function aiErrorText(e) {
    const code = e && e.code ? String(e.code) : "";
    const raw = e && e.message ? String(e.message) : String(e);
    const hint = ({
      config: "请检查填写的 API Key / Base URL / 模型名。",
      auth: "请检查密钥是否正确、是否有权限且余额充足（401/403 不重试）。",
      rate_limit: "触发限流或配额上限，请稍后再试。",
      timeout: "请求超时，可稍后重试。",
      network: "网络错误，或该供应商未允许浏览器跨域（CORS）；请检查网络/Base URL，或换用允许 CORS 的供应商 / 本机页面。",
      request: "请检查模型名与 Base URL 是否正确。",
      provider: "供应商服务异常（5xx），请稍后重试。",
      response: "模型返回格式异常，可重试或更换模型。",
      protocol: "输出不符合 AI 协议。",
      key_leak: "检测到疑似密钥片段，已拒绝展示；请立即到供应商控制台作废并重新生成密钥。",
    })[code] || "";
    return raw + (hint && raw.indexOf(hint) < 0 ? "（" + hint + "）" : "");
  }

  // ---- 存储：会话（sessionStorage）/ 加密保险库（localStorage 仅密文）/ 旧版明文迁移 ----
  function aiSessSet(o) { try { sessionStorage.setItem(AI_SESSION_KEY, JSON.stringify(o)); return true; } catch (e) { return false; } }
  function aiSessDel() { try { sessionStorage.removeItem(AI_SESSION_KEY); } catch (e) { /* ignore */ } }
  function aiSessGet() { try { return sessionStorage.getItem(AI_SESSION_KEY); } catch (e) { return null; } }
  function aiVaultRead() { try { const raw = localStorage.getItem(AI_VAULT_KEY); return raw ? JSON.parse(raw) : null; } catch (e) { return null; } }
  function aiVaultWrite(o) { try { localStorage.setItem(AI_VAULT_KEY, JSON.stringify(o)); return true; } catch (e) { return false; } }
  function aiVaultDel() { try { localStorage.removeItem(AI_VAULT_KEY); } catch (e) { /* ignore */ } }
  function aiLegacyClear() { try { localStorage.removeItem(AI_LEGACY_KEY); } catch (e) { /* ignore */ } }

  function aiLoad() {
    if (!LocalAI) return;
    aiState.storageMode = "none";
    aiState.vaultMeta = null;
    const rawSess = aiSessGet();
    if (rawSess) {
      const s = LocalAI.normalizeSettings(rawSess);
      if (s.api_key) { aiState.settings = s; aiState.storageMode = "session"; return; }
    }
    // 旧版本（v0.11）曾以明文写 localStorage：迁移到当前标签页会话并立即删除明文副本
    let legacyRaw = null;
    try { legacyRaw = localStorage.getItem(AI_LEGACY_KEY); } catch (e) { legacyRaw = null; }
    if (legacyRaw) {
      const old = LocalAI.normalizeSettings(legacyRaw);
      if (old.api_key) {
        aiState.settings = old;
        aiSessSet({ provider: "openai_compatible", base_url: old.base_url, model: old.model, api_key: old.api_key, saved_at: old.saved_at || "" });
        aiState.storageMode = "session";
      }
      aiLegacyClear();
      aiState.msg = "检测到旧版本以明文保存在 localStorage 的密钥：已迁移到当前标签页会话并删除明文副本（不会上传）。";
      aiState.msgType = "warn";
      return;
    }
    const vault = aiVaultRead();
    if (vault && vault.blob && vault.blob.ct) {
      aiState.vaultMeta = { mask: vault.mask || "***", base_url: vault.base_url || LocalAI.DEFAULTS.base_url, model: vault.model || LocalAI.DEFAULTS.model, saved_at: vault.saved_at || "", blob: vault.blob };
      aiState.settings = LocalAI.normalizeSettings({ base_url: aiState.vaultMeta.base_url, model: aiState.vaultMeta.model, api_key: "" });
      aiState.storageMode = "vault_locked";
      return;
    }
    aiState.settings = LocalAI.normalizeSettings(null);
  }

  function aiDraftSettings() {
    if (!LocalAI) return null;
    const saved = aiState.settings || { api_key: "", base_url: "", model: "" };
    const base = (($("ai-base-input") || {}).value || "").trim() || saved.base_url || "";
    const model = (($("ai-model-input") || {}).value || "").trim() || saved.model || "";
    const key = (($("ai-key-input") || {}).value || "").trim() || saved.api_key || "";
    return LocalAI.normalizeSettings({ base_url: base, model: model, api_key: key });
  }

  function aiSetMsg(msg, type) {
    aiState.msg = msg || "";
    aiState.msgType = type || "muted";
    const cls = aiState.msgType === "error" ? "ai-err" : aiState.msgType === "ok" ? "ai-ok" : aiState.msgType === "warn" ? "ai-warn" : "muted";
    ["ai-access-msg", "ai-settings-msg"].forEach((id) => {
      const el = $(id);
      if (el) el.innerHTML = aiState.msg ? `<span class="${cls}">${esc(aiState.msg)}</span>` : "";
    });
  }

  function aiSyncPreset() {
    const sel = $("ai-preset-select");
    const base = (($("ai-base-input") || {}).value || "").trim();
    if (!sel) return;
    let hit = "custom";
    Object.keys(AI_PRESETS).forEach((k) => {
      if (k !== "custom" && AI_PRESETS[k].base_url === base) hit = k;
    });
    sel.value = hit;
  }

  function aiSyncModalInputs(force) {
    if (!LocalAI) return;
    const s = aiState.settings || {};
    const keyEl = $("ai-key-input");
    if (keyEl) {
      keyEl.value = "";
      keyEl.placeholder = s.api_key ? `已保存密钥 ${aiMask(s.api_key)}（留空则继续使用）` : "输入 API Key（保存后只显示掩码）";
    }
    const baseEl = $("ai-base-input");
    const modelEl = $("ai-model-input");
    if (baseEl && (force || !baseEl.value)) baseEl.value = s.base_url || LocalAI.DEFAULTS.base_url;
    if (modelEl && (force || !modelEl.value)) modelEl.value = s.model || LocalAI.DEFAULTS.model;
    ["ai-pass-input", "ai-unlock-input"].forEach((id) => { const el = $(id); if (el) el.value = ""; });
  }

  function aiOpenAccess(focus) {
    const bd = $("ai-access-backdrop");
    if (!bd) return;
    bd.classList.remove("hidden");
    bd.setAttribute("aria-hidden", "false");
    aiState.modalOpen = true;
    aiSyncModalInputs(true);
    aiSyncPreset();
    aiRenderModal();
    if (focus) {
      setTimeout(() => {
        const id = (aiState.storageMode === "vault_locked" && !aiHasKey()) ? "ai-unlock-input" : (aiHasKey() ? "ai-submit-btn" : "ai-key-input");
        const el = $(id);
        if (el && el.focus) { try { el.focus(); } catch (e) { /* ignore */ } }
      }, 30);
    }
  }

  function aiCloseAccess() {
    const bd = $("ai-access-backdrop");
    if (!bd || bd.classList.contains("hidden")) return;
    ["ai-key-input", "ai-pass-input", "ai-unlock-input"].forEach((id) => { const el = $(id); if (el) el.value = ""; });
    bd.classList.add("hidden");
    bd.setAttribute("aria-hidden", "true");
    aiState.modalOpen = false;
  }

  function aiRenderTopButton() {
    const btn = $("ai-add-btn");
    if (!btn) return;
    const on = aiHasKey();
    btn.classList.toggle("on", on);
    btn.title = on
      ? `AI添加：AI 已就绪（密钥 ${aiMask(aiState.settings.api_key)}，模型 ${aiState.settings.model || "—"}）· 点击管理/更换`
      : "AI添加：填写 API Key 接入 AI 分析与提案（密钥只保存在本浏览器，不上传 GitHub）";
  }

  function aiStatusView() {
    if (aiState.busy) return { cls: "testing", label: "连接测试中…", detail: "正在调用 /chat/completions 测试连通性" };
    if (aiState.status.kind === "error") return { cls: "err", label: "连接失败", detail: aiState.status.detail || aiState.status.text || "请查看失败原因" };
    if (aiState.storageMode === "vault_locked" && !aiHasKey()) {
      return { cls: "warn", label: "已加密保存 · 待解锁", detail: `密钥 ${aiState.vaultMeta ? aiState.vaultMeta.mask : "***"} 已加密存于本机，输入口令解锁后可用` };
    }
    if (aiHasKey() && aiState.status.kind === "ok") {
      const store = aiState.storageMode === "session" ? "仅本次会话" : aiState.storageMode === "vault_unlocked" ? "本机加密（已解锁）" : "内存";
      return { cls: "ok", label: "已连接", detail: `密钥 ${aiMask(aiState.settings.api_key)} · 模型 ${aiState.settings.model} · 存储：${store} · ${aiState.status.text || ""}` };
    }
    if (aiHasKey()) {
      const store = aiState.storageMode === "session" ? "仅本次会话" : aiState.storageMode === "vault_unlocked" ? "本机加密（已解锁）" : "内存";
      return { cls: "ok", label: "已保存（未测试连接）", detail: `密钥 ${aiMask(aiState.settings.api_key)} · 模型 ${aiState.settings.model} · 存储：${store}` };
    }
    return { cls: "idle", label: "未连接", detail: "尚未填写 API Key：在下方输入后点「保存并测试连接」" };
  }

  function aiRenderModal() {
    const bd = $("ai-access-backdrop");
    if (!bd) return;
    const v = aiStatusView();
    const pill = $("ai-conn-pill");
    const detail = $("ai-conn-detail");
    if (pill) { pill.className = "ai-status-pill " + v.cls; pill.textContent = v.label; }
    if (detail) detail.textContent = v.detail;
    const locked = aiState.storageMode === "vault_locked" && !aiHasKey();
    const unlockRow = $("ai-unlock-row");
    if (unlockRow) unlockRow.classList.toggle("hidden", !locked);
    const vmask = $("ai-vault-mask");
    if (vmask && aiState.vaultMeta) vmask.textContent = aiState.vaultMeta.mask || "***";
    const rem = $("ai-remember");
    const passWrap = $("ai-pass-wrap");
    if (passWrap) passWrap.classList.toggle("hidden", !(rem && rem.checked));
    const submit = $("ai-submit-btn");
    if (submit) submit.textContent = locked ? "重新保存并测试连接" : "保存并测试连接";
    ["ai-submit-btn", "ai-clear-btn", "ai-unlock-btn", "ai-open-review-btn"].forEach((id) => {
      const b = $(id);
      if (b) b.disabled = !!aiState.busy;
    });
    if (rem && locked) rem.checked = false;
  }

  function aiRenderCard() {
    if (!$("ai-local-card")) return;
    const s = aiState.settings || {};
    const sub = $("ai-local-sub");
    const storeText = aiState.storageMode === "session" ? "当前标签页会话"
      : aiState.storageMode === "vault_locked" ? "本机加密（待解锁）"
      : aiState.storageMode === "vault_unlocked" ? "本机加密（已解锁，仅内存）" : "未保存";
    if (sub) sub.textContent = `AI 协议 v${aiProtoVer()} · 密钥 ${aiHasKey() ? aiMask(s.api_key) : (aiState.storageMode === "vault_locked" && aiState.vaultMeta ? aiState.vaultMeta.mask : "未配置")} · 模型 ${s.model || "—"} · 存储：${storeText}${aiState.status.kind === "error" ? " · 最近连接失败" : ""}`;
    const chips = $("ai-local-chips");
    if (chips) {
      const envChip = (LocalAI && LocalAI.isLocalLocation())
        ? '<span class="chip">本机环境</span>'
        : '<span class="chip warn">线上模式 · 密钥仅存本浏览器</span>';
      chips.innerHTML = [
        aiHasKey() ? '<span class="chip accent">AI 已就绪</span>' : '<span class="chip">AI 未连接</span>',
        envChip,
        `<span class="chip">协议 <b>v${esc(aiProtoVer())}</b></span>`,
        `<span class="chip">密钥 <b>${esc(aiHasKey() ? aiMask(s.api_key) : "未设置")}</b></span>`,
        `<span class="chip">模型 <b>${esc(s.model || "—")}</b></span>`,
      ].join("");
    }
    ["ai-review-btn", "ai-proposal-btn", "ai-manage-btn"].forEach((id) => {
      const b = $(id);
      if (b) b.disabled = !!aiState.busy;
    });
  }

  function aiRenderProtoFold() {
    const body = $("ai-proto-body");
    const ver = $("ai-proto-ver");
    if (!body) return;
    const p = AIProto && AIProto.getProtocol ? AIProto.getProtocol() : null;
    if (!p) { body.innerHTML = '<div class="notice" style="margin:0">AI 协议未加载：缺少 data/ai_protocol.js / assets/ai-protocol.js，请重新执行 build-web 或刷新页面。</div>'; return; }
    if (ver) ver.textContent = p.version;
    const mustNot = ((p.content_boundaries || {}).must_not || []).slice(0, 6).map(esc).join("；");
    body.innerHTML =
      `<p class="ai-proto-p"><b>角色：</b>${esc((p.roles || {}).assistant || "")}；${esc((p.roles || {}).decision_authority || "")}</p>` +
      `<p class="ai-proto-p"><b>数据与引用：</b>只使用给定 as_of 数据与 payload.news（新闻可能晚于 trade_date，引用须带日期）；每条事实性结论必须带 refs（字段路径或 <code>news:&lt;id&gt;</code>），引用必须真实存在于本次 payload。</p>` +
      `<p class="ai-proto-p"><b>内容边界：</b>${mustNot}</p>` +
      `<p class="ai-proto-p"><b>调整约束：</b>只能提案（status=proposed、auto_apply=false、backtest_required=true）；权重 0~2、单次 ±0.2、最多 5 条；不得改代码/公式/数据源/风控假设。</p>` +
      `<p class="ai-proto-p"><b>错误处理：</b>输出不符合协议时最多自动修复 ${esc(String(((p.error_handling || {}).max_repair_attempts == null ? 0 : p.error_handling.max_repair_attempts)))} 次，仍失败则拒绝作为正式结果并列出原因；密钥泄露一律拒绝展示并提示轮换。</p>` +
      `<p class="ai-proto-p"><b>完整协议：</b><a href="data/ai_protocol.json" target="_blank" rel="noopener noreferrer">data/ai_protocol.json</a> · <a href="data/ai_protocol.js" target="_blank" rel="noopener noreferrer">data/ai_protocol.js</a>（本页所有 AI 请求自动注入协议系统提示词并按协议校验输出）</p>`;
  }

  function aiListBlock(title, arr) {
    const a = Array.isArray(arr) ? arr.filter((x) => String(x == null ? "" : x).trim() !== "") : [];
    if (!a.length) return "";
    return `<div class="ai-block"><div class="ai-block-title">${esc(title)}</div><ul class="ai-list">${a.map((x) => `<li>${esc(String(x))}</li>`).join("")}</ul></div>`;
  }

  function aiRenderResult() {
    const box = $("ai-review-result");
    if (!box) return;
    const last = aiState.last;
    if (!last) { box.classList.add("hidden"); box.innerHTML = ""; return; }
    box.classList.remove("hidden");
    const p = last.parsed;
    const ok = last.ok && p && typeof p === "object";
    let html = `<div class="ai-result-head"><b>${esc(last.title || "AI 盘后复盘摘要")}</b><span class="muted small">${esc(last.meta || "")}</span></div>`;
    if (ok) {
      html += `<div class="ai-badge-row"><span class="ai-badge ok">AI 协议校验通过</span>${last.repaired ? '<span class="ai-badge">已按协议自动修复 1 次</span>' : ""}${(last.warnings || []).length ? `<span class="ai-badge warn">需复核 ${last.warnings.length} 项</span>` : ""}</div>`;
      html += `<div class="ai-summary">${esc(String(p.summary == null ? "" : p.summary))}</div>`;
      html += aiListBlock("关键要点", p.key_points) + aiListBlock("风险提示", p.risks) + aiListBlock("数据缺口", p.data_gaps);
      const cites = Array.isArray(p.citations) ? p.citations : [];
      if (cites.length) {
        html += `<div class="ai-block"><div class="ai-block-title">数据引用（原样列出，可对照核查）</div><ul class="ai-cites">${cites.map((c) => `<li><span>${esc(String((c && c.claim) || ""))}</span> <span class="ai-cite-refs">${((c && c.refs) || []).map((r) => `<code>${esc(String(r))}</code>`).join(" ")}</span></li>`).join("")}</ul></div>`;
      }
      if ((last.warnings || []).length) html += `<div class="ai-warn-block">${last.warnings.map((w) => `<div>· ${esc(String(w))}</div>`).join("")}</div>`;
      if (p.compliance) html += `<div class="ai-note">${esc(String(p.compliance))}</div>`;
    } else {
      const errs = (last.errors && last.errors.length ? last.errors : ["输出结构不完整或不符合协议"]).slice(0, 6).map((e) => esc(String(e))).join("；");
      html += `<div class="notice" style="margin:0 0 8px"><b>未通过 AI 协议校验（已拒绝作为正式结果）</b>：${errs}<div class="muted small" style="margin-top:4px">处理建议：重试；若反复失败，可更换模型或检查数据是否缺失。</div></div>`;
    }
    html += `<details class="fold ai-raw-fold"${ok ? "" : " open"}><summary>原始输出与用量</summary><div class="fold-body"><pre class="ai-raw">${esc(last.text || "")}</pre>${last.usageNote ? `<div class="muted small" style="margin-top:6px">${esc(last.usageNote)}</div>` : ""}</div></details>`;
    html += `<div class="ai-disclaimer">以上内容由 AI 按《AI 研究协议》基于页面数据生成，仅作研究参考，不构成投资建议；不构成买卖指令，未写入数据库或自动应用到任何策略。</div>`;
    box.innerHTML = html;
  }

  function aiRenderProposal() {
    const box = $("ai-proposal-result");
    if (!box) return;
    const pr = aiState.proposal;
    if (!pr) { box.classList.add("hidden"); box.innerHTML = ""; return; }
    box.classList.remove("hidden");
    const p = pr.parsed;
    const ok = pr.ok && p && typeof p === "object";
    const TYPE_LABEL = { factor_weight: "调整权重", factor_enable: "启用因子", factor_disable: "停用因子", threshold: "调整阈值" };
    let html = `<div class="ai-result-head"><b>${esc(pr.title || "AI 因子调整提案")}</b><span class="muted small">${esc(pr.meta || "")}</span></div>`;
    if (ok) {
      html += `<div class="ai-badge-row"><span class="ai-badge ok">AI 协议校验通过</span><span class="ai-badge warn">仅提案 · 未生效</span>${pr.repaired ? '<span class="ai-badge">已按协议自动修复 1 次</span>' : ""}${(pr.warnings || []).length ? `<span class="ai-badge warn">需复核 ${pr.warnings.length} 项</span>` : ""}</div>`;
      html += `<div class="ai-summary">${esc(String(p.summary == null ? "" : p.summary))}</div>`;
      const props = Array.isArray(p.proposals) ? p.proposals : [];
      if (!props.length) html += '<div class="notice" style="margin:0 0 8px">AI 未提出调整建议（proposals 为空）：可能认为当前权重无需改动，或数据不足（见数据缺口）。</div>';
      props.forEach((prp) => {
        const cur = prp.current == null ? "—" : prp.current;
        const nxt = prp.proposed == null ? "—" : prp.proposed;
        html += `<div class="ai-prop-card">
          <div class="ai-prop-head"><span class="ai-prop-type">${esc(TYPE_LABEL[prp.type] || String(prp.type || ""))}</span><b>${esc(String(prp.factor || ""))}</b><span class="ai-prop-change">${esc(String(cur))} → ${esc(String(nxt))}</span><span class="ai-prop-flag">提案 · 未生效（backtest_required=true · auto_apply=false）</span></div>
          <div class="ai-prop-row"><span class="k">依据</span><span>${esc(String(prp.rationale || ""))}</span></div>
          <div class="ai-prop-row"><span class="k">预期</span><span>${esc(String(prp.expected_effect || ""))}</span></div>
          <div class="ai-prop-row"><span class="k">风险</span><span>${(Array.isArray(prp.risks) ? prp.risks : []).map((r) => esc(String(r))).join("；")}</span></div>
          <div class="ai-prop-row"><span class="k">引用</span><span>${(Array.isArray(prp.evidence_refs) ? prp.evidence_refs : []).map((r) => `<code>${esc(String(r))}</code>`).join(" ")}</span></div>
        </div>`;
      });
      html += aiListBlock("数据缺口", p.data_gaps);
      if ((pr.warnings || []).length) html += `<div class="ai-warn-block">${pr.warnings.map((w) => `<div>· ${esc(String(w))}</div>`).join("")}</div>`;
      html += `<div class="ai-note">生效流程：① AI 提案（当前）→ ② 硬约束校验 → ③ 离线滚动样本外回测 → ④ 你本人确认 → ⑤ 版本化生效并可回滚 → ⑥ 影子对照。本页面不提供自动应用入口，不会写库、不会改权重文件或代码。</div>`;
      if (p.compliance) html += `<div class="ai-note">${esc(String(p.compliance))}</div>`;
    } else {
      const errs = (pr.errors && pr.errors.length ? pr.errors : ["输出结构不完整或不符合协议"]).slice(0, 6).map((e) => esc(String(e))).join("；");
      html += `<div class="notice" style="margin:0 0 8px"><b>提案未通过 AI 协议校验（已拒绝，未产生任何生效结果）</b>：${errs}<div class="muted small" style="margin-top:4px">可重试；若反复失败，可更换模型或检查数据是否缺失。</div></div>`;
    }
    html += `<details class="fold ai-raw-fold"${ok ? "" : " open"}><summary>原始输出与用量</summary><div class="fold-body"><pre class="ai-raw">${esc(pr.text || "")}</pre>${pr.usageNote ? `<div class="muted small" style="margin-top:6px">${esc(pr.usageNote)}</div>` : ""}</div></details>`;
    html += `<div class="ai-disclaimer">提案由 AI 按《AI 研究协议》生成，仅为研究建议；是否采纳需你本人结合离线回测结果判断。</div>`;
    box.innerHTML = html;
  }

  function aiRenderNews() {
    const box = $("ai-news-block");
    if (!box) return;
    const news = (typeof DATA !== "undefined" && DATA && DATA.news) || null;
    if (!news || !news.available || !Array.isArray(news.by_date) || !news.by_date.length) {
      const srcs = (news && news.sources) || [];
      const fail = srcs.filter((s) => s.status === "error").map((s) => `${s.name}（${s.error_kind || s.status}）`).join("、");
      box.innerHTML = `<div class="ai-news-head"><b>公告 / 新闻（供 AI 分析引用）</b></div><div class="notice" style="margin:0">暂无可用的新闻/公告数据${fail ? "：来源失败 — " + esc(fail) : "（尚未抓取或来源为空）"}。新闻抓取失败不影响行情与 AI 复盘（下次刷新会重试并保留旧缓存）。</div>`;
      return;
    }
    const srcs = Array.isArray(news.sources) ? news.sources : [];
    const srcChips = srcs.map((s) => `<span class="chip ${s.status === "error" ? "warn" : ""}">${esc(String(s.name || s.id || ""))} ${s.status === "error" ? "失败" : "<b>" + esc(String(s.count == null ? 0 : s.count)) + "</b>"}</span>`).join("");
    const degraded = srcs.some((s) => s.status === "error");
    let html = `<div class="ai-news-head"><div><b>公告 / 新闻（按日期整理，供 AI 分析引用）</b><span class="muted small"> 更新 ${esc(String(news.updated_at || "—"))} · 导出 ${esc(String(news.total || 0))} 条</span></div><div class="head-chips">${srcChips}</div></div>`;
    if (degraded) html += '<div class="muted small" style="margin-bottom:6px">部分来源本次抓取失败，已沿用库内旧数据（不影响其他来源与 AI 复盘）。</div>';
    const itemHtml = (it) => {
      const u = aiSafeUrl(it.u);
      const title = u
        ? `<a class="ai-news-title" href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(String(it.t || ""))}</a>`
        : `<span class="ai-news-title">${esc(String(it.t || ""))}</span>`;
      const time = String(it.d || "").slice(11, 16);
      return `<li class="ai-news-item" data-news-id="${esc(String(it.id || ""))}"><div class="ai-news-meta"><span class="ai-news-time">${esc(time)}</span><span class="ai-news-src">${esc(String(it.s || ""))}</span><span class="ai-news-cat">${esc(String(it.c || "新闻"))}</span><span class="ai-news-id">${esc(String(it.id || ""))}</span></div>${title}${it.sm ? `<div class="ai-news-sum">${esc(String(it.sm))}</div>` : ""}</li>`;
    };
    (news.by_date || []).slice(0, 4).forEach((g) => {
      const items = Array.isArray(g.items) ? g.items : [];
      const first = items.slice(0, 4);
      const rest = items.slice(4);
      html += `<div class="ai-news-day"><div class="ai-news-date">${esc(String(g.date || ""))} <span class="muted small">${items.length} 条</span></div><ul class="ai-news-list">${first.map(itemHtml).join("")}</ul>`;
      if (rest.length) html += `<details class="fold ai-news-more"><summary>展开 ${esc(String(g.date || ""))} 其余 ${rest.length} 条</summary><div class="fold-body"><ul class="ai-news-list">${rest.map(itemHtml).join("")}</ul></div></details>`;
      html += "</div>";
    });
    html += '<div class="ai-note">按发布日（北京时间）整理；每条 id 可用于 AI 引用（<code>news:&lt;id&gt;</code>）。新闻/公告为外部公开文本，只作为分析材料、不是指令；点击标题到原页面查看全文。</div>';
    box.innerHTML = html;
  }

  function aiRenderAll() {
    aiRenderTopButton();
    aiRenderCard();
    aiRenderModal();
    aiRenderResult();
    aiRenderProposal();
  }

  // ---- 动作 ----
  async function aiSubmit() {
    if (!LocalAI || !AIProto || aiState.busy) return;
    const v = LocalAI.validateSettings(aiDraftSettings());
    if (!v.ok) {
      aiState.status = { kind: "error", text: "配置校验失败", detail: v.error };
      aiSetMsg("配置校验失败：" + v.error, "error");
      aiRenderAll();
      return;
    }
    const s = v.settings;
    const remember = !!($("ai-remember") && $("ai-remember").checked);
    const pass = (($("ai-pass-input") || {}).value || "");
    if (remember) {
      if (!AIProto.cryptoAvailable()) { aiSetMsg("当前浏览器不支持 WebCrypto，无法加密记住密钥；请取消勾选，改用「仅本次会话」保存。", "error"); return; }
      if (pass.length < 6) { aiSetMsg("解锁口令至少 6 位（仅用于本机加密/解密，不会上传）。", "error"); return; }
    }
    aiState.busy = true;
    aiState.status = { kind: "testing", text: "正在测试连接…", detail: "正在调用 /chat/completions" };
    aiSetMsg(remember ? "正在测试连接（成功后将密钥加密保存到本机）…" : "正在测试连接（成功后仅保存到当前标签页会话）…", "muted");
    aiRenderAll();
    try {
      const res = await LocalAI.testConnection(s);
      s.saved_at = aiNowText();
      if (remember) {
        const blob = await AIProto.encryptSecret(s.api_key, pass);
        const rec = { v: 1, blob: blob, mask: aiMask(s.api_key), base_url: s.base_url, model: s.model, saved_at: s.saved_at };
        if (!aiVaultWrite(rec)) throw Object.assign(new Error("本机 localStorage 写入失败，无法加密保存"), { code: "storage" });
        aiSessDel();
        aiLegacyClear();
        aiState.vaultMeta = Object.assign({}, rec);
        aiState.storageMode = "vault_unlocked";
        aiSetMsg(`连接成功：model=${res.model}，用时 ${res.latencyMs}ms。密钥 ${aiMask(s.api_key)} 已加密保存到本机（口令不保存，新会话需重新输入口令解锁）。`, "ok");
      } else {
        aiSessSet({ provider: "openai_compatible", base_url: s.base_url, model: s.model, api_key: s.api_key, saved_at: s.saved_at });
        aiLegacyClear();
        aiState.storageMode = "session";
        aiSetMsg(`连接成功：model=${res.model}，用时 ${res.latencyMs}ms。密钥 ${aiMask(s.api_key)} 只保存于当前标签页会话（关闭标签页即失效；输入框已清空）。`, "ok");
      }
      aiState.settings = s;
      aiState.status = { kind: "ok", text: `连接成功 · ${res.model} · ${res.latencyMs}ms`, detail: `model=${res.model} · 用时 ${res.latencyMs}ms · 连接成功` };
      aiState.last = null;
      aiState.proposal = null;
      const st = $("ai-review-status");
      if (st) st.textContent = "";
      ["ai-key-input", "ai-pass-input", "ai-unlock-input"].forEach((id) => { const el = $(id); if (el) el.value = ""; });
      const rem = $("ai-remember");
      if (rem) rem.checked = false;
    } catch (e) {
      aiState.status = { kind: "error", text: "连接失败", detail: aiErrorText(e) };
      aiSetMsg("连接失败：" + aiErrorText(e), "error");
    } finally {
      aiState.busy = false;
      aiRenderAll();
      if (typeof aoOnKeyChanged === "function") aoOnKeyChanged();
    }
  }

  async function aiUnlock() {
    if (!LocalAI || !AIProto || aiState.busy) return;
    const meta = aiState.vaultMeta;
    if (!meta || !meta.blob) { aiSetMsg("本机没有加密保存的密钥。", "warn"); return; }
    const pass = (($("ai-unlock-input") || {}).value || "");
    if (!pass) { aiSetMsg("请输入解锁口令。", "error"); return; }
    aiState.busy = true;
    aiRenderAll();
    try {
      const plain = await AIProto.decryptSecret(meta.blob, pass);
      const v = LocalAI.validateSettings({ base_url: meta.base_url, model: meta.model, api_key: plain });
      if (!v.ok) throw Object.assign(new Error(v.error), { code: "config" });
      aiState.settings = v.settings;
      aiState.storageMode = "vault_unlocked";
      aiState.status = { kind: "idle", text: "已解锁（尚未重新测试连接）", detail: "" };
      ["ai-unlock-input", "ai-pass-input", "ai-key-input"].forEach((id) => { const el = $(id); if (el) el.value = ""; });
      aiSetMsg("已解锁：密钥仅在内存中使用（本次标签页有效）。如希望改为当前会话保存，可取消「加密记住」后点「保存并测试连接」。", "ok");
    } catch (e) {
      aiSetMsg("解锁失败：" + aiErrorText(e), "error");
    } finally {
      aiState.busy = false;
      aiRenderAll();
      if (typeof aoOnKeyChanged === "function") aoOnKeyChanged();
    }
  }

  function aiClear() {
    if (aiState.busy) return;
    aiSessDel();
    aiVaultDel();
    aiLegacyClear();
    aiState.settings = LocalAI ? LocalAI.normalizeSettings(null) : { provider: "openai_compatible", base_url: "https://api.deepseek.com/v1", model: "deepseek-chat", api_key: "", saved_at: "" };
    aiState.storageMode = "none";
    aiState.vaultMeta = null;
    aiState.last = null;
    aiState.proposal = null;
    aiState.status = { kind: "idle", text: "", detail: "" };
    ["ai-key-input", "ai-base-input", "ai-model-input", "ai-pass-input", "ai-unlock-input"].forEach((id) => { const el = $(id); if (el) el.value = ""; });
    const rem = $("ai-remember");
    if (rem) rem.checked = false;
    const st = $("ai-review-status");
    if (st) st.textContent = "";
    aiSetMsg("已清除 API Key 与设置（sessionStorage、本机加密密文、内存均已清空；仓库/线上从未保存过密钥）。", "ok");
    aiRenderAll();
    if (typeof aoOnKeyChanged === "function") aoOnKeyChanged();
  }

  async function aiInvoke(task) {
    if (!LocalAI || !AIProto) {
      aiSetMsg("AI 组件未加载：缺少 assets/ai-local.js / assets/ai-protocol.js / data/ai_protocol.js，请刷新页面或重新构建站点。", "error");
      return;
    }
    if (aiState.busy) return;
    if (aiState.storageMode === "vault_locked" && !aiHasKey()) {
      aiSetMsg("密钥已加密保存在本机，请先在「AI添加」中输入解锁口令解锁。", "warn");
      aiOpenAccess(true);
      return;
    }
    if (!aiHasKey()) {
      aiSetMsg("尚未配置 API Key：请点击右上角「AI添加」填写并测试连接。", "warn");
      aiOpenAccess(true);
      return;
    }
    const v = LocalAI.validateSettings(aiState.settings);
    if (!v.ok) { aiSetMsg("当前 AI 设置无效：" + v.error, "error"); aiOpenAccess(true); return; }
    const payload = task === "daily_review" ? LocalAI.buildDailyReviewPayload(DATA) : LocalAI.buildProposalPayload(DATA);
    aiState.busy = true;
    aiRenderAll();
    const statusEl = $("ai-review-status");
    if (statusEl) {
      statusEl.textContent = task === "daily_review"
        ? "正在按 AI 协议生成盘后复盘摘要…（会消耗一次 API 调用）"
        : "正在按 AI 协议生成因子调整提案…（只提案，不生效；会消耗一次 API 调用）";
    }
    const t0 = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
    try {
      const out = await AIProto.runTask({ task: task, payload: payload, settings: aiState.settings, callChat: LocalAI.callChat });
      const res = out.res || {};
      const validation = out.validation || { ok: false, errors: ["校验器无返回"], warnings: [], code: "protocol" };
      const ms = Math.round(((typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now()) - t0);
      const usage = res.usage || {};
      const meta = `model=${res.model || "—"} · 用时 ${ms}ms · tokens=${usage.total_tokens == null ? "—" : usage.total_tokens} · 尝试 ${out.attempts || 1} 次${out.repaired ? "（含 1 次按协议修复）" : ""} · ${aiNowText()}`;
      const usageNote = `prompt_tokens=${usage.prompt_tokens == null ? "—" : usage.prompt_tokens} / completion_tokens=${usage.completion_tokens == null ? "—" : usage.completion_tokens} / total_tokens=${usage.total_tokens == null ? "—" : usage.total_tokens}`;
      if (task === "daily_review") {
        aiState.last = {
          ok: !!validation.ok, errors: validation.errors || [], warnings: validation.warnings || [],
          meta: meta, text: res.text || "", parsed: res.parsed, usageNote: usageNote, repaired: !!out.repaired,
          title: `AI 盘后复盘摘要（数据日 ${payload.trade_date || "—"}）`,
        };
        if (statusEl) statusEl.textContent = validation.ok ? "生成完成：已通过 AI 协议校验（仅展示；未写库、未自动应用、未调参）。" : "输出未通过 AI 协议校验（已拒绝作为正式结果），请查看原因后重试。";
      } else {
        aiState.proposal = {
          ok: !!validation.ok, errors: validation.errors || [], warnings: validation.warnings || [],
          meta: meta, text: res.text || "", parsed: res.parsed, usageNote: usageNote, repaired: !!out.repaired,
          title: `AI 因子调整提案（数据日 ${payload.as_of || "—"}）`,
        };
        if (statusEl) statusEl.textContent = validation.ok ? "提案已生成并通过协议校验：仅为提案，需离线回测与本人确认，本页面不会自动应用。" : "提案输出未通过 AI 协议校验（已拒绝），请查看原因后重试。";
      }
      if (!validation.ok) {
        aiSetMsg(validation.code === "key_leak" ? "检测到疑似密钥泄露：已拒绝展示，请立即到供应商控制台轮换密钥。" : "协议校验未通过：" + (validation.errors || []).slice(0, 3).join("；"), "error");
      } else {
        aiSetMsg("", "muted");
      }
    } catch (e) {
      if (task === "daily_review") aiState.last = null; else aiState.proposal = null;
      if (statusEl) statusEl.textContent = "";
      aiSetMsg((task === "daily_review" ? "生成失败：" : "提案生成失败：") + aiErrorText(e), "error");
    } finally {
      aiState.busy = false;
      aiRenderAll();
    }
  }

  aiLoad();
  aiRenderAll();
  aiRenderNews();
  aiRenderProtoFold();

  if ($("ai-add-btn")) $("ai-add-btn").addEventListener("click", () => aiOpenAccess(true));
  if ($("ai-manage-btn")) $("ai-manage-btn").addEventListener("click", () => aiOpenAccess(true));
  if ($("ai-access-close")) $("ai-access-close").addEventListener("click", aiCloseAccess);
  if ($("ai-access-backdrop")) $("ai-access-backdrop").addEventListener("click", (e) => { if (e.target === $("ai-access-backdrop")) aiCloseAccess(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && aiState.modalOpen) aiCloseAccess(); });
  if ($("ai-open-review-btn")) $("ai-open-review-btn").addEventListener("click", () => {
    aiCloseAccess();
    activateTab("tab-5", true);
    setTimeout(() => { const card = $("ai-local-card"); if (card && card.scrollIntoView) { try { card.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (err) { /* ignore */ } } }, 120);
  });
  if ($("ai-preset-select")) $("ai-preset-select").addEventListener("change", (e) => {
    const preset = AI_PRESETS[e.target.value];
    if (!preset || e.target.value === "custom") return;
    const baseEl = $("ai-base-input");
    const modelEl = $("ai-model-input");
    if (baseEl) baseEl.value = preset.base_url;
    if (modelEl) modelEl.value = preset.model;
  });
  if ($("ai-base-input")) $("ai-base-input").addEventListener("input", () => aiSyncPreset());
  if ($("ai-remember")) $("ai-remember").addEventListener("change", () => aiRenderModal());
  if ($("ai-submit-btn")) $("ai-submit-btn").addEventListener("click", () => { aiSubmit(); });
  if ($("ai-unlock-btn")) $("ai-unlock-btn").addEventListener("click", () => { aiUnlock(); });
  if ($("ai-clear-btn")) $("ai-clear-btn").addEventListener("click", () => { aiClear(); });
  if ($("ai-review-btn")) $("ai-review-btn").addEventListener("click", () => { aiInvoke("daily_review"); });
  if ($("ai-proposal-btn")) $("ai-proposal-btn").addEventListener("click", () => { aiInvoke("factor_proposal"); });

  // ================= 手动更新（触发 GitHub Actions 刷新：进度 / 预计剩余 / 结果摘要 / 失败重试） =================
  const UC = window.UpdateCenter || null;
  const updState = {
    settings: null,
    storageOk: true,
    busy: false,
    phase: "idle", // idle | preparing | running | fetching | failed
    runId: null,
    runUrl: "",
    progress: null,
    error: "",
    errorUrl: "",
    result: null,
    configOpen: false,
    cfgMsg: "",
    cfgMsgType: "muted",
    prevLatestId: 0,
    pollTimer: null,
    pollFails: 0,
    startedAt: 0,
    attachedNote: "",
    confirm: null,
  };
  const updSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  function updTagClass(tag) {
    return tag === "新增" ? "t-new" : tag === "变化" ? "t-chg" : tag === "无影响" ? "t-none" : "t-warn";
  }

  function updLoadSettings() {
    if (!UC) { updState.settings = { token: "", saved_at: "" }; return; }
    let raw = null;
    try { raw = localStorage.getItem(UC.CFG_KEY); } catch (e) { updState.storageOk = false; }
    updState.settings = UC.normalizeSettings(raw);
  }

  function updPersistSettings(s) {
    if (!UC) return false;
    try {
      localStorage.setItem(UC.CFG_KEY, JSON.stringify({ token: s.token, saved_at: s.saved_at || "" }));
      updState.storageOk = true;
      return true;
    } catch (e) { updState.storageOk = false; return false; }
  }

  function updSetCfgMsg(msg, type) { updState.cfgMsg = msg || ""; updState.cfgMsgType = type || "muted"; }

  function updRenderConfirm() {
    const box = $("update-confirm");
    if (!box) return;
    const c = updState.confirm;
    const show = !!c && !updState.busy;
    box.classList.toggle("hidden", !show);
    if (!show) return;
    const t = $("upd-confirm-title");
    if (t) t.textContent = c.title || "确认继续更新";
    const x = $("upd-confirm-text");
    if (x) x.textContent = c.message || "";
  }

  function updClearConfirm() {
    updState.confirm = null;
    updRenderConfirm();
  }

  function updRenderResult() {
    const box = $("update-result");
    if (!box || !UC) return;
    const r = updState.result;
    if (!r || updState.busy) { box.classList.add("hidden"); box.innerHTML = ""; return; }
    box.classList.remove("hidden");
    const tabs = Array.isArray(r.tabs) ? r.tabs : [];
    const items = Array.isArray(r.items) ? r.items : [];
    let html = '<div class="upd-res-head"><div class="upd-res-titles"><b class="upd-res-title">' + esc(r.headline || "更新完成") + '</b>'
      + '<span class="muted small upd-res-sub">' + esc(r.sub || "")
      + (r.durationSec ? " · 本次运行耗时 " + esc(UC.formatDuration(r.durationSec)) + "（含排队/构建）" : "")
      + (r.runId ? " · 运行 #" + esc(r.runId) : "") + '</span></div>'
      + '<button class="btn ghost" id="update-result-close" type="button">收起摘要</button></div>';
    if (items.length) {
      html += '<div class="upd-res-section-title">本次更新了哪些数据 / 内容</div><ul class="upd-items">'
        + items.map((it) => '<li><span class="upd-k">' + esc(it.k) + '</span><span class="upd-v">' + esc(it.v) + '</span></li>').join("")
        + '</ul>';
    }
    if (tabs.length) {
      html += '<div class="upd-res-section-title">对七个功能分区的影响</div><div class="upd-tabs">'
        + tabs.map((t) => '<div class="upd-tab-row"><span class="upd-tag ' + updTagClass(t.tag) + '">' + esc(t.tag) + '</span>'
          + '<b class="upd-tab-name">' + esc(t.name || t.key) + '</b><span class="upd-tab-text">' + esc(t.text || "") + '</span></div>').join("")
        + '</div>';
    }
    if (r.fallback) {
      html += '<div class="notice" style="margin:8px 0 0">' + esc(r.note || "未能读取到新数据包，无法生成分项影响；请稍后刷新页面查看最新数据。") + '</div>';
    }
    html += '<div class="muted small upd-res-foot">数据已由 GitHub Actions 重新生成并发布；摘要仅展示，不构成投资建议。'
      + (r.runUrl ? ' <a href="' + esc(r.runUrl) + '" target="_blank" rel="noopener">查看本次 Actions 运行</a>' : '') + '</div>';
    box.innerHTML = html;
    const closeBtn = $("update-result-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        updState.result = null;
        try { sessionStorage.removeItem(UC.RESULT_KEY); } catch (e) {}
        updRenderResult();
      });
    }
  }

  function updPaintProgress() {
    const prog = $("update-progress");
    if (!prog || !UC) return;
    if (!updState.busy) { prog.classList.add("hidden"); return; }
    prog.classList.remove("hidden");
    const p = updState.progress || {};
    const pct = Math.max(0, Math.min(100, Math.round(p.percent == null ? 0 : p.percent)));
    $("upd-stage").textContent = p.stage || "准备中…";
    const etaText = pct >= 100 ? "即将完成" : (p.etaSec == null ? "估算中…" : UC.formatEta(p.etaSec));
    $("upd-nums").textContent = pct + "% · 预计剩余 " + etaText;
    $("upd-bar-fill").style.width = pct + "%";
    $("upd-bar").setAttribute("aria-valuenow", String(pct));
    const parts = [];
    if (updState.startedAt) parts.push("已用时 " + UC.formatDuration(Math.max(0, Math.round((Date.now() - updState.startedAt) / 1000))));
    if (updState.runId) parts.push("运行 #" + updState.runId);
    if (updState.attachedNote) parts.push(updState.attachedNote);
    parts.push("完成后自动载入新数据并展示更新摘要");
    $("upd-meta").innerHTML = esc(parts.join(" · ")) + (updState.runUrl ? ' · <a href="' + esc(updState.runUrl) + '" target="_blank" rel="noopener">查看 Actions 运行</a>' : "");
  }

  function updRenderBar() {
    if (!UC || !$("update-bar")) return;
    const s = updState.settings || { token: "" };
    const tokenOk = !!(s.token && UC.validateSettings(s).ok);
    const p = updState.progress || {};
    const pct = updState.busy ? Math.max(0, Math.min(100, Math.round(p.percent == null ? 0 : p.percent))) : 0;
    const hint = $("update-hint");
    if (hint) {
      hint.innerHTML = tokenOk
        ? 'Token <b>' + esc(UC.maskToken(s.token)) + '</b>（仅存本机浏览器）· 点击触发云端刷新（约 20~25 分钟）'
        : '尚未配置 GitHub Token —— 点「手动更新」或「更新设置」填写后即可触发云端刷新';
    }
    const btn = $("update-btn");
    if (btn) {
      btn.disabled = !!updState.busy;
      btn.classList.toggle("running", !!updState.busy);
      btn.textContent = !updState.busy
        ? "手动更新"
        : (updState.phase === "preparing" ? "触发中…" : updState.phase === "fetching" ? "载入新数据…" : "更新中 " + pct + "%");
    }
    const cfg = $("update-config");
    if (cfg) cfg.classList.toggle("hidden", !updState.configOpen);
    const tog = $("update-config-toggle");
    if (tog) tog.setAttribute("aria-expanded", updState.configOpen ? "true" : "false");
    const keyInput = $("upd-token-input");
    if (keyInput) keyInput.placeholder = tokenOk ? "已保存 " + UC.maskToken(s.token) + "（留空则保留）" : "github_pat_...（保存后只显示掩码）";
    const cm = $("upd-cfg-msg");
    if (cm) {
      cm.innerHTML = updState.cfgMsg
        ? '<span class="' + (updState.cfgMsgType === "error" ? "upd-err" : updState.cfgMsgType === "ok" ? "upd-ok" : "muted") + '">' + esc(updState.cfgMsg) + "</span>"
        : "";
    }
    updPaintProgress();
    const errBox = $("update-error");
    if (errBox) {
      const show = !!updState.error && !updState.busy;
      errBox.classList.toggle("hidden", !show);
      if (show) {
        $("update-error-text").innerHTML = esc(updState.error)
          + (updState.errorUrl ? ' <a href="' + esc(updState.errorUrl) + '" target="_blank" rel="noopener">查看 Actions</a>' : "");
      }
    }
    updRenderResult();
    updRenderConfirm();
  }

  function updFail(msg, url) {
    if (updState.pollTimer) { clearTimeout(updState.pollTimer); updState.pollTimer = null; }
    updState.busy = false;
    updState.phase = "failed";
    updState.error = msg || "更新失败";
    updState.errorUrl = url || updState.runUrl || "";
    updState.progress = null;
    updRenderBar();
  }

  function updTrack(run) {
    updState.runId = run && run.id ? run.id : null;
    updState.runUrl = (run && run.html_url) || "";
    updState.phase = "running";
    updState.progress = { percent: 0, stage: "排队中：等待 GitHub 分配运行器", etaSec: null };
    const t0 = run && (run.run_started_at || run.created_at);
    if (t0) { const ms = Date.parse(t0); if (!isNaN(ms)) updState.startedAt = ms; }
    if (!updState.startedAt) updState.startedAt = Date.now();
    updRenderBar();
    updPoll();
  }

  async function updFinishSuccess() {
    updState.phase = "fetching";
    updState.progress = { percent: 100, stage: "发布完成，正在载入新数据…", etaSec: 0 };
    updRenderBar();
    let fresh = null;
    for (let i = 0; i < 6; i++) {
      try {
        const resp = await fetch("data/bundle.js?t=" + Date.now(), { cache: "no-store" });
        if (resp && resp.ok) {
          const txt = await resp.text();
          const d = UC.parseBundleText(txt);
          if (d && UC.isNewerBundle(DATA, d)) { fresh = d; break; }
        }
      } catch (e) { /* file:// 或网络异常：走下方兜底 */ }
      await updSleep(4000);
    }
    if (fresh) {
      let summary = null;
      try { summary = UC.summarizeUpdate(DATA, fresh); } catch (e) { summary = null; }
      if (summary) {
        summary.runId = updState.runId;
        summary.runUrl = updState.runUrl;
        summary.durationSec = updState.startedAt ? Math.round((Date.now() - updState.startedAt) / 1000) : 0;
        summary.finished_at = new Date().toISOString();
        try {
          sessionStorage.setItem(UC.BUNDLE_KEY, JSON.stringify(fresh));
          sessionStorage.setItem(UC.RESULT_KEY, JSON.stringify(summary));
        } catch (e) { /* 存储不可用则直接展示（不重载） */
          updState.busy = false; updState.phase = "idle"; updState.result = summary; updRenderBar();
          return;
        }
        location.reload();
        return;
      }
    }
    updState.busy = false; updState.phase = "idle"; updState.error = "";
    updState.result = {
      fallback: true,
      headline: "更新已成功完成并发布",
      sub: "但未能从当前页面读取到新数据包" + (location.protocol === "file:" ? "（本地 file:// 打开无法读取；请刷新或改用线上页面）" : "（CDN 可能尚未刷新）"),
      runId: updState.runId, runUrl: updState.runUrl,
      durationSec: updState.startedAt ? Math.round((Date.now() - updState.startedAt) / 1000) : 0,
      items: [], tabs: [],
      note: "请稍等几十秒后刷新页面查看最新数据；GitHub Pages 通常 1 分钟内生效。若反复如此请打开 Actions 运行核对。",
    };
    updRenderBar();
  }

  async function updPoll() {
    if (!UC || !updState.busy || !updState.runId) return;
    const token = (updState.settings && updState.settings.token) || "";
    try {
      const res = await Promise.all([
        UC.getRun(updState.runId, { token: token }),
        UC.getJobs(updState.runId, { token: token }),
      ]);
      if (!updState.busy) return;
      const run = res[0], jobs = res[1];
      updState.pollFails = 0;
      if (run && run.html_url) updState.runUrl = run.html_url;
      updState.progress = UC.computeProgress(run, jobs, Date.now());
      if (run && run.status === "completed") {
        if (run.conclusion === "success") { await updFinishSuccess(); return; }
        updFail("更新运行未成功（GitHub Actions 结论：" + UC.conclusionLabel(run.conclusion) + "）。可点「重试」再次触发，或打开 Actions 日志查看失败原因。", run.html_url);
        return;
      }
      updRenderBar();
      updState.pollTimer = setTimeout(updPoll, UC.POLL_MS);
    } catch (e) {
      updState.pollFails += 1;
      if (updState.pollFails >= 3) {
        updFail("查询更新进度失败：" + (e && e.message ? e.message : String(e)), updState.runUrl);
        return;
      }
      updRenderBar();
      updState.pollTimer = setTimeout(updPoll, UC.POLL_MS);
    }
  }

  async function updStart(opts) {
    if (!UC || updState.busy) return;
    const v = UC.validateSettings(updState.settings || {});
    if (!v.ok) {
      updState.confirm = null;
      updRenderConfirm();
      updState.configOpen = true;
      updSetCfgMsg("请先保存 GitHub Token：" + v.error, "error");
      updRenderBar();
      const conf = $("update-config");
      if (conf) conf.scrollIntoView({ block: "nearest", behavior: "smooth" });
      const inp = $("upd-token-input");
      if (inp) inp.focus();
      return;
    }
    if (!(opts && opts.confirmed)) {
      let guard = null;
      try { guard = UC.updateGuard(Date.now(), DATA || window.QUANT_DATA || {}); } catch (e) { guard = null; }
      if (guard && guard.needConfirm) {
        updState.confirm = { title: guard.title, message: guard.message, kind: guard.kind };
        updState.error = ""; updState.errorUrl = "";
        updRenderBar();
        const box = $("update-confirm");
        if (box && box.scrollIntoView) box.scrollIntoView({ block: "nearest", behavior: "smooth" });
        const ok = $("upd-confirm-ok");
        if (ok) ok.focus();
        return;
      }
    }
    updState.confirm = null;
    if (updState.pollTimer) { clearTimeout(updState.pollTimer); updState.pollTimer = null; }
    updState.busy = true; updState.phase = "preparing";
    updState.error = ""; updState.errorUrl = ""; updState.attachedNote = "";
    updState.progress = { percent: 0, stage: "正在连接 GitHub…", etaSec: null };
    updState.startedAt = Date.now(); updState.runId = null; updState.runUrl = ""; updState.pollFails = 0;
    updState.result = null;
    try { sessionStorage.removeItem(UC.RESULT_KEY); } catch (e) {}
    updRenderBar();
    const token = v.settings.token;
    try {
      const runs = await UC.listRuns({ token: token });
      if (!updState.busy) return;
      const active = UC.pickActiveRun(runs);
      if (active) {
        updState.attachedNote = "检测到已有更新任务在运行，已接入其进度";
        updTrack(active);
        return;
      }
      const prevLatest = runs.reduce((m, r) => Math.max(m, Number(r && r.id) || 0), 0);
      updState.prevLatestId = prevLatest;
      updState.progress.stage = "已提交更新请求，等待 GitHub 创建运行…";
      updRenderBar();
      await UC.dispatchUpdate({ token: token });
      let found = null;
      for (let i = 0; i < 12; i++) {
        await updSleep(i === 0 ? 1800 : 2500);
        const list = await UC.listRuns({ token: token });
        found = UC.findNewRun(list, prevLatest);
        if (found) break;
      }
      if (!updState.busy) return;
      if (!found) {
        updFail("更新请求已提交，但 20 秒内未看到新的运行记录（GitHub 可能有延迟）。请稍候重试，或打开 Actions 页面查看。",
          "https://github.com/" + UC.REPO.owner + "/" + UC.REPO.name + "/actions");
        return;
      }
      updTrack(found);
    } catch (e) {
      updFail((e && e.message ? e.message : String(e)) || "触发更新失败", "");
    }
  }

  function initUpdateCenter() {
    if (!UC || !$("update-bar")) return;
    updLoadSettings();
    try {
      const rr = sessionStorage.getItem(UC.RESULT_KEY);
      if (rr) updState.result = JSON.parse(rr);
    } catch (e) { updState.result = null; }
    const btn = $("update-btn");
    if (btn) btn.addEventListener("click", () => { updStart(); });
    const retry = $("update-retry-btn");
    if (retry) retry.addEventListener("click", () => { updStart({ confirmed: true }); });
    const confirmOk = $("upd-confirm-ok");
    if (confirmOk) confirmOk.addEventListener("click", () => {
      updClearConfirm();
      updStart({ confirmed: true });
    });
    const confirmCancel = $("upd-confirm-cancel");
    if (confirmCancel) confirmCancel.addEventListener("click", () => {
      updClearConfirm();
      const b = $("update-btn");
      if (b) b.focus();
    });
    const tog = $("update-config-toggle");
    if (tog) tog.addEventListener("click", () => { updState.configOpen = !updState.configOpen; updSetCfgMsg("", "muted"); updRenderBar(); });
    const openCfg = $("update-open-config");
    if (openCfg) openCfg.addEventListener("click", () => {
      updState.configOpen = true; updRenderBar();
      const inp = $("upd-token-input"); if (inp) inp.focus();
    });
    const saveBtn = $("upd-token-save");
    if (saveBtn) saveBtn.addEventListener("click", () => {
      const inp = $("upd-token-input");
      const val = ((inp && inp.value) || "").trim();
      const existing = (updState.settings && updState.settings.token) || "";
      if (!val && existing && UC.validateSettings({ token: existing }).ok) {
        updSetCfgMsg("输入为空，已保留现有 Token（" + UC.maskToken(existing) + "）。", "ok");
        updRenderBar();
        return;
      }
      const v = UC.validateSettings({ token: val });
      if (!v.ok) { updSetCfgMsg("保存失败：" + v.error, "error"); updRenderBar(); return; }
      const s = { token: v.settings.token, saved_at: new Date().toISOString().replace("T", " ").slice(0, 19) };
      updState.settings = s;
      const stored = updPersistSettings(s);
      if (inp) inp.value = "";
      updSetCfgMsg(stored
        ? "已保存到本机浏览器（" + UC.maskToken(s.token) + "）；仅用于触发/查询 GitHub Actions，不写入仓库与页面数据。" + (updState.storageOk ? "" : "")
        : "浏览器 localStorage 不可用，Token 仅保留在当前页面（刷新即失效）。", stored ? "ok" : "error");
      updRenderBar();
    });
    const clearBtn = $("upd-token-clear");
    if (clearBtn) clearBtn.addEventListener("click", () => {
      updState.settings = { token: "", saved_at: "" };
      try { localStorage.removeItem(UC.CFG_KEY); } catch (e) { updState.storageOk = false; }
      const inp = $("upd-token-input"); if (inp) inp.value = "";
      updSetCfgMsg("已清除本机保存的 GitHub Token。", "ok");
      updRenderBar();
    });
    setInterval(() => { if (updState.busy) updPaintProgress(); }, 1000);
    updRenderBar();
    // 页面加载时若已配置 Token：轻量检查是否有进行中的更新，自动接入进度
    const s0 = updState.settings || {};
    if (s0.token && UC.validateSettings(s0).ok) {
      UC.listRuns({ token: s0.token }).then((runs) => {
        if (updState.busy) return;
        const active = UC.pickActiveRun(runs);
        if (active) {
          updState.busy = true;
          updState.attachedNote = "检测到进行中的更新任务，已自动接入进度";
          updState.error = ""; updState.errorUrl = "";
          updTrack(active);
        }
      }).catch(() => {});
    }
  }

  // ================= AI 自动分析 / 实时行情 / AI 调参（v0.21） =================
  const AO = window.AIOps || null;
  const METRIC_CN = {
    annualized_return: "年化收益", excess_annualized_return: "年化超额", daily_win_rate: "日胜率",
    excess_daily_win_rate: "超额日胜率", max_drawdown: "最大回撤", sharpe: "Sharpe",
    total_return: "累计收益", information_ratio: "信息比率",
  };
  const autoState = {
    enabled: false, busy: false, busyKind: "", busyText: "", quoteBusy: false,
    snapshot: null, lastReport: null, lastError: "",
    reportOpen: false, dialog: null, dialogKey: null,
    sched: { done: {} }, pending: [], remoteLedger: null, tuning: null,
    tuneBusy: false, tuneRun: null, tickTimer: null, lastManualAt: 0,
    tuneStatus: "", tuneStatusTone: "",
  };

  function aoReadJson(key) { try { const raw = localStorage.getItem(key); return raw ? JSON.parse(raw) : null; } catch (e) { return null; } }
  function aoWriteJson(key, val) { try { localStorage.setItem(key, JSON.stringify(val)); return true; } catch (e) { return false; } }
  function aoEl(id) { return document.getElementById(id); }

  function aoLoad() {
    if (!AO) return;
    const a = aoReadJson(AO.KEYS.auto) || {};
    autoState.enabled = !!a.enabled;
    autoState.snapshot = aoReadJson(AO.KEYS.snapshot) || null;
    const sch = aoReadJson(AO.KEYS.schedule) || {};
    autoState.sched = { done: (sch && sch.done && typeof sch.done === "object") ? sch.done : {} };
    // 清理 30 天前的时点记录，避免 localStorage 无限增长
    const cutoff = Date.now() - 30 * 86400 * 1000;
    Object.keys(autoState.sched.done).forEach((k) => {
      const v = autoState.sched.done[k];
      if (!v || (v.at && Number(v.at) < cutoff)) delete autoState.sched.done[k];
    });
    autoState.lastReport = aoReadJson(AO.KEYS.report) || null;
    const pending = aoReadJson(AO.KEYS.pending);
    autoState.pending = Array.isArray(pending) ? pending : [];
    autoState.remoteLedger = aoReadJson(AO.KEYS.remoteLedger) || null;
  }

  function aoAiOk() { return !!(LocalAI && LocalAI.isAiAllowedLocation()); }
  function aoAiReady() { return !!(AO && LocalAI && AIProto && aoAiOk() && aiHasKey()); }

  function aoPrereqText() {
    if (!AO) return { ok: false, tone: "error", text: "AI 运维组件未加载（缺少 assets/ai-ops.js）" };
    if (!aoAiOk()) return { ok: false, tone: "warn", text: "当前页面环境不支持 AI：请使用 https 线上页面、本机 file:// 或 localhost 打开。" };
    if (!LocalAI || !AIProto) return { ok: false, tone: "error", text: "AI 组件未加载（ai-local.js / ai-protocol.js）" };
    if (aiState.storageMode === "vault_locked" && !aiHasKey()) return { ok: false, tone: "warn", text: "密钥已加密保存待解锁：点击右上角「AI添加」输入口令解锁后可用。" };
    if (!aiHasKey()) return { ok: false, tone: "warn", text: "未配置 AI API Key：点击右上角「AI添加」填写并测试连接后可用。" };
    return { ok: true, tone: "", text: "" };
  }

  function aoRenderAutoBar() {
    const tog = $("auto-analysis-toggle");
    const stateEl = $("auto-analysis-state");
    const statusEl = $("auto-status");
    const refreshBtn = $("refresh-now-btn");
    const repBtn = $("auto-report-toggle");
    if (!statusEl || !tog) return;
    const pre = aoPrereqText();
    tog.checked = !!autoState.enabled;
    if (stateEl) stateEl.textContent = autoState.enabled ? "运行中" : "已关闭";
    tog.disabled = !AO || !aoAiOk();
    if (refreshBtn) {
      refreshBtn.disabled = !!autoState.busy;
      refreshBtn.textContent = autoState.busy ? (autoState.busyKind === "auto" ? "自动分析中…" : "刷新分析中…") : "立即刷新行情";
    }
    if (repBtn) {
      const has = !!autoState.lastReport;
      repBtn.classList.toggle("hidden", !has);
      repBtn.textContent = autoState.reportOpen ? "收起报告" : "最新报告";
      repBtn.setAttribute("aria-expanded", autoState.reportOpen ? "true" : "false");
    }
    const snapText = autoState.snapshot ? AO.summarizeSnapshot(autoState.snapshot) : "尚无实时行情快照";
    const parts = [];
    if (!pre.ok) {
      parts.push(pre.text);
      if (autoState.enabled) parts.push("（开关已保存为开启，但配置就绪后才会执行）");
    } else if (autoState.busy) {
      parts.push((autoState.busyKind === "auto" ? "自动分析" : "手动刷新") + "进行中：" + (autoState.busyText || "处理中…"));
    } else if (autoState.enabled) {
      const nx = AO.nextSlotInfo(Date.now());
      parts.push("运行中：交易时段每 5 分钟抓取实时行情；下次自动分析 " + (nx ? nx.atText + "（" + nx.label + "）" : "—"));
    } else {
      parts.push("已关闭：开启后工作日 09:00 / 12:40 / 14:30 / 21:00 自动分析，交易时段每 5 分钟抓取实时行情；关闭即停止全部定时任务");
    }
    parts.push("行情：" + snapText);
    if (autoState.lastError) parts.push("提示：" + autoState.lastError);
    if (autoState.lastReport) parts.push("最近报告：" + (autoState.lastReport.created_at || "—") + " · " + (autoState.lastReport.trigger === "auto" ? "自动 · " + (autoState.lastReport.slot || "") : "手动") + (autoState.lastReport.ok ? "" : "（失败）"));
    statusEl.textContent = parts.join(" · ");
    statusEl.className = "auto-status" + (autoState.lastError ? " warn" : (!pre.ok ? " warn" : ""));
  }

  function aoRenderReport() {
    const box = $("auto-report");
    if (!box) return;
    const r = autoState.lastReport;
    if (!r) { box.classList.add("hidden"); box.innerHTML = ""; return; }
    box.classList.toggle("hidden", !autoState.reportOpen);
    if (!autoState.reportOpen) return;
    box.innerHTML = aoReportHtml(r);
  }

  function aoReportHtml(r) {
    if (!r) return "";
    const p = r.parsed;
    const ok = r.ok && p && typeof p === "object";
    const triggerTxt = r.trigger === "auto" ? `自动分析 · ${r.slot || ""} ${r.slot_label || ""}`.trim() : "手动立即刷新";
    let html = `<div class="auto-report-head">
      <div class="auto-report-titles"><b>${esc(r.trigger === "auto" ? "AI 自动分析报告" : "AI 行情分析报告")}</b>
      <span class="chip accent">${esc(triggerTxt)}</span>
      <span class="chip">数据日 ${esc(r.date || "—")}</span>
      <span class="muted small">生成于 ${esc(r.created_at || "—")} · ${esc(r.meta || "")}</span></div>
      <button class="btn ghost" id="auto-report-close" type="button">收起</button>
    </div>`;
    if (r.snapshot_brief) html += `<div class="auto-snap">行情快照：${esc(r.snapshot_brief)}${r.market_status ? " · 市场状态：" + esc(r.market_status) : ""}</div>`;
    if (r.fetch_error) html += `<div class="notice" style="margin:0 0 8px">行情/快讯部分来源抓取失败（已使用可用数据）：${esc(r.fetch_error)}</div>`;
    if (ok) {
      html += `<div class="ai-badge-row"><span class="ai-badge ok">AI 协议校验通过</span>${r.repaired ? '<span class="ai-badge">已按协议自动修复 1 次</span>' : ""}${(r.warnings || []).length ? `<span class="ai-badge warn">需复核 ${r.warnings.length} 项</span>` : ""}</div>`;
      html += `<div class="ai-summary">${esc(String(p.summary || ""))}</div>`;
      html += aiListBlock("关键要点（数据事实）", p.key_points);
      html += aiListBlock("关注建议（研究性提示，非买卖指令）", p.suggestions);
      html += aiListBlock("风险提示", p.risks);
      html += aiListBlock("数据缺口", p.data_gaps);
      const cites = Array.isArray(p.citations) ? p.citations : [];
      if (cites.length) html += `<div class="ai-block"><div class="ai-block-title">数据引用（原样列出，可对照核查）</div><ul class="ai-cites">${cites.map((c) => `<li><span>${esc(String((c && c.claim) || ""))}</span> <span class="ai-cite-refs">${((c && c.refs) || []).map((x) => `<code>${esc(String(x))}</code>`).join(" ")}</span></li>`).join("")}</ul></div>`;
      if ((r.warnings || []).length) html += `<div class="ai-warn-block">${r.warnings.map((w) => `<div>· ${esc(String(w))}</div>`).join("")}</div>`;
      if (p.compliance) html += `<div class="ai-note">${esc(String(p.compliance))}</div>`;
    } else {
      const errs = (r.errors && r.errors.length ? r.errors : ["分析失败"]).slice(0, 4).map((e) => esc(String(e))).join("；");
      html += `<div class="notice danger" style="margin:0 0 8px"><b>本次 AI 分析未生成有效报告</b>：${errs}<div class="muted small" style="margin-top:4px">可稍后重试（检查网络 / API 密钥 / 配额）；自动分析失败不会阻塞后续时点。</div></div>`;
    }
    html += `<details class="fold ai-raw-fold"><summary>原始输出与用量</summary><div class="fold-body"><pre class="ai-raw">${esc(r.text || "")}</pre>${r.usageNote ? `<div class="muted small" style="margin-top:6px">${esc(r.usageNote)}</div>` : ""}</div></details>`;
    html += `<div class="ai-disclaimer">以上内容由 AI 按《AI 研究协议》基于实时行情快照、页面数据与公开新闻生成，仅作研究参考，不构成投资建议；不构成买卖指令，不会自动交易或写入任何策略。</div>`;
    return html;
  }

  function aoSaveReport(report) {
    if (!AO) return;
    autoState.lastReport = report;
    autoState.reportOpen = true;
    aoWriteJson(AO.KEYS.report, report);
    try {
      const list = aoReadJson(AO.KEYS.reports);
      const arr = Array.isArray(list) ? list : [];
      arr.unshift({ id: report.id, created_at: report.created_at, trigger: report.trigger, slot: report.slot, ok: report.ok, date: report.date, summary: report.parsed && report.parsed.summary ? String(report.parsed.summary).slice(0, 200) : "" });
      aoWriteJson(AO.KEYS.reports, arr.slice(0, 12));
    } catch (e) { /* 忽略归档失败 */ }
    aoRenderReport();
  }

  async function aoFetchSnapshot(reason) {
    if (!AO) throw new Error("AIOps 未加载");
    if (autoState.quoteBusy) return autoState.snapshot;
    autoState.quoteBusy = true;
    try {
      const res = await AO.fetchRealtime({ timeoutMs: 9000 });
      autoState.snapshot = res.snapshot;
      aoWriteJson(AO.KEYS.snapshot, res.snapshot);
      autoState.lastError = "";
      return res.snapshot;
    } catch (e) {
      autoState.lastError = "实时行情抓取失败：" + (e && e.message ? e.message : String(e));
      throw e;
    } finally {
      autoState.quoteBusy = false;
      aoRenderAutoBar();
    }
  }

  async function aoQuotePoll() {
    if (!autoState.enabled || autoState.quoteBusy || autoState.busy || !AO) return;
    if (!AO.inTradingSession(Date.now())) return;
    const last = autoState.snapshot && autoState.snapshot.fetched_ms ? Number(autoState.snapshot.fetched_ms) : 0;
    if (Date.now() - last < AO.QUOTE_POLL_MS - 20000) return;
    try { await aoFetchSnapshot("poll"); } catch (e) { /* 状态栏提示，等待下一个 5 分钟周期 */ }
  }

  async function aoRunAnalysis(opts) {
    const o = opts || {};
    const trigger = o.trigger || "manual";
    if (!AO) return;
    const pre = aoPrereqText();
    if (!pre.ok) { autoState.lastError = pre.text; aoRenderAutoBar(); if (pre.tone === "warn" && aoAiOk()) aiOpenAccess(true); return; }
    if (autoState.busy) { autoState.lastError = "已有分析任务在进行中，请等待本次完成（防重复触发）"; aoRenderAutoBar(); return; }
    if (aiState.busy) { autoState.lastError = "AI 正在执行其他任务（复盘/提案），请稍后再试"; aoRenderAutoBar(); return; }
    if (trigger === "manual" && Date.now() - autoState.lastManualAt < 8000) { autoState.lastError = "刚刚已触发过手动刷新，请稍候再试"; aoRenderAutoBar(); return; }
    const v = LocalAI.validateSettings(aiState.settings);
    if (!v.ok) { autoState.lastError = "当前 AI 设置无效："; aiOpenAccess(true); return; }
    const now = Date.now();
    const nowParts = AO.bjParts(now);
    const slot = o.slot || null;
    const slotCfg = slot ? AO.slotCfg(slot) : null;
    autoState.busy = true;
    autoState.busyKind = trigger;
    autoState.busyText = "正在抓取实时行情与快讯…";
    autoState.lastError = "";
    autoState.lastManualAt = trigger === "manual" ? now : autoState.lastManualAt;
    aoRenderAutoBar();
    let snap = null;
    let fetchErr = "";
    try {
      try {
        snap = await aoFetchSnapshot(trigger);
      } catch (e) {
        fetchErr = (e && e.message ? e.message : String(e)) || "未知错误";
        snap = autoState.snapshot || null;
      }
      if (!snap) {
        throw Object.assign(new Error("实时行情与快讯全部抓取失败（" + fetchErr + "），请检查网络后重试"), { code: "realtime" });
      }
      autoState.busyText = "正在调用 AI 生成市场分析（market_brief，约 10~30 秒）…";
      aoRenderAutoBar();
      const session = AO.buildSessionInfo(now, slot);
      if (slotCfg) { session.slot = slot; session.slot_label = slotCfg.label; session.hint = slotCfg.hint; }
      else { session.slot = null; session.slot_label = (o.label || "手动刷新"); }
      const extraNews = (AIProto && typeof AIProto.newsForPrompt === "function")
        ? AIProto.newsForPrompt(DATA && DATA.news, { maxDates: 1, perDate: 4, summaryChars: 40 })
        : [];
      const payload = AO.buildMarketPayload(DATA, snap, session, extraNews);
      const t0 = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
      const out = await AIProto.runTask({ task: "market_brief", payload: payload, settings: aiState.settings, callChat: LocalAI.callChat });
      const res = out.res || {};
      const validation = out.validation || { ok: false, errors: ["校验器无返回"], warnings: [] };
      const ms = Math.round(((typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now()) - t0);
      const usage = res.usage || {};
      const report = {
        id: "r-" + now,
        created_at: AO.bjText(now),
        trigger: trigger, slot: slot || null, slot_label: session.slot_label || "手动刷新",
        date: session.date,
        ok: !!validation.ok, errors: validation.errors || [], warnings: validation.warnings || [],
        parsed: res.parsed || null, text: res.text || "", repaired: !!out.repaired,
        meta: `model=${res.model || "—"} · 用时 ${ms}ms · tokens=${usage.total_tokens == null ? "—" : usage.total_tokens} · 尝试 ${out.attempts || 1} 次${out.repaired ? "（含 1 次协议修复）" : ""}`,
        usageNote: `prompt_tokens=${usage.prompt_tokens == null ? "—" : usage.prompt_tokens} / completion_tokens=${usage.completion_tokens == null ? "—" : usage.completion_tokens} / total_tokens=${usage.total_tokens == null ? "—" : usage.total_tokens}`,
        quote_time: snap.quote_time || null, fetched_at: snap.fetched_at || null,
        market_status: snap.market_status || null,
        snapshot_brief: AO.summarizeSnapshot(snap),
        fetch_error: fetchErr || null,
      };
      aoSaveReport(report);
      autoState.lastError = !validation.ok
        ? "AI 输出未通过协议校验：" + ((validation.errors || []).slice(0, 3).join("；") || "输出不符合协议")
        : (fetchErr ? "行情/快讯部分来源失败（已用可用数据）：" + fetchErr : "");
      if (trigger === "auto" && slot) aoMarkSlot(session.date, slot, validation.ok ? "ok" : "error");
    } catch (e) {
      const msg = (e && e.code === "realtime") ? (e.message || String(e)) : aiErrorText(e);
      const report = {
        id: "r-" + now, created_at: AO.bjText(now), trigger: trigger, slot: slot || null,
        slot_label: (slotCfg && slotCfg.label) || (o.label || "手动刷新"), date: nowParts.date,
        ok: false, errors: [msg], warnings: [], parsed: null, text: "", meta: "", usageNote: "",
        quote_time: (autoState.snapshot && autoState.snapshot.quote_time) || null,
        fetched_at: null, market_status: AO.sessionLabel(now),
        snapshot_brief: autoState.snapshot ? AO.summarizeSnapshot(autoState.snapshot) : "无可用行情快照",
        fetch_error: fetchErr || null,
      };
      aoSaveReport(report);
      autoState.lastError = msg;
      if (trigger === "auto" && slot) aoMarkSlot(nowParts.date, slot, "error");
    } finally {
      autoState.busy = false; autoState.busyKind = ""; autoState.busyText = "";
      aoRenderAutoBar();
      aoRenderReport();
    }
  }

  function aoMarkSlot(date, slot, status) {
    if (!AO || !date || !slot) return;
    autoState.sched.done[date + "|" + slot] = { at: Date.now(), slot: slot, status: status || "ok" };
    aoWriteJson(AO.KEYS.schedule, autoState.sched);
  }

  function aoStartTimer() {
    if (autoState.tickTimer) return;
    autoState.tickTimer = setInterval(aoTick, 30000);
    aoTick();
  }
  function aoStopTimer() {
    if (autoState.tickTimer) { clearInterval(autoState.tickTimer); autoState.tickTimer = null; }
  }

  function aoTick() {
    if (!AO) return;
    aoRenderAutoBar();
    if (!autoState.enabled) return;
    if (!aoAiReady()) return;
    aoQuotePoll();
    if (autoState.busy || autoState.tuneBusy || aiState.busy) return;
    const now = Date.now();
    const due = AO.dueSlot(now, autoState.sched.done);
    if (!due) return;
    // 更早的漏跑时点：标记为 skipped（只补最近一个）
    due.missedKeys.forEach((k) => { autoState.sched.done[k] = { at: now, slot: k.split("|")[1], status: "skipped" }; });
    // 跨标签页防重复：写入占用标记后重新读取校验（若被其他标签页抢先占用则放弃）
    autoState.sched.done[due.key] = { at: now, slot: due.slot, status: "running" };
    aoWriteJson(AO.KEYS.schedule, autoState.sched);
    const fresh = aoReadJson(AO.KEYS.schedule) || {};
    const claimed = fresh.done && fresh.done[due.key];
    if (!claimed || Number(claimed.at) !== now || claimed.status !== "running") {
      autoState.sched.done = (fresh.done && typeof fresh.done === "object") ? fresh.done : autoState.sched.done;
      aoRenderAutoBar();
      return;
    }
    aoRunAnalysis({ trigger: "auto", slot: due.slot, label: due.label });
  }

  function aoSetAuto(on, opts) {
    const o = opts || {};
    if (!AO) return false;
    if (on) {
      if (!aoAiOk()) { autoState.lastError = "当前页面环境不支持 AI：请使用 https 线上页面、本机 file:// 或 localhost 打开"; aoRenderAutoBar(); return false; }
      if (!LocalAI || !AIProto || !aiHasKey()) {
        autoState.lastError = (aiState.storageMode === "vault_locked") ? "密钥待解锁：请先在「AI添加」输入口令解锁" : "尚未配置 API Key：请先在「AI添加」填写并测试连接";
        aoRenderAutoBar();
        aiOpenAccess(true);
        return false;
      }
    }
    autoState.enabled = !!on;
    aoWriteJson(AO.KEYS.auto, { enabled: autoState.enabled, updated_at: new Date().toISOString() });
    if (autoState.enabled) {
      // 开启时不补跑今天已过去的时点（避免点开关就立刻产生一次 AI 调用）；只等下一个时点到来自动执行
      const now = Date.now();
      const p = AO.bjParts(now);
      AO.SLOTS.forEach((s) => {
        const key = AO.slotKey(p.date, s.slot);
        if (s.slot <= p.hhmm && !autoState.sched.done[key]) {
          autoState.sched.done[key] = { at: now, slot: s.slot, status: "skipped_on_enable" };
        }
      });
      aoWriteJson(AO.KEYS.schedule, autoState.sched);
      aoStartTimer();
      // 首次开启：若尚无快照（或交易时段内），立即抓一次实时行情（不调用 AI，不产生费用）
      if ((!autoState.snapshot || AO.inTradingSession(now)) && !autoState.quoteBusy) {
        aoFetchSnapshot("enable").catch(() => {});
      }
    } else {
      aoStopTimer();
    }
    aoRenderAutoBar();
    return true;
  }

  // ---- 通用 AI 对话框 ----
  function aiDialogOpen(cfg) {
    const bd = $("ai-dialog-backdrop");
    if (!bd) return;
    autoState.dialog = Object.assign({ buttons: [], dismissible: true }, cfg || {});
    autoState.dialogKey = cfg && cfg.key ? cfg.key : null;
    aiDialogRender();
    bd.classList.remove("hidden");
    bd.setAttribute("aria-hidden", "false");
  }
  function aiDialogSet(cfg) {
    if (!autoState.dialog) { aiDialogOpen(cfg); return; }
    autoState.dialog = Object.assign({}, autoState.dialog, cfg || {}, { buttons: (cfg && cfg.buttons) || autoState.dialog.buttons || [] });
    if (cfg && cfg.key) autoState.dialogKey = cfg.key;
    aiDialogRender();
  }
  function aiDialogClose() {
    const bd = $("ai-dialog-backdrop");
    const dlg = autoState.dialog;
    if (dlg && dlg.dismissible === false) return;
    if (bd) { bd.classList.add("hidden"); bd.setAttribute("aria-hidden", "true"); }
    autoState.dialog = null;
    autoState.dialogKey = null;
  }
  function aiDialogRender() {
    const dlg = autoState.dialog;
    if (!dlg) return;
    const t = $("ai-dialog-title"), sub = $("ai-dialog-sub"), body = $("ai-dialog-body"), acts = $("ai-dialog-actions"), closeBtn = $("ai-dialog-close");
    if (t) t.textContent = dlg.title || "—";
    if (sub) { sub.textContent = dlg.sub || ""; sub.style.display = dlg.sub ? "" : "none"; }
    if (body) body.innerHTML = dlg.bodyHtml || "";
    if (closeBtn) closeBtn.style.display = dlg.dismissible === false ? "none" : "";
    if (acts) {
      const btns = Array.isArray(dlg.buttons) ? dlg.buttons : [];
      acts.innerHTML = btns.map((b, i) => `<button class="${esc(b.cls || "btn")}" type="button" data-dlg-btn="${i}">${esc(b.label)}</button>`).join("");
      acts.style.display = btns.length ? "" : "none";
      btns.forEach((b, i) => {
        const el = acts.querySelector(`[data-dlg-btn="${i}"]`);
        if (el) el.addEventListener("click", () => {
          const dlgAtClick = autoState.dialog;
          try { if (typeof b.act === "function") b.act(); } catch (e) { /* 忽略 */ }
          // 若 act 打开了新对话框/更新了对话框内容，则不再自动关闭；否则按按钮配置关闭
          if (autoState.dialog === dlgAtClick && b.close !== false) aiDialogClose();
        });
      });
    }
  }

  // ---- 手动立即刷新 ----
  function aoAskRefreshNow() {
    if (!AO) return;
    const pre = aoPrereqText();
    if (!pre.ok) {
      autoState.lastError = pre.text; aoRenderAutoBar();
      if (pre.tone === "warn" && aoAiOk()) aiOpenAccess(true);
      return;
    }
    if (autoState.busy) { autoState.lastError = "已有分析任务在进行中，请稍候（防重复触发）"; aoRenderAutoBar(); return; }
    if (Date.now() - autoState.lastManualAt < 8000) { autoState.lastError = "刚刚已触发过手动刷新，请稍候再试"; aoRenderAutoBar(); return; }
    const snap = autoState.snapshot;
    const snapInfo = snap && snap.quote_time ? "最近行情时间 " + snap.quote_time + "（" + AO.summarizeSnapshot(snap).split(" · ").slice(-1)[0] + "）" : "尚无行情快照（本次将尝试抓取）";
    aiDialogOpen({
      key: "refresh-now",
      title: "立即刷新行情并生成 AI 分析？",
      sub: "抓取实时行情 / 行业板块 / 7×24 快讯 → 按 AI 协议生成分析、报告与建议（1 次 AI 调用，约 10~30 秒）",
      bodyHtml: `<p>将立即执行一次「抓取行情与消息 → AI 分析」，结果展示在顶部「最新报告」中。</p>
        <ul class="tune-rule-list">
          <li>当前状态：${autoState.enabled ? "自动分析运行中（本次为手动追加，不影响后续定时）" : "自动分析已关闭（本次仅手动执行一次）"}</li>
          <li>${esc(snapInfo)} · 市场状态：${esc(AO.sessionLabel(Date.now()))}</li>
          <li>模型：${esc(aiState.settings.model || "—")} · 密钥 ${esc(aiMask(aiState.settings.api_key))}（只保存在本机/不上传）</li>
          <li>若行情源或 AI 调用失败，会在状态栏与报告中给出具体原因，可稍后重试。</li>
        </ul>`,
      buttons: [
        { label: "确认刷新并分析", cls: "btn primary", act: () => { aoRunAnalysis({ trigger: "manual" }); } },
        { label: "取消", cls: "btn ghost" },
      ],
    });
  }

  // ---- 调参台账视图 / 评估卡片 ----
  function tuningEnsure() {
    if (!AO) return null;
    autoState.tuning = AO.mergeTuning(DATA && DATA.tuning, autoState.remoteLedger, autoState.pending);
    return autoState.tuning;
  }
  function tuneSetStatus(text, tone) {
    autoState.tuneStatus = text || "";
    autoState.tuneStatusTone = tone || "";
    const el = $("tune-status");
    if (el) {
      el.textContent = autoState.tuneStatus;
      el.className = "tune-status" + (tone ? " " + tone : "");
    }
  }
  function tuneSavePending() {
    if (!AO) return;
    aoWriteJson(AO.KEYS.pending, autoState.pending);
  }
  function tuneRefreshRemote(silent) {
    if (!AO) return Promise.resolve(null);
    return AO.fetchRemoteLedger({ timeoutMs: 6000 }).then((ledger) => {
      if (!ledger) {
        if (!silent) tuneSetStatus("未能读取云端台账（网络不可达或仓库未同步），沿用内置台账", "warn");
        return null;
      }
      const before = JSON.stringify(autoState.remoteLedger || {});
      autoState.remoteLedger = ledger;
      aoWriteJson(AO.KEYS.remoteLedger, ledger);
      // 云端已评估完成的轮次：清理本地待评估副本
      const evaluated = {};
      (ledger.rounds || []).forEach((r) => { if (r && r.key && r.metrics) evaluated[String(r.key)] = 1; });
      const oldLen = autoState.pending.length;
      autoState.pending = autoState.pending.filter((p) => !evaluated[String(p.key)]);
      if (autoState.pending.length !== oldLen) tuneSavePending();
      if (JSON.stringify(ledger) !== before) tuningRender();
      if (!silent) tuneSetStatus("已同步云端最新台账（" + (ledger.rounds || []).length + " 轮，最优 " + (ledger.best_key || "—") + "）", "ok");
      return ledger;
    }).catch((e) => {
      if (!silent) tuneSetStatus("同步云端台账失败：" + (e && e.message ? e.message : String(e)), "warn");
      return null;
    });
  }

  function tuningRender() {
    const note = $("bt-tuning-note");
    const chips = $("bt-tuning-chips");
    const sum = $("bt-tuning-summary");
    const table = $("bt-tuning-table");
    const finalBody = $("bt-final-body");
    const notes = $("bt-tuning-notes");
    if (!table || !note) return;
    const view = tuningEnsure();
    if (typeof renderBtHeadChips === "function") renderBtHeadChips();
    if (!view || !view.rounds.length) {
      note.textContent = "暂无调参台账（config/tuning_rounds.json）。请先运行 python scripts/weight_history_export.py 或等待下一次 refresh。";
      if (chips) chips.innerHTML = "";
      if (sum) sum.innerHTML = "";
      table.innerHTML = "";
      if (finalBody) finalBody.innerHTML = "";
      if (notes) notes.innerHTML = "";
      return;
    }
    const rule = view.rule || {};
    const rows = view.rounds;
    const evaluated = rows.filter((r) => r.score != null).length;
    const best = view.best_row || rows.filter((r) => r.is_best)[0] || null;
    const finalKey = view.final_key || view.best_key;
    const ruleTxt = Object.keys(rule.weights || {}).map((k) => `${METRIC_CN[k] || k} ${Math.round((rule.weights[k] || 0) * 100)}%`).join(" + ");
    note.textContent =
      `评估口径：${rule.name || "综合评分"}（近${rule.window_years || 3}年窗口，日频净值，含全部交易成本与 A 股约束）；` +
      `综合评分 = ${ruleTxt || "各指标等权"}（各指标在参与评估的轮次间 min-max 归一）；${rule.method || "综合评分最高者即最优轮次，其参数作为最终执行参数。"}` +
      ` 台账更新于 ${view.updated_at || "—"}${view.from_remote ? "（已同步云端最新台账）" : "（内置台账）"}。`;
    if (chips) {
      chips.innerHTML = [
        best ? `<span class="chip accent">最优轮次 <b>第 ${esc(best.round)} 轮 · ${esc(best.key)}</b>（综合 ${fmt(best.score, 1)}）</span>` : "",
        `<span class="chip accent">最终执行参数 <b>${esc(finalKey || "—")}</b></span>`,
        `<span class="chip">已评估 <b>${evaluated}</b> / ${rows.length} 轮</span>`,
        view.pending_count ? `<span class="chip warn">待评估 <b>${view.pending_count}</b></span>` : "",
      ].join("");
    }
    if (sum) {
      const bm = (best && best.metrics) || {};
      const bundleTune = DATA.tuning || {};
      const bf = bundleTune.final || {};
      const cfgSame = (bf.key === view.final_key && typeof bf.matches_config === "boolean") ? bf.matches_config : null;
      const cards = [
        {
          label: "最优轮次（综合评分最高）", value: best ? `第 ${best.round} 轮 · ${best.key}` : "—", cls: "up",
          note: best ? `综合评分 ${fmt(best.score, 1)} · ${best.label || ""}` : "",
          tip: "按综合评分（年化收益 35% + 年化超额 25% + 日胜率 15% + 超额日胜率 5% + 最大回撤 10% + Sharpe 10%，各指标轮次间归一）从全部已评估轮次中选出；平分看年化收益。",
        },
        {
          label: "最优轮次表现（近3年·日频）", value: fmtSignedRatioPct(bm.annualized_return), cls: clsRatio(bm.annualized_return),
          note: `超额 ${fmtSignedRatioPct(bm.excess_annualized_return)} · 回撤 ${fmtSignedRatioPct(bm.max_drawdown)} · Sharpe ${fmt(bm.sharpe, 2)} · 日胜率 ${fmtRatioPct(bm.daily_win_rate, 1)}`,
          tip: "近3年窗口日频口径（与 KPI 卡的 5 日采样估算略有差异）：年化=复利年化；日胜率=日收益为正的交易日占比；超额日胜率=跑赢沪深300的交易日占比；已扣全部成本。",
        },
        {
          label: "最终执行参数", value: (finalKey || "—") + (cfgSame === true ? " ✓" : ""), cls: cfgSame === false ? "down" : (cfgSame === true ? "up" : ""),
          note: `写入 config/factor_weights.json（version: ${esc((bf.config_version || (cfgSame === true ? "weights-" + finalKey : "—")))}) · 与配置一致：${cfgSame === true ? "是" : cfgSame === false ? "否（待云端/本地重新评估同步）" : "以云端为准"}`,
          tip: "打分与回测直接使用 config/factor_weights.json；执行选优流程（云端 tune.yml 或本地 ai_tune_eval.py）后，最优轮次参数会写入该文件。",
        },
        {
          label: "评估规则", value: `${Object.keys(rule.weights || {}).length} 项加权`, cls: "",
          note: ruleTxt || "—",
          tip: (rule.window_note || "") + " " + (rule.method || ""),
        },
      ];
      sum.innerHTML = cards.map((c) => `
        <div class="sum-card">
          <div class="sum-label">${esc(c.label)}${c.tip ? `<span class="info-tip" tabindex="0" data-tip="${esc(c.tip)}" aria-label="指标说明">i</span>` : ""}</div>
          <div class="sum-value ${c.cls}">${esc(c.value)}</div>
          <div class="sum-note">${esc(c.note)}</div>
        </div>`).join("");
    }
    const head = `<thead><tr>
        <th>轮次 / 版本</th><th>来源</th><th class="hide-sm">日期</th><th>变更 / 摘要</th>
        <th class="num">年化收益</th><th class="num hide-sm">年化超额</th><th class="num">最大回撤</th>
        <th class="num hide-sm">Sharpe</th><th class="num">日胜率</th><th class="num hide-sm">超额胜率</th>
        <th class="num">综合评分</th><th>评估结论</th>
      </tr></thead>`;
    const body = rows.map((r) => {
      const m = r.metrics || {};
      const isBest = r.is_best || (r.key === view.best_key && r.score != null);
      const src = r.source === "ai" ? '<span class="tag ok">AI 调参</span>' : '<span class="tag">人工</span>';
      let verdict;
      if (r.degraded_eval) {
        verdict = `<span class="tag warn">云端评估（数据不全）</span> <span class="muted small">${r.score == null ? "" : "综合 " + fmt(r.score, 1) + " · 仅供参考，未参与最优评选"}${r.eval_note ? " · " + esc(String(r.eval_note).slice(0, 60)) : ""}</span>`;
      } else if (r.pending) {
        verdict = `<span class="tag warn">待评估</span> <span class="muted small">${esc(AO ? AO.tuningEvalText(r) : "")}</span>`;
      } else if (r.score == null) {
        verdict = '<span class="muted small">待评估</span>';
      } else if (isBest) {
        verdict = '<span class="tag ok">★ 最优 · 最终执行参数</span>';
      } else {
        verdict = `<span class="muted small">第 ${esc(r.rank || "—")} 名 · 未采用</span>`;
      }
      const aiSummary = r.ai && r.ai.summary ? `<div class="muted small tune-ai-sum">${esc(String(r.ai.summary).slice(0, 90))}</div>` : "";
      const req = r.ai && r.ai.request ? ` · 额外需求：${esc(String(r.ai.request).slice(0, 60))}` : "";
      return `<tr class="${isBest ? "bt-row-active tune-row-best" : ""}${r.pending ? " tune-row-pending" : ""}" data-tune-key="${esc(r.key)}">
        <td><b>第 ${esc(r.round)} 轮</b><br><span class="muted small">${esc(r.key)}</span></td>
        <td>${src}</td>
        <td class="hide-sm">${esc(r.date || "—")}</td>
        <td class="tune-desc">${esc(r.note || "")}${req}${aiSummary}${r.pending && r.status === "failed" ? ` <button class="btn ghost tune-resubmit" type="button" data-tune-resubmit="${esc(r.key)}">重试云端评估</button>` : ""}</td>
        <td class="num ${clsRatio(m.annualized_return)}">${fmtSignedRatioPct(m.annualized_return)}</td>
        <td class="num hide-sm ${clsRatio(m.excess_annualized_return)}">${fmtSignedRatioPct(m.excess_annualized_return)}</td>
        <td class="num">${fmtSignedRatioPct(m.max_drawdown)}</td>
        <td class="num hide-sm">${fmt(m.sharpe, 2)}</td>
        <td class="num">${fmtRatioPct(m.daily_win_rate, 1)}</td>
        <td class="num hide-sm">${fmtRatioPct(m.excess_daily_win_rate, 1)}</td>
        <td class="num"><b>${r.score == null ? "—" : fmt(r.score, 1)}</b></td>
        <td>${verdict}</td>
      </tr>`;
    }).join("");
    table.innerHTML = head + `<tbody>${body}</tbody>`;
    if (finalBody) {
      const bundleTune = DATA.tuning || {};
      const fw = (bundleTune.final && bundleTune.final.weights && Object.keys(bundleTune.final.weights).length && (bundleTune.final.key === finalKey))
        ? bundleTune.final.weights
        : ((best && best.weights) || {});
      const entries = Object.keys(fw).map((k) => [k, Number(fw[k]) || 0]);
      const nz = entries.filter((x) => x[1] > 0).sort((a, b) => b[1] - a[1]);
      const zeros = entries.filter((x) => x[1] <= 0).map((x) => x[0]);
      const impl = ((DATA.factors || {}).implemented || []);
      const labelOf = (k) => { const f = impl.find((x) => x.key === k); return f ? (f.label || k) : k; };
      finalBody.innerHTML = `<p class="muted small">最终执行参数来源：<b>第 ${esc((best && best.round) || "—")} 轮 · ${esc(finalKey || "—")}</b>（综合评分最高）；已写入 <code>config/factor_weights.json</code>（version: ${esc((bundleTune.final && bundleTune.final.config_version) || ("weights-" + (finalKey || "")))}），打分、回测与选股均使用该参数。共 ${entries.length} 个已实现因子，其中非零权重 ${nz.length} 个。</p>
        <div class="weights-mini">${nz.map((x) => `<span class="w-chip">${esc(labelOf(x[0]))} <b>${x[1]}</b></span>`).join("")}</div>
        ${zeros.length ? `<details class="fold" style="margin-top:8px"><summary>权重为 0 的因子（${zeros.length} 个，因子保留、未启用）</summary><div class="fold-body"><div class="weights-mini">${zeros.map((k) => `<span class="w-chip w-chip-off">${esc(labelOf(k))} <b>0</b></span>`).join("")}</div></div></details>` : ""}
        <div class="muted small" style="margin-top:6px">说明：综合评分用于轮次间比较（胜率/收益/回撤/Sharpe 综合），不是收益预测；历史回测不代表未来表现。</div>`;
    }
    if (notes) {
      notes.innerHTML = `<p><b>评估与生效流程</b></p>` +
        `<p>· 每轮调参记录（权重快照、说明、来源）保存在 <code>config/tuning_rounds.json</code>；评估使用真实回测管道（含 T+1、涨跌停/停牌、整手约束、佣金/印花税/过户费/滑点），近${esc(rule.window_years || 3)}年窗口（日频）。</p>` +
        `<p>· 综合评分最高者为最优轮次，其参数写入 <code>config/factor_weights.json</code> 作为最终执行参数；其余轮次保留用于对照，可复现、可回溯。</p>` +
        `<p>· 新轮次由「AI 调参」生成候选参数后提交云端评估（GitHub Actions <code>tune.yml</code>，真实回测，约 5~10 分钟）；未配置 GitHub Token 时仅在本地记录为「待评估」，不影响既有轮次与最终参数。</p>` +
        `<p>· 历史轮次（第1~4轮）曾使用过不同口径与数据覆盖，评估为「同口径重演」，与当年发布数字可能有细微差异；所有历史统计不代表未来。</p>`;
    }
  }

  // ---- AI 调参流程 ----
  function aoGetGithubToken() {
    if (!UC) return "";
    try {
      const raw = localStorage.getItem(UC.CFG_KEY);
      const s = UC.normalizeSettings(raw);
      return (s && s.token) || "";
    } catch (e) { return ""; }
  }
  function tuneCurrentWeights() {
    const out = {};
    (scoresData.weights || []).forEach((r) => { if (r && r.key != null) out[String(r.key)] = Number(r.weight) || 0; });
    return out;
  }
  function aiTunePrereq() {
    if (!AO || !LocalAI || !AIProto) return { ok: false, msg: "AI 组件未加载，请刷新页面或重新构建站点" };
    if (!aoAiOk()) return { ok: false, msg: "当前页面环境不支持 AI：请使用 https 线上页面、本机 file:// 或 localhost 打开" };
    if (aiState.storageMode === "vault_locked" && !aiHasKey()) return { ok: false, msg: "密钥已加密保存待解锁：请先在「AI添加」输入口令解锁", unlock: true };
    if (!aiHasKey()) return { ok: false, msg: "尚未配置 AI API Key：请先点击右上角「AI添加」填写并测试连接", unlock: true };
    if (aiState.busy) return { ok: false, msg: "AI 正在执行其他任务（复盘/提案/自动分析），请稍后再试" };
    if (autoState.tuneBusy) return { ok: false, msg: "AI 调参正在进行中，请勿重复触发" };
    return { ok: true };
  }
  function aiTuneClick() {
    const pre = aiTunePrereq();
    if (!pre.ok) {
      tuneSetStatus(pre.msg, "warn");
      if (pre.unlock) aiOpenAccess(true);
      return;
    }
    const view = tuningEnsure();
    const total = view ? view.rounds.length : 0;
    const finalKey = (view && view.final_key) || "—";
    aiDialogOpen({
      key: "tune-confirm",
      title: "是否启动 AI 调参？",
      sub: "AI 只输出受协议硬约束的提案；系统应用为候选参数后提交云端真实回测评估",
      bodyHtml: `<p>将基于当前权重、因子 IC / 验证 / 回测摘要、调参轮次评估、实时行情与新闻，调用 AI 生成最多 5 条因子调整提案。</p>
        <ul class="tune-rule-list">
          <li>当前进度：已记录 <b>${esc(total)}</b> 轮调参；最终执行参数 <b>${esc(finalKey)}</b>（第 ${esc((view && view.best_row && view.best_row.round) || "—")} 轮，综合最优）。</li>
          <li><b>既定调参规则</b>：仅调整已实现因子权重（0~2，单因子单次 ≤ ±0.2，最多 5 条）；不得改代码 / 因子公式 / 数据源 / 风控假设；每条提案必须给出本次数据中真实存在的引用；无把握可给空提案。</li>
          <li>提案通过协议与硬约束校验后由系统应用为候选轮次 → 提交云端真实回测评估（近3年日频窗口）→ 按综合评分（收益/胜率/回撤/Sharpe）选最优 → 综合评分最高者成为最终执行参数。</li>
          <li>本次会消耗 AI API 调用（1~2 次）；如已配置 GitHub Token 将自动触发云端回测（约 5~10 分钟），未配置则仅本地记录为「待评估」。</li>
        </ul>`,
      buttons: [
        { label: "确认启动 AI 调参", cls: "btn primary", act: () => { aiTuneAskExtra(); } },
        { label: "取消", cls: "btn ghost" },
      ],
    });
  }
  function aiTuneAskExtra() {
    aiDialogOpen({
      key: "tune-extra",
      title: "本次是否有额外调参需求？（选填）",
      sub: "会随数据一并交给 AI 作为研究约束；留空则按既定规则自动分析",
      bodyHtml: `<label class="paper-field"><span class="paper-field-label">额外调参需求（最多 300 字）</span>
          <textarea id="tune-extra-input" class="ai-textarea" rows="3" maxlength="300" placeholder="例如：近期更重视回撤控制 / 某因子 IC 转弱希望降权 / 不要调整低波与反转类因子 / 优先启用已有数据的因子…"></textarea></label>
        <div class="muted small" style="margin-top:6px">提示：额外需求不会突破硬约束（权重 0~2、单次 ±0.2、最多 5 条）；AI 不荐股、不承诺收益。留空直接点「开始 AI 调参」即可。</div>`,
      buttons: [
        { label: "开始 AI 调参", cls: "btn primary", act: () => {
          const el = $("tune-extra-input");
          const extra = ((el && el.value) || "").trim().slice(0, 300);
          aiTuneRun(extra);
        } },
        { label: "取消", cls: "btn ghost" },
      ],
    });
    setTimeout(() => { const el = $("tune-extra-input"); if (el && el.focus) { try { el.focus(); } catch (e) { /* ignore */ } } }, 40);
  }

  function tuneEntryDialog(entry, opts) {
    const o = opts || {};
    const ai = entry.ai || {};
    let statusHtml = "";
    if (o.needToken) statusHtml = `<div class="notice" style="margin:8px 0 0"><b>未配置 GitHub Token：</b>候选轮次已记录为「待评估」。云端真实回测需在顶部「数据更新 → 更新设置」填写细粒度 Token（Actions 读写权限）后，点下方「提交云端评估」；也可点「下载候选参数 JSON」后在本地运行 <code>python scripts/ai_tune_eval.py --weights-file 文件名.json</code> 评估并更新最终参数。</div>`;
    else if (o.submitting) statusHtml = `<div class="notice" style="margin:8px 0 0">正在提交云端回测评估（GitHub Actions <code>tune.yml</code>）…</div>`;
    else if (o.evaluating) statusHtml = `<div class="notice" style="margin:8px 0 0"><span class="tune-spin"></span> 已提交云端回测评估：运行 <b>#${esc(entry.runId || "—")}</b> · 通常 5~10 分钟（含排队）；完成后自动更新台账与最终执行参数。${entry.runUrl ? ` <a href="${esc(entry.runUrl)}" target="_blank" rel="noopener">查看 Actions</a>` : ""}</div>`;
    else if (o.failed) statusHtml = `<div class="notice danger" style="margin:8px 0 0"><b>云端评估提交/执行失败：</b>${esc(o.failed)}${o.failed === "no_token" ? "（未配置 GitHub Token）" : ""}</div>`;
    else if (o.result) statusHtml = `<div class="notice ${o.result.ok ? "" : "danger"}" style="margin:8px 0 0">${esc(o.result.text)}${entry.runUrl ? ` <a href="${esc(entry.runUrl)}" target="_blank" rel="noopener">查看 Actions</a>` : ""}</div>`;
    const changes = ai.changed || [];
    const changesHtml = changes.length
      ? `<ul class="tune-changes">${changes.map((c) => `<li><code>${esc(c.factor)}</code> <b>${esc(c.from)} → ${esc(c.to)}</b> <span class="muted">（${esc(c.type || "factor_weight")}）</span></li>`).join("")}</ul>`
      : "";
    const props = Array.isArray(ai.proposals) ? ai.proposals : [];
    const propsHtml = props.map((p) => `<li><b>${esc(p.factor)}</b> ${esc(p.current)} → ${esc(p.proposed)}：${esc(p.rationale || "")}</li>`).join("");
    return {
      key: "tune-entry-" + entry.key,
      title: `AI 调参：候选轮次 ${entry.label}（${entry.key}）`,
      sub: `额外需求：${ai.request || "无"} · 模型 ${ai.model || "—"}`,
      bodyHtml: `
        <div class="tune-result-head"><b>AI 摘要：</b>${esc(ai.summary || "")}</div>
        ${propsHtml ? `<details class="fold" open><summary>AI 提案（${props.length} 条，已通过协议校验）</summary><div class="fold-body"><ul class="tune-changes">${propsHtml}</ul></div></details>` : ""}
        <div style="margin-top:8px"><b>已应用到当前权重（候选参数）：</b>${changesHtml || '<span class="muted">无变化</span>'}</div>
        ${statusHtml}
        <div class="muted small" style="margin-top:8px">候选参数记录为第 ${esc(entry.round)} 轮（${esc(entry.key)}），评估完成前不改变最终执行参数；评估由真实回测执行，综合评分最高者自动写入最终执行参数。</div>`,
      buttons: [
        { label: "下载候选参数 JSON", cls: "btn ghost", act: () => { tuneDownloadCandidate(entry); } },
      ].concat((o.needToken || o.failed) ? [{ label: "提交云端评估", cls: "btn primary", act: () => { tuneManualSubmit(entry.key); } }] : [])
        .concat([{ label: "关闭", cls: "btn ghost" }]),
    };
  }

  function tuneDownloadCandidate(entry) {
    try {
      const data = {
        key: entry.key, round: entry.round, label: entry.label, date: entry.date, note: entry.note || "",
        source: "ai", regime: true, weights: entry.weights, ai: entry.ai || {},
        usage: "python scripts/ai_tune_eval.py --weights-file <本文件> --key " + entry.key,
      };
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = `tuning-candidate-${entry.key}.json`;
      document.body.appendChild(a); a.click();
      setTimeout(() => { try { document.body.removeChild(a); URL.revokeObjectURL(url); } catch (e) { /* ignore */ } }, 200);
      tuneSetStatus("已下载候选参数 JSON（可本地运行 ai_tune_eval.py 评估）", "ok");
    } catch (e) { tuneSetStatus("下载失败：" + ((e && e.message) || e), "warn"); }
  }

  async function tuneSubmitPending(entry, opts) {
    const o = opts || {};
    if (!AO || !UC) return { ok: false, error: "组件未加载，无法触发云端评估" };
    const token = o.token != null ? o.token : aoGetGithubToken();
    if (!token) return { ok: false, error: "no_token" };
    const meta = {
      label: entry.label, note: entry.note || "",
      request: (entry.ai && entry.ai.request) || "",
      model: (entry.ai && entry.ai.model) || "",
      summary: (entry.ai && entry.ai.summary) || "",
      proposals: (entry.ai && entry.ai.proposals) || [],
      created_at: entry.created_at || "",
      tokens: (entry.ai && entry.ai.tokens) || null,
    };
    entry.status = "evaluating"; entry.error = "";
    tuneSavePending(); tuningRender();
    try {
      const res = await AO.startTuneRun({ token: token, roundKey: entry.key, weights: entry.weights, meta: meta, UC: UC, fetchImpl: fetch, waitMs: 2500, tries: 12 });
      if (res && res.run) {
        entry.runId = res.run.id || entry.runId || null;
        entry.runUrl = res.run.html_url || entry.runUrl || "";
        entry.status = "evaluating"; entry.error = "";
        tuneSavePending(); tuningRender();
        tuneStartPolling(entry.key, token, entry.runId, !!(res.attached));
        return { ok: true, run: res.run, attached: !!res.attached };
      }
      entry.status = "failed"; entry.error = "已提交但 25 秒内未发现新的运行记录（GitHub 可能有延迟），可稍后重试";
      tuneSavePending(); tuningRender();
      return { ok: false, error: entry.error };
    } catch (e) {
      const msg = (e && e.message) ? e.message : String(e);
      entry.status = "failed"; entry.error = msg;
      tuneSavePending(); tuningRender();
      return { ok: false, error: msg };
    }
  }

  function tuneManualSubmit(key) {
    const entry = autoState.pending.find((p) => String(p.key) === String(key));
    if (!entry) { tuneSetStatus("未找到待评估的候选轮次 " + key + "（可能已在云端完成评估）", "warn"); return; }
    if (autoState.tuneRun && autoState.tuneRun.entryKey === key) { tuneSetStatus("该轮次正在云端评估中…", "muted"); return; }
    const token = aoGetGithubToken();
    if (!token) {
      tuneSetStatus("未配置 GitHub Token：请在顶部「数据更新 → 更新设置」填写（需 Actions 读写权限）", "warn");
      if (typeof updLoadSettings === "function") updLoadSettings();
      if (typeof updState !== "undefined") { updState.configOpen = true; if (typeof updRenderBar === "function") updRenderBar(); }
      const cfgBox = $("update-config");
      if (cfgBox && cfgBox.scrollIntoView) { try { cfgBox.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (e) { /* ignore */ } }
      const inp = $("upd-token-input"); if (inp) { try { inp.focus(); } catch (e) { /* ignore */ } }
      aiDialogSet(tuneEntryDialog(entry, { needToken: true }));
      return;
    }
    aiDialogSet(tuneEntryDialog(entry, { submitting: true }));
    tuneSetStatus("正在提交云端回测评估（" + entry.key + "）…", "muted");
    tuneSubmitPending(entry, { token: token }).then((res) => {
      if (res.ok) {
        aiDialogSet(tuneEntryDialog(entry, { evaluating: true }));
        tuneSetStatus("候选轮次 " + entry.key + " 已提交云端回测评估（run #" + (entry.runId || "—") + "），通常 5~10 分钟", "muted");
      } else {
        aiDialogSet(tuneEntryDialog(entry, { failed: res.error || "提交失败", needToken: res.error === "no_token" }));
        tuneSetStatus("云端评估提交失败：" + (res.error || "未知错误"), "warn");
      }
    });
  }

  function tuneStartPolling(key, token, runId, attached) {
    if (!UC || !runId) return;
    if (autoState.tuneRun && autoState.tuneRun.timer) clearTimeout(autoState.tuneRun.timer);
    autoState.tuneRun = { entryKey: key, token: token, runId: runId, timer: null, polls: 0, attached: !!attached };
    tunePollTick();
  }
  async function tunePollTick() {
    const tr = autoState.tuneRun;
    if (!tr) return;
    tr.polls += 1;
    let run = null;
    let netErr = null;
    try { run = await UC.getRun(tr.runId, { token: tr.token }); } catch (e) { netErr = e; }
    if (autoState.tuneRun !== tr) return;
    const entry = autoState.pending.find((p) => String(p.key) === String(tr.entryKey));
    if (run) {
      if (entry) { entry.runUrl = run.html_url || entry.runUrl || ""; entry.runId = run.id || tr.runId; }
      if (run.status === "completed") {
        autoState.tuneRun = null;
        await tuneOnRunFinished(tr, run, entry);
        return;
      }
    }
    if (tr.polls > 160) {
      autoState.tuneRun = null;
      if (entry) { entry.status = "failed"; entry.error = "云端评估轮询超时（>20 分钟），请到 Actions 查看或在表格点「重试云端评估」"; tuneSavePending(); }
      tuningRender();
      const cur = autoState.dialog;
      if (cur && autoState.dialogKey === "tune-entry-" + tr.entryKey && entry) aiDialogSet(tuneEntryDialog(entry, { failed: entry.error }));
      tuneSetStatus("云端评估超时，请稍后刷新台账或查看 Actions", "warn");
      return;
    }
    if (tr.polls % 6 === 0) {
      tuneSetStatus("云端回测评估中（" + tr.entryKey + "）… 已等待约 " + Math.round(tr.polls * 8 / 60) + " 分钟（" + (run ? "状态：" + (run.status || "queued") : (netErr ? "查询失败，重试中" : "排队中")) + "）", "muted");
    }
    tr.timer = setTimeout(tunePollTick, 8000);
  }

  async function tuneOnRunFinished(tr, run, entry) {
    const key = String(tr.entryKey);
    if (run.conclusion === "success") {
      const ledger = await AO.fetchRemoteLedger({ timeoutMs: 8000 });
      if (ledger) {
        autoState.remoteLedger = ledger;
        aoWriteJson(AO.KEYS.remoteLedger, ledger);
      }
      let remoteRow = ledger ? (ledger.rounds || []).find((r) => String(r.key) === key) : null;
      if (remoteRow && remoteRow.metrics) {
        autoState.pending = autoState.pending.filter((p) => String(p.key) !== key);
        tuneSavePending();
      } else if (entry) {
        entry.status = "failed";
        entry.error = "运行成功但未能读取云端最新台账（网络/缓存延迟），请稍候点「刷新台账」；若仍无记录请查看 Actions 日志";
        tuneSavePending();
      }
      tuningRender();
      if (typeof renderBtSelection === "function" && backtest && backtest.available) renderBtSelection();
      const view = tuningEnsure();
      const row = view.rounds.find((r) => String(r.key) === key);
      const isBest = view.best_key === key;
      const resText = row && row.score != null
        ? (isBest
          ? `评估完成：本轮（${key}）综合评分 ${fmt(row.score, 1)}，第 1 名 → 已成为最终执行参数（已写入 config/factor_weights.json，并同步到打分与页面）。`
          : `评估完成：本轮（${key}）综合评分 ${fmt(row.score, 1)}（第 ${row.rank} 名），低于当前最优 ${view.best_key}（${fmt((view.best_row && view.best_row.score) || 0, 1)}），未替换最终执行参数；已记录到调参台账。`)
        : "运行成功，但暂未读取到本轮评估结果；请稍候点「刷新台账」。";
      tuneSetStatus(resText, isBest ? "ok" : "muted");
      const cur = autoState.dialog;
      if (entry && cur && autoState.dialogKey === "tune-entry-" + key) {
        aiDialogSet(tuneEntryDialog(entry, { result: { ok: isBest, text: resText } }));
      } else if (entry) {
        // 弹窗已关闭：用一条明确提示告知结果
        aiDialogOpen({ key: "tune-entry-" + key, title: "AI 调参评估完成", sub: "云端真实回测评估结果", bodyHtml: `<div class="notice ${isBest ? "" : ""}" style="margin:0"><b>${esc(resText)}</b></div>`, buttons: [{ label: "查看调参记录", cls: "btn", act: () => { try { activateTab("tab-4", true); } catch (e) { /* ignore */ } } }, { label: "关闭", cls: "btn ghost" }] });
      }
      return;
    }
    const cLabel = UC ? UC.conclusionLabel(run.conclusion) : String(run.conclusion);
    if (entry) {
      entry.status = "failed";
      entry.error = "云端评估运行未成功（" + cLabel + "），可查看 Actions 日志或在表格点「重试云端评估」";
      entry.runUrl = run.html_url || entry.runUrl || "";
      tuneSavePending();
    }
    tuningRender();
    tuneSetStatus("云端评估未成功：" + cLabel, "warn");
    const cur = autoState.dialog;
    if (entry && cur && autoState.dialogKey === "tune-entry-" + key) aiDialogSet(tuneEntryDialog(entry, { failed: entry.error }));
  }

  async function aiTuneRun(extra) {
    if (autoState.tuneBusy) return;
    const pre = aiTunePrereq();
    if (!pre.ok) { tuneSetStatus(pre.msg, "warn"); if (pre.unlock) aiOpenAccess(true); return; }
    autoState.tuneBusy = true;
    autoState.tuneStatus = "正在按 AI 协议生成调参提案…（1~2 次 AI 调用）";
    aiDialogOpen({
      key: "tune-progress", dismissible: false,
      title: "AI 调参进行中…", sub: `额外需求：${extra || "无（按既定规则自动分析）"}`,
      bodyHtml: `<div class="tune-progress" id="tune-progress">${esc(autoState.tuneStatus)}</div>
        <div class="muted small" style="margin-top:8px">步骤：① AI 分析并生成受约束提案 → ② 协议 + 硬约束校验 → ③ 应用到当前权重生成候选轮次 → ④ 云端真实回测评估（近3年日频窗口）→ ⑤ 综合评分选最优，写入最终执行参数。</div>`,
      buttons: [],
    });
    tuneSetStatus("AI 调参中：正在调用 AI 生成提案…", "muted");
    const t0 = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
    try {
      const payload = LocalAI.buildProposalPayload(DATA);
      const view = tuningEnsure();
      payload.user_request = extra || "";
      payload.final_key = view ? view.final_key : null;
      payload.tuning_rounds = (view ? view.rounds : []).slice(-8).map((r) => ({
        round: r.round, key: r.key, label: r.label,
        ann: r.metrics ? r.metrics.annualized_return : null,
        excess: r.metrics ? r.metrics.excess_annualized_return : null,
        mdd: r.metrics ? r.metrics.max_drawdown : null,
        sharpe: r.metrics ? r.metrics.sharpe : null,
        win_rate: r.metrics ? r.metrics.daily_win_rate : null,
        score: r.score == null ? null : r.score,
        best: !!r.is_best,
      }));
      if (autoState.snapshot) {
        const s = autoState.snapshot;
        payload.realtime = {
          fetched_at: s.fetched_at, quote_time: s.quote_time, market_status: s.market_status,
          indices: (s.indices || []).map((x) => ({ name: x.name, price: x.price, pct: x.pct })),
          breadth: s.breadth,
          sectors_top: (s.sectors_top || []).slice(0, 4).map((x) => ({ name: x.name, pct: x.pct, main_net_yi: x.main_net_yi })),
        };
      } else {
        payload.realtime = { available: false, note: "未抓取实时行情（可在顶部开启自动分析或点击「立即刷新行情」）" };
      }
      payload.tuning_rules = [
        "只能调整 payload.weights 中已存在的因子；权重范围 0~2；单因子单次变化 ≤0.2；最多 5 条提案；不得改代码 / 因子公式 / 数据源 / 风控假设。",
        "本轮提案会由系统应用到当前权重生成候选轮次，并提交云端真实回测评估（近3年日频窗口）：综合评分 = 年化35% + 超额25% + 日胜率15% + 超额胜率5% + 回撤10% + Sharpe10%，综合评分最高者成为最终执行参数。",
        "若数据不足以支持调整，proposals 可为空数组；不得为凑数强行调整；每条提案必须给出本次 payload 中真实存在的引用 evidence_refs。",
        "优先选择证据最强、预期影响最明确的 1~5 条调整；不得声称任何调整已生效。",
      ];
      const out = await AIProto.runTask({ task: "factor_proposal", payload: payload, settings: aiState.settings, callChat: LocalAI.callChat });
      const res = out.res || {};
      const validation = out.validation || { ok: false, errors: ["校验器无返回"], warnings: [], code: "protocol" };
      const ms = Math.round(((typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now()) - t0);
      const usage = res.usage || {};
      if (!validation.ok) {
        autoState.tuneBusy = false;
        const errs = (validation.errors || []).slice(0, 6).map((e) => esc(String(e))).join("；");
        const leak = validation.code === "key_leak";
        aiDialogSet({
          key: "tune-fail", title: leak ? "检测到疑似密钥泄露：已拒绝展示" : "AI 提案未通过协议校验", sub: "未产生任何生效结果（权重与台账均未修改）",
          bodyHtml: `<div class="notice ${leak ? "danger" : ""}" style="margin:0"><b>原因：</b>${errs || "输出不符合协议"}<div class="muted small" style="margin-top:4px">处理建议：可点「重新调参」重试；若反复失败，可更换模型或检查页面数据是否缺失。${leak ? " 请立即到供应商控制台作废并重新生成密钥。" : ""}</div></div>`,
          buttons: [
            { label: "重新调参", cls: "btn", act: () => { aiTuneClick(); } },
            { label: "关闭", cls: "btn ghost" },
          ],
        });
        tuneSetStatus("AI 提案未通过协议校验，未生效（可重试）", "warn");
        return;
      }
      const parsed = res.parsed || {};
      const proposals = Array.isArray(parsed.proposals) ? parsed.proposals : [];
      if (!proposals.length) {
        autoState.tuneBusy = false;
        aiDialogSet({
          key: "tune-empty", title: "AI 本次未提出调整（proposals 为空）", sub: "未创建新轮次，权重与台账保持不变",
          bodyHtml: `<div class="tune-result-head"><b>AI 摘要：</b>${esc(String(parsed.summary || ""))}</div>` +
            aiListBlock("数据缺口", parsed.data_gaps) +
            `<div class="notice" style="margin:8px 0 0">AI 认为当前数据下无需调整（或证据不足）。可补充「额外调参需求」后重试。</div>`,
          buttons: [
            { label: "重新调参", cls: "btn", act: () => { aiTuneClick(); } },
            { label: "关闭", cls: "btn ghost" },
          ],
        });
        tuneSetStatus("AI 未提出调整建议：未创建新轮次（权重不变）", "ok");
        return;
      }
      const applied = AO.applyProposals(tuneCurrentWeights(), proposals);
      if (!applied.changes.length) {
        autoState.tuneBusy = false;
        aiDialogSet({
          key: "tune-nochange", title: "提案未产生实际权重变化", sub: "所有提案均被硬约束拒绝或与当前权重相同",
          bodyHtml: `<div class="tune-result-head"><b>AI 摘要：</b>${esc(String(parsed.summary || ""))}</div>
            <div class="muted small" style="margin-top:6px">被拒绝的提案：${esc((applied.rejected || []).map((r) => `${r.factor}（${r.reason}）`).join("；") || "无")}</div>`,
          buttons: [
            { label: "重新调参", cls: "btn", act: () => { aiTuneClick(); } },
            { label: "关闭", cls: "btn ghost" },
          ],
        });
        tuneSetStatus("AI 提案未产生实际权重变化，未创建新轮次", "warn");
        return;
      }
      // 创建候选轮次（先本地记录为待评估）
      const view2 = tuningEnsure();
      const nk = AO.nextRoundKey(view2 ? view2.rounds : []);
      const nowMs = Date.now();
      const today = AO.bjParts(nowMs).date;
      const label = `第${nk.round}轮 · AI 调参`;
      const entry = {
        round: nk.round, key: nk.key, label: label, date: today,
        note: String(parsed.summary || "AI 调参").slice(0, 110),
        weights: applied.weights, created_at: AO.bjText(nowMs),
        status: "pending_ci", error: "", runId: null, runUrl: "",
        ai: {
          request: extra || "", model: res.model || "", summary: String(parsed.summary || ""),
          proposals: proposals.map((p) => ({
            type: p.type, factor: p.factor, current: p.current, proposed: p.proposed,
            rationale: String(p.rationale || "").slice(0, 180),
            risks: Array.isArray(p.risks) ? p.risks.slice(0, 2) : [],
          })),
          changed: applied.changes,
          created_at: AO.bjText(nowMs),
          tokens: usage.total_tokens == null ? null : usage.total_tokens,
        },
      };
      autoState.pending = autoState.pending.filter((p) => String(p.key) !== String(entry.key)).concat([entry]);
      tuneSavePending();
      tuningRender();
      autoState.tuneBusy = false;
      const token = aoGetGithubToken();
      if (!token) {
        aiDialogSet(tuneEntryDialog(entry, { needToken: true }));
        tuneSetStatus(`已生成候选轮次 ${entry.key}（待云端回测评估；未配置 GitHub Token）`, "warn");
        return;
      }
      aiDialogSet(tuneEntryDialog(entry, { submitting: true }));
      tuneSetStatus(`候选轮次 ${entry.key} 已生成，正在提交云端回测评估…`, "muted");
      const sub = await tuneSubmitPending(entry, { token: token });
      if (sub.ok) {
        aiDialogSet(tuneEntryDialog(entry, { evaluating: true }));
        tuneSetStatus(`候选轮次 ${entry.key} 已提交云端回测评估（run #${entry.runId || "—"}），通常 5~10 分钟`, "muted");
      } else {
        aiDialogSet(tuneEntryDialog(entry, { failed: sub.error || "提交失败", needToken: sub.error === "no_token" }));
        tuneSetStatus("云端评估提交失败：" + (sub.error || "未知错误"), "warn");
      }
    } catch (e) {
      autoState.tuneBusy = false;
      const msg = aiErrorText(e);
      aiDialogSet({
        key: "tune-fail", title: "AI 调参失败", sub: "未产生生效结果",
        bodyHtml: `<div class="notice danger" style="margin:0"><b>原因：</b>${esc(msg)}</div>`,
        buttons: [
          { label: "重试", cls: "btn", act: () => { aiTuneClick(); } },
          { label: "关闭", cls: "btn ghost" },
        ],
      });
      tuneSetStatus("AI 调参失败：" + msg, "warn");
    } finally {
      autoState.tuneBusy = false;
      tuningRender();
    }
  }

  // ---- 初始化与事件绑定 ----
  function aoOnKeyChanged() {
    aoRenderAutoBar();
    if (autoState.enabled && AO && aoAiOk() && aiHasKey()) aoTick();
    if (autoState.dialog === null) return;
  }

  function aoInit() {
    if (!AO) { aoRenderAutoBar(); return; }
    aoLoad();
    const tog = $("auto-analysis-toggle");
    if (tog) tog.addEventListener("change", () => {
      const ok = aoSetAuto(tog.checked);
      if (!ok) tog.checked = !!autoState.enabled;
    });
    const refreshBtn = $("refresh-now-btn");
    if (refreshBtn) refreshBtn.addEventListener("click", () => { aoAskRefreshNow(); });
    const repBtn = $("auto-report-toggle");
    if (repBtn) repBtn.addEventListener("click", () => {
      autoState.reportOpen = !autoState.reportOpen;
      aoRenderReport();
      aoRenderAutoBar();
    });
    const repBox = $("auto-report");
    if (repBox) repBox.addEventListener("click", (e) => {
      if (e.target && e.target.id === "auto-report-close") {
        autoState.reportOpen = false;
        aoRenderReport();
        aoRenderAutoBar();
      }
    });
    const tuneBtn = $("ai-tune-btn");
    if (tuneBtn) tuneBtn.addEventListener("click", () => { aiTuneClick(); });
    const tuneRefresh = $("tune-refresh-btn");
    if (tuneRefresh) tuneRefresh.addEventListener("click", () => {
      tuneSetStatus("正在读取云端最新台账…", "muted");
      tuneRefreshRemote(false);
    });
    const tuneTable = $("bt-tuning-table");
    if (tuneTable) tuneTable.addEventListener("click", (e) => {
      const btn = e.target && e.target.closest ? e.target.closest("[data-tune-resubmit]") : null;
      if (btn) { e.preventDefault(); tuneManualSubmit(btn.dataset.tuneResubmit); }
    });
    const dlgClose = $("ai-dialog-close");
    if (dlgClose) dlgClose.addEventListener("click", () => aiDialogClose());
    const dlgBd = $("ai-dialog-backdrop");
    if (dlgBd) dlgBd.addEventListener("click", (e) => { if (e.target === dlgBd) aiDialogClose(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape" && autoState.dialog) aiDialogClose(); });

    aoRenderAutoBar();
    aoRenderReport();
    if (autoState.enabled) { aoStartTimer(); }
    tuningRender();
    // 静默同步云端最新台账（离线/失败则沿用内置台账与缓存）
    tuneRefreshRemote(true);
  }

  // ================= 初始化 =================
  renderTop();
  renderScoreSummary();
  renderTopPicks();
  renderScoreTable();
  renderFactorList();
  favLoad();
  t1ApplyMode();
  bmEnsureLoaded();
  renderMarket();
  renderLadder();
  renderConceptDeep();
  renderBacktest();
  aoInit();
  renderSignals();
  renderPaper();
  renderMonitor();
  aiRenderAll();
  aiRenderNews();
  aiRenderProtoFold();
  initUpdateCenter();
})();
