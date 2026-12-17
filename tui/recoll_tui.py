#!/usr/bin/env python3
"""Colored offline Textual TUI for semantic Recoll search + local LLM models."""

import argparse
import asyncio
from functools import lru_cache
import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any

from rich.markup import escape as rich_escape
from rich.style import Style
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Center, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Footer, Header, Input, Select, Static
from textual.worker import get_current_worker

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_SCRIPTS_DIR = os.path.join(REPO_ROOT, "plugin", "scripts")
if PLUGIN_SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_SCRIPTS_DIR)
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import recoll_search as rs  # noqa: E402
from tui import llm_client as llm  # noqa: E402

CONFIG_PATH = os.path.expanduser("~/.config/recoll-tui/config.json")
MASCOT_PIXEL_PATH = os.path.join(REPO_ROOT, "assets", "recoll-tui-pixel-36x36.png")
MASCOT_HEADER_PIXEL_PATH = os.path.join(
    REPO_ROOT, "assets", "recoll-tui-pixel-18x18.png"
)
MASCOT_ICON_PATH = os.path.join(REPO_ROOT, "assets", "recoll-tui-icon.png")
EXT_PRESETS: tuple[str, ...] = ("pdf", "lyx", "tex")
CURATED_THEMES = [
    "tokyo-night",
    "catppuccin-mocha",
    "nord",
    "dracula",
    "gruvbox",
    "textual-light",
]


@lru_cache(maxsize=8)
def render_mascot_art(
    width: int = 18,
    image_path: str = MASCOT_PIXEL_PATH,
    pixel_art: bool = True,
) -> Text | None:
    """Render the transparent PNG mascot into truecolor Unicode half-block art."""
    if width < 2:
        return None
    resolved_path = image_path
    if not os.path.isfile(resolved_path):
        if image_path == MASCOT_PIXEL_PATH and os.path.isfile(MASCOT_ICON_PATH):
            resolved_path = MASCOT_ICON_PATH
            pixel_art = False
        else:
            return None
    try:
        from PIL import Image

        with Image.open(resolved_path) as raw_img:
            img = raw_img.convert("RGBA")
            alpha_mask = img.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
            bbox = alpha_mask.getbbox()
            if bbox:
                img = img.crop(bbox)
            cw, ch = img.size
            if cw <= 0 or ch <= 0:
                return None
            # Each terminal cell displays 1x2 image pixels (~1:1 visual aspect).
            height_px = max(2, int(round(width * (ch / cw))))
            if height_px % 2 != 0:
                height_px += 1
            if (cw, ch) == (width, height_px):
                resized = img
            elif pixel_art and cw >= width and ch >= height_px:
                # Alpha-aware box downsampling keeps pixel sprites symmetric and halo-free.
                src_px = img.load()
                resized = Image.new("RGBA", (width, height_px), (0, 0, 0, 0))
                dst_px = resized.load()
                for dy in range(height_px):
                    y0 = int(dy * ch / height_px)
                    y1 = max(y0 + 1, int((dy + 1) * ch / height_px))
                    for dx in range(width):
                        x0 = int(dx * cw / width)
                        x1 = max(x0 + 1, int((dx + 1) * cw / width))
                        opaque: list[tuple[int, int, int]] = []
                        total = 0
                        for sy in range(y0, min(ch, y1)):
                            for sx in range(x0, min(cw, x1)):
                                total += 1
                                r, g, b, a = src_px[sx, sy]
                                if a >= 128:
                                    opaque.append((r, g, b))
                        if opaque and len(opaque) * 2 >= total:
                            r = round(sum(c[0] for c in opaque) / len(opaque))
                            g = round(sum(c[1] for c in opaque) / len(opaque))
                            b = round(sum(c[2] for c in opaque) / len(opaque))
                            dst_px[dx, dy] = (r, g, b, 255)
            else:
                resized = img.resize((width, height_px), Image.Resampling.LANCZOS)
            px = resized.load()
    except Exception:
        return None

    alpha_thresh = 128 if pixel_art else 96
    art = Text(no_wrap=True)
    for y in range(0, height_px, 2):
        if y > 0:
            art.append("\n")
        for x in range(width):
            r1, g1, b1, a1 = px[x, y]
            r2, g2, b2, a2 = px[x, y + 1]
            top_on = a1 >= alpha_thresh
            bot_on = a2 >= alpha_thresh
            if top_on and bot_on:
                art.append(
                    "▀",
                    style=Style(
                        color=f"rgb({r1},{g1},{b1})",
                        bgcolor=f"rgb({r2},{g2},{b2})",
                    ),
                )
            elif top_on:
                art.append("▀", style=Style(color=f"rgb({r1},{g1},{b1})"))
            elif bot_on:
                art.append("▄", style=Style(color=f"rgb({r2},{g2},{b2})"))
            else:
                art.append(" ")
    return art


