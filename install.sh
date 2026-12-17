#!/usr/bin/env bash
set -euo pipefail

# Installer for Recoll File Hunter (MCP server + agent skills + offline TUI)
# Currently targets Linux systems with Recoll and python3-recoll installed.

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_NAME="recoll_search"
LEGACY_PLUGIN_NAME="recoll-search"
SKILL_SRC="${REPO_DIR}/plugin/skills/recoll"
MCP_SERVER_SCRIPT="${REPO_DIR}/plugin/scripts/recoll_mcp_server.py"

ANTIGRAVITY_PLUGIN_DEST="${HOME}/.gemini/config/plugins/${PLUGIN_NAME}"
ANTIGRAVITY_LEGACY_DEST="${HOME}/.gemini/config/plugins/${LEGACY_PLUGIN_NAME}"
CLAUDE_SKILL_DEST="${HOME}/.claude/skills/recoll"
CODEX_SKILL_DEST="${HOME}/.agents/skills/recoll"
OPENCODE_SKILL_DEST="${HOME}/.config/opencode/skills/recoll"
OPENCODE_CMD_DEST="${HOME}/.config/opencode/commands/recoll.md"
OPENCODE_CONFIG_DEST="${HOME}/.config/opencode/opencode.json"

BIN_DIR="${HOME}/.local/bin"
BIN_DEST="${BIN_DIR}/recoll-tui"
DESKTOP_DIR="${HOME}/.local/share/applications"
DESKTOP_DEST="${DESKTOP_DIR}/recoll-tui.desktop"
KRUNNER_BIN_DEST="${BIN_DIR}/recoll-tui-krunner"
KRUNNER_LEGACY_BIN_DEST="${BIN_DIR}/recoll-krunner"
KRUNNER_DBUS_DIR="${HOME}/.local/share/dbus-1/services"
KRUNNER_DBUS_DEST="${KRUNNER_DBUS_DIR}/org.recoll.tui.krunner.service"
KRUNNER_PLUGIN_DIR="${HOME}/.local/share/krunner/dbusplugins"
KRUNNER_PLUGIN_DEST="${KRUNNER_PLUGIN_DIR}/recoll-tui-krunner.desktop"

INSTALL_PLUGIN=1
INSTALL_TUI=1
INSTALL_DESKTOP=1
INSTALL_KRUNNER="auto"
KRUNNER_TRIGGER="rh"
UNINSTALL=0
AUTO_YES=0
PYTHON_OVERRIDE=""
HARNESSES_ARG=""

usage() {
  cat <<EOF
Usage: ./install.sh [OPTIONS]

Install the Recoll MCP server, agent skills (Antigravity, Claude Code, Codex CLI,
OpenCode), and/or the offline recoll-tui app on Linux.

Options:
  --python PATH       Python 3 executable that can 'import recoll' (default: auto-detect)
  --harnesses LIST    Comma-separated harnesses to install for:
                        antigravity, claude, codex, opencode, all, or none
                      (default: auto-detect and prompt interactively)
  -y, --yes           Non-interactive: install for all auto-detected harnesses
  --no-plugin         Skip installing MCP plugin / agent skills for all harnesses
  --no-tui            Skip creating .venv and installing the recoll-tui launcher
  --no-desktop        Skip installing the Linux .desktop application entry
  --krunner           Force-install the KDE KRunner D-Bus plugin (default: auto-detect KDE)
  --no-krunner        Skip installing the KDE KRunner D-Bus plugin
  --krunner-trigger W KRunner trigger keyword (default: rh)
  --uninstall         Remove installed symlinks/launchers (leaves ~/.recoll and config intact)
  -h, --help          Show this help message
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
    --harnesses)
      HARNESSES_ARG="${2:-}"
      if [[ -z "${HARNESSES_ARG}" ]]; then
        echo "Error: --harnesses requires a comma-separated list (e.g. antigravity,claude)." >&2
        exit 1
      fi
      shift 2
      ;;
    -y|--yes)
      AUTO_YES=1
      shift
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
    --krunner)
      INSTALL_KRUNNER="1"
      shift
      ;;
    --no-krunner)
      INSTALL_KRUNNER="0"
      shift
      ;;
    --krunner-trigger)
      KRUNNER_TRIGGER="${2:-}"
      if [[ -z "${KRUNNER_TRIGGER}" || "${KRUNNER_TRIGGER}" =~ [[:space:]] ]]; then
        echo "Error: --krunner-trigger requires a non-empty keyword without spaces." >&2
        exit 1
      fi
      shift 2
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

