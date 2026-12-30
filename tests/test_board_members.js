/* 板块展开成分股纯逻辑单元测试（node tests/test_board_members.js）
 * 覆盖：排序选项（每个维度独立的 高→低 / 低→高 两个选项）、缺失值恒排最后与同值稳定、
 *      成分股索引合并（scores.stocks + extra）、30 只分页与"展开更多"递增、非法排序回退。
 */
const assert = require("assert");
const BM = require("../web/assets/board-members.js");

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

// 排序选项：5 个维度 × (desc, asc) = 10 个独立选项
test("SORT_OPTIONS：每个维度分别有 高→低(desc) 与 低→高(asc) 两个独立选项", () => {
  const keys = ["score", "pct", "amount", "turnover", "price"];
  assert.strictEqual(BM.SORT_OPTIONS.length, keys.length * 2);
  const ids = BM.SORT_OPTIONS.map((o) => BM.optionId(o.key, o.dir));
  assert.strictEqual(new Set(ids).size, ids.length, "选项 id 不能重复");
  keys.forEach((k) => {
    const desc = BM.findOption(k, "desc");
    const asc = BM.findOption(k, "asc");
    assert.ok(desc && asc, `维度 ${k} 必须有 desc 与 asc 两个独立选项`);
    assert.notStrictEqual(desc.label, asc.label);
    assert.ok(/高→低/.test(desc.label), desc.label);
    assert.ok(/低→高/.test(asc.label), asc.label);
    assert.strictEqual(desc.field, asc.field);
    assert.strictEqual(desc.dir, "desc");
    assert.strictEqual(asc.dir, "asc");
  });
  assert.strictEqual(BM.PAGE_SIZE, 30);
  assert.deepStrictEqual(BM.DEFAULT_SORT, { key: "score", dir: "desc" });
  assert.strictEqual(BM.findOption("score", "sideways"), null);
  const fallback = BM.normalizeSort({ key: "nope", dir: "asc" });
  assert.strictEqual(fallback.key, "score");
  assert.strictEqual(fallback.dir, "desc");
  assert.deepStrictEqual(BM.normalizeSort(null), { key: "score", dir: "desc", field: "sc" });
});

const SCORES = [
  { c: "300674", n: "宇信科技", p: "main", b: "main", cl: 22.85, pc: 10.65, am: 39.28, to: 25.57, sc: 88.5, rk: 3, el: 1 },
  { c: "003029", n: "吉大正元", p: "main", b: "main", cl: 28.56, pc: 10.02, am: 4.2, to: 8.44, sc: 61.2, rk: 120, el: 1 },
  { c: "600570", n: "恒生电子", p: "main", b: "main", cl: 33.1, pc: -2.4, am: 12.0, to: 3.1, sc: 75.0, rk: 20, el: 0 },
  { c: "300059", n: "东方财富", p: "main", b: "main", cl: null, pc: null, am: null, to: null, sc: 50.0, rk: 300, el: 1 },
];
const EXTRA = {
  "688001": ["华兴源创", 30.5, -1.2, 1.2, 2.1, "star"],
  "830799": ["艾融软件", null, null, null, null, "bj"],
  "300674": ["不应覆盖", 0, 0, 0, 0, "main"],
};

test("buildStockIndex：scores 优先、extra 兜底、空值转 null、未知字段安全", () => {
  const idx = BM.buildStockIndex(SCORES, EXTRA);
  assert.strictEqual(idx["300674"].n, "宇信科技");
  assert.strictEqual(idx["300674"].pooled, true);
  assert.strictEqual(idx["300674"].hasScore, true);
  assert.strictEqual(idx["300674"].sc, 88.5);
  assert.strictEqual(idx["688001"].n, "华兴源创");
  assert.strictEqual(idx["688001"].pc, -1.2);
  assert.strictEqual(idx["688001"].am, 1.2);
  assert.strictEqual(idx["688001"].to, 2.1);
  assert.strictEqual(idx["688001"].sc, null);
  assert.strictEqual(idx["688001"].rk, null);
  assert.strictEqual(idx["688001"].pooled, false);
  assert.strictEqual(idx["688001"].board, "star");
  assert.strictEqual(idx["830799"].cl, null);
  assert.strictEqual(idx["830799"].pc, null);
  assert.strictEqual(idx["600570"].el, 0);
  const empty = BM.buildStockIndex(null, null);
  assert.deepStrictEqual(empty, {});
});

