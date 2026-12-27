"""AI 配置与密钥加载（安全约束见 docs/AI_MODULE.md）。

密钥读取来源与优先级（仅这两处，**不写入源码/仓库配置/示例文件**）：
1. 运行时环境变量：`QUANTLAB_AI_API_KEY`（以及可选 BASE_URL/MODEL/PROVIDER/TIMEOUT/...）
2. 本地未受控文件：`config/ai.local.json`（默认，已在 .gitignore）或 `~/.quantlab/ai.json`；
   可用 `QUANTLAB_AI_CONFIG` 指定其他路径。

优先级：环境变量 > 本地文件 > 内置默认值。
本模块不落盘密钥、不把密钥写入数据库/bundle/日志；展示时只输出掩码。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Mapping

from ..config import CONFIG_DIR, ROOT
from .errors import AIConfigError
from .models import AIConfig, mask_secret

# ---- 环境变量名 ----
ENV_KEY = "QUANTLAB_AI_API_KEY"
ENV_CONFIG = "QUANTLAB_AI_CONFIG"
ENV_PROVIDER = "QUANTLAB_AI_PROVIDER"
ENV_BASE_URL = "QUANTLAB_AI_BASE_URL"
ENV_MODEL = "QUANTLAB_AI_MODEL"
ENV_TIMEOUT = "QUANTLAB_AI_TIMEOUT"
ENV_MAX_RETRIES = "QUANTLAB_AI_MAX_RETRIES"
ENV_TEMPERATURE = "QUANTLAB_AI_TEMPERATURE"
ENV_MAX_TOKENS = "QUANTLAB_AI_MAX_TOKENS"
ENV_PRICE_IN = "QUANTLAB_AI_PRICE_INPUT"
ENV_PRICE_OUT = "QUANTLAB_AI_PRICE_OUTPUT"

DEFAULT_PROVIDER = "openai_compatible"
DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "ai.local.json"
EXAMPLE_CONFIG_PATH = CONFIG_DIR / "ai.example.json"
USER_CONFIG_PATH = Path.home() / ".quantlab" / "ai.json"

PLACEHOLDER_KEYS = {
    "",
    "YOUR_API_KEY",
    "YOUR_KEY_HERE",
    "REPLACE_ME",
    "REPLACE_WITH_YOUR_KEY",
    "CHANGEME",
    "SK-XXX",
    "<YOUR-API-KEY>",
}


def _is_placeholder(value: str) -> bool:
    v = str(value or "").strip()
    if not v:
        return True
    up = v.upper()
    if up in PLACEHOLDER_KEYS:
        return True
    if up.startswith("<") and up.endswith(">"):
        return True
    if up.startswith("YOUR_") or up.startswith("REPLACE"):
        return True
    return False


def candidate_paths(environ: Mapping[str, str] | None = None) -> list[Path]:
    env = os.environ if environ is None else environ
    out: list[Path] = []
    explicit = (env.get(ENV_CONFIG) or "").strip()
    if explicit:
        out.append(Path(explicit).expanduser())
    out.append(DEFAULT_CONFIG_PATH)
    out.append(USER_CONFIG_PATH)
    return out


def _read_local_file(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        raise AIConfigError(f"AI 本地配置文件无法解析（{path.name}）：{type(exc).__name__}") from None
    if not isinstance(raw, dict):
        raise AIConfigError(f"AI 本地配置文件格式错误（{path.name}）：顶层必须是 JSON 对象")
    return raw


def _as_number(value, field: str, cast):
    try:
        return cast(value)
    except (TypeError, ValueError):
        raise AIConfigError(f"AI 配置字段 {field} 不是合法数字") from None


def _validate(cfg: AIConfig) -> AIConfig:
    if not cfg.provider:
        raise AIConfigError("AI 配置缺少 provider")
    if not cfg.model:
        raise AIConfigError("AI 配置缺少 model")
    url = (cfg.base_url or "").strip()
    if not url:
        raise AIConfigError("AI 配置缺少 base_url")
    local_http = url.startswith("http://127.0.0.1") or url.startswith("http://localhost") or url.startswith("http://[::1]")
    if not (url.startswith("https://") or local_http):
        raise AIConfigError("base_url 必须为 https://（仅本机 mock 可用 http://localhost / 127.0.0.1）")
    if not (1.0 <= cfg.timeout_sec <= 600.0):
        raise AIConfigError("timeout_sec 需在 1~600 秒之间")
    if not (0 <= cfg.max_retries <= 5):
        raise AIConfigError("max_retries 需在 0~5 之间")
    if not (0.0 <= cfg.temperature <= 2.0):
        raise AIConfigError("temperature 需在 0~2 之间")
    if not (1 <= cfg.max_tokens <= 8192):
        raise AIConfigError("max_tokens 需在 1~8192 之间")
    if not (500 <= cfg.max_context_chars <= 60000):
        raise AIConfigError("max_context_chars 需在 500~60000 之间")
    if cfg.price_per_million_input < 0 or cfg.price_per_million_output < 0:
        raise AIConfigError("单价不能为负数")
    return cfg


def load_config(path: Path | str | None = None, environ: Mapping[str, str] | None = None) -> AIConfig:
    """加载配置：环境变量 > 本地文件 > 默认值。无密钥时返回 `api_key=""`（available=False），不报错。"""
    env = os.environ if environ is None else environ
    data: dict = {}
    chosen: Path | None = None

    if path is not None:
        p = Path(path).expanduser()
        if not p.exists():
            raise AIConfigError(f"指定的 AI 配置文件不存在：{p.name}")
        data = _read_local_file(p)
        chosen = p
    else:
        explicit = (env.get(ENV_CONFIG) or "").strip()
        if explicit:
            p = Path(explicit).expanduser()
            if not p.exists():
                raise AIConfigError("环境变量 QUANTLAB_AI_CONFIG 指向的配置文件不存在")
            data = _read_local_file(p)
            chosen = p
        else:
            for p in (DEFAULT_CONFIG_PATH, USER_CONFIG_PATH):
                if p.exists():
                    data = _read_local_file(p)
                    chosen = p
                    break

    provider = str(data.get("provider") or DEFAULT_PROVIDER).strip()
    base_url = str(data.get("base_url") or DEFAULT_BASE_URL).strip()
    model = str(data.get("model") or DEFAULT_MODEL).strip()
    api_key = str(data.get("api_key") or "").strip()
    key_source = "file" if api_key and not _is_placeholder(api_key) else "none"
    if _is_placeholder(api_key):
        api_key = ""

    timeout_sec = _as_number(data.get("timeout_sec", 30.0), "timeout_sec", float)
    max_retries = _as_number(data.get("max_retries", 2), "max_retries", int)
    temperature = _as_number(data.get("temperature", 0.2), "temperature", float)
    max_tokens = _as_number(data.get("max_tokens", 1200), "max_tokens", int)
    max_context_chars = _as_number(data.get("max_context_chars", 8000), "max_context_chars", int)
    price_in = _as_number(data.get("price_per_million_input", 0.0), "price_per_million_input", float)
    price_out = _as_number(data.get("price_per_million_output", 0.0), "price_per_million_output", float)

    # ---- 环境变量覆盖 ----
    ek = (env.get(ENV_KEY) or "").strip()
    if ek and not _is_placeholder(ek):
        api_key = ek
        key_source = "env"
    if (env.get(ENV_PROVIDER) or "").strip():
        provider = env[ENV_PROVIDER].strip()
    if (env.get(ENV_BASE_URL) or "").strip():
        base_url = env[ENV_BASE_URL].strip()
    if (env.get(ENV_MODEL) or "").strip():
        model = env[ENV_MODEL].strip()
    if (env.get(ENV_TIMEOUT) or "").strip():
        timeout_sec = _as_number(env[ENV_TIMEOUT], ENV_TIMEOUT, float)
    if (env.get(ENV_MAX_RETRIES) or "").strip():
        max_retries = _as_number(env[ENV_MAX_RETRIES], ENV_MAX_RETRIES, int)
    if (env.get(ENV_TEMPERATURE) or "").strip():
        temperature = _as_number(env[ENV_TEMPERATURE], ENV_TEMPERATURE, float)
    if (env.get(ENV_MAX_TOKENS) or "").strip():
        max_tokens = _as_number(env[ENV_MAX_TOKENS], ENV_MAX_TOKENS, int)
    if (env.get(ENV_PRICE_IN) or "").strip():
        price_in = _as_number(env[ENV_PRICE_IN], ENV_PRICE_IN, float)
    if (env.get(ENV_PRICE_OUT) or "").strip():
        price_out = _as_number(env[ENV_PRICE_OUT], ENV_PRICE_OUT, float)

    cfg = AIConfig(
        provider=provider,
        base_url=base_url.rstrip("/"),
        model=model,
        api_key=api_key,
        timeout_sec=timeout_sec,
        max_retries=max_retries,
        temperature=temperature,
        max_tokens=max_tokens,
        max_context_chars=max_context_chars,
        price_per_million_input=price_in,
        price_per_million_output=price_out,
        config_path=str(chosen) if chosen is not None else "",
        key_source=key_source,
    )
    return _validate(cfg)


def is_available(cfg: AIConfig) -> bool:
    """是否可调用。mock provider 用于本地验证调用链，无需密钥；其余必须有密钥。"""
    if cfg.provider == "mock":
        return True
    return bool(cfg.api_key)


def redact(text: str, secret: str | None) -> str:
    """把文本中出现的密钥（含空白变体）替换为 ***；密钥过短不处理以避免误伤。"""
    s = str(text)
    if not secret or len(secret) < 6:
        return s
    return s.replace(secret, "***")


def git_tracked(path: Path | str) -> bool | None:
    """检查文件是否被 git 跟踪（受版本控制）；无法判断时返回 None。"""
    try:
        p = Path(path).expanduser().resolve()
        rel = p.relative_to(ROOT.resolve())
    except Exception:  # noqa: BLE001
        return None
    try:
        r = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "--error-unmatch", str(rel)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return r.returncode == 0
    except Exception:  # noqa: BLE001
        return None


def status_summary(cfg: AIConfig | None = None, environ: Mapping[str, str] | None = None) -> dict:
    """`ai-status` 的返回：只含掩码/来源/参数，绝不含完整密钥。"""
    cfg = cfg or load_config(environ=environ)
    cfg_path = Path(cfg.config_path) if cfg.config_path else None
    file_exists = bool(cfg_path and cfg_path.exists())
    tracked = git_tracked(cfg_path) if cfg_path is not None else False
    env = os.environ if environ is None else environ
    return {
        "available": is_available(cfg),
        "provider": cfg.provider,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "api_key": mask_secret(cfg.api_key),
        "api_key_source": cfg.key_source,
        "config_file": {"path": cfg.config_path or None, "exists": file_exists, "tracked_by_git": tracked},
        "example_file_exists": EXAMPLE_CONFIG_PATH.exists(),
        "timeout_sec": cfg.timeout_sec,
        "max_retries": cfg.max_retries,
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
        "price_per_million_input": cfg.price_per_million_input,
        "price_per_million_output": cfg.price_per_million_output,
        "env_present": {k: bool((env.get(k) or "").strip()) for k in (ENV_KEY, ENV_BASE_URL, ENV_MODEL, ENV_CONFIG)},
        "notes": [
            "密钥只在本进程读取，不写入数据库/静态站点/日志；本命令只展示掩码。",
            "若 config_file.tracked_by_git 为 true：立即执行 git rm --cached 该文件并轮换（作废重发）密钥。",
            "配置方法：设置环境变量 QUANTLAB_AI_API_KEY，或复制 config/ai.example.json 为 config/ai.local.json 后填写（ai.local.json 已被 .gitignore 忽略）。",
            "AI 模块只作为本地 CLI 统一调用入口，未接入 refresh/页面/定时任务；不会自动调用、不会自动调参。",
        ],
    }
