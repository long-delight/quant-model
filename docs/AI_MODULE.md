# AI 模型 API 接入模块（`quantlab.ai`）

> 状态：v0.10.0 基础设施，**仅作为本地 CLI 的统一 AI 调用入口**；未接入任何分析功能、页面、定时任务，也不会自动调用或自动调参。
> 适用场景：后续「AI 复盘摘要 / 因子解释 / 信号说明」等分析任务统一走本模块；是否需要启用、用哪个模型与预算由你确认。

## 1. 职责边界

| 负责 | 不负责 |
|---|---|
| 从环境变量或本地未受控文件读取配置与密钥 | 保存/上传/打印密钥；不写入源码、仓库配置、示例文件、数据库、bundle、日志、异常文本 |
| 统一请求/响应契约（`AIRequest` / `AIResponse`） | 业务分析本身（由任务提示词定义） |
| Provider 适配（OpenAI 兼容协议）与注册表 | 不修改因子权重、买卖点、回测、监控规则或模拟盘 |
| 超时、可重试错误的指数退避、错误分层与脱敏 | 不自动下单、不接券商、不荐股、不给买卖指令、不承诺收益 |
| 任务模板注册与输入/输出校验（`AITask`） | 不写数据库、不写 `web/data/bundle.js`、不改变静态站点 |
| 用量与可选费用估算（`AIUsage`） | 不做并发批量、不做后台常驻；默认同步单次调用 |

模块结构（`quantlab/ai/`）：

```
__init__.py   公共导出（AIClient / run_task / load_config / 错误 / 数据类）
models.py     AIConfig / AIMessage / AIRequest / AIResponse / AIUsage / AITask
errors.py     AIError 及子类（含 retryable / status / retry_after）
config.py     配置与密钥加载、掩码、脱敏、git 跟踪检查、status_summary
providers.py  AIProvider 基类 + OpenAICompatibleProvider + MockProvider + 注册表
tasks.py      AITask 注册表 + 内置任务（daily_review / factor_explain / freeform）
client.py     AIClient（重试/JSON 解析/脱敏/校验）与 run_task / prepare_task
```

## 2. 密钥与配置（必须遵守）

**只支持两种来源，优先级：环境变量 > 本地文件 > 默认值。**

### 方式 A：环境变量（推荐，不落盘）

```bash
# Windows PowerShell（仅当前会话生效；不要写进任何仓库文件）
$env:QUANTLAB_AI_API_KEY = "你的密钥"
# 可选：覆盖默认项
$env:QUANTLAB_AI_BASE_URL = "https://api.deepseek.com/v1"
$env:QUANTLAB_AI_MODEL = "deepseek-chat"
$env:QUANTLAB_AI_TIMEOUT = "30"
$env:QUANTLAB_AI_MAX_TOKENS = "1200"
$env:QUANTLAB_AI_MAX_RETRIES = "2"

# macOS / Linux
export QUANTLAB_AI_API_KEY="你的密钥"
```

### 方式 B：本地未受控文件（不进 git）

```bash
cp config/ai.example.json config/ai.local.json   # 然后编辑 api_key
```

- 默认读取 `config/ai.local.json`（项目内，**已被 `.gitignore` 忽略**）；也支持 `~/.quantlab/ai.json`；可用 `QUANTLAB_AI_CONFIG` 指向其他路径。
- `config/ai.example.json` 只含占位符（`api_key` 为空），可安全提交；**不要**在示例文件里填真实密钥。
- 配置字段：

