"""统一 AI 客户端（`AIClient`）与任务执行入口（`run_task`）。

职责边界：
- 只负责「把 AIRequest 交给 Provider 并拿到 AIResponse」：参数校验、超时/重试（仅可重试错误）、
  退避（尊重 Retry-After）、JSON 解析、错误脱敏、调用统计。
- 不读写数据库、不写静态站点、不改权重/信号/回测、不自动调参、不荐股、不自动交易。
- 无密钥时 `available=False`，`complete()` 直接抛 `AIConfigError`，不会发起任何网络请求。

错误处理约定（详见 docs/AI_MODULE.md）：
- 可重试：`AIRateLimitError`(429) / `AITimeoutError` / `AINetworkError` / `AIProviderError`(5xx)。
- 不重试：`AIConfigError` / `AIAuthError`(401/403) / `AIRequestError`(400/404/422) / `AIResponseError` / `AITaskError`。
- 重试次数 = `config.max_retries`（总共尝试 1 + max_retries 次）；退避 = min(0.8 * 2^(n-1), 8s) 或 Retry-After（≤20s）。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from typing import Any, Callable, Mapping

from .config import is_available, load_config, redact
from .errors import (
    AIConfigError,
    AIError,
    AIRequestError,
    AIResponseError,
    AITaskError,
)
from .models import AIConfig, AIMessage, AIRequest, AIResponse, AITask
from .providers import AIProvider, get_provider
from .protocol import validate_output
from .tasks import get_task

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S | re.I)


def parse_json_text(text: str) -> Any:
    """从模型文本中提取 JSON：支持纯 JSON、```json 代码块包裹、前后含少量说明文字。"""
    t = (text or "").strip()
    if not t:
        raise AIResponseError("模型返回为空，无法解析 JSON")
    m = _JSON_FENCE_RE.match(t)
    if m:
        t = m.group(1).strip()
    try:
        return json.loads(t)
    except Exception:  # noqa: BLE001
        pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i : j + 1])
        except Exception:  # noqa: BLE001
            pass
    raise AIResponseError("模型返回不是合法 JSON（可检查 json_mode 兼容性或调整提示词）")


def prepare_task(
    task_name: str, payload: Mapping[str, Any], *, config: AIConfig | None = None
) -> tuple[AITask, AIRequest]:
    """校验任务输入并构造 AIRequest（不发网络，可用于 dry-run/审计）。"""
    cfg = config or load_config()
    task = get_task(task_name)
    if not isinstance(payload, Mapping):
        raise AITaskError("任务输入必须是 JSON 对象（dict）")
    missing = [f for f in task.required_fields if payload.get(f) in (None, "", [], {})]
    if missing:
        raise AITaskError(f"任务 {task.name} 缺少必填字段：{', '.join(missing)}")
    try:
        user_text = task.build_user_prompt(payload)
    except AITaskError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AITaskError(f"任务 {task.name} 输入构建失败：{type(exc).__name__}") from None
    if not isinstance(user_text, str) or not user_text.strip():
        raise AITaskError(f"任务 {task.name} 的提示词为空")
    if len(user_text) > int(cfg.max_context_chars):
        user_text = user_text[: int(cfg.max_context_chars)] + "\n…（输入过长，已截断）"
    temperature = float(cfg.temperature if task.temperature is None else task.temperature)
    max_tokens = int(cfg.max_tokens if not task.max_tokens else min(int(cfg.max_tokens), int(task.max_tokens)))
    messages = (AIMessage("system", task.system_prompt), AIMessage("user", user_text))
    req = AIRequest(
        messages=messages,
        model=cfg.model,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=bool(task.json_mode and task.output == "json"),
        task=task.name,
        metadata={"task_version": task.version},
    )
    return task, req


def validate_task_output(
    task: AITask,
    resp: AIResponse,
    *,
    payload: Mapping[str, Any] | None = None,
    secret: str | None = None,
) -> None:
    """结构校验 + AI 协议校验（内容边界/引用存在性/提案约束/密钥泄露）。

    - 仅对协议中定义了契约的内置 JSON 任务（daily_review / factor_proposal）执行完整协议校验；
    - 自定义任务保持原有 output_fields 校验；
    - 任何校验失败抛 AITaskError，原因写清楚（不含密钥）。
    """
    if task.output != "json":
        # 纯文本任务也做密钥泄露检查
        v = validate_output("freeform", resp.parsed, payload, secret=secret, text=resp.text or "")
        if not v["ok"]:
            raise AITaskError(f"任务 {task.name} 输出不符合 AI 协议（{v.get('code') or 'protocol'}）：{'；'.join(v['errors'][:5])}")
        return
    if not isinstance(resp.parsed, dict):
        raise AITaskError(f"任务 {task.name} 期望 JSON 对象输出，实际为 {type(resp.parsed).__name__}")
    if task.output_fields:
        missing = [k for k in task.output_fields if k not in resp.parsed]
        if missing:
            raise AITaskError(f"任务 {task.name} 输出缺少字段：{', '.join(missing)}")
    if task.name in ("daily_review", "factor_proposal"):
        v = validate_output(task.name, resp.parsed, payload, secret=secret, text=resp.text or "")
        if not v["ok"]:
            code = v.get("code") or "protocol"
            raise AITaskError(f"任务 {task.name} 输出不符合 AI 协议（{code}）：{'；'.join(v['errors'][:5])}")


class AIClient:
    """统一客户端。可注入 provider / sleep 便于测试。"""

    def __init__(
        self,
        config: AIConfig | None = None,
        *,
        provider: AIProvider | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config if config is not None else load_config()
        self.provider = provider if provider is not None else get_provider(self.config.provider)
        self._sleep = sleep or time.sleep

    @property
    def available(self) -> bool:
        return is_available(self.config)

    def complete(self, request: AIRequest) -> AIResponse:
        cfg = self.config
        if not self.available:
            raise AIConfigError(
                "AI 未配置密钥（未发起任何网络请求）：请设置环境变量 QUANTLAB_AI_API_KEY，"
                "或复制 config/ai.example.json 为 config/ai.local.json 并填写（该文件已被 .gitignore 忽略）"
            )
        if not isinstance(request, AIRequest):
            raise TypeError("request 必须是 AIRequest")
        if not (0.0 <= float(request.temperature) <= 2.0):
            raise AIRequestError("temperature 需在 0~2 之间")
        if int(request.max_tokens) <= 0:
            raise AIRequestError("max_tokens 必须为正整数")
        eff = replace(
            request,
            model=request.model or cfg.model,
            temperature=float(request.temperature),
            max_tokens=min(int(request.max_tokens), int(cfg.max_tokens)),
        )
        max_attempts = 1 + int(cfg.max_retries)
        started = time.time()
        last_exc: AIError | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                resp = self.provider.complete(eff, cfg)
            except AIError as exc:
                if cfg.api_key:
                    exc.message = redact(exc.message, cfg.api_key)
                    exc.args = (exc.message,)
                last_exc = exc
                if exc.retryable and attempt < max_attempts:
                    if exc.retry_after is not None:
                        delay = float(exc.retry_after)
                    else:
                        delay = min(0.8 * (2 ** (attempt - 1)), 8.0)
                    self._sleep(max(0.0, min(delay, 20.0)))
                    continue
                raise
            if not isinstance(resp, AIResponse):
                raise AIResponseError("Provider 返回了非 AIResponse 对象")
            text = resp.text or ""
            parsed = parse_json_text(text) if eff.json_mode else None
            return replace(
                resp,
                text=text,
                parsed=parsed,
                model=resp.model or eff.model,
                provider=resp.provider or cfg.provider,
                latency_ms=int((time.time() - started) * 1000),
                attempts=attempt,
                task=request.task if request.task is not None else resp.task,
            )
        if last_exc is not None:  # pragma: no cover - 循环内必然 raise/return
            raise last_exc
        raise AIError("AI 调用失败（未知原因）")  # pragma: no cover

    def prepare_task(self, task_name: str, payload: Mapping[str, Any]) -> tuple[AITask, AIRequest]:
        return prepare_task(task_name, payload, config=self.config)

    def run_task(self, task_name: str, payload: Mapping[str, Any]) -> AIResponse:
        return run_task(task_name, payload, client=self)

    def close(self) -> None:  # 预留：若未来 Provider 使用连接池可在此释放
        return None

    def __enter__(self) -> "AIClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def run_task(task_name: str, payload: Mapping[str, Any], *, client: AIClient | None = None) -> AIResponse:
    """统一任务执行入口：校验输入 → 组消息 → 调 Provider → 解析 JSON → 校验输出字段。"""
    cfg = client.config if client is not None else load_config()
    task, req = prepare_task(task_name, payload, config=cfg)
    cli = client if client is not None else AIClient(cfg)
    resp = cli.complete(req)
    validate_task_output(task, resp, payload=payload, secret=(cfg.api_key or None))
    return resp
