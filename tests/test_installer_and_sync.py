"""Unit & integration tests for T3 installer, theme logo injection, and model sync."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

from freehand_acp.assets import CSS_MARKER_END, CSS_MARKER_START, ICON_SVG_BASE64
from freehand_acp.installer import install_t3, patch_t3_theme, uninstall_t3
from freehand_acp.sync import normalize_models, sync_from_openai_endpoint, sync_from_vf_magpie


def test_install_and_uninstall_t3_atomic_nobom(tmp_path: Path) -> None:
    t3_home = tmp_path / "t3"
    settings_path = t3_home / "userdata" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"defaultTheme": "t3-clawd", "providerInstances": {"pi": {"driver": "pi", "enabled": True}}}), encoding="utf-8")

    theme_path = t3_home / "userdata" / "themes" / "t3-clawd.json"
    theme_path.parent.mkdir(parents=True)
    theme_path.write_text(json.dumps({"version": 1, "name": "T3 Clawd", "appearance": "dark", "css": ":root{--o:#D97757}"}), encoding="utf-8")

    res = install_t3(
        t3_home=t3_home,
        command_path="/usr/local/bin/freehand-acp",
        theme_id="t3-clawd",
    )
    assert res["changed"] is True
    assert res["theme"]["changed"] is True

    raw_bytes = settings_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")
    saved = json.loads(raw_bytes.decode("utf-8"))
    assert "pi" in saved["providerInstances"]
    fh = saved["providerInstances"]["freehand"]
    assert fh["driver"] == "acpRegistry"
    assert fh["displayName"] == "Freehand"
    assert fh["accentColor"] == "#D43DD0"
    assert fh["config"]["source"] == "local"
    assert fh["config"]["commandPath"].endswith("freehand-acp")

    # Idempotent second install reports changed=False.
    res2 = install_t3(t3_home=t3_home, command_path="/usr/local/bin/freehand-acp", theme_id="t3-clawd")
    assert res2["changed"] is False
    assert res2["theme"]["changed"] is False

    # Theme CSS contains marker exactly once and embeds the icon.
    theme = json.loads(theme_path.read_text(encoding="utf-8"))
    assert theme["css"].count(CSS_MARKER_START) == 1
    assert theme["css"].count(CSS_MARKER_END) == 1
    assert ICON_SVG_BASE64 in theme["css"]

    # Uninstall removes only freehand and preserves other providers.
    un = uninstall_t3(t3_home=t3_home)
    assert un["changed"] is True
    saved_after = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "freehand" not in saved_after["providerInstances"]
    assert "pi" in saved_after["providerInstances"]


def test_patch_t3_theme_replaces_existing_block(tmp_path: Path) -> None:
    t3_home = tmp_path / "t3"
    theme_path = t3_home / "userdata" / "themes" / "custom.json"
    theme_path.parent.mkdir(parents=True)
    theme_path.write_text(
        json.dumps({
            "version": 1,
            "name": "Custom",
            "appearance": "dark",
            "css": f"body{{color:#fff}}{CSS_MARKER_START}old-rule{CSS_MARKER_END}.after{{}}",
        }),
        encoding="utf-8",
    )
    res = patch_t3_theme(t3_home=t3_home, theme_id="custom")
    assert res["changed"] is True
    css = json.loads(theme_path.read_text(encoding="utf-8"))["css"]
    assert "old-rule" not in css
    assert css.startswith("body{color:#fff}")
    assert css.endswith(".after{}")
    assert css.count(CSS_MARKER_START) == 1


def test_sync_from_vf_magpie_fallback_to_v1(tmp_path: Path, monkeypatch: Any) -> None:
    fh_home = tmp_path / "freehand-home"
    vf_home = tmp_path / "vf-magpie"
    vf_home.mkdir()
    monkeypatch.setenv("FREEHAND_HOME", str(fh_home))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def do_GET(self) -> None:
            if self.path == "/api/v1/desired":
                port = self.server.server_address[1]
                payload = {
                    "version": "abc123",
                    "device": "test-dev",
                    "models": {
                        "available": True,
                        "provider": "magpie",
                        "baseUrlTemplate": f"http://127.0.0.1:{port}/agent/{{agent}}/v1",
                        "apiKey": "sk-magpie-secret-token",
                        "models": [
                            {
                                "id": "auto/gpt-6.3-astra",
                                "name": "GPT-6.3 Astra",
                                "contextWindow": 1050000,
                                "maxTokens": 128000,
                                "input": ["text", "image"],
                                "reasoning": True,
                                "reasoningLevels": ["low", "medium", "high", "xhigh", "max", "ultra", "persistent"],
                            },
                            {
                                "id": "google/models/gemini-4-neon",
                                "name": "Gemini 4 Neon",
                                "contextWindow": 1048576,
                                "maxTokens": 65536,
                                "input": ["text", "image"],
                                "reasoning": True,
                                "reasoningLevels": ["low", "medium", "high", "xhigh"],
                            },
                        ],
                    },
                    "mcp": {"serverName": "magpie", "url": "http://127.0.0.1:3425/mcp/magpie/hub", "keys": {}},
                }
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode("utf-8"))
                return
            if self.path == "/agent/freehand/v1/models":
                self.send_response(404)
                self.end_headers()
                return
            if self.path == "/v1/models":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": "auto/gpt-6.3-astra"}]}).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        (vf_home / "remote.json").write_text(
            json.dumps({"fleetUrl": f"http://127.0.0.1:{port}", "device": "test-dev", "token": "t" * 40}),
            encoding="utf-8",
        )
        res = sync_from_vf_magpie(vf_magpie_home=vf_home)
        assert res["modelCount"] == 2
        assert res["apiBase"] == f"http://127.0.0.1:{port}/v1"
        assert res["models"] == ["auto/gpt-6.3-astra", "google/gemini-4-neon"]

        cfg = json.loads((fh_home / "config.json").read_text(encoding="utf-8"))
        assert cfg["active_connection"] == "magpie"
        assert cfg["api_base"] == f"http://127.0.0.1:{port}/v1"
        assert cfg["api_key_env"] == "MAGPIE_GATEWAY_KEY"
        assert cfg["connections"]["magpie"]["models"] == ["auto/gpt-6.3-astra", "google/gemini-4-neon"]

        auth_data = json.loads((fh_home / "auth.json").read_text(encoding="utf-8"))
        assert auth_data["api_keys"]["MAGPIE_GATEWAY_KEY"] == "sk-magpie-secret-token"

        models_cache = json.loads((fh_home / "models.json").read_text(encoding="utf-8"))
        # Extended levels preserved in acp_models, upstream-safe levels in efforts.
        assert "persistent" in models_cache["acp_models"]["auto/gpt-6.3-astra"]["reasoning_levels"]
        assert "persistent" not in models_cache["efforts"]["127.0.0.1"]["auto/gpt-6.3-astra"]
        assert "max" in models_cache["efforts"]["127.0.0.1"]["auto/gpt-6.3-astra"]

        # Also test generic OpenAI endpoint sync.
        res2 = sync_from_openai_endpoint(
            api_base=f"http://127.0.0.1:{port}/v1",
            api_key="sk-custom",
            connection_id="custom-gw",
            connection_name="Custom",
            make_default=False,
        )
        assert res2["modelCount"] == 1
        assert res2["connectionId"] == "custom-gw"
    finally:
        srv.shutdown()
        srv.server_close()


def test_normalize_models_filters_groups_and_cleans_google_prefix() -> None:
    out = normalize_models({
        "data": [
            {"id": "group/auto", "display_name": "Group"},
            {"id": "google/models/gemini-4-neon", "display_name": "Gemini 4 Neon", "reasoning_levels": ["high", "low"]},
        ]
    })
    assert len(out) == 1
    assert out[0]["id"] == "google/gemini-4-neon"
    assert out[0]["reasoning_levels"] == ["low", "high"]
