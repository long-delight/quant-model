"""AI 协议（config/ai_protocol.json + quantlab/ai/protocol.py）与网页接入安全测试。"""
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quantlab.ai import protocol as proto  # noqa: E402
from quantlab.ai.client import AIClient, validate_task_output, run_task  # noqa: E402
from quantlab.ai.errors import AITaskError  # noqa: E402
from quantlab.ai.models import AIConfig, AIResponse, AITask  # noqa: E402
from quantlab.ai.providers import AIProvider, register_provider  # noqa: E402
from quantlab.ai.tasks import TASKS, get_task  # noqa: E402

FAKE_KEY = "sk" + "-protocol-0123456789abcdef"


def payload():
    return {
        "trade_date": "2026-12-31",
        "market": {"breadth": {"up_ratio": 0.55, "median_pct": 0.3}, "limit_up_count": 60, "limit_down_count": 8},
        "news": {
            "by_date": [
                {"date": "2026-12-31", "items": [
                    {"id": "ths-1234abcd", "t": "示例新闻一", "sm": "摘要一", "s": "同花顺", "d": "2026-12-31 15:10"},
                ]}
            ]
        },
        "scores": {
            "weights": [
                {"key": "momentum", "weight": 1.0},
                {"key": "volatility", "weight": 1.0},
                {"key": "low_vol", "weight": 0.0},
            ]
        },
        "thresholds": {"min_score": {"key": "min_score", "current": 60, "min": 40, "max": 80, "step_max": 5}},
    }


def good_review(**over):
    d = {
        "summary": "市场普涨，情绪回暖。",
        "key_points": ["上涨占比 55%", "涨停 60 家"],
        "risks": ["数据仅覆盖主板与创业板"],
        "data_gaps": [],
        "citations": [
            {"claim": "上涨占比过半", "refs": ["market.breadth.up_ratio", "news:ths-1234abcd"]},
            {"claim": "涨停家数 60", "refs": ["market.limit_up_count"]},
        ],
        "compliance": proto.disclaimer(),
    }
    d.update(over)
    return d


def good_proposal(**over):
    d = {
        "protocol_version": proto.protocol_version(),
        "as_of": "2026-12-31",
        "summary": "建议小幅降低动量因子权重。",
        "proposals": [{
            "type": "factor_weight",
            "factor": "momentum",
            "current": 1.0,
            "proposed": 0.8,
            "rationale": "近期动量因子 IC 走弱且波动放大",
            "evidence_refs": ["market.breadth.up_ratio", "news:ths-1234abcd"],
            "expected_effect": "降低追高暴露，换取更平稳的净值",
            "risks": ["风格快速切换时可能错过反弹"],
            "backtest_required": True,
            "auto_apply": False,
            "status": "proposed",
        }],
        "data_gaps": [],
        "compliance": proto.disclaimer(),
    }
    d.update(over)
    return d


