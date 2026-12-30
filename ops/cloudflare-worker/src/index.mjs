/**
 * quant-refresh-cron：Cloudflare Worker Cron → GitHub Actions workflow_dispatch
 *
 * 作用：GitHub 自带的 schedule 定时在实测中会延迟 7~10 小时甚至丢失；本 Worker 由
 * Cloudflare 的定时器准点在工作日北京 18:30 / 20:20 / 21:30 调用 GitHub API，立即
 * 触发 refresh.yml。Token 只保存在 Worker secret（GITHUB_TOKEN），不写入仓库。
 *
 * 安全与降级：
 * - 只调用 /repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches；
 * - 传入 inputs.respect_gate=true，让工作流内的新鲜度闸门判断是否真的需要刷新；
 * - 网络错误 / 5xx / 429 最多重试 3 次（1s、2s 退避）；401/403/404/422 不重试；
 * - 日志只输出状态码与 cron 表达式，不打印 Token。
 */

const DEFAULT_REPO = "long-delight/quant-model";
const DEFAULT_WORKFLOW = "refresh.yml";
const DEFAULT_REF = "main";
const MAX_ATTEMPTS = 3;

function strEnv(env, key, fallback) {
  const v = env && env[key];
  const s = v === undefined || v === null ? "" : String(v).trim();
  return s || fallback;
}

function truthy(value, fallback = true) {
  const s = value === undefined || value === null ? "" : String(value).trim().toLowerCase();
  if (!s) return fallback;
  return !["0", "false", "no", "off"].includes(s);
}

export function buildDispatchRequest(env) {
  const repo = strEnv(env, "REPO", DEFAULT_REPO);
  const workflow = strEnv(env, "WORKFLOW", DEFAULT_WORKFLOW);
  const ref = strEnv(env, "REF", DEFAULT_REF);
  const respectGate = truthy(env && env.RESPECT_GATE, true);
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${encodeURIComponent(workflow)}/dispatches`;
  const payload = { ref };
  if (respectGate) payload.inputs = { respect_gate: "true" };
  return { url, payload, repo, workflow, ref, respectGate };
}

/**
 * 调用 GitHub API 触发一次 workflow_dispatch。
 * 返回 { ok, status, attempts, url, respectGate }；失败抛出 Error（带 .status/.nonRetryable）。
 */
export async function dispatchRefresh(env, opts = {}) {
  const fetchImpl = opts.fetchImpl || fetch;
  const sleep = opts.sleep || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
  const token = strEnv(env, "GITHUB_TOKEN", "");
  if (!token) {
    const err = new Error("缺少 Worker secret GITHUB_TOKEN");
    err.nonRetryable = true;
    throw err;
  }
  const { url, payload, respectGate } = buildDispatchRequest(env);
  const init = {
    method: "POST",
    headers: {
      Authorization: `Bearer ${token}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "Content-Type": "application/json",
      "User-Agent": "quantlab-refresh-cron/1.0",
    },
    body: JSON.stringify(payload),
  };

  let lastError = null;
  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt += 1) {
    try {
      const resp = await fetchImpl(url, init);
      if (resp.status === 204 || resp.ok) {
        return { ok: true, status: resp.status, attempts: attempt, url, respectGate };
      }
      const text = typeof resp.text === "function" ? await resp.text().catch(() => "") : "";
      const message = `GitHub dispatch HTTP ${resp.status}${text ? ": " + text.slice(0, 200) : ""}`;
      const err = new Error(message);
      err.status = resp.status;
      // 鉴权/权限/仓库或工作流不存在/参数错误：重试无意义
      if ([400, 401, 403, 404, 422].includes(resp.status)) {
        err.nonRetryable = true;
        throw err;
      }
      lastError = err;
    } catch (err) {
      if (err && err.nonRetryable) throw err;
      lastError = err;
    }
    if (attempt < MAX_ATTEMPTS) {
      await sleep(attempt * 1000);
    }
  }
  throw lastError || new Error("GitHub dispatch failed");
}

function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

export default {
  async scheduled(event, env, ctx) {
    const cron = event && event.cron ? event.cron : "";
    try {
      const res = await dispatchRefresh(env);
      console.log(
        `[refresh-cron] dispatched cron=${cron} status=${res.status} attempts=${res.attempts} respect_gate=${res.respectGate}`
      );
      return res;
    } catch (err) {
      console.error(
        `[refresh-cron] dispatch failed cron=${cron}: ${err && err.name ? err.name : "Error"}: ${err && err.message ? err.message : err}`
      );
      throw err;
    }
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/" || url.pathname === "/health") {
      const cfg = buildDispatchRequest(env);
      return jsonResponse({
        ok: true,
        service: "quant-refresh-cron",
        repo: cfg.repo,
        workflow: cfg.workflow,
        ref: cfg.ref,
        respect_gate: cfg.respectGate,
        token_configured: Boolean(strEnv(env, "GITHUB_TOKEN", "")),
        time_utc: new Date().toISOString(),
      });
    }
    return jsonResponse({ ok: false, error: "not_found" }, 404);
  },
};
