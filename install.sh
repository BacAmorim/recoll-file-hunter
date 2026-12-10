#!/usr/bin/env bash
set -euo pipefail

# Installer for Recoll Semantic Search (Antigravity MCP plugin + offline TUI)
# Currently targets Linux systems with Recoll and python3-recoll installed.

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_NAME="recoll-search"
PLUGIN_DEST="${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
BIN_DIR="${HOME}/.local/bin"
BIN_DEST="${BIN_DIR}/recoll-tui"
DESKTOP_DIR="${HOME}/.local/share/applications"
DESKTOP_DEST="${DESKTOP_DIR}/recoll-tui.desktop"

INSTALL_PLUGIN=1
INSTALL_TUI=1
INSTALL_DESKTOP=1
UNINSTALL=0
PYTHON_OVERRIDE=""

usage() {
  cat <<EOF
Usage: ./install.sh [OPTIONS]

Install the Recoll MCP Antigravity plugin and/or the offline recoll-tui app on Linux.

Options:
  --python PATH   Python 3 executable that can 'import recoll' (default: auto-detect)
  --no-plugin     Skip installing the Antigravity MCP plugin
  --no-tui        Skip creating .venv and installing the recoll-tui launcher
  --no-desktop    Skip installing the Linux .desktop application entry
  --uninstall     Remove installed symlinks/launchers (leaves ~/.recoll and config intact)
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --python)
      PYTHON_OVERRIDE="${2:-}"
      if [[ -z "${PYTHON_OVERRIDE}" ]]; then
        echo "Error: --python requires a path argument." >&2
        exit 1
      fi
      shift 2
      ;;
    --no-plugin)
      INSTALL_PLUGIN=0
      shift
      ;;
    --no-tui)
      INSTALL_TUI=0
      shift
      ;;
    --no-desktop)
      INSTALL_DESKTOP=0
      shift
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "Error: install.sh currently supports Linux only (detected: $(uname -s))." >&2
  exit 1
fi

if [[ "${UNINSTALL}" -eq 1 ]]; then
  echo "Uninstalling Recoll Semantic Search..."
  if [[ -L "${PLUGIN_DEST}" ]]; then
    rm -f "${PLUGIN_DEST}"
    echo "  Removed plugin symlink: ${PLUGIN_DEST}"
  elif [[ -e "${PLUGIN_DEST}" ]]; then
    echo "  Skipped ${PLUGIN_DEST} (not a symlink; remove manually if desired)"
  fi
  if [[ -f "${BIN_DEST}" ]]; then
    rm -f "${BIN_DEST}"
    echo "  Removed launcher: ${BIN_DEST}"
  fi
  if [[ -f "${DESKTOP_DEST}" ]]; then
    rm -f "${DESKTOP_DEST}"
    echo "  Removed desktop entry: ${DESKTOP_DEST}"
  fi
  echo "Done. Your ~/.recoll index and ~/.config/recoll-tui/config.json were not touched."
  exit 0
fi

find_recoll_python() {
  local candidates=()
  if [[ -n "${PYTHON_OVERRIDE}" ]]; then
    candidates+=("${PYTHON_OVERRIDE}")
  else
    [[ -x /usr/bin/python3 ]] && candidates+=("/usr/bin/python3")
    if command -v python3 >/dev/null 2>&1; then
      local path_py
      path_py="$(command -v python3)"
      if [[ "${path_py}" != "/usr/bin/python3" ]]; then
        candidates+=("${path_py}")
      fi
    fi
  fi

  local py
  for py in "${candidates[@]}"; do
    if [[ -x "${py}" ]] && "${py}" -c "import recoll" >/dev/null 2>&1; then
      echo "${py}"
      return 0
    fi
  done
  return 1
}

render_template() {
  local template_file="$1"
  local out_file="$2"
  local py_exec="$3"
  "${py_exec}" - "$template_file" "$out_file" "$py_exec" "$REPO_DIR" "$HOME" <<'PYEOF'
import sys
tpl_path, out_path, py_exec, repo_dir, home_dir = sys.argv[1:6]
with open(tpl_path, "r", encoding="utf-8") as fh:
    content = fh.read()
content = (
    content.replace("__PYTHON__", py_exec)
    .replace("__REPO_DIR__", repo_dir)
    .replace("__HOME__", home_dir)
)
with open(out_path, "w", encoding="utf-8") as fh:
    fh.write(content)
PYEOF
}

