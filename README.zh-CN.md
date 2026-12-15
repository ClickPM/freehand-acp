<p align="center">
  <img src="icon.svg" alt="Freehand ACP" width="76" height="76">
</p>

<h1 align="center">freehand-acp</h1>

<p align="center">
  面向 <a href="https://github.com/microsoft/FreeHand">Microsoft FreeHand</a> 的完整 <a href="https://agentclientprotocol.com/">Agent Client Protocol (ACP v1)</a> 服务端与 <a href="https://t3.codes/">T3 Code</a> 独立 Provider 适配器。
</p>

<p align="center">
  <a href="README.md">English</a> · <b>简体中文</b>
</p>

---

## 核心特性

上游 `freehand acp` 仅提供基础对话回路，暂未暴露模型/思考深度选择器、会话列表/恢复/关闭以及原生 Windows 运行支持。`freehand-acp` 基于官方 `freehand-ai` 包封装，将其完整接入 T3 Code 作为独立 Provider：

- **完整的模型、思考档位与上下文选择器（`configOptions`）**：在 T3 Code 模型选择器中列出所有 FreeHand 连接与模型，按模型动态呈现真实思考档位（`thought_level`：`low` / `medium` / `high` / `xhigh` / `max` / `ultra` / `persistent` 等），并支持切换 `Model-managed` / `Auto-compact`。
- **完整 ACP v1 会话生命周期**：实现 `initialize`、`authenticate`、`session/new`、`session/list`、`session/load`（历史回放）、`session/resume`、`session/close`、`session/set_config_option`、`session/set_model`、`session/prompt`、`session/cancel`。
- **流式体验与内置命令**：实时推送文本、思考过程（reasoning）、`bash` 工具调用与增量输出、自动标题（`session_info_update`）、上下文用量与费用（`usage_update`），以及 `/status`、`/compact`、`/undo`、`/context`、`/models`、`/help` 斜杠命令。
- **跨平台原生支持（Windows / macOS / Linux）**：内置跨平台 stdio 传输、跨平台 Session MCP Broker，以及 Windows 原生 Git Bash 适配与进程树终止。
- **一键安装到 T3 Code**：自动写入 `~/.t3/userdata/settings.json` 注册独立 `freehand` ACP Provider，并支持一键在 T3 主题中适配 Freehand Logo。
- **网关模型同步**：支持从任意 OpenAI 兼容 `/v1/models` 网关或本机 `vf-magpie` 绑定自动同步模型目录、上下文窗口、输出上限与思考档位到 `~/.freehand/`。

> 社区维护项目，与 Microsoft 无官方隶属关系。基于 MIT 协议的 [`freehand-ai`](https://pypi.org/project/freehand-ai/) 构建。

## 一键安装到 T3 Code

### macOS / Linux

```sh
curl -LsSf https://raw.githubusercontent.com/ClickPM/freehand-acp/main/install.sh | sh
```

### Windows（PowerShell）

```powershell
irm https://raw.githubusercontent.com/ClickPM/freehand-acp/main/install.ps1 | iex
```

### 或使用 `uv` 直接安装

```sh
uv tool install git+https://github.com/ClickPM/freehand-acp.git
freehand-acp install-t3
```

安装完成后在 T3 Code 中刷新 Provider 即可使用独立的 **Freehand**。

## 同步模型

从任意 OpenAI 兼容网关同步模型：

```sh
freehand-acp sync-models \
  --api-base https://your-gateway.example/v1 \
  --api-key "$YOUR_GATEWAY_KEY" \
  --connection-id gateway \
  --connection-name "My Gateway"
```

或从本机 `vf-magpie` 绑定（`~/.vf-magpie/remote.json`）一键同步：

```sh
freehand-acp sync-models --vf-magpie
```

## T3 主题 Logo 适配

在指定 T3 主题（`~/.t3/userdata/themes/<theme-id>.json`）中幂等注入 Freehand 彩色 `f` Logo 样式：

```sh
freehand-acp install-t3 --t3-theme <theme-id>
```

## 常用命令

```text
freehand-acp [serve]             启动 ACP v1 stdio 服务端（默认）
freehand-acp install-t3          一键注册到 T3 Code（支持 --t3-theme 与 --uninstall）
freehand-acp sync-models         从网关或 vf-magpie 同步模型到 ~/.freehand/
freehand-acp doctor              检查运行环境、Git Bash、模型目录与 T3 注册状态
```

## 开源协议

[MIT](LICENSE)。图标源自 [microsoft/FreeHand](https://github.com/microsoft/FreeHand)（MIT 协议）。