| 字段 | 默认 | 说明 |
|---|---|---|
| `provider` | `openai_compatible` | Provider 名（内置 `openai_compatible`、`mock`） |
| `base_url` | `https://api.deepseek.com/v1` | 必须是 `https://`（仅本机 `http://localhost` / `127.0.0.1` 允许，用于 mock 服务） |
| `model` | `deepseek-chat` | 模型名（按所选供应商填写） |
| `api_key` | 空 | 密钥；为空视为未配置（`available=false`，不发请求） |
| `timeout_sec` | `30` | 单次请求读超时（1~600 秒） |
| `max_retries` | `2` | 可重试错误的最大重试次数（0~5；总共最多 1+该次数 次尝试） |
| `temperature` | `0.2` | 0~2；分析类任务默认低温度 |
| `max_tokens` | `1200` | 单次输出上限（1~8192）；请求里的上限会被它截断 |
| `max_context_chars` | `8000` | 输入提示词最大字符（超出截断，控制费用） |
| `price_per_million_input` / `price_per_million_output` | `0` | 可选，元/百万 token，用于 `usage.cost_estimate` 估算（按供应商账单为准） |

环境变量：`QUANTLAB_AI_API_KEY`、`QUANTLAB_AI_CONFIG`、`QUANTLAB_AI_PROVIDER`、`QUANTLAB_AI_BASE_URL`、`QUANTLAB_AI_MODEL`、`QUANTLAB_AI_TIMEOUT`、`QUANTLAB_AI_MAX_RETRIES`、`QUANTLAB_AI_TEMPERATURE`、`QUANTLAB_AI_MAX_TOKENS`、`QUANTLAB_AI_PRICE_INPUT`、`QUANTLAB_AI_PRICE_OUTPUT`。

### 安全铁律

1. **绝不**把密钥写入任何受版本控制的文件（源码、README、`config/*.json`、`docs/`、测试、workflow、示例文件）。
2. **绝不**截图、粘贴到聊天/Issue/PR，或同步到网盘/笔记/共享目录；分享项目时请确认不带 `config/ai.local.json`、`.env`、`~/.quantlab/ai.json`。
3. 本地文件建议限制权限（macOS/Linux `chmod 600 config/ai.local.json`）；`.gitignore` 已忽略 `config/ai.local.json`、`config/ai.local.*.json`、`.env`、`.env.*`、`*.key`、`*.pem`、`.secrets/`。
4. 本模块输出：`ai-status` 只展示掩码（如 `sk-***4f2a`）；异常信息会经过 `redact()` 脱敏；`AIConfig.api_key` 不参与 `repr`；SQLite / `bundle.js` / 日志不写入密钥。
5. **一旦怀疑泄露**：立即到供应商控制台作废（revoke）该密钥并重新生成，然后清理 git 历史（`git rm --cached <file>` 并重写历史）——仅删除文件不轮换密钥是不够的（历史里仍可读）。

### 防误提交机制（四层）

| 层 | 位置 | 作用 |
|---|---|---|
| 1. 忽略规则 | `.gitignore` | `config/ai.local.json`、`config/ai.local.*.json`、`.env*`、`*.key`、`*.pem`、`.secrets/` 不入库；仅 `config/ai.example.json` 可提交 |
| 2. 本地钩子（可选启用） | `.githooks/pre-commit` | 提交前扫描暂存区（`scripts/check_secrets.py --staged`），发现敏感文件/疑似密钥即拦截。启用：`git config core.hooksPath .githooks` |
| 3. CI 强制扫描 | `.github/workflows/secret-scan.yml` | 推送到 main / PR 时扫描全部已跟踪文件；失败说明仓库里已有疑似密钥，需立刻移除并轮换 |
| 4. 测试守护 | `tests/test_ai_security.py` | 断言 `.gitignore` 规则、示例文件仅占位符、`config/ai.local.json` 未被跟踪、受控文件无密钥模式、`ai-status` 不泄露完整 key |

手动检查：`python scripts/check_secrets.py`（扫描已跟踪文件）或 `python scripts/check_secrets.py --staged`（暂存区）。

## 3. 输入 / 输出格式

```python
from quantlab.ai import AIMessage, AIRequest, AIClient, load_config

client = AIClient(load_config())           # 无密钥时 client.available == False
resp = client.complete(AIRequest(
    messages=(AIMessage("system", "你是严谨的量化研究助手…"),
              AIMessage("user", "用三句话解释截面百分位。")),
    temperature=0.2, max_tokens=300, json_mode=False, task="adhoc",
))
print(resp.text)            # 模型原始文本
print(resp.usage, resp.latency_ms, resp.attempts)
```

