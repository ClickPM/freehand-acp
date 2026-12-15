<p align="center">
  <img src="icon.svg" alt="Freehand ACP" width="76" height="76">
</p>

<h1 align="center">freehand-acp</h1>

<p align="center">
  Full-featured <a href="https://agentclientprotocol.com/">Agent Client Protocol (ACP v1)</a> server and <a href="https://t3.codes/">T3 Code</a> provider adapter for <a href="https://github.com/microsoft/FreeHand">Microsoft FreeHand</a>.
</p>

<p align="center">
  <b>English</b> · <a href="README.zh-CN.md">简体中文</a>
</p>

---

## Why `freehand-acp`?

Upstream `freehand acp` intentionally ships a minimal ACP loop without model/effort selectors, session listing/resuming/closing, or native Windows support. `freehand-acp` wraps the official `freehand-ai` package and adds everything T3 Code (and Zed / JetBrains) needs to treat FreeHand as a first-class independent provider:

- **Model, Reasoning Effort & Context Selectors (`configOptions`)**: Exposes every saved FreeHand connection and model in T3 Code's model picker, with per-model reasoning effort levels (`thought_level`: `low`, `medium`, `high`, `xhigh`, `max`, `ultra`, `persistent`, etc.) and a `Model-managed` vs `Auto-compact` context toggle.
- **Full ACP v1 Session Lifecycle**: Implements `initialize`, `authenticate`, `session/new`, `session/list`, `session/load` (with history replay), `session/resume`, `session/close`, `session/set_config_option`, `session/set_model`, `session/prompt`, and `session/cancel`.
- **Rich Live Streaming**: Streams assistant text, reasoning/thought chunks, live `bash` tool call output, auto-generated session titles (`session_info_update`), context/cost telemetry (`usage_update`), and built-in slash commands (`/status`, `/compact`, `/undo`, `/context`, `/models`, `/help`).
- **Native Windows + macOS + Linux**: Replaces POSIX-only pipe `select`/blocking I/O, Unix-only session MCP sockets, and `os.killpg` calls with cross-platform implementations (resolving Git Bash automatically on Windows).
- **One-Click T3 Code Installer**: Registers FreeHand directly in `~/.t3/userdata/settings.json` as an independent `acpRegistry` local provider, with optional T3 theme logo CSS injection.
- **Gateway Model Sync**: Syncs models, context windows, output limits, and reasoning levels from any OpenAI-compatible `/v1/models` gateway or a local `vf-magpie` fleet binding into `~/.freehand/`.

> Community-maintained project; not affiliated with or endorsed by Microsoft. Depends on [`freehand-ai`](https://pypi.org/project/freehand-ai/) (MIT).

## One-Click Install into T3 Code

### macOS / Linux

```sh
curl -LsSf https://raw.githubusercontent.com/ClickPM/freehand-acp/main/install.sh | sh
```

### Windows (PowerShell)

```powershell
irm https://raw.githubusercontent.com/ClickPM/freehand-acp/main/install.ps1 | iex
```

### Or install via `uv`

```sh
uv tool install git+https://github.com/ClickPM/freehand-acp.git
freehand-acp install-t3
```

Reload providers in T3 Code (or restart T3) to see **Freehand** in your provider bar.

## Sync Models

Sync models from any OpenAI-compatible gateway:

```sh
freehand-acp sync-models \
  --api-base https://your-gateway.example/v1 \
  --api-key "$YOUR_GATEWAY_KEY" \
  --connection-id gateway \
  --connection-name "My Gateway"
```

Or sync from a local `vf-magpie` fleet binding (`~/.vf-magpie/remote.json`):

```sh
freehand-acp sync-models --vf-magpie
```

You can also use FreeHand's native login flows (`freehand login`, `freehand login openai`, `freehand login anthropic`).

## Adapt the Freehand Logo in a T3 Theme

To display the Freehand gradient `f` logo in your T3 Code theme (`~/.t3/userdata/themes/<theme-id>.json`):

```sh
freehand-acp install-t3 --t3-theme <your-theme-id>
```

The installer writes idempotent CSS markers targeting `[data-model-picker-provider="freehand"]` and `span[data-provider-accent-color="#D43DD0" i]`.

## CLI Commands

```text
freehand-acp [serve]         Run the ACP v1 stdio server (default)
freehand-acp install-t3      Register Freehand in T3 Code (~/.t3/userdata/settings.json)
freehand-acp install-t3 --uninstall
                             Remove Freehand from T3 Code settings
freehand-acp sync-models     Sync model catalog & credentials into ~/.freehand/
freehand-acp doctor          Verify Python, freehand-ai, bash, credentials, and T3 setup
```

## Development

```sh
uv sync --extra dev
uv run pytest -v
```

## License

[MIT](LICENSE). The Freehand icon artwork is derived from [microsoft/FreeHand](https://github.com/microsoft/FreeHand) under the MIT License.
