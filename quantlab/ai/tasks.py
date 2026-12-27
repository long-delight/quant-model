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

TASKS: dict[str, AITask] = {}
_TASK_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")

SAFETY_RULES = (
    "硬性规则：只使用用户提供的数据，不编造数字、事件或个股；数据不足时在对应字段明确写出；"
    "不荐股、不给买卖指令/目标价/仓位建议、不承诺收益；遇到投资决策问题只做研究性说明并提示风险；"
    "简体中文；不输出与任务无关的内容。"
)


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
        "以下是 A 股某个交易日收盘后的结构化复盘数据（JSON，可能因长度被截断）。\n"
        "请只依据这些数据写盘后复盘摘要。\n\n"
        f"```json\n{_payload_text(payload)}\n```\n\n"
        "只返回一个 JSON 对象（不要输出 JSON 之外的文字），字段：\n"
        "- summary：字符串，≤180 字，概括当日市场状态、情绪与主要线索；\n"
        "- key_points：字符串数组，3~6 条，每条 ≤60 字，必须是数据中能看到的客观事实；\n"
        "- risks：字符串数组，≤4 条，指出数据反映的风险或不确定性；\n"
        "- data_gaps：字符串数组，≤4 条，指出数据缺口或口径限制；\n"
        "- compliance：固定为「本内容仅基于给定数据的研究摘要，不构成投资建议」。\n"
        "不要给出个股买卖建议、目标价或收益预测。"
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
        description="输入最近交易日复盘数据（trade_date、market、signals 等），返回结构化复盘摘要/要点/风险/缺口。",
        system_prompt="你是个人 A 股量化研究工作台的盘后复盘助手。" + SAFETY_RULES,
        build_user_prompt=_build_daily_review,
        output="json",
        required_fields=("trade_date", "market"),
        output_fields=("summary", "key_points", "risks", "data_gaps", "compliance"),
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
        system_prompt="你是量化因子与指标的解释助手。" + SAFETY_RULES,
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
        system_prompt="你是个人量化研究工作台的通用问答助手。" + SAFETY_RULES,
        build_user_prompt=_build_freeform,
        output="text",
        required_fields=("prompt",),
        output_fields=(),
        temperature=0.3,
        max_tokens=800,
        json_mode=False,
    )
)
