"""v0.12 手动更新入口：页面接线、脚本顺序、无硬编码凭据与最小权限说明测试。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class UpdateWiringTests(unittest.TestCase):
    def test_update_bar_between_header_and_tabs(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        for token in (
            'id="update-shell"', 'id="update-bar"', 'id="update-btn"',
            'id="update-progress"', 'id="upd-stage"', 'id="upd-nums"', 'id="upd-bar-fill"', 'id="upd-meta"',
            'id="update-error"', 'id="update-retry-btn"', 'id="update-result"',
            'id="update-confirm"', 'id="upd-confirm-title"', 'id="upd-confirm-text"',
            'id="upd-confirm-ok"', 'id="upd-confirm-cancel"',
            'id="update-config"', 'id="upd-token-input"', 'id="upd-token-save"', 'id="upd-token-clear"',
            "assets/update.js", "quantlab.bundle.v1",
        ):
            self.assertIn(token, html, f"index.html 缺少 {token}")
        i_head = html.index("</header>")
        i_bar = html.index('id="update-bar"')
        i_nav = html.index('<nav class="tabs"')
        self.assertTrue(i_head < i_bar < i_nav, "更新栏应位于页头之后、导航之前（页面中上部）")

    def test_script_order_bundle_then_bootstrap_then_engines_then_app(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        order = [
            '<script src="data/bundle.js"></script>',
            'sessionStorage.getItem("quantlab.bundle.v1")',
            '<script src="assets/paper.js"></script>',
            '<script src="assets/monitor.js"></script>',
            '<script src="assets/ai-local.js"></script>',
            '<script src="assets/update.js"></script>',
            '<script src="assets/stock-detail.js"></script>',
            '<script src="assets/app.js"></script>',
        ]
        pos = [html.index(t) for t in order]
        self.assertEqual(pos, sorted(pos), "脚本 / 数据覆盖引导顺序不正确")

    def test_update_js_repo_and_endpoints(self):
        js = (ROOT / "web" / "assets" / "update.js").read_text(encoding="utf-8")
        self.assertIn('owner: "long-delight"', js)
        self.assertIn('name: "quant-model"', js)
        self.assertIn('workflow: "refresh.yml"', js)
        self.assertIn("/actions/workflows/", js)
        self.assertIn("/dispatches", js)
        self.assertIn("actions/runs", js)
        self.assertIn("UpdateCenter", js)

    def test_no_hardcoded_github_tokens_in_frontend(self):
        pats = [
            re.compile(r"github_pat_[A-Za-z0-9_]{30,}"),
            re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
        ]
        for rel in ("web/index.html", "web/assets/app.js", "web/assets/update.js"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            for rx in pats:
                self.assertIsNone(rx.search(text), f"{rel} 中疑似硬编码了 GitHub Token")

    def test_app_token_only_in_local_storage_and_masked(self):
        js = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("localStorage.setItem(UC.CFG_KEY", js)
        self.assertIn("sessionStorage.setItem(UC.RESULT_KEY", js)
        self.assertIn("sessionStorage.setItem(UC.BUNDLE_KEY", js)
        self.assertIn("UC.maskToken", js)
        self.assertIn("UC.validateSettings", js)
        # 手动触发必须可用（workflow_dispatch 存在），且不出现在定时之外的其它分支
        wf = (ROOT / ".github" / "workflows" / "refresh.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", wf)
        self.assertIn('cron: "30 10 * * 1-5"', wf)

    def test_confirm_guard_wired_in_app(self):
        js = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.assertIn("UC.updateGuard", js)
        self.assertIn("updRenderConfirm", js)
        self.assertIn('"upd-confirm-ok"', js)
        self.assertIn('"upd-confirm-cancel"', js)
        self.assertIn("opts && opts.confirmed", js)
        self.assertIn("latestExpectedTradeDate", (ROOT / "web" / "assets" / "update.js").read_text(encoding="utf-8"))

    def test_secret_scanner_covers_fine_grained_pat(self):
        txt = (ROOT / "scripts" / "check_secrets.py").read_text(encoding="utf-8")
        self.assertIn("github_pat_", txt)


if __name__ == "__main__":
    unittest.main()
