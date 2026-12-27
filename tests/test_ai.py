"""AI 接入模块测试：配置/密钥安全、Provider 错误映射与重试、JSON 解析、任务注册与输出校验、CLI。"""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests

from quantlab import cli
from quantlab.ai import (
    AIAuthError,
    AIClient,
    AIConfig,
    AIConfigError,
    AIError,
    AIMessage,
    AINetworkError,
    AIProvider,
    AIProviderError,
    AIRateLimitError,
    AIRequest,
    AIRequestError,
    AIResponse,
    AIResponseError,
    AITask,
    AITaskError,
    AITimeoutError,
    MockProvider,
    OpenAICompatibleProvider,
    get_task,
    list_tasks,
    load_config,
    mask_secret,
    parse_json_text,
    prepare_task,
    redact,
    register_provider,
    register_task,
    run_task,
    status_summary,
)

FAKE_KEY = "sk" + "-unittest-0123456789abcdef"


class FakeResp:
    def __init__(self, status=200, data=None, text=None, headers=None):
        self.status_code = status
        self._data = data
        self.text = text if text is not None else (json.dumps(data) if data is not None else "")
        self.headers = headers or {}

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


def ok_resp(text="hello", prompt_tokens=100, completion_tokens=50, model="m1"):
    return FakeResp(
        200,
        {
            "id": "req_123",
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens + completion_tokens},
        },
    )


def make_cfg(**kw):
    base = dict(provider="openai_compatible", base_url="https://api.example.com/v1", model="m1", api_key=FAKE_KEY, max_retries=0)
    base.update(kw)
    return AIConfig(**base)


def clean_env(**overrides):
    env = {k: v for k, v in os.environ.items() if not k.startswith("QUANTLAB_AI_")}
    env.update(overrides)
    return env


