"""Model catalog, reasoning-effort metadata, and ACP configOptions projection."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
from typing import Any
from urllib.parse import urlparse

from freehand import connections, session
from freehand.runtime import providers
from freehand_acp.compat import EXTENDED_LEVELS

MODEL_CONFIG_ID = "model"
REASONING_CONFIG_ID = "reasoning_effort"
COMPACTION_CONFIG_ID = "compaction"

EFFORT_LABELS: dict[str, str] = {
    "none": "Off",
    "off": "Off",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "XHigh",
    "max": "Max",
    "ultra": "Ultra",
    "persistent": "Persistent",
}


@dataclass(frozen=True)
class ModelRoute:
    value: str
    connection_id: str
    connection_name: str
    model_id: str
    label: str
    config: dict[str, Any]
    context_window: int | None
    max_output_tokens: int | None
    reasoning_levels: tuple[str, ...]


def _normalize_levels(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    seen: list[str] = []
    for item in raw:
        val = str(item).strip().lower()
        if val == "off":
            val = "none"
        if val and val not in seen:
            seen.append(val)
    order = {lvl: i for i, lvl in enumerate(EXTENDED_LEVELS)}
    seen.sort(key=lambda x: order.get(x, 999))
    return seen


def _acp_model_meta(cache: dict[str, Any], model_id: str) -> dict[str, Any]:
    acp_models = cache.get("acp_models")
    if isinstance(acp_models, dict):
        entry = acp_models.get(model_id)
        if isinstance(entry, dict):
            return entry
    models_map = cache.get("models")
    if isinstance(models_map, dict):
        entry = models_map.get(model_id)
        if isinstance(entry, dict):
            return entry
    return {}


def resolve_efforts_for_model(cfg: dict[str, Any], model_id: str, cache: dict[str, Any] | None = None) -> list[str]:
    """Return the ordered reasoning effort values offered for *model_id*."""
    cache = cache if cache is not None else session.models_cache()
    meta = _acp_model_meta(cache, model_id)
    if "reasoning_levels" in meta:
        levels = _normalize_levels(meta.get("reasoning_levels"))
        if levels:
            return levels
        if meta.get("reasoning") is False:
            return []

    efforts_tbl = cache.get("efforts")
    host = (urlparse(str(cfg.get("api_base") or "")).hostname or "").lower()
    if isinstance(efforts_tbl, dict) and host:
        host_map = efforts_tbl.get(host)
        if isinstance(host_map, dict) and isinstance(host_map.get(model_id), str):
            levels = _normalize_levels(host_map[model_id].split())
            if levels:
                return levels

    fallback = session.model_efforts(cfg, model_id)
    return _normalize_levels(fallback)


def _display_name_for_model(model_id: str, cache: dict[str, Any]) -> str:
    meta = _acp_model_meta(cache, model_id)
    name = meta.get("display_name") or meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return model_id


def _disambiguate_labels(items: list[tuple[str, str]]) -> dict[str, str]:
    """When several model IDs share a display name, append their provider prefix in parentheses."""
    counts: dict[str, int] = {}
    for _, name in items:
        counts[name] = counts.get(name, 0) + 1
    out: dict[str, str] = {}
    for mid, name in items:
        if counts.get(name, 0) > 1 and "/" in mid:
            prefix = mid.split("/", 1)[0]
            out[mid] = f"{name} ({prefix})"
        else:
            out[mid] = name
    return out


def _profile_models(profile: dict[str, Any]) -> list[str]:
    cfg = profile.get("config") if isinstance(profile.get("config"), dict) else {}
    saved = profile.get("models")
    models: list[str] = []
    if isinstance(saved, list):
        for m in saved:
            if isinstance(m, str) and m.strip() and m.strip() not in models:
                models.append(m.strip())
    cur = cfg.get("model")
    if isinstance(cur, str) and cur.strip() and cur.strip() not in models:
        models.insert(0, cur.strip())
    if not models:
        prov = cfg.get("provider") or providers.RESPONSES
        default_m = session.DEFAULT_MODELS.get(prov)
        if default_m:
            models.append(default_m)
    return models


def collect_routes(current_cfg: dict[str, Any]) -> tuple[list[ModelRoute], bool]:
    """Collect all selectable model routes across FreeHand's saved connections.

    Returns ``(routes, multi_connection)``.  When only one connection exists,
    each route's ACP value is the clean model ID (e.g. ``auto/gpt-6.3-astra``).
    When multiple connections exist, values are scoped as ``<connection_id>:<model_id>``.
    """
    settings = session.load_settings()
    data = connections.materialize(settings) if settings else {
        "active_connection": current_cfg.get("connection_id") or "current",
        "connections": {
            current_cfg.get("connection_id") or "current": {
                "name": connections.label(current_cfg),
                "config": connections.config_of(current_cfg),
            }
        },
    }
    profiles: dict[str, Any] = data.get("connections") or {}
    active_cid = str(data.get("active_connection") or current_cfg.get("connection_id") or "current")

    # Put active connection first so its models lead in T3's model picker.
    ordered_cids = [active_cid] if active_cid in profiles else []
    ordered_cids.extend(cid for cid in profiles if cid not in ordered_cids)

    multi = len(ordered_cids) > 1
    cache = session.models_cache()
    routes: list[ModelRoute] = []

    for cid in ordered_cids:
        profile = profiles.get(cid)
        if not isinstance(profile, dict):
            continue
        cname = str(profile.get("name") or cid)
        pcfg = deepcopy(profile.get("config") if isinstance(profile.get("config"), dict) else {})
        model_ids = _profile_models(profile)
        raw_labels = [(mid, _display_name_for_model(mid, cache)) for mid in model_ids]
        labels = _disambiguate_labels(raw_labels)

        for mid in model_ids:
            meta = _acp_model_meta(cache, mid)
            per_model_opts = (pcfg.get("model_options") or {}).get(mid) or {}
            ctx_win = (
                per_model_opts.get("context_window")
                or meta.get("context_window")
                or session.context_window(mid, cache=cache.get("models"))
            )
            max_out = per_model_opts.get("max_output_tokens") or meta.get("max_output_tokens")
            levels = tuple(resolve_efforts_for_model(pcfg, mid, cache=cache))
            value = f"{cid}:{mid}" if multi else mid
            routes.append(
                ModelRoute(
                    value=value,
                    connection_id=cid,
                    connection_name=cname,
                    model_id=mid,
                    label=labels[mid],
                    config=pcfg,
                    context_window=int(ctx_win) if ctx_win else None,
                    max_output_tokens=int(max_out) if max_out else None,
                    reasoning_levels=levels,
                )
            )

    # Always ensure the session's active model appears even if removed from settings later.
    cur_model = str(current_cfg.get("model") or "")
    cur_cid = str(current_cfg.get("connection_id") or active_cid)
    if cur_model:
        cur_val = f"{cur_cid}:{cur_model}" if multi else cur_model
        if not any(r.value == cur_val for r in routes):
            levels = tuple(resolve_efforts_for_model(current_cfg, cur_model, cache=cache))
            routes.insert(
                0,
                ModelRoute(
                    value=cur_val,
                    connection_id=cur_cid,
                    connection_name=str((profiles.get(cur_cid) or {}).get("name") or cur_cid),
                    model_id=cur_model,
                    label=_display_name_for_model(cur_model, cache),
                    config=connections.config_of(current_cfg),
                    context_window=current_cfg.get("context_window"),
                    max_output_tokens=current_cfg.get("max_output_tokens"),
                    reasoning_levels=levels,
                ),
            )

    return routes, multi


def find_route(routes: list[ModelRoute], value: str) -> ModelRoute | None:
    for r in routes:
        if r.value == value:
            return r
    # Also allow matching by bare model_id when unique.
    matches = [r for r in routes if r.model_id == value]
    if len(matches) == 1:
        return matches[0]
    return None


def build_config_options(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the ACP v1 ``configOptions`` list for a FreeHand session."""
    routes, multi = collect_routes(cfg)
    options: list[dict[str, Any]] = []

    cur_model = str(cfg.get("model") or "")
    cur_cid = str(cfg.get("connection_id") or "current")
    cur_value = f"{cur_cid}:{cur_model}" if multi else cur_model
    active_route = find_route(routes, cur_value) or (routes[0] if routes else None)
    if active_route is not None:
        cur_value = active_route.value

    if routes:
        grouped: dict[str, dict[str, Any]] = {}
        for r in routes:
            grp = grouped.setdefault(
                r.connection_id,
                {"group": r.connection_id, "name": r.connection_name, "options": []},
            )
            opt: dict[str, Any] = {"value": r.value, "name": r.label}
            if r.label != r.model_id:
                opt["description"] = r.model_id
            grp["options"].append(opt)

        model_choices: list[dict[str, Any]] = (
            list(grouped.values()) if len(grouped) > 1 else next(iter(grouped.values()))["options"]
        )
        options.append(
            {
                "type": "select",
                "id": MODEL_CONFIG_ID,
                "name": "Model",
                "description": "Model used by Freehand for the next turn.",
                "category": "model",
                "currentValue": cur_value,
                "options": model_choices,
            }
        )

    # Reasoning effort option (thought_level) for the currently selected model.
    levels = list(active_route.reasoning_levels) if active_route else resolve_efforts_for_model(cfg, cur_model)
    cur_effort = str(cfg.get("reasoning_effort") or "high").strip().lower()
    if cur_effort == "off":
        cur_effort = "none"
    if levels:
        if cur_effort not in levels:
            cur_effort = str(session.fit_effort(cur_effort, levels))
        effort_opts = [
            {"value": lvl, "name": EFFORT_LABELS.get(lvl, lvl.capitalize())}
            for lvl in levels
        ]
        options.append(
            {
                "type": "select",
                "id": REASONING_CONFIG_ID,
                "name": "Reasoning effort",
                "description": "Reasoning effort level sent to the selected model.",
                "category": "thought_level",
                "currentValue": cur_effort,
                "options": effort_opts,
            }
        )

    # FreeHand context management toggle (model-managed vs automatic compaction).
    compaction_cfg = cfg.get("compaction") if isinstance(cfg.get("compaction"), dict) else {}
    compaction_on = bool(compaction_cfg.get("enabled", False))
    options.append(
        {
            "type": "select",
            "id": COMPACTION_CONFIG_ID,
            "name": "Context",
            "description": "Freehand leaves context pruning to the model by default, or can auto-compact.",
            "category": "_compaction",
            "currentValue": "auto" if compaction_on else "model-managed",
            "options": [
                {
                    "value": "model-managed",
                    "name": "Model-managed",
                    "description": "Freehand default: the model manages its own transcript.",
                },
                {
                    "value": "auto",
                    "name": "Auto-compact",
                    "description": "Automatically summarize older context before window overflow.",
                },
            ],
        }
    )

    return options


