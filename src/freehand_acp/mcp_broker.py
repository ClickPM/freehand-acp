"""Cross-platform session-scoped MCP broker for ACP clients.

On POSIX, session MCP requests travel over a private ``AF_UNIX`` socket just like
upstream ``freehand.acp_mcp``.  On Windows (where ``fcntl`` and ``AF_UNIX``
workers are unavailable in upstream ``acp_mcp``), this module serves the same
JSON-lines protocol over an authenticated ``127.0.0.1`` loopback socket and
patches ``freehand.mcp._sock_call`` / ``freehand.acp_mcp`` in-process.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from freehand import mcp, session
from freehand_acp.compat import kill_process_tree

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

MAX_BYTES = 16 * 1024 * 1024
MARKER = ".state/acp-mcp.json"
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
HEADER_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def validate_mcp_servers(raw: Any, cwd: Path) -> dict[str, dict[str, Any]]:
    """Validate ACP ``mcpServers`` list (stdio and Streamable HTTP)."""
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValueError("mcpServers must be a list of at most 64 servers.")
    out: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Each MCP server must be an object.")
        name = item.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ValueError("MCP names must use letters, digits, underscore, dot or hyphen.")
        if name in out:
            raise ValueError(f"Duplicate MCP server name: {name}")
        kind = item.get("type", "stdio")
        if kind == "sse":
            # Legacy SSE is deprecated in ACP v1; skip cleanly rather than aborting session/new.
            continue
        field = "headers" if kind == "http" else "env"
        pairs = item.get(field, [])
        if not isinstance(pairs, list):
            raise ValueError("MCP env/headers must be lists of name/value pairs.")
        values: dict[str, str] = {}
        for pair in pairs:
            if (
                not isinstance(pair, dict)
                or not isinstance(pair.get("name"), str)
                or not pair["name"]
                or not isinstance(pair.get("value"), str)
                or pair["name"] in values
                or "\x00" in pair["name"] + pair["value"]
            ):
                raise ValueError("Invalid MCP env/header pair.")
            if kind == "http" and (
                not HEADER_RE.fullmatch(pair["name"]) or any(c in pair["value"] for c in "\r\n")
            ):
                raise ValueError("Invalid MCP HTTP header.")
            values[pair["name"]] = pair["value"]
        if kind == "http":
            url = item.get("url")
            if not isinstance(url, str):
                raise ValueError("MCP HTTP servers require a URL.")
            try:
                parsed = urlsplit(url)
                valid = (
                    parsed.scheme in ("http", "https")
                    and bool(parsed.hostname)
                    and not parsed.fragment
                    and not parsed.username
                    and not parsed.password
                    and parsed.port != 0
                )
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("MCP URLs must use HTTP(S), without userinfo or fragments.")
            spec: dict[str, Any] = {"url": url, "headers": values}
        elif kind == "stdio":
            command, args = item.get("command"), item.get("args", [])
            if (
                not isinstance(command, str)
                or not command
                or "\x00" in command
                or not isinstance(args, list)
                or any(not isinstance(a, str) or "\x00" in a for a in args)
                or any("=" in key for key in values)
            ):
                raise ValueError("MCP stdio servers require command, args and env.")
            spec = {"command": command, "args": args, "env": values, "cwd": str(cwd)}
        else:
            raise ValueError(f"Unsupported MCP transport: {kind}")
        out[name] = {**spec, "_literal": True}
    return out


def _metadata(directory: Path) -> dict[str, Any]:
    try:
        data = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _binding(directory: Path, *, reconnect: bool = False) -> dict[str, Any] | None:
    try:
        info = _metadata(directory)
        historic = info.get("acp_mcp_names", [])
        if not isinstance(historic, list):
            historic = []
        try:
            data = json.loads((directory / MARKER).read_text(encoding="utf-8"))
        except FileNotFoundError:
            if "acp_mcp_names" not in info:
                return None
            if not reconnect:
                return None
            data = {"names": [], "removed": historic, "socket": ""}
        if not isinstance(data, dict) or not isinstance(data.get("names"), list) or not isinstance(data.get("socket"), str):
            return None
        names = [n for n in data["names"] + data.get("removed", []) + historic if isinstance(n, str)]
        data["removed"] = sorted(set(names) - set(data["names"]))
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def known_servers(settings: dict[str, Any], directory: Path) -> dict[str, dict[str, Any]]:
    """Return global + session-bound MCP servers for *directory*."""
    known = mcp.servers(settings)
    bound = _binding(directory)
    if bound is not None:
        for name in set(bound["names"] + bound.get("removed", [])):
            known[name] = {
                "_acp_socket": bound["socket"],
                "_acp_secret": bound.get("secret", ""),
                "_acp_removed": name not in bound["names"],
            }
    return known


def _tcp_sock_call(endpoint: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    parsed = urlsplit(endpoint)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port
    if not port:
        raise mcp.McpError("Invalid session MCP TCP endpoint.")
    body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    buf = bytearray()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(body)
        sock.shutdown(socket.SHUT_WR)
        while chunk := sock.recv(65536):
            buf.extend(chunk)
    raw = buf.decode("utf-8", "replace").strip()
    if not raw:
        raise mcp.McpError("The session MCP proxy closed without answering.")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise mcp.McpError("The session MCP proxy returned an invalid reply.")
    if data.get("error"):
        raise mcp.McpError(str(data["error"]))
    return data


_SOCK_PATCHED = False


def install_mcp_transport_shim() -> None:
    """Allow ``freehand.mcp._sock_call`` to talk to loopback TCP endpoints on Windows."""
    global _SOCK_PATCHED
    if _SOCK_PATCHED:
        return
    orig_sock_call = mcp._sock_call

    def patched_sock_call(sock_path: Path | str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        target = str(sock_path)
        if target.startswith("tcp://"):
            return _tcp_sock_call(target, payload, timeout)
        return orig_sock_call(Path(target), payload, timeout)

    mcp._sock_call = patched_sock_call  # type: ignore[assignment]
    _SOCK_PATCHED = True


class _Slot:
    def __init__(self, name: str, spec: dict[str, Any]) -> None:
        self.name = name
        self.spec = spec
        self.lock = threading.Lock()
        self.guard = threading.RLock()
        self.proc: subprocess.Popen[bytes] | None = None
        self.active = False
        self.replies: queue.Queue[bytes] = queue.Queue(maxsize=1)

    def stop(self) -> None:
        with self.guard:
            proc, self.proc = self.proc, None
            if proc:
                kill_process_tree(proc)
                with contextlib.suppress(Exception):
                    proc.wait(timeout=3)
                if proc.stdin:
                    with contextlib.suppress(OSError):
                        proc.stdin.close()
                if proc.stdout:
                    with contextlib.suppress(OSError):
                        proc.stdout.close()

    def request(self, msg: dict[str, Any], allowed: Callable[[], bool]) -> Any:
        if not self.lock.acquire(blocking=False):
            raise mcp.McpError("This session MCP server is busy.")
        try:
            with self.guard:
                if not allowed():
                    raise mcp.McpError("Session MCP request cancelled.")
                self.active = True
                if self.proc is None:
                    self.replies = queue.Queue(maxsize=1)
                    command = [sys.executable, "-m", "freehand_acp.mcp_broker"]
                    popen_kwargs: dict[str, Any] = {
                        "stdin": subprocess.PIPE,
                        "stdout": subprocess.PIPE,
                        "stderr": subprocess.DEVNULL,
                    }
                    if sys.platform == "win32":
                        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    else:
                        popen_kwargs["start_new_session"] = True
                    self.proc = subprocess.Popen(command, **popen_kwargs)
                    proc, replies = self.proc, self.replies
                    assert proc.stdin is not None and proc.stdout is not None
                    proc.stdin.write((json.dumps({"name": self.name, "spec": self.spec}) + "\n").encode("utf-8"))

                    def read() -> None:
                        try:
                            assert proc.stdout is not None
                            while line := proc.stdout.readline(MAX_BYTES + 1):
                                replies.put(line)
                        except (OSError, ValueError):
                            pass
                        finally:
                            with contextlib.suppress(queue.Full):
                                replies.put_nowait(b"")

                    threading.Thread(target=read, daemon=True).start()

                proc = self.proc
                assert proc is not None and proc.stdin is not None
                proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
                proc.stdin.flush()

            timeout = max(0.1, min(float(msg.get("timeout", 120)), 120.0))
            raw = self.replies.get(timeout=timeout)
            result = json.loads(raw)
            if "error" in result:
                raise mcp.McpError("Session MCP request failed.")
            return result["result"]
        except Exception:
            self.stop()
            raise
        finally:
            self.active = False
            self.lock.release()


class SessionMcpBroker:
    """Lifetime-bound MCP broker that works on macOS, Linux, and Windows."""

    def __init__(self, directory: Path, specs: dict[str, dict[str, Any]]) -> None:
        install_mcp_transport_shim()
        self.directory = directory
        state = directory / ".state"
        state.mkdir(parents=True, exist_ok=True)
        self.lease = (state / "acp.lock").open("a", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.lease.close()
                raise ValueError("This session is already connected to another ACP client.") from None

        self.closed = threading.Event()
        self.epoch = 0
        self.capacity = threading.BoundedSemaphore(32)
        self.slots = {name: _Slot(name, spec) for name, spec in specs.items()}
        self.root: Path | None = None
        self.sock: socket.socket | None = None
        self.secret = ""
        self.endpoint = ""

        try:
            old = _binding(directory, reconnect=True) or {}
            use_unix = sys.platform != "win32" and hasattr(socket, "AF_UNIX")
            if use_unix:
                tmp_base = "/tmp" if Path("/tmp").is_dir() else tempfile.gettempdir()
                self.root = Path(tempfile.mkdtemp(prefix="freehand-acp-", dir=tmp_base))
                sock_path = self.root / "mcp.sock"
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.bind(str(sock_path))
                self.endpoint = str(sock_path)
            else:
                self.secret = secrets.token_hex(24)
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.bind(("127.0.0.1", 0))
                port = self.sock.getsockname()[1]
                self.endpoint = f"tcp://127.0.0.1:{port}"

            self.sock.listen(16)
            self.sock.settimeout(0.1)

            removed = sorted(set(old.get("names", []) + old.get("removed", [])) - specs.keys())
            info = _metadata(directory)
            info["acp_mcp_names"] = sorted(set(removed) | specs.keys())
            session._atomic_write_json(directory / "session.json", info)
            marker_payload: dict[str, Any] = {
                "socket": self.endpoint,
                "names": list(specs),
                "removed": removed,
            }
            if self.secret:
                marker_payload["secret"] = self.secret
            session._atomic_write_json(directory / MARKER, marker_payload)

            self.thread = threading.Thread(target=self._serve, name="freehand-acp-mcp", daemon=True)
            self.thread.start()
        except Exception:
            if self.sock:
                with contextlib.suppress(OSError):
                    self.sock.close()
            if self.root:
                shutil.rmtree(self.root, ignore_errors=True)
            self.lease.close()
            raise

    def _serve(self) -> None:
        assert self.sock is not None
        while not self.closed.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self.capacity.acquire(blocking=False):
                conn.close()
                continue
            threading.Thread(target=self._handle, args=(conn, self.epoch), daemon=True).start()

    def _handle(self, conn: socket.socket, epoch: int) -> None:
        try:
            with conn:
                conn.settimeout(5)
                try:
                    with conn.makefile("rb") as stream:
                        msg = json.loads(stream.readline(MAX_BYTES + 1))
                    if self.closed.is_set():
                        return
                    if self.secret and msg.get("secret") != self.secret:
                        answer: dict[str, Any] = {"error": "Unauthorized session MCP request."}
                    else:
                        result = self.slots[msg["name"]].request(
                            msg, lambda: not self.closed.is_set() and self.epoch == epoch
                        )
                        answer = {"result": result}
                except Exception:
                    answer = {"error": "Session MCP request failed."}
                with contextlib.suppress(OSError):
                    conn.sendall((json.dumps(answer) + "\n").encode("utf-8"))
        finally:
            self.capacity.release()

    def cancel(self) -> None:
        self.epoch += 1
        for slot in self.slots.values():
            if slot.active:
                slot.stop()

    def close(self) -> None:
        self.closed.set()
        if self.sock:
            with contextlib.suppress(OSError):
                self.sock.close()
        for slot in self.slots.values():
            slot.stop()
        if hasattr(self, "thread"):
            self.thread.join(timeout=1.5)
        if self.root:
            shutil.rmtree(self.root, ignore_errors=True)
        with contextlib.suppress(OSError):
            self.lease.close()


def _worker() -> None:
    hello = json.loads(sys.stdin.buffer.readline(MAX_BYTES + 1))
    with mcp.Client(hello["name"], hello["spec"]) as client:
        for raw in sys.stdin.buffer:
            try:
                msg = json.loads(raw)
                result = (
                    client.tools()
                    if msg["method"] == "tools"
                    else client.call(msg["tool"], msg["arguments"])
                )
                reply: dict[str, Any] = {"result": result}
            except Exception:
                reply = {"error": "Session MCP request failed."}
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    try:
        _worker()
    except Exception:
        sys.exit(1)
