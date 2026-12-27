"""AI 模块的数据契约（输入/输出/配置/任务）。

- `AIConfig`：连接与安全配置。`api_key` 使用 `repr=False`，不会被 print/repr 带出。
- `AIRequest` / `AIResponse`：统一请求/响应格式（与具体 Provider 无关）。
- `AITask`：把「分析任务」封装为可复用的提示词模板 + 输入校验 + 输出约定，供后续分析功能注册。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

VALID_ROLES = ("system", "user", "assistant")


@dataclass(frozen=True)
class AIMessage:
    """一条对话消息。role ∈ system | user | assistant。"""

    role: str
    content: str

    def __post_init__(self) -> None:
        if self.role not in VALID_ROLES:
            raise ValueError(f"非法 role: {self.role!r}（仅支持 {VALID_ROLES}）")
        if not isinstance(self.content, str):
            raise ValueError("content 必须是字符串")

    def to_dict(self) -> dict:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class AIConfig:
    """AI 接入配置。密钥只从环境变量或本地未受控文件加载（见 quantlab.ai.config）。"""

    provider: str = "openai_compatible"
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = field(default="", repr=False)
    timeout_sec: float = 30.0
    max_retries: int = 2
    temperature: float = 0.2
    max_tokens: int = 1200
    max_context_chars: int = 8000
    price_per_million_input: float = 0.0
    price_per_million_output: float = 0.0
    config_path: str = ""
    key_source: str = "none"  # env | file | none（不含密钥本身）

    def masked_key(self) -> str:
        return mask_secret(self.api_key)


def mask_secret(secret: str | None) -> str:
    """密钥掩码：只显示前 3 位与后 4 位；过短一律全掩码。"""
    if not secret:
        return "(未设置)"
    s = str(secret)
    if len(s) <= 8:
        return "***"
    return f"{s[:3]}***{s[-4:]}"


@dataclass(frozen=True)
class AIRequest:
    """统一请求。`metadata` 仅用于调用方审计，不发送给模型。"""

    messages: tuple[AIMessage, ...]
    model: str | None = None
    temperature: float = 0.2
    max_tokens: int = 1200
    json_mode: bool = False
    task: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.messages:
            raise ValueError("messages 不能为空")
        if not all(isinstance(m, AIMessage) for m in self.messages):
            raise TypeError("messages 必须是 AIMessage 序列")


@dataclass(frozen=True)
class AIUsage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost_estimate: float | None = None  # 估算费用（元）；未配置单价时为 None


@dataclass(frozen=True)
class AIResponse:
    """统一响应。`text` 为模型原始文本；`parsed` 为 json_mode / 任务解析后的结构（失败为 None）。"""

    text: str
    parsed: Any = None
    model: str = ""
    provider: str = ""
    usage: AIUsage = field(default_factory=AIUsage)
    latency_ms: int = 0
    request_id: str | None = None
    finish_reason: str | None = None
    task: str | None = None
    attempts: int = 1

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "parsed": self.parsed,
            "model": self.model,
            "provider": self.provider,
            "usage": {
                "prompt_tokens": self.usage.prompt_tokens,
                "completion_tokens": self.usage.completion_tokens,
                "total_tokens": self.usage.total_tokens,
                "cost_estimate": self.usage.cost_estimate,
            },
            "latency_ms": self.latency_ms,
            "request_id": self.request_id,
            "finish_reason": self.finish_reason,
            "task": self.task,
            "attempts": self.attempts,
        }


@dataclass(frozen=True)
class AITask:
    """可插拔的分析任务定义。

    - `build_user_prompt(payload)` 把业务数据转为 user 提示词（由调用方负责脱敏/截断敏感内容）。
    - `required_fields` 为 payload 必填键（缺失抛 AITaskError）。
    - `output` ∈ json | text；json 时要求 Provider 返回可解析的 JSON 对象。
    """

    name: str
    title: str
    description: str
    system_prompt: str
    build_user_prompt: Callable[[Mapping[str, Any]], str]
    output: str = "json"
    required_fields: tuple[str, ...] = ()
    output_fields: tuple[str, ...] = ()
    temperature: float | None = None
    max_tokens: int | None = None
    json_mode: bool = True
    version: str = "v1"

    def meta(self) -> dict:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "output": self.output,
            "required_fields": list(self.required_fields),
            "output_fields": list(self.output_fields),
            "json_mode": self.json_mode,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "version": self.version,
        }