class ConfigTests(unittest.TestCase):
    def test_default_config_unavailable(self):
        cfg = load_config(environ={})
        self.assertFalse(cfg.api_key and cfg.provider != "mock")
        self.assertEqual(cfg.key_source, "none")
        self.assertTrue(cfg.base_url.startswith("https://"))
        self.assertEqual(mask_secret(cfg.api_key), "(未设置)")
        with patch("requests.post", side_effect=AssertionError("不应发起网络请求")):
            with self.assertRaises(AIConfigError):
                AIClient(cfg).complete(AIRequest(messages=(AIMessage("user", "hi"),)))

    def test_env_overrides_and_validation(self):
        cfg = load_config(environ={"QUANTLAB_AI_API_KEY": FAKE_KEY, "QUANTLAB_AI_MODEL": "deepseek-reasoner", "QUANTLAB_AI_TIMEOUT": "12", "QUANTLAB_AI_MAX_TOKENS": "900", "QUANTLAB_AI_PRICE_INPUT": "1.5"})
        self.assertEqual(cfg.key_source, "env")
        self.assertEqual(cfg.api_key, FAKE_KEY)
        self.assertEqual(cfg.model, "deepseek-reasoner")
        self.assertEqual(cfg.timeout_sec, 12.0)
        self.assertEqual(cfg.max_tokens, 900)
        self.assertEqual(cfg.price_per_million_input, 1.5)
        # 占位符视为未设置
        cfg2 = load_config(environ={"QUANTLAB_AI_API_KEY": "YOUR_API_KEY"})
        self.assertEqual(cfg2.api_key, "")
        self.assertEqual(cfg2.key_source, "none")
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_BASE_URL": "http://api.example.com/v1"})
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_TIMEOUT": "0"})
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_TIMEOUT": "abc"})
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_TEMPERATURE": "3"})
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_MAX_TOKENS": "99999"})
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_MAX_RETRIES": "9"})
        # 本机 http 允许（mock 服务）
        cfg3 = load_config(environ={"QUANTLAB_AI_BASE_URL": "http://127.0.0.1:8080/v1"})
        self.assertEqual(cfg3.base_url, "http://127.0.0.1:8080/v1")

    def test_local_file_priority_and_placeholder(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "ai.local.json"
            p.write_text(json.dumps({"provider": "openai_compatible", "base_url": "https://file.example.com/v1", "model": "file-model", "api_key": FAKE_KEY, "max_retries": 1}), encoding="utf-8")
            cfg = load_config(path=p, environ={})
            self.assertEqual(cfg.key_source, "file")
            self.assertEqual(cfg.api_key, FAKE_KEY)
            self.assertEqual(cfg.model, "file-model")
            self.assertEqual(cfg.max_retries, 1)
            self.assertEqual(cfg.config_path, str(p))
            # 环境变量优先于文件
            cfg2 = load_config(path=p, environ={"QUANTLAB_AI_API_KEY": "sk" + "-env-abcdefghij0123456789", "QUANTLAB_AI_MODEL": "env-model"})
            self.assertEqual(cfg2.key_source, "env")
            self.assertEqual(cfg2.model, "env-model")
            self.assertTrue(cfg2.api_key.startswith("sk-env-"))
            # QUANTLAB_AI_CONFIG 指定路径
            cfg3 = load_config(environ={"QUANTLAB_AI_CONFIG": str(p)})
            self.assertEqual(cfg3.key_source, "file")
            # 占位符 key 视为未设置
            p2 = Path(td) / "placeholder.json"
            p2.write_text(json.dumps({"api_key": "REPLACE_WITH_YOUR_KEY"}), encoding="utf-8")
            cfg4 = load_config(path=p2, environ={})
            self.assertEqual(cfg4.api_key, "")
            self.assertEqual(cfg4.key_source, "none")
            # 指定文件不存在
            with self.assertRaises(AIConfigError):
                load_config(path=Path(td) / "nope.json", environ={})
            # 坏 JSON
            p3 = Path(td) / "bad.json"
            p3.write_text("{not json", encoding="utf-8")
            with self.assertRaises(AIConfigError):
                load_config(path=p3, environ={})
        with self.assertRaises(AIConfigError):
            load_config(environ={"QUANTLAB_AI_CONFIG": "/nonexistent/path/ai.json"})

    def test_mask_redact_and_repr(self):
        self.assertEqual(mask_secret(FAKE_KEY), "sk-***cdef")
        self.assertEqual(mask_secret("short"), "***")
        cfg = AIConfig(api_key=FAKE_KEY)
        self.assertNotIn(FAKE_KEY, repr(cfg))
        self.assertNotIn(FAKE_KEY, str(cfg))
        self.assertEqual(redact(f"bad {FAKE_KEY} end", FAKE_KEY), "bad *** end")
        self.assertEqual(redact("nothing", FAKE_KEY), "nothing")
        s = json.dumps(status_summary(cfg, environ={}), ensure_ascii=False)
        self.assertNotIn(FAKE_KEY, s)
        self.assertIn("sk-***cdef", s)
        self.assertTrue(json.loads(s)["available"])


class ProviderTests(unittest.TestCase):
    def test_openai_compatible_request_and_usage(self):
        cfg = make_cfg(price_per_million_input=1.0, price_per_million_output=2.0)
        client = AIClient(cfg)
        with patch("requests.post", return_value=ok_resp()) as post:
            resp = client.complete(AIRequest(messages=(AIMessage("system", "s"), AIMessage("user", "hi")), max_tokens=50, temperature=0.1))
        self.assertEqual(resp.text, "hello")
        self.assertIsNone(resp.parsed)
        self.assertEqual(resp.provider, "openai_compatible")
        self.assertEqual(resp.model, "m1")
        self.assertEqual(resp.usage.total_tokens, 150)
        self.assertAlmostEqual(resp.usage.cost_estimate, 0.0002, places=6)
        self.assertEqual(resp.request_id, "req_123")
        self.assertEqual(resp.attempts, 1)
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://api.example.com/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + FAKE_KEY)
        self.assertEqual(kwargs["json"]["max_tokens"], 50)
        self.assertEqual([m["role"] for m in kwargs["json"]["messages"]], ["system", "user"])
        self.assertNotIn("response_format", kwargs["json"])
        self.assertEqual(kwargs["timeout"], (10.0, 30.0))

    def test_json_mode_and_fence_parsing(self):
        cfg = make_cfg()
        client = AIClient(cfg)
        okay = ok_resp('```json\n{"summary": "ok", "key_points": ["a"]}\n```')
        with patch("requests.post", return_value=okay) as post:
            resp = client.complete(AIRequest(messages=(AIMessage("user", "hi"),), json_mode=True))
        self.assertEqual(post.call_args.kwargs["json"]["response_format"], {"type": "json_object"})
        self.assertEqual(resp.parsed, {"summary": "ok", "key_points": ["a"]})
        # 前后带说明文字也可提取
        with patch("requests.post", return_value=ok_resp('结果如下：{"a": 1} 完')):
            resp2 = client.complete(AIRequest(messages=(AIMessage("user", "hi"),), json_mode=True))
        self.assertEqual(resp2.parsed, {"a": 1})
        # 非法 JSON → AIResponseError
        with patch("requests.post", return_value=ok_resp("not json at all")):
            with self.assertRaises(AIResponseError):
                client.complete(AIRequest(messages=(AIMessage("user", "hi"),), json_mode=True))
        self.assertEqual(parse_json_text('{"x": 2}'), {"x": 2})
        with self.assertRaises(AIResponseError):
            parse_json_text("")

    def test_error_mapping_and_redaction(self):
        client = AIClient(make_cfg(max_retries=0))
        req = AIRequest(messages=(AIMessage("user", "hi"),))
        # 401 → AIAuthError，不重试，消息脱敏
        body = {"error": {"message": f"invalid api key {FAKE_KEY}"}}
        with patch("requests.post", return_value=FakeResp(401, body)) as post:
            with self.assertRaises(AIAuthError) as cm:
                client.complete(req)
        self.assertEqual(post.call_count, 1)
        self.assertNotIn(FAKE_KEY, str(cm.exception))
        self.assertIn("***", str(cm.exception))
        self.assertEqual(cm.exception.status, 401)
        # 400 → AIRequestError
        with patch("requests.post", return_value=FakeResp(400, {"error": {"message": "bad model"}})):
            with self.assertRaises(AIRequestError):
                client.complete(req)
        # 500 → AIProviderError(retryable)，重试 max_retries 次
        delays = []
        c2 = AIClient(make_cfg(max_retries=2), sleep=delays.append)
        with patch("requests.post", return_value=FakeResp(502, {"error": {"message": "upstream"}})) as post:
            with self.assertRaises(AIProviderError) as cm2:
                c2.complete(req)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(len(delays), 2)
        self.assertLess(delays[0], delays[1])
        self.assertTrue(cm2.exception.retryable)
        self.assertEqual(cm2.exception.status, 502)

    def test_timeout_network_and_retry_then_success(self):
        req = AIRequest(messages=(AIMessage("user", "hi"),))
        delays = []
        c = AIClient(make_cfg(max_retries=2), sleep=delays.append)
        with patch("requests.post", side_effect=requests.Timeout("slow")) as post:
            with self.assertRaises(AITimeoutError):
                c.complete(req)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(len(delays), 2)
        with patch("requests.post", side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(AINetworkError):
                AIClient(make_cfg(max_retries=0)).complete(req)
        # 503 一次后成功 → attempts=2
        delays2 = []
        c3 = AIClient(make_cfg(max_retries=2), sleep=delays2.append)
        with patch("requests.post", side_effect=[FakeResp(503, {"error": {"message": "busy"}}), ok_resp("second")]) as post:
            resp = c3.complete(req)
        self.assertEqual(resp.text, "second")
        self.assertEqual(resp.attempts, 2)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(delays2), 1)
        # 429 使用 Retry-After
        delays3 = []
        c4 = AIClient(make_cfg(max_retries=1), sleep=delays3.append)
        with patch("requests.post", side_effect=[FakeResp(429, {"error": {"message": "slow down"}}, headers={"Retry-After": "3"}), ok_resp("ok")]):
            resp4 = c4.complete(req)
        self.assertEqual(resp4.attempts, 2)
        self.assertEqual(delays3, [3.0])

    def test_response_shape_errors(self):
        req = AIRequest(messages=(AIMessage("user", "hi"),))
        c = AIClient(make_cfg())
        with patch("requests.post", return_value=FakeResp(200, {"choices": []})):
            with self.assertRaises(AIResponseError):
                c.complete(req)
        with patch("requests.post", return_value=FakeResp(200, {"choices": [{"message": {"role": "assistant"}}]})):
            resp = c.complete(req)
        self.assertEqual(resp.text, "")
        with patch("requests.post", return_value=FakeResp(200, None, text="<html>oops</html>")):
            with self.assertRaises(AIResponseError):
                c.complete(req)

    def test_mock_provider_and_registration(self):
        c = AIClient(AIConfig(provider="mock"))
        self.assertTrue(c.available)
        r = c.run_task("freeform", {"prompt": "你好"})
        self.assertTrue(r.text.startswith("[mock]"))
        self.assertEqual(r.provider, "mock")
        r2 = c.run_task("daily_review", {"trade_date": "2026-12-25", "market": {"limit_up": 24}})
        self.assertTrue(r2.parsed["mock"])
        self.assertIn("summary", r2.parsed)

        # 自定义 Provider 注册
        class EchoProvider(AIProvider):
            name = "echo_test_provider"

            def complete(self, request, config):
                return AIResponse(text=request.messages[-1].content[::-1], model=config.model, provider=self.name)

        register_provider("echo_test_provider", EchoProvider)
        c2 = AIClient(AIConfig(provider="echo_test_provider", api_key="x"))
        self.assertEqual(c2.complete(AIRequest(messages=(AIMessage("user", "abc"),))).text, "cba")
        with self.assertRaises(AIConfigError):
            AIClient(AIConfig(provider="no_such_provider", api_key="x"))
        with self.assertRaises(AIRequestError):
            AIClient(make_cfg()).complete(AIRequest(messages=(AIMessage("user", "x"),), temperature=3.0))


class TaskTests(unittest.TestCase):
    def test_prepare_validates_input(self):
        cfg = load_config(environ={})
        with self.assertRaises(AITaskError):
            prepare_task("nope", {"a": 1}, config=cfg)
        with self.assertRaises(AITaskError):
            prepare_task("daily_review", {}, config=cfg)
        with self.assertRaises(AITaskError):
            prepare_task("daily_review", {"trade_date": "2026-12-25"}, config=cfg)
        with self.assertRaises(AITaskError):
            prepare_task("freeform", ["not", "dict"], config=cfg)
        task, req = prepare_task("daily_review", {"trade_date": "2026-12-25", "market": {"limit_up": 24}}, config=cfg)
        self.assertEqual(task.name, "daily_review")
        self.assertTrue(req.json_mode)
        self.assertEqual(req.max_tokens, min(cfg.max_tokens, 900))
        self.assertEqual(req.messages[0].role, "system")
        self.assertIn("2026-12-25", req.messages[1].content)
        self.assertIn("不荐股", task.system_prompt)
        # 过长输入被截断
        big = "x" * 20000
        task, req2 = prepare_task("freeform", {"prompt": big}, config=load_config(path=None, environ={"QUANTLAB_AI_MAX_TOKENS": "1200", "QUANTLAB_AI_TIMEOUT": "30"}))
        self.assertLessEqual(len(req2.messages[1].content), 8000 + 20)
        self.assertIn("已截断", req2.messages[1].content)
        names = [t["name"] for t in list_tasks()]
        for n in ("daily_review", "factor_explain", "freeform"):
            self.assertIn(n, names)

    def test_register_task_and_output_validation(self):
        def build(p):
            return "data=" + json.dumps(p.get("data"), ensure_ascii=False)

        t = AITask(name="unit_test_task", title="t", description="d", system_prompt="s", build_user_prompt=build, output="json", required_fields=("data",), output_fields=("foo", "bar"))
        register_task(t, overwrite=True)
        self.assertIs(get_task("unit_test_task"), t)
        with self.assertRaises(ValueError):
            register_task(t)  # 重复注册需 overwrite
        with self.assertRaises(ValueError):
            register_task(AITask(name="Bad Name", title="t", description="d", system_prompt="s", build_user_prompt=build))

        class Fixed(AIProvider):
            name = "fixed_unit"

            def complete(self, request, config):
                return AIResponse(text=json.dumps({"foo": 1}), model="m", provider=self.name)

        c = AIClient(AIConfig(provider="fixed_unit", api_key="k"), provider=Fixed())
        with self.assertRaises(AITaskError) as cm:
            c.run_task("unit_test_task", {"data": 1})
        self.assertIn("bar", str(cm.exception))

        class FixedOk(Fixed):
            def complete(self, request, config):
                return AIResponse(text=json.dumps({"foo": 1, "bar": 2}), model="m", provider=self.name)

        c2 = AIClient(AIConfig(provider="fixed_unit", api_key="k"), provider=FixedOk())
        resp = c2.run_task("unit_test_task", {"data": 1})
        self.assertEqual(resp.parsed, {"foo": 1, "bar": 2})
        self.assertEqual(resp.task, "unit_test_task")
        # run_task 校验输出类型（列表不是对象）
        class FixedList(Fixed):
            def complete(self, request, config):
                return AIResponse(text="[1,2]", model="m", provider=self.name)

        with self.assertRaises(AITaskError):
            run_task("unit_test_task", {"data": 1}, client=AIClient(AIConfig(provider="fixed_unit", api_key="k"), provider=FixedList()))

    def test_run_task_with_mock_for_builtin_tasks(self):
        c = AIClient(AIConfig(provider="mock"))
        r = c.run_task("factor_explain", {"factor": {"key": "position", "description": "60日位置"}})
        self.assertIn("plain", r.parsed)
        r2 = c.run_task("freeform", {"prompt": "hi", "context": {"a": 1}})
        self.assertIn("补充上下文", r2.text)
        self.assertEqual(r2.parsed, None)


class CliTests(unittest.TestCase):
    def _run(self, argv, env=None):
        buf = io.StringIO()
        with patch.dict(os.environ, clean_env(**(env or {})), clear=True):
            with redirect_stdout(buf):
                code = cli.main(argv)
        return code, buf.getvalue()

    def test_ai_status_masks_key(self):
        code, out = self._run(["ai-status"], env={"QUANTLAB_AI_API_KEY": FAKE_KEY})
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertTrue(data["available"])
        self.assertEqual(data["api_key_source"], "env")
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("sk-***cdef", out)
        code2, out2 = self._run(["ai-status"])
        self.assertEqual(code2, 0)
        self.assertFalse(json.loads(out2)["available"])

    def test_ai_run_list_dry_run_and_no_key(self):
        code, out = self._run(["ai-run", "--list-tasks"])
        self.assertEqual(code, 0)
        self.assertIn("daily_review", out)
        payload = json.dumps({"trade_date": "2026-12-25", "market": {"limit_up": 24}})
        code, out = self._run(["ai-run", "--task", "daily_review", "--input-json", payload, "--dry-run"], env={"QUANTLAB_AI_API_KEY": FAKE_KEY})
        self.assertEqual(code, 0)
        d = json.loads(out)
        self.assertTrue(d["dry_run"])
        self.assertEqual(d["task"], "daily_review")
        self.assertTrue(d["json_mode"])
        self.assertNotIn(FAKE_KEY, out)
        # 无密钥真实调用 → 退出码 2，不发请求
        with patch("requests.post", side_effect=AssertionError("不应发请求")):
            code, out = self._run(["ai-run", "--task", "freeform", "--input-json", '{"prompt": "hi"}'])
        self.assertEqual(code, 2)
        self.assertIn("config_error", out)
        # mock 调用成功
        code, out = self._run(["ai-run", "--task", "freeform", "--input-json", '{"prompt": "hello"}'], env={"QUANTLAB_AI_PROVIDER": "mock"})
        self.assertEqual(code, 0)
        self.assertIn("[mock] hello", out)
        # 缺任务 / 缺必填字段
        code, out = self._run(["ai-run", "--dry-run"])
        self.assertEqual(code, 2)
        code, out = self._run(["ai-run", "--task", "daily_review", "--input-json", "{}", "--dry-run"])
        self.assertEqual(code, 5)
        self.assertIn("缺少必填字段", out)


if __name__ == "__main__":
    unittest.main()
