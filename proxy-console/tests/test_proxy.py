"""Offline checks: synthetic payloads and ephemeral loopback servers only."""
import asyncio
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestServer

SCRIPT = Path(__file__).resolve().parents[1] / "proxy_debug_file_v4.py"


def load_proxy(root, extra_env=None):
    env = {
        "CODEX_CAPTURE_NETWORK_PROXY": "",
        "CODEX_CAPTURE_LISTEN_HOST": "127.0.0.1",
        "CODEX_CAPTURE_LISTEN_PORT": "8787",
        "CODEX_CAPTURE_LOG_ROOT": str(root),
    }
    env.update(extra_env or {})
    spec = importlib.util.spec_from_file_location("capture_proxy_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, env):
        spec.loader.exec_module(module)
    return module


class ImportAndAssemblyTests(unittest.TestCase):
    def test_import_is_quiet_and_does_not_create_logs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "not-created"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                module = load_proxy(root)
            self.assertFalse(root.exists())
            self.assertEqual(stdout.getvalue(), "")
            self.assertIsNone(module.NETWORK_PROXY)
            self.assertEqual((module.LISTEN_HOST, module.LISTEN_PORT), ("127.0.0.1", 8787))
            configured = load_proxy(root, {
                "CODEX_CAPTURE_NETWORK_PROXY": "http://test-user:test-password@127.0.0.1:7890",
                "CODEX_CAPTURE_LISTEN_PORT": "9000",
            })
            self.assertEqual(configured.LISTEN_PORT, 9000)
            self.assertEqual(configured.proxy_display(), "http://127.0.0.1:7890")
            self.assertFalse(root.exists())

    def test_response_tracking_reasoning_and_done_deduplication(self):
        with tempfile.TemporaryDirectory() as temp:
            module = load_proxy(Path(temp) / "logs")
            module.READABLE_DIR.mkdir(parents=True)
            events = [
                {"type": "response.created", "response": {"id": "resp_one"}},
                {"type": "response.output_item.added", "item": {"id": "msg_one"}},
                # Interleaving verifies item-ID routing as well as active response tracking.
                {"type": "response.created", "response": {"id": "resp_two"}},
                {"type": "response.output_text.delta", "item_id": "msg_one", "output_index": 0,
                 "content_index": 0, "delta": "Hello"},
                {"type": "response.output_text.done", "item_id": "msg_one", "output_index": 0,
                 "content_index": 0, "text": "Hello"},
                {"type": "response.reasoning_summary_text.delta", "item_id": "rs_two",
                 "output_index": 0, "content_index": 0, "delta": "Synthetic summary"},
                {"type": "response.reasoning_summary_text.done", "item_id": "rs_two",
                 "output_index": 0, "content_index": 0, "text": "Synthetic summary"},
                {"type": "response.completed", "response": {"id": "resp_two", "output": []}},
                {"type": "response.completed", "response": {"id": "resp_one", "output": []}},
            ]
            for event in events:
                module.assemble_openai_response(1, json.dumps(event))
            one = json.loads((module.READABLE_DIR / "ws_001_response_resp_one.json").read_text())
            two = json.loads((module.READABLE_DIR / "ws_001_response_resp_two.json").read_text())
            self.assertEqual(one["assistant_output"], "Hello")
            self.assertEqual(one["reasoning_or_summary"], "")
            self.assertEqual(two["assistant_output"], "")
            self.assertEqual(two["reasoning_or_summary"], "Synthetic summary")
            self.assertTrue(one["completed"] and two["completed"])
            self.assertFalse((module.READABLE_DIR / "ws_001_response_unknown.json").exists())
            self.assertEqual(module.ASSEMBLED, {})
            self.assertEqual(module.ACTIVE_RESPONSE_IDS, {})
            self.assertEqual(module.ITEM_RESPONSE_IDS, {})


class ForwardingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.module = load_proxy(Path(self.temp.name) / "logs")
        self.servers = []
        self.client = ClientSession()

    async def asyncTearDown(self):
        await self.client.close()
        for server in reversed(self.servers):
            await server.close()
        self.temp.cleanup()

    async def start_proxy(self, upstream_handler):
        upstream_app = web.Application()
        upstream_app.router.add_route("*", "/{path:.*}", upstream_handler)
        upstream = TestServer(upstream_app, host="127.0.0.1")
        await upstream.start_server()
        self.servers.append(upstream)
        origin = str(upstream.make_url(""))
        self.module.UPSTREAM_HTTP = origin
        self.module.UPSTREAM_WS = origin.replace("http://", "ws://", 1)
        proxy = TestServer(self.module.create_app(), host="127.0.0.1")
        await proxy.start_server()
        self.servers.append(proxy)
        return proxy

    async def test_websocket_bidirectional_raw_capture_and_html_escaping(self):
        seen = {}

        async def upstream(request):
            seen["path"] = request.path_qs
            seen["authorization"] = request.headers.get("Authorization")
            seen["dropped_header"] = request.headers.get("X-Only-This-Hop")
            websocket = web.WebSocketResponse(protocols=("capture-test",))
            await websocket.prepare(request)
            async for message in websocket:
                if message.type == WSMsgType.TEXT:
                    await websocket.send_str(message.data)
                elif message.type == WSMsgType.BINARY:
                    await websocket.send_bytes(message.data)
            return websocket

        proxy = await self.start_proxy(upstream)
        raw = ' { "type": "test", "text": "<script>& synthetic", "access_token": "synthetic-body-value" } '
        websocket = await self.client.ws_connect(
            proxy.make_url("/backend-api/codex/responses?test=yes"),
            protocols=("capture-test",),
            headers={"Authorization": "Bearer synthetic-header-value", "X-Only-This-Hop": "drop-me",
                     "Connection": "Upgrade, X-Only-This-Hop"},
        )
        self.assertEqual(websocket.protocol, "capture-test")
        await websocket.send_str(raw)
        self.assertEqual((await websocket.receive(timeout=3)).data, raw)
        await websocket.send_bytes(b"\x00\x01synthetic")
        self.assertEqual((await websocket.receive(timeout=3)).data, b"\x00\x01synthetic")
        await websocket.close()
        # Close the server to join outstanding handlers before reading final summaries.
        await proxy.close()
        self.assertEqual(seen["path"], "/backend-api/codex/responses?test=yes")
        self.assertEqual(seen["authorization"], "Bearer synthetic-header-value")
        self.assertIsNone(seen["dropped_header"])
        records = [json.loads(line) for line in self.module.RAW_TIMELINE_LOG.read_text().splitlines()]
        self.assertEqual([r["direction"] for r in records], ["CODEX -> OPENAI", "OPENAI -> CODEX"])
        self.assertEqual([r["payload"] for r in records], [raw, raw])
        html = self.module.HTML_LOG.read_text()
        self.assertIn("Codex Proxy V4", html)
        self.assertIn('class="green"', html)
        self.assertIn('class="cyan"', html)
        self.assertIn("&lt;script&gt;&amp; synthetic", html)
        self.assertNotIn("<script>", html)
        self.assertNotIn("synthetic-header-value", html)
        self.assertIn("synthetic-body-value", html)  # Raw-body capture is intentional.
        summary = json.loads(next(self.module.META_DIR.glob("*_summary.json")).read_text())
        self.assertEqual((summary["c2o_frames"], summary["o2c_frames"]), (1, 1))
        self.assertEqual((summary["c2o_binary_frames"], summary["o2c_binary_frames"]), (1, 1))

    async def test_http_streaming_and_repeated_response_headers(self):
        release_tail = asyncio.Event()
        seen = {}

        async def upstream(request):
            seen["method"] = request.method
            seen["body"] = await request.read()
            seen["authorization"] = request.headers.get("Authorization")
            seen["dropped_header"] = request.headers.get("X-Only-This-Hop")
            response = web.StreamResponse(status=201, headers=[
                ("Content-Type", "text/event-stream"),
                ("Set-Cookie", "one=1"), ("Set-Cookie", "two=2"),
                ("Connection", "X-Upstream-Only"), ("X-Upstream-Only", "drop-me"),
            ])
            await response.prepare(request)
            await response.write(b"data: first\n\n")
            await asyncio.wait_for(release_tail.wait(), 3)
            await response.write(b"data: second\n\n")
            await response.write_eof()
            return response

        proxy = await self.start_proxy(upstream)
        async with self.client.post(proxy.make_url("/stream"), data=b"synthetic request", headers={
            "Authorization": "Bearer synthetic-header-value",
            "Connection": "X-Only-This-Hop", "X-Only-This-Hop": "drop-me",
        }) as response:
            self.assertEqual(response.status, 201)
            self.assertEqual(response.headers.getall("Set-Cookie"), ["one=1", "two=2"])
            self.assertNotIn("X-Upstream-Only", response.headers)
            first = await asyncio.wait_for(response.content.readexactly(len(b"data: first\n\n")), 3)
            self.assertEqual(first, b"data: first\n\n")
            release_tail.set()
            self.assertEqual(await asyncio.wait_for(response.read(), 3), b"data: second\n\n")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["body"], b"synthetic request")
        self.assertEqual(seen["authorization"], "Bearer synthetic-header-value")
        self.assertIsNone(seen["dropped_header"])

    async def test_failed_handshake_keeps_status_without_logging_auth_headers(self):
        async def upstream(request):
            return web.Response(status=403, text="synthetic rejection")

        proxy = await self.start_proxy(upstream)
        with self.assertRaises(WSServerHandshakeError) as caught:
            await self.client.ws_connect(proxy.make_url("/reject"), headers={
                "Authorization": "Bearer synthetic-never-log-header",
            })
        self.assertEqual(caught.exception.status, 403)
        event_log = self.module.EVENT_LOG.read_text()
        self.assertIn("status=403", event_log)
        self.assertNotIn("synthetic-never-log-header", event_log)


if __name__ == "__main__":
    unittest.main()
