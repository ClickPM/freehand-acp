"""End-to-end subprocess tests for the freehand-acp ACP v1 stdio server."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from freehand_acp.sync import write_freehand_models


class _MockGateway:
    """Local streaming OpenAI Chat Completions server for real end-to-end ACP tests."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                outer.requests.append(body)
                messages = body.get("messages") or []
                has_tool_result = any(m.get("role") == "tool" for m in messages)

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()

                def send_chunk(obj: dict[str, Any]) -> None:
                    self.wfile.write(f"data: {json.dumps(obj)}\n\n".encode("utf-8"))
                    self.wfile.flush()

                model = body.get("model", "test-model")
                if not has_tool_result:
                    # Step 1: emit reasoning + invoke bash tool.
                    send_chunk({
                        "id": "chatcmpl-1",
                        "model": model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "Checking pwd via bash."}, "finish_reason": None}],
                    })
                    args_json = json.dumps({"command": "echo freehand_e2e_ok", "description": "Print e2e marker"})
                    send_chunk({
                        "id": "chatcmpl-1",
                        "model": model,
                        "choices": [{
                            "index": 0,
                            "delta": {
                                "tool_calls": [{
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "bash", "arguments": args_json},
                                }]
                            },
                            "finish_reason": None,
                        }],
                    })
                    send_chunk({
                        "id": "chatcmpl-1",
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 35},
                    })
                else:
                    # Step 2: inspect tool result and respond with final assistant text.
                    tool_text = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "tool"), "")
                    ok_marker = "freehand_e2e_ok" in str(tool_text)
                    reply = "Verified: freehand_e2e_ok" if ok_marker else f"Unexpected tool output: {tool_text}"
                    send_chunk({
                        "id": "chatcmpl-2",
                        "model": model,
                        "choices": [{"index": 0, "delta": {"role": "assistant", "content": reply}, "finish_reason": None}],
                    })
                    send_chunk({
                        "id": "chatcmpl-2",
                        "model": model,
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 240, "completion_tokens": 18},
                    })
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class _AcpClient:
    def __init__(self, env: dict[str, str]) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "freehand_acp.cli", "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self._next_id = 1
        self.notifications: list[dict[str, Any]] = []

    def call(self, method: str, params: dict[str, Any], timeout: float = 20.0) -> dict[str, Any]:
        rid = self._next_id
        self._next_id += 1
        assert self.proc.stdin is not None and self.proc.stdout is not None
        frame = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n"
        self.proc.stdin.write(frame.encode("utf-8"))
        self.proc.stdin.flush()

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            raw = self.proc.stdout.readline()
            if not raw:
                stderr = self.proc.stderr.read().decode("utf-8", "replace") if self.proc.stderr else ""
                raise AssertionError(f"ACP server exited unexpectedly. stderr:\n{stderr}")
            msg = json.loads(raw.decode("utf-8"))
            if "id" not in msg:
                self.notifications.append(msg)
                continue
            if msg["id"] == rid:
                return msg
        raise TimeoutError(f"Timed out waiting for response to {method}")

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