remove_symlink_if_ours() {
  local target="$1"
  local label="$2"
  if [[ -L "${target}" ]]; then
    rm -f "${target}"
    echo "  Removed ${label}: ${target}"
  elif [[ -e "${target}" ]]; then
    echo "  Skipped ${target} (not a symlink; remove manually if desired)"
  fi
}

if [[ "${UNINSTALL}" -eq 1 ]]; then
  echo "Uninstalling Recoll File Hunter..."
  remove_symlink_if_ours "${ANTIGRAVITY_PLUGIN_DEST}" "Antigravity plugin"
  remove_symlink_if_ours "${ANTIGRAVITY_LEGACY_DEST}" "legacy Antigravity plugin"
  remove_symlink_if_ours "${CLAUDE_SKILL_DEST}" "Claude Code skill"
  remove_symlink_if_ours "${CODEX_SKILL_DEST}" "Codex CLI skill"
  remove_symlink_if_ours "${OPENCODE_SKILL_DEST}" "OpenCode skill"
  if [[ -f "${OPENCODE_CMD_DEST}" ]]; then
    rm -f "${OPENCODE_CMD_DEST}"
    echo "  Removed OpenCode command: ${OPENCODE_CMD_DEST}"
  fi
  if [[ -f "${OPENCODE_CONFIG_DEST}" ]] && command -v python3 >/dev/null 2>&1; then
    python3 - "${OPENCODE_CONFIG_DEST}" "${PLUGIN_NAME}" "${LEGACY_PLUGIN_NAME}" <<'PYEOF' || true
