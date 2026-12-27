"""AI 密钥防误提交与安全配置测试（.gitignore / 示例占位 / 扫描器 / 钩子与 CI）。"""
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import check_secrets as cs  # noqa: E402


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)


class AISecurityTests(unittest.TestCase):
    def test_gitignore_rules_present(self):
        text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for pat in ("config/ai.local.json", "config/ai.local.*.json", ".env", ".env.*", "*.key", "*.pem", ".secrets/"):
            self.assertIn(pat, text, f".gitignore 缺少规则：{pat}")

    def test_gitignore_effectively_ignores_local_secrets(self):
        for path in ("config/ai.local.json", "config/ai.local.backup.json", ".env", ".env.production", "server.key", "cert.pem", ".secrets/token.txt"):
            r = _run(["git", "check-ignore", "-q", path])
            self.assertEqual(r.returncode, 0, f"应被 .gitignore 忽略：{path}")
        # 示例文件不应被忽略（允许提交）
        r = _run(["git", "check-ignore", "-q", "config/ai.example.json"])
        self.assertNotEqual(r.returncode, 0, "config/ai.example.json 不应被忽略（它是占位示例）")

    def test_example_config_is_placeholder_only(self):
        p = ROOT / "config" / "ai.example.json"
        self.assertTrue(p.exists())
        text = p.read_text(encoding="utf-8")
        data = json.loads(text)
        self.assertEqual(data.get("api_key"), "")
        self.assertTrue(str(data.get("base_url", "")).startswith("https://"))
        self.assertEqual(cs.scan_text(text, "config/ai.example.json"), [])
        self.assertIsNone(cs.is_sensitive_path("config/ai.example.json"))

    def test_local_config_not_tracked(self):
        r = _run(["git", "ls-files", "--error-unmatch", "config/ai.local.json"])
        self.assertNotEqual(r.returncode, 0, "config/ai.local.json 被 git 跟踪：请 git rm --cached 并立即轮换密钥")
        r2 = _run(["git", "ls-files", "--error-unmatch", ".env"])
        self.assertNotEqual(r2.returncode, 0, ".env 被 git 跟踪：请 git rm --cached 并立即轮换密钥")

    def test_sensitive_path_detection(self):
        for p in ("config/ai.local.json", "config/ai.local.backup.json", "ai.local.json", ".env", ".env.production", "server.key", "cert.pem", ".secrets/token.txt", "C:\\x\\.env"):
            self.assertIsNotNone(cs.is_sensitive_path(p), p)
        for p in ("config/ai.example.json", ".env.example", "docs/AI_MODULE.md", "quantlab/ai/config.py", "README.md"):
            self.assertIsNone(cs.is_sensitive_path(p), p)

    def test_secret_pattern_detection_and_masking(self):
        sample = "sk" + "-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
        hits = cs.scan_text("api_key = '" + sample + "'\n普通文本一行", "x.py")
        self.assertTrue(hits)
        self.assertTrue(any(h["path"] == "x.py" and h["line"] == 1 for h in hits))
        dumped = json.dumps(hits, ensure_ascii=False)
        self.assertNotIn(sample, dumped, "扫描结果不得输出完整密钥")
        self.assertIn("***", dumped)
        # 私钥块
        hits2 = cs.scan_text("-----BEGIN " + "RSA PRIVATE KEY-----", "k.txt")
        self.assertTrue(any(h["label"] == "私钥块" for h in hits2))
        # 正常文本不误报
        self.assertEqual(cs.scan_text("这是一段普通中文文本，没有密钥。\nQUANTLAB_AI_API_KEY=<你的密钥>"), [])

    def test_tracked_repository_has_no_secrets(self):
        res = cs.scan_tracked()
        self.assertEqual(res["sensitive"], [])
        self.assertEqual(res["hits"], [])

    def test_check_secrets_cli_ok(self):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_secrets.py")], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("OK", r.stdout)

    def test_hook_workflow_and_docs_exist(self):
        hook = ROOT / ".githooks" / "pre-commit"
        self.assertTrue(hook.exists())
        self.assertIn("check_secrets.py", hook.read_text(encoding="utf-8"))
        wf = ROOT / ".github" / "workflows" / "secret-scan.yml"
        self.assertTrue(wf.exists())
        wtext = wf.read_text(encoding="utf-8")
        self.assertIn("check_secrets.py", wtext)
        self.assertNotIn("${{ secrets", wtext, "CI 扫描工作流不应引用任何密钥")
        doc = (ROOT / "docs" / "AI_MODULE.md").read_text(encoding="utf-8")
        for kw in ("QUANTLAB_AI_API_KEY", "config/ai.local.json", ".gitignore", "AIRequest", "AIResponse", "AIRateLimitError", "register_task", "register_provider", "core.hooksPath"):
            self.assertIn(kw, doc, f"文档缺少：{kw}")
        for kw in ("config/ai.local.json", "QUANTLAB_AI_API_KEY", "docs/AI_MODULE.md"):
            self.assertIn(kw, (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
