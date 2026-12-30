/* 个股详情弹窗引擎单元测试（node tests/test_stock_detail.js）
 * 覆盖：代码→市场前缀、腾讯 URL、前复权日线解析（字段顺序/成交量单位/排序/降级/错误分类）、
 *      K线 SVG 渲染（蜡烛/均线/区间/B/S 标记/转义）、数据包多源基本信息合并。
 */
const assert = require("assert");
const SD = require("../web/assets/stock-detail.js");

let passed = 0;
function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log("ok -", name);
  } catch (e) {
    console.error("FAIL -", name);
    throw e;
  }
}

function klinePayload(sym, rows, useDayOnly) {
  const obj = {};
  obj[useDayOnly ? "day" : "qfqday"] = rows;
  return { code: 0, msg: "", data: { [sym]: obj } };
}

test("resolveSymbol：沪深/创业板/ETF/北交所与非法代码", () => {
  assert.strictEqual(SD.resolveSymbol("600000"), "sh600000");
  assert.strictEqual(SD.resolveSymbol("000570"), "sz000570");
  assert.strictEqual(SD.resolveSymbol("300750"), "sz300750");
  assert.strictEqual(SD.resolveSymbol("510300"), "sh510300");
  assert.strictEqual(SD.resolveSymbol("159915"), "sz159915");
  assert.strictEqual(SD.resolveSymbol("588000"), "sh588000");
  assert.strictEqual(SD.resolveSymbol("430047"), "bj430047");
  assert.strictEqual(SD.resolveSymbol(" 600519 "), "sh600519");
  assert.strictEqual(SD.resolveSymbol(""), "");
  assert.strictEqual(SD.resolveSymbol("60051"), "");
  assert.strictEqual(SD.resolveSymbol("abc123"), "");
  assert.strictEqual(SD.resolveSymbol(null), "");
});

test("tencentKlineUrl：默认 150 根、边界限制与非法代码", () => {
  assert.strictEqual(
    SD.tencentKlineUrl("600000"),
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=sh600000,day,,,150,qfq"
  );
  assert.ok(SD.tencentKlineUrl("000001", 60).includes("param=sz000001,day,,,60,qfq"));
  assert.ok(SD.tencentKlineUrl("000001", 9999).includes(",,,640,qfq"));
  assert.ok(SD.tencentKlineUrl("000001", 1).includes(",,,2,qfq"));
  assert.strictEqual(SD.tencentKlineUrl("bad"), "");
});

const ROWS = [
  ["2026-12-23", "10.50", "10.60", "10.62", "10.45", "100000"],
  ["2026-12-24", "10.60", "10.70", "10.72", "10.55", "120000"],
  ["2026-12-25", "10.70", "10.65", "10.75", "10.60", "90000"],
  ["2026-12-26", "10.65", "10.80", "10.82", "10.62", "150000"],
  ["2026-12-29", "10.80", "10.90", "10.95", "10.78", "110000"],
  ["2026-12-30", "10.90", "11.00", "11.05", "10.88", "200000"],
];

test("parseTencentKline：OHLC 顺序、成交量手→万股、均线与区间", () => {
  const res = SD.parseTencentKline(klinePayload("sh600000", ROWS), "600000");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.count, 6);
  assert.strictEqual(res.first, "2026-12-23");
  assert.strictEqual(res.last, "2026-12-30");
  assert.strictEqual(res.source, "qfq");
  assert.deepStrictEqual(res.dates, ["2026-12-23", "2026-12-24", "2026-12-25", "2026-12-26", "2026-12-29", "2026-12-30"]);
  // 行格式 [date,open,close,high,low,volume] → bars [i,open,high,low,close,vol(万股),ma5,...]
  const b = res.bars[5];
  assert.strictEqual(b[0], 5);
  assert.strictEqual(b[1], 10.9);
  assert.strictEqual(b[2], 11.05);
  assert.strictEqual(b[3], 10.88);
  assert.strictEqual(b[4], 11.0);
  assert.strictEqual(b[5], 2000); // 200000 手 = 2000 万股
  assert.strictEqual(b[6], 10.81); // (10.70+10.65+10.80+10.90+11.00)/5
  assert.strictEqual(b[7], null);
  assert.strictEqual(b[8], null);
  assert.strictEqual(b[9], null);
  assert.strictEqual(b[10], null);
  assert.strictEqual(b[11], null);
  assert.strictEqual(res.bars[3][6], null); // 前 4 根不足 5 日均线
  assert.strictEqual(res.bars[4][6], 10.73);
});