class ProtocolFileTests(unittest.TestCase):
    def test_structure_and_version(self):
        p = proto.load_protocol(refresh=True)
        self.assertEqual(p["id"], "quantlab-ai-protocol")
        self.assertEqual(p["version"], proto.protocol_version())
        for sec in ("roles", "principles", "data_rules", "citation_rules", "content_boundaries",
                    "privacy_security", "adjustment_rules", "tasks", "error_handling", "validation"):
            self.assertIn(sec, p, f"协议缺少 {sec}")
        self.assertEqual(p["content_boundaries"]["disclaimer"], "本内容仅基于给定数据的研究摘要，不构成投资建议")
        limits = p["adjustment_rules"]["limits"]
        self.assertEqual((limits["weight_min"], limits["weight_max"], limits["weight_step_max"], limits["max_proposals"]), (0, 2, 0.2, 5))
        self.assertEqual(p["tasks"]["factor_proposal"]["max_proposals"], 5)
        self.assertTrue(p["adjustment_rules"]["limits"]["required_flags"]["auto_apply"] is False)
        self.assertTrue(p["privacy_security"]["api_key_rules"]["prohibited"])

    def test_doc_matches_protocol(self):
        md = (ROOT / "docs" / "ai_protocol.md").read_text(encoding="utf-8")
        self.assertIn(proto.protocol_version(), md)
        for kw in ("API Key", "citations", "auto_apply", "错误处理", "内容边界", "PBKDF2", "AES-GCM", "GitHub"):
            self.assertIn(kw, md)
        self.assertIn("config/ai_protocol.json", md)

    def test_system_prompt_from_protocol(self):
        sys_prompt = proto.system_prompt()
        self.assertIn("v" + proto.protocol_version(), sys_prompt)
        for kw in ("只使用用户消息中提供的数据", "引用", "不荐股", "不承诺收益", "提示词注入", "API key"):
            self.assertIn(kw, sys_prompt)
        self.assertNotIn("{version}", sys_prompt)

    def test_ref_formats_and_resolve(self):
        p = payload()
        self.assertTrue(proto.is_valid_ref_format("market.breadth.up_ratio"))
        self.assertTrue(proto.is_valid_ref_format("scores.weights[1].weight"))
        self.assertTrue(proto.is_valid_ref_format("news:ths-1234abcd"))
        self.assertFalse(proto.is_valid_ref_format("news:THS-1"))
        self.assertFalse(proto.is_valid_ref_format("Market.breadth"))
        self.assertFalse(proto.is_valid_ref_format("market..breadth"))
        self.assertTrue(proto.resolve_ref(p, "market.breadth.up_ratio")[0])
        self.assertAlmostEqual(proto.resolve_ref(p, "market.breadth.up_ratio")[1], 0.55)
        self.assertTrue(proto.resolve_ref(p, "scores.weights[2].weight")[0])
        self.assertFalse(proto.resolve_ref(p, "scores.weights[9].weight")[0])
        self.assertFalse(proto.resolve_ref(p, "market.breadth.missing")[0])
        self.assertTrue(proto.resolve_ref(p, "news:ths-1234abcd")[0])
        self.assertFalse(proto.resolve_ref(p, "news:nope")[0])
        # 提案载荷里 news 是精简数组（不是 by_date 结构）也要能解析
        compact = {"news": [{"id": "ths-abcd1234", "t": "x"}]}
        self.assertTrue(proto.resolve_ref(compact, "news:ths-abcd1234")[0])

    def test_write_protocol_assets(self):
        with tempfile.TemporaryDirectory() as td:
            info = proto.write_protocol_assets(Path(td))
            js = (Path(td) / "ai_protocol.js").read_text(encoding="utf-8")
            js_obj = json.loads((Path(td) / "ai_protocol.json").read_text(encoding="utf-8"))
            self.assertIn("window.QUANT_AI_PROTOCOL = ", js)
            self.assertTrue(js.split("window.QUANT_AI_PROTOCOL = ", 1)[1].strip().endswith(";"))
            self.assertEqual(js_obj["version"], proto.protocol_version())
            self.assertEqual(js_obj["_meta"]["disclaimer"], proto.disclaimer())
            self.assertEqual(info["protocol_version"], proto.protocol_version())
            self.assertIsNone(re.search(r"sk-[A-Za-z0-9_\-]{20,}", js), "生成协议资产不应包含疑似密钥")


class DailyReviewValidationTests(unittest.TestCase):
    def test_valid_and_errors(self):
        p = payload()
        self.assertEqual(proto.validate_output("daily_review", good_review(), p)["errors"], [])
        e = proto.validate_output("daily_review", good_review(citations=[{"claim": "x", "refs": ["news:nope"]}]), p)["errors"]
        self.assertTrue(any("news:nope" in x for x in e))
        e = proto.validate_output("daily_review", good_review(citations=[{"claim": "x", "refs": ["market.nope"]}]), p)["errors"]
        self.assertTrue(e)
        r = good_review()
        del r["citations"]
        self.assertTrue(any("citations" in x for x in proto.validate_output("daily_review", r, p)["errors"]))
        self.assertTrue(proto.validate_output("daily_review", good_review(citations=[], data_gaps=[]), p)["errors"])
        self.assertEqual(proto.validate_output("daily_review", good_review(citations=[], data_gaps=["无引用"]), p)["errors"], [])
        self.assertTrue(proto.validate_output("daily_review", good_review(compliance="不构成投资建议"), p)["errors"])
        self.assertTrue(proto.validate_output("daily_review", good_review(summary="x" * 200), p)["errors"])
        self.assertTrue(proto.validate_output("daily_review", good_review(key_points=["a"] * 7), p)["errors"])
        self.assertTrue(proto.validate_output("daily_review", [1, 2], p)["errors"])
        # 软风险词 → 警告
        v = proto.validate_output("daily_review", good_review(risks=["示例：保证收益"]), p)
        self.assertTrue(v["ok"])
        self.assertTrue(any("保证收益" in w for w in v["warnings"]))

    def test_key_leak(self):
        p = payload()
        r = good_review(summary="debug " + FAKE_KEY)
        v = proto.validate_output("daily_review", r, p, secret=FAKE_KEY, text=json.dumps(r, ensure_ascii=False))
        self.assertFalse(v["ok"])
        self.assertEqual(v["code"], "key_leak")
        v = proto.validate_output("daily_review", good_review(), p, text='{"x":"' + "s" + "k-" + "abcdefghijklmnopqrstuvwxyz012345" + '"}')
        self.assertEqual(v["code"], "key_leak")
        v = proto.validate_output("freeform", None, p, text="key " + FAKE_KEY, secret=FAKE_KEY)
        self.assertEqual(v["code"], "key_leak")


