"""可插拔分析任务（扩展点之二）。

任务 = 提示词模板 + 输入校验 + 输出约定。后续接入 AI 分析功能时，只需：
1) 定义一个 `AITask`（build_user_prompt 把业务数据转成提示词文本，系统提示词写清边界）；
2) `register_task(task)` 注册（或直接在调用处 `run_task` 之前注册）；
3) 调用 `run_task("task_name", payload)` 或 CLI：`python -m quantlab ai-run --task task_name --input payload.json`。

内置任务（默认只注册、不自动运行；不接入 refresh / 页面 / 定时任务）：
- `daily_review`：盘后复盘摘要（JSON：summary / key_points / risks / data_gaps / compliance）
- `factor_explain`：因子或指标释义（JSON：plain / how_to_read / caveats）
- `freeform`：通用单轮问答（text）
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from .errors import AITaskError
from .models import AITask
from .protocol import disclaimer, load_protocol, system_prompt, task_spec

TASKS: dict[str, AITask] = {}
_TASK_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def _protocol_prompt(task_name: str, role: str) -> str:
    """任务系统提示词 = AI 协议基础提示词 + 任务角色说明（均来自 config/ai_protocol.json）。"""
    spec = task_spec(task_name) or {}
    head = f"当前任务：{spec.get('title') or task_name}。{role}"
    return f"{system_prompt()}\n{head}"


def _spec_lines(task_name: str) -> str:
    spec = task_spec(task_name) or {}
    return "\n".join(str(x) for x in (spec.get("output_spec") or []))


def register_task(task: AITask, *, overwrite: bool = False) -> AITask:
    if not isinstance(task, AITask):
        raise TypeError("register_task 需要 AITask 实例")
    if not _TASK_NAME_RE.match(task.name or ""):
        raise ValueError("任务名需以小写字母开头，仅含小写字母/数字/下划线，长度 2~41")
    if task.output not in ("json", "text"):
        raise ValueError("task.output 仅支持 json 或 text")
    if task.name in TASKS and not overwrite:
        raise ValueError(f"任务已存在：{task.name}（如需替换请传 overwrite=True）")
    TASKS[task.name] = task
    return task


def get_task(name: str) -> AITask:
    if name not in TASKS:
        raise AITaskError(f"未知的 AI 任务：{name!r}（可用：{', '.join(sorted(TASKS))}）")
    return TASKS[name]


def list_tasks() -> list[dict]:
    return [TASKS[k].meta() for k in sorted(TASKS)]


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（内容过长，已截断）"


def _payload_text(payload: Mapping[str, Any], limit: int = 6000) -> str:
    try:
        text = json.dumps(payload, ensure_ascii=False, default=str, indent=1)
    except Exception:  # noqa: BLE001
        text = str(payload)
    return _truncate(text, limit)


def _build_daily_review(payload: Mapping[str, Any]) -> str:
    return (
        "以下是 A 股某个交易日收盘后的结构化复盘数据（JSON，可能因长度被截断；news 为按日期整理的公开新闻/公告，引用格式 news:<id>）。\n"
        "请只依据这些数据写盘后复盘摘要，事实性结论必须给出 citations 引用。\n\n"
        f"```json\n{_payload_text(payload)}\n```\n\n"
        + _spec_lines("daily_review")
    )


def _build_factor_explain(payload: Mapping[str, Any]) -> str:
    return (
        "以下是一个量化因子/指标的定义与可选统计信息（JSON）。请用通俗中文解释它。\n\n"
        f"```json\n{_payload_text(payload)}\n```\n\n"
        "只返回一个 JSON 对象，字段：\n"
        "- plain：字符串，≤200 字，说明这个因子在度量什么、数值高低各代表什么；\n"
        "- how_to_read：字符串数组，2~5 条，读法与使用注意；\n"
        "- caveats：字符串数组，1~4 条，局限与可能的误用（如与其它因子重叠、样本偏差）；\n"
        "不要把它说成能稳定预测收益，不做收益承诺，不推荐个股。"
    )


def _build_factor_proposal(payload: Mapping[str, Any]) -> str:
    return (
        "以下是当前因子权重、因子验证/回测摘要、近期市场与新闻（JSON，可能因长度被截断）。\n"
        "请只依据这些数据提出受约束的因子调整提案；你只能提案（status=proposed），不得声称已生效。\n"
        "proposals 为空数组是允许的（没有把握时不要硬提）。\n\n"
        f"```json\n{_payload_text(payload)}\n```\n\n"
        + _spec_lines("factor_proposal")
    )


def _build_freeform(payload: Mapping[str, Any]) -> str:
    prompt = str(payload.get("prompt") or "").strip()
    context = payload.get("context")
    if context is None or context == "":
        return prompt
    if isinstance(context, str):
        ctx = _truncate(context, 4000)
    else:
        try:
            ctx = _truncate(json.dumps(context, ensure_ascii=False, default=str), 4000)
        except Exception:  # noqa: BLE001
            ctx = str(context)[:4000]
    return f"{prompt}\n\n补充上下文（可能已截断）：\n{ctx}"


register_task(
    AITask(
        name="daily_review",
        title="盘后复盘摘要",
        description="输入最近交易日复盘数据（trade_date、market、signals、news 等），返回按协议校验的结构化复盘摘要/要点/风险/缺口/引用。",
        system_prompt=_protocol_prompt("daily_review", "你是盘后复盘助手；只依据给定数据与新闻写摘要。"),
        build_user_prompt=_build_daily_review,
        output="json",
        required_fields=("trade_date", "market"),
        output_fields=("summary", "key_points", "risks", "data_gaps", "citations", "compliance"),
        temperature=0.2,
        max_tokens=900,
        json_mode=True,
    )
)

register_task(
    AITask(
        name="factor_explain",
        title="因子/指标释义",
        description="输入 factor（定义/公式等）与可选 stats，返回通俗解释、读法与局限。",
        system_prompt=_protocol_prompt("freeform", "你是量化因子与指标的解释助手；只解释定义与统计口径，不做收益承诺、不推荐个股。"),
        build_user_prompt=_build_factor_explain,
        output="json",
        required_fields=("factor",),
        output_fields=("plain", "how_to_read", "caveats"),
        temperature=0.2,
        max_tokens=700,
        json_mode=True,
    )
)

register_task(
    AITask(
        name="freeform",
        title="通用问答",
        description="输入 prompt 与可选 context，返回纯文本回答；用于临时分析/探索。",
        system_prompt=_protocol_prompt("freeform", "你是个人量化研究工作台的研究问答助手；只做研究性分析，不荐股、不给买卖指令。"),
        build_user_prompt=_build_freeform,
        output="text",
        required_fields=("prompt",),
        output_fields=(),
        temperature=0.3,
        max_tokens=800,
        json_mode=False,
    )
)

register_task(
    AITask(
        name="factor_proposal",
        title="因子调整提案（只提案，不生效）",
        description="输入 as_of/weights/factors/回测与新闻等，返回符合 AI 协议约束的因子权重/开关调整提案；永不自动生效。",
        system_prompt=_protocol_prompt("factor_proposal", "你只能提出因子调整提案（proposed），不得声称已生效，不得修改代码或公式。"),
        build_user_prompt=_build_factor_proposal,
        output="json",
        required_fields=("as_of", "weights"),
        output_fields=("protocol_version", "as_of", "summary", "proposals", "data_gaps", "compliance"),
        temperature=0.3,
        max_tokens=1200,
        json_mode=True,
    )
)