test("parseTencentKline：乱序行按日期升序并去重", () => {
  const rows = ROWS.slice().reverse();
  rows.push(["2026-12-30", "1", "2", "3", "0.5", "10"]); // 重复日期以后出现者为准
  const res = SD.parseTencentKline(klinePayload("sh600000", rows), "600000");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.count, 6);
  assert.strictEqual(res.dates[0], "2026-12-23");
  assert.strictEqual(res.dates[5], "2026-12-30");
  assert.strictEqual(res.bars[5][4], 2);
});

test("parseTencentKline：无 qfqday 时降级 day 并标注来源", () => {
  const res = SD.parseTencentKline(klinePayload("sz000001", ROWS, true), "000001");
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.source, "day");
  assert.strictEqual(res.count, 6);
});

test("parseTencentKline：字符串 JSON 可解析，坏 JSON 给明确原因", () => {
  const ok = SD.parseTencentKline(JSON.stringify(klinePayload("sh600000", ROWS)), "600000");
  assert.strictEqual(ok.ok, true);
  const bad = SD.parseTencentKline("{bad json", "600000");
  assert.strictEqual(bad.ok, false);
  assert.strictEqual(bad.reason, "bad_response");
  assert.ok(bad.message.length > 0);
});

test("parseTencentKline：非法代码 / 接口错误 / 缺标的 / 空数据 / 数据不足", () => {
  const a = SD.parseTencentKline({}, "abc");
  assert.strictEqual(a.ok, false);
  assert.strictEqual(a.reason, "invalid_code");
  const b = SD.parseTencentKline({ code: 1, msg: "bad params" }, "600000");
  assert.strictEqual(b.reason, "api_error");
  assert.ok(b.message.includes("bad params"));
  const c = SD.parseTencentKline({ code: 0, data: {} }, "600000");
  assert.strictEqual(c.reason, "empty");
  const d = SD.parseTencentKline({ code: 0, data: { sh600000: { qfqday: [] } } }, "600000");
  assert.strictEqual(d.reason, "empty");
  const e = SD.parseTencentKline(klinePayload("sh600000", ROWS.slice(0, 1)), "600000");
  assert.strictEqual(e.reason, "insufficient");
  const f = SD.parseTencentKline({ code: 0, data: { sh600000: { qfqday: [["bad-date", "1", "2", "3", "0.5", "10"]] } } }, "600000");
  assert.strictEqual(f.ok, false);
  assert.ok(["bad_response", "insufficient"].includes(f.reason));
});

test("renderKlineSvg：蜡烛/成交量/均线，无 NaN 或 undefined", () => {
  const res = SD.parseTencentKline(klinePayload("sh600000", ROWS), "600000");
  const html = SD.renderKlineSvg({ bars: res.bars, dates: res.dates, range: 100 });
  assert.ok(html.includes('class="sig-candle-up"'));
  assert.ok(html.includes('class="sig-candle-down"'));
  assert.ok(html.includes('class="sig-vol up"'));
  assert.ok(html.includes('class="sig-ma5"'));
  assert.ok(html.includes("成交量(万股)"));
  assert.ok(html.includes("2026-12-30"));
  assert.ok(!html.includes("NaN"));
  assert.ok(!html.includes("undefined"));
  assert.ok(!html.includes("sig-mark-buy")); // 默认不画 B/S 标记
});

