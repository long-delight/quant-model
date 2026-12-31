"""Provider 适配层与注册表（扩展点之一）。

内置 Provider：
- `openai_compatible`：POST `{base_url}/chat/completions`（OpenAI 兼容协议；DeepSeek、通义兼容模式、
  Kimi、OpenAI 等均适用）。请求头带 Bearer 密钥，但异常/日志不记录请求头。
- `mock`：本地回显，不发网络请求，用于测试调用链与离线验证；返回结构与其他 Provider 一致。

新增 Provider：继承 `AIProvider` 实现 `complete(request, config) -> AIResponse`，
再 `register_provider("your_name", YourProvider)` 即可在配置中 `provider: "your_name"` 使用。
Provider 只负责**一次**请求与响应解析；重试、退避、JSON 提取、脱敏、输出校验由 `AIClient` 统一处理。
"""
from __future__ import annotations

import json
import time

from .errors import (
    AIAuthError,
    AIError,
    AINetworkError,
    AIProviderError,
    AIRateLimitError,
    AIRequestError,
    AIResponseError,
    AITimeoutError,
)
from .config import redact
from .models import AIConfig, AIRequest, AIResponse, AIUsage


class AIProvider:
    """Provider 基类。"""

    name = "base"

    def complete(self, request: AIRequest, config: AIConfig) -> AIResponse:  # pragma: no cover - 抽象
        raise NotImplementedError


PROVIDERS: dict[str, type[AIProvider]] = {}


def register_provider(name: str, cls: type[AIProvider]) -> None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Provider 名称不能为空")
    if not isinstance(cls, type) or not issubclass(cls, AIProvider):
        raise TypeError("Provider 必须是 AIProvider 的子类")
    PROVIDERS[name.strip()] = cls


def get_provider(name: str) -> AIProvider:
    from .errors import AIConfigError

    if name not in PROVIDERS:
        raise AIConfigError(f"未知的 AI Provider：{name!r}（可用：{', '.join(sorted(PROVIDERS))}）")
    return PROVIDERS[name]()


def list_providers() -> list[str]:
    return sorted(PROVIDERS)


def _int_or_none(v) -> int | None:
    try:
        if v is None:
            return None
        return int(v)
    except (TypeError, ValueError):
        return None


def _retry_after(resp) -> float | None:
    raw = resp.headers.get("Retry-After") if resp is not None else None
    if raw is None:
        return None
    try:
        v = float(str(raw).strip())
        return max(0.0, min(v, 60.0))
    except ValueError:
        return None


def _error_detail(resp, secret: str) -> str:
    """从错误响应中提取简短信息（脱敏、截断；不包含请求头）。"""
    detail = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("code") or "")
            elif err:
                detail = str(err)
            if not detail:
                detail = str(data.get("message") or data.get("detail") or "")
    except Exception:  # noqa: BLE001
        pass
    if not detail:
        try:
            detail = (resp.text or "")[:300]
        except Exception:  # noqa: BLE001
            detail = ""
    detail = " ".join(detail.split())
    detail = redact(detail, secret)
    return detail[:300]