def test_full_acp_lifecycle_with_mock_gateway_and_bash(tmp_path: Path, monkeypatch: Any) -> None:
    fh_home = tmp_path / "freehand-home"
    workdir = tmp_path / "project"
    workdir.mkdir()
    monkeypatch.setenv("FREEHAND_HOME", str(fh_home))

    gw = _MockGateway()
    try:
        write_freehand_models(
            connection_id="magpie",
            connection_name="Magpie",
            api_base=gw.base_url,
            api_key_env="TEST_GW_KEY",
            api_key="sk-test-1234567890",
            models=[
                {
                    "id": "auto/gpt-6.3-astra",
                    "name": "GPT-6.3 Astra",
                    "context_window": 1050000,
                    "max_output_tokens": 128000,
                    "input_modalities": ["text", "image"],
                    "reasoning": True,
                    "reasoning_levels": ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
                },
                {
                    "id": "yzrs/step-5",
                    "name": "Step 5",
                    "context_window": 1000000,
                    "max_output_tokens": 65536,
                    "input_modalities": ["text", "image"],
                    "reasoning": True,
                    "reasoning_levels": ["low", "medium", "high", "xhigh", "max"],
                },
                {
                    "id": "codex/gpt-6.3-astra",
                    "name": "GPT-6.3 Astra",
                    "context_window": 272000,
                    "max_output_tokens": 128000,
                    "input_modalities": ["text", "image"],
                    "reasoning": True,
                    "reasoning_levels": ["low", "high", "ultra"],
                },
            ],
            default_model="auto/gpt-6.3-astra",
        )

        env = {**os.environ, "FREEHAND_HOME": str(fh_home)}
        client = _AcpClient(env)
        try:
            init = client.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
            assert "result" in init
            res = init["result"]
            assert res["protocolVersion"] == 1
            assert res["agentInfo"]["name"] == "freehand-acp"
            assert res["agentCapabilities"]["loadSession"] is True
            assert "list" in res["agentCapabilities"]["sessionCapabilities"]
            assert "resume" in res["agentCapabilities"]["sessionCapabilities"]
            assert "close" in res["agentCapabilities"]["sessionCapabilities"]

            # 1. Probe session that gets closed without turns should be cleaned up automatically.
            probe = client.call("session/new", {"cwd": str(workdir), "mcpServers": []})
            probe_sid = probe["result"]["sessionId"]
            assert (fh_home / "sessions" / probe_sid).is_dir()
            closed_probe = client.call("session/close", {"sessionId": probe_sid})
            assert "result" in closed_probe
            assert not (fh_home / "sessions" / probe_sid).exists()

            # 2. Main session: verify configOptions, disambiguated model labels, and effort switching.
            created = client.call("session/new", {"cwd": str(workdir), "mcpServers": []})
            sid = created["result"]["sessionId"]
            opts = {o["id"]: o for o in created["result"]["configOptions"]}
            assert "model" in opts and opts["model"]["category"] == "model"
            assert "reasoning_effort" in opts and opts["reasoning_effort"]["category"] == "thought_level"
            assert "compaction" in opts

            model_labels = {o["value"]: o["name"] for o in opts["model"]["options"]}
            assert model_labels["auto/gpt-6.3-astra"] == "GPT-6.3 Astra (auto)"
            assert model_labels["codex/gpt-6.3-astra"] == "GPT-6.3 Astra (codex)"
            assert model_labels["yzrs/step-5"] == "Step 5"

            # Extended levels (ultra, persistent) must be preserved.
            effort_vals = [o["value"] for o in opts["reasoning_effort"]["options"]]
            assert "ultra" in effort_vals and "persistent" in effort_vals

            # Switch to yzrs/step-5 and set effort to max (verify gateway reasoning_effort passthrough).
            sw = client.call("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "yzrs/step-5"})
            sw_opts = {o["id"]: o for o in sw["result"]["configOptions"]}
            assert sw_opts["model"]["currentValue"] == "yzrs/step-5"
            assert [o["value"] for o in sw_opts["reasoning_effort"]["options"]] == ["low", "medium", "high", "xhigh", "max"]

            ef = client.call("session/set_config_option", {"sessionId": sid, "configId": "reasoning_effort", "value": "max"})
            assert {o["id"]: o for o in ef["result"]["configOptions"]}["reasoning_effort"]["currentValue"] == "max"

            # 3. Slash command (/status) returns immediately without calling the gateway.
            client.notifications.clear()
            slash = client.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/status"}]})
            assert slash["result"]["stopReason"] == "end_turn"
            assert len(gw.requests) == 0
            assert any(
                n["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
                and "yzrs/step-5" in n["params"]["update"]["content"]["text"]
                for n in client.notifications
            )

            # 4. Real turn executing bash tool + reasoning + final answer + usage update.
            client.notifications.clear()
            turn = client.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "Run marker check"}]})
            assert turn["result"]["stopReason"] == "end_turn"
            assert len(gw.requests) == 2
            # Verify our compat shim sent reasoning_effort="max" for yzrs/step-5!
            assert gw.requests[0].get("reasoning_effort") == "max"

            updates = [n["params"]["update"] for n in client.notifications if n.get("method") == "session/update"]
            kinds = [u["sessionUpdate"] for u in updates]
            assert "agent_thought_chunk" in kinds
            assert "tool_call" in kinds
            assert "tool_call_update" in kinds
            assert "agent_message_chunk" in kinds
            assert "usage_update" in kinds

            assistant_text = "".join(
                u["content"]["text"] for u in updates if u["sessionUpdate"] == "agent_message_chunk"
            )
            assert "Verified: freehand_e2e_ok" in assistant_text

            # 5. session/list finds the session, and close + load replays history.
            listed = client.call("session/list", {"cwd": str(workdir)})
            assert any(s["sessionId"] == sid for s in listed["result"]["sessions"])

            assert "result" in client.call("session/close", {"sessionId": sid})
            client.notifications.clear()
            loaded = client.call("session/load", {"sessionId": sid, "cwd": str(workdir), "mcpServers": []})
            assert "configOptions" in loaded["result"]
            replayed_kinds = [n["params"]["update"]["sessionUpdate"] for n in client.notifications if n.get("method") == "session/update"]
            assert "user_message_chunk" in replayed_kinds
            assert "tool_call" in replayed_kinds
            assert "agent_message_chunk" in replayed_kinds

            # 6. close + resume succeeds without replaying user chunks.
            assert "result" in client.call("session/close", {"sessionId": sid})
            client.notifications.clear()
            resumed = client.call("session/resume", {"sessionId": sid, "cwd": str(workdir), "mcpServers": []})
            assert "configOptions" in resumed["result"]
            resumed_kinds = [n["params"]["update"]["sessionUpdate"] for n in client.notifications if n.get("method") == "session/update"]
            assert "user_message_chunk" not in resumed_kinds
            assert "available_commands_update" in resumed_kinds
        finally:
            client.close()
    finally:
        gw.close()