test("renderKlineSvg：range 截取最近 N 根且日期与索引对应", () => {
  const res = SD.parseTencentKline(klinePayload("sh600000", ROWS), "600000");
  const html = SD.renderKlineSvg({ bars: res.bars, dates: res.dates, range: 3 });
  // 每根蜡烛有 wick(line) + rect 两个元素；只统计 rect 实体
  const wicks = (html.match(/class="sig-wick sig-candle-(up|down)"/g) || []).length;
  const rects = (html.match(/<rect [^>]*class="sig-candle-(up|down)"/g) || []).length;
  assert.strictEqual(wicks, 3);
  assert.strictEqual(rects, 3);
  assert.ok(html.includes("2026-12-26"));
  assert.ok(html.includes("2026-12-30"));
  assert.ok(!html.includes("2026-12-23")); // 只显示最后 3 根（12-26 ~ 12-30）
  assert.ok(!html.includes("2026-12-25"));
});

test("renderKlineSvg：showMarks 根据买卖分与阈值绘制 B/S", () => {
  const bars = [
    [0, 10, 10.8, 9.8, 10.5, 100, 10, 9, 8, 7, 25, 25],
    [1, 10.5, 11, 10.2, 11, 100, 10, 9, 8, 7, 40, 20],
    [2, 11, 11.2, 10.1, 10.2, 100, 10, 9, 8, 7, 25, 25],
    [3, 10.2, 10.3, 9.5, 9.8, 100, 10, 9, 8, 7, 15, 40],
  ];
  const dates = ["2026-12-25", "2026-12-26", "2026-12-29", "2026-12-30"];
  const html = SD.renderKlineSvg({
    bars, dates, range: 4, showMarks: true,
    thresholds: { strong_buy: 20, buy: 10, sell: -10, strong_sell: -20 },
  });
  assert.ok(html.includes('class="sig-mark-buy"'));
  assert.ok(html.includes('class="sig-mark-sell"'));
  assert.ok(html.includes(">B</text>"));
  assert.ok(html.includes(">S</text>"));
  const off = SD.renderKlineSvg({ bars, dates, range: 4, showMarks: false });
  assert.ok(!off.includes("sig-mark-buy"));
});

test("renderKlineSvg：数据不足返回提示；日期文本转义", () => {
  assert.ok(SD.renderKlineSvg({ bars: [], dates: [] }).includes("K线数据不足"));
  assert.ok(SD.renderKlineSvg({ bars: [ROWS[0]], dates: [] }).includes("K线数据不足"));
  const bars = [
    [0, 10, 11, 9, 10.5, 100, 10, null, null, null, null, null],
    [1, 10.5, 12, 10, 11, 100, 10.5, null, null, null, null, null],
  ];
  const html = SD.renderKlineSvg({ bars, dates: ["2026-12-29", "<b>x</b>"], range: 2 });
  assert.ok(html.includes("&lt;b&gt;x&lt;/b&gt;"));
  assert.ok(!html.includes("<b>x</b>"));
});

const DATA = {
  scores: {
    stocks: [
      { c: "600000", n: "浦发银行", p: "main", b: "main", ec: null, cl: 11.75, pc: 1.23, am: 12.5, to: 0.88, sc: 72.3, rk: 12, nf: 18, wc: 1, el: 1, fl: "" },
      { c: "300750", n: "宁德时代", p: "chinext", b: "chinext", ec: null, cl: 215.85, pc: -0.5, am: 80.1, to: 1.2, sc: 60.1, rk: 5, nf: 15, wc: 0.85, el: 0, fl: "ma5_pressure_gt5" },
    ],
  },
  signals: {
    available: true,
    stocks: {
      "600000": { c: "600000", n: "浦发银行", p: "main", b: "main", cl: 11.75, pc: 1.23, am: 12.5, to: 0.88, sc: 72.3, rk: 12, bs: 35.5, ss: 20.2, net: 15.3, lab: 1 },
    },
  },
  monitor: {
    candidates: [
      { c: "002001", n: "某监控股", b: "main", cl: 8.8, pc: 3.2, am: 2.1, bs: 12, ss: 40, net: -28, lab: -1, tier: "卖" },
    ],
  },
  market: {
    concept_deep: {
      ladders: {
        boards: [
          {
            b: "测试概念",
            ladder: [
              { c: "603000", n: "概念龙头", p1: 9.98, r5: 12.3, r20: 30.2, tier: "涨停/领涨", ld: 2, st: 3 },
            ],
            old_dragons: [
              { c: "603111", n: "老龙股", r20: 15.2, r3: -4.1, ld: 3, st: 2, ll: "2026-12-10" },
            ],
          },
        ],
      },
      membership: { names: { "603222": "仅归属股", "603000": "概念龙头" }, index: {} },
    },
    limit_up_ladder: [
      { name: "涨停股", code: "605001", pct_chg: 10.01, streak: 2, amount: 5.5 },
    ],
    limit_down: [
      { name: "跌停股", code: "605002", pct_chg: -9.98, amount: 1.2 },
    ],
  },
};