def load_tui_config(path: str | None = None) -> dict[str, Any]:
    """Load persisted TUI preferences (model, theme, default filters, languages)."""
    cfg_path = path or CONFIG_PATH
    defaults: dict[str, Any] = {
        "model_id": "",
        "theme": "tokyo-night",
        "restrict_exts": [],
        "restrict_other": "",
        "prefer_exts": [],
        "prefer_other": "",
        "languages": [],
        "skip_extra_langs": False,
    }
    if not os.path.isfile(cfg_path):
        return defaults
    try:
        with open(cfg_path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if isinstance(loaded, dict):
            defaults.update(loaded)
            # Migrate legacy ext_lyx / ext_pdf booleans if restrict_exts was not saved yet
            if "restrict_exts" not in loaded:
                migrated: list[str] = []
                if loaded.get("ext_pdf"):
                    migrated.append("pdf")
                if loaded.get("ext_lyx"):
                    migrated.append("lyx")
                defaults["restrict_exts"] = migrated
            # Migrate legacy en_only boolean to skip_extra_langs
            if "skip_extra_langs" not in loaded and "en_only" in loaded:
                defaults["skip_extra_langs"] = bool(loaded.get("en_only"))
    except Exception:
        pass
    defaults["restrict_exts"] = llm.parse_ext_list(defaults.get("restrict_exts"))
    defaults["prefer_exts"] = llm.parse_ext_list(defaults.get("prefer_exts"))
    defaults["restrict_other"] = str(defaults.get("restrict_other") or "")
    defaults["prefer_other"] = str(defaults.get("prefer_other") or "")
    defaults["languages"] = llm.parse_lang_list(defaults.get("languages"))
    defaults["skip_extra_langs"] = bool(defaults.get("skip_extra_langs"))
    return defaults


def save_tui_config(data: dict[str, Any], path: str | None = None) -> None:
    """Persist TUI preferences to ~/.config/recoll-tui/config.json."""
    cfg_path = path or CONFIG_PATH
    try:
        os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
        with open(cfg_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
    except Exception:
        pass


def copy_to_system_clipboard(text: str, app: App | None = None) -> bool:
    """Copy text using KDE Klipper / Wayland / X11 tools plus Textual OSC 52."""
    copied = False
    if app is not None:
        try:
            app.copy_to_clipboard(text)
            copied = True
        except Exception:
            pass

    commands: list[tuple[list[str], str | None]] = []
    if shutil.which("qdbus6"):
        commands.append(
            (["qdbus6", "org.kde.klipper", "/klipper", "setClipboardContents", text], None)
        )
    if shutil.which("wl-copy"):
        commands.append((["wl-copy"], text))
    if shutil.which("xclip"):
        commands.append((["xclip", "-selection", "clipboard"], text))
    if shutil.which("xsel"):
        commands.append((["xsel", "--clipboard", "--input"], text))

    for cmd, stdin_data in commands:
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_data,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
            if proc.returncode == 0:
                return True
        except Exception:
            continue
    return copied


def _ext_badge_markup(doc: dict[str, Any]) -> str:
    path = doc.get("path") or doc.get("filename") or ""
    ext = os.path.splitext(path)[1].lstrip(".").upper()
    if not ext:
        mtype = (doc.get("mtype") or "").split("/")[-1].upper()
        ext = mtype[:6] if mtype else "DOC"

    if ext == "LYX":
        return "[bold cyan]\\[LYX][/]"
    if ext == "PDF":
        return "[bold red]\\[PDF][/]"
    if ext == "TEX":
        return "[bold green]\\[TEX][/]"
    if ext == "MD":
        return "[bold blue]\\[MD][/]"
    if ext in ("ODT", "ODF"):
        return f"[bold bright_cyan]\\[{ext}][/]"
    if ext == "DOCX":
        return "[bold bright_blue]\\[DOCX][/]"
    if ext == "DJVU":
        return "[bold yellow]\\[DJVU][/]"
    return f"[bold magenta]\\[{rich_escape(ext)}][/]"


class ExcerptModal(ModalScreen[None]):
    """Modal overlay displaying extracted document text windows."""

    BINDINGS = [
        Binding("escape", "dismiss_modal", "Close"),
        Binding("q", "dismiss_modal", "Close"),
    ]

    DEFAULT_CSS = """
    ExcerptModal {
        align: center middle;
    }
    #excerpt-dialog {
        width: 88%;
        height: 82%;
        background: $surface;
        border: thick $accent;
        padding: 1 2;
    }
    #excerpt-title {
        text-style: bold;
        color: $accent;
        margin-bottom: 1;
    }
    #excerpt-scroll {
        height: 1fr;
        border: round $primary;
        background: $panel;
        padding: 1;
        margin-bottom: 1;
    }
    #excerpt-actions {
        height: auto;
        align: right middle;
    }
    """

    def __init__(self, title: str, path: str, body_markup: str) -> None:
        super().__init__()
        self._title = title
        self._path = path
        self._body_markup = body_markup

    def compose(self) -> ComposeResult:
        with Vertical(id="excerpt-dialog"):
            yield Static(
                f"[bold]{rich_escape(self._title)}[/]\n[dim]{rich_escape(self._path)}[/]",
                id="excerpt-title",
            )
            with VerticalScroll(id="excerpt-scroll"):
                yield Static(self._body_markup, id="excerpt-body")
            with Horizontal(id="excerpt-actions"):
                yield Button("Close (Esc)", variant="primary", id="close-excerpt")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "close-excerpt":
            self.dismiss(None)

    def action_dismiss_modal(self) -> None:
        self.dismiss(None)


class ResultCard(Vertical):
    """Focusable, colored result card with single-click action buttons."""

    can_focus = True

    DEFAULT_CSS = """
    ResultCard {
        height: auto;
        background: transparent;
        border: none;
        border-bottom: solid $panel;
        border-left: thick transparent;
        padding: 0 1 1 1;
        margin-bottom: 1;
    }
    ResultCard:hover {
        border-left: thick $primary;
    }
    ResultCard:focus, ResultCard.-selected {
        background: $panel;
        border-left: thick $accent;
    }
    ResultCard .card-header {
        margin-top: 0;
        margin-bottom: 0;
    }
    ResultCard .card-paths {
        color: $text-muted;
    }
    ResultCard .card-why {
        color: $success;
    }
    ResultCard .card-snippet {
        color: $text-muted;
        text-style: italic;
    }
    ResultCard .card-buttons {
        height: auto;
        margin-top: 1;
    }
    ResultCard .act-btn {
        min-width: 4;
        height: 1;
        border: none;
        background: transparent;
        padding: 0 1 0 0;
        margin-right: 1;
    }
    ResultCard .act-btn:hover, ResultCard .act-btn:focus {
        background: $surface;
        text-style: bold underline;
    }
    ResultCard .act-open {
        color: $success;
    }
    ResultCard .act-pdf {
        color: $warning;
    }
    ResultCard .act-folder {
        color: $primary;
    }
    ResultCard .act-copy {
        color: $accent;
    }
    ResultCard .act-peek {
        color: $text-muted;
    }
    """

    def __init__(self, index: int, doc: dict[str, Any]) -> None:
        super().__init__(id=f"result-card-{index}")
        self.index = index
        self.doc = doc

    def compose(self) -> ComposeResult:
        doc = self.doc
        title = (doc.get("title") or "").strip() or (doc.get("filename") or "Untitled")
        mtime = doc.get("mtime") or "unknown date"
        badge = _ext_badge_markup(doc)

        extras: list[str] = [f"[dim]{rich_escape(mtime)}[/]"]
        if doc.get("preferred_ext_match"):
            extras.append("[bold $accent]★ pref[/]")
        if doc.get("title_match_score"):
            extras.append(f"[bold yellow]★ title {doc['title_match_score']:.2f}[/]")
        dup_count = int(doc.get("duplicate_count") or 0)
        if dup_count > 0:
            extras.append(f"[dim]+{dup_count} dup[/]")

        header_markup = (
            f"[bold $accent]{self.index + 1}.[/] {badge} "
            f"[bold]{rich_escape(title)}[/]  {' · '.join(extras)}"
        )
        yield Static(header_markup, classes="card-header")

        file_path = doc.get("path") or doc.get("url") or ""
        folder_path = doc.get("folder") or ""
        pdf_path = doc.get("companion_pdf") or ""

        path_lines = [f"[bold]File:[/] [dim]{rich_escape(file_path)}[/]"]
        if pdf_path:
            path_lines.append(f"[bold]PDF:[/]  [dim]{rich_escape(pdf_path)}[/]")
        if folder_path:
            path_lines.append(f"[bold]Dir:[/]  [dim]{rich_escape(folder_path)}[/]")
        yield Static("\n".join(path_lines), classes="card-paths")

        why = (doc.get("why") or "").strip()
        if why:
            yield Static(f"[bold]Why:[/] {rich_escape(why)}", classes="card-why")

        snippets = doc.get("snippets") or []
        if snippets:
            first = snippets[0]
            page = f"[P.{first['page']}] " if first.get("page") else ""
            snip_text = (first.get("text") or "").strip()
            if len(snip_text) > 220:
                snip_text = snip_text[:217].rstrip() + "..."
            yield Static(
                f"{rich_escape(page)}\"{rich_escape(snip_text)}\"",
                classes="card-snippet",
            )

        with Horizontal(classes="card-buttons"):
            yield Button(
                "Open",
                id=f"btn-open-{self.index}",
                classes="act-btn act-open",
                compact=True,
            )
            if pdf_path:
                yield Button(
                    "PDF",
                    id=f"btn-pdf-{self.index}",
                    classes="act-btn act-pdf",
                    compact=True,
                )
            yield Button(
                "Folder",
                id=f"btn-folder-{self.index}",
                classes="act-btn act-folder",
                compact=True,
            )
            yield Button(
                "Copy File",
                id=f"btn-copy-file-{self.index}",
                classes="act-btn act-copy",
                compact=True,
            )
            yield Button(
                "Copy Dir",
                id=f"btn-copy-dir-{self.index}",
                classes="act-btn act-copy",
                compact=True,
            )
            yield Button(
                "Peek",
                id=f"btn-peek-{self.index}",
                classes="act-btn act-peek",
                compact=True,
            )


class RecollTuiApp(App[None]):
    """Colored interactive Textual TUI for offline Recoll semantic search."""

    TITLE = "Recoll Semantic Search"

    CSS = """
    Screen {
        background: $background;
    }
    #top-controls {
        height: auto;
        background: transparent;
        border: none;
        border-bottom: solid $panel;
        padding: 0 1;
        margin: 0 1;
        align: left middle;
    }
    #header-mascot {
        width: auto;
        height: auto;
        padding: 0 2 0 0;
    }
    #controls-col {
        width: 1fr;
        height: auto;
    }
    .row-label {
        width: 17;
        height: 1;
        padding: 0 1 0 0;
        color: $accent;
        text-style: bold;
    }
    .other-label {
        width: auto;
        height: 1;
        padding: 0 1;
        color: $text-muted;
    }
    #search-row {
        height: 1;
        margin-top: 1;
        align: left middle;
    }
    #query-input {
        width: 1fr;
    }
    .top-btn {
        margin-left: 1;
        min-width: 8;
        height: 1;
        border: none;
        background: $surface;
        color: $accent;
        padding: 0 1;
    }
    .top-btn:hover, .top-btn:focus {
        background: $boost;
        text-style: bold underline;
    }
    #search-btn {
        min-width: 10;
        color: $success;
        text-style: bold;
    }
    #hint-row {
        height: 1;
        margin-top: 1;
        align: left middle;
    }
    #title-hint-input {
        width: 1fr;
    }
    #chk-skip-extra-langs {
        width: auto;
        height: 1;
        border: none;
        background: transparent;
        padding: 0;
        margin-left: 2;
    }
    #restrict-row {
        height: 1;
        margin-top: 1;
        align: left middle;
    }
    #prefer-row {
        height: 1;
        margin-top: 0;
        align: left middle;
    }
    .ext-row Checkbox {
        width: auto;
        height: 1;
        border: none;
        background: transparent;
        padding: 0 1 0 0;
        margin-right: 1;
    }
    .other-ext-input {
        width: 1fr;
    }
    #model-row {
        height: 1;
        margin-top: 1;
        margin-bottom: 1;
        align: left middle;
    }
    #model-select {
        width: 1fr;
    }
    #refresh-models-btn {
        min-width: 11;
    }
    #theme-btn {
        min-width: 14;
    }
    #status-bar {
        height: auto;
        margin: 0 1;
        padding: 0 1;
        background: transparent;
        border-left: thick $accent;
        color: $text;
    }
    #results-scroll {
        height: 1fr;
        margin: 1 1 0 1;
        padding: 0;
    }
    #welcome-box {
        width: 100%;
        height: auto;
        align: center top;
        padding-top: 1;
    }
    #welcome-mascot {
        width: auto;
        height: auto;
    }
    #empty-placeholder {
        padding: 1 2;
        color: $text-muted;
        text-align: center;
    }
    """

    BINDINGS = [
        Binding("/", "focus_query", "Search"),
        Binding("up", "prev_result", "Up", show=False),
        Binding("down", "next_result", "Down", show=False),
        Binding("k", "prev_result", "Prev", show=False),
        Binding("j", "next_result", "Next", show=False),
        Binding("o", "open_selected", "Open"),
        Binding("enter", "open_selected", "Open", show=False),
        Binding("p", "open_pdf_selected", "PDF"),
        Binding("f", "open_folder_selected", "Folder"),
        Binding("c", "copy_file_selected", "Copy File"),
        Binding("C", "copy_folder_selected", "Copy Dir"),
        Binding("e", "peek_selected", "Peek"),
        Binding("m", "focus_model", "Model"),
        Binding("r", "refresh_models", "Refresh"),
        Binding("t", "cycle_theme", "Theme"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        initial_query: str = "",
        preferred_model: str = "",
        backend_url: str | None = None,
        no_llm: bool = False,
        initial_theme: str = "",
        confdir: str | None = None,
        languages: list[str] | None = None,
        restrict_exts: list[str] | None = None,
        prefer_exts: list[str] | None = None,
    ) -> None:
        super().__init__()
        self._config = load_tui_config()
        self.initial_query = initial_query.strip()
        self.preferred_model = preferred_model.strip()
        self.backend_url = backend_url
        self.no_llm = no_llm
        self.confdir = confdir
        self._cli_restrict_exts: list[str] | None = (
            llm.parse_ext_list(restrict_exts) if restrict_exts is not None else None
        )
        self._cli_prefer_exts: list[str] | None = (
            llm.parse_ext_list(prefer_exts) if prefer_exts is not None else None
        )
        self._restrict_overridden_by_cli: bool = self._cli_restrict_exts is not None
        self._prefer_overridden_by_cli: bool = self._cli_prefer_exts is not None
        self._initializing: bool = True

        try:
            recoll_conf = rs.parse_recoll_conf(rs.resolve_confdir(self.confdir))
            detected_langs = llm.parse_lang_list(recoll_conf.get("stemming_languages"))
        except Exception:
            detected_langs = []
        self._recoll_langs: list[str] = detected_langs or ["english"]
        cli_langs = llm.parse_lang_list(languages)
        cfg_langs = llm.parse_lang_list(self._config.get("languages"))
        self._effective_langs: list[str] = cli_langs or cfg_langs or self._recoll_langs

        available = set(self.available_themes)
        self._themes = [t for t in CURATED_THEMES if t in available]
        if not self._themes:
            self._themes = sorted(available)

        chosen_theme = initial_theme or self._config.get("theme") or "tokyo-night"
        if chosen_theme not in available:
            chosen_theme = self._themes[0]
        self.theme = chosen_theme

        self._models: list[dict[str, str]] = [dict(llm.RECOLL_ONLY_ENTRY)]
        self._model_by_id: dict[str, dict[str, str]] = {
            llm.RECOLL_ONLY_ENTRY["id"]: dict(llm.RECOLL_ONLY_ENTRY)
        }
        self._results: list[dict[str, Any]] = []
        self._selected_index: int = 0
        self._last_query: str = ""
        self._render_lock = asyncio.Lock()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        header_path = (
            MASCOT_HEADER_PIXEL_PATH
            if os.path.isfile(MASCOT_HEADER_PIXEL_PATH)
            else MASCOT_PIXEL_PATH
        )
        header_art = render_mascot_art(width=18, image_path=header_path)
        if self._cli_restrict_exts is not None:
            saved_restrict = {e for e in self._cli_restrict_exts if e in EXT_PRESETS}
            initial_restrict_other = ", ".join(
                e for e in self._cli_restrict_exts if e not in EXT_PRESETS
            )
        else:
            saved_restrict = set(self._config.get("restrict_exts") or [])
            initial_restrict_other = self._config.get("restrict_other", "")

        if self._cli_prefer_exts is not None:
            saved_prefer = {e for e in self._cli_prefer_exts if e in EXT_PRESETS}
            initial_prefer_other = ", ".join(
                e for e in self._cli_prefer_exts if e not in EXT_PRESETS
            )
        else:
            saved_prefer = set(self._config.get("prefer_exts") or [])
            initial_prefer_other = self._config.get("prefer_other", "")

        with Horizontal(id="top-controls"):
            if header_art is not None:
                yield Static(header_art, id="header-mascot")
            with Vertical(id="controls-col"):
                with Horizontal(id="search-row"):
                    yield Input(
                        value=self.initial_query,
                        placeholder="Ask or search local Recoll archive (e.g. derivation of peierls substitution)...",
                        id="query-input",
                        compact=True,
                    )
                    yield Button(
                        "Search", id="search-btn", classes="top-btn", compact=True
                    )
                with Horizontal(id="hint-row"):
                    yield Static("Title hint:", id="hint-label", classes="row-label")
                    yield Input(
                        placeholder="optional document title words to boost",
                        id="title-hint-input",
                        compact=True,
                    )
                    extra_langs = self._effective_langs[1:]
                    if extra_langs:
                        extra_label = (
                            ", ".join(extra_langs)
                            if len(extra_langs) <= 2
                            else f"{len(extra_langs)} extra langs"
                        )
                        skip_chk = Checkbox(
                            f"Skip auto-{extra_label}",
                            value=bool(self._config.get("skip_extra_langs")),
                            id="chk-skip-extra-langs",
                        )
                        skip_chk.tooltip = (
                            f"Active languages: {', '.join(self._effective_langs)} "
                            "(auto-detected from recoll.conf or set via --languages / config.json). "
                            "Check to skip automatic translation queries in extra languages."
                        )
                    else:
                        skip_chk = Checkbox(
                            f"Lang: {self._effective_langs[0]}",
                            value=False,
                            disabled=True,
                            id="chk-skip-extra-langs",
                        )
                        skip_chk.tooltip = (
                            f"Single language active ({self._effective_langs[0]}). "
                            "Add more in ~/.recoll/recoll.conf (indexstemminglanguages) "
                            "or ~/.config/recoll-tui/config.json (languages)."
                        )
                    yield skip_chk
                with Horizontal(id="restrict-row", classes="ext-row"):
                    yield Static(
                        "Restrict (only):", id="restrict-label", classes="row-label"
                    )
                    for ext in EXT_PRESETS:
                        yield Checkbox(
                            f".{ext}",
                            value=ext in saved_restrict,
                            id=f"chk-restrict-{ext}",
                        )
                    yield Static("Other:", classes="other-label")
                    yield Input(
                        value=initial_restrict_other,
                        placeholder="e.g. md, odt, docx",
                        id="restrict-other-input",
                        classes="other-ext-input",
                        compact=True,
                    )
                with Horizontal(id="prefer-row", classes="ext-row"):
                    yield Static(
                        "Prefer (boost):", id="prefer-label", classes="row-label"
                    )
                    for ext in EXT_PRESETS:
                        yield Checkbox(
                            f".{ext}",
                            value=ext in saved_prefer,
                            id=f"chk-prefer-{ext}",
                        )
                    yield Static("Other:", classes="other-label")
                    yield Input(
                        value=initial_prefer_other,
                        placeholder="e.g. md, odt, docx",
                        id="prefer-other-input",
                        classes="other-ext-input",
                        compact=True,
                    )
                with Horizontal(id="model-row"):
                    yield Static("Model:", id="model-label", classes="row-label")
                    yield Select(
                        [(llm.RECOLL_ONLY_ENTRY["label"], llm.RECOLL_ONLY_ENTRY["id"])],
                        value=llm.RECOLL_ONLY_ENTRY["id"],
                        allow_blank=False,
                        id="model-select",
                        compact=True,
                    )
                    yield Button(
                        "Refresh", id="refresh-models-btn", classes="top-btn", compact=True
                    )
                    yield Button(
                        f"Theme: {self.theme}",
                        id="theme-btn",
                        classes="top-btn",
                        compact=True,
                    )

        yield Static(
            "[bold $accent]Ready.[/] Press [bold]/[/] to search, [bold]m[/] for model, [bold]t[/] for theme.",
            id="status-bar",
        )
        welcome_art = render_mascot_art(width=36)
        with VerticalScroll(id="results-scroll"):
            with Vertical(id="welcome-box"):
                if welcome_art is not None:
                    with Center():
                        yield Static(welcome_art, id="welcome-mascot")
                yield Static(
                    "Enter a query above (or run with [bold]recoll-tui \"your query\"[/]).\n"
                    "Click buttons on any result card to open natively, reveal its folder, or copy paths.",
                    id="empty-placeholder",
                )
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_models_sync(initial=True)
        self._warn_if_ext_conflict()
        self.query_one("#query-input", Input).focus()
        self.call_after_refresh(self._finish_init)
        if self.initial_query:
            self.run_search_worker()

    def _finish_init(self) -> None:
        self._initializing = False

    def _pick_initial_model_id(self) -> str:
        if self.no_llm:
            return llm.RECOLL_ONLY_ENTRY["id"]

        if self.preferred_model:
            pref_low = self.preferred_model.lower()
            for m in self._models:
                if m["id"].lower() == pref_low or pref_low in m["model"].lower():
                    return m["id"]

        saved_id = (self._config.get("model_id") or "").strip()
        if saved_id and saved_id in self._model_by_id:
            return saved_id

        for m in self._models:
            if m["provider"] != "none":
                return m["id"]
        return llm.RECOLL_ONLY_ENTRY["id"]

    def _refresh_models_sync(self, initial: bool = False) -> None:
        models = llm.discover_local_models(backend_url=self.backend_url, timeout=0.8)
        self._models = models
        self._model_by_id = {m["id"]: m for m in models}
        select = self.query_one("#model-select", Select)
        options = [(m["label"], m["id"]) for m in models]
        select.set_options(options)

        if initial:
            chosen = self._pick_initial_model_id()
        else:
            cur = str(select.value)
            chosen = cur if cur in self._model_by_id else self._pick_initial_model_id()
        select.value = chosen

        llm_count = sum(1 for m in models if m["provider"] != "none")
        if not initial:
            self._set_status(
                f"[bold $success]Refreshed models:[/] {llm_count} local LLM(s) detected."
            )

    def _current_model(self) -> dict[str, str]:
        select = self.query_one("#model-select", Select)
        val = str(select.value)
        return self._model_by_id.get(val, dict(llm.RECOLL_ONLY_ENTRY))

    def _set_status(self, markup: str) -> None:
        self.query_one("#status-bar", Static).update(markup)

    def _persist_prefs(self) -> None:
        if self._initializing:
            return
        model_id = str(self.query_one("#model-select", Select).value)
        updates: dict[str, Any] = {
            "model_id": model_id,
            "theme": self.theme,
            "skip_extra_langs": self.query_one("#chk-skip-extra-langs", Checkbox).value,
        }
        if not self._restrict_overridden_by_cli:
            updates["restrict_exts"] = [
                ext
                for ext in EXT_PRESETS
                if self.query_one(f"#chk-restrict-{ext}", Checkbox).value
            ]
            updates["restrict_other"] = self.query_one(
                "#restrict-other-input", Input
            ).value.strip()
        if not self._prefer_overridden_by_cli:
            updates["prefer_exts"] = [
                ext
                for ext in EXT_PRESETS
                if self.query_one(f"#chk-prefer-{ext}", Checkbox).value
            ]
            updates["prefer_other"] = self.query_one(
                "#prefer-other-input", Input
            ).value.strip()
        self._config.update(updates)
        self._config.pop("ext_lyx", None)
        self._config.pop("ext_pdf", None)
        self._config.pop("en_only", None)
        save_tui_config(self._config)

    def _selected_restrict_exts(self) -> list[str]:
        raw: list[str] = [
            ext
            for ext in EXT_PRESETS
            if self.query_one(f"#chk-restrict-{ext}", Checkbox).value
        ]
        other = self.query_one("#restrict-other-input", Input).value.strip()
        if other:
            raw.append(other)
        return llm.parse_ext_list(raw)

    def _selected_prefer_exts(self) -> list[str]:
        raw: list[str] = [
            ext
            for ext in EXT_PRESETS
            if self.query_one(f"#chk-prefer-{ext}", Checkbox).value
        ]
        other = self.query_one("#prefer-other-input", Input).value.strip()
        if other:
            raw.append(other)
        return llm.parse_ext_list(raw)

    def _warn_if_ext_conflict(self) -> None:
        restrict, _, excluded_prefer = llm.resolve_ext_preferences(
            self._selected_restrict_exts(), self._selected_prefer_exts()
        )
        warn = llm.format_ext_conflict_warning(restrict, excluded_prefer)
        if warn:
            self._set_status(
                f"[bold $warning]⚠ {rich_escape(warn)}[/] — Restrict takes precedence."
            )

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id in (
            "query-input",
            "title-hint-input",
            "restrict-other-input",
            "prefer-other-input",
        ):
            self.run_search_worker()

    def on_input_changed(self, event: Input.Changed) -> None:
        if self._initializing:
            return
        if event.input.id == "restrict-other-input":
            self._restrict_overridden_by_cli = False
            self._persist_prefs()
            self._warn_if_ext_conflict()
        elif event.input.id == "prefer-other-input":
            self._prefer_overridden_by_cli = False
            self._persist_prefs()
            self._warn_if_ext_conflict()

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._initializing:
            return
        if event.select.id == "model-select":
            self._persist_prefs()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if self._initializing:
            return
        cid = event.checkbox.id or ""
        if cid.startswith("chk-restrict-"):
            self._restrict_overridden_by_cli = False
        elif cid.startswith("chk-prefer-"):
            self._prefer_overridden_by_cli = False
        self._persist_prefs()
        self._warn_if_ext_conflict()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id or ""
        if bid == "search-btn":
            self.run_search_worker()
            return
        if bid == "refresh-models-btn":
            self.action_refresh_models()
            return
        if bid == "theme-btn":
            self.action_cycle_theme()
            return

        for prefix, handler in (
            ("btn-open-", self._open_index),
            ("btn-pdf-", self._open_pdf_index),
            ("btn-folder-", self._open_folder_index),
            ("btn-copy-file-", self._copy_file_index),
            ("btn-copy-dir-", self._copy_folder_index),
            ("btn-peek-", self._peek_index),
        ):
            if bid.startswith(prefix):
                try:
                    idx = int(bid[len(prefix) :])
                except ValueError:
                    return
                self._select_index(idx, focus_card=False)
                handler(idx)
                return

    @work(thread=True, exclusive=True)
    def run_search_worker(self) -> None:
        worker = get_current_worker()
        query = self.query_one("#query-input", Input).value.strip()
        if not query:
            self.call_from_thread(
                self._set_status, "[bold yellow]Enter a search query first.[/]"
            )
            return

        model = self._current_model()
        restrict_exts = self._selected_restrict_exts()
        prefer_exts = self._selected_prefer_exts()
        skip_extra_langs = self.query_one("#chk-skip-extra-langs", Checkbox).value
        title_hint = self.query_one("#title-hint-input", Input).value.strip()
        self._last_query = query

        t0 = time.perf_counter()
        warnings: list[str] = []

        if model.get("provider") != "none":
            self.call_from_thread(
                self._set_status,
                f"[bold $accent]Planning queries with {rich_escape(model['label'])}...[/]",
            )

        plan = llm.plan_queries(
            user_query=query,
            model_entry=model,
            ext_filters=restrict_exts,
            prefer_exts=prefer_exts,
            languages=self._effective_langs,
            skip_extra_langs=skip_extra_langs,
            title_hint_override=title_hint,
            top_k=20,
        )
        if plan.get("_ext_warning"):
            warnings.append(str(plan.pop("_ext_warning")))
        plan_llm_failed = False
        if plan.get("_llm_warning"):
            plan_llm_failed = True
            warnings.append(str(plan.pop("_llm_warning")))

        effective_prefer = list(plan.get("preferred_ext") or [])

        self.call_from_thread(
            self._set_status,
            f"[bold $accent]Searching Recoll[/] ({len(plan.get('queries') or [])} query angle(s))...",
        )
        try:
            search_res = rs.run_batch_search(plan, confdir=self.confdir)
        except Exception as exc:
            self.call_from_thread(
                self._set_status, f"[bold $error]Recoll error:[/] {rich_escape(str(exc))}"
            )
            return

        raw_results = search_res.get("results") or []
        if model.get("provider") != "none" and raw_results and not plan_llm_failed:
            self.call_from_thread(
                self._set_status,
                f"[bold $accent]Reranking {len(raw_results)} candidates with {rich_escape(model['label'])}...[/]",
            )
            final_results, rerank_warn = llm.rerank_results(
                user_query=query,
                results=raw_results,
                model_entry=model,
                max_results=10,
                prefer_exts=effective_prefer,
            )
            if rerank_warn:
                warnings.append(rerank_warn)
        else:
            if plan_llm_failed and model.get("provider") != "none":
                warnings.append("skipped rerank")
            final_results = raw_results[:15]

        elapsed = time.perf_counter() - t0
        if worker.is_cancelled:
            return
        self.call_from_thread(
            self._render_results, final_results, model, elapsed, warnings
        )

    async def _render_results(
        self,
        results: list[dict[str, Any]],
        model: dict[str, str],
        elapsed: float,
        warnings: list[str],
    ) -> None:
        async with self._render_lock:
            self._results = results
            self._selected_index = 0
            container = self.query_one("#results-scroll", VerticalScroll)
            await container.remove_children()

            if not results:
                await container.mount(
                    Static(
                        "[bold $warning]No matching documents found.[/] Try broadening terms or unchecking extension filters.",
                        id="empty-placeholder",
                    )
                )
            else:
                cards = [ResultCard(idx, doc) for idx, doc in enumerate(results)]
                await container.mount_all(cards)
                self._select_index(0, focus_card=True)

            warn_suffix = (
                f"  [bold $warning]({rich_escape('; '.join(warnings))})[/]"
                if warnings
                else ""
            )
            self._set_status(
                f"[bold $success]{len(results)} result(s)[/] in [bold]{elapsed:.2f}s[/] · "
                f"Mode: [bold]{rich_escape(model['label'])}[/]{warn_suffix}"
            )

    def _select_index(self, idx: int, focus_card: bool = True) -> None:
        if not self._results:
            return
        idx = max(0, min(idx, len(self._results) - 1))
        self._selected_index = idx
        for i in range(len(self._results)):
            try:
                card = self.query_one(f"#result-card-{i}", ResultCard)
                card.set_class(i == idx, "-selected")
                if focus_card and i == idx:
                    card.focus()
                    card.scroll_visible()
            except Exception:
                pass

    def _active_index_or_notify(self) -> int | None:
        if not self._results:
            self.notify("No search results yet.", severity="warning")
            return None
        focused = self.focused
        if isinstance(focused, ResultCard):
            self._selected_index = focused.index
        return self._selected_index

    def _open_index(self, idx: int) -> None:
        doc = self._results[idx]
        target = doc.get("path")
        try:
            if target:
                rs.run_open(paths=[target])
                self.notify(f"Opened {doc.get('filename') or target}")
            elif doc.get("udi"):
                rs.run_open(udis=[doc["udi"]])
                self.notify("Opened document")
        except Exception as exc:
            self.notify(f"Open failed: {exc}", severity="error")

    def _open_pdf_index(self, idx: int) -> None:
        doc = self._results[idx]
        target = doc.get("path")
        if not target:
            self.notify("No local file path to resolve PDF.", severity="warning")
            return
        try:
            res = rs.run_open(paths=[target], pdf=True)
            pdf_name = os.path.basename(res["opened"][0]["target"])
            self.notify(f"Opened {pdf_name}")
        except Exception as exc:
            self.notify(f"No companion PDF: {exc}", severity="warning")

    def _open_folder_index(self, idx: int) -> None:
        doc = self._results[idx]
        target = doc.get("path")
        try:
            if target:
                rs.run_open(paths=[target], folder=True)
            elif doc.get("udi"):
                rs.run_open(udis=[doc["udi"]], folder=True)
            self.notify("Revealed in file explorer")
        except Exception as exc:
            self.notify(f"Folder open failed: {exc}", severity="error")

    def _copy_file_index(self, idx: int) -> None:
        doc = self._results[idx]
        text = doc.get("path") or doc.get("url") or ""
        if text and copy_to_system_clipboard(text, app=self):
            self.notify(f"Copied file path: {os.path.basename(text)}")
        else:
            self.notify("Could not copy file path", severity="warning")

    def _copy_folder_index(self, idx: int) -> None:
        doc = self._results[idx]
        folder = doc.get("folder") or ""
        if folder and copy_to_system_clipboard(folder, app=self):
            self.notify(f"Copied folder: {folder}")
        else:
            self.notify("Could not copy folder path", severity="warning")

    def _peek_index(self, idx: int) -> None:
        doc = self._results[idx]
        udi = doc.get("udi") or ""
        if not udi:
            self.notify("Document has no UDI for excerpt.", severity="warning")
            return
        terms = [t for t in self._last_query.split() if len(t) > 2][:6]
        self._peek_worker(doc, udi, terms)

    @work(thread=True)
    def _peek_worker(self, doc: dict[str, Any], udi: str, terms: list[str]) -> None:
        try:
            res = rs.run_excerpt(
                udis=[udi], terms=terms, max_chars=4000, confdir=self.confdir
            )
            windows = res.get("windows") or []
            parts: list[str] = []
            for i, w in enumerate(windows, 1):
                header = (
                    f"[bold $accent]--- Window {i} (matched: {rich_escape(str(w['matched_term']))}) ---[/]"
                    if w.get("matched_term")
                    else "[bold $accent]--- Opening Excerpt ---[/]"
                )
                parts.append(f"{header}\n{rich_escape(w.get('text') or '')}")
            body_markup = "\n\n".join(parts) if parts else "[dim](No extractable text)[/]"
        except Exception as exc:
            body_markup = f"[bold $error]Excerpt error:[/] {rich_escape(str(exc))}"

        title = (doc.get("title") or "").strip() or (doc.get("filename") or "Document")
        path = doc.get("path") or doc.get("url") or ""
        self.call_from_thread(self.push_screen, ExcerptModal(title, path, body_markup))

    def action_focus_query(self) -> None:
        self.query_one("#query-input", Input).focus()

    def action_focus_model(self) -> None:
        self.query_one("#model-select", Select).focus()

    def action_refresh_models(self) -> None:
        self._refresh_models_sync(initial=False)

    def action_cycle_theme(self) -> None:
        if not self._themes:
            return
        try:
            cur_idx = self._themes.index(self.theme)
        except ValueError:
            cur_idx = -1
        next_theme = self._themes[(cur_idx + 1) % len(self._themes)]
        self.theme = next_theme
        self.query_one("#theme-btn", Button).label = f"Theme: {next_theme}"
        self._persist_prefs()
        self.notify(f"Theme: {next_theme}")

    def action_prev_result(self) -> None:
        if self._results:
            self._select_index(self._selected_index - 1, focus_card=True)

    def action_next_result(self) -> None:
        if self._results:
            self._select_index(self._selected_index + 1, focus_card=True)

    def action_open_selected(self) -> None:
        idx = self._active_index_or_notify()
        if idx is not None:
            self._open_index(idx)

    def action_open_pdf_selected(self) -> None:
        idx = self._active_index_or_notify()
        if idx is not None:
            self._open_pdf_index(idx)

    def action_open_folder_selected(self) -> None:
        idx = self._active_index_or_notify()
        if idx is not None:
            self._open_folder_index(idx)

    def action_copy_file_selected(self) -> None:
        idx = self._active_index_or_notify()
        if idx is not None:
            self._copy_file_index(idx)

    def action_copy_folder_selected(self) -> None:
        idx = self._active_index_or_notify()
        if idx is not None:
            self._copy_folder_index(idx)

    def action_peek_selected(self) -> None:
        idx = self._active_index_or_notify()
        if idx is not None:
            self._peek_index(idx)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Colored offline Textual TUI for Recoll semantic search."
    )
    parser.add_argument("query", nargs="*", help="Optional initial search query")
    parser.add_argument("--model", default="", help="Preferred model name or id")
    parser.add_argument(
        "--backend",
        default=None,
        help="Custom Ollama (http://localhost:11434) or llama-server (http://localhost:8080/v1) URL",
    )
    parser.add_argument(
        "--no-llm", action="store_true", help="Start in Recoll-only (No LLM) mode"
    )
    parser.add_argument("--theme", default="", help="Initial Textual color theme")
    parser.add_argument("--confdir", default=None, help="Recoll configuration directory")
    parser.add_argument(
        "--ext",
        "--restrict",
        dest="ext",
        nargs="+",
        action="extend",
        default=None,
        help="Restrict results to file extension(s), e.g. --ext pdf lyx or --ext pdf,lyx",
    )
    parser.add_argument(
        "--prefer",
        dest="prefer",
        nargs="+",
        action="extend",
        default=None,
        help="Prefer/boost file extension(s), e.g. --prefer lyx or --prefer lyx,pdf",
    )
    parser.add_argument(
        "--languages",
        default="",
        help="Comma-separated Recoll stemming languages (overrides recoll.conf, e.g. english,french)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    app = RecollTuiApp(
        initial_query=" ".join(args.query),
        preferred_model=args.model,
        backend_url=args.backend,
        no_llm=args.no_llm,
        initial_theme=args.theme,
        confdir=args.confdir,
        languages=llm.parse_lang_list(args.languages) if args.languages else None,
        restrict_exts=llm.parse_ext_list(args.ext) if args.ext is not None else None,
        prefer_exts=llm.parse_ext_list(args.prefer) if args.prefer is not None else None,
    )
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
