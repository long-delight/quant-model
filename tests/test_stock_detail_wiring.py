"""个股详情弹窗接线测试：脚本引入顺序、点击入口、加载/空/失败提示与样式。"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class StockDetailWiringTests(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.app = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.engine = (ROOT / "web" / "assets" / "stock-detail.js").read_text(encoding="utf-8")
        self.css = (ROOT / "web" / "assets" / "style.css").read_text(encoding="utf-8")

    def test_engine_loaded_before_app_and_no_external_script(self):
        i_engine = self.html.index('<script src="assets/stock-detail.js"></script>')
        i_app = self.html.index('<script src="assets/app.js"></script>')
        self.assertLess(i_engine, i_app, "stock-detail.js 必须在 app.js 之前加载")
        # 详情功能不引入外部脚本（保持 file:// 离线可用）
        srcs = re.findall(r'<script[^>]+src="([^"]+)"', self.html)
        self.assertTrue(all(not s.startswith("http") for s in srcs), srcs)

    def test_modal_structure_for_stock_detail(self):
        for token in (
            'id="modal-backdrop"', 'id="modal-title"', 'id="modal-sub"',
            'id="modal-close"', 'id="modal-body"', 'class="modal stock-modal"',
            "个股详情弹层",
        ):
            self.assertIn(token, self.html, f"index.html 缺少 {token}")

    def test_app_uses_stock_detail_engine_and_states(self):
        for token in (
            "window.StockDetail", "resolveInfo", "tencentKlineUrl", "parseTencentKline",
            "renderKlineSvg", "openStockDetail", "sdAbortKline", "AbortController",
            "sd-kline-box", "sd-kline-meta", "sd-kline-legend",
            "K 线加载中", "K线加载中", "暂无 K 线数据", "K 线加载失败", "重新获取 K 线",
            "data-stock-kline-retry", "data-sd-open-tab3", "data-stock-detail",
            "sdState.seq", "cache: \"no-store\"",
        ):
            self.assertIn(token, self.app, f"app.js 缺少 {token}")

    def test_engine_url_and_parse_contracts(self):
        for token in (
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
            "resolveSymbol", "parseTencentKline", "resolveInfo", "renderKlineSvg",
            "qfqday", "window.StockDetail", "module.exports",
        ):
            self.assertIn(token, self.engine, f"stock-detail.js 缺少 {token}")

    def test_clickable_stock_entries_cover_all_tabs(self):
        # 各列表/卡片渲染中都注入了 data-stock-detail，统一委托打开详情
        self.assertGreaterEqual(self.app.count("data-stock-detail="), 11)
        for fn in (
            "renderTopPicks", "renderScoreTable", "renderLadder", "renderCdBoard",
            "cdMembershipLookup", "renderMonScan", "renderMonWatch",
            "renderPaperPositions", "renderPaperOrders", "renderPaperTrades",
        ):
            idx = self.app.index(f"function {fn}(")
            # 取函数后的局部窗口（下一个函数定义之前），确认包含点击入口或已有 data-code 弹窗绑定
            nxt = self.app.find("\n  function ", idx + 10)
            chunk = self.app[idx: nxt if nxt > 0 else len(self.app)]
            if fn in ("renderTopPicks", "renderScoreTable"):
                self.assertTrue('data-code=' in chunk, f"{fn} 缺少 data-code 入口")
            else:
                self.assertTrue("data-stock-detail=" in chunk, f"{fn} 缺少 data-stock-detail 入口")

    def test_click_delegation_skips_nested_buttons(self):
        self.assertIn('closest("[data-stock-detail]")', self.app)
        self.assertIn('e.target.closest("button, a, input, select, textarea, label")', self.app)
        # 关闭弹窗/切换个股时取消旧请求
        self.assertIn("sdState.seq += 1", self.app)
        self.assertIn("ctrl.abort()", self.app)
        self.assertIn("fetch(url, { signal:", self.app)

    def test_detail_styles_present(self):
        for token in (
            ".modal.stock-modal", ".sd-kline-box", ".sd-kline-svg", ".sd-kline-state",
            ".sd-spinner", ".sd-state-icon", ".sd-retry-btn", ".sd-signal-line",
            "tr[data-stock-detail]:hover",
        ):
            self.assertIn(token, self.css, f"style.css 缺少 {token}")

    def test_modes_are_documented_in_ui_copy(self):
        self.assertIn("离线数据包", self.app)
        self.assertIn("腾讯行情", self.app)
        self.assertIn("点击其他个股会同步刷新本弹窗内容", self.app)


if __name__ == "__main__":
    unittest.main()
