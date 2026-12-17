<p align="center">
  <img src="assets/recoll-tui-icon.png" alt="recoll-tui African wild dog mascot" width="180" />
</p>

# Recoll File Hunter (MCP Plugin + Offline TUI)

A local semantic document search toolkit for **Linux** combining:
- A zero-dependency global Antigravity plugin (`recoll_search`) with a pure-stdlib Stdio MCP server (`recoll_mcp_server.py`) and `/recoll` skill.
- An offline colored Textual TUI (`recoll-tui`) with automatic local Ollama / `llama-server` discovery and a Recoll-only fallback mode.

Languages are **auto-detected** from your `~/.recoll/recoll.conf` (`indexstemminglanguages`) and can be customized via `--languages` or `~/.config/recoll-tui/config.json`.

## Installation (Linux)

### Prerequisites
- **Recoll** and its Python 3 bindings (`python3-recoll`), with an indexed `~/.recoll` archive:
  ```bash
  # Debian / Ubuntu
  sudo apt install recoll python3-recoll

  # Fedora
  sudo dnf install recoll python3-recoll

  # Arch / Manjaro
  sudo pacman -S recoll
  ```
- *(Optional, for TUI LLM query expansion & reranking)* **Ollama** (`localhost:11434`) or **`llama-server`** (`localhost:8080/v1`).

### Quick Install

```bash
git clone https://github.com/BacAmorim/recoll-file-hunter.git
cd recoll-file-hunter
./install.sh
```

`install.sh` automatically:
1. Detects a Python 3 interpreter that can `import recoll`.
2. Detects installed LLM harnesses (**Antigravity**, **Claude Code**, **Codex CLI**, **OpenCode**) and prompts to install the `/recoll` skill (and MCP config/registration) for each:
   - **Antigravity:** generates `plugin/mcp_config.json` and links `plugin/` to `~/.gemini/config/plugins/recoll_search`.
   - **Claude Code:** links the skill to `~/.claude/skills/recoll` and optionally runs `claude mcp add --scope user`.
   - **Codex CLI:** links the skill to `~/.agents/skills/recoll` and optionally runs `codex mcp add`.
   - **OpenCode:** links the skill to `~/.config/opencode/skills/recoll`, installs `/recoll` to `~/.config/opencode/commands/recoll.md`, and registers the MCP server in `~/.config/opencode/opencode.json`.
3. Creates `.venv` (with `--system-site-packages`) and installs `textual` and `Pillow`.
4. Installs the `~/.local/bin/recoll-tui` launcher and `~/.local/share/applications/recoll-tui.desktop` entry.
5. On KDE Plasma, auto-installs the KRunner D-Bus plugin (`recoll-tui-krunner`) so you can launch searches directly from KRunner with `rh <query>`.

Useful flags:
- `--harnesses antigravity,claude,codex,opencode` (or `all` / `none`) to choose harnesses non-interactively
- `-y` / `--yes` to accept all auto-detected harnesses without prompting
- `--krunner`, `--no-krunner`, `--krunner-trigger <word>` (default: `rh`)
- `--no-plugin`, `--no-tui`, `--no-desktop`, `--python /usr/bin/python3`, or `--uninstall`

## Using in Antigravity

1. **Run a search** directly in any conversation:
   - **Explicit slash command:** `/recoll find my notes and PDFs on a topic`
   - **Natural language:** *"Search my local books and papers for ..."*
   - **Native opening follow-ups:** *"open #1"*, *"open #1 pdf"*, or *"open #1 folder"* launches your default native app (`xdg-open`) or reveals the file in your file manager (`dolphin`, `nautilus`, or `xdg-open`).
2. **Optional toggling:** Open **Customizations** → **Recoll Search** (`recoll_search`) to disable or re-enable it anytime without restarting.

Because the plugin uses typed MCP tools instead of shell commands, searches run without terminal permission prompts.

## Using in Other MCP Clients