class ProposalValidationTests(unittest.TestCase):
    def test_valid_weight_and_threshold(self):
        p = payload()
        self.assertEqual(proto.validate_output("factor_proposal", good_proposal(), p)["errors"], [])
        # 步长边界 0.2 合法；0.21 非法
        d = good_proposal()
        d["proposals"][0]["proposed"] = 0.79
        self.assertTrue(any("幅度" in x for x in proto.validate_output("factor_proposal", d, p)["errors"]))
        # enable / disable 语义
        en = good_proposal(proposals=[{
            "type": "factor_enable", "factor": "low_vol", "current": 0, "proposed": 0.2,
            "rationale": "低波因子近期在震荡市中防御性有效", "evidence_refs": ["market.breadth.up_ratio"],
            "expected_effect": "降低组合波动", "risks": ["牛市跑输"], "backtest_required": True,
            "auto_apply": False, "status": "proposed",
        }])
        self.assertEqual(proto.validate_output("factor_proposal", en, p)["errors"], [])
        bad_en = json.loads(json.dumps(en))
        bad_en["proposals"][0].update({"factor": "momentum", "current": 1.0, "proposed": 1.2})
        self.assertTrue(any("current=0" in x for x in proto.validate_output("factor_proposal", bad_en, p)["errors"]))
        dis = good_proposal(proposals=[{
            "type": "factor_disable", "factor": "low_vol", "current": 0, "proposed": 0,
            "rationale": "当前权重为零，示范停用提案格式", "evidence_refs": ["market.breadth.up_ratio"],
            "expected_effect": "无变化", "risks": ["无"], "backtest_required": True,
            "auto_apply": False, "status": "proposed",
        }])
        self.assertEqual(proto.validate_output("factor_proposal", dis, p)["errors"], [])
        # 阈值白名单
        th = good_proposal(proposals=[{
            "type": "threshold", "factor": "min_score", "current": 60, "proposed": 65,
            "rationale": "提高门槛以减少边缘信号数量", "evidence_refs": ["market.limit_up_count"],
            "expected_effect": "提升信号质量但减少数量", "risks": ["可能错过部分反弹"],
            "backtest_required": True, "auto_apply": False, "status": "proposed",
        }])
        self.assertEqual(proto.validate_output("factor_proposal", th, p)["errors"], [])
        th["proposals"][0]["factor"] = "not_listed"
        self.assertTrue(any("白名单" in x for x in proto.validate_output("factor_proposal", th, p)["errors"]))
        th["proposals"][0].update({"factor": "min_score", "proposed": 70})
        self.assertTrue(proto.validate_output("factor_proposal", th, p)["errors"])

    def test_constraint_violations(self):
        p = payload()

        def errs(mut, needle):
            x = good_proposal()
            mut(x)
            out = proto.validate_output("factor_proposal", x, p)
            self.assertFalse(out["ok"], needle)
            self.assertTrue(any(needle in e for e in out["errors"]), f"{needle} -> {out['errors']}")

        errs(lambda x: x["proposals"][0].update(proposed=2.5), "超出权重范围")
        errs(lambda x: x["proposals"][0].update(factor="unknown_factor"), "不在可调因子清单")
        errs(lambda x: x["proposals"][0].update(current=0.9), "current 与当前权重不一致")
        errs(lambda x: x["proposals"][0].update(auto_apply=True), "auto_apply 必须为 false")
        errs(lambda x: x["proposals"][0].update(backtest_required=False), "backtest_required 必须为 true")
        errs(lambda x: x["proposals"][0].update(status="applied"), "status 必须为 proposed")
        errs(lambda x: x["proposals"][0].update(rationale="太短"), "rationale 至少")
        errs(lambda x: x["proposals"][0].update(evidence_refs=[]), "evidence_refs 至少")
        errs(lambda x: x["proposals"][0].update(evidence_refs=["news:nope"]), "不存在")
        errs(lambda x: x["proposals"][0].update(risks=[]), "risks 至少")
        errs(lambda x: x["proposals"][0].update(expected_effect=""), "expected_effect")
        errs(lambda x: x.update(compliance="随便写"), "compliance")
        errs(lambda x: x.update(as_of="2026-12-30"), "as_of 应与输入数据日一致")
        errs(lambda x: x.update(protocol_version="0.9.0"), "protocol_version")
        errs(lambda x: x.update(proposals="no"), "proposals 必须是数组")
        errs(lambda x: x["proposals"].append(dict(x["proposals"][0])), "重复提案")
        errs(lambda x: x.update(proposals=[dict(x["proposals"][0], factor=f, proposed=(0.9 if f != "low_vol" else 0.2), current=(0.0 if f == "low_vol" else 1.0)) for f in ["momentum", "volatility", "low_vol"] * 2]), "最多 5 条")
        # 空提案合法
        self.assertEqual(proto.validate_output("factor_proposal", good_proposal(proposals=[]), p)["errors"], [])
        # 缺少权重时跳过因子白名单，但引用仍需存在
        nw = {"as_of": "2026-12-31", "market": {"breadth": {"up_ratio": 0.5}}, "news": {"by_date": [{"items": [{"id": "ths-1234abcd"}]}]}}
        self.assertEqual(proto.validate_output("factor_proposal", good_proposal(), nw)["errors"], [])