def _resolve_key_env(cfg: dict[str, Any], prov_obj: Any) -> str | None:
    if hasattr(providers, "key_env"):
        return providers.key_env(cfg, prov_obj)
    named = cfg.get("api_key_env")
    if named:
        return str(named)
    own = str(getattr(prov_obj, "api_base", "") or "").rstrip("/")
    return (
        getattr(prov_obj, "api_key_env", None)
        if own and str(cfg.get("api_base") or own).rstrip("/") == own
        else None
    )


def apply_model_route(ctl: Any, route: ModelRoute) -> None:
    """Switch a FreeHand Controller session to *route* (including cross-connection switches)."""
    agent = ctl.agent
    cur_cfg = agent.cfg
    target_cfg = deepcopy(route.config)
    target_provider = str(target_cfg.get("provider") or providers.RESPONSES)
    gw = target_cfg.get("gateway") if isinstance(target_cfg.get("gateway"), dict) and target_cfg["gateway"].get("api_base") else None
    if gw:
        gw_route = session.gateway_route(route.model_id, gw)
        target_provider = str(gw_route["provider"])
        target_cfg.update(gw_route)

    prov_obj = providers.get(target_provider)
    api_base = target_cfg.get("api_base") or prov_obj.api_base
    api_key_env = _resolve_key_env({**target_cfg, "provider": target_provider, "api_base": api_base}, prov_obj)
    auth_mode = target_cfg.get("auth") or "auto"

    changes: dict[str, Any] = {
        "model": route.model_id,
        "provider": target_provider,
        "api_base": api_base,
        "api_key_env": api_key_env,
        "auth": auth_mode,
        "gateway": gw,
        "connection_id": route.connection_id,
    }
    if route.context_window:
        changes["context_window"] = route.context_window
    if route.max_output_tokens:
        changes["max_output_tokens"] = route.max_output_tokens
    if "request_extra" in target_cfg:
        changes["request_extra"] = target_cfg["request_extra"]
    if "service_tier" in target_cfg:
        changes["service_tier"] = target_cfg["service_tier"]

    # Fit reasoning effort to the target model's supported levels.
    cur_effort = str(cur_cfg.get("reasoning_effort") or "high").strip().lower()
    if route.reasoning_levels:
        changes["reasoning_effort"] = str(session.fit_effort(cur_effort, list(route.reasoning_levels)))

    # Switch transcript format if the API family changed.
    if target_provider != agent.provider.name:
        agent.switch_api(
            route.model_id,
            provider=target_provider,
            api_base=api_base,
            api_key_env=api_key_env,
            auth=auth_mode,
        )

    session_cfg_path = ctl.dir / "config.json"
    disk_cfg = json.loads(session_cfg_path.read_text(encoding="utf-8"))
    disk_cfg.update(changes)
    session._atomic_write_json(session_cfg_path, disk_cfg)
    agent.cfg.update(changes)
    ctl.mine()