`AIRequest`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `messages` | `tuple[AIMessage, ...]` | 必填、非空；`role ∈ system / user / assistant` |
| `model` | `str \| None` | 缺省用配置的 `model` |
| `temperature` | `float` | 0~2（默认 0.2） |
| `max_tokens` | `int` | 输出上限；超过配置 `max_tokens` 会被截断到配置值 |
| `json_mode` | `bool` | 要求返回 JSON 对象（请求 `response_format={"type":"json_object"}`；`AIClient` 解析到 `parsed`） |
| `task` | `str \| None` | 任务名（审计用，返回在 `AIResponse.task`） |
| `metadata` | `Mapping` | 仅调用方自用（不发送给模型） |

`AIResponse`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `text` | `str` | 模型原始输出 |
| `parsed` | `Any \| None` | `json_mode=True` 时解析后的对象（dict/list）；否则 `None` |
| `model` / `provider` | `str` | 实际模型名 / Provider 名 |
| `usage` | `AIUsage` | `prompt_tokens` / `completion_tokens` / `total_tokens` / `cost_estimate`（可空） |
| `latency_ms` | `int` | 总耗时（含重试等待） |
| `request_id` | `str \| None` | 供应商请求 id（若有） |
| `finish_reason` | `str \| None` | `stop` / `length` / `content_filter` 等 |
| `task` | `str \| None` | 任务名 |
| `attempts` | `int` | 实际尝试次数 |

## 4. 错误处理与重试

所有错误继承 `AIError`（`quantlab.ai.errors`），带 `code`、`status`、`retryable`、`retry_after` 与 `to_dict()`。

| 异常 | 触发 | 可重试 | 建议处理 |
|---|---|---|---|
| `AIConfigError` | 未配置密钥、配置非法/非 https、未知 Provider/Task | 否 | 按 `ai-status` 提示配置；不会发请求 |
| `AIAuthError` | 401/403（密钥无效、无权限、余额不足） | 否 | 检查/更换密钥或充值，勿重复重试 |
| `AIRateLimitError` | 429（限流/配额） | 是 | 按 `Retry-After` 等待后重试，降低频率 |
| `AITimeoutError` | 请求超时 | 是 | 稍后重试或调大 `timeout_sec` |
| `AINetworkError` | 连接/DNS/代理/TLS 错误 | 是 | 检查网络/代理后重试 |
| `AIProviderError` | 5xx 或其他异常 HTTP 状态 | 5xx 是；其余否 | 稍后重试；持续失败查看供应商状态 |
| `AIRequestError` | 400/404/422（模型名错误、参数/`json_mode` 不兼容） | 否 | 检查 `model`、参数；部分供应商不支持 `response_format` 可在任务里设 `json_mode=False` |
| `AIResponseError` | 响应结构异常/为空、`json_mode` 下不是合法 JSON | 否 | 检查模型/提示词；`AIClient` 会尝试提取 ```json 代码块或 `{...}` 片段 |
| `AITaskError` | 未知任务、缺必填字段、输出缺字段/非对象 | 否 | 按提示补齐输入或检查任务定义 |

重试策略（`AIClient.complete`）：

- 尝试次数 = `1 + config.max_retries`；
- 仅对 `retryable=True` 的错误重试；退避 = `min(0.8 × 2^(n-1), 8s)`，若响应带 `Retry-After` 则优先使用（上限 20 秒）；
- 所有错误消息在抛出前经 `redact(text, api_key)` 脱敏，不包含完整密钥；
- 结果里的 `attempts` 可审计；`latency_ms` 包含重试等待时间。

## 5. 扩展点

### 5.1 新增分析任务（推荐方式）

```python
from quantlab.ai import AITask, register_task, run_task

