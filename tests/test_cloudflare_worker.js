/* Cloudflare Worker Cron（ops/cloudflare-worker/src/index.mjs）单元测试
 * 覆盖：dispatch 请求构造、Token 缺失、204/5xx/网络错误重试、401/403 不重试、
 *      scheduled 处理器调用、/health 与 404 路由（不访问真实 GitHub API）。
 */
const assert = require("assert");
const path = require("path");
const { pathToFileURL } = require("url");

const WORKER_PATH = path.join(__dirname, "..", "ops", "cloudflare-worker", "src", "index.mjs");
const TOKEN = "test-token-" + "abc123";

let passed = 0;
const tests = [];
function test(name, fn) {
  tests.push([name, fn]);
}

function fakeResp(status, body) {
  const text = body === undefined ? "" : typeof body === "string" ? body : JSON.stringify(body);
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => text,
  };
}

function fakeFetch(handler) {
  const calls = [];
  const f = async (url, init) => {
    calls.push({ url, init });
    return handler(url, init, calls.length);
  };
  f.calls = calls;
  return f;
}

const ENV = {
  GITHUB_TOKEN: TOKEN,
  REPO: "long-delight/quant-model",
  WORKFLOW: "refresh.yml",
  REF: "main",
  RESPECT_GATE: "true",
};

test("buildDispatchRequest：默认构造 GitHub dispatch URL 与 respect_gate 输入", (mod) => {
  const cfg = mod.buildDispatchRequest(ENV);
  assert.strictEqual(
    cfg.url,
    "https://api.github.com/repos/long-delight/quant-model/actions/workflows/refresh.yml/dispatches"
  );
  assert.deepStrictEqual(cfg.payload, { ref: "main", inputs: { respect_gate: "true" } });
  assert.strictEqual(cfg.respectGate, true);
  assert.strictEqual(cfg.ref, "main");
});

test("buildDispatchRequest：RESPECT_GATE=false 时不传 inputs（强制刷新）", (mod) => {
  const cfg = mod.buildDispatchRequest({ ...ENV, RESPECT_GATE: "false" });
  assert.deepStrictEqual(cfg.payload, { ref: "main" });
  assert.strictEqual(cfg.respectGate, false);
});

test("dispatchRefresh：成功 204，方法/请求头/请求体正确", async (mod) => {
  const f = fakeFetch(() => fakeResp(204));
  const res = await mod.dispatchRefresh(ENV, { fetchImpl: f, sleep: async () => {} });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.status, 204);
  assert.strictEqual(res.attempts, 1);
  assert.strictEqual(f.calls.length, 1);
  const { url, init } = f.calls[0];
  assert.ok(url.endsWith("/repos/long-delight/quant-model/actions/workflows/refresh.yml/dispatches"));
  assert.strictEqual(init.method, "POST");
  assert.strictEqual(init.headers.Authorization, "Bearer " + TOKEN);
  assert.strictEqual(init.headers.Accept, "application/vnd.github+json");
  assert.strictEqual(init.headers["X-GitHub-Api-Version"], "2022-11-28");
  assert.strictEqual(init.headers["Content-Type"], "application/json");
  assert.deepStrictEqual(JSON.parse(init.body), { ref: "main", inputs: { respect_gate: "true" } });
});

test("dispatchRefresh：缺少 GITHUB_TOKEN 直接报错且不请求网络", async (mod) => {
  const f = fakeFetch(() => fakeResp(204));
  await assert.rejects(
    () => mod.dispatchRefresh({ ...ENV, GITHUB_TOKEN: "" }, { fetchImpl: f, sleep: async () => {} }),
    /GITHUB_TOKEN/
  );
  assert.strictEqual(f.calls.length, 0);
});

test("dispatchRefresh：500/502 后重试成功（1s、2s 退避）", async (mod) => {
  const f = fakeFetch((u, i, n) => (n < 3 ? fakeResp(n === 1 ? 500 : 502, "err") : fakeResp(204)));
  const sleeps = [];
  const res = await mod.dispatchRefresh(ENV, {
    fetchImpl: f,
    sleep: async (ms) => sleeps.push(ms),
  });
  assert.strictEqual(res.ok, true);
  assert.strictEqual(res.attempts, 3);
  assert.strictEqual(f.calls.length, 3);
  assert.deepStrictEqual(sleeps, [1000, 2000]);
});