test("buildMembers：按成分顺序映射，未知代码保留占位（名称=代码）", () => {
  const idx = BM.buildStockIndex(SCORES, EXTRA);
  const rows = BM.buildMembers(["300674", "688001", "999999", " 003029 ", "", null], idx);
  assert.deepStrictEqual(rows.map((r) => r.c), ["300674", "688001", "999999", "003029"]);
  assert.strictEqual(rows[1].n, "华兴源创");
  assert.strictEqual(rows[2].n, "999999");
  assert.strictEqual(rows[2].missing, true);
  assert.strictEqual(rows[2].sc, null);
  assert.strictEqual(rows[3].n, "吉大正元");
  assert.deepStrictEqual(BM.buildMembers([], idx), []);
});

test("sortMembers：每个维度 高→低 / 低→高 均正确重排（不修改原数组）", () => {
  const idx = BM.buildStockIndex(SCORES, EXTRA);
  const rows = BM.buildMembers(["003029", "688001", "300674", "830799", "600570", "300059"], idx);
  const before = rows.map((r) => r.c);
  const fieldOf = { score: "sc", pct: "pc", amount: "am", turnover: "to", price: "cl" };
  const expectKey = {
    score: (r) => r.sc,
    pct: (r) => r.pc,
    amount: (r) => r.am,
    turnover: (r) => r.to,
    price: (r) => r.cl,
  };
  Object.keys(fieldOf).forEach((key) => {
    const field = fieldOf[key];
    const desc = BM.sortMembers(rows, key, "desc");
    const asc = BM.sortMembers(rows, key, "asc");
    // 取出有值部分：desc 严格非增、asc 严格非减
    const vd = desc.map((r) => r[field]).filter((v) => v != null);
    const va = asc.map((r) => r[field]).filter((v) => v != null);
    for (let i = 1; i < vd.length; i++) assert.ok(vd[i - 1] >= vd[i], `${key} desc 排序错误: ${vd}`);
    for (let i = 1; i < va.length; i++) assert.ok(va[i - 1] <= va[i], `${key} asc 排序错误: ${va}`);
    // 缺失值（null）无论正序倒序都排在最后
    const nullsDesc = desc.slice(vd.length);
    const nullsAsc = asc.slice(va.length);
    assert.ok(nullsDesc.every((r) => r[field] == null), `${key} desc 缺失值应在最后`);
    assert.ok(nullsAsc.every((r) => r[field] == null), `${key} asc 缺失值应在最后`);
    assert.strictEqual(nullsDesc.length, 2, "688001 与 830799 无该字段/无行情");
    // 高→低 与 低→高 互为反向（有值部分）
    assert.deepStrictEqual(
      desc.slice(0, vd.length).map((r) => r.c).reverse(),
      asc.slice(0, va.length).map((r) => r.c)
    );
  });
  assert.deepStrictEqual(rows.map((r) => r.c), before, "sortMembers 不能原地修改输入");
});

test("sortMembers：推荐分排序示例（含非打分池无推荐分排最后）与非法参数回退", () => {
  const idx = BM.buildStockIndex(SCORES, EXTRA);
  const rows = BM.buildMembers(["003029", "688001", "300674", "830799", "600570", "300059"], idx);
  const desc = BM.sortMembers(rows, "score", "desc");
  assert.deepStrictEqual(desc.map((r) => r.c), ["300674", "600570", "003029", "300059", "688001", "830799"]);
  assert.deepStrictEqual(desc.map((r) => r.sc), [88.5, 75, 61.2, 50, null, null]);
  const asc = BM.sortMembers(rows, "score", "asc");
  assert.deepStrictEqual(asc.map((r) => r.c), ["300059", "003029", "600570", "300674", "688001", "830799"]);
  // 涨跌幅排序
  assert.deepStrictEqual(BM.sortMembers(rows, "pct", "desc").map((r) => r.c), ["300674", "003029", "688001", "600570", "300059", "830799"]);
  assert.deepStrictEqual(BM.sortMembers(rows, "pct", "asc").map((r) => r.c), ["600570", "688001", "003029", "300674", "300059", "830799"]);
  // 非法排序键/方向 → 回退到默认（推荐分 高→低）
  assert.deepStrictEqual(BM.sortMembers(rows, "unknown", "asc").map((r) => r.c), desc.map((r) => r.c));
  assert.deepStrictEqual(BM.sortMembers(rows, "score", "weird").map((r) => r.c), desc.map((r) => r.c));
});

