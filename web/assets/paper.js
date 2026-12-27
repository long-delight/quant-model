/* 离线模拟盘引擎（paper-v1）
 * 纯前端本地运行：账户/委托/成交保存在浏览器 localStorage（由 app.js 管理），不接券商/实盘。
 * 口径与回测默认参数一致：佣金万2.5最低5元、卖出印花税0.05%(ETF免)、过户费0.001%、
 * 单边滑点0.1%；T+1；涨跌停/停牌不可成交；整手100股；一手金额≤账户40%、单票≤总资产40%。
 * 市价单按最新交易日收盘价模拟成交（含滑点）；限价单次日有效（按次日开/高/低撮合，未触及失效）。
 * 本文件同时支持浏览器（window.PaperEngine）与 Node（module.exports）以便单测。
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.PaperEngine = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const VERSION = "paper-v1";
  const DEFAULT_CONFIG = {
    version: VERSION,
    initial_capital: 50000,
    lot_size: 100,
    commission_rate: 0.00025,
    min_commission: 5,
    stamp_duty: 0.0005,
    transfer_fee: 0.00001,
    slippage: 0.001,
    max_single_position_pct: 0.40,
    max_lot_pct_of_asset: 0.40,
    limit_pct: { main: 0.10, chinext: 0.20, etf: 0.10 },
    limit_eps: 0.003,
    kline_bars: 140,
  };

  function roundTo(v, d) {
    const n = Number(v);
    if (!Number.isFinite(n)) return 0;
    return Number(n.toFixed(d));
  }
  const r2 = (v) => roundTo(v, 2);
  const r3 = (v) => roundTo(v, 3);
  const r4 = (v) => roundTo(v, 4);

  function normalizeConfig(raw) {
    const c = Object.assign({}, DEFAULT_CONFIG, raw || {});
    c.limit_pct = Object.assign({}, DEFAULT_CONFIG.limit_pct, (raw && raw.limit_pct) || {});
    for (const k of ["initial_capital", "commission_rate", "min_commission", "stamp_duty", "transfer_fee",
      "slippage", "max_single_position_pct", "max_lot_pct_of_asset", "limit_eps"]) {
      const n = Number(c[k]);
      c[k] = Number.isFinite(n) ? n : DEFAULT_CONFIG[k];
    }
    const lot = Number(c.lot_size);
    c.lot_size = Number.isInteger(lot) && lot > 0 ? lot : 100;
    const kb = Number(c.kline_bars);
    c.kline_bars = Number.isFinite(kb) && kb > 0 ? Math.round(kb) : 140;
    return c;
  }

  function limitPctFor(pool, cfg) {
    const map = (cfg && cfg.limit_pct) || DEFAULT_CONFIG.limit_pct;
    const v = Number(map[pool]);
    return Number.isFinite(v) && v > 0 ? v : 0.10;
  }

  function feeBreakdown(gross, side, isEtf, cfg) {
    const g = Number(gross);
    if (!(g > 0)) return { commission: 0, stamp: 0, transfer: 0, total: 0 };
    const commission = r2(Math.max(Number(cfg.min_commission), g * Number(cfg.commission_rate)));
    const stamp = side === "buy" || isEtf ? 0 : r2(g * Number(cfg.stamp_duty));
    const transfer = r2(g * Number(cfg.transfer_fee));
    return { commission, stamp, transfer, total: r2(commission + stamp + transfer) };
  }

  function nowString(now) {
    if (now) return String(now);
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  function buildMarket(paperData, signalsData, cfgOverride) {
    const pd = paperData || {};
    const dates = (pd.dates || []).map(String);
    const cfg = normalizeConfig(cfgOverride || pd.config || {});
    const sigStocks = (signalsData && signalsData.stocks) || {};
    const extra = pd.extra_bars || {};
    const stocks = {};
    const universe = [];
    const dateSet = new Set(dates);
    for (const u of (pd.universe || [])) {
      if (!u || !u.c) continue;
      const code = String(u.c);
      let rawBars = (sigStocks[code] && sigStocks[code].bars) || extra[code] || [];
      if (!rawBars.length) continue;
      const bars = [];
      for (const b of rawBars) {
        const di = Number(b[0]);
        if (!Number.isInteger(di) || di < 0 || di >= dates.length) continue;
        const o = Number(b[1]), h = Number(b[2]), l = Number(b[3]), c = Number(b[4]), v = Number(b[5]);
        if (![o, h, l, c, v].every(Number.isFinite) || !(c > 0)) continue;
        bars.push([di, o, h, l, c, v]);
      }
      bars.sort((a, b) => a[0] - b[0]);
      if (!bars.length) continue;
      stocks[code] = {
        c: code,
        n: u.n || code,
        p: u.p || "main",
        b: u.b || u.p || "main",
        ec: u.ec || null,
        isEtf: u.p === "etf",
        bars,
      };
      universe.push({ c: code, n: stocks[code].n, p: stocks[code].p, b: stocks[code].b, ec: stocks[code].ec });
    }
    const rawBench = pd.benchmark || [];
    const benchmark = dates.map((d, i) => {
      const n = Number(rawBench[i]);
      return Number.isFinite(n) && n > 0 ? n : null;
    });
    return {
      dates,
      stocks,
      universe,
      benchmark,
      config: cfg,
      trade_date: pd.trade_date || (dates.length ? dates[dates.length - 1] : ""),
      universe_source: pd.universe_source || "",
    };
  }

  function latestDateOf(market) {
    return market && market.dates && market.dates.length ? market.dates[market.dates.length - 1] : "";
  }

  function barOnDate(stock, dates, date) {
    if (!stock || !stock.bars || !stock.bars.length) return null;
    const di = dates.indexOf(date);
    if (di < 0) return null;
    for (let i = stock.bars.length - 1; i >= 0; i -= 1) {
      const b = stock.bars[i];
      if (b[0] === di) return b;
      if (b[0] < di) break;
    }
    return null;
  }

  function lastBarOnOrBefore(stock, dates, date) {
    if (!stock || !stock.bars || !stock.bars.length) return null;
    for (let i = stock.bars.length - 1; i >= 0; i -= 1) {
      const b = stock.bars[i];
      const d = dates[b[0]];
      if (d <= date) return b;
    }
    return null;
  }

  function lastBarBefore(stock, dates, date) {
    for (let i = stock.bars.length - 1; i >= 0; i -= 1) {
      const b = stock.bars[i];
      const d = dates[b[0]];
      if (d < date) return b;
    }
    return null;
  }

  function quoteOf(market, code) {
    const st = market && market.stocks ? market.stocks[code] : null;
    if (!st || !st.bars || !st.bars.length) return null;
    const dates = market.dates;
    const latestDate = dates[dates.length - 1];
    const last = st.bars[st.bars.length - 1];
    const lastDate = dates[last[0]];
    const prev = lastBarBefore(st, dates, lastDate);
    const prevClose = prev ? prev[4] : last[1];
    const price = last[4];
    const pct = prevClose > 0 ? price / prevClose - 1 : 0;
    const cfg = market.config;
    const lp = limitPctFor(st.p, cfg);
    const eps = Number(cfg.limit_eps) || 0.003;
    const active = lastDate === latestDate && last[5] > 0;
    return {
      code,
      name: st.n,
      pool: st.p,
      isEtf: st.p === "etf",
      date: lastDate,
      latestDate,
      price: r3(price),
      prevClose: r3(prevClose),
      pct,
      active,
      suspendedToday: !active,
      limitUp: active && pct >= lp - eps - 1e-9,
      limitDown: active && pct <= -(lp - eps) + 1e-9,
      limitPct: lp,
    };
  }

  function priceOnDate(account, market, code, date) {
    const st = market.stocks[code];
    const b = lastBarOnOrBefore(st, market.dates, date);
    if (b) return b[4];
    const pos = account.positions[code];
    return pos ? pos.avg_cost : 0;
  }

  function marketValue(account, market, date) {
    let mv = 0;
    for (const code of Object.keys(account.positions || {})) {
      const pos = account.positions[code];
      if (!pos || !(pos.qty > 0)) continue;
      mv += pos.qty * priceOnDate(account, market, code, date);
    }
    return r2(mv);
  }

  function marketValueBefore(account, market, date) {
    let mv = 0;
    for (const code of Object.keys(account.positions || {})) {
      const pos = account.positions[code];
      if (!pos || !(pos.qty > 0)) continue;
      const st = market.stocks[code];
      const b = lastBarBefore(st, market.dates, date);
      const px = b ? b[4] : pos.avg_cost;
      mv += pos.qty * px;
    }
    return r2(mv);
  }

  function snapshot(account, market, date) {
    const mv = marketValue(account, market, date);
    const snap = { date, cash: r2(account.cash), market_value: r2(mv), total: r2(account.cash + mv) };
    const last = account.equity[account.equity.length - 1];
    if (last && last.date === date) account.equity[account.equity.length - 1] = snap;
    else account.equity.push(snap);
  }

  function createAccount(name, market, cfgInput, now) {
    const cfg = normalizeConfig(cfgInput);
    const latest = latestDateOf(market);
    const init = r2(cfg.initial_capital);
    const acct = {
      name: String(name || "默认模拟账户"),
      created_at: nowString(now),
      created_date: latest,
      initial_capital: init,
      cash: init,
      frozen_cash: 0,
      positions: {},
      orders: [],
      trades: [],
      next_order_id: 1,
      next_trade_id: 1,
      last_date: latest,
      equity: [],
    };
    snapshot(acct, market, latest);
    return acct;
  }

  function releaseFrozen(account, order) {
    if (order.side === "buy") {
      account.frozen_cash = r2(Math.max(0, (account.frozen_cash || 0) - (order.frozen_amount || 0)));
    } else {
      const pos = account.positions[order.code];
      if (pos) pos.frozen_qty = Math.max(0, (pos.frozen_qty || 0) - Number(order.qty));
    }
    order.frozen_amount = 0;
  }

  function resolveOrder(order, status, reason, D, nowStr) {
    order.status = status;
    order.reason = reason || "";
    order.resolved_date = D || "";
    order.resolved_at = nowStr || "";
  }

  function makeTrade(account, order, data) {
    const t = {
      id: account.next_trade_id++,
      order_id: order.id,
      date: data.date,
      time: data.time,
      code: order.code,
      name: order.name,
      side: order.side,
      order_type: order.order_type,
      qty: order.qty,
      price: data.price,
      gross: data.gross,
      commission: data.fees.commission,
      stamp: data.fees.stamp,
      transfer: data.fees.transfer,
      fee: data.fees.total,
      cash_change: data.cash_change,
      realized_pnl: data.realized_pnl == null ? null : r2(data.realized_pnl),
      note: data.note || "",
    };
    account.trades.push(t);
    order.fill_price = data.price;
    order.fill_date = data.date;
    order.fill_at = data.time;
    order.gross = data.gross;
    order.commission = data.fees.commission;
    order.stamp = data.fees.stamp;
    order.transfer = data.fees.transfer;
    order.fee = data.fees.total;
    order.cash_change = data.cash_change;
    order.realized_pnl = data.realized_pnl == null ? null : r2(data.realized_pnl);
    order.status = "filled";
    order.reason = data.note || "";
    order.resolved_date = data.date;
    order.resolved_at = data.time;
    return t;
  }

  function executePending(order, D, account, market, cfg, nowStr) {
    const dates = market.dates;
    const st = market.stocks[order.code];
    if (!st) {
      releaseFrozen(account, order);
      resolveOrder(order, "rejected", "标的无K线数据", D, nowStr);
      return;
    }
    const bar = barOnDate(st, dates, D);
    if (!bar || !(bar[5] > 0)) {
      releaseFrozen(account, order);
      resolveOrder(order, "rejected", "停牌（当日无K线或无成交），无法成交", D, nowStr);
      return;
    }
    const prev = lastBarBefore(st, dates, D);
    const prevClose = prev ? prev[4] : bar[1];
    if (!(prevClose > 0)) {
      releaseFrozen(account, order);
      resolveOrder(order, "rejected", "缺少前收盘价，无法判断涨跌停", D, nowStr);
      return;
    }
    const open = bar[1], high = bar[2], low = bar[3];
    const lp = limitPctFor(st.p, cfg);
    const eps = Number(cfg.limit_eps) || 0.003;
    const openPct = open / prevClose - 1;
    if (order.side === "buy" && openPct >= lp - eps - 1e-9) {
      releaseFrozen(account, order);
      resolveOrder(order, "rejected", "开盘触及涨停（近似判断），无法买入", D, nowStr);
      return;
    }
    if (order.side === "sell" && openPct <= -(lp - eps) + 1e-9) {
      releaseFrozen(account, order);
      resolveOrder(order, "rejected", "开盘触及跌停（近似判断），无法卖出", D, nowStr);
      return;
    }
    const limit = Number(order.price);
    const slip = Number(cfg.slippage) || 0;
    let fillPx = null;
    if (order.side === "buy") {
      if (open <= limit + 1e-9) fillPx = Math.min(limit, r3(open * (1 + slip)));
      else if (low <= limit + 1e-9) fillPx = limit;
    } else {
      if (open >= limit - 1e-9) fillPx = Math.max(limit, r3(open * (1 - slip)));
      else if (high >= limit - 1e-9) fillPx = limit;
    }
    if (fillPx == null || !(fillPx > 0)) {
      releaseFrozen(account, order);
      resolveOrder(
        order, "expired",
        `次日未触及限价（开盘 ${r3(open)} / 最高 ${r3(high)} / 最低 ${r3(low)}，限价 ${r3(limit)}），委托失效`,
        D, nowStr
      );
      return;
    }

    if (order.side === "buy") {
      const gross = r2(fillPx * order.qty);
      const fees = feeBreakdown(gross, "buy", st.isEtf, cfg);
      const total = r2(gross + fees.total);
      const frozenAmt = order.frozen_amount || 0;
      const newFrozen = r2(Math.max(0, (account.frozen_cash || 0) - frozenAmt));
      const cashAfterRelease = account.cash;
      const availAfter = r2(cashAfterRelease - newFrozen);
      if (total > availAfter + 1e-6) {
        account.frozen_cash = newFrozen;
        resolveOrder(order, "rejected", `成交时资金不足（需 ¥${total.toFixed(2)}，可用 ¥${availAfter.toFixed(2)}）`, D, nowStr);
        return;
      }
      const totalAssetBefore = r2(account.cash + marketValueBefore(account, market, D));
      const pos = account.positions[order.code];
      const existingQty = pos ? pos.qty : 0;
      const maxPct = cfg.max_single_position_pct;
      if ((existingQty + order.qty) * fillPx > maxPct * totalAssetBefore + 1e-6) {
        account.frozen_cash = newFrozen;
        resolveOrder(order, "rejected", `成交时单票仓位超过总资产 ${(maxPct * 100).toFixed(0)}% 上限`, D, nowStr);
        return;
      }
      if (fillPx * cfg.lot_size > cfg.max_lot_pct_of_asset * totalAssetBefore + 1e-9) {
        account.frozen_cash = newFrozen;
        resolveOrder(order, "rejected", `成交时一手金额超过账户总资产 ${(cfg.max_lot_pct_of_asset * 100).toFixed(0)}%（5万资金约束）`, D, nowStr);
        return;
      }
      account.frozen_cash = newFrozen;
      account.cash = r2(account.cash - total);
      if (!pos) {
        account.positions[order.code] = {
          qty: order.qty, frozen_qty: 0, unavailable_qty: order.qty, avg_cost: r4(total / order.qty),
          name: st.n, last_buy_date: D,
        };
      } else {
        const newQty = pos.qty + order.qty;
        pos.avg_cost = r4((pos.qty * pos.avg_cost + total) / newQty);
        pos.qty = newQty;
        pos.unavailable_qty = (pos.unavailable_qty || 0) + order.qty;
        pos.name = st.n;
        pos.last_buy_date = D;
      }
      makeTrade(account, order, {
        date: D, time: nowStr, price: r3(fillPx), gross, fees,
        cash_change: -total, realized_pnl: null,
        note: "限价单次日撮合成交（含滑点）",
      });
      return;
    }

    // sell
    const pos = account.positions[order.code];
    if (!pos || pos.qty < order.qty) {
      releaseFrozen(account, order);
      resolveOrder(order, "rejected", "持仓不足，无法卖出", D, nowStr);
      return;
    }
    const gross = r2(fillPx * order.qty);
    const fees = feeBreakdown(gross, "sell", st.isEtf, cfg);
    const proceeds = r2(gross - fees.total);
    const realized = r2((fillPx - pos.avg_cost) * order.qty - fees.total);
    pos.frozen_qty = Math.max(0, (pos.frozen_qty || 0) - order.qty);
    pos.qty -= order.qty;
    order.frozen_amount = 0;
    if (pos.qty <= 0) delete account.positions[order.code];
    account.cash = r2(account.cash + proceeds);
    makeTrade(account, order, {
      date: D, time: nowStr, price: r3(fillPx), gross, fees,
      cash_change: proceeds, realized_pnl: realized,
      note: "限价单次日撮合成交（含滑点）",
    });
  }

  function syncAccount(account, market, cfgInput, now) {
    const cfg = normalizeConfig(cfgInput || market.config);
    const dates = market.dates || [];
    if (!dates.length) return { changed: false };
    const nowStr = nowString(now);
    let changed = false;
    const lastDate = account.last_date || "";
    for (const D of dates) {
      if (D <= lastDate) continue;
      // T+1：新交易日开盘，历史持仓全部解锁
      for (const code of Object.keys(account.positions || {})) {
        account.positions[code].unavailable_qty = 0;
      }
      // 处理所有在 D 之前提交的挂单（先卖后买，同方向按 id）
      const due = (account.orders || []).filter((o) => o.status === "pending" && o.submit_date < D);
      due.sort((a, b) => {
        if (a.side !== b.side) return a.side === "sell" ? -1 : 1;
        return a.id - b.id;
      });
      for (const o of due) executePending(o, D, account, market, cfg, nowStr);
      snapshot(account, market, D);
      account.last_date = D;
      changed = true;
    }
    if (!account.equity || !account.equity.length) {
      snapshot(account, market, latestDateOf(market));
      account.last_date = latestDateOf(market);
      changed = true;
    }
    return { changed };
  }

  function totalAssetsNow(account, market) {
    const latest = latestDateOf(market);
    return r2(account.cash + marketValue(account, market, latest));
  }

  function previewOrder(account, market, cfgInput, params) {
    const cfg = normalizeConfig(cfgInput || market.config);
    const q = params || {};
    const code = String(q.code || "");
    const side = q.side === "sell" ? "sell" : "buy";
    const orderType = q.orderType === "limit" ? "limit" : "market";
    const qty = Number(q.qty);
    const lot = cfg.lot_size;
    const base = { ok: false, side, orderType, code, qty: Number.isFinite(qty) ? qty : 0 };
    const st = market.stocks[code];
    const quote = quoteOf(market, code);
    if (!st || !quote) return Object.assign(base, { error: "未找到该标的的行情数据" });
    const latest = latestDateOf(market);
    const totalAsset = totalAssetsNow(account, market);
    const availCash = r2(account.cash - (account.frozen_cash || 0));
    const pos = account.positions[code] || null;
    const slippage = Number(cfg.slippage) || 0;
    let price;
    if (orderType === "limit") {
      price = r3(Number(q.price));
      if (!Number.isFinite(price) || price <= 0) return Object.assign(base, { error: "限价必须大于 0" });
    } else {
      if (!quote.active) return Object.assign(base, { error: "最新交易日停牌或无行情，市价单无法成交（可改用限价单）" });
      price = r3(quote.price * (side === "buy" ? 1 + slippage : 1 - slippage));
    }

    if (side === "buy") {
      if (!Number.isInteger(qty) || qty <= 0) return Object.assign(base, { error: "买入数量必须是正整数" });
      if (qty < lot || qty % lot !== 0) return Object.assign(base, { error: `买入数量须为 ${lot} 股（1 手）的整数倍` });
      if (orderType === "market" && quote.limitUp) {
        return Object.assign(base, { error: "最新收盘触及涨停（前复权近似判断），无法买入" });
      }
      const lotCost = r2(price * lot);
      if (lotCost > cfg.max_lot_pct_of_asset * totalAsset + 1e-9) {
        return Object.assign(base, {
          error: `一手金额 ¥${lotCost.toFixed(2)} 超过账户总资产 ${(cfg.max_lot_pct_of_asset * 100).toFixed(0)}%（¥${(cfg.max_lot_pct_of_asset * totalAsset).toFixed(2)}），5万元账户约束下无法买入`,
        });
      }
      const existingQty = pos ? pos.qty : 0;
      const postValue = (existingQty + qty) * price;
      if (postValue > cfg.max_single_position_pct * totalAsset + 1e-6) {
        const maxByCap = Math.max(0, Math.floor((cfg.max_single_position_pct * totalAsset / price - existingQty) / lot + 1e-9) * lot);
        return Object.assign(base, {
          error: `买入后单票市值 ¥${postValue.toFixed(2)} 超过总资产 ${(cfg.max_single_position_pct * 100).toFixed(0)}% 上限（¥${(cfg.max_single_position_pct * totalAsset).toFixed(2)}，最多可买 ${maxByCap} 股）`,
        });
      }
      const gross = r2(price * qty);
      const fees = feeBreakdown(gross, "buy", quote.isEtf, cfg);
      const total = r2(gross + fees.total);
      if (total > availCash + 1e-6) {
        return Object.assign(base, {
          error: `可用资金不足：需 ¥${total.toFixed(2)}（含费用 ¥${fees.total.toFixed(2)}），可用 ¥${availCash.toFixed(2)}`,
        });
      }
      return Object.assign(base, {
        ok: true, error: "", quote, price, gross, fees, total, frozen: orderType === "limit" ? total : 0,
        availableCash: availCash, totalAsset, label: orderType === "limit" ? "冻结资金" : "预计支出",
      });
    }

    // sell
    if (!Number.isInteger(qty) || qty <= 0) return Object.assign(base, { error: "卖出数量必须是正整数" });
    if (orderType === "market" && quote.limitDown) {
      return Object.assign(base, { error: "最新收盘触及跌停（前复权近似判断），无法卖出" });
    }
    if (!pos || !(pos.qty > 0)) return Object.assign(base, { error: "当前账户无该标的持仓，无法卖出" });
    const frozen = pos.frozen_qty || 0;
    const unavail = pos.unavailable_qty || 0;
    if (orderType === "market") {
      const sellable = pos.qty - frozen - unavail;
      if (qty > sellable) {
        if (unavail > 0 && qty <= pos.qty - frozen) {
          return Object.assign(base, { error: `T+1：当日买入的股份不可当日卖出（当前可卖 ${Math.max(0, sellable)} 股，可改挂次日限价卖单或等下一交易日）` });
        }
        return Object.assign(base, { error: `可卖数量不足（当前可卖 ${Math.max(0, sellable)} 股，其中冻结 ${frozen} 股）` });
      }
    } else {
      const reservable = pos.qty - frozen;
      if (qty > reservable) {
        return Object.assign(base, { error: `可委托数量不足（持仓 ${pos.qty} 股，已冻结 ${frozen} 股，可委托 ${Math.max(0, reservable)} 股）` });
      }
    }
    const gross = r2(price * qty);
    const fees = feeBreakdown(gross, "sell", quote.isEtf, cfg);
    const proceeds = r2(gross - fees.total);
    const realized = r2((price - pos.avg_cost) * qty - fees.total);
    return Object.assign(base, {
      ok: true, error: "", quote, price, gross, fees, total: proceeds, frozen: 0,
      availableCash: availCash, totalAsset, realizedEstimate: realized,
      label: orderType === "limit" ? "预计回款" : "预计回款",
    });
  }

  function maxBuyQty(account, market, cfgInput, code, orderType, limitPrice) {
    const cfg = normalizeConfig(cfgInput || market.config);
    const quote = quoteOf(market, code);
    if (!quote) return 0;
    const ot = orderType === "limit" ? "limit" : "market";
    if (ot === "market" && (!quote.active || quote.limitUp)) return 0;
    const price = ot === "limit" ? r3(Number(limitPrice)) : r3(quote.price * (1 + (cfg.slippage || 0)));
    if (!(price > 0)) return 0;
    const lot = cfg.lot_size;
    const totalAsset = totalAssetsNow(account, market);
    if (price * lot > cfg.max_lot_pct_of_asset * totalAsset + 1e-9) return 0;
    const pos = account.positions[code];
    const existingQty = pos ? pos.qty : 0;
    const capValue = cfg.max_single_position_pct * totalAsset;
    if (existingQty * price >= capValue - 1e-9) return 0;
    const posLots = Math.floor((capValue - existingQty * price) / (price * lot) + 1e-9);
    const availCash = r2(account.cash - (account.frozen_cash || 0));
    const cashLots = Math.floor(availCash / (price * lot) + 1e-9) + 1;
    const upper = Math.max(0, Math.min(posLots, cashLots));
    for (let lots = upper; lots > 0; lots -= 1) {
      const qty = lots * lot;
      const gross = r2(price * qty);
      const fees = feeBreakdown(gross, "buy", quote.isEtf, cfg);
      const total = r2(gross + fees.total);
      if (total <= availCash + 1e-6 && (existingQty + qty) * price <= capValue + 1e-6) return qty;
    }
    return 0;
  }

  function maxSellQty(account, code, orderType) {
    const pos = account.positions[code];
    if (!pos) return 0;
    if (orderType === "limit") return Math.max(0, pos.qty - (pos.frozen_qty || 0));
    return Math.max(0, pos.qty - (pos.frozen_qty || 0) - (pos.unavailable_qty || 0));
  }

  function applyMarketFill(account, market, cfg, pv, nowStr, latest) {
    const quote = pv.quote;
    const nowOrderId = account.next_order_id++;
    const order = {
      id: nowOrderId, code: pv.code, name: quote.name, side: pv.side, order_type: "market",
      price: null, qty: pv.qty, submit_date: latest, submit_at: nowStr,
      status: "pending", frozen_amount: 0, reason: "",
    };
    account.orders.push(order);
    if (pv.side === "buy") {
      account.cash = r2(account.cash - pv.total);
      const pos = account.positions[pv.code];
      if (!pos) {
        account.positions[pv.code] = {
          qty: pv.qty, frozen_qty: 0, unavailable_qty: pv.qty, avg_cost: r4(pv.total / pv.qty),
          name: quote.name, last_buy_date: latest,
        };
      } else {
        const newQty = pos.qty + pv.qty;
        pos.avg_cost = r4((pos.qty * pos.avg_cost + pv.total) / newQty);
        pos.qty = newQty;
        pos.unavailable_qty = (pos.unavailable_qty || 0) + pv.qty;
        pos.name = quote.name;
        pos.last_buy_date = latest;
      }
      makeTrade(account, order, {
        date: latest, time: nowStr, price: pv.price, gross: pv.gross, fees: pv.fees,
        cash_change: -pv.total, realized_pnl: null, note: "市价单按最新收盘价模拟成交（含滑点）",
      });
    } else {
      const pos = account.positions[pv.code];
      const realized = r2((pv.price - pos.avg_cost) * pv.qty - pv.fees.total);
      pos.qty -= pv.qty;
      if (pos.qty <= 0) delete account.positions[pv.code];
      account.cash = r2(account.cash + pv.total);
      makeTrade(account, order, {
        date: latest, time: nowStr, price: pv.price, gross: pv.gross, fees: pv.fees,
        cash_change: pv.total, realized_pnl: realized, note: "市价单按最新收盘价模拟成交（含滑点）",
      });
    }
    snapshot(account, market, latest);
    return order;
  }

  function placeOrder(account, market, cfgInput, params, now) {
    const cfg = normalizeConfig(cfgInput || market.config);
    const nowStr = nowString(now);
    syncAccount(account, market, cfg, nowStr);
    const pv = previewOrder(account, market, cfg, params);
    if (!pv.ok) return { ok: false, error: pv.error };
    const latest = latestDateOf(market);
    if (pv.orderType === "market") {
      const order = applyMarketFill(account, market, cfg, pv, nowStr, latest);
      const trade = account.trades[account.trades.length - 1];
      return { ok: true, order, trade, message: pv.side === "buy" ? "市价买入已模拟成交" : "市价卖出已模拟成交" };
    }
    // 限价单：冻结并挂到下一交易日
    const order = {
      id: account.next_order_id++, code: pv.code, name: pv.quote.name, side: pv.side, order_type: "limit",
      price: pv.price, qty: pv.qty, submit_date: latest, submit_at: nowStr,
      status: "pending", frozen_amount: 0, reason: "",
    };
    if (pv.side === "buy") {
      account.frozen_cash = r2((account.frozen_cash || 0) + pv.total);
      order.frozen_amount = pv.total;
    } else {
      const pos = account.positions[pv.code];
      pos.frozen_qty = (pos.frozen_qty || 0) + pv.qty;
    }
    account.orders.push(order);
    snapshot(account, market, latest);
    return {
      ok: true, order,
      message: `限价${pv.side === "buy" ? "买" : "卖"}单已提交，将在下一交易日按开盘/最高/最低价撮合（当日有效，未触及自动失效）`,
    };
  }

  function cancelOrder(account, orderId, market, cfgInput, now) {
    const cfg = normalizeConfig(cfgInput || (market && market.config) || {});
    const nowStr = nowString(now);
    if (market) syncAccount(account, market, cfg, nowStr);
    const order = (account.orders || []).find((o) => o.id === Number(orderId));
    if (!order) return { ok: false, error: "未找到该委托" };
    if (order.status !== "pending") return { ok: false, error: "该委托已处理，无法撤单" };
    releaseFrozen(account, order);
    resolveOrder(order, "cancelled", "用户撤单", account.last_date || latestDateOf(market || { dates: [] }), nowStr);
    if (market) snapshot(account, market, account.last_date || latestDateOf(market));
    return { ok: true, order };
  }

  function summary(account, market, cfgInput) {
    const cfg = normalizeConfig(cfgInput || market.config);
    const latest = latestDateOf(market);
    const rows = [];
    let mv = 0, unrealized = 0;
    for (const code of Object.keys(account.positions || {})) {
      const pos = account.positions[code];
      if (!pos || !(pos.qty > 0)) continue;
      const quote = quoteOf(market, code);
      const price = quote ? quote.price : priceOnDate(account, market, code, latest);
      const value = r2(pos.qty * price);
      const pnl = r2((price - pos.avg_cost) * pos.qty);
      mv = r2(mv + value);
      unrealized = r2(unrealized + pnl);
      rows.push({
        code, name: pos.name || (quote && quote.name) || code,
        qty: pos.qty,
        sellable_now: Math.max(0, pos.qty - (pos.frozen_qty || 0) - (pos.unavailable_qty || 0)),
        reservable: Math.max(0, pos.qty - (pos.frozen_qty || 0)),
        frozen_qty: pos.frozen_qty || 0,
        unavailable_qty: pos.unavailable_qty || 0,
        avg_cost: pos.avg_cost,
        price,
        market_value: value,
        pnl,
        pnl_pct: pos.avg_cost > 0 ? r4((price - pos.avg_cost) / pos.avg_cost) : 0,
        last_buy_date: pos.last_buy_date || "",
      });
    }
    const total = r2(account.cash + mv);
    const initial = Number(account.initial_capital) || cfg.initial_capital;
    const realized = r2((account.trades || []).reduce((a, t) => a + (Number(t.realized_pnl) || 0), 0));
    const feesTotal = r2((account.trades || []).reduce((a, t) => a + (Number(t.fee) || 0), 0));
    const pending = (account.orders || []).filter((o) => o.status === "pending").length;
    rows.sort((a, b) => b.market_value - a.market_value);
    for (const row of rows) row.weight = total > 0 ? r4(row.market_value / total) : 0;
    const eq = account.equity || [];
    const lastEq = eq.length ? eq[eq.length - 1] : null;
    const prevEq = eq.length > 1 ? eq[eq.length - 2] : null;
    const dayPnl = lastEq && prevEq ? r2(lastEq.total - prevEq.total) : null;
    const peak = eq.reduce((m, e) => Math.max(m, Number(e.total) || 0), initial);
    return {
      name: account.name,
      total_assets: total,
      cash: r2(account.cash),
      frozen_cash: r2(account.frozen_cash || 0),
      available_cash: r2(account.cash - (account.frozen_cash || 0)),
      market_value: mv,
      initial_capital: initial,
      total_pnl: r2(total - initial),
      total_pnl_pct: initial > 0 ? r4((total - initial) / initial) : 0,
      day_pnl: dayPnl,
      unrealized_pnl: unrealized,
      realized_pnl: realized,
      fees_total: feesTotal,
      positions_count: rows.length,
      pending_count: pending,
      trades_count: (account.trades || []).length,
      max_drawdown: peak > 0 ? r4(total / peak - 1) : 0,
      positions: rows,
      latest_date: latest,
      created_date: account.created_date,
      orders: account.orders || [],
      trades: account.trades || [],
      equity: eq,
    };
  }

  return {
    VERSION,
    DEFAULT_CONFIG,
    normalizeConfig,
    limitPctFor,
    feeBreakdown,
    buildMarket,
    quoteOf,
    barOnDate,
    latestDateOf,
    createAccount,
    syncAccount,
    previewOrder,
    maxBuyQty,
    maxSellQty,
    placeOrder,
    cancelOrder,
    summary,
  };
});