`plugin/scripts/recoll_mcp_server.py` is a standard, zero-dependency **Stdio JSON-RPC 2.0 MCP server** (supporting protocol versions `2024-11-05`, `2025-03-26`, and `2025-06-18`) and works in any MCP-compatible client (Claude Desktop, Claude Code, Cursor, VS Code, Gemini CLI, Codex CLI, Zed, etc.).

Add it to your client's MCP configuration using a Python 3 interpreter that can `import recoll`:

```json
{
  "mcpServers": {
    "recoll_search": {
      "command": "/usr/bin/python3",
      "args": ["/path/to/recoll-file-hunter/plugin/scripts/recoll_mcp_server.py"]
    }
  }
}
```

For example, in **Claude Code**:

```bash
claude mcp add recoll_search -- /usr/bin/python3 /path/to/recoll-file-hunter/plugin/scripts/recoll_mcp_server.py
```

*(Optional)* You can also copy or symlink `plugin/skills/recoll/SKILL.md` into clients that support agent skills (e.g. `~/.claude/skills/recoll/SKILL.md`) for the guided query-expansion and semantic reranking workflow.

## Offline Colored TUI (`recoll-tui`)

Launch the colored interactive Textual TUI (installed at `~/.local/bin/recoll-tui`):

```bash
recoll-tui
recoll-tui "your search query"
recoll-tui houston states --ext pdf lyx --prefer lyx
recoll-tui --model qwen3.5:9b
recoll-tui --backend http://localhost:8080/v1
recoll-tui --languages english,french
recoll-tui --no-llm
```

- **CLI extension filters (`--ext` / `--prefer`):** Pass `--ext pdf lyx` (or `--ext pdf,lyx`, alias `--restrict`) to hard-filter results and `--prefer lyx` to boost preferred extensions for that session without overwriting your saved defaults in `~/.config/recoll-tui/config.json`.
- **KDE KRunner integration (`recoll-tui-krunner`):** On KDE Plasma, `install.sh` automatically installs a KRunner D-Bus plugin (requires `python3-dbus` and `python3-gi`) triggered by **`rh`** (customizable via `--krunner-trigger`):
  - `rh houston states` — open `recoll-tui` and run the search immediately
  - `rh houston states --ext pdf lyx --prefer lyx` — restrict to `.pdf`/`.lyx` and boost `.lyx`
  - `rh` — open `recoll-tui` with an empty search box

- **Configurable languages:** By default, `recoll-tui` auto-detects `indexstemminglanguages` from `~/.recoll/recoll.conf`. You can override them with `--languages english,spanish` or by setting `"languages": ["english", "spanish"]` in `~/.config/recoll-tui/config.json`. When multiple languages are configured, a checkbox in the header lets you toggle automatic extra-language query expansion on/off.
- **Local model discovery:** Automatically detects running **Ollama** (`localhost:11434`) and **`llama-server`** (`localhost:8080/v1`) models in the model selector, plus an instant **Recoll-only (No LLM)** mode.
- **File type controls:** Dedicated **Restrict (only)** (hard filter) and **Prefer (boost)** (soft recall + RRF/rerank boost) rows with `.pdf`, `.lyx`, `.tex` presets plus custom `Other:` extension inputs (e.g. `md, odt, docx`). Strict Restrict semantics warn automatically if a preferred extension is excluded by Restrict.
- **Desktop launcher & mascot:** Installed at `~/.local/share/applications/recoll-tui.desktop` (generated from `assets/recoll-tui.desktop.template`) with the transparent low-poly African wild dog icon (`assets/recoll-tui-icon.png`), while the TUI header and welcome screen render the crisp pixel-art sprites (`assets/recoll-tui-pixel-18x18.png` and `assets/recoll-tui-pixel-36x36.png`).
- **Mouse & Keyboard:** Click `Open`, `PDF`, `Folder`, `Copy File`, `Copy Dir`, or `Peek` directly on any card, or use `/` (search), `↑`/`↓` or `j`/`k` (navigate), `o`/`Enter` (open), `p` (companion PDF), `f` (Folder), `c` / `C` (copy file/dir), `e` (peek excerpt), `m` (model), `r` (refresh models), `t` (cycle color theme), `q` (quit).