import json, sys
cfg_path, names = sys.argv[1], sys.argv[2:]
try:
    with open(cfg_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict) and isinstance(data.get("mcp"), dict):
        removed = [n for n in names if data["mcp"].pop(n, None) is not None]
        if removed:
            with open(cfg_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.write("\n")
            print(f"  Removed {', '.join(removed)} MCP entry from {cfg_path}")
except Exception:
    pass
PYEOF
  fi
  if [[ -f "${BIN_DEST}" ]]; then
    rm -f "${BIN_DEST}"
    echo "  Removed launcher: ${BIN_DEST}"
  fi
  if [[ -f "${DESKTOP_DEST}" ]]; then
    rm -f "${DESKTOP_DEST}"
    echo "  Removed desktop entry: ${DESKTOP_DEST}"
  fi
  KRUNNER_REMOVED=0
  for kf in "${KRUNNER_BIN_DEST}" "${KRUNNER_LEGACY_BIN_DEST}" "${KRUNNER_DBUS_DEST}" "${KRUNNER_PLUGIN_DEST}"; do
    if [[ -f "${kf}" ]]; then
      rm -f "${kf}"
      echo "  Removed KRunner file: ${kf}"
      KRUNNER_REMOVED=1
    fi
  done
  if [[ "${KRUNNER_REMOVED}" -eq 1 ]]; then
    pkill -f "${KRUNNER_BIN_DEST}" >/dev/null 2>&1 || true
    pkill -f "${KRUNNER_LEGACY_BIN_DEST}" >/dev/null 2>&1 || true
    pkill -f "${REPO_DIR}/tui/recoll_tui_krunner.py" >/dev/null 2>&1 || true
    if command -v busctl >/dev/null 2>&1; then
      busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig >/dev/null 2>&1 || true
    fi
    if command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet plasma-krunner.service 2>/dev/null; then
      systemctl --user restart plasma-krunner.service >/dev/null 2>&1 || true
    fi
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

find_krunner_python() {
  local candidates=()
  [[ -x /usr/bin/python3 ]] && candidates+=("/usr/bin/python3")
  if [[ -n "${RECOLL_PYTHON:-}" && "${RECOLL_PYTHON}" != "/usr/bin/python3" ]]; then
    candidates+=("${RECOLL_PYTHON}")
  fi
  if command -v python3 >/dev/null 2>&1; then
    local path_py
    path_py="$(command -v python3)"
    if [[ "${path_py}" != "/usr/bin/python3" && "${path_py}" != "${RECOLL_PYTHON:-}" ]]; then
      candidates+=("${path_py}")
    fi
  fi

  local py
  for py in "${candidates[@]}"; do
    if [[ -x "${py}" ]] && "${py}" -c "import dbus, dbus.mainloop.glib, dbus.service; from gi.repository import GLib" >/dev/null 2>&1; then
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
  "${py_exec}" - "$template_file" "$out_file" "$py_exec" "$REPO_DIR" "$HOME" "$KRUNNER_TRIGGER" <<'PYEOF'
import re
import sys

tpl_path, out_path, py_exec, repo_dir, home_dir, trigger = sys.argv[1:7]
chars = [f"[{c.lower()}{c.upper()}]" if c.isalpha() else re.escape(c) for c in trigger]
prefix = "".join(chars)
if len(trigger) == 1:
    krunner_regex = rf"^{prefix}\s+.*$"
    krunner_min_len = "2"
else:
    krunner_regex = rf"^{prefix}(?:\s+.*)?$"
    krunner_min_len = str(len(trigger))

with open(tpl_path, "r", encoding="utf-8") as fh:
    content = fh.read()
content = (
    content.replace("__PYTHON__", py_exec)
    .replace("__REPO_DIR__", repo_dir)
    .replace("__HOME__", home_dir)
    .replace("__KRUNNER_TRIGGER__", trigger)
    .replace("__KRUNNER_REGEX__", krunner_regex)
    .replace("__KRUNNER_MIN_LEN__", krunner_min_len)
)
with open(out_path, "w", encoding="utf-8") as fh:
    fh.write(content)
PYEOF
}

link_dir_safe() {
  local src="$1"
  local dest="$2"
  mkdir -p "$(dirname "${dest}")"
  if [[ -L "${dest}" || ! -e "${dest}" ]]; then
    ln -sfn "${src}" "${dest}"
    echo "  Linked ${dest} -> ${src}"
  else
    echo "  Warning: ${dest} exists and is not a symlink; skipping." >&2
  fi
}

detect_harnesses() {
  local found=()
  if [[ -d "${HOME}/.gemini" ]] || command -v agy >/dev/null 2>&1; then
    found+=("antigravity")
  fi
  if [[ -d "${HOME}/.claude" ]] || command -v claude >/dev/null 2>&1; then
    found+=("claude")
  fi
  if [[ -d "${HOME}/.codex" ]] || command -v codex >/dev/null 2>&1; then
    found+=("codex")
  fi
  if [[ -d "${HOME}/.config/opencode" ]] || command -v opencode >/dev/null 2>&1; then
    found+=("opencode")
  fi
  printf '%s\n' "${found[@]+"${found[@]}"}"
}

prompt_yn() {
  local prompt="$1"
  local default="${2:-y}"
  local reply=""
  if [[ "${default}" == "y" ]]; then
    read -r -p "${prompt} [Y/n] " reply || true
    [[ -z "${reply}" || "${reply}" =~ ^[Yy]$ ]]
  else
    read -r -p "${prompt} [y/N] " reply || true
    [[ "${reply}" =~ ^[Yy]$ ]]
  fi
}

harness_label() {
  case "$1" in
    antigravity) echo "Antigravity (full plugin: MCP server + /recoll skill)" ;;
    claude)      echo "Claude Code (/recoll skill + MCP registration)" ;;
    codex)       echo "Codex CLI (/recoll skill + MCP registration)" ;;
    opencode)    echo "OpenCode (/recoll skill, /recoll command + MCP in opencode.json)" ;;
    *)           echo "$1" ;;
  esac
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

SELECTED_HARNESSES=()
INSTALLED_HARNESSES=()

