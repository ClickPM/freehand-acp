"""Cross-platform and gateway runtime compatibility shims for Microsoft FreeHand.

FreeHand 0.1.5 targets macOS/Linux natively and uses a few POSIX-only primitives
(``os.killpg``, ``signal.SIGKILL``, ``start_new_session``, ``shutil.which("bash")``)
and a fixed six-level reasoning table.  This module patches those entry points
surgically in-process so ``freehand-acp`` runs natively on Windows (via Git Bash),
macOS, and Linux, and supports extended gateway reasoning tiers (``minimal``,
``ultra``, ``persistent``).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

EXTENDED_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")

_APPLIED = False


def find_bash() -> str:
    """Locate a real bash binary on POSIX or Windows (preferring Git Bash over WSL stubs)."""
    override = os.environ.get("FREEHAND_BASH", "").strip()
    if override and Path(override).is_file():
        return override

    if sys.platform != "win32":
        return shutil.which("bash") or shutil.which("sh") or "bash"

    candidates: list[Path] = []
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = os.environ.get(env_key)
        if not root:
            continue
        base = Path(root)
        candidates.extend([
            base / "Git" / "bin" / "bash.exe",
            base / "Git" / "usr" / "bin" / "bash.exe",
            base / "Programs" / "Git" / "bin" / "bash.exe",
            base / "Programs" / "Git" / "usr" / "bin" / "bash.exe",
        ])

    git_bin = shutil.which("git")
    if git_bin:
        git_root = Path(git_bin).resolve().parent.parent
        candidates.extend([
            git_root / "bin" / "bash.exe",
            git_root / "usr" / "bin" / "bash.exe",
        ])

    candidates.extend([
        Path(r"C:\Program Files\Git\bin\bash.exe"),
        Path(r"C:\Program Files\Git\usr\bin\bash.exe"),
        Path(r"C:\msys64\usr\bin\bash.exe"),
    ])

    for cand in candidates:
        if cand.is_file():
            return str(cand)

    # Scan PATH entries while skipping Windows' System32/WindowsApps WSL stubs.
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        low = entry.lower()
        if "system32" in low or "windowsapps" in low:
            continue
        cand = Path(entry) / "bash.exe"
        if cand.is_file():
            return str(cand)

    return shutil.which("bash") or "bash"


def kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Terminate a spawned command and all of its descendants on any platform."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
        except Exception:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        return

    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        try:
            proc.kill()
        except OSError:
            pass


def _model_supports_reasoning_in_cache(host: str, slug: str) -> list[str] | None:
    """Check FreeHand's models.json cache for synced reasoning levels matching *slug*."""
    from freehand import session

    cache = session.models_cache()
    acp_models = cache.get("acp_models")
    if isinstance(acp_models, dict):
        low_slug = slug.lower()
        for mid, info in acp_models.items():
            if not isinstance(info, dict):
                continue
            tail = str(mid).rsplit("/", 1)[-1].split("@", 1)[0].lower()
            if str(mid).lower() == low_slug or tail == low_slug:
                levels = info.get("reasoning_levels")
                if isinstance(levels, list) and levels:
                    return [str(x).lower() for x in levels]
                if info.get("reasoning") is True:
                    return ["low", "medium", "high"]
                if info.get("reasoning") is False:
                    return []

    efforts_tbl = cache.get("efforts")
    if isinstance(efforts_tbl, dict) and host:
        host_map = efforts_tbl.get(host)
        if isinstance(host_map, dict):
            low_slug = slug.lower()
            for mid, raw in host_map.items():
                tail = str(mid).rsplit("/", 1)[-1].split("@", 1)[0].lower()
                if (str(mid).lower() == low_slug or tail == low_slug) and isinstance(raw, str):
                    return [x.lower() for x in raw.split() if x]
    return None


def _patch_extended_levels() -> None:
    from freehand import modelmetadata

    modelmetadata.LEVELS = EXTENDED_LEVELS


def _patch_chat_effort() -> None:
    from freehand.runtime import providers

    orig_chat_effort = providers._chat_effort

    def patched_chat_effort(effort: Any, host: str, slug: str) -> dict[str, Any]:
        result = orig_chat_effort(effort, host, slug)
        if result or not effort:
            return result
        eff = str(effort).strip().lower()
        levels = _model_supports_reasoning_in_cache(host, slug)
        if not levels:
            return result
        if eff in ("none", "off"):
            if "none" in levels or "off" in levels:
                return {"reasoning_effort": "none"}
            return {}
        return {"reasoning_effort": eff}

    providers._chat_effort = patched_chat_effort  # type: ignore[assignment]