## Standalone Terminal Usage

You can still invoke `recoll_search.py` directly from your terminal using `/usr/bin/python3` (not conda `python3`, which lacks `recoll`):

```bash
# Inspect Recoll index metadata and stemming languages
/usr/bin/python3 plugin/scripts/recoll_search.py info

# Multi-query bilingual search with RRF fusion, title_hint boosting, and .lyx title/PDF detection
/usr/bin/python3 plugin/scripts/recoll_search.py batch-search --stdin-json <<'EOF'
{
  "title_hint": "Peierls substitution",
  "queries": [
    {"query": "\"peierls substitution\"", "ext": ["lyx"], "weight": 1.2, "stemlang": "english", "field": "any"},
    {"query": "\"peierls substitution\" derivation", "weight": 1.0, "stemlang": "english", "field": "any"},
    {"query": "\"substituição de peierls\"", "weight": 1.0, "stemlang": "portuguese", "field": "any"}
  ],
  "filters": {"ext": ["lyx", "pdf"]},
  "top_k": 10
}
EOF

# Single sorted query
/usr/bin/python3 plugin/scripts/recoll_search.py search "quantum hall" --ext pdf --sort-by mtime --desc --limit 10

# Bounded text excerpt from one or more document UDIs in a single call
/usr/bin/python3 plugin/scripts/recoll_search.py excerpt --udi "<udi1>" --udi "<udi2>" --terms "berry,curvature" --max-chars 2500

# Open a file in its native app, its companion PDF, or reveal in your file manager
/usr/bin/python3 plugin/scripts/recoll_search.py open --path "/path/to/notes.lyx"
/usr/bin/python3 plugin/scripts/recoll_search.py open --path "/path/to/notes.lyx" --pdf
/usr/bin/python3 plugin/scripts/recoll_search.py open --path "/path/to/notes.lyx" --folder
```

## Components

- `install.sh` — Linux installer for both the Antigravity plugin and `recoll-tui`.
- `plugin/plugin.json` — Antigravity plugin manifest (`recoll_search`).
- `plugin/mcp_config.json.template` — Template used by `install.sh` to generate `plugin/mcp_config.json`.
- `plugin/scripts/recoll_mcp_server.py` — Pure-stdlib JSON-RPC 2.0 Stdio MCP server exposing `recoll_batch_search`, `recoll_excerpt`, `recoll_open`, and `recoll_info`.
- `plugin/scripts/recoll_search.py` — Core Recoll query/RRF/LyX-title/excerpt/open engine (also usable directly as a terminal CLI).
- `plugin/skills/recoll/SKILL.md` — `/recoll` skill instructions (installed globally via `~/.gemini/config/plugins/recoll_search`).
- `tui/recoll_tui.py`, `tui/llm_client.py`, & `tui/recoll_tui_krunner.py` — Offline colored Textual TUI (`recoll-tui`), local Ollama/`llama-server` discovery, and KDE KRunner D-Bus plugin (`recoll-tui-krunner`).
- `assets/recoll-tui-icon.png`, `assets/recoll-tui-pixel-36x36.png`, `assets/recoll-tui-pixel-18x18.png`, `assets/recoll-tui-logo.jpg`, `assets/recoll-tui.desktop.template`, `assets/recoll-tui-krunner.desktop.template`, & `assets/org.recoll.tui.krunner.service.template` — Mascot assets and Linux desktop / KDE KRunner launcher templates.
- `tests/test_recoll_search.py` & `tests/test_tui.py` — Unit and headless integration tests for the search engine, MCP server, and TUI.

## Running Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```