if [[ "${INSTALL_PLUGIN}" -eq 1 ]]; then
  if [[ -n "${HARNESSES_ARG}" ]]; then
    if [[ "${HARNESSES_ARG}" == "none" ]]; then
      SELECTED_HARNESSES=()
    elif [[ "${HARNESSES_ARG}" == "all" ]]; then
      SELECTED_HARNESSES=("antigravity" "claude" "codex" "opencode")
    else
      IFS=',' read -r -a raw_list <<< "${HARNESSES_ARG}"
      for item in "${raw_list[@]}"; do
        clean="$(echo "${item}" | tr '[:upper:]' '[:lower:]' | xargs)"
        case "${clean}" in
          antigravity|claude|codex|opencode)
            SELECTED_HARNESSES+=("${clean}")
            ;;
          "")
            ;;
          *)
            echo "Error: Unknown harness '${clean}'. Valid values: antigravity, claude, codex, opencode, all, none." >&2
            exit 1
            ;;
        esac
      done
    fi
  else
    mapfile -t DETECTED_HARNESSES < <(detect_harnesses)
    if [[ "${#DETECTED_HARNESSES[@]}" -eq 0 ]]; then
      echo "No supported LLM harnesses detected (checked: Antigravity, Claude Code, Codex CLI, OpenCode)."
      echo "  Tip: pass --harnesses antigravity,claude,codex,opencode to install explicitly."
    elif [[ "${AUTO_YES}" -eq 1 || ! -t 0 ]]; then
      echo "Auto-detected harnesses: ${DETECTED_HARNESSES[*]}"
      SELECTED_HARNESSES=("${DETECTED_HARNESSES[@]}")
    else
      echo ""
      echo "Detected LLM harnesses:"
      for h in "${DETECTED_HARNESSES[@]}"; do
        if prompt_yn "  Install for $(harness_label "${h}")?" "y"; then
          SELECTED_HARNESSES+=("${h}")
        fi
      done
    fi
  fi

  for h in "${SELECTED_HARNESSES[@]+"${SELECTED_HARNESSES[@]}"}"; do
    case "${h}" in
      antigravity)
        echo "Installing for Antigravity..."
        render_template \
          "${REPO_DIR}/plugin/mcp_config.json.template" \
          "${REPO_DIR}/plugin/mcp_config.json" \
          "${RECOLL_PYTHON}"
        if [[ -L "${ANTIGRAVITY_LEGACY_DEST}" ]]; then
          rm -f "${ANTIGRAVITY_LEGACY_DEST}"
          echo "  Migrated legacy symlink: removed ${ANTIGRAVITY_LEGACY_DEST}"
        fi
        link_dir_safe "${REPO_DIR}/plugin" "${ANTIGRAVITY_PLUGIN_DEST}"
        INSTALLED_HARNESSES+=("antigravity")
        ;;
      claude)
        echo "Installing for Claude Code..."
        link_dir_safe "${SKILL_SRC}" "${CLAUDE_SKILL_DEST}"
        if command -v claude >/dev/null 2>&1; then
          if [[ "${AUTO_YES}" -eq 1 || ! -t 0 ]] || prompt_yn "  Register ${PLUGIN_NAME} MCP server via 'claude mcp add --scope user'?" "y"; then
            if claude mcp add --scope user "${PLUGIN_NAME}" -- "${RECOLL_PYTHON}" "${MCP_SERVER_SCRIPT}"; then
              echo "  Registered MCP server in Claude Code (user scope)."
            else
              echo "  Note: 'claude mcp add' failed (it may already be registered)."
            fi
          fi
        else
          echo "  Note: 'claude' CLI not in PATH. To register the MCP server, run:"
          echo "    claude mcp add --scope user ${PLUGIN_NAME} -- ${RECOLL_PYTHON} ${MCP_SERVER_SCRIPT}"
        fi
        INSTALLED_HARNESSES+=("claude")
        ;;
      codex)
        echo "Installing for Codex CLI..."
        link_dir_safe "${SKILL_SRC}" "${CODEX_SKILL_DEST}"
        if command -v codex >/dev/null 2>&1; then
          if [[ "${AUTO_YES}" -eq 1 || ! -t 0 ]] || prompt_yn "  Register ${PLUGIN_NAME} MCP server via 'codex mcp add'?" "y"; then
            if codex mcp add "${PLUGIN_NAME}" -- "${RECOLL_PYTHON}" "${MCP_SERVER_SCRIPT}"; then
              echo "  Registered MCP server in Codex CLI."
            else
              echo "  Note: 'codex mcp add' failed (it may already be registered)."
            fi
          fi
        else
          echo "  Note: 'codex' CLI not in PATH. Add this to ~/.codex/config.toml:"
          echo "    [mcp_servers.${PLUGIN_NAME}]"
          echo "    command = \"${RECOLL_PYTHON}\""
          echo "    args = [\"${MCP_SERVER_SCRIPT}\"]"
        fi
        INSTALLED_HARNESSES+=("codex")
        ;;
      opencode)
        echo "Installing for OpenCode..."
        link_dir_safe "${SKILL_SRC}" "${OPENCODE_SKILL_DEST}"
        mkdir -p "$(dirname "${OPENCODE_CMD_DEST}")"
        cat > "${OPENCODE_CMD_DEST}" <<'CMDEOF'