def _patch_windows_agent() -> None:
    if sys.platform != "win32":
        return

    from freehand.runtime import agent as agent_mod
    from freehand.runtime import shellenv as shellenv_mod

    Agent = agent_mod.Agent

    def win_cancel(self: Any) -> None:
        with self._cancel_lock:
            self._cancel.set()
            proc, resp, abort = self._proc, self._resp, self._abort
        if proc is not None:
            kill_process_tree(proc)
        if abort is not None:
            try:
                abort()
            except Exception:
                pass
        elif resp is not None:
            try:
                resp.fp.raw._sock.shutdown(agent_mod.socket.SHUT_RDWR)
            except Exception:
                try:
                    resp.close()
                except Exception:
                    pass

    def win_tool_bash(self: Any, args: dict[str, Any], k: int) -> str:
        gate = self.tools_gate
        while gate is not None and not gate.wait(0.2):
            self._check_cancel()
        cmd = str(args.get("command") or "")
        raw_timeout = (
            args.get("timeout_s")
            if args.get("timeout_s") is not None
            else (self.cfg.get("bash_timeout_s") or 120)
        )
        try:
            timeout = int(float(raw_timeout))
        except (TypeError, ValueError):
            return (
                f"bash: timeout_s must be a number of seconds, got {json.dumps(raw_timeout)[:200]}; "
                "the command was not run"
            )
        if timeout < 1 or timeout > 86400:
            return f"bash: timeout_s must be between 1 and 86400 seconds, got {timeout}; the command was not run"

        cwd = self.cfg.get("workdir") or os.getcwd()
        Path(cwd).mkdir(parents=True, exist_ok=True)
        outfile = self.out_path(k)
        env = shellenv_mod.filter_env(dict(os.environ), self.cfg.get("shell_environment_policy"))
        env["FREEHAND_SESSION"] = str(self.h)
        env.setdefault("CHERE_INVOKING", "1")
        env.setdefault("MSYS_NO_PATHCONV", "1")
        env.setdefault("PYTHONUTF8", "1")

        if self.pre_bash_hook:
            blocked = self.pre_bash_hook(cmd)
            if blocked:
                return f"bash: blocked by hook: {blocked}"

        t1 = agent_mod.now()
        shell = find_bash()
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        with open(outfile, "wb") as f:
            f.write(f"$ {cmd}\n".encode("utf-8"))
            f.flush()
            argv = [shell, "-lc", cmd]
            p = subprocess.Popen(
                argv,
                cwd=cwd,
                stdout=f,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
                env=env,
            )
            with self._cancel_lock:
                self._proc = p
                cancelled = self._cancel.is_set()
            if cancelled:
                kill_process_tree(p)
            killed = False
            try:
                rc = p.wait(timeout=timeout)
            except KeyboardInterrupt:
                kill_process_tree(p)
                p.wait()
                raise
            except subprocess.TimeoutExpired:
                killed = True
                kill_process_tree(p)
                rc = p.wait()
            finally:
                with self._cancel_lock:
                    self._proc = None

        self._check_cancel()
        dur = agent_mod.now() - t1
        if self.post_bash_hook:
            try:
                self.post_bash_hook(cmd, rc, dur)
            except Exception:
                pass
        size = outfile.stat().st_size
        with open(outfile, "rb") as f:
            if size <= 4_000_000:
                raw = f.read()
            else:
                raw = (
                    f.read(2_000_000)
                    + f"\n…[{size - 4_000_000} bytes omitted here; full output: {outfile}]…\n".encode("utf-8")
                )
                f.seek(size - 2_000_000)
                raw += f.read()
        text = raw.decode("utf-8", errors="replace")
        prefix = f"$ {cmd}\n"
        text = text[len(prefix):] if text.startswith(prefix) else text
        self.meta["bash_calls"] += 1
        self.journal(
            "tool_result",
            tool="bash",
            exit_code=rc,
            killed=killed,
            duration_s=round(dur, 1),
            chars=len(text),
            output=str(outfile),
        )
        shown = agent_mod.truncate_middle(text, int(self.cfg.get("tool_output_max_chars") or 40000), str(outfile))
        tail = f"[killed after {timeout}s timeout]" if killed else f"[exit {rc}, {dur:.1f}s]"
        return (shown.rstrip("\n") + "\n" if shown.strip() else "") + tail

    Agent.cancel = win_cancel  # type: ignore[method-assign]
    Agent.tool_bash = win_tool_bash  # type: ignore[method-assign]


def _patch_windows_auth() -> None:
    if sys.platform != "win32":
        return
    from freehand.runtime import auth as auth_mod

    def win_home() -> Path:
        path = Path(os.environ.get("FREEHAND_HOME") or (Path.home() / ".freehand"))
        path.mkdir(parents=True, exist_ok=True)
        return path

    auth_mod.home = win_home  # type: ignore[assignment]


def apply_runtime_compat() -> None:
    """Apply all cross-platform and gateway runtime shims once per process."""
    global _APPLIED
    if _APPLIED:
        return
    _patch_extended_levels()
    _patch_chat_effort()
    _patch_windows_auth()
    _patch_windows_agent()
    _APPLIED = True
