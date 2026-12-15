#!/usr/bin/env sh
set -eu

REPO_URL="${FREEHAND_ACP_INSTALL_SPEC:-git+https://github.com/ClickPM/freehand-acp.git}"

if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
fi

echo "Installing freehand-acp from ${REPO_URL}..."
if [ -n "${FREEHAND_ACP_PYTHON:-}" ]; then
  uv tool install --force --python "${FREEHAND_ACP_PYTHON}" "${REPO_URL}"
else
  uv tool install --force "${REPO_URL}"
fi

export PATH="$HOME/.local/bin:$PATH"
BIN_PATH="$(command -v freehand-acp || true)"
if [ -z "${BIN_PATH}" ] && [ -x "$HOME/.local/bin/freehand-acp" ]; then
  BIN_PATH="$HOME/.local/bin/freehand-acp"
fi

if [ -z "${BIN_PATH}" ]; then
  echo "freehand-acp was installed but not found on PATH; add \$HOME/.local/bin to PATH and run 'freehand-acp install-t3'." >&2
  exit 1
fi

echo "Registering Freehand as an ACP provider in T3 Code..."
"${BIN_PATH}" install-t3 "$@"
echo "Done. Reload providers in T3 Code to start using Freehand."
