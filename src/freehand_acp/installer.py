"""One-click T3 Code provider installer/uninstaller and theme logo adapter."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import sys
import uuid
from typing import Any

from freehand_acp import (
    DEFAULT_ACCENT_COLOR,
    DEFAULT_DISPLAY_NAME,
    DEFAULT_PROVIDER_ID,
)
from freehand_acp.assets import merge_t3_theme_css


def resolve_t3_home(override: str | Path | None = None) -> Path:
    """Locate T3 Code's data directory (``--t3-home``, ``$T3CODE_HOME``, or ``~/.t3``)."""
    if override:
        return Path(override).expanduser().resolve()
    env_home = os.environ.get("T3CODE_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".t3").resolve()


def resolve_command_path(override: str | None = None) -> str:
    """Resolve the absolute path to the ``freehand-acp`` executable."""
    if override:
        return str(Path(override).expanduser().resolve())

    found = shutil.which("freehand-acp")
    if found:
        return str(Path(found).resolve())

    # Look beside the current Python interpreter (covers uv tool / venv scripts).
    exe_dir = Path(sys.executable).resolve().parent
    names = ("freehand-acp.exe", "freehand-acp.cmd", "freehand-acp") if sys.platform == "win32" else ("freehand-acp",)
    for name in names:
        cand = exe_dir / name
        if cand.is_file():
            return str(cand)

    argv0 = Path(sys.argv[0]).expanduser()
    if argv0.is_file():
        return str(argv0.resolve())

    return "freehand-acp"


def _atomic_write_json_nobom(path: Path, data: Any) -> None:
    """Write UTF-8 JSON without BOM atomically (Windows PowerShell / T3 safe)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(text.encode("utf-8"))
    os.replace(tmp, path)


def _backup_file(path: Path) -> Path | None:
    if not path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, backup)
    return backup


def install_t3(
    *,
    t3_home: str | Path | None = None,
    provider_id: str = DEFAULT_PROVIDER_ID,
    display_name: str = DEFAULT_DISPLAY_NAME,
    accent_color: str = DEFAULT_ACCENT_COLOR,
    command_path: str | None = None,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    theme_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Register ``freehand-acp`` in T3 Code's ``userdata/settings.json`` as an ACP provider."""
    root = resolve_t3_home(t3_home)
    settings_file = root / "userdata" / "settings.json"
    resolved_cmd = resolve_command_path(command_path)

    if settings_file.is_file():
        raw_text = settings_file.read_text(encoding="utf-8-sig")
        settings = json.loads(raw_text) if raw_text.strip() else {}
        if not isinstance(settings, dict):
            raise ValueError(f"{settings_file} must contain a JSON object.")
    else:
        settings = {}

    instances = settings.get("providerInstances")
    if instances is None:
        instances = {}
    if not isinstance(instances, dict):
        raise ValueError(f"{settings_file}: providerInstances must be an object.")

    acp_config: dict[str, Any] = {
        "source": "local",
        "commandPath": resolved_cmd,
    }
    if args:
        acp_config["args"] = list(args)
    if env:
        acp_config["env"] = dict(env)

    entry: dict[str, Any] = {
        "driver": "acpRegistry",
        "displayName": display_name,
        "accentColor": accent_color,
        "enabled": True,
        "config": acp_config,
    }

    changed = instances.get(provider_id) != entry
    backup_path: Path | None = None
    if changed and not dry_run:
        backup_path = _backup_file(settings_file)
        instances[provider_id] = entry
        settings["providerInstances"] = instances
        _atomic_write_json_nobom(settings_file, settings)

    result: dict[str, Any] = {
        "action": "install",
        "settingsFile": str(settings_file),
        "providerId": provider_id,
        "displayName": display_name,
        "accentColor": accent_color,
        "commandPath": resolved_cmd,
        "changed": changed,
        "dryRun": dry_run,
        "backupFile": str(backup_path) if backup_path else None,
    }

    if theme_id:
        theme_res = patch_t3_theme(
            t3_home=root,
            theme_id=theme_id,
            provider_id=provider_id,
            accent_color=accent_color,
            dry_run=dry_run,
        )
        result["theme"] = theme_res

    return result


def uninstall_t3(
    *,
    t3_home: str | Path | None = None,
    provider_id: str = DEFAULT_PROVIDER_ID,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Remove the Freehand ACP provider from T3 Code's ``userdata/settings.json``."""
    root = resolve_t3_home(t3_home)
    settings_file = root / "userdata" / "settings.json"
    if not settings_file.is_file():
        return {
            "action": "uninstall",
            "settingsFile": str(settings_file),
            "providerId": provider_id,
            "changed": False,
            "dryRun": dry_run,
        }

    settings = json.loads(settings_file.read_text(encoding="utf-8-sig"))
    instances = settings.get("providerInstances") if isinstance(settings, dict) else None
    existed = isinstance(instances, dict) and provider_id in instances
    backup_path: Path | None = None
    if existed and not dry_run:
        backup_path = _backup_file(settings_file)
        assert isinstance(instances, dict)
        del instances[provider_id]
        _atomic_write_json_nobom(settings_file, settings)

    return {
        "action": "uninstall",
        "settingsFile": str(settings_file),
        "providerId": provider_id,
        "changed": existed,
        "dryRun": dry_run,
        "backupFile": str(backup_path) if backup_path else None,
    }


def patch_t3_theme(
    *,
    t3_home: str | Path | None = None,
    theme_id: str,
    provider_id: str = DEFAULT_PROVIDER_ID,
    accent_color: str = DEFAULT_ACCENT_COLOR,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Inject or update the Freehand logo CSS inside ``~/.t3/userdata/themes/<theme_id>.json``."""
    root = resolve_t3_home(t3_home)
    theme_file = root / "userdata" / "themes" / f"{theme_id}.json"
    if not theme_file.is_file():
        raise FileNotFoundError(f"T3 theme file not found: {theme_file}")

    theme = json.loads(theme_file.read_text(encoding="utf-8-sig"))
    if not isinstance(theme, dict):
        raise ValueError(f"{theme_file} must contain a JSON object.")

    old_css = str(theme.get("css") or "")
    new_css = merge_t3_theme_css(old_css, provider_id=provider_id, accent_color=accent_color)
    changed = new_css != old_css
    backup_path: Path | None = None
    if changed and not dry_run:
        backup_path = _backup_file(theme_file)
        theme["css"] = new_css
        _atomic_write_json_nobom(theme_file, theme)

    return {
        "themeFile": str(theme_file),
        "themeId": theme_id,
        "changed": changed,
        "dryRun": dry_run,
        "cssLength": len(new_css),
        "backupFile": str(backup_path) if backup_path else None,
    }