class OpenAICompatibleProvider(AIProvider):
    """OpenAI 兼容 Chat Completions Provider。"""

    name = "openai_compatible"

    def complete(self, request: AIRequest, config: AIConfig) -> AIResponse:
        import requests

        base = config.base_url.rstrip("/")
        url = base + "/chat/completions"
        payload: dict = {
            "model": request.model or config.model,
            "messages": [m.to_dict() for m in request.messages],
            "temperature": float(request.temperature),
            "max_tokens": int(request.max_tokens),
            "stream": False,
        }
        if request.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "quantlab-ai/1.0",
        }
        read_timeout = float(config.timeout_sec)
        connect_timeout = min(10.0, read_timeout)
        started = time.time()
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=(connect_timeout, read_timeout))
        except requests.Timeout:
            raise AITimeoutError(f"AI 请求超时（>{config.timeout_sec:.0f}s）") from None
        except requests.ConnectionError:
            raise AINetworkError("无法连接 AI 服务（网络/代理/TLS 问题）") from None
        except requests.RequestException as exc:  # 其他请求层错误（不带请求头）
            raise AINetworkError(f"AI 请求异常：{type(exc).__name__}") from None
        latency_ms = int((time.time() - started) * 1000)
        status = int(resp.status_code)

        if status >= 400:
            detail = _error_detail(resp, config.api_key)
            if status in (401, 403):
                raise AIAuthError(
                    f"AI 鉴权失败（HTTP {status}）：请检查密钥是否有效/有权限/余额充足" + (f"；{detail}" if detail else ""),
                    status=status,
                )
            if status == 429:
                raise AIRateLimitError(
                    "AI 触发限流或配额上限（HTTP 429）" + (f"；{detail}" if detail else ""),
                    status=status,
                    retry_after=_retry_after(resp),
                )
            if status in (400, 404, 422):
                raise AIRequestError(
                    f"AI 请求被拒绝（HTTP {status}）：请检查 model/参数/json_mode 兼容性" + (f"；{detail}" if detail else ""),
                    status=status,
                )
            if status >= 500:
                raise AIProviderError(
                    f"AI 服务暂时不可用（HTTP {status}）" + (f"；{detail}" if detail else ""),
                    status=status,
                    retryable=True,
                )
            raise AIProviderError(
                f"AI 服务返回异常状态（HTTP {status}）" + (f"；{detail}" if detail else ""),
                status=status,
                retryable=False,
            )

        try:
            data = resp.json()
        except ValueError:
            raise AIResponseError(f"AI 服务返回非 JSON 响应（HTTP {status}）", status=status) from None
        if not isinstance(data, dict):
            raise AIResponseError("AI 响应结构异常（顶层不是对象）", status=status)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AIResponseError("AI 响应缺少 choices", status=status)
        msg = choices[0].get("message")
        if not isinstance(msg, dict):
            raise AIResponseError("AI 响应缺少 message", status=status)
        content = msg.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)
        u = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt_tokens = _int_or_none(u.get("prompt_tokens"))
        completion_tokens = _int_or_none(u.get("completion_tokens"))
        total_tokens = _int_or_none(u.get("total_tokens"))
        cost = None
        if prompt_tokens is not None and completion_tokens is not None and (
            config.price_per_million_input or config.price_per_million_output
        ):
            cost = round(
                prompt_tokens / 1e6 * config.price_per_million_input
                + completion_tokens / 1e6 * config.price_per_million_output,
                6,
            )
        return AIResponse(
            text=content,
            model=str(data.get("model") or payload["model"]),
            provider=self.name,
            usage=AIUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cost_estimate=cost,
            ),
            latency_ms=latency_ms,
            request_id=str(data.get("id")) if data.get("id") else (resp.headers.get("x-request-id") or None),
            finish_reason=choices[0].get("finish_reason"),
            task=request.task,
        )


class MockProvider(AIProvider):
    """本地回显 Provider（不发网络；用于测试/验证调用链）。"""

    name = "mock"

    def complete(self, request: AIRequest, config: AIConfig) -> AIResponse:
        started = time.time()
        last_user = next((m.content for m in reversed(request.messages) if m.role == "user"), "")
        if request.json_mode:
            # 覆盖内置任务可能校验的输出字段（daily_review / factor_proposal / factor_explain 等），仅用于测试调用链
            import re as _re
            from .protocol import protocol_version
            _m = _re.search(r'"(?:as_of|trade_date)"\s*:\s*"([^"]+)"', last_user)
            text = json.dumps(
                {
                    "mock": True,
                    "protocol_version": protocol_version(),
                    "as_of": _m.group(1) if _m else "",
                    "proposals": [],
                    "task": request.task,
                    "summary": "mock 摘要：未调用真实模型",
                    "key_points": ["mock 响应（未调用真实模型）"],
                    "risks": [],
                    "data_gaps": ["mock provider 不分析真实数据"],
                    "citations": [],
                    "compliance": "本内容仅基于给定数据的研究摘要，不构成投资建议",
                    "plain": "mock 解释：未调用真实模型",
                    "how_to_read": ["mock 读法（未调用真实模型）"],
                    "caveats": ["mock provider 不分析真实数据"],
                    "echo": last_user[:120],
                },
                ensure_ascii=False,
            )
        else:
            text = f"[mock] {last_user[:160]}"
        usage = AIUsage(
            prompt_tokens=max(1, sum(len(m.content) for m in request.messages) // 4),
            completion_tokens=max(1, len(text) // 4),
            total_tokens=max(1, (sum(len(m.content) for m in request.messages) + len(text)) // 4),
            cost_estimate=None,
        )
        return AIResponse(
            text=text,
            model=request.model or config.model,
            provider=self.name,
            usage=usage,
            latency_ms=int((time.time() - started) * 1000),
            request_id="mock-local",
            finish_reason="stop",
            task=request.task,
        )


register_provider(OpenAICompatibleProvider.name, OpenAICompatibleProvider)
register_provider(MockProvider.name, MockProvider)
