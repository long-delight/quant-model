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
      `<span class="status-pill warn">首版离线 · 未接AI/实盘</span>`,
    ];
    $("top-status").innerHTML = items.join("");

    const sources = (meta.coverage || {}).sources || {};
    const srcText = Object.values(sources).join("；") || "—";
    $("footer").innerHTML =
      `<b>免责声明：</b>${esc(meta.disclaimer || "仅用于个人研究，不构成投资建议。")}<br/>` +
      `<b>数据与口径：</b>${esc(srcText)}。数据为前复权日线；涨停/连板为阈值估算。` +
      `概念板块、资金流、龙虎榜、融资、财务等因子尚未接入；回测/模拟盘/实时监控/AI 为后续阶段。<br/>` +
      `<b>版本：</b>v${esc(meta.version || "0.1.0")} · 页面数据生成于 ${esc(meta.generated_at || "—")} · ` +
      `本页面仅读取本地 <code>web/data/bundle.js</code>，不上传任何数据。`;
  }

  // ================= Tab 01 选股打分 =================
  const state = { pool: "main", onlyEligible: true, search: "", sort: "rank", limit: 80 };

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
      { label: "已实现因子", value: (factorsData.implemented || []).length, cls: "", note: "等权起步 · 权重可配置" },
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
      <div class="pick-card" data-code="${esc(s.c)}" role="button" tabindex="0" aria-label="查看 ${esc(s.n)} 因子明细">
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
      $("scores-tbody").innerHTML = `<tr><td colspan="9"><div class="notice" style="margin:0">当前筛选下没有标的。可取消“仅显示可执行”或切换标的池。</div></td></tr>`;
    } else {
      $("scores-tbody").innerHTML = shown.map((s) => {
        const tagCls = s.p === "etf" ? "etf" : s.b === "chinext" ? "chinext" : "main";
        const tagLabel = s.p === "etf" ? (s.ec ? ({ broad: "宽基ETF", industry_theme: "行业主题ETF", cross_border: "跨境ETF" }[s.ec] || "ETF") : "ETF") : (s.b === "chinext" ? "创业板" : "主板");
        const rankCls = s.rk <= 10 ? "rank-cell top" : "rank-cell";
        return `<tr data-code="${esc(s.c)}">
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

  // ---- 因子明细弹层 ----
  function fmtRaw(key, v) {
    if (v == null || Number.isNaN(Number(v))) return "—";
    if (key === "ma5_pressure_days") return String(Math.round(Number(v)));
    const n = Number(v);
    if (Math.abs(n) >= 100) return n.toFixed(1);
    return n.toFixed(3);
  }

  function openDetail(code) {
    const s = (scoresData.stocks || []).find((x) => x.c === code);
    if (!s) return;
    const det = (scoresData.details || {})[code] || null;
    const totalFactors = (factorsData.implemented || []).length;
    $("modal-title").textContent = `${s.n}（${s.c}）`;
    $("modal-sub").textContent =
      `${POOL_LABEL[s.p] || s.p}${s.p === "etf" && s.ec ? " / " + s.ec : ""} · 排名 ${s.rk} / 参与打分 ${stocksInPool(s.p).length} · 数据日 ${scoresData.date || "—"}`;

    const stats = [
      { k: "综合分", v: fmt(s.sc, 2), cls: "accent" },
      { k: "涨跌幅", v: fmtSignedPct(s.pc), cls: pctClass(s.pc) },
      { k: "最新价", v: fmt(s.cl, 2) },
      { k: "成交额", v: fmt(s.am, 2) + " 亿" },
      { k: "换手率", v: s.to == null ? "—" : fmt(s.to, 2) + "%" },
      { k: "因子覆盖", v: `${s.nf}/${totalFactors}` },
    ];
    const statsHtml = `<div class="detail-stats">${stats.map((x) =>
      `<div class="detail-stat"><div class="k">${esc(x.k)}</div><div class="v ${x.cls || ""}">${esc(x.v)}</div></div>`).join("")}</div>`;

    const flagsHtml = `<div class="modal-flags"><span class="small muted">风险标记：</span> ${flagHtml(s.fl)}</div>`;

    let body = statsHtml + flagsHtml;
    if (!det) {
      body += `<div class="notice">因子明细仅随静态包导出各池头部可执行标的（主板前 ${scoresData.top.main} / 创业板前 ${scoresData.top.chinext} / ETF 前 ${scoresData.top.etf}）。该标的综合分已计算，但未导出逐因子明细。</div>`;
    } else {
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
        </table></div>
        <div class="modal-tip">标准分为同池截面百分位（0~100），方向已统一为“越高越好”；贡献分 = 标准分 × 权重。首版按等权起步；标注“暂定口径”的因子待拿到原始定义后校准。综合分仅为规则打分，不代表未来收益，不构成买卖建议。</div>`;
    }
    $("modal-body").innerHTML = body;
    $("modal-backdrop").classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeModal() {
    $("modal-backdrop").classList.add("hidden");
    document.body.style.overflow = "";
  }
  $("modal-close").addEventListener("click", closeModal);
  $("modal-backdrop").addEventListener("click", (e) => { if (e.target === $("modal-backdrop")) closeModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });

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
    $("market-head-chips").innerHTML = [
      `<span class="chip accent">交易日 <b>${esc(market.date || "—")}</b></span>`,
      `<span class="chip">最高连板 <b>${esc(market.max_streak || 0)}</b> 板（估）</span>`,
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

    const sec = market.sectors || {};
    const planned = (sec.planned || []).map((x) => `<span class="chip">${esc(x)}</span>`).join("");
    $("sector-placeholder").innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
        <h3>概念板块热点（资金流 / 涨跌幅排名 / 轮动强度）</h3><span class="badge plan">下阶段接入</span>
      </div>
      <p>${esc(sec.reason || "概念板块数据源尚未接入。")}</p>
      <div class="plan-list" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px">${planned}</div>`;

    const notes = market.method_notes || [];
    $("market-notes").innerHTML = notes.length ? `<p><b>口径说明</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";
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
            <span class="ladder-chip" title="${esc(x.name)} ${esc(x.code)} · 成交 ${esc(x.amount)} 亿">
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
          <span class="ladder-chip"><span>${esc(x.name)}</span><span class="code">${esc(x.code)}</span>
          <span class="pc">${fmtSignedPct(x.pct_chg)}</span></span>`).join("")}</div>`
      : `<p class="muted small" style="margin:8px 0 0">无</p>`;

    const sec = market.sectors || {};
    $("ladder-sector-placeholder").innerHTML =
      `<span class="badge plan">下阶段接入</span> <span style="margin-left:6px">${esc(sec.reason || "概念板块梯队与老龙追踪将在板块分析阶段实现。")}</span>
       <div class="plan-list" style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px">${(sec.planned || []).map((x) => `<span class="chip">${esc(x)}</span>`).join("")}</div>`;

    const notes = market.method_notes || [];
    $("ladder-notes").innerHTML = notes.length ? `<p><b>口径说明</b></p>${notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}` : "";
  }

  // ================= 初始化 =================
  renderTop();
  renderScoreSummary();
  renderTopPicks();
  renderScoreTable();
  renderFactorList();
  renderMarket();
  renderLadder();
})();