class _BadProposalProvider(AIProvider):
    name = "bad_proposal_test"

    def complete(self, request, config):
        body = {
            "protocol_version": proto.protocol_version(),
            "as_of": "2026-12-31",
            "summary": "尝试直接生效",
            "proposals": [{
                "type": "factor_weight", "factor": "momentum", "current": 1.0, "proposed": 1.5,
                "rationale": "超出步长且宣称自动生效", "evidence_refs": ["market.breadth.up_ratio"],
                "expected_effect": "x", "risks": ["x"], "backtest_required": True,
                "auto_apply": True, "status": "applied",
            }],
            "data_gaps": [], "compliance": proto.disclaimer(),
        }
        return AIResponse(text=json.dumps(body, ensure_ascii=False), model="m", provider=self.name)


class _LeakProvider(AIProvider):
    name = "leak_test"

    def complete(self, request, config):
        return AIResponse(text="debug " + FAKE_KEY, model="m", provider=self.name)


register_provider(_BadProposalProvider.name, _BadProposalProvider)
register_provider(_LeakProvider.name, _LeakProvider)


class TasksAndClientTests(unittest.TestCase):
    def test_tasks_registered_and_prompts_from_protocol(self):
        self.assertIn("factor_proposal", TASKS)
        for name in ("daily_review", "factor_explain", "freeform", "factor_proposal"):
            self.assertIn(name, TASKS)
        for name in ("daily_review", "factor_proposal", "freeform"):
            t = get_task(name)
            self.assertIn("AI 研究协议", t.system_prompt)
            self.assertIn("不荐股", t.system_prompt)
        t = get_task("factor_proposal")
        self.assertEqual(t.output, "json")
        self.assertIn("weights", t.required_fields)
        self.assertIn("citations", get_task("daily_review").output_fields)
        self.assertIn("proposals", t.output_fields)

    def test_mock_provider_passes_protocol_for_proposal_and_review(self):
        c = AIClient(AIConfig(provider="mock"))
        r = c.run_task("daily_review", {"trade_date": "2026-12-31", "market": {"limit_up_count": 60}})
        self.assertEqual(r.parsed["summary"], "mock 摘要：未调用真实模型")
        r2 = c.run_task("factor_proposal", {"as_of": "2026-12-31", "weights": [{"key": "momentum", "weight": 1.0}]})
        self.assertEqual(r2.parsed["proposals"], [])
        self.assertEqual(r2.parsed["as_of"], "2026-12-31")

    def test_client_rejects_protocol_violating_proposal(self):
        c = AIClient(AIConfig(provider=_BadProposalProvider.name, api_key="k"))
        with self.assertRaises(AITaskError) as ctx:
            c.run_task("factor_proposal", {"as_of": "2026-12-31", "weights": [{"key": "momentum", "weight": 1.0}], "market": {"breadth": {"up_ratio": 0.5}}})
        msg = str(ctx.exception)
        self.assertIn("AI 协议", msg)
        self.assertTrue("auto_apply" in msg or "幅度" in msg)

    def test_client_rejects_key_leak_output(self):
        c = AIClient(AIConfig(provider=_LeakProvider.name, api_key=FAKE_KEY))
        with self.assertRaises(AITaskError) as ctx:
            c.run_task("freeform", {"prompt": "hi"})
        self.assertIn("key_leak", str(ctx.exception))
        self.assertNotIn(FAKE_KEY, str(ctx.exception))

    def test_validate_task_output_custom_task_unchanged(self):
        t = AITask(name="unit_custom", title="t", description="d", system_prompt="s",
                   build_user_prompt=lambda p: "u", output="json", output_fields=("a",))
        validate_task_output(t, AIResponse(text='{"a":1,"b":2}', parsed={"a": 1, "b": 2}, model="m"))
        with self.assertRaises(AITaskError):
            validate_task_output(t, AIResponse(text="{}", parsed={}, model="m"))


class WebIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.app = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
        self.proto_js = (ROOT / "web" / "assets" / "ai-protocol.js").read_text(encoding="utf-8")
        self.local_js = (ROOT / "web" / "assets" / "ai-local.js").read_text(encoding="utf-8")
        self.css = (ROOT / "web" / "assets" / "style.css").read_text(encoding="utf-8")

    def test_topbar_ai_add_button_and_modal(self):
        i_head = self.html.index("</header>")
        i_btn = self.html.index('id="ai-add-btn"')
        self.assertLess(i_btn, i_head, "AI添加按钮必须在页头右上角（header 内）")
        self.assertIn(">AI添加</button>", self.html)
        self.assertIn('class="topbar-right"', self.html)
        for tok in ('id="ai-access-backdrop"', 'id="ai-access-title"', 'id="ai-key-input"', 'id="ai-base-input"',
                    'id="ai-model-input"', 'id="ai-submit-btn"', 'id="ai-conn-pill"', 'id="ai-conn-detail"',
                    'id="ai-clear-btn"', 'id="ai-remember"', 'id="ai-pass-input"', 'id="ai-unlock-btn"',
                    'id="ai-access-msg"', 'id="ai-proto-body"', 'id="ai-proposal-btn"', 'id="ai-news-block"'):
            self.assertIn(tok, self.html, f"index.html 缺少 {tok}")
        # 密钥输入必须是密码框且不自动填充
        seg = self.html[self.html.index('id="ai-key-input"'):]
        seg = seg[:seg.index(">") + 1]
        self.assertIn('type="password"', seg)
        self.assertIn('autocomplete="new-password"', seg)
        # 旧版卡片里的明文输入框已移除（统一到弹窗）
        self.assertNotIn('id="ai-save-btn"', self.html)

    def test_scripts_order_and_protocol_assets(self):
        order = [
            '<script src="data/bundle.js"></script>',
            '<script src="data/ai_protocol.js"></script>',
            '<script src="assets/paper.js"></script>',
            '<script src="assets/monitor.js"></script>',
            '<script src="assets/ai-protocol.js"></script>',
            '<script src="assets/ai-local.js"></script>',
            '<script src="assets/update.js"></script>',
            '<script src="assets/stock-detail.js"></script>',
            '<script src="assets/board-members.js"></script>',
            '<script src="assets/app.js"></script>',
        ]
        pos = [self.html.index(t) for t in order]
        self.assertEqual(pos, sorted(pos), "脚本顺序不正确（协议脚本须在 ai-local 之前，app 之前）")

    def test_app_uses_protocol_and_secure_storage(self):
        for tok in ("ai-add-btn", "AIProto.runTask", "buildProposalPayload", "buildDailyReviewPayload",
                    "aiOpenAccess", "aiSubmit", "aiUnlock", "aiClear", "AI_SESSION_KEY", "AI_VAULT_KEY",
                    "AI_LEGACY_KEY", "encryptSecret", "decryptSecret", "aiMask", "aiRenderNews",
                    "ai-proposal-btn", "ai-review-btn", "ai-manage-btn", "testConnection", "key_leak"):
            self.assertIn(tok, self.app, f"app.js 缺少 {tok}")
        # 旧版明文 localStorage 写入已移除；唯一 localStorage.setItem 是加密保险库
        self.assertNotIn("localStorage.setItem(aiStorageKey()", self.app)
        import re
        ls_calls = re.findall(r"localStorage\.setItem\(([^,]+),", self.app)
        ai_ls = [c for c in ls_calls if "AI_VAULT_KEY" in c or "VC.CFG_KEY" in c or "UC.CFG_KEY" in c or "UPD" in c]
        self.assertTrue(any("AI_VAULT_KEY" in c for c in ai_ls), "加密保险库应写入 localStorage（仅密文）")
        self.assertFalse(any("aiStorageKey" in c for c in ls_calls), "不应再明文写入旧 AI 配置")
        # 迁移逻辑：旧明文键读取后删除
        self.assertIn("aiLegacyClear()", self.app)
        self.assertIn("按协议自动修复", self.app)
        self.assertIn("本页面不提供自动应用入口", self.app)

    def test_key_never_logged_or_in_url(self):
        import re
        for name, text in (("app.js", self.app), ("ai-local.js", self.local_js), ("ai-protocol.js", self.proto_js)):
            self.assertIsNone(re.search(r"console\.(log|info|warn|error)\([^)]*api_key", text), f"{name} 不应打印 api_key")
        self.assertNotIn("?api_key=", self.app)
        self.assertNotIn("api_key=", self.html)
        # callChat 密钥只放 Authorization 头，不进 URL
        self.assertIn('"Authorization": "Bearer " + s.api_key', self.local_js)
        self.assertIn("key_leak", self.local_js)
        self.assertIn("containsSecret", self.local_js)
        # 密钥只允许发往用户填写的 base_url
        self.assertIn('s.base_url.replace(/\\/+$/, "") + "/chat/completions"', self.local_js)

    def test_protocol_js_features(self):
        for tok in ("buildMessages", "validate", "runTask", "resolveRef", "newsForPrompt",
                    "encryptSecret", "decryptSecret", "cryptoAvailable", "containsSecret",
                    "PBKDF2", "AES-GCM", "150000", "max_repair_attempts", "key_leak"):
            self.assertIn(tok, self.proto_js, f"ai-protocol.js 缺少 {tok}")
        self.assertIn("QUANT_AI_PROTOCOL", self.proto_js)
        self.assertIn("config/ai_protocol.json", self.proto_js)

    def test_web_build_writes_protocol_and_news(self):
        wb = (ROOT / "quantlab" / "web_build.py").read_text(encoding="utf-8")
        self.assertIn("write_protocol_assets", wb)
        self.assertIn("build_news_payload", wb)
        self.assertIn('"news": news', wb)
        cli = (ROOT / "quantlab" / "cli.py").read_text(encoding="utf-8")
        self.assertIn("def cmd_news", cli)
        self.assertIn("--skip-news", cli)
        self.assertIn('add_parser("news"', cli)
        self.assertLess(cli.index("cmd_news(args)"), cli.index("cmd_build_web(args)", cli.index("def cmd_refresh")))

    def test_gitignore_covers_generated_protocol_assets(self):
        gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("web/data/ai_protocol.js", gi)
        self.assertIn("web/data/*.json", gi)

    def test_no_secret_like_content_in_new_files(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        import check_secrets as cs
        files = ["config/ai_protocol.json", "docs/ai_protocol.md", "quantlab/ai/protocol.py",
                 "quantlab/news.py", "web/assets/ai-protocol.js", "web/assets/app.js",
                 "web/assets/ai-local.js", "web/index.html", "tests/test_ai_protocol.py",
                 "tests/test_ai_protocol.js", "tests/test_news.py"]
        for rel in files:
            p = ROOT / rel
            if not p.exists():
                continue
            text = p.read_text(encoding="utf-8")
            self.assertEqual(cs.scan_text(text, rel), [], f"{rel} 疑似包含密钥")

    def test_ci_runs_new_node_tests(self):
        yml = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        self.assertIn("node tests/test_ai_protocol.js", yml)
        # README 记录协议与 AI添加
        rd = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("AI添加", rd)
        self.assertIn("ai_protocol", rd)


if __name__ == "__main__":
    unittest.main()