test("dispatchRefresh：网络异常重试 3 次后失败", async (mod) => {
  const f = fakeFetch(() => {
    throw new TypeError("network down");
  });
  const sleeps = [];
  await assert.rejects(
    () => mod.dispatchRefresh(ENV, { fetchImpl: f, sleep: async (ms) => sleeps.push(ms) }),
    /network down/
  );
  assert.strictEqual(f.calls.length, 3);
  assert.deepStrictEqual(sleeps, [1000, 2000]);
});

test("dispatchRefresh：401/403 不重试，立刻抛出对应状态", async (mod) => {
  for (const status of [401, 403, 404, 422]) {
    const f = fakeFetch(() => fakeResp(status, "denied"));
    let err = null;
    try {
      await mod.dispatchRefresh(ENV, { fetchImpl: f, sleep: async () => {} });
    } catch (e) {
      err = e;
    }
    assert.ok(err, `HTTP ${status} 应抛出错误`);
    assert.strictEqual(err.status, status);
    assert.strictEqual(err.nonRetryable, true);
    assert.strictEqual(f.calls.length, 1);
  }
});

test("dispatchRefresh：5xx 连续三次失败后报错包含状态码", async (mod) => {
  const f = fakeFetch(() => fakeResp(503, "unavailable"));
  await assert.rejects(
    () => mod.dispatchRefresh(ENV, { fetchImpl: f, sleep: async () => {} }),
    /HTTP 503/
  );
  assert.strictEqual(f.calls.length, 3);
});

test("scheduled 处理器：调用 dispatch 并返回结果", async (mod) => {
  const f = fakeFetch(() => fakeResp(204));
  const origFetch = globalThis.fetch;
  const origLog = console.log;
  const logs = [];
  globalThis.fetch = f;
  console.log = (...args) => logs.push(args.join(" "));
  try {
    const res = await mod.default.scheduled({ cron: "30 10 * * 1-5" }, ENV, {});
    assert.strictEqual(res.ok, true);
    assert.strictEqual(f.calls.length, 1);
    assert.deepStrictEqual(JSON.parse(f.calls[0].init.body), {
      ref: "main",
      inputs: { respect_gate: "true" },
    });
    assert.ok(logs.some((x) => x.includes("[refresh-cron] dispatched") && x.includes("30 10 * * 1-5")));
  } finally {
    globalThis.fetch = origFetch;
    console.log = origLog;
  }
});

test("scheduled 处理器：未配置 Token 时抛错，由 Cloudflare 记录失败", async (mod) => {
  const origFetch = globalThis.fetch;
  const origError = console.error;
  const errs = [];
  globalThis.fetch = fakeFetch(() => fakeResp(204));
  console.error = (...args) => errs.push(args.join(" "));
  try {
    await assert.rejects(
      () => mod.default.scheduled({ cron: "30 10 * * 1-5" }, { ...ENV, GITHUB_TOKEN: "" }, {}),
      /GITHUB_TOKEN/
    );
    assert.ok(errs.some((x) => x.includes("[refresh-cron] dispatch failed")));
  } finally {
    globalThis.fetch = origFetch;
    console.error = origError;
  }
});

test("fetch 路由：/health 返回配置状态但不泄露 Token，未知路径 404", async (mod) => {
  const res = await mod.default.fetch(new Request("https://worker.example/health"), ENV);
  assert.strictEqual(res.status, 200);
  const body = await res.json();
  assert.strictEqual(body.ok, true);
  assert.strictEqual(body.repo, "long-delight/quant-model");
  assert.strictEqual(body.workflow, "refresh.yml");
  assert.strictEqual(body.respect_gate, true);
  assert.strictEqual(body.token_configured, true);
  assert.ok(!JSON.stringify(body).includes(TOKEN), "健康检查不应包含 Token 明文");

  const res404 = await mod.default.fetch(new Request("https://worker.example/run"), ENV);
  assert.strictEqual(res404.status, 404);
});

(async () => {
  const mod = await import(pathToFileURL(WORKER_PATH).href);
  for (const [name, fn] of tests) {
    try {
      await fn(mod);
      passed += 1;
      console.log("ok -", name);
    } catch (e) {
      console.error("FAIL -", name);
      console.error(e && e.stack ? e.stack : e);
      process.exit(1);
    }
  }
  console.log(`\n${passed} tests passed (cloudflare-worker)`);
})();
