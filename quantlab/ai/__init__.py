"""AI 模型 API 接入模块（quantlab.ai，v1 接口契约）。

定位：**本地 CLI 的统一 AI 调用入口**（预留基础设施，尚未接入任何分析功能/页面/定时任务）。
- 职责：配置与密钥安全加载 → 请求/响应契约 → Provider 适配 → 重试与错误分层 → 任务模板注册与执行。
- 不负责：业务分析（由任务提示词定义）、不写数据库/静态站点、不改权重/信号/回测、不自动调参、不自动交易。
- 密钥：只从环境变量 `QUANTLAB_AI_API_KEY` 或本地未受控文件（`config/ai.local.json` / `~/.quantlab/ai.json`）读取；
  不在源码/仓库配置/示例文件中保存，不写入日志/异常/数据库/bundle。详见 docs/AI_MODULE.md。

典型用法::

    from quantlab.ai import run_task, AIClient, load_config

    cfg = load_config()                       # 未配置密钥时 available=False
    client = AIClient(cfg)
    resp = client.run_task("freeform", {"prompt": "解释一下什么是截面百分位"})
    print(resp.text)

    # 或一次性调用
    resp = run_task("factor_explain", {"factor": {"key": "position", "description": "60日位置"}})
"""
from __future__ import annotations

from .client import AIClient, parse_json_text, prepare_task, run_task, validate_task_output
from .config import (
    DEFAULT_BASE_URL,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MODEL,
    ENV_BASE_URL,
    ENV_CONFIG,
    ENV_KEY,
    ENV_MODEL,
    ENV_PROVIDER,
    EXAMPLE_CONFIG_PATH,
    USER_CONFIG_PATH,
    git_tracked,
    is_available,
    load_config,
    mask_secret,
    redact,
    status_summary,
)
from .errors import (
    AIAuthError,
    AIConfigError,
    AIError,
    AINetworkError,
    AIProviderError,
    AIRateLimitError,
    AIRequestError,
    AIResponseError,
    AITaskError,
    AITimeoutError,
)
from .models import AIConfig, AIMessage, AIRequest, AIResponse, AITask, AIUsage
from .providers import (
    AIProvider,
    MockProvider,
    OpenAICompatibleProvider,
    get_provider,
    list_providers,
    register_provider,
)
from .tasks import TASKS, get_task, list_tasks, register_task

__all__ = [
    # 配置与安全
    "AIConfig", "AIMessage", "AIRequest", "AIResponse", "AITask", "AIUsage",
    "load_config", "is_available", "mask_secret", "redact", "status_summary", "git_tracked",
    "DEFAULT_BASE_URL", "DEFAULT_MODEL", "DEFAULT_CONFIG_PATH", "USER_CONFIG_PATH", "EXAMPLE_CONFIG_PATH",
    "ENV_KEY", "ENV_CONFIG", "ENV_BASE_URL", "ENV_MODEL", "ENV_PROVIDER",
    # 错误
    "AIError", "AIConfigError", "AIAuthError", "AIRateLimitError", "AITimeoutError",
    "AINetworkError", "AIProviderError", "AIRequestError", "AIResponseError", "AITaskError",
    # Provider
    "AIProvider", "OpenAICompatibleProvider", "MockProvider",
    "register_provider", "get_provider", "list_providers",
    # 任务与客户端
    "AITask", "register_task", "get_task", "list_tasks", "TASKS",
    "prepare_task", "run_task", "AIClient", "parse_json_text", "validate_task_output",
]
