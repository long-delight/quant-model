"""AI 研究协议（ai-protocol v1）：单一事实来源为 config/ai_protocol.json。

本模块负责：
- 加载协议（供服务端任务系统提示词、校验、导出到网站使用）；
- 校验 AI 输出是否符合协议（daily_review / factor_proposal / freeform 的结构、引用、边界与提案约束）；
- 检测输出中的密钥泄露；
- 生成前端可读取的静态资产（web/data/ai_protocol.js / .json）。

协议约束同时在前端 `web/assets/ai-protocol.js` 实现一份（浏览器内无法调用 Python），
两边共享同一份 `config/ai_protocol.json` 与关键阈值，测试会核对两边一致。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL_PATH = ROOT / "config" / "ai_protocol.json"
_CACHE: dict[str, Any] | None = None

_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{20,}|sk-ant-[A-Za-z0-9_\-]{20,}"
    r"|github_pat_[A-Za-z0-9_]{30,}|gh[pousr]_[A-Za-z0-9]{30,})"
)
_NEWS_REF_RE = re.compile(r"^news:[a-z0-9_-]+$")
_FIELD_REF_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+|\[[0-9]+\])*$")
_REF_TOKEN_RE = re.compile(r"([a-z0-9_]+)|\[([0-9]+)\]")


def load_protocol(*, refresh: bool = False) -> dict:
    """读取协议 JSON（进程内缓存；refresh=True 强制重读）。"""
    global _CACHE
    if _CACHE is None or refresh:
        raw = json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("id") != "quantlab-ai-protocol":
            raise ValueError("AI 协议文件格式不正确：config/ai_protocol.json")
        _CACHE = raw
    return _CACHE


def protocol_version() -> str:
    return str(load_protocol().get("version") or "")


def disclaimer() -> str:
    return str(load_protocol()["content_boundaries"]["disclaimer"])


def system_prompt() -> str:
    """基础系统提示词（角色/数据/引用/边界/隐私/输出约定），替换版本占位符。"""
    p = load_protocol()
    head = "\n".join(p.get("system_prompt") or []).replace("{version}", protocol_version())
    return head


def task_spec(task_name: str) -> dict | None:
    return (load_protocol().get("tasks") or {}).get(task_name)


def repair_prompt(errors: list[str] | tuple[str, ...]) -> str:
    """校验失败后的修复提示（最多重试 max_repair_attempts 次）。"""
    lines = load_protocol()["error_handling"].get("repair_prompt") or []
    errs = "；".join(str(e) for e in (errors or [])[:8]) or "输出不符合协议"
    return "\n".join(str(x).replace("{errors}", errs) for x in lines)


def is_valid_ref_format(ref: Any) -> bool:
    if not isinstance(ref, str):
        return False
    r = ref.strip()
    return bool(_NEWS_REF_RE.match(r) or _FIELD_REF_RE.match(r))


def news_ids(payload: Mapping[str, Any] | None) -> set[str]:
    """收集 payload.news 内全部新闻/公告 id（兼容 by_date 分组与 items 平铺）。"""
    out: set[str] = set()
    if not isinstance(payload, Mapping):
        return out
    news = payload.get("news")
    if isinstance(news, list):
        for it in news:
            if isinstance(it, Mapping) and it.get("id"):
                out.add(str(it["id"]))
        return out
    if not isinstance(news, Mapping):
        return out
    for group in news.get("by_date") or []:
        if isinstance(group, Mapping):
            for it in group.get("items") or []:
                if isinstance(it, Mapping) and it.get("id"):
                    out.add(str(it["id"]))
    for it in news.get("items") or []:
        if isinstance(it, Mapping) and it.get("id"):
            out.add(str(it["id"]))
    return out


def resolve_ref(payload: Mapping[str, Any] | None, ref: str) -> tuple[bool, Any]:
    """判断引用是否真实存在于本次 payload；返回 (exists, value)。"""
    if not isinstance(ref, str) or not isinstance(payload, Mapping):
        return False, None
    r = ref.strip()
    if r.startswith("news:"):
        if not _NEWS_REF_RE.match(r):
            return False, None
        return (r[5:] in news_ids(payload)), None
    if not _FIELD_REF_RE.match(r):
        return False, None
    cur: Any = payload
    pos = 0
    for m in _REF_TOKEN_RE.finditer(r):
        if m.start() != pos and r[pos:m.start()] != ".":
            return False, None
        pos = m.end()
        key, idx = m.group(1), m.group(2)
        if key is not None:
            if not isinstance(cur, Mapping) or key not in cur:
                return False, None
            cur = cur[key]
        else:
            i = int(idx)
            if not isinstance(cur, list) or i >= len(cur):
                return False, None
            cur = cur[i]
    return (cur is not None), cur


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def _weight_map(payload: Mapping[str, Any] | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not isinstance(payload, Mapping):
        return out
    scores = payload.get("scores")
    rows = (scores or {}).get("weights") if isinstance(scores, Mapping) else None
    if isinstance(rows, list):
        for r in rows:
            if isinstance(r, Mapping) and r.get("key") is not None and _num(r.get("weight")) is not None:
                out[str(r["key"])] = float(r["weight"])
    if not out:
        factors = payload.get("factors")
        impl = (factors or {}).get("implemented") if isinstance(factors, Mapping) else None
        if isinstance(impl, list):
            for r in impl:
                if isinstance(r, Mapping) and r.get("key") is not None and _num(r.get("weight")) is not None:
                    out[str(r["key"])] = float(r["weight"])
    return out


def _threshold_map(payload: Mapping[str, Any] | None) -> dict[str, dict]:
    if not isinstance(payload, Mapping):
        return {}
    th = payload.get("thresholds")
    if isinstance(th, Mapping):
        return {str(k): v for k, v in th.items() if isinstance(v, Mapping)}
    if isinstance(th, list):
        return {str(x["key"]): x for x in th if isinstance(x, Mapping) and x.get("key") is not None}
    return {}


def _check_string_list(obj: Mapping[str, Any], key: str, max_items: int, errors: list[str]) -> None:
    val = obj.get(key)
    if not isinstance(val, list):
        errors.append(f"{key} 必须是字符串数组")
        return
    if len(val) > max_items:
        errors.append(f"{key} 最多 {max_items} 条（当前 {len(val)}）")
    for i, x in enumerate(val):
        if not isinstance(x, str) or not x.strip():
            errors.append(f"{key}[{i}] 必须是非空字符串")


def _check_citations(citations: Any, payload: Mapping[str, Any] | None, protocol: dict, errors: list[str]) -> None:
    rules = protocol["citation_rules"]
    max_c = int(rules.get("max_citations") or 12)
    max_refs = int(rules.get("max_refs_per_claim") or 3)
    if not isinstance(citations, list):
        errors.append("citations 必须是数组")
        return
    if len(citations) > max_c:
        errors.append(f"citations 最多 {max_c} 条（当前 {len(citations)}）")
    for i, c in enumerate(citations):
        if not isinstance(c, Mapping):
            errors.append(f"citations[{i}] 必须是对象")
            continue
        claim = c.get("claim")
        if not isinstance(claim, str) or not claim.strip():
            errors.append(f"citations[{i}].claim 必须是非空字符串")
        refs = c.get("refs")
        if not isinstance(refs, list) or not refs:
            errors.append(f"citations[{i}].refs 必须是非空数组")
            continue
        if len(refs) > max_refs:
            errors.append(f"citations[{i}].refs 最多 {max_refs} 个")
        for r in refs:
            if not is_valid_ref_format(r):
                errors.append(f"citations[{i}].refs 含非法引用格式：{str(r)[:40]}")
            elif payload is not None and not resolve_ref(payload, r)[0]:
                errors.append(f"citations[{i}].refs 引用了本次 payload 中不存在的内容：{str(r)[:60]}")


def validate_daily_review(parsed: Any, payload: Mapping[str, Any] | None = None, protocol: dict | None = None) -> list[str]:
    p = protocol or load_protocol()
    errors: list[str] = []
    if not isinstance(parsed, Mapping):
        return ["输出必须是 JSON 对象"]
    spec = p["tasks"]["daily_review"]
    limits = spec.get("max_items") or {}
    disc = p["content_boundaries"]["disclaimer"]

    summary = parsed.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary 必须是非空字符串")
    elif len(summary) > int(limits.get("summary") or 180):
        errors.append(f"summary 超过 {limits.get('summary')} 字")

    kp = parsed.get("key_points")
    if not isinstance(kp, list):
        errors.append("key_points 必须是字符串数组")
    else:
        if len(kp) > int(limits.get("key_points") or 6):
            errors.append(f"key_points 最多 {limits.get('key_points')} 条")
        kp_max = int(limits.get("key_point_chars") or 80)
        for i, x in enumerate(kp):
            if not isinstance(x, str) or not x.strip():
                errors.append(f"key_points[{i}] 必须是非空字符串")
            elif len(x) > kp_max:
                errors.append(f"key_points[{i}] 超过 {kp_max} 字")

    _check_string_list(parsed, "risks", int(limits.get("risks") or 4), errors)
    _check_string_list(parsed, "data_gaps", int(limits.get("data_gaps") or 4), errors)

    if "citations" not in parsed:
        errors.append("缺少 citations 字段（事实性结论需给出数据/新闻引用）")
    else:
        _check_citations(parsed.get("citations"), payload, p, errors)
        if isinstance(parsed.get("citations"), list) and len(parsed["citations"]) == 0:
            gaps = parsed.get("data_gaps")
            if not (isinstance(gaps, list) and len(gaps) > 0):
                errors.append("citations 为空时必须在 data_gaps 说明原因")

    comp = parsed.get("compliance")
    if comp != disc:
        errors.append(f"compliance 必须为固定文本「{disc}」")
    return errors


def validate_market_brief(parsed: Any, payload: Mapping[str, Any] | None = None, protocol: dict | None = None) -> list[str]:
    """自动市场分析（market_brief）：与前端 ai-protocol.js 的 validateMarketBrief 保持一致。"""
    p = protocol or load_protocol()
    errors: list[str] = []
    if not isinstance(parsed, Mapping):
        return ["输出必须是 JSON 对象"]
    spec = p["tasks"]["market_brief"]
    limits = spec.get("max_items") or {}
    disc = p["content_boundaries"]["disclaimer"]

    summary = parsed.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary 必须是非空字符串")
    elif len(summary) > int(limits.get("summary") or 180):
        errors.append(f"summary 超过 {limits.get('summary') or 180} 字")

    kp = parsed.get("key_points")
    if not isinstance(kp, list):
        errors.append("key_points 必须是字符串数组")
    else:
        if len(kp) > int(limits.get("key_points") or 6):
            errors.append(f"key_points 最多 {limits.get('key_points') or 6} 条")
        kp_max = int(limits.get("key_point_chars") or 90)
        for i, x in enumerate(kp):
            if not isinstance(x, str) or not x.strip():
                errors.append(f"key_points[{i}] 必须是非空字符串")
            elif len(x) > kp_max:
                errors.append(f"key_points[{i}] 超过 {kp_max} 字")

    sug = parsed.get("suggestions")
    if not isinstance(sug, list):
        errors.append("suggestions 必须是字符串数组")
    else:
        if len(sug) > int(limits.get("suggestions") or 5):
            errors.append(f"suggestions 最多 {limits.get('suggestions') or 5} 条")
        sg_max = int(limits.get("suggestion_chars") or 90)
        for i, x in enumerate(sug):
            if not isinstance(x, str) or not x.strip():
                errors.append(f"suggestions[{i}] 必须是非空字符串")
            elif len(x) > sg_max:
                errors.append(f"suggestions[{i}] 超过 {sg_max} 字")
        if len(sug) == 0:
            errors.append("suggestions 至少 1 条（若无建议请在 risks 说明，不能留空）")

    _check_string_list(parsed, "risks", int(limits.get("risks") or 4), errors)
    _check_string_list(parsed, "data_gaps", int(limits.get("data_gaps") or 4), errors)

    if "citations" not in parsed:
        errors.append("缺少 citations 字段（事实性结论需给出数据/新闻引用）")
    else:
        _check_citations(parsed.get("citations"), payload, p, errors)
        if isinstance(parsed.get("citations"), list) and len(parsed["citations"]) == 0:
            gaps = parsed.get("data_gaps")
            if not (isinstance(gaps, list) and len(gaps) > 0):
                errors.append("citations 为空时必须在 data_gaps 说明原因")

    comp = parsed.get("compliance")
    if comp != disc:
        errors.append(f"compliance 必须为固定文本「{disc}」")
    return errors


def validate_factor_proposal(parsed: Any, payload: Mapping[str, Any] | None = None, protocol: dict | None = None) -> list[str]:
    p = protocol or load_protocol()
    errors: list[str] = []
    if not isinstance(parsed, Mapping):
        return ["输出必须是 JSON 对象"]
    rules = p["adjustment_rules"]
    limits = rules["limits"]
    spec = p["tasks"]["factor_proposal"]
    cons = spec.get("constraints") or {}
    disc = p["content_boundaries"]["disclaimer"]

    need = cons.get("required_output_fields") or ["protocol_version", "as_of", "summary", "proposals", "data_gaps", "compliance"]
    for k in need:
        if k not in parsed:
            errors.append(f"缺少字段 {k}")
    if parsed.get("protocol_version") not in (None, "") and str(parsed.get("protocol_version")) != str(p["version"]):
        errors.append(f"protocol_version 应为 {p['version']}")
    as_of = parsed.get("as_of")
    if not isinstance(as_of, str) or not as_of.strip():
        errors.append("as_of 必须是非空日期字符串")
    elif isinstance(payload, Mapping):
        want = payload.get("as_of") or payload.get("trade_date")
        if want and str(as_of) != str(want):
            errors.append(f"as_of 应与输入数据日一致（{want}）")
    summary = parsed.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary 必须是非空字符串")
    elif len(summary) > 220:
        errors.append("summary 超过 220 字")
    _check_string_list(parsed, "data_gaps", 4, errors)
    if parsed.get("compliance") != disc:
        errors.append(f"compliance 必须为固定文本「{disc}」")

    props = parsed.get("proposals")
    if not isinstance(props, list):
        errors.append("proposals 必须是数组")
        return errors
    max_p = int(spec.get("max_proposals") or limits.get("max_proposals") or 5)
    if len(props) > max_p:
        errors.append(f"proposals 最多 {max_p} 条（当前 {len(props)}）")
    wmin, wmax, step = float(limits["weight_min"]), float(limits["weight_max"]), float(limits["weight_step_max"])
    allowed_types = set(cons.get("types") or [])
    req_fields = list(cons.get("required_proposal_fields") or [])
    wmap = _weight_map(payload)
    tmap = _threshold_map(payload)
    seen: set[str] = set()
    for i, pr in enumerate(props):
        prefix = f"proposals[{i}]"
        if not isinstance(pr, Mapping):
            errors.append(f"{prefix} 必须是对象")
            continue
        for k in req_fields:
            if k not in pr:
                errors.append(f"{prefix} 缺少字段 {k}")
        ptype = str(pr.get("type") or "")
        factor = str(pr.get("factor") or "")
        if ptype not in allowed_types:
            errors.append(f"{prefix}.type 非法：{ptype or '(空)'}（仅允许 {', '.join(sorted(allowed_types))}）")
        if not factor:
            errors.append(f"{prefix}.factor 不能为空")
        elif factor in seen:
            errors.append(f"{prefix}.factor 重复提案：{factor}")
        seen.add(factor)
        cur, prop = _num(pr.get("current")), _num(pr.get("proposed"))
        if cur is None or prop is None:
            errors.append(f"{prefix}.current / proposed 必须是数字")
        if len(str(pr.get("rationale") or "").strip()) < int(limits.get("min_rationale_chars") or 12):
            errors.append(f"{prefix}.rationale 至少 {limits.get('min_rationale_chars')} 字")
        if not str(pr.get("expected_effect") or "").strip():
            errors.append(f"{prefix}.expected_effect 不能为空")
        risks = pr.get("risks")
        if not isinstance(risks, list) or not risks or not all(isinstance(x, str) and x.strip() for x in risks):
            errors.append(f"{prefix}.risks 至少 1 条非空风险说明")
        refs = pr.get("evidence_refs")
        if not isinstance(refs, list) or len(refs) < int(limits.get("min_evidence_refs") or 1):
            errors.append(f"{prefix}.evidence_refs 至少 1 个引用")
        else:
            if len(refs) > 4:
                errors.append(f"{prefix}.evidence_refs 最多 4 个")
            for r in refs:
                if not is_valid_ref_format(r):
                    errors.append(f"{prefix}.evidence_refs 含非法引用格式：{str(r)[:40]}")
                elif payload is not None and not resolve_ref(payload, r)[0]:
                    errors.append(f"{prefix}.evidence_refs 引用了本次 payload 中不存在的内容：{str(r)[:60]}")
        flags = limits.get("required_flags") or {}
        if pr.get("backtest_required") is not True:
            errors.append(f"{prefix}.backtest_required 必须为 true")
        if pr.get("auto_apply") is not False:
            errors.append(f"{prefix}.auto_apply 必须为 false（提案不得自动生效）")
        if str(pr.get("status") or "") != str(flags.get("status") or "proposed"):
            errors.append(f"{prefix}.status 必须为 proposed")

        if ptype in ("factor_weight", "factor_enable", "factor_disable"):
            if payload is not None and wmap and factor and factor not in wmap:
                errors.append(f"{prefix}.factor 不在可调因子清单（payload.scores.weights / factors.implemented）中：{factor}")
            if payload is not None and wmap and factor in wmap and cur is not None:
                if abs(cur - wmap[factor]) > 1e-6:
                    errors.append(f"{prefix}.current 与当前权重不一致（当前 {wmap[factor]}）")
            if cur is not None and prop is not None:
                if not (wmin - 1e-9 <= prop <= wmax + 1e-9):
                    errors.append(f"{prefix}.proposed 超出权重范围 {wmin}~{wmax}")
                if abs(prop - cur) > step + 1e-9:
                    errors.append(f"{prefix} 单次变化幅度超过 {step}（{cur}→{prop}）；请分步或缩小幅度")
            if ptype == "factor_enable" and cur is not None and cur > 0:
                errors.append(f"{prefix} factor_enable 要求 current=0（当前 {cur}）")
            if ptype == "factor_disable" and prop is not None and abs(prop) > 1e-9:
                errors.append(f"{prefix} factor_disable 的 proposed 应为 0")
        elif ptype == "threshold":
            info = tmap.get(factor)
            if payload is not None and not info:
                errors.append(f"{prefix} 阈值未在 payload.thresholds 白名单中：{factor}")
            elif info:
                tmin, tmax, tstep = _num(info.get("min")), _num(info.get("max")), _num(info.get("step_max"))
                if info.get("current") is not None and cur is not None and abs(cur - float(info["current"])) > 1e-6:
                    errors.append(f"{prefix}.current 与白名单当前值不一致（当前 {info['current']}）")
                if prop is not None:
                    if tmin is not None and prop < tmin:
                        errors.append(f"{prefix}.proposed 低于阈值下限 {tmin}")
                    if tmax is not None and prop > tmax:
                        errors.append(f"{prefix}.proposed 高于阈值上限 {tmax}")
                    if cur is not None and tstep is not None and abs(prop - cur) > tstep + 1e-9:
                        errors.append(f"{prefix} 单次阈值变化超过 {tstep}")
    return errors


def soft_warnings(parsed: Any, protocol: dict | None = None) -> list[str]:
    """内容边界软提示：出现需复核表述（不直接拒绝，页面展示复核标记）。"""
    p = protocol or load_protocol()
    try:
        text = json.dumps(parsed, ensure_ascii=False)
    except Exception:  # noqa: BLE001
        text = str(parsed)
    hits = [w for w in (p.get("validation", {}).get("soft_risk_phrases") or []) if w in text]
    return [f"出现需复核表述：{w}" for w in hits]


def contains_secret(text: str, secret: str | None = None) -> bool:
    t = str(text or "")
    if secret and len(str(secret)) >= 8 and str(secret) in t:
        return True
    return bool(_SECRET_RE.search(t))


def validate_output(
    task_name: str,
    parsed: Any,
    payload: Mapping[str, Any] | None = None,
    *,
    secret: str | None = None,
    text: str | None = None,
) -> dict:
    """按协议校验任务输出；返回 {ok, errors, warnings, code}。"""
    p = load_protocol()
    warnings: list[str] = []
    errors: list[str] = []
    if text is not None and contains_secret(text, secret):
        return {"ok": False, "errors": ["输出包含疑似 API 密钥片段，已拒绝展示"], "warnings": [], "code": "key_leak"}
    if task_name == "daily_review":
        errors = validate_daily_review(parsed, payload, p)
    elif task_name == "market_brief":
        errors = validate_market_brief(parsed, payload, p)
    elif task_name == "factor_proposal":
        errors = validate_factor_proposal(parsed, payload, p)
    elif task_name == "freeform":
        raw = text if text is not None else (parsed if isinstance(parsed, str) else "")
        max_chars = int(p["tasks"]["freeform"].get("max_chars") or 1200)
        if not isinstance(raw, str) or not raw.strip():
            errors = ["输出必须是非空文本"]
        elif len(raw) > max_chars:
            errors = [f"输出超过 {max_chars} 字"]
        if isinstance(parsed, str) and contains_secret(parsed, secret):
            return {"ok": False, "errors": ["输出包含疑似 API 密钥片段，已拒绝展示"], "warnings": [], "code": "key_leak"}
    else:
        return {"ok": True, "errors": [], "warnings": [], "code": "ok"}
    if text is not None and contains_secret(text, secret):
        return {"ok": False, "errors": ["输出包含疑似 API 密钥片段，已拒绝展示"], "warnings": [], "code": "key_leak"}
    warnings = soft_warnings(parsed, p)
    return {"ok": not errors, "errors": errors, "warnings": warnings, "code": "ok" if not errors else "protocol"}


def protocol_for_web() -> dict:
    """供前端读取的协议（附加少量计算字段，便于页面展示与校验）。"""
    p = json.loads(json.dumps(load_protocol(), ensure_ascii=False))
    p["_meta"] = {
        "source": "config/ai_protocol.json",
        "version": protocol_version(),
        "disclaimer": disclaimer(),
        "citation_ref_formats": p["citation_rules"]["ref_formats"],
    }
    return p


def write_protocol_assets(web_data_dir: Path) -> dict:
    """写出 web/data/ai_protocol.json 与 web/data/ai_protocol.js（window.QUANT_AI_PROTOCOL）。"""
    web_data_dir.mkdir(parents=True, exist_ok=True)
    p = protocol_for_web()
    json_text = json.dumps(p, ensure_ascii=False, indent=2)
    (web_data_dir / "ai_protocol.json").write_text(json_text, encoding="utf-8")
    js_text = (
        "/* 由 config/ai_protocol.json 生成（python -m quantlab build-web），请勿手改 */\n"
        "window.QUANT_AI_PROTOCOL = "
        + json.dumps(p, ensure_ascii=False, separators=(",", ":"))
        + ";\n"
    )
    (web_data_dir / "ai_protocol.js").write_text(js_text, encoding="utf-8")
    return {
        "protocol_js": str(web_data_dir / "ai_protocol.js"),
        "protocol_json": str(web_data_dir / "ai_protocol.json"),
        "protocol_version": p["version"],
        "protocol_bytes": len(js_text.encode("utf-8")),
    }