def _build_my_task(payload):
    return "以下是数据（JSON）：\n" + str(payload.get("data")) + "\n请输出 JSON：{summary, risks}"

register_task(AITask(
    name="my_task",                       # 小写字母/数字/下划线
    title="自定义分析",
    description="说明用途与输入",
    system_prompt="你是……只使用给定数据……不荐股、不给买卖指令、不承诺收益。",
    build_user_prompt=_build_my_task,
    output="json",                        # json | text
    required_fields=("data",),            # 缺字段抛 AITaskError
    output_fields=("summary", "risks"),   # 校验模型输出必须包含的键
    temperature=0.2, max_tokens=600, json_mode=True,
))

resp = run_task("my_task", {"data": {...}})
```

内置任务：`daily_review`（盘后复盘摘要，必填 `trade_date`、`market`）、`factor_explain`（因子释义，必填 `factor`）、`freeform`（通用问答，必填 `prompt`，可选 `context`）。可用 `python -m quantlab ai-run --list-tasks` 查看。

### 5.2 新增 Provider

```python
from quantlab.ai import AIProvider, register_provider

class MyProvider(AIProvider):
    name = "my_provider"
    def complete(self, request, config):
        # 发请求、解析响应；抛 AIError 子类（超时/鉴权/限流/5xx 等）
        return AIResponse(text="...", model=config.model, provider=self.name)

register_provider("my_provider", MyProvider)
```

配置里把 `provider` 设为 `my_provider` 即可。Provider 只做单次请求与解析；重试、脱敏、JSON 解析、输出校验由 `AIClient` 统一处理。

## 6. 费用与合规

- 默认**不配置密钥 = 不产生任何调用与费用**；`available=False` 时 `complete()` 直接报错，不发请求。
- 费用控制三件套：`max_context_chars`（输入截断）、`max_tokens`（输出上限，且请求上限不能超过配置值）、`max_retries`（重试次数）；只对可重试错误重试。
- 可在配置里填单价获得 `usage.cost_estimate` 估算（单位：元；以供应商账单为准）。
- 合规：AI 输出仅用于个人研究辅助，**不构成投资建议**；本模块不自动修改权重/信号/回测/模拟盘，不自动交易，不荐股、不给买卖指令、不承诺收益。所有内置任务的系统提示词已写明这些约束。

## 7. 验证命令

```bash
# 1) 配置状态（只显示掩码；无密钥也可运行）
python -m quantlab ai-status

# 2) 查看可用任务
python -m quantlab ai-run --list-tasks

# 3) 不发网络的 dry-run：只打印将发送的请求摘要（system/user 文本、长度、model、json_mode）
python -m quantlab ai-run --task daily_review --input payload.json --dry-run

# 4) 用 mock provider 验证整条调用链（不需要密钥、不发网络）
$env:QUANTLAB_AI_PROVIDER="mock"; python -m quantlab ai-run --task freeform --input-json '{"prompt":"hello"}'

# 5) 真实调用（需要配置密钥；会产生费用）
python -m quantlab ai-run --task freeform --input-json '{"prompt":"解释截面百分位"}' --json

# 6) 安全与单元测试
python scripts/check_secrets.py
python -m pytest tests/test_ai.py tests/test_ai_security.py -q
```

## 8. 当前未覆盖 / 后续

- 未接入页面（静态页面不接触密钥、不直接调用 AI）、未接入 GitHub Actions 自动任务（Actions 不配置 AI 密钥；若后续要云端调用，应使用 GitHub Secrets 并显式开启）、未接入 `refresh` 流程。
- 未实现流式输出、多轮会话记忆、函数调用/工具调用、embedding；Provider 目前仅内置 OpenAI 兼容协议与 mock。
- AI 分析结果尚未接入任何 UI 或报告（后续可按「新任务 + 本地生成报告」方式接入，默认仍不自动调参）。
- 接口为同步单次调用；如需批量分析，由调用方自行串行控制频率与预算。
