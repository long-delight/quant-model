# Cloudflare Worker Cron：准点触发刷新（方案 2）

## 为什么需要它

GitHub Actions 自带的 `schedule` 定时是「尽力而为」：本仓库实测 18:30 / 20:20 的定时会被延迟 **7~10 小时**（实际在次日凌晨 2~4 点才跑），偶尔还会直接丢失。所以即使 `refresh.yml` 里的 cron 写得没错，收盘后你打开网页仍会看到昨天的数据。

这个 Worker 做的事情可以用一句话概括：

> **让 Cloudflare 负责准点「打电话」，GitHub 只负责「接电话后马上干活」。**

具体流程：

1. Cloudflare 的定时器（Cron Trigger）在工作日北京时间 **18:30 / 20:20 / 21:30** 准点醒来；
2. Worker 用保存在 Cloudflare 密钥里的 GitHub Token，调用 GitHub API：
   `POST /repos/long-delight/quant-model/actions/workflows/refresh.yml/dispatches`
   并带上 `inputs.respect_gate=true`；
3. GitHub 收到请求后**立即**启动 `refresh.yml`（这条 API 调用不受 `schedule` 调度延迟影响）；
4. 工作流里的新鲜度闸门（`scripts/refresh_gate.py`）检查：
   - 如果「当前应已收盘的最新交易日」的数据已经完整入库（覆盖率 ≥ 90%），或者当天是节假日/非交易日 → **跳过**（几十秒结束，不浪费一次 8 分钟的刷新）；
   - 如果数据还没更新或覆盖率不够 → 正常刷新、重算并部署 GitHub Pages；
5. 18:30 若因数据源未齐全而回退到上一交易日，20:20 会再次检查并补跑；21:30 为末次兜底。

> 页面上的「手动更新」按钮不传 `respect_gate`（默认 `false`），仍然保持「强制刷新、不受闸门限制」的行为；GitHub 自带的定时也保留作为备用，两者都受闸门保护，不会重复刷新。

## Token 准备

复用你之前为页面「手动更新」生成的那个细粒度 Token 即可（或新建一个）：

- Resource owner：`long-delight`
- Repository access：Only select repositories → `long-delight/quant-model`
- Permissions：
  - **Actions: Read and write**（必须，用于 `workflow_dispatch`）
  - Metadata: Read-only（GitHub 自动附带）
  - 不需要 Contents / Workflows 等其他权限
- 过期时间：按你之前选的 90 天；到期后重新生成并更新 Worker secret（页面里保存的 Token 也要一起换）。

**Token 只保存在 Cloudflare Worker 的 Secret 里，不会写进本仓库的任何文件。**

## 部署方式 A：Wrangler CLI（推荐）

前提：已安装 Node.js 18+，并有一个免费的 Cloudflare 账号。

```bash
cd ops/cloudflare-worker
npx wrangler login                          # 浏览器授权 Cloudflare
npx wrangler secret put GITHUB_TOKEN        # 粘贴上面生成的 GitHub Token（不会回显）
npx wrangler deploy                         # 部署 Worker + 3 条 Cron 触发器
```

部署后会输出 Worker 地址（形如 `https://quant-refresh-cron.<你的子域>.workers.dev`）。验证：

```bash
curl https://quant-refresh-cron.<你的子域>.workers.dev/health
```

返回类似：

```json
{
  "ok": true,
  "service": "quant-refresh-cron",
  "repo": "long-delight/quant-model",
  "workflow": "refresh.yml",
  "ref": "main",
  "respect_gate": true,
  "token_configured": true,
  "time_utc": "2026-12-30T14:10:00.000Z"
}
```

本地模拟定时触发（不改真实数据，只验证 Worker 能调到 GitHub API）：

```bash
npx wrangler dev --test-scheduled
# 另开一个终端：
curl "http://localhost:8787/__scheduled?cron=30+10+*+*+1-5"
```

看到日志 `[refresh-cron] dispatched cron=30 10 * * 1-5 status=204 ...`，并且 GitHub 仓库 Actions 里出现一次 `workflow_dispatch`（来源不是你的页面按钮）即成功。

## 部署方式 B：Cloudflare 网页控制台（不装 Wrangler）

1. 登录 <https://dash.cloudflare.com> → Workers & Pages → Create → Create Worker，名称例如 `quant-refresh-cron`；
2. Deploy 后点 Edit code，把 `ops/cloudflare-worker/src/index.mjs` 的全部内容粘贴进去并 Deploy；
3. 进入该 Worker → Settings → Variables and Secrets：
   - 添加 Secret：名称 `GITHUB_TOKEN`，值粘贴 GitHub Token；
   - 添加 Text 变量（若不用默认值）：`REPO=long-delight/quant-model`、`WORKFLOW=refresh.yml`、`REF=main`、`RESPECT_GATE=true`；
4. 进入 Triggers → Cron Triggers，添加 3 条（Cloudflare 界面按 UTC 填写）：
   - `30 10 * * 1-5`（北京 18:30）
   - `20 12 * * 1-5`（北京 20:20）
   - `30 13 * * 1-5`（北京 21:30）
5. 保存后可在 Worker 的 Logs / Live logs 中查看每天 18:30 左右的 `[refresh-cron] dispatched ...` 日志。

## 使用 cron-job.org 的零代码替代方案

如果你不想用 Cloudflare，cron-job.org 等支持「自定义 POST + 请求头 + 请求体」的免费定时服务也可以达到同样效果，配置为：

- URL：`https://api.github.com/repos/long-delight/quant-model/actions/workflows/refresh.yml/dispatches`
- Method：`POST`
- Headers：
  - `Authorization: Bearer <你的 GitHub Token>`
  - `Accept: application/vnd.github+json`
  - `X-GitHub-Api-Version: 2022-11-28`
  - `Content-Type: application/json`
- Request body：`{"ref":"main","inputs":{"respect_gate":"true"}}`
- 时间：周一至周五 18:30、20:20、21:30（Asia/Shanghai）

> Token 会保存在第三方服务里，介意的话优先用 Cloudflare Worker（Secret 加密存储，仍免费）。

## 费用与配额

- Cloudflare Workers 免费计划：每天 10 万次请求，Cron Triggers 免费；本方案每天只触发 3 次，消耗可忽略。
- GitHub Actions：跳过时约 25 秒，真正刷新约 8~15 分钟；都在免费额度内。

## 排查

| 现象 | 排查 |
|---|---|
| `/health` 返回 `token_configured: false` | 没设置 Secret `GITHUB_TOKEN`，或变量名拼写不一致 |
| Worker 日志 `dispatch failed ... HTTP 401/403` | Token 过期、不是 `long-delight/quant-model`、或缺 `Actions: Read and write`；重新生成后 `wrangler secret put GITHUB_TOKEN` |
| Worker 日志 `HTTP 404` | 仓库/工作流名不对，或 Token 无权访问该仓库 |
| Worker 显示 dispatched 但数据没更新 | 打开 GitHub Actions 查看该次 `workflow_dispatch` 日志：若闸门 `skip=true`，说明该交易日已完整（正常）；若刷新失败，看 Run 日志 |
| 页面仍是旧数据 | GitHub Pages 对 HTML/bundle 缓存 10 分钟（`max-age=600`），强刷或等几分钟；也可以点页面「手动更新」强制刷新 |

## 文件说明

- `wrangler.toml`：Worker 名称、变量（仓库/工作流/分支/是否走闸门）与 3 条 Cron 表达式；
- `src/index.mjs`：Worker 逻辑（无第三方依赖，仅使用 `fetch`）；
- 本文件：部署与原理说明。
