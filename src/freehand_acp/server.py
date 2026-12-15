"""Full-featured ACP v1 JSON-RPC stdio server for Microsoft FreeHand.

Designed for T3 Code, Zed, and other ACP v1 hosts:
- ``initialize``, ``authenticate``, ``session/new``, ``session/list``,
  ``session/load``, ``session/resume``, ``session/close``,
  ``session/set_config_option``, ``session/set_model``,
  ``session/prompt``, and ``session/cancel``.
- Model, reasoning effort (``thought_level``), and context compaction selectors
  via ACP ``configOptions``.
- Streaming assistant text, reasoning thoughts, live ``bash`` tool calls &
  incremental command output, session titles, usage/context updates, and
  built-in slash commands.
- Cross-platform stdio framing (works natively on Windows, macOS, and Linux).
"""
from __future__ import annotations

import base64
import binascii
import contextlib
from datetime import datetime, timezone
import json
import os
import queue
import re
import shutil
import signal
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from freehand_acp import AGENT_NAME, AGENT_TITLE, __version__
from freehand_acp.compat import apply_runtime_compat

apply_runtime_compat()

from freehand import control, mcp, session  # noqa: E402
from freehand.runtime.agent import image_part  # noqa: E402
from freehand_acp.catalog import (  # noqa: E402
    COMPACTION_CONFIG_ID,
    MODEL_CONFIG_ID,
    REASONING_CONFIG_ID,
    apply_model_route,
    build_config_options,
    collect_routes,
    find_route,
    resolve_efforts_for_model,
)
from freehand_acp.mcp_broker import (  # noqa: E402
    SessionMcpBroker,
    known_servers,
    validate_mcp_servers,
)

MAX_BYTES = 16 * 1024 * 1024
SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")