test("sortMembers：同值按代码升序稳定排列", () => {
  const rows = [
    { c: "600002", sc: 50 },
    { c: "000001", sc: 50 },
    { c: "300001", sc: 50 },
    { c: "000002", sc: 50 },
  ];
  assert.deepStrictEqual(BM.sortMembers(rows, "score", "desc").map((r) => r.c), ["000001", "000002", "300001", "600002"]);
  assert.deepStrictEqual(BM.sortMembers(rows, "score", "asc").map((r) => r.c), ["000001", "000002", "300001", "600002"]);
  // 空输入安全
  assert.deepStrictEqual(BM.sortMembers(null, "score", "desc"), []);
  assert.deepStrictEqual(BM.sortMembers([], "pct", "asc"), []);
});

test("分页：默认 30 只，一页 30；展开更多每次 +30，封顶总数", () => {
  const codes = [];
  for (let i = 0; i < 75; i++) codes.push(String(600000 + i));
  const idx = BM.buildStockIndex(codes.map((c, i) => ({ c, n: "股" + i, cl: 10, pc: i % 7, am: i, to: 1, sc: 90 - (i % 50), rk: i + 1, el: 1 })), {});
  const rows = BM.buildMembers(codes, idx);
  const sorted = BM.sortMembers(rows, "score", "desc");
  let limit = BM.PAGE_SIZE;
  assert.strictEqual(BM.pageSlice(sorted, limit).length, 30);
  assert.strictEqual(BM.hasMore(limit, sorted.length), true);
  limit = BM.nextLimit(limit, sorted.length);
  assert.strictEqual(limit, 60);
  assert.strictEqual(BM.pageSlice(sorted, limit).length, 60);
  assert.strictEqual(BM.hasMore(limit, sorted.length), true);
  limit = BM.nextLimit(limit, sorted.length);
  assert.strictEqual(limit, 75);
  assert.strictEqual(BM.pageSlice(sorted, limit).length, 75);
  assert.strictEqual(BM.hasMore(limit, sorted.length), false);
  // 恰好 30 只：不需要"展开更多"
  assert.strictEqual(BM.hasMore(30, 30), false);
  // 31 只：展开一次到 31
  assert.strictEqual(BM.nextLimit(30, 31), 31);
  // 空/非法输入
  assert.deepStrictEqual(BM.pageSlice(null, 30), []);
  assert.strictEqual(BM.pageSlice(sorted, 0).length, 0);
  assert.strictEqual(BM.pageSlice(sorted, null).length, 30);
  assert.strictEqual(BM.hasMore(0, 0), false);
  // limit 超过总数页切片仍返回全部
  assert.strictEqual(BM.pageSlice(sorted, 999).length, 75);
  // 排序后翻页不重不漏
  const seen = new Set();
  BM.pageSlice(sorted, 30).concat(BM.pageSlice(sorted, 60).slice(30)).concat(sorted.slice(60)).forEach((r) => seen.add(r.c));
  assert.strictEqual(seen.size, 75);
});

test("三榜/板块数据结构：board_members 结构 {c,e,d,m} 与 extra 兼容", () => {
  // 与 Python build_board_members_payload 输出对齐的最小样例
  const payload = {
    date: "2026-12-30",
    snapshot: "2026-12-30",
    boards: {
      "数字货币": { c: "BK0883", e: "数字货币", d: "2026-12-30", m: ["300674", "003029", "688001"] },
      "跨境支付(CIPS)": { c: "BK1071", e: "跨境支付", d: "2026-12-29", m: ["002104"] },
    },
    extra: { "688001": ["华兴源创", 30.5, -1.2, 1.2, 2.1, "star"] },
  };
  const idx = BM.buildStockIndex(SCORES, payload.extra);
  const rows = BM.buildMembers(payload.boards["数字货币"].m, idx);
  assert.deepStrictEqual(rows.map((r) => [r.c, r.n, r.sc]), [
    ["300674", "宇信科技", 88.5],
    ["003029", "吉大正元", 61.2],
    ["688001", "华兴源创", null],
  ]);
  assert.strictEqual(payload.boards["跨境支付(CIPS)"].e !== "跨境支付(CIPS)", true, "近义映射时 e 与板块名不同，页面据此标注来源");
});

console.log(`\n${passed} tests passed`);
