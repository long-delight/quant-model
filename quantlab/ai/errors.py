"""AI 模块错误层次（统一从 AIError 捕获）。

约定：
- 错误消息面向用户，**绝不包含 API 密钥**；Provider 返回的原始错误体会先经过脱敏与截断。
- `retryable=True` 的错误由 AIClient 按配置次数做指数退避重试；其余错误直接抛出。
- `status` 为 HTTP 状态码（若适用）；`retry_after` 为 429/503 建议等待秒数（若提供）。
"""
from __future__ import annotations


class AIError(Exception):
    """AI 模块所有错误的基类。"""

    code = "ai_error"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
        detail: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = str(message)
        self.status = status
        self.retry_after = retry_after
        self.detail = detail
        if retryable is not None:
            self.retryable = bool(retryable)

    def __str__(self) -> str:  # 只返回脱敏后的消息
        return self.message

    def to_dict(self) -> dict:
        return {
            "error": self.code,
            "message": self.message,
            "status": self.status,
            "retryable": bool(self.retryable),
            "retry_after": self.retry_after,
        }


class AIConfigError(AIError):
    """配置/密钥缺失或非法（例如未设置密钥、base_url 非 https、数值越界）。"""

    code = "config_error"


class AIAuthError(AIError):
    """401/403：密钥无效、无权限或余额不足；不应重试。"""

    code = "auth_error"


class AIRateLimitError(AIError):
    """429：触发限流/配额；可重试（优先遵循 Retry-After）。"""

    code = "rate_limit"
    retryable = True


class AITimeoutError(AIError):
    """请求超时；可重试。"""

    code = "timeout"
    retryable = True


class AINetworkError(AIError):
    """连接失败/DNS/代理/TLS 等网络层错误；可重试。"""

    code = "network_error"
    retryable = True


class AIProviderError(AIError):
    """Provider 返回 5xx 或其他非预期的 HTTP 状态；5xx 默认可重试。"""

    code = "provider_error"


class AIRequestError(AIError):
    """请求本身被 Provider 拒绝（400/404/422，如模型名不存在、参数不合法）。"""

    code = "request_error"


class AIResponseError(AIError):
    """Provider 响应结构异常/为空，或 json_mode 下内容不是合法 JSON。"""

    code = "response_error"


class AITaskError(AIError):
    """任务不存在、输入缺少必填字段、输出不符合约定结构。"""

    code = "task_error"
