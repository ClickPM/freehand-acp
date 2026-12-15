"""CLI entrypoint for ``freehand-acp`` (ACP server, T3 installer, model sync, doctor)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

from freehand_acp import (
    AGENT_NAME,
    DEFAULT_ACCENT_COLOR,
    DEFAULT_DISPLAY_NAME,
    DEFAULT_PROVIDER_ID,
    __version__,
)
from freehand_acp.compat import apply_runtime_compat, find_bash


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=AGENT_NAME,
        description="ACP v1 server and T3 Code provider adapter for Microsoft FreeHand.",
    )
    parser.add_argument("--version", action="version", version=f"{AGENT_NAME} {__version__}")

    # Top-level server override flags (used when invoked as `freehand-acp` without a subcommand).
    parser.add_argument("--provider", help="Override FreeHand provider for new ACP sessions")
    parser.add_argument("--model", help="Override default model for new ACP sessions")
    parser.add_argument("--api-base", help="Override API base URL for new ACP sessions")
    parser.add_argument("--api-key-env", help="Override API key environment variable for new ACP sessions")
    parser.add_argument("--effort", help="Override default reasoning effort for new ACP sessions")

    sub = parser.add_subparsers(dest="command")

    # serve
    p_serve = sub.add_parser("serve", help="Run the ACP v1 JSON-RPC stdio server (default)")
    p_serve.add_argument("--provider", help="Override FreeHand provider for new ACP sessions")
    p_serve.add_argument("--model", help="Override default model for new ACP sessions")
    p_serve.add_argument("--api-base", help="Override API base URL for new ACP sessions")
    p_serve.add_argument("--api-key-env", help="Override API key environment variable for new ACP sessions")
    p_serve.add_argument("--effort", help="Override default reasoning effort for new ACP sessions")

    # install-t3
    p_t3 = sub.add_parser("install-t3", help="Register FreeHand as an independent ACP provider in T3 Code")
    p_t3.add_argument("--t3-home", help="Override T3 Code home directory (default: $T3CODE_HOME or ~/.t3)")
    p_t3.add_argument("--provider-id", default=DEFAULT_PROVIDER_ID, help=f"T3 provider instance ID (default: {DEFAULT_PROVIDER_ID})")
    p_t3.add_argument("--display-name", default=DEFAULT_DISPLAY_NAME, help=f"Display name in T3 (default: {DEFAULT_DISPLAY_NAME})")
    p_t3.add_argument("--accent-color", default=DEFAULT_ACCENT_COLOR, help=f"Accent hex color in T3 (default: {DEFAULT_ACCENT_COLOR})")
    p_t3.add_argument("--command-path", help="Explicit absolute path to the freehand-acp executable")
    p_t3.add_argument("--t3-theme", help="Also adapt the Freehand logo in ~/.t3/userdata/themes/<id>.json")
    p_t3.add_argument("--uninstall", action="store_true", help="Remove FreeHand from T3 Code settings")
    p_t3.add_argument("--dry-run", action="store_true", help="Preview changes without writing files")
    p_t3.add_argument("--json", action="store_true", help="Print machine-readable JSON output")

    # sync-models
    p_sync = sub.add_parser("sync-models", help="Sync models into FreeHand from an OpenAI-compatible gateway or vf-magpie")
    p_sync.add_argument("--vf-magpie", action="store_true", help="Read fleet binding from ~/.vf-magpie/remote.json")
    p_sync.add_argument("--vf-magpie-home", help="Override vf-magpie config directory")
    p_sync.add_argument("--api-base", help="OpenAI-compatible base URL (e.g. https://gateway.example/v1)")
    p_sync.add_argument("--api-key", help="API key to save in ~/.freehand/auth.json")
    p_sync.add_argument("--api-key-env", default="FREEHAND_GATEWAY_API_KEY", help="Env var name for saved API key")
    p_sync.add_argument("--connection-id", default="gateway", help="FreeHand connection ID")
    p_sync.add_argument("--connection-name", default="Custom Gateway", help="FreeHand connection display name")
    p_sync.add_argument("--default-model", help="Preferred default model ID")
    p_sync.add_argument("--no-make-default", action="store_true", help="Do not switch FreeHand's active connection")
    p_sync.add_argument("--json", action="store_true", help="Print machine-readable JSON output")

    # doctor
    p_doc = sub.add_parser("doctor", help="Check FreeHand runtime, bash shell, models, and T3 Code registration")
    p_doc.add_argument("--t3-home", help="Override T3 Code home directory")
    p_doc.add_argument("--provider-id", default=DEFAULT_PROVIDER_ID, help="T3 provider instance ID to verify")
    p_doc.add_argument("--json", action="store_true", help="Print machine-readable JSON output")

    return parser


def _overrides_from_args(args: argparse.Namespace) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if getattr(args, "provider", None):
        out["provider"] = args.provider
    if getattr(args, "model", None):
        out["model"] = args.model
    if getattr(args, "api_base", None):
        out["api_base"] = args.api_base
    if getattr(args, "api_key_env", None):
        out["api_key_env"] = args.api_key_env
    if getattr(args, "effort", None):
        out["reasoning_effort"] = args.effort
    return out


def _run_doctor(args: argparse.Namespace) -> int:
    apply_runtime_compat()
    import freehand
    from freehand import session
    from freehand.runtime import auth
    from freehand_acp.catalog import collect_routes
    from freehand_acp.installer import resolve_command_path, resolve_t3_home

    bash_path = find_bash()
    t3_home = resolve_t3_home(args.t3_home)
    t3_settings_file = t3_home / "userdata" / "settings.json"
    t3_registered = False
    t3_entry: Any = None
    if t3_settings_file.is_file():
        try:
            data = json.loads(t3_settings_file.read_text(encoding="utf-8-sig"))
            t3_entry = (data.get("providerInstances") or {}).get(args.provider_id)
            t3_registered = isinstance(t3_entry, dict) and t3_entry.get("driver") == "acpRegistry"
        except Exception:
            pass

    cfg = session.new_config(Path.cwd(), interactive=True)
    routes, _ = collect_routes(cfg)
    cred_problem = session.credentials_problem(cfg)

    report = {
        "freehandAcpVersion": __version__,
        "freehandVersion": freehand.__version__,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "commandPath": resolve_command_path(),
        "bashPath": bash_path,
        "freehandHome": str(auth.home()),
        "activeProvider": cfg.get("provider"),
        "activeModel": cfg.get("model"),
        "apiBase": cfg.get("api_base"),
        "credentialsOk": cred_problem is None,
        "credentialsNote": cred_problem,
        "configuredModels": len(routes),
        "t3SettingsFile": str(t3_settings_file),
        "t3Registered": t3_registered,
        "t3ProviderId": args.provider_id,
    }
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(f"freehand-acp {report['freehandAcpVersion']} (freehand-ai {report['freehandVersion']})")
        print(f"  Executable : {report['commandPath']}")
        print(f"  Bash shell : {report['bashPath']}")
        print(f"  Freehand   : {report['freehandHome']}")
        print(f"  Active     : {report['activeModel']} ({report['activeProvider']} @ {report['apiBase']})")
        print(f"  Models     : {report['configuredModels']} configured")
        print(f"  Credentials: {'ok' if report['credentialsOk'] else report['credentialsNote']}")
        print(f"  T3 Code    : {'registered' if report['t3Registered'] else 'not registered'} ({report['t3SettingsFile']})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    cmd = args.command or "serve"

    if cmd == "serve":
        from freehand_acp.server import run_stdio

        return run_stdio(overrides=_overrides_from_args(args))

    if cmd == "install-t3":
        from freehand_acp.installer import install_t3, uninstall_t3

        if args.uninstall:
            res = uninstall_t3(t3_home=args.t3_home, provider_id=args.provider_id, dry_run=args.dry_run)
        else:
            res = install_t3(
                t3_home=args.t3_home,
                provider_id=args.provider_id,
                display_name=args.display_name,
                accent_color=args.accent_color,
                command_path=args.command_path,
                theme_id=args.t3_theme,
                dry_run=args.dry_run,
            )
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            status = "updated" if res["changed"] else "already up to date"
            prefix = "[dry-run] " if args.dry_run else ""
            if args.uninstall:
                print(f"{prefix}Removed provider '{res['providerId']}' from {res['settingsFile']} ({status}).")
            else:
                print(f"{prefix}Installed provider '{res['providerId']}' ({res['displayName']}) into {res['settingsFile']} ({status}).")
                print(f"  commandPath: {res['commandPath']}")
                if res.get("theme"):
                    t = res["theme"]
                    print(f"  theme logo : {t['themeFile']} ({'updated' if t['changed'] else 'unchanged'})")
        return 0

    if cmd == "sync-models":
        from freehand_acp.sync import sync_from_openai_endpoint, sync_from_vf_magpie

        if args.vf_magpie or (not args.api_base and (Path(args.vf_magpie_home or os.environ.get("VF_MAGPIE_HOME") or (Path.home() / ".vf-magpie")) / "remote.json").is_file()):
            res = sync_from_vf_magpie(
                vf_magpie_home=args.vf_magpie_home,
                default_model=args.default_model,
                make_default=not args.no_make_default,
            )
        elif args.api_base:
            res = sync_from_openai_endpoint(
                api_base=args.api_base,
                api_key=args.api_key,
                api_key_env=args.api_key_env,
                connection_id=args.connection_id,
                connection_name=args.connection_name,
                default_model=args.default_model,
                make_default=not args.no_make_default,
            )
        else:
            parser.error("Provide --api-base <url> or --vf-magpie.")
            return 2

        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(
                f"Synced {res['modelCount']} model(s) into FreeHand connection '{res['connectionId']}' "
                f"({res['apiBase']}), default: {res['defaultModel']}."
            )
        return 0

    if cmd == "doctor":
        return _run_doctor(args)

    parser.error(f"Unknown command: {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