if ! RECOLL_PYTHON="$(find_recoll_python)"; then
  cat >&2 <<EOF
Error: Could not find a Python 3 interpreter that can 'import recoll'.

Please install Recoll and its Python bindings first, for example:
  Debian / Ubuntu:  sudo apt install recoll python3-recoll
  Fedora:           sudo dnf install recoll python3-recoll
  Arch / Manjaro:   sudo pacman -S recoll

Or pass a specific interpreter with: ./install.sh --python /path/to/python3
EOF
  exit 1
fi

echo "Using Recoll Python: ${RECOLL_PYTHON}"

if [[ "${INSTALL_PLUGIN}" -eq 1 ]]; then
  echo "Installing Antigravity plugin (${PLUGIN_NAME})..."
  render_template \
    "${REPO_DIR}/plugin/mcp_config.json.template" \
    "${REPO_DIR}/plugin/mcp_config.json" \
    "${RECOLL_PYTHON}"
  mkdir -p "$(dirname "${PLUGIN_DEST}")"
  if [[ -L "${PLUGIN_DEST}" || ! -e "${PLUGIN_DEST}" ]]; then
    ln -sfn "${REPO_DIR}/plugin" "${PLUGIN_DEST}"
    echo "  Linked ${PLUGIN_DEST} -> ${REPO_DIR}/plugin"
  else
    echo "  Warning: ${PLUGIN_DEST} exists and is not a symlink; skipping link." >&2
  fi
fi

if [[ "${INSTALL_TUI}" -eq 1 ]]; then
  echo "Setting up recoll-tui virtual environment (.venv)..."
  VENV_DIR="${REPO_DIR}/.venv"
  if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    if ! "${RECOLL_PYTHON}" -m venv --system-site-packages "${VENV_DIR}" 2>/dev/null; then
      "${RECOLL_PYTHON}" -m venv --without-pip --system-site-packages "${VENV_DIR}"
    fi
  fi

  if "${VENV_DIR}/bin/python" -c "import textual, PIL" >/dev/null 2>&1; then
    echo "  TUI Python dependencies (textual, Pillow) already available."
  elif [[ -x "${VENV_DIR}/bin/pip" ]]; then
    "${VENV_DIR}/bin/pip" install -r "${REPO_DIR}/requirements.txt"
  elif command -v uv >/dev/null 2>&1; then
    uv pip install --python "${VENV_DIR}/bin/python" -r "${REPO_DIR}/requirements.txt"
  elif "${RECOLL_PYTHON}" -m pip --version >/dev/null 2>&1; then
    "${RECOLL_PYTHON}" -m pip install --target "$("${VENV_DIR}/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" -r "${REPO_DIR}/requirements.txt"
  else
    cat >&2 <<EOF
Error: .venv was created without pip and 'uv' was not found.
Install python3-venv / python3-pip (or uv) and re-run ./install.sh, or install
textual and Pillow into ${VENV_DIR} manually.
EOF
    exit 1
  fi

  mkdir -p "${BIN_DIR}"
  cat > "${BIN_DEST}" <<EOF
#!/usr/bin/env bash
exec "${VENV_DIR}/bin/python" "${REPO_DIR}/tui/recoll_tui.py" "\$@"
EOF
  chmod +x "${BIN_DEST}"
  echo "  Installed launcher: ${BIN_DEST}"

  if [[ ":${PATH}:" != *":${BIN_DIR}:"* ]]; then
    echo "  Note: ${BIN_DIR} is not currently in your PATH."
    echo "        Add 'export PATH=\"\$HOME/.local/bin:\$PATH\"' to your shell profile."
  fi

  if [[ "${INSTALL_DESKTOP}" -eq 1 ]]; then
    mkdir -p "${DESKTOP_DIR}"
    render_template \
      "${REPO_DIR}/assets/recoll-tui.desktop.template" \
      "${DESKTOP_DEST}" \
      "${RECOLL_PYTHON}"
    echo "  Installed desktop entry: ${DESKTOP_DEST}"
  fi
fi

echo ""
echo "Installation complete!"
if [[ "${INSTALL_PLUGIN}" -eq 1 ]]; then
  echo "  - Antigravity plugin: open Antigravity and use /recoll (or toggle in Customizations -> Recoll Search)"
fi
if [[ "${INSTALL_TUI}" -eq 1 ]]; then
  echo "  - Offline TUI:        run 'recoll-tui'"
fi