test("resolveInfo：打分池个股合并信号字段（不虚构字段）", () => {
  const info = SD.resolveInfo(DATA, "600000", "");
  assert.strictEqual(info.found, true);
  assert.strictEqual(info.source, "scores");
  assert.strictEqual(info.name, "浦发银行");
  assert.strictEqual(info.pool, "main");
  assert.strictEqual(info.close, 11.75);
  assert.strictEqual(info.pct, 1.23);
  assert.strictEqual(info.amount, 12.5);
  assert.strictEqual(info.turnover, 0.88);
  assert.strictEqual(info.score, 72.3);
  assert.strictEqual(info.rank, 12);
  assert.strictEqual(info.nFactors, 18);
  assert.strictEqual(info.eligible, 1);
  assert.strictEqual(info.lab, 1);
  assert.strictEqual(info.buyScore, 35.5);
  assert.strictEqual(info.sellScore, 20.2);
  assert.strictEqual(info.netScore, 15.3);
});

test("resolveInfo：非打分池个股按概念/监控/涨跌停/归属逐级回退", () => {
  const m = SD.resolveInfo(DATA, "002001", "");
  assert.strictEqual(m.source, "monitor");
  assert.strictEqual(m.name, "某监控股");
  assert.strictEqual(m.close, 8.8);
  assert.strictEqual(m.lab, -1);
  assert.strictEqual(m.tier, "卖");

  const c = SD.resolveInfo(DATA, "603000", "");
  assert.strictEqual(c.source, "concept_deep");
  assert.strictEqual(c.name, "概念龙头");
  assert.strictEqual(c.pct, 9.98);
  assert.ok(c.note.includes("测试概念"));
  assert.strictEqual(c.close, null);

  const old = SD.resolveInfo(DATA, "603111", "");
  assert.strictEqual(old.source, "concept_deep");
  assert.strictEqual(old.name, "老龙股");

  const lu = SD.resolveInfo(DATA, "605001", "");
  assert.strictEqual(lu.source, "limit_ladder");
  assert.strictEqual(lu.name, "涨停股");
  assert.strictEqual(lu.pct, 10.01);
  assert.ok(lu.note.includes("2 连板"));

  const ld = SD.resolveInfo(DATA, "605002", "");
  assert.strictEqual(ld.source, "limit_ladder");
  assert.strictEqual(ld.pct, -9.98);

  const mem = SD.resolveInfo(DATA, "603222", "");
  assert.strictEqual(mem.source, "membership");
  assert.strictEqual(mem.name, "仅归属股");
  assert.strictEqual(mem.close, null);
});

test("resolveInfo：未知代码使用名称提示兜底且 found=false", () => {
  const u = SD.resolveInfo(DATA, "999999", "某新股");
  assert.strictEqual(u.found, false);
  assert.strictEqual(u.code, "999999");
  assert.strictEqual(u.name, "某新股");
  assert.strictEqual(u.close, null);
  const v = SD.resolveInfo(null, "600000", "");
  assert.strictEqual(v.found, false);
  assert.strictEqual(v.code, "600000");
  assert.strictEqual(v.name, ""); // UI 在名称为空时以代码作为标题
});

console.log(`\n${passed} tests passed`);
