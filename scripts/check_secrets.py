#!/usr/bin/env python3
"""密钥 / 敏感配置防误提交扫描。

用法：
  python scripts/check_secrets.py            # 扫描 git 已跟踪的全部文件（CI / 手动）
  python scripts/check_secrets.py --staged   # 只扫描暂存区（pre-commit 钩子调用）
  python scripts/check_secrets.py --quiet    # 通过时不输出

退出码：0 未发现问题；1 发现疑似密钥或敏感文件被跟踪/暂存；2 无法运行（如不在 git 仓库）。
说明：本脚本自身不含任何真实密钥；命中时只打印掩码片段（前 4 后 2），不打印完整值。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_CONTENT_SCAN = {"scripts/check_secrets.py"}
ALLOWED_EXAMPLES = {"ai.example.json", ".env.example", ".env.sample", ".env.template"}

SECRET_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("OpenAI/DeepSeek 风格密钥", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{20,}")),
    ("Anthropic 风格密钥", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("Google API Key", re.compile(r"AIza[0-9A-Za-z_\-]{30,}")),
    ("GitHub Token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("GitHub Fine-grained PAT", re.compile(r"github_pat_[A-Za-z0-9_]{30,}")),
    ("私钥块", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Bearer Token", re.compile(r"Bearer\s+[A-Za-z0-9._\-]{30,}")),
    (
        "疑似密钥赋值",
        re.compile(r"(?i)(api[_-]?key|secret|access[_-]?token|password)\s*[:=]\s*[\"'][A-Za-z0-9_\-]{24,}[\"']"),
    ),
    (
        "疑似环境变量密钥",
        re.compile(r"(?im)^\s*(?:export\s+)?[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD)\s*=\s*[A-Za-z0-9_\-]{24,}\s*$"),
    ),
]


def _mask(value: str) -> str:
    v = str(value)
    if len(v) <= 8:
        return "***"
    return f"{v[:4]}***{v[-2:]}"


def is_sensitive_path(rel: str) -> str | None:
    """命中敏感文件路径时返回原因；允许的示例文件返回 None。"""
    p = str(rel).replace("\\", "/")
    base = p.rsplit("/", 1)[-1]
    low = base.lower()
    if low in ALLOWED_EXAMPLES:
        return None
    if low == "ai.local.json" or (low.startswith("ai.local.") and low.endswith(".json")):
        return "本地 AI 配置文件（可能含密钥）"
    if low == ".env" or (low.startswith(".env.") and not low.endswith((".example", ".sample", ".template"))):
        return ".env 环境变量文件"
    if low.endswith((".key", ".pem", ".p12", ".pfx")):
        return "密钥/证书文件"
    if "/.secrets/" in "/" + p:
        return ".secrets 目录"
    return None


def scan_text(text: str, rel: str = "") -> list[dict]:
    hits: list[dict] = []
    for i, line in enumerate(text.splitlines(), 1):
        for label, rx in SECRET_PATTERNS:
            m = rx.search(line)
            if m:
                hits.append({"path": rel, "line": i, "label": label, "masked": _mask(m.group(0))})
    return hits


def _git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)


def _git_ok(args: list[str]) -> list[str]:
    r = _git(args)
    if r.returncode != 0:
        raise RuntimeError("git 命令失败：git " + " ".join(args))
    return [x for x in r.stdout.decode("utf-8", "replace").split("\0") if x]


def tracked_files() -> list[str]:
    return _git_ok(["ls-files", "-z"])


def staged_files() -> list[str]:
    return _git_ok(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"])


def _decode_content(raw: bytes) -> str | None:
    if b"\0" in raw[:4096]:
        return None  # 二进制文件跳过
    return raw.decode("utf-8", "replace")


def _scan_files(files: list[str], read_content) -> dict:
    sensitive: list[dict] = []
    hits: list[dict] = []
    scanned = 0
    for rel in files:
        why = is_sensitive_path(rel)
        if why:
            sensitive.append({"path": rel, "reason": why})
            continue
        if rel in SKIP_CONTENT_SCAN:
            continue
        try:
            raw = read_content(rel)
        except Exception:  # noqa: BLE001
            continue
        if raw is None:
            continue
        text = _decode_content(raw)
        if text is None:
            continue
        scanned += 1
        hits.extend(scan_text(text, rel))
    return {"files": scanned, "sensitive": sensitive, "hits": hits}


def scan_tracked() -> dict:
    """扫描 git 已跟踪文件（读工作区内容）。"""
    return _scan_files(tracked_files(), lambda rel: (ROOT / rel).read_bytes())


def scan_staged() -> dict:
    """扫描暂存区（git show :path）。"""
    def _read(rel: str) -> bytes | None:
        r = _git(["show", ":" + rel])
        if r.returncode != 0:
            return None
        return r.stdout

    return _scan_files(staged_files(), _read)


def _print_result(res: dict, *, staged: bool, quiet: bool) -> int:
    mode = "暂存区" if staged else "已跟踪文件"
    problems = len(res["sensitive"]) + len(res["hits"])
    if problems:
        print(f"[secret-scan] 发现 {problems} 个问题（{mode}，扫描 {res['files']} 个文件）：", file=sys.stderr)
        for s in res["sensitive"]:
            print(f"  - 敏感文件被{'暂存' if staged else '跟踪'}：{s['path']}（{s['reason']}）", file=sys.stderr)
        for h in res["hits"]:
            print(f"  - 疑似密钥：{h['path']}:{h['line']} [{h['label']}] {h['masked']}", file=sys.stderr)
        print(
            "[secret-scan] 处理建议：移除暂存/跟踪（git rm --cached <file>），把密钥改为环境变量或 config/ai.local.json，"
            "并**立即轮换（作废重发）已暴露的密钥**。",
            file=sys.stderr,
        )
        return 1
    if not quiet:
        print(f"[secret-scan] OK：{mode}扫描 {res['files']} 个文件，未发现疑似密钥或敏感配置文件。")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="密钥/敏感配置误提交扫描（quantlab）")
    ap.add_argument("--staged", action="store_true", help="只扫描暂存区（pre-commit 钩子用）")
    ap.add_argument("--quiet", action="store_true", help="通过时不输出")
    args = ap.parse_args(argv)
    try:
        res = scan_staged() if args.staged else scan_tracked()
    except RuntimeError as exc:
        print(f"[secret-scan] 无法执行：{exc}（需在 git 仓库内运行）", file=sys.stderr)
        return 2
    return _print_result(res, staged=args.staged, quiet=args.quiet)


if __name__ == "__main__":
    sys.exit(main())