---
description: Semantic search over your local Recoll document archive
---

Use the `recoll` skill and the `recoll_search` MCP tools (`recoll_batch_search`, `recoll_excerpt`, `recoll_open`, `recoll_info`) to fulfill this request:

$ARGUMENTS
CMDEOF
        echo "  Installed /recoll slash command: ${OPENCODE_CMD_DEST}"

        if [[ -f "${HOME}/.config/opencode/opencode.jsonc" && ! -f "${OPENCODE_CONFIG_DEST}" ]]; then
          echo "  Detected ~/.config/opencode/opencode.jsonc (with comments); add this under \"mcp\":"
          echo "    \"${PLUGIN_NAME}\": {"
          echo "      \"type\": \"local\","
          echo "      \"command\": [\"${RECOLL_PYTHON}\", \"${MCP_SERVER_SCRIPT}\"],"
          echo "      \"enabled\": true"
          echo "    }"
        elif "${RECOLL_PYTHON}" - "${OPENCODE_CONFIG_DEST}" "${PLUGIN_NAME}" "${LEGACY_PLUGIN_NAME}" "${RECOLL_PYTHON}" "${MCP_SERVER_SCRIPT}" <<'PYEOF'
import json, os, sys
cfg_path, name, legacy_name, py_exec, server_script = sys.argv[1:6]
if os.path.isfile(cfg_path):
    with open(cfg_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("opencode.json root must be a JSON object")
else:
    data = {"$schema": "https://opencode.ai/config.json"}

mcp = data.get("mcp")
if mcp is None:
    mcp = {}
    data["mcp"] = mcp
elif not isinstance(mcp, dict):
    raise ValueError("'mcp' in opencode.json must be a JSON object")

if legacy_name != name:
    mcp.pop(legacy_name, None)

mcp[name] = {
    "type": "local",
    "command": [py_exec, server_script],
    "enabled": True,
}
os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
with open(cfg_path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2)
    fh.write("\n")
PYEOF
        then
          echo "  Configured '${PLUGIN_NAME}' MCP server in ${OPENCODE_CONFIG_DEST}"
        else
          echo "  Could not auto-update ${OPENCODE_CONFIG_DEST} (it may contain JSONC comments). Add under \"mcp\":" >&2
          echo "    \"${PLUGIN_NAME}\": {" >&2
          echo "      \"type\": \"local\"," >&2
          echo "      \"command\": [\"${RECOLL_PYTHON}\", \"${MCP_SERVER_SCRIPT}\"]," >&2
          echo "      \"enabled\": true" >&2
          echo "    }" >&2
        fi
        INSTALLED_HARNESSES+=("opencode")
        ;;
    esac
  done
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
  else
    # If .venv was previously created without pip (e.g. before python3.X-venv was installed),
    # try bootstrapping pip now before falling back to uv / system pip.
    if ! "${VENV_DIR}/bin/python" -m pip --version >/dev/null 2>&1; then
      "${VENV_DIR}/bin/python" -m ensurepip --upgrade >/dev/null 2>&1 || true
    fi

    if "${VENV_DIR}/bin/python" -m pip --version >/dev/null 2>&1; then
      "${VENV_DIR}/bin/python" -m pip install -r "${REPO_DIR}/requirements.txt"
    elif command -v uv >/dev/null 2>&1; then
      uv pip install --python "${VENV_DIR}/bin/python" -r "${REPO_DIR}/requirements.txt"
    elif "${RECOLL_PYTHON}" -m pip --version >/dev/null 2>&1; then
      "${RECOLL_PYTHON}" -m pip install --target "$("${VENV_DIR}/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" -r "${REPO_DIR}/requirements.txt"
    else
      PY_VER="$("${RECOLL_PYTHON}" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
      rm -rf "${VENV_DIR}"
      cat >&2 <<EOF
Error: Could not bootstrap pip inside .venv and 'uv' was not found.
On Debian/Ubuntu, install:
  sudo apt install python${PY_VER}-venv
(or install 'uv'), then re-run ./install.sh.
EOF
      exit 1
    fi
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

INSTALLED_KRUNNER=0
SHOULD_INSTALL_KRUNNER=0
if [[ "${INSTALL_KRUNNER}" == "1" ]]; then
  SHOULD_INSTALL_KRUNNER=1
elif [[ "${INSTALL_KRUNNER}" == "auto" && "${INSTALL_TUI}" -eq 1 ]]; then
  if command -v krunner >/dev/null 2>&1 || [[ "${XDG_CURRENT_DESKTOP:-}" == *KDE* ]]; then
    SHOULD_INSTALL_KRUNNER=1
  fi
fi

if [[ "${SHOULD_INSTALL_KRUNNER}" -eq 1 ]]; then
  if KRUNNER_PYTHON="$(find_krunner_python)"; then
    mkdir -p "${BIN_DIR}" "${KRUNNER_DBUS_DIR}" "${KRUNNER_PLUGIN_DIR}"
    cat > "${KRUNNER_BIN_DEST}" <<EOF
#!/usr/bin/env bash
exec "${KRUNNER_PYTHON}" "${REPO_DIR}/tui/recoll_tui_krunner.py" \\
  --trigger "${KRUNNER_TRIGGER}" \\
  --recoll-tui "${BIN_DEST}" \\
  --icon "${REPO_DIR}/assets/recoll-tui-icon.png" \\
  "\$@"
EOF
    chmod +x "${KRUNNER_BIN_DEST}"
    echo "  Installed KRunner launcher: ${KRUNNER_BIN_DEST}"

    if [[ -f "${KRUNNER_LEGACY_BIN_DEST}" ]]; then
      rm -f "${KRUNNER_LEGACY_BIN_DEST}"
      echo "  Migrated legacy launcher: removed ${KRUNNER_LEGACY_BIN_DEST}"
    fi

    render_template \
      "${REPO_DIR}/assets/org.recoll.tui.krunner.service.template" \
      "${KRUNNER_DBUS_DEST}" \
      "${RECOLL_PYTHON}"
    echo "  Installed KRunner D-Bus service: ${KRUNNER_DBUS_DEST}"

    render_template \
      "${REPO_DIR}/assets/recoll-tui-krunner.desktop.template" \
      "${KRUNNER_PLUGIN_DEST}" \
      "${RECOLL_PYTHON}"
    echo "  Installed KRunner plugin: ${KRUNNER_PLUGIN_DEST} (trigger: '${KRUNNER_TRIGGER}')"

    # Stop any previous runner instance so D-Bus activates the newly installed one cleanly
    pkill -f "${KRUNNER_LEGACY_BIN_DEST}" >/dev/null 2>&1 || true
    pkill -f "${KRUNNER_BIN_DEST}" >/dev/null 2>&1 || true
    pkill -f "recoll_tui_krunner.py" >/dev/null 2>&1 || true
    if command -v busctl >/dev/null 2>&1; then
      busctl --user call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig >/dev/null 2>&1 || true
    fi
    if command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet plasma-krunner.service 2>/dev/null; then
      systemctl --user restart plasma-krunner.service >/dev/null 2>&1 || true
    fi
    INSTALLED_KRUNNER=1
  else
    echo "  Note: Skipping KDE KRunner plugin (Python 3 with 'dbus' and 'gi' not found)."
    echo "        Install python3-dbus and python3-gi, then re-run ./install.sh."
  fi
fi

echo ""
echo "Installation complete!"
if [[ "${#INSTALLED_HARNESSES[@]}" -gt 0 ]]; then
  echo "  - Installed harnesses: ${INSTALLED_HARNESSES[*]}"
fi
if [[ "${INSTALL_TUI}" -eq 1 ]]; then
  echo "  - Offline TUI:         run 'recoll-tui'"
fi
if [[ "${INSTALLED_KRUNNER}" -eq 1 ]]; then
  echo "  - KDE KRunner plugin:  type '${KRUNNER_TRIGGER} <query>' in KRunner"
fi
