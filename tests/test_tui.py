"""Unit and headless integration tests for tui/llm_client.py and tui/recoll_tui.py."""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PLUGIN_SCRIPTS_DIR = os.path.join(REPO_ROOT, "plugin", "scripts")
for p in (REPO_ROOT, PLUGIN_SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from tui import llm_client as llm  # noqa: E402
from tui import recoll_tui as tui  # noqa: E402
from tui import recoll_tui_krunner as krunner  # noqa: E402


class _FakeHttpResp:
    def __init__(self, obj: dict) -> None:
        self._data = json.dumps(obj).encode("utf-8")

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestLlmClient(unittest.TestCase):
    def test_discover_local_models_ollama_and_llama_server(self):
        def fake_urlopen(req, timeout=0.8):
            url = req.full_url
            if url.endswith("/api/tags"):
                return _FakeHttpResp({"models": [{"name": "qwen3.5:9b"}]})
            if url.endswith("/v1/models"):
                return _FakeHttpResp({"data": [{"id": "Ministral-8B.gguf"}]})
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("tui.llm_client.urllib.request.urlopen", side_effect=fake_urlopen):
            models = llm.discover_local_models()

        self.assertEqual([m["id"] for m in models], ["ollama:qwen3.5:9b", "openai:Ministral-8B.gguf", "none"])
        self.assertEqual(models[0]["provider"], "ollama")
        self.assertEqual(models[1]["provider"], "openai")
        self.assertEqual(models[2]["provider"], "none")

    def test_discover_local_models_unreachable_falls_back_to_recoll_only(self):
        with mock.patch(
            "tui.llm_client.urllib.request.urlopen", side_effect=OSError("connection refused")
        ):
            models = llm.discover_local_models()
        self.assertEqual(models, [llm.RECOLL_ONLY_ENTRY])

    def test_build_direct_plan_adds_lyx_subquery_when_mixed(self):
        plan = llm.build_direct_plan(
            "peierls substitution", ext_filters=["lyx", "pdf"], title_hint="Peierls"
        )
        self.assertEqual(plan["title_hint"], "Peierls")
        self.assertEqual(plan["filters"], {"ext": ["lyx", "pdf"]})
        self.assertEqual(len(plan["queries"]), 2)
        self.assertEqual(plan["queries"][0]["ext"], ["lyx"])

    def test_build_direct_plan_prefer_and_strict_restrict_conflict(self):
        # Pure prefer without restrict: no hard filter, adds recall subquery + preferred_ext
        plan = llm.build_direct_plan("berry phase", prefer_exts=["lyx", "tex"])
        self.assertEqual(plan["filters"], {})
        self.assertEqual(plan["preferred_ext"], ["lyx", "tex"])
        self.assertEqual(plan["queries"][0]["ext"], ["lyx", "tex"])
        self.assertNotIn("_ext_warning", plan)

        # Restrict: pdf + Prefer: lyx -> Strict Restrict wins and emits warning
        conflict = llm.build_direct_plan(
            "berry phase", ext_filters=["pdf"], prefer_exts=["lyx"]
        )
        self.assertEqual(conflict["filters"], {"ext": ["pdf"]})
        self.assertNotIn("preferred_ext", conflict)
        self.assertIn(".lyx", conflict.get("_ext_warning", ""))
        self.assertIn(".pdf", conflict.get("_ext_warning", ""))

    def test_plan_queries_prefer_injects_subquery_and_rerank_passes_prefer(self):
        model = {
            "id": "openai:local",
            "label": "local (llama-server)",
            "provider": "openai",
            "model": "local",
            "base_url": "http://localhost:8080/v1",
        }
        plan_resp = json.dumps(
            {
                "title_hint": "",
                "queries": [
                    {"query": "topological insulator", "stemlang": "english", "field": "any"}
                ],
            }
        )
        with mock.patch(
            "tui.llm_client.urllib.request.urlopen",
            return_value=_FakeHttpResp({"choices": [{"message": {"content": plan_resp}}]}),
        ):
            plan = llm.plan_queries(
                "topological insulator",
                model,
                ext_filters=["pdf", "tex"],
                prefer_exts=["tex", "md"],
                en_only=True,
            )
        self.assertEqual(plan["filters"], {"ext": ["pdf", "tex"]})
        self.assertEqual(plan["preferred_ext"], ["tex"])
        self.assertEqual(plan["queries"][0]["ext"], ["tex"])
        self.assertIn(".md", plan.get("_ext_warning", ""))

        seen_prompts: list[str] = []

        def fake_chat_json(model_entry, system_prompt, user_prompt, json_schema, timeout=45.0):
            seen_prompts.append(user_prompt)
            return {"ranked": [{"idx": 0, "why": "Good match."}]}

        with mock.patch("tui.llm_client._chat_json", side_effect=fake_chat_json):
            reranked, warn = llm.rerank_results(
                "topological insulator",
                [{"filename": "notes.tex", "title": "TI", "snippets": []}],
                model,
                prefer_exts=["tex"],
            )
        self.assertIsNone(warn)
        self.assertEqual(len(reranked), 1)
        self.assertIn("Preferred file extensions", seen_prompts[0])
        self.assertIn("tex", seen_prompts[0])

    def test_plan_queries_ollama_strips_think_and_fences(self):
        model = {
            "id": "ollama:qwen3.5:9b",
            "label": "qwen3.5:9b (Ollama)",
            "provider": "ollama",
            "model": "qwen3.5:9b",
            "base_url": "http://localhost:11434",
        }
        raw_content = (
            "<think>internal reasoning</think>\n"
            "```json\n"
            + json.dumps(
                {
                    "title_hint": "Peierls substitution",
                    "queries": [
                        {
                            "query": "\"peierls substitution\" derivation",
                            "stemlang": "english",
                            "field": "any",
                            "weight": 1.2,
                        },
                        {
                            "query": "\"substituição de peierls\"",
                            "stemlang": "portuguese",
                            "field": "any",
                            "weight": 1.0,
                        },
                    ],
                }
            )
            + "\n```"
        )

        with mock.patch(
            "tui.llm_client.urllib.request.urlopen",
            return_value=_FakeHttpResp({"message": {"content": raw_content}}),
        ):
            plan = llm.plan_queries(
                "derivation of peierls substitution",
                model,
                ext_filters=["lyx", "pdf"],
                languages=["english", "portuguese"],
                skip_extra_langs=False,
            )

        self.assertNotIn("_llm_warning", plan)
        self.assertEqual(plan["title_hint"], "Peierls substitution")
        self.assertEqual(plan["filters"], {"ext": ["lyx", "pdf"]})
        self.assertTrue(any(q.get("ext") == ["lyx"] for q in plan["queries"]))
        self.assertTrue(any(q.get("stemlang") == "portuguese" for q in plan["queries"]))

    def test_configurable_languages_schema_prompt_and_filtering(self):
        self.assertEqual(
            llm.parse_lang_list("English, French; french german"),
            ["english", "french", "german"],
        )
        schema = llm.build_query_plan_schema(["english", "french"])
        enum_vals = schema["properties"]["queries"]["items"]["properties"]["stemlang"]["enum"]
        self.assertEqual(enum_vals, ["english", "french", ""])

        prompt = llm.build_plan_system_prompt(["english", "french"])
        self.assertIn("stemlang='french'", prompt)
        self.assertNotIn("portuguese", prompt)

        direct = llm.build_direct_plan("quantique", languages=["french"])
        self.assertEqual(direct["queries"][0]["stemlang"], "french")

        model = {
            "id": "openai:local",
            "label": "local",
            "provider": "openai",
            "model": "local",
            "base_url": "http://localhost:8080/v1",
        }
        resp = json.dumps(
            {
                "title_hint": "",
                "queries": [
                    {"query": "quantum hall", "stemlang": "english", "field": "any"},
                    {"query": "effet hall quantique", "stemlang": "french", "field": "any"},
                ],
            }
        )
        with mock.patch(
            "tui.llm_client.urllib.request.urlopen",
            return_value=_FakeHttpResp({"choices": [{"message": {"content": resp}}]}),
        ):
            plan_both = llm.plan_queries(
                "quantum hall",
                model,
                languages=["english", "french"],
                skip_extra_langs=False,
            )
            plan_skip = llm.plan_queries(
                "quantum hall",
                model,
                languages=["english", "french"],
                skip_extra_langs=True,
            )
        self.assertEqual([q["stemlang"] for q in plan_both["queries"]], ["english", "french"])
        self.assertEqual([q["stemlang"] for q in plan_skip["queries"]], ["english"])

    def test_plan_queries_and_rerank_fallback_on_bad_json(self):
        model = {
            "id": "openai:local",
            "label": "local (llama-server)",
            "provider": "openai",
            "model": "local",
            "base_url": "http://localhost:8080/v1",
        }
        with mock.patch(
            "tui.llm_client.urllib.request.urlopen",
            return_value=_FakeHttpResp({"choices": [{"message": {"content": "not json"}}]}),
        ):
            plan = llm.plan_queries("peierls", model, ext_filters=["pdf"])
            self.assertIn("_llm_warning", plan)
            self.assertEqual(plan["queries"][0]["query"], "peierls")

            sample = [{"filename": "a.pdf", "snippets": []}]
            reranked, warn = llm.rerank_results("peierls", sample, model, max_results=5)
            self.assertEqual(reranked, sample)
            self.assertIsNotNone(warn)

    def test_rerank_results_openai_reorders_and_attaches_why(self):
        model = {
            "id": "openai:local",
            "label": "local (llama-server)",
            "provider": "openai",
            "model": "local",
            "base_url": "http://localhost:8080/v1",
        }
        candidates = [
            {"filename": "wrong.pdf", "title": "Unrelated", "snippets": []},
            {"filename": "right.lyx", "title": "Peierls", "snippets": []},
        ]
        llm_out = json.dumps(
            {"ranked": [{"idx": 1, "why": "Directly derives Peierls substitution."}]}
        )
        with mock.patch(
            "tui.llm_client.urllib.request.urlopen",
            return_value=_FakeHttpResp({"choices": [{"message": {"content": llm_out}}]}),
        ):
            reranked, warn = llm.rerank_results("peierls", candidates, model, max_results=5)

        self.assertIsNone(warn)
        self.assertEqual(len(reranked), 1)
        self.assertEqual(reranked[0]["filename"], "right.lyx")
        self.assertEqual(reranked[0]["why"], "Directly derives Peierls substitution.")


class TestRecollTuiApp(unittest.IsolatedAsyncioTestCase):
    async def test_tui_search_theme_copy_open_and_peek(self):
        with tempfile.TemporaryDirectory() as tmpcfg:
            cfg_file = os.path.join(tmpcfg, "config.json")
            with (
                mock.patch.object(tui, "CONFIG_PATH", cfg_file),
                mock.patch("tui.llm_client.discover_local_models", return_value=[dict(llm.RECOLL_ONLY_ENTRY)]),
                mock.patch("tui.recoll_tui.rs.run_open", return_value={"count": 1, "opened": []}) as mock_open,
                mock.patch("tui.recoll_tui.copy_to_system_clipboard", return_value=True) as mock_copy,
            ):
                app = tui.RecollTuiApp(initial_query="peierls substitution", no_llm=True)
                async with app.run_test(size=(120, 40)) as pilot:
                    # Wait for background search worker against ~/.recoll to mount ResultCards
                    for _ in range(40):
                        await pilot.pause(0.05)
                        if app.query("ResultCard"):
                            break

                    cards = list(app.query("ResultCard"))
                    self.assertGreater(len(cards), 0)
                    filenames = [c.doc.get("filename", "") for c in cards]
                    self.assertTrue(
                        any("peierls" in fn.lower() for fn in filenames),
                        f"Expected Peierls file in {filenames}",
                    )

                    # Cycle theme with 't' (make sure a ResultCard is focused first)
                    cards[0].focus()
                    await pilot.pause()
                    old_theme = app.theme
                    await pilot.press("t")
                    await pilot.pause()
                    self.assertNotEqual(app.theme, old_theme)

                    # Copy file path via 'c'
                    await pilot.press("c")
                    await pilot.pause()
                    self.assertTrue(mock_copy.called)

                    # Reveal in Folder via 'f' (mocked run_open)
                    await pilot.press("f")
                    await pilot.pause()
                    mock_open.assert_called()
                    _, kwargs = mock_open.call_args
                    self.assertTrue(kwargs.get("folder"))

                    # Peek excerpt via 'e' -> opens ExcerptModal
                    await pilot.press("e")
                    for _ in range(25):
                        await pilot.pause(0.05)
                        if isinstance(app.screen, tui.ExcerptModal):
                            break
                    self.assertIsInstance(app.screen, tui.ExcerptModal)
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertNotIsInstance(app.screen, tui.ExcerptModal)

    async def test_tui_consecutive_searches_do_not_crash_duplicate_ids(self):
        first_batch = [
            {
                "udi": "udi-1",
                "path": "/tmp/doc1.lyx",
                "folder": "/tmp",
                "filename": "doc1.lyx",
                "title": "First Doc",
                "mtype": "application/x-lyx",
                "mtime": "2025-01-01",
                "snippets": [],
            },
            {
                "udi": "udi-2",
                "path": "/tmp/doc2.pdf",
                "folder": "/tmp",
                "filename": "doc2.pdf",
                "title": "Second Doc",
                "mtype": "application/pdf",
                "mtime": "2025-01-02",
                "snippets": [],
            },
        ]
        second_batch = [
            {
                "udi": "udi-3",
                "path": "/tmp/doc3.lyx",
                "folder": "/tmp",
                "filename": "doc3.lyx",
                "title": "Third Doc",
                "mtype": "application/x-lyx",
                "mtime": "2025-02-01",
                "snippets": [],
            },
        ]
        batches = iter(
            [
                {"results": first_batch},
                {"results": second_batch},
                {"results": []},
                {"results": []},
                {"results": first_batch},
            ]
        )

        with tempfile.TemporaryDirectory() as tmpcfg:
            cfg_file = os.path.join(tmpcfg, "config.json")
            with (
                mock.patch.object(tui, "CONFIG_PATH", cfg_file),
                mock.patch(
                    "tui.llm_client.discover_local_models",
                    return_value=[dict(llm.RECOLL_ONLY_ENTRY)],
                ),
                mock.patch(
                    "tui.recoll_tui.rs.run_batch_search",
                    side_effect=lambda plan, confdir=None: next(batches),
                ),
            ):
                app = tui.RecollTuiApp(initial_query="first", no_llm=True)
                async with app.run_test(size=(120, 40)) as pilot:
                    async def wait_cards(expected_count: int) -> list:
                        for _ in range(40):
                            await pilot.pause(0.05)
                            cards = list(app.query("ResultCard"))
                            if (
                                expected_count > 0
                                and len(cards) == expected_count
                                and cards[0].has_class("-selected")
                            ):
                                return cards
                            if expected_count == 0 and not cards and app.query("#empty-placeholder"):
                                return cards
                        self.fail(f"Timed out waiting for {expected_count} ResultCards")

                    cards = await wait_cards(2)
                    self.assertEqual([c.doc["title"] for c in cards], ["First Doc", "Second Doc"])

                    query_input = app.query_one("#query-input", tui.Input)
                    query_input.value = "second"
                    query_input.focus()
                    await pilot.pause()
                    self.assertIs(app.focused, query_input)
                    await pilot.press("enter")
                    cards = await wait_cards(1)
                    self.assertEqual([c.doc["title"] for c in cards], ["Third Doc"])

                    query_input.value = "empty1"
                    query_input.focus()
                    await pilot.pause()
                    self.assertIs(app.focused, query_input)
                    await pilot.press("enter")
                    await wait_cards(0)

                    query_input.value = "empty2"
                    query_input.focus()
                    await pilot.pause()
                    self.assertIs(app.focused, query_input)
                    await pilot.press("enter")
                    await wait_cards(0)

                    query_input.value = "again"
                    query_input.focus()
                    await pilot.pause()
                    self.assertIs(app.focused, query_input)
                    await pilot.press("enter")
                    cards = await wait_cards(2)
                    self.assertEqual([c.doc["title"] for c in cards], ["First Doc", "Second Doc"])

    async def test_tui_mascot_art_renders_in_header_and_welcome(self):
        art = tui.render_mascot_art(width=18)
        self.assertIsNotNone(art)
        lines = art.plain.splitlines()
        self.assertEqual(len(lines), 9)
        self.assertTrue(all(len(line) == 18 for line in lines))
        self.assertTrue(any(ch in art.plain for ch in ("▀", "▄")))
        self.assertIsNone(tui.render_mascot_art(width=18, image_path="/nonexistent/icon.png"))

        with tempfile.TemporaryDirectory() as tmpcfg:
            cfg_file = os.path.join(tmpcfg, "config.json")
            # Also verify legacy ext_lyx/ext_pdf and en_only config migration
            with open(cfg_file, "w", encoding="utf-8") as fh:
                json.dump({"ext_pdf": True, "ext_lyx": False, "en_only": True}, fh)
            loaded = tui.load_tui_config(cfg_file)
            self.assertEqual(loaded["restrict_exts"], ["pdf"])
            self.assertTrue(loaded["skip_extra_langs"])

            with (
                mock.patch.object(tui, "CONFIG_PATH", cfg_file),
                mock.patch(
                    "tui.llm_client.discover_local_models",
                    return_value=[dict(llm.RECOLL_ONLY_ENTRY)],
                ),
            ):
                app = tui.RecollTuiApp(no_llm=True)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause(0.05)
                    self.assertEqual(len(app.query("#header-mascot")), 1)
                    self.assertEqual(len(app.query("#welcome-mascot")), 1)

                    # Verify Model label and selector are vertically aligned on the same row
                    self.assertEqual(
                        app.query_one("#model-label").region.y,
                        app.query_one("#model-select").region.y,
                    )
                    # Verify Restrict/Prefer presets + Other input + live conflict warning
                    app.query_one("#chk-restrict-pdf", tui.Checkbox).value = True
                    app.query_one("#chk-prefer-lyx", tui.Checkbox).value = True
                    app.query_one("#restrict-other-input", tui.Input).value = ".odt, md"
                    await pilot.pause(0.05)

                    self.assertEqual(app._selected_restrict_exts(), ["pdf", "odt", "md"])
                    self.assertEqual(app._selected_prefer_exts(), ["lyx"])
                    status_text = str(app.query_one("#status-bar", tui.Static).render())
                    self.assertIn(".lyx", status_text)
                    self.assertIn("Restrict", status_text)

    async def test_tui_cli_ext_and_prefer_override_without_clobbering_config(self):
        with tempfile.TemporaryDirectory() as tmpcfg:
            cfg_file = os.path.join(tmpcfg, "config.json")
            original_cfg = {
                "model_id": "none",
                "theme": "tokyo-night",
                "restrict_exts": ["tex"],
                "restrict_other": "odt",
                "prefer_exts": ["pdf"],
                "prefer_other": "md",
                "skip_extra_langs": False,
            }
            with open(cfg_file, "w", encoding="utf-8") as fh:
                json.dump(original_cfg, fh)

            seen_plans: list[dict] = []

            def fake_run_batch_search(plan, confdir=None):
                seen_plans.append(dict(plan))
                return {"results": [], "query_count": len(plan.get("queries", [])), "total_candidates": 0}

            with (
                mock.patch.object(tui, "CONFIG_PATH", cfg_file),
                mock.patch(
                    "tui.llm_client.discover_local_models",
                    return_value=[dict(llm.RECOLL_ONLY_ENTRY)],
                ),
                mock.patch(
                    "tui.recoll_tui.rs.run_batch_search",
                    side_effect=fake_run_batch_search,
                ),
            ):
                app = tui.RecollTuiApp(
                    initial_query="houston states",
                    no_llm=True,
                    restrict_exts=["pdf", "lyx", "docx"],
                    prefer_exts=["lyx", "org"],
                )
                async with app.run_test(size=(120, 40)) as pilot:
                    for _ in range(30):
                        await pilot.pause(0.05)
                        if seen_plans:
                            break
                    self.assertEqual(app._selected_restrict_exts(), ["pdf", "lyx", "docx"])
                    self.assertEqual(app._selected_prefer_exts(), ["lyx", "org"])
                    self.assertTrue(app.query_one("#chk-restrict-pdf", tui.Checkbox).value)
                    self.assertTrue(app.query_one("#chk-restrict-lyx", tui.Checkbox).value)
                    self.assertFalse(app.query_one("#chk-restrict-tex", tui.Checkbox).value)
                    self.assertEqual(
                        app.query_one("#restrict-other-input", tui.Input).value, "docx"
                    )
                    self.assertTrue(app.query_one("#chk-prefer-lyx", tui.Checkbox).value)
                    self.assertFalse(app.query_one("#chk-prefer-pdf", tui.Checkbox).value)
                    self.assertEqual(
                        app.query_one("#prefer-other-input", tui.Input).value, "org"
                    )
                    self.assertTrue(seen_plans)
                    self.assertEqual(seen_plans[0].get("filters", {}).get("ext"), ["pdf", "lyx", "docx"])
                    # Effective prefer under Strict Restrict drops "org" (not in restrict) and keeps "lyx"
                    self.assertEqual(seen_plans[0].get("preferred_ext"), ["lyx"])

                    # Saved config must remain untouched after CLI-driven launch
                    with open(cfg_file, "r", encoding="utf-8") as fh:
                        saved = json.load(fh)
                    self.assertEqual(saved["restrict_exts"], ["tex"])
                    self.assertEqual(saved["restrict_other"], "odt")
                    self.assertEqual(saved["prefer_exts"], ["pdf"])
                    self.assertEqual(saved["prefer_other"], "md")

                    # Manually editing a restrict checkbox persists restrict, not CLI prefer
                    app.query_one("#chk-restrict-tex", tui.Checkbox).value = True
                    await pilot.pause(0.05)
                    with open(cfg_file, "r", encoding="utf-8") as fh:
                        saved_after = json.load(fh)
                    self.assertEqual(saved_after["restrict_exts"], ["pdf", "lyx", "tex"])
                    self.assertEqual(saved_after["restrict_other"], "docx")
                    self.assertEqual(saved_after["prefer_exts"], ["pdf"])
                    self.assertEqual(saved_after["prefer_other"], "md")


class TestCliAndKRunner(unittest.TestCase):
    def test_recoll_tui_parse_args_ext_and_prefer(self):
        args = tui.parse_args(
            ["houston", "states", "--ext", "pdf", "lyx", "--prefer", "lyx"]
        )
        self.assertEqual(args.query, ["houston", "states"])
        self.assertEqual(llm.parse_ext_list(args.ext), ["pdf", "lyx"])
        self.assertEqual(llm.parse_ext_list(args.prefer), ["lyx"])

        args2 = tui.parse_args(
            ["--ext", "pdf,md", "--restrict", ".tex", "--prefer", "lyx,pdf", "--", "houston states"]
        )
        self.assertEqual(args2.query, ["houston states"])
        self.assertEqual(llm.parse_ext_list(args2.ext), ["pdf", "md", "tex"])
        self.assertEqual(llm.parse_ext_list(args2.prefer), ["lyx", "pdf"])

        args_default = tui.parse_args(["houston"])
        self.assertIsNone(args_default.ext)
        self.assertIsNone(args_default.prefer)

    def test_krunner_parse_and_roundtrip(self):
        parsed = krunner.parse_krunner_query(
            "rh houston states --ext pdf lyx --prefer lyx"
        )
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.query, "houston states")
        self.assertEqual(parsed.restrict_exts, ("pdf", "lyx"))
        self.assertEqual(parsed.prefer_exts, ("lyx",))

        argv = krunner.build_recoll_tui_args(parsed)
        self.assertEqual(
            argv,
            ["--ext", "pdf", "lyx", "--prefer", "lyx", "--", "houston states"],
        )
        # Round-trip through recoll-tui's own argparse
        cli_args = tui.parse_args(argv)
        self.assertEqual(" ".join(cli_args.query), "houston states")
        self.assertEqual(llm.parse_ext_list(cli_args.ext), ["pdf", "lyx"])
        self.assertEqual(llm.parse_ext_list(cli_args.prefer), ["lyx"])

        title, subtext = krunner.format_match_display(parsed)
        self.assertEqual(title, 'Search Recoll TUI for "houston states"')
        self.assertEqual(subtext, "Only: .pdf, .lyx | Prefer: .lyx")

    def test_krunner_triggers_and_edge_cases(self):
        # Bare rh opens TUI
        bare = krunner.parse_krunner_query("rh")
        self.assertIsNotNone(bare)
        assert bare is not None
        self.assertEqual(bare.query, "")
        self.assertEqual(krunner.build_recoll_tui_args(bare), [])

        # Non-matching words are ignored
        self.assertIsNone(krunner.parse_krunner_query("rclone"))
        self.assertIsNone(krunner.parse_krunner_query("rhino"))

        # Single-char trigger requires whitespace
        self.assertIsNone(krunner.parse_krunner_query("r", trigger="r"))
        self.assertIsNone(krunner.parse_krunner_query("reboot", trigger="r"))
        single = krunner.parse_krunner_query("r houston states --no-llm", trigger="r")
        self.assertIsNotNone(single)
        assert single is not None
        self.assertEqual(single.query, "houston states")
        self.assertTrue(single.no_llm)
        self.assertEqual(krunner.build_trigger_regex("r"), r"^[rR]\s+.*$")
        self.assertEqual(krunner.build_trigger_regex("rh"), r"^[rR][hH](?:\s+.*)?$")

        # Live mid-typing edge cases: unclosed quote and trailing flag without values
        unclosed = krunner.parse_krunner_query('rh "houston states')
        self.assertIsNotNone(unclosed)
        dangling = krunner.parse_krunner_query("rh houston --ext")
        self.assertIsNotNone(dangling)
        assert dangling is not None
        self.assertEqual(dangling.query, "houston")
        self.assertEqual(dangling.restrict_exts, ())

        # Terminal command resolution
        self.assertEqual(krunner.resolve_terminal_command("konsole"), ["konsole", "-e"])
        self.assertEqual(krunner.resolve_terminal_command("ghostty"), ["ghostty", "-e"])
        self.assertEqual(krunner.resolve_terminal_command("kitty"), ["kitty", "--"])
        self.assertEqual(
            krunner.resolve_terminal_command("wezterm"), ["wezterm", "start", "--"]
        )


if __name__ == "__main__":
    unittest.main()
