#!/usr/bin/env python3
"""KDE KRunner D-Bus runner for launching Recoll TUI with a search query.

Default trigger in KRunner:
    rh <query> [--ext pdf lyx] [--prefer lyx] [--no-llm]
    rh
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys

BUS_NAME = "org.recoll.tui.krunner"
OBJ_PATH = "/krunner"
IFACE = "org.kde.krunner1"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TRIGGER = "rh"
DEFAULT_RECOLL_TUI_BIN = os.path.expanduser("~/.local/bin/recoll-tui")
DEFAULT_ICON_PATH = os.path.join(REPO_ROOT, "assets", "recoll-tui-icon.png")

_VALUE_FLAGS = ("--model", "--languages", "--theme", "--backend", "--confdir")


@dataclass(frozen=True)
class ParsedKRunnerQuery:
    query: str = ""
    restrict_exts: tuple[str, ...] = ()
    prefer_exts: tuple[str, ...] = ()
    no_llm: bool = False
    model: str = ""
    languages: str = ""
    theme: str = ""
    backend: str = ""
    confdir: str = ""


def _normalize_exts(raw_tokens: list[str]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_tokens:
        for tok in re.split(r"[\s,;]+", item):
            clean = re.sub(r"[^a-z0-9_+-]", "", tok.strip().lstrip(".").lower())
            if clean and clean not in seen:
                seen.add(clean)
                out.append(clean)
    return tuple(out)


def build_trigger_regex(trigger: str = DEFAULT_TRIGGER) -> str:
    """Build a case-insensitive regex suitable for KDE X-Plasma-Runner-Match-Regex."""
    clean = trigger.strip()
    if not clean:
        clean = DEFAULT_TRIGGER
    chars = []
    for ch in clean:
        if ch.isalpha():
            chars.append(f"[{ch.lower()}{ch.upper()}]")
        else:
            chars.append(re.escape(ch))
    prefix = "".join(chars)
    if len(clean) == 1:
        return rf"^{prefix}\s+.*$"
    return rf"^{prefix}(?:\s+.*)?$"


def parse_krunner_query(
    raw_query: str, trigger: str = DEFAULT_TRIGGER
) -> ParsedKRunnerQuery | None:
    """Parse a KRunner query string with trigger prefix and optional recoll-tui flags."""
    trig = trigger.strip() or DEFAULT_TRIGGER
    text = str(raw_query).lstrip()
    if len(trig) == 1:
        pattern = rf"^{re.escape(trig)}\s+(.*)$"
    else:
        pattern = rf"^{re.escape(trig)}(?:\s+(.*))?$"

    match = re.match(pattern, text, re.IGNORECASE | re.DOTALL)
    if not match:
        return None

    rest = (match.group(1) or "").strip()
    if not rest:
        return ParsedKRunnerQuery()

    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()

    query_parts: list[str] = []
    restrict_raw: list[str] = []
    prefer_raw: list[str] = []
    no_llm = False
    values: dict[str, str] = {flag: "" for flag in _VALUE_FLAGS}

    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "--":
            query_parts.extend(tokens[i + 1 :])
            break
        if tok in ("--ext", "--restrict"):
            i += 1
            while i < n and not tokens[i].startswith("-"):
                restrict_raw.append(tokens[i])
                i += 1
            continue
        if tok.startswith("--ext="):
            restrict_raw.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok.startswith("--restrict="):
            restrict_raw.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--prefer":
            i += 1
            while i < n and not tokens[i].startswith("-"):
                prefer_raw.append(tokens[i])
                i += 1
            continue
        if tok.startswith("--prefer="):
            prefer_raw.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--no-llm":
            no_llm = True
            i += 1
            continue

        matched_value_flag = False
        for flag in _VALUE_FLAGS:
            if tok == flag:
                if i + 1 < n and not tokens[i + 1].startswith("-"):
                    values[flag] = tokens[i + 1]
                    i += 2
                else:
                    i += 1
                matched_value_flag = True
                break
            if tok.startswith(f"{flag}="):
                values[flag] = tok.split("=", 1)[1]
                i += 1
                matched_value_flag = True
                break
        if matched_value_flag:
            continue

        query_parts.append(tok)
        i += 1

    return ParsedKRunnerQuery(
        query=" ".join(query_parts).strip(),
        restrict_exts=_normalize_exts(restrict_raw),
        prefer_exts=_normalize_exts(prefer_raw),
        no_llm=no_llm,
        model=values["--model"],
        languages=values["--languages"],
        theme=values["--theme"],
        backend=values["--backend"],
        confdir=values["--confdir"],
    )


def build_recoll_tui_args(parsed: ParsedKRunnerQuery) -> list[str]:
    """Convert a ParsedKRunnerQuery into CLI arguments for recoll-tui."""
    args: list[str] = []
    if parsed.restrict_exts:
        args.extend(["--ext", *parsed.restrict_exts])
    if parsed.prefer_exts:
        args.extend(["--prefer", *parsed.prefer_exts])
    if parsed.no_llm:
        args.append("--no-llm")
    if parsed.model:
        args.extend(["--model", parsed.model])
    if parsed.languages:
        args.extend(["--languages", parsed.languages])
    if parsed.theme:
        args.extend(["--theme", parsed.theme])
    if parsed.backend:
        args.extend(["--backend", parsed.backend])
    if parsed.confdir:
        args.extend(["--confdir", parsed.confdir])
    if parsed.query:
        args.extend(["--", parsed.query])
    return args


def format_match_display(
    parsed: ParsedKRunnerQuery, trigger: str = DEFAULT_TRIGGER
) -> tuple[str, str]:
    """Format (title, subtext) shown in KRunner for a parsed query."""
    title = (
        f'Search Recoll TUI for "{parsed.query}"'
        if parsed.query
        else "Open Recoll TUI"
    )
    badges: list[str] = []
    if parsed.restrict_exts:
        badges.append("Only: " + ", ".join(f".{e}" for e in parsed.restrict_exts))
    if parsed.prefer_exts:
        badges.append("Prefer: " + ", ".join(f".{e}" for e in parsed.prefer_exts))
    if parsed.no_llm:
        badges.append("No LLM")
    if parsed.model:
        badges.append(f"Model: {parsed.model}")
    if parsed.languages:
        badges.append(f"Lang: {parsed.languages}")

    if badges:
        subtext = " | ".join(badges)
    elif parsed.query:
        subtext = "Open Recoll TUI and run semantic search"
    else:
        subtext = (
            f'Type "{trigger} <query> [--ext pdf lyx] [--prefer lyx]" '
            "to search immediately"
        )
    return title, subtext


def resolve_terminal_command(kde_terminal: str | None = None) -> list[str]:
    """Resolve the terminal emulator command prefix used to launch recoll-tui."""
    term_raw = kde_terminal
    if term_raw is None:
        term_raw = ""
        for tool in ("kreadconfig6", "kreadconfig5"):
            if shutil.which(tool):
                try:
                    res = subprocess.run(
                        [
                            tool,
                            "--file",
                            "kdeglobals",
                            "--group",
                            "General",
                            "--key",
                            "TerminalApplication",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=2,
                        check=False,
                    )
                    term_raw = res.stdout.strip()
                except Exception:
                    term_raw = ""
                break

    if term_raw:
        parts = shlex.split(term_raw)
        if parts:
            exe = os.path.basename(parts[0])
            if exe == "wezterm":
                return [*parts, "start", "--"]
            if exe == "kitty":
                return [*parts, "--"]
            return [*parts, "-e"]

    for candidate, flag in (
        ("konsole", ["-e"]),
        ("ghostty", ["-e"]),
        ("alacritty", ["-e"]),
        ("kitty", ["--"]),
        ("wezterm", ["start", "--"]),
        ("xterm", ["-e"]),
    ):
        resolved = shutil.which(candidate)
        if resolved:
            return [resolved, *flag]

    return ["konsole", "-e"]


def _resolve_icon(icon_path: str) -> str:
    return icon_path if icon_path and os.path.isfile(icon_path) else "system-search"


def serve_krunner(trigger: str, recoll_tui_bin: str, icon_path: str) -> int:
    """Start the D-Bus org.kde.krunner1 service loop."""
    import dbus
    import dbus.mainloop.glib
    import dbus.service
    from gi.repository import GLib

    class RecollTuiKRunner(dbus.service.Object):
        def __init__(self, bus: dbus.SessionBus) -> None:
            bus_name = dbus.service.BusName(BUS_NAME, bus=bus)
            super().__init__(bus_name, OBJ_PATH)
            self._activation_token = ""

        @dbus.service.method(IFACE, out_signature="a(sss)")
        def Actions(self):
            return dbus.Array([], signature="(sss)")

        @dbus.service.method(IFACE, in_signature="s", out_signature="a(sssida{sv})")
        def Match(self, query: str):
            parsed = parse_krunner_query(str(query), trigger=trigger)
            if parsed is None:
                return dbus.Array([], signature="(sssida{sv})")

            title, subtext = format_match_display(parsed, trigger=trigger)
            tui_args = build_recoll_tui_args(parsed)
            match_id = json.dumps({"args": tui_args}, ensure_ascii=False)
            props = dbus.Dictionary(
                {
                    "subtext": dbus.String(subtext),
                    "category": dbus.String("Recoll TUI"),
                },
                signature="sv",
            )
            entry = (
                dbus.String(match_id),
                dbus.String(title),
                dbus.String(_resolve_icon(icon_path)),
                dbus.Int32(100),
                dbus.Double(1.0),
                props,
            )
            return dbus.Array([entry], signature="(sssida{sv})")

        @dbus.service.method(IFACE, in_signature="s")
        def SetActivationToken(self, token: str) -> None:
            self._activation_token = str(token or "")

        @dbus.service.method(IFACE, in_signature="ss")
        def Run(self, match_id: str, action_id: str) -> None:
            del action_id
            tui_args: list[str] = []
            try:
                payload = json.loads(str(match_id))
                if isinstance(payload, dict) and isinstance(payload.get("args"), list):
                    tui_args = [str(a) for a in payload["args"]]
            except Exception:
                tui_args = []

            cmd = [*resolve_terminal_command(), recoll_tui_bin, *tui_args]
            env = os.environ.copy()
            if self._activation_token:
                env["XDG_ACTIVATION_TOKEN"] = self._activation_token
                self._activation_token = ""

            subprocess.Popen(
                cmd,
                env=env,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        @dbus.service.method(IFACE)
        def Teardown(self) -> None:
            self._activation_token = ""

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    RecollTuiKRunner(bus)

    loop = GLib.MainLoop()

    def _quit(*_args) -> None:
        loop.quit()

    signal.signal(signal.SIGTERM, _quit)
    signal.signal(signal.SIGINT, _quit)
    loop.run()
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="KDE KRunner D-Bus runner for launching Recoll TUI."
    )
    parser.add_argument(
        "--trigger",
        default=os.environ.get("RECOLL_KRUNNER_TRIGGER", DEFAULT_TRIGGER),
        help=f"KRunner trigger keyword (default: {DEFAULT_TRIGGER})",
    )
    parser.add_argument(
        "--recoll-tui",
        default=DEFAULT_RECOLL_TUI_BIN,
        help="Path to the recoll-tui executable",
    )
    parser.add_argument(
        "--icon",
        default=DEFAULT_ICON_PATH,
        help="Path to the Recoll TUI icon",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    return serve_krunner(
        trigger=args.trigger,
        recoll_tui_bin=args.recoll_tui,
        icon_path=args.icon,
    )


if __name__ == "__main__":
    sys.exit(main())
