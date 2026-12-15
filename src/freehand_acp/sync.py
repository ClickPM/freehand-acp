"""Model catalog synchronization into FreeHand (OpenAI-compatible gateways & vf-magpie)."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from freehand_acp.compat import EXTENDED_LEVELS, apply_runtime_compat

apply_runtime_compat()

from freehand import connections, session  # noqa: E402
from freehand.runtime import auth, providers  # noqa: E402

UPSTREAM_LEVELS = {"none", "low", "medium", "high", "xhigh", "max"}
VALID_INPUTS = {"text", "image"}
USER_AGENT = "freehand-acp/0.1.0"


def _positive_int(value: Any, fallback: int) -> int:
    try:
        n = int(value)
        return n if n > 0 else fallback
    except (TypeError, ValueError):
        return fallback


def _normalize_input(raw: dict[str, Any]) -> list[str]:
    out = ["text"]
    sources = [
        raw.get("input"),
        raw.get("input_modalities"),
        raw.get("modalities") if isinstance(raw.get("modalities"), list) else None,
        (raw.get("modalities") or {}).get("input") if isinstance(raw.get("modalities"), dict) else None,
        (raw.get("architecture") or {}).get("input_modalities") if isinstance(raw.get("architecture"), dict) else None,
    ]
    for src in sources:
        if not isinstance(src, list):
            continue
        for item in src:
            if not isinstance(item, str):
                continue
            low = item.strip().lower()
            if low == "vision":
                low = "image"
            if low in VALID_INPUTS and low not in out:
                out.append(low)
    if raw.get("vision") is True or raw.get("images") is True:
        if "image" not in out:
            out.append("image")
    return out


def _normalize_reasoning_levels(raw: dict[str, Any]) -> list[str]:
    src = (
        raw.get("reasoningLevels")
        or raw.get("reasoning_levels")
        or raw.get("supported_reasoning_levels")
        or raw.get("efforts")
    )
    if not isinstance(src, list):
        return []
    out: list[str] = []
    for item in src:
        val = item if isinstance(item, str) else (item.get("effort") if isinstance(item, dict) else None)
        if not isinstance(val, str):
            continue
        clean = val.strip().lower()
        if clean == "off":
            clean = "none"
        if clean and clean not in out:
            out.append(clean)
    order = {lvl: i for i, lvl in enumerate(EXTENDED_LEVELS)}
    out.sort(key=lambda x: order.get(x, 999))
    return out


def _client_model_id(raw_id: str) -> str:
    parts = raw_id.split("/")
    if len(parts) >= 3 and parts[1] == "models":
        return f"{parts[0]}/{'/'.join(parts[2:])}"
    return raw_id


def normalize_models(payload: Any) -> list[dict[str, Any]]:
    """Normalize an OpenAI ``/v1/models`` or fleet desired models list."""
    raw_list = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), list) else (
        payload if isinstance(payload, list) else []
    )
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        if raw_id.startswith("group/"):
            continue
        mid = _client_model_id(raw_id.strip())
        if mid in seen:
            continue
        seen.add(mid)
        levels = _normalize_reasoning_levels(item)
        reasoning = (
            bool(item["reasoning"])
            if isinstance(item.get("reasoning"), bool)
            else any(lvl not in ("none", "off") for lvl in levels)
        )
        name = (
            (item.get("display_name") if isinstance(item.get("display_name"), str) and item["display_name"].strip() else None)
            or (item.get("name") if isinstance(item.get("name"), str) and item["name"].strip() else None)
            or mid
        )
        limit = item.get("limit") if isinstance(item.get("limit"), dict) else {}
        ctx_window = _positive_int(
            item.get("contextWindow")
            or item.get("context_window")
            or item.get("context_length")
            or limit.get("context"),
            128000,
        )
        max_tokens = _positive_int(
            item.get("maxTokens")
            or item.get("max_output_tokens")
            or item.get("max_tokens")
            or limit.get("output"),
            16384,
        )
        models.append({
            "id": mid,
            "name": name.strip(),
            "context_window": ctx_window,
            "max_output_tokens": max_tokens,
            "input_modalities": _normalize_input(item),
            "reasoning": reasoning,
            "reasoning_levels": levels,
        })
    return models


def _http_get_json(url: str, token: str | None = None, timeout: float = 15.0) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _local_ipv4s() -> set[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                ips.add(ip)
    except OSError:
        pass
    return ips


def _resolve_host_local_url(raw_url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(raw_url)
        if parsed.scheme == "http" and parsed.hostname in _local_ipv4s():
            netloc = f"127.0.0.1:{parsed.port}" if parsed.port else "127.0.0.1"
            return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
    except ValueError:
        pass
    return raw_url


def _resolve_gateway_api_base(template: str, api_key: str) -> str:
    """Resolve ``baseUrlTemplate`` to a reachable OpenAI-compatible ``/v1`` base URL.

    Tries ``{agent} -> freehand`` first when the template uses ``/agent/{agent}``,
    and cleanly falls back to the bare ``/v1`` endpoint if the gateway does not
    register a dedicated ``freehand`` agent route.
    """
    clean_tpl = template.strip().rstrip("/")
    if "{agent}" not in clean_tpl:
        return clean_tpl

    candidate = clean_tpl.replace("{agent}", "freehand")
    try:
        _http_get_json(f"{candidate}/models", token=api_key, timeout=8.0)
        return candidate
    except Exception:
        pass

    fallback = clean_tpl.replace("/agent/{agent}", "")
    return fallback


def write_freehand_models(
    *,
    connection_id: str,
    connection_name: str,
    api_base: str,
    api_key_env: str,
    api_key: str | None,
    models: list[dict[str, Any]],
    provider: str = providers.CHAT,
    default_model: str | None = None,
    make_default: bool = True,
) -> dict[str, Any]:
    """Write a synced model catalog and connection profile into ``$FREEHAND_HOME``."""
    if not models:
        raise ValueError("Cannot sync an empty model list.")

    clean_base = api_base.strip().rstrip("/")
    host = (urllib.parse.urlparse(clean_base).hostname or "").lower()
    model_ids = [m["id"] for m in models]

    if api_key:
        auth.Store().set_api_key(api_key_env, api_key.strip())

    # 1. Update $FREEHAND_HOME/config.json with the connection profile and model_options.
    with session._settings_lock():
        settings = session.read_settings()
        data = connections.materialize(settings) if settings else {
            "active_connection": connection_id,
            "connections": {},
        }
        profiles: dict[str, Any] = data.setdefault("connections", {})
        prev_profile = profiles.get(connection_id) if isinstance(profiles.get(connection_id), dict) else {}
        prev_cfg = prev_profile.get("config") if isinstance(prev_profile.get("config"), dict) else {}

        chosen_model = default_model
        if not chosen_model or chosen_model not in model_ids:
            prev_model = prev_cfg.get("model")
            chosen_model = prev_model if isinstance(prev_model, str) and prev_model in model_ids else model_ids[0]

        prev_model_opts = prev_cfg.get("model_options") if isinstance(prev_cfg.get("model_options"), dict) else {}
        model_options: dict[str, Any] = {}
        for m in models:
            prev_entry = prev_model_opts.get(m["id"]) if isinstance(prev_model_opts.get(m["id"]), dict) else {}
            model_options[m["id"]] = {
                **prev_entry,
                "context_window": m["context_window"],
                "max_output_tokens": m["max_output_tokens"],
            }

        conn_cfg: dict[str, Any] = {
            "provider": provider,
            "api_base": clean_base,
            "api_key_env": api_key_env,
            "auth": "api_key" if (api_key or api_key_env) else "none",
            "model": chosen_model,
            "reasoning_effort": prev_cfg.get("reasoning_effort") or "high",
            "model_options": model_options,
        }
        if prev_cfg.get("request_extra"):
            conn_cfg["request_extra"] = deepcopy(prev_cfg["request_extra"])

        profiles[connection_id] = {
            "name": connection_name,
            "config": conn_cfg,
            "models": model_ids,
        }

        if make_default or data.get("active_connection") == connection_id or not data.get("active_connection"):
            connections.activate(data, connection_id)

        session.write_settings(data)

        # 2. Update $FREEHAND_HOME/models.json with both upstream-safe metadata and rich acp_models.
        cache = session.models_cache()
        known_models = cache.get("models") if isinstance(cache.get("models"), dict) else {}
        efforts_tbl = cache.get("efforts") if isinstance(cache.get("efforts"), dict) else {}
        acp_models = cache.get("acp_models") if isinstance(cache.get("acp_models"), dict) else {}
        host_efforts = efforts_tbl.get(host) if host and isinstance(efforts_tbl.get(host), dict) else {}

        for m in models:
            mid = m["id"]
            known_models[mid] = {
                **(known_models.get(mid) if isinstance(known_models.get(mid), dict) else {}),
                "display_name": m["name"],
                "context_window": m["context_window"],
                "max_output_tokens": m["max_output_tokens"],
                "input_modalities": m["input_modalities"],
                "reasoning": m["reasoning"],
            }
            acp_models[mid] = {
                "display_name": m["name"],
                "context_window": m["context_window"],
                "max_output_tokens": m["max_output_tokens"],
                "input_modalities": m["input_modalities"],
                "reasoning": m["reasoning"],
                "reasoning_levels": m["reasoning_levels"],
                "connection_id": connection_id,
            }
            if host and m["reasoning_levels"]:
                upstream_safe = [lvl for lvl in m["reasoning_levels"] if lvl in UPSTREAM_LEVELS]
                if upstream_safe:
                    host_efforts[mid] = " ".join(upstream_safe)

        if host and host_efforts:
            efforts_tbl[host] = host_efforts

        next_cache = {
            **cache,
            "fetched": time.time(),
            "models": known_models,
            "efforts": efforts_tbl,
            "acp_models": acp_models,
        }
        session._atomic_write_json(auth.home() / "models.json", next_cache)

    return {
        "connectionId": connection_id,
        "connectionName": connection_name,
        "provider": provider,
        "apiBase": clean_base,
        "apiKeyEnv": api_key_env,
        "defaultModel": chosen_model,
        "modelCount": len(models),
        "models": model_ids,
        "freehandHome": str(auth.home()),
    }


def sync_from_openai_endpoint(
    *,
    api_base: str,
    api_key: str | None = None,
    api_key_env: str = "FREEHAND_GATEWAY_API_KEY",
    connection_id: str = "gateway",
    connection_name: str = "Custom Gateway",
    default_model: str | None = None,
    make_default: bool = True,
) -> dict[str, Any]:
    """Fetch ``<api_base>/models`` from an OpenAI-compatible gateway and write to FreeHand."""
    clean_base = api_base.strip().rstrip("/")
    token = api_key or os.environ.get(api_key_env) or auth.Store().api_keys().get(api_key_env)
    payload = _http_get_json(f"{clean_base}/models", token=token, timeout=15.0)
    models = normalize_models(payload)
    if not models:
        raise RuntimeError(f"Endpoint {clean_base}/models returned no usable models.")
    return write_freehand_models(
        connection_id=connection_id,
        connection_name=connection_name,
        api_base=clean_base,
        api_key_env=api_key_env,
        api_key=api_key,
        models=models,
        provider=providers.CHAT,
        default_model=default_model,
        make_default=make_default,
    )


def sync_from_vf_magpie(
    *,
    vf_magpie_home: str | Path | None = None,
    default_model: str | None = None,
    make_default: bool = True,
) -> dict[str, Any]:
    """Sync models from a locally configured ``vf-magpie`` fleet binding (``remote.json``)."""
    root = Path(
        vf_magpie_home or os.environ.get("VF_MAGPIE_HOME") or (Path.home() / ".vf-magpie")
    ).expanduser().resolve()
    remote_file = root / "remote.json"
    if not remote_file.is_file():
        raise FileNotFoundError(
            f"vf-magpie binding not found at {remote_file}; configure vf-magpie first or use --api-base."
        )
    remote = json.loads(remote_file.read_text(encoding="utf-8"))
    fleet_url = _resolve_host_local_url(str(remote["fleetUrl"])).rstrip("/")
    token = str(remote["token"])
    desired = _http_get_json(f"{fleet_url}/api/v1/desired", token=token, timeout=15.0)
    mcfg = desired.get("models") if isinstance(desired, dict) else None
    if not isinstance(mcfg, dict) or not mcfg.get("available"):
        err = mcfg.get("error") if isinstance(mcfg, dict) else "models unavailable"
        raise RuntimeError(f"Fleet desired models unavailable: {err}")

    api_key = str(mcfg.get("apiKey") or "")
    template = str(mcfg.get("baseUrlTemplate") or "")
    if not api_key or not template:
        raise RuntimeError("Fleet desired models response is missing baseUrlTemplate or apiKey.")

    models = normalize_models(mcfg.get("models") or [])
    if not models:
        raise RuntimeError("Fleet desired models list is empty.")

    api_base = _resolve_gateway_api_base(template, api_key)
    provider_id = str(mcfg.get("provider") or "magpie")
    return write_freehand_models(
        connection_id=provider_id,
        connection_name="Magpie",
        api_base=api_base,
        api_key_env="MAGPIE_GATEWAY_KEY",
        api_key=api_key,
        models=models,
        provider=providers.CHAT,
        default_model=default_model,
        make_default=make_default,
    )