BUILTIN_COMMANDS: list[dict[str, Any]] = [
    {"name": "status", "description": "Show current Freehand model, reasoning effort, context usage, and cost"},
    {"name": "compact", "description": "Summarize older transcript items to free context space"},
    {"name": "undo", "description": "Restore working-tree files modified since the last turn"},
    {"name": "context", "description": "Show transcript item count and context token usage"},
    {"name": "models", "description": "List models configured for Freehand"},
    {"name": "help", "description": "Show available Freehand ACP commands"},
]


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _req_string(obj: dict[str, Any], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise RpcError(-32602, f"{key} must be a nonempty string.")
    return value


def _parse_prompt_blocks(blocks: Any) -> tuple[str, list[tuple[str, bytes]]]:
    if not isinstance(blocks, list) or not blocks:
        raise RpcError(-32602, "prompt must be a nonempty list of content blocks.")
    texts: list[str] = []
    images: list[tuple[str, bytes]] = []
    for block in blocks:
        if not isinstance(block, dict):
            raise RpcError(-32602, "Content blocks must be objects.")
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if not isinstance(text, str):
                raise RpcError(-32602, "Text content must be a string.")
            texts.append(text)
        elif kind == "resource_link":
            texts.append(f"{_req_string(block, 'name')}: {_req_string(block, 'uri')}")
        elif kind in ("image", "resource"):
            resource = block if kind == "image" else block.get("resource")
            if not isinstance(resource, dict):
                raise RpcError(-32602, "resource must be an object.")
            label = "image" if kind == "image" else _req_string(resource, "uri")
            if kind == "resource" and isinstance(resource.get("text"), str):
                texts.append(f"{label}:\n{resource['text']}")
                continue
            try:
                data = base64.b64decode(
                    _req_string(resource, "data" if kind == "image" else "blob"),
                    validate=True,
                )
            except (ValueError, binascii.Error):
                raise RpcError(-32602, "Invalid base64 content.") from None
            mime = resource.get("mimeType", "")
            if isinstance(mime, str) and mime.startswith("image/"):
                part = image_part(data)
                if not part or not part["image_url"].startswith(f"data:{mime};"):
                    raise RpcError(-32602, "Unsupported image format or mismatched MIME type.")
                images.append((label, data))
            elif kind == "resource":
                try:
                    texts.append(f"{label}:\n{data.decode('utf-8')}")
                except UnicodeDecodeError:
                    raise RpcError(-32602, "Binary resources other than images are not supported.") from None
            else:
                raise RpcError(-32602, "Image content requires a supported image MIME type.")
        else:
            raise RpcError(-32602, f"Unsupported prompt content type: {kind}")

    text = "\n\n".join(texts)
    if len(images) > control.IMAGES_MAX or not (text.strip() or images):
        raise RpcError(-32602, "The prompt is empty or contains too many images (maximum 8).")
    return text, images


def _tool_title(name: str, args: dict[str, Any]) -> str:
    desc = args.get("description")
    if isinstance(desc, str) and desc.strip():
        return " ".join(desc.split())[:140]
    if name == "bash":
        cmd = str(args.get("command") or "")
        for line in cmd.splitlines():
            stripped = line.strip()
            if stripped:
                return stripped[:140]
    return name


class AcpConversation:
    """Bridges one FreeHand Controller to ACP session/update notifications."""

    def __init__(
        self,
        ctl: control.Controller,
        broker: SessionMcpBroker,
        write: Callable[[dict[str, Any]], None],
        *,
        created_fresh: bool = False,
    ) -> None:
        self.ctl = ctl
        self.broker = broker
        self.write = write
        self.created_fresh = created_fresh
        self.lock = threading.RLock()
        self.active = False
        self.cancelled = False
        self.cancel_done = threading.Event()
        self.cancel_done.set()
        self.status = "error"
        self.error_summary = ""
        self.not_sent = False
        self.tool_id: str | None = None
        self.tool_output = ""
        self.finished: threading.Thread | None = None
        ctl.listeners.append(self.on_event)

    @property
    def session_id(self) -> str:
        return self.ctl.dir.name

    def emit_update(self, **update: Any) -> None:
        self.write({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": self.session_id, "update": update},
        })

    def emit_text(self, kind: str, text: str) -> None:
        if text:
            self.emit_update(sessionUpdate=kind, content={"type": "text", "text": text})

    def emit_commands(self) -> None:
        self.emit_update(sessionUpdate="available_commands_update", availableCommands=BUILTIN_COMMANDS)

    def emit_config_options(self) -> list[dict[str, Any]]:
        opts = build_config_options(self.ctl.agent.cfg)
        self.emit_update(sessionUpdate="config_option_update", configOptions=opts)
        return opts

    def emit_usage(self) -> None:
        meta = self.ctl.agent.meta
        cfg = self.ctl.agent.cfg
        size = int(cfg.get("context_window") or 0)
        used = int(meta.get("last_context_tokens") or 0)
        if size <= 0 and used <= 0:
            return
        payload: dict[str, Any] = {
            "sessionUpdate": "usage_update",
            "used": used,
            "size": size if size > 0 else max(used, 128000),
        }
        cost_usd = meta.get("cost_usd")
        if meta.get("cost_known", False) and isinstance(cost_usd, (int, float)) and cost_usd > 0:
            payload["cost"] = {"amount": round(float(cost_usd), 6), "currency": "USD"}
        self.emit_update(**payload)

    def emit_title(self, title: str) -> None:
        if title:
            self.emit_update(
                sessionUpdate="session_info_update",
                title=title,
                updatedAt=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )

    def _start_tool(self, event: dict[str, Any]) -> None:
        self.tool_id = uuid.uuid4().hex
        self.tool_output = ""
        args = event.get("args") if isinstance(event.get("args"), dict) else {}
        name = str(event.get("name") or "tool")
        self.emit_update(
            sessionUpdate="tool_call",
            toolCallId=self.tool_id,
            title=_tool_title(name, args),
            kind="execute" if name == "bash" else "other",
            status="in_progress",
            rawInput=args,
        )

    def _update_tool(self, text: str, status: str, *, raw_output: dict[str, Any] | None = None) -> None:
        if not self.tool_id:
            return
        payload: dict[str, Any] = {
            "sessionUpdate": "tool_call_update",
            "toolCallId": self.tool_id,
            "status": status,
            "content": [{"type": "content", "content": {"type": "text", "text": text}}],
        }
        if raw_output is not None:
            payload["rawOutput"] = raw_output
        self.emit_update(**payload)

    def on_event(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "title":
            self.emit_title(str(event.get("title") or ""))
            return
        with self.lock:
            if not self.active:
                return
            if kind == "text":
                self.emit_text("agent_message_chunk", str(event.get("delta") or ""))
            elif kind == "reasoning":
                self.emit_text("agent_thought_chunk", str(event.get("delta") or ""))
            elif kind in ("retry", "transport_fallback"):
                reason = str(event.get("reason") or event.get("message") or "retrying request")
                self.emit_text("agent_thought_chunk", f"\n[{reason}]\n")
            elif kind == "compaction":
                note = str(event.get("note") or "Context compacted.")
                self.emit_text("agent_thought_chunk", f"\n[{note}]\n")
                self.emit_usage()
            elif kind == "tool_start":
                self._start_tool(event)
            elif kind == "tool_output" and self.tool_id:
                self.tool_output = (self.tool_output + str(event.get("delta") or ""))[: control.OUTPUT_MAX]
                self._update_tool(self.tool_output, "in_progress")
            elif kind == "tool_end":
                out_text = str(event.get("output") or "")
                ok = bool(event.get("ok"))
                self._update_tool(
                    out_text,
                    "completed" if ok else "failed",
                    raw_output={"output": out_text, "status": str(event.get("status") or ""), "ok": ok},
                )
                self.tool_id = None
            elif kind == "turn_end":
                self.status = str(event.get("status") or "error")
                self.error_summary = str(event.get("summary") or "")
                self.not_sent = self.status == "error" and bool(event.get("not_sent"))
                if self.status not in ("replied", "interrupted", "error") and self.error_summary:
                    self.emit_text("agent_message_chunk", self.error_summary)

    def _try_slash_command(self, text: str) -> str | None:
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None
        parts = stripped.split(None, 1)
        cmd = parts[0].lower()
        if cmd == "/help":
            lines = ["**Freehand ACP commands:**"]
            for entry in BUILTIN_COMMANDS:
                lines.append(f"- `/{entry['name']}` — {entry['description']}")
            return "\n".join(lines)
        if cmd == "/status":
            st = self.ctl.state()
            ctx_tok = st.get("context_tokens") or 0
            ctx_win = st.get("context_window") or "unknown"
            cost = st.get("cost") or "$0.00"
            return (
                f"**Model:** `{st.get('model')}` (`{st.get('provider')}`)\n"
                f"**Reasoning effort:** `{st.get('reasoning_effort')}`\n"
                f"**Context:** {ctx_tok:,} / {ctx_win if isinstance(ctx_win, str) else f'{ctx_win:,}'} tokens\n"
                f"**Cost:** {cost}\n"
                f"**Working directory:** `{st.get('cwd')}`\n"
                f"**Session ID:** `{st.get('id')}`"
            )
        if cmd == "/context":
            ctx = self.ctl.context()
            win = ctx.get("window") or "unknown"
            return (
                f"**Transcript items:** {len(ctx.get('items') or [])}\n"
                f"**Tokens:** {int(ctx.get('tokens') or 0):,} / "
                f"{win if isinstance(win, str) else f'{int(win):,}'}\n"
                f"**Transcript path:** `{ctx.get('path')}`"
            )
        if cmd == "/models":
            routes, _ = collect_routes(self.ctl.agent.cfg)
            cur = str(self.ctl.agent.cfg.get("model") or "")
            lines = [f"**Configured Freehand models ({len(routes)}):**"]
            for r in routes:
                mark = " *(current)*" if r.model_id == cur else ""
                efforts = ", ".join(r.reasoning_levels) if r.reasoning_levels else "default"
                lines.append(f"- `{r.model_id}` — {r.label} [{efforts}]{mark}")
            return "\n".join(lines)
        if cmd == "/compact":
            ok = self.ctl.agent.compact_context(force=True)
            self.emit_usage()
            return "Context compacted successfully." if ok else "Nothing to compact (transcript is already small or cannot be reduced)."
        if cmd == "/undo":
            try:
                res = self.ctl.undo()
            except control.ControlError as exc:
                return f"Undo unavailable: {exc}"
            files = res.get("files") or []
            if not files:
                return "No file changes were reverted."
            listing = "\n".join(f"- `{f['status']}` `{f['path']}`" for f in files[:30])
            return f"Restored {len(files)} file(s):\n{listing}"
        return None

    def prompt(self, rid: Any, blocks: Any, finish: Callable[[Any, dict[str, Any]], None]) -> None:
        text, images = _parse_prompt_blocks(blocks)
        if not images:
            slash_reply = self._try_slash_command(text)
            if slash_reply is not None:
                self.emit_text("agent_message_chunk", slash_reply)
                finish(rid, {"result": {"stopReason": "end_turn"}})
                return

        with self.lock:
            if self.active:
                raise RpcError(-32000, "A prompt is already running in this session.")
            cred_problem = session.credentials_problem(self.ctl.agent.cfg)
            if cred_problem:
                raise RpcError(-32000, f"Authentication required: {cred_problem}")
            self.active = True
            self.cancelled = False
            self.status = "error"
            self.error_summary = ""
            self.not_sent = False

        try:
            self.ctl.send(text, images)
        except Exception as exc:
            with self.lock:
                self.active = False
            raise RpcError(-32000, str(exc)) from None

        def wait() -> None:
            if self.ctl.worker is not None:
                self.ctl.worker.join()
            while True:
                self.cancel_done.wait()
                with self.lock:
                    if not self.cancel_done.is_set():
                        continue
                    if self.tool_id:
                        self._update_tool(self.tool_output, "failed")
                        self.tool_id = None
                    self.emit_usage()
                    reasons = {
                        "replied": "end_turn",
                        "done": "end_turn",
                        "stopped_refusal": "refusal",
                        "stopped_max_turns": "max_turn_requests",
                        "context_full": "max_tokens",
                    }
                    if self.not_sent:
                        reply: dict[str, Any] = {
                            "error": {
                                "code": -32000,
                                "message": "Session is running in another Freehand process; the prompt was not sent.",
                            }
                        }
                    elif self.cancelled or self.status == "interrupted":
                        reply = {"result": {"stopReason": "cancelled"}}
                    elif self.status in reasons:
                        reply = {"result": {"stopReason": reasons[self.status]}}
                    else:
                        detail = self.error_summary.strip()[:500] if self.error_summary else ""
                        msg = detail or "The Freehand turn failed or reached a usage limit."
                        reply = {"error": {"code": -32603, "message": msg}}
                    self.active = False
                    finish(rid, reply)
                    return

        self.finished = threading.Thread(target=wait, name="freehand-acp-prompt", daemon=True)
        self.finished.start()

    def cancel(self) -> None:
        with self.lock:
            if not self.active:
                return
            self.cancelled = True
            self.cancel_done.clear()
        try:
            self.ctl.interrupt()
            self.broker.cancel()
        finally:
            self.cancel_done.set()

    def set_config_option(self, config_id: str, value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, str) or not value:
            raise RpcError(-32602, f"Configuration option '{config_id}' requires a nonempty string value.")
        with self.lock:
            if self.active:
                raise RpcError(-32000, "Cannot change configuration while a prompt is running.")
            if config_id == MODEL_CONFIG_ID:
                routes, _ = collect_routes(self.ctl.agent.cfg)
                route = find_route(routes, value)
                if route is None:
                    raise RpcError(-32602, f"Unknown model selection: {value}")
                try:
                    apply_model_route(self.ctl, route)
                except ValueError as exc:
                    raise RpcError(-32602, str(exc)) from None
            elif config_id == REASONING_CONFIG_ID:
                clean = "none" if value.strip().lower() == "off" else value.strip().lower()
                cur_model = str(self.ctl.agent.cfg.get("model") or "")
                offered = resolve_efforts_for_model(self.ctl.agent.cfg, cur_model)
                if offered and clean not in offered:
                    raise RpcError(-32602, f"Unsupported reasoning effort '{value}' for {cur_model}; offered: {', '.join(offered)}")
                session_cfg_path = self.ctl.dir / "config.json"
                disk_cfg = json.loads(session_cfg_path.read_text(encoding="utf-8"))
                disk_cfg["reasoning_effort"] = clean
                session._atomic_write_json(session_cfg_path, disk_cfg)
                self.ctl.agent.cfg["reasoning_effort"] = clean
            elif config_id == COMPACTION_CONFIG_ID:
                if value not in ("model-managed", "auto"):
                    raise RpcError(-32602, "compaction must be 'model-managed' or 'auto'.")
                comp_cfg = dict(self.ctl.agent.cfg.get("compaction") or {})
                comp_cfg["enabled"] = value == "auto"
                try:
                    self.ctl.configure("compaction", comp_cfg)
                except control.ControlError as exc:
                    raise RpcError(-32602, str(exc)) from None
            else:
                raise RpcError(-32602, f"Unknown session configuration option: {config_id}")
        return self.emit_config_options()

    def replay(self) -> None:
        for event in control.history(self.ctl.dir):
            kind = event.get("type")
            if kind in ("user", "assistant", "thought"):
                mapping = {
                    "user": "user_message_chunk",
                    "assistant": "agent_message_chunk",
                    "thought": "agent_thought_chunk",
                }
                self.emit_text(mapping[kind], str(event.get("text") or ""))
                for name in event.get("pictures", []):
                    try:
                        data, mime = self.ctl.image_file(str(self.ctl.dir / "images" / name))
                    except Exception:
                        continue
                    self.emit_update(
                        sessionUpdate="user_message_chunk",
                        content={
                            "type": "image",
                            "mimeType": mime,
                            "data": base64.b64encode(data).decode("ascii"),
                        },
                    )
            elif kind == "tool":
                self._start_tool(event)
                ok = bool(event.get("ok"))
                self._update_tool(
                    str(event.get("output") or ""),
                    "completed" if ok else "failed",
                    raw_output={"output": str(event.get("output") or ""), "ok": ok},
                )
                self.tool_id = None

    def close(self) -> None:
        self.cancel()
        self.ctl.closed = True
        self.ctl.suggestions.cancel()
        if self.ctl.tail:
            self.ctl.tail.set()
        if self.finished:
            self.finished.join(timeout=10)
        self.broker.close()
        with contextlib.suppress(ValueError):
            self.ctl.listeners.remove(self.on_event)
        # Clean up empty probe sessions (e.g. T3 Code provider model discovery probes).
        if self.created_fresh and not self.ctl.agent.meta.get("turn") and not self.ctl.messages():
            shutil.rmtree(self.ctl.dir, ignore_errors=True)


class FreehandAcpServer:
    """JSON-RPC 2.0 ACP v1 dispatcher over stdin/stdout."""

    def __init__(
        self,
        write: Callable[[dict[str, Any]], None],
        overrides: dict[str, Any] | None = None,
    ) -> None:
        self.write = write
        self.overrides = overrides or {}
        self.initialized = False
        self.sessions: dict[str, AcpConversation] = {}
        self.pending: set[Any] = set()
        self.lock = threading.Lock()

    def finish(self, rid: Any, reply: dict[str, Any]) -> None:
        with self.lock:
            self.write({"jsonrpc": "2.0", "id": rid, **reply})
            self.pending.discard(rid)

    def receive(self, raw: bytes) -> None:
        if not raw.strip():
            return
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if (
            not isinstance(msg, dict)
            or msg.get("jsonrpc") != "2.0"
            or not isinstance(msg.get("method"), str)
            or ("id" in msg and type(msg["id"]) not in (int, str, type(None)))
        ):
            self.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
            return
        method, rid = msg["method"], msg.get("id")
        notification = "id" not in msg
        if notification and method != "session/cancel":
            return
        if not notification:
            with self.lock:
                if rid in self.pending:
                    self.write({
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Duplicate outstanding request id"},
                    })
                    return
                self.pending.add(rid)
        post_notify: Callable[[], None] | None = None
        try:
            params = msg.get("params", {})
            if params is None:
                params = {}
            if not isinstance(params, dict):
                raise RpcError(-32602, "params must be an object.")
            result = self.dispatch(method, params, rid)
            if method == "session/prompt":
                return
            if method == "session/new" and isinstance(result, dict):
                sid = result.get("sessionId")
                conv = self.sessions.get(sid) if isinstance(sid, str) else None
                if conv is not None:
                    post_notify = conv.emit_commands
            reply: dict[str, Any] = {"result": result}
        except RpcError as exc:
            reply = {"error": {"code": exc.code, "message": exc.message}}
        except ValueError as exc:
            reply = {"error": {"code": -32602, "message": str(exc)[:300] or "Invalid parameters."}}
        except control.ControlError as exc:
            reply = {"error": {"code": -32000, "message": str(exc)[:300] or "Session is busy or unavailable."}}
        except Exception as exc:
            # Never echo raw provider errors or MCP specs which could carry credentials.
            reply = {"error": {"code": -32603, "message": f"Freehand ACP error ({type(exc).__name__})."}}
        if not notification:
            self.finish(rid, reply)
        if post_notify is not None:
            post_notify()

    def dispatch(self, method: str, params: dict[str, Any], rid: Any) -> dict[str, Any]:
        if method == "initialize":
            if self.initialized:
                raise RpcError(-32600, "Already initialized.")
            proto = params.get("protocolVersion")
            if type(proto) is not int or proto < 1:
                raise RpcError(-32602, "protocolVersion must be a positive integer.")
            if not isinstance(params.get("clientCapabilities", {}), dict):
                raise RpcError(-32602, "clientCapabilities must be an object.")
            self.initialized = True
            return {
                "protocolVersion": 1,
                "agentInfo": {
                    "name": AGENT_NAME,
                    "title": AGENT_TITLE,
                    "version": __version__,
                },
                "agentCapabilities": {
                    "loadSession": True,
                    "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
                    "mcpCapabilities": {"http": True, "sse": False},
                    "sessionCapabilities": {
                        "list": {},
                        "resume": {},
                        "close": {},
                    },
                },
                "authMethods": [],
            }

        if not self.initialized:
            raise RpcError(-32600, "Initialize the connection first.")

        if method == "authenticate":
            return {}
        if method == "session/new":
            return self._open_session(params, mode="new")
        if method == "session/load":
            return self._open_session(params, mode="load")
        if method == "session/resume":
            return self._open_session(params, mode="resume")
        if method == "session/list":
            return self._list_sessions(params)
        if method == "session/close":
            return self._close_session(params)
        if method == "session/set_config_option":
            conv = self._require_session(params)
            config_id = _req_string(params, "configId")
            opts = conv.set_config_option(config_id, params.get("value"))
            return {"configOptions": opts}
        if method == "session/set_model":
            conv = self._require_session(params)
            model_id = _req_string(params, "modelId")
            opts = conv.set_config_option(MODEL_CONFIG_ID, model_id)
            return {"configOptions": opts}
        if method == "session/cancel":
            conv = self._require_session(params)
            conv.cancel()
            return {}
        if method == "session/prompt":
            conv = self._require_session(params)
            conv.prompt(rid, params.get("prompt"), self.finish)
            return {}
        raise RpcError(-32601, f"Method not found: {method}")

    def _require_session(self, params: dict[str, Any]) -> AcpConversation:
        sid = _req_string(params, "sessionId")
        conv = self.sessions.get(sid)
        if conv is None:
            raise RpcError(-32602, f"Unknown sessionId: {sid}")
        return conv

    def _list_sessions(self, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("cursor") is not None:
            raise RpcError(-32602, "session/list cursors are not supported.")
        filter_cwd: Path | None = None
        if params.get("cwd") is not None:
            raw_cwd = _req_string(params, "cwd")
            p = Path(raw_cwd)
            if not p.is_absolute():
                raise RpcError(-32602, "cwd must be an absolute path.")
            filter_cwd = p.resolve()

        items: list[dict[str, Any]] = []
        for s in session.all_sessions():
            s_cwd = s.get("cwd")
            if not isinstance(s_cwd, str) or not s_cwd:
                continue
            if filter_cwd is not None:
                try:
                    if Path(s_cwd).resolve() != filter_cwd:
                        continue
                except OSError:
                    continue
            entry: dict[str, Any] = {
                "sessionId": str(s.get("id") or s["path"].name),
                "cwd": s_cwd,
            }
            title = s.get("title")
            if isinstance(title, str) and title.strip():
                entry["title"] = title.strip()
            updated = s.get("updated")
            if isinstance(updated, (int, float)) and updated > 0:
                entry["updatedAt"] = datetime.fromtimestamp(updated, tz=timezone.utc).isoformat().replace("+00:00", "Z")
            items.append(entry)
        return {"sessions": items}

    def _close_session(self, params: dict[str, Any]) -> dict[str, Any]:
        sid = _req_string(params, "sessionId")
        conv = self.sessions.pop(sid, None)
        if conv is None:
            raise RpcError(-32602, f"Unknown sessionId: {sid}")
        conv.close()
        return {}

    def _open_session(self, params: dict[str, Any], *, mode: str) -> dict[str, Any]:
        load_or_resume = mode in ("load", "resume")
        if len(self.sessions) >= 64 and (not load_or_resume or params.get("sessionId") not in self.sessions):
            raise RpcError(-32001, "Too many open sessions; start another ACP connection.")

        cwd = Path(_req_string(params, "cwd"))
        if not cwd.is_absolute() or not cwd.is_dir():
            raise RpcError(-32602, "cwd must be an existing absolute directory.")
        cwd = cwd.resolve()

        specs = validate_mcp_servers(params.get("mcpServers", []), cwd)

        if load_or_resume:
            sid = _req_string(params, "sessionId")
            if not SESSION_ID_RE.fullmatch(sid):
                raise RpcError(-32602, "Invalid sessionId.")
            directory = session.sessions_dir() / sid
            if directory.is_symlink() or not (directory / "config.json").is_file():
                raise RpcError(-32602, f"Session not found: {sid}")
            config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
            if Path(config["workdir"]).resolve() != cwd:
                raise RpcError(-32602, "cwd does not match the saved session directory.")
            old = self.sessions.get(sid)
            if old:
                if old.active:
                    raise RpcError(-32000, "Cannot load a session while a prompt is running.")
                old.close()
                del self.sessions[sid]
        else:
            directory = session.create(cwd, interactive=True, overrides=self.overrides)

        broker = SessionMcpBroker(directory, specs)
        ctl: control.Controller | None = None
        try:
            ctl = control.Controller(directory, cwd)
            if ctl.locked_elsewhere():
                ctl.closed = True
                raise RpcError(-32000, "Session is running in another Freehand process.")
            known = known_servers(session.load_settings(), directory)
            names = [name for name, spec in known.items() if not spec.get("_acp_removed")]
            ctl.mcp_names = names
            if load_or_resume and not ctl.fresh:
                ctl.mcp_refresh = (
                    "<context>\nMCP connections have been refreshed for this session. "
                    "The current server list replaces the earlier list.\n"
                    + (mcp.note(names, session.own_command() + " mcp") if names else "No MCP servers.")
                    + "\n</context>"
                )
            conv = AcpConversation(ctl, broker, self.write, created_fresh=(mode == "new"))
            if mode == "load":
                conv.replay()
            self.sessions[directory.name] = conv
            config_options = build_config_options(ctl.agent.cfg)
            if load_or_resume:
                conv.emit_commands()
                info = session.info(directory)
                if info.get("title"):
                    conv.emit_title(str(info["title"]))
                conv.emit_usage()
        except Exception:
            if ctl is not None:
                ctl.closed = True
                ctl.suggestions.cancel()
            broker.close()
            if mode == "new":
                shutil.rmtree(directory, ignore_errors=True)
            raise

        if mode == "new":
            return {"sessionId": directory.name, "configOptions": config_options}
        return {"configOptions": config_options}

    def close(self) -> None:
        convs = list(self.sessions.values())
        self.sessions.clear()
        for conv in convs:
            conv.cancel()
        for conv in convs:
            conv.close()


class StdioTransport:
    """Thread-safe newline-delimited JSON writer for Windows, macOS, and Linux pipes."""

    def __init__(self, out_stream: Any = None) -> None:
        self._out = out_stream if out_stream is not None else sys.stdout.buffer
        self._queue: queue.Queue[bytes] = queue.Queue(maxsize=256)
        self.stopped = threading.Event()
        self.done = threading.Event()
        self._thread = threading.Thread(target=self._writer_loop, name="freehand-acp-stdout", daemon=True)
        self._thread.start()

    def send(self, msg: dict[str, Any]) -> None:
        if self.stopped.is_set():
            return
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        while not self.stopped.is_set():
            try:
                self._queue.put(data, timeout=0.1)
                return
            except queue.Full:
                continue

    def _writer_loop(self) -> None:
        try:
            while not self.stopped.is_set():
                try:
                    data = self._queue.get(timeout=0.1)
                except queue.Empty:
                    if self.done.is_set():
                        return
                    continue
                self._out.write(data)
                self._out.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass
        finally:
            self.stopped.set()

    def close(self) -> None:
        self.done.set()
        self._thread.join(timeout=5.0)


def _detach_acp_stdio() -> tuple[Any, Any]:
    """Detach private non-inheritable FDs for ACP stdin/stdout.

    Redirecting FD 0 -> devnull and FD 1 -> stderr prevents two fatal classes of
    stdio ACP bugs:
    1. On Windows, a synchronous ReadFile on an inherited stdin pipe deadlocks
       any child process (e.g. git snapshots) whose CRT queries stdin at startup.
    2. Any stray stdout write or child process inheriting FD 1 would corrupt
       JSON-RPC framing or keep the stdout pipe open after exit.
    """
    in_fd = os.dup(0)
    out_fd = os.dup(1)
    os.set_inheritable(in_fd, False)
    os.set_inheritable(out_fd, False)

    devnull_fd = os.open(os.devnull, os.O_RDWR)
    try:
        os.dup2(devnull_fd, 0)
        os.dup2(2, 1)
    finally:
        os.close(devnull_fd)

    in_stream = os.fdopen(in_fd, "rb")
    out_stream = os.fdopen(out_fd, "wb")
    return in_stream, out_stream


def run_stdio(overrides: dict[str, Any] | None = None) -> int:
    """Run the ACP v1 JSON-RPC server on stdin/stdout until EOF or SIGTERM."""
    stdin_buf, stdout_buf = _detach_acp_stdio()
    wire = StdioTransport(out_stream=stdout_buf)
    server = FreehandAcpServer(wire.send, overrides=overrides)

    previous_sigterm = None
    if hasattr(signal, "SIGTERM"):
        previous_sigterm = signal.getsignal(signal.SIGTERM)

        def _stop(*_: Any) -> None:
            raise KeyboardInterrupt

        with contextlib.suppress(ValueError, OSError):
            signal.signal(signal.SIGTERM, _stop)

    try:
        while not wire.stopped.is_set():
            raw = stdin_buf.readline(MAX_BYTES + 1)
            if not raw:
                break
            if len(raw) > MAX_BYTES:
                wire.send({
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "ACP message exceeds 16 MiB."},
                })
                break
            server.receive(raw.rstrip(b"\r\n"))
    except (KeyboardInterrupt, BrokenPipeError, OSError):
        pass
    finally:
        with contextlib.suppress(KeyboardInterrupt):
            server.close()
        wire.close()
        with contextlib.suppress(OSError):
            stdin_buf.close()
        with contextlib.suppress(OSError):
            stdout_buf.close()
        if previous_sigterm is not None and hasattr(signal, "SIGTERM"):
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGTERM, previous_sigterm)
    return 0
