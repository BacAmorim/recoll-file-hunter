"""Unit tests for recoll_search.py and recoll_mcp_server.py."""

import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "plugin", "scripts")
)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import recoll_mcp_server as mcp  # noqa: E402
import recoll_search as rs  # noqa: E402


class TestConfigAndFormatting(unittest.TestCase):
    def test_parse_recoll_conf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            conf_path = os.path.join(tmpdir, "recoll.conf")
            with open(conf_path, "w", encoding="utf-8") as fh:
                fh.write(
                    "# comment\n"
                    "topdirs = /home/user/Docs \\\n"
                    '  "/home/user/My Papers"\n'
                    "indexstemminglanguages = english portuguese\n"
                )
            parsed = rs.parse_recoll_conf(tmpdir)
            self.assertEqual(
                parsed["topdirs"], ["/home/user/Docs", "/home/user/My Papers"]
            )
            self.assertEqual(parsed["stemming_languages"], ["english", "portuguese"])

    def test_parse_recoll_conf_defaults_when_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            parsed = rs.parse_recoll_conf(tmpdir)
            self.assertEqual(parsed["topdirs"], [])
            self.assertEqual(parsed["stemming_languages"], ["english"])

    def test_clean_snippet_html(self):
        raw = 'Before <span class="rclmatch">Physics</span> &amp; &quot;Math&quot;   after\nline'
        self.assertEqual(rs.clean_snippet_html(raw), 'Before Physics & "Math" after line')

    def test_format_mtime_and_url_to_path(self):
        self.assertEqual(rs.format_mtime("01654003718"), "2022-05-31")
        self.assertIsNone(rs.format_mtime(""))
        self.assertEqual(
            rs.url_to_path("file:///home/user/My%20Docs/paper%201.pdf"),
            "/home/user/My Docs/paper 1.pdf",
        )
        self.assertIsNone(rs.url_to_path("https://example.com/a.pdf"))

    def test_extract_doc_metadata_includes_folder(self):
        class DummyDoc:
            rcludi = "/home/user/Docs/note.lyx|"
            url = "file:///home/user/Docs/note.lyx"
            ipath = ""
            title = ""
            author = ""
            mtype = "application/x-lyx"
            mtime = "01654003718"
            fbytes = "1234"
            filename = "note.lyx"
            relevancyrating = "100%"
            sig = "abc"

        meta = rs.extract_doc_metadata(DummyDoc())
        self.assertEqual(meta["path"], "/home/user/Docs/note.lyx")
        self.assertEqual(meta["folder"], "/home/user/Docs")


class TestLyxAndTitleMatching(unittest.TestCase):
    def test_extract_lyx_title_with_nested_inset_and_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lyx_ok = os.path.join(tmpdir, "notes.lyx")
            with open(lyx_ok, "w", encoding="utf-8") as fh:
                fh.write(
                    "#LyX 2.3 created this file.\n"
                    "\\begin_body\n"
                    "\\begin_layout Title\n"
                    "Derivation of Peierls\n"
                    "\\begin_inset Note Note\n"
                    "status open\n"
                    "\\begin_layout Plain Layout\n"
                    "ignore this inset text\n"
                    "\\end_layout\n"
                    "\\end_inset\n"
                    " substition\n"
                    "\\end_layout\n"
                )
            self.assertEqual(
                rs.extract_lyx_title(lyx_ok), "Derivation of Peierls substition"
            )

            lyx_no_title = os.path.join(tmpdir, "untitled.lyx")
            with open(lyx_no_title, "w", encoding="utf-8") as fh:
                fh.write("\\begin_body\n\\begin_layout Standard\nHello\n\\end_layout\n")
            self.assertEqual(rs.extract_lyx_title(lyx_no_title), "")

            txt_file = os.path.join(tmpdir, "notes.txt")
            with open(txt_file, "w", encoding="utf-8") as fh:
                fh.write("\\begin_layout Title\nIgnore\n\\end_layout\n")
            self.assertEqual(rs.extract_lyx_title(txt_file), "")

    def test_score_title_match_fuzzy_and_accents(self):
        self.assertEqual(
            rs.score_title_match("Peierls substitution vs length gauge", "Peierls substitution"),
            1.0,
        )
        typo_score = rs.score_title_match(
            "Derivation of Peierls substition and its generalizations",
            "Peierls substitution",
        )
        self.assertGreater(typo_score, 0.9)
        pt_score = rs.score_title_match(
            "Substituição de Peierls em redes", "substituicao peierls"
        )
        self.assertEqual(pt_score, 1.0)
        self.assertEqual(
            rs.score_title_match("Quantum Hall effect in graphene", "Peierls substitution"),
            0.0,
        )

    def test_find_companion_pdf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lyx_with_pdf = os.path.join(tmpdir, "peierls.lyx")
            pdf_sibling = os.path.join(tmpdir, "peierls.pdf")
            lyx_without_pdf = os.path.join(tmpdir, "solo.lyx")
            for p in (lyx_with_pdf, pdf_sibling, lyx_without_pdf):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("")
            self.assertEqual(rs.find_companion_pdf(lyx_with_pdf), pdf_sibling)
            self.assertIsNone(rs.find_companion_pdf(lyx_without_pdf))
            self.assertIsNone(rs.find_companion_pdf(pdf_sibling))


class TestQueryConstruction(unittest.TestCase):
    def test_build_filter_clause_single_and_multi(self):
        clause = rs.build_filter_clause(
            {
                "ext": [".LYX", "pdf"],
                "dir": '/home/user/Papers "2024"',
                "author": "Alice Smith",
                "date_from": "2022-01-01",
                "date_to": "2025-12-31",
            }
        )
        self.assertEqual(
            clause,
            '(ext:lyx OR ext:pdf) dir:"/home/user/Papers \\"2024\\"" '
            'author:"Alice Smith" date:2022-01-01/2025-12-31',
        )

    def test_build_filter_clause_single_ext_and_invalid_date(self):
        self.assertEqual(rs.build_filter_clause({"ext": ["pdf"]}), "ext:pdf")
        with self.assertRaises(ValueError):
            rs.build_filter_clause({"date_from": "2022/01/01"})

    def test_merge_filters_per_query_override(self):
        base = {"ext": ["lyx", "pdf"], "dir": "/home/user/Docs"}
        merged = rs.merge_filters(base, {"query": "peierls", "ext": ["lyx"]})
        self.assertEqual(merged, {"ext": ["lyx"], "dir": "/home/user/Docs"})
        self.assertEqual(base["ext"], ["lyx", "pdf"])

    def test_apply_field_scope(self):
        self.assertEqual(rs.apply_field_scope("quantum hall", "any"), "quantum hall")
        self.assertEqual(rs.apply_field_scope("quantum hall", "body"), "quantum hall")
        self.assertEqual(
            rs.apply_field_scope('(quantum OR "spin hall") -draft ext:pdf', "title"),
            '( title:quantum OR title:"spin hall" ) -draft ext:pdf',
        )
        self.assertEqual(
            rs.apply_field_scope("notes lecture", "filename"),
            "filename:notes filename:lecture",
        )
        self.assertEqual(
            rs.apply_field_scope("graphene -review", "body_only"),
            "graphene -review -title:graphene",
        )


class TestRrfFusion(unittest.TestCase):
    def _doc(
        self,
        udi,
        filename,
        path,
        size=1000,
        mtime="2024-01-01",
        title="",
        snippets=None,
    ):
        return {
            "udi": udi,
            "url": f"file://{path}",
            "path": path,
            "ipath": "",
            "title": title,
            "author": "",
            "mtype": "application/pdf",
            "mtime": mtime,
            "size": size,
            "filename": filename,
            "relevancyrating": "100%",
            "sig": "sig1",
            "snippets": snippets or [],
        }

    def test_fuse_rrf_weights_and_deduplication(self):
        d1 = self._doc(
            "udi1",
            "a.pdf",
            "/docs/a.pdf",
            title="A",
            snippets=[{"page": 1, "term": "x", "text": "alpha"}],
        )
        d2 = self._doc(
            "udi2",
            "b.pdf",
            "/docs/b.pdf",
            title="B",
            snippets=[{"page": 2, "term": "y", "text": "beta"}],
        )
        d1_q2 = self._doc(
            "udi1",
            "a.pdf",
            "/docs/a.pdf",
            title="A",
            snippets=[{"page": 3, "term": "z", "text": "gamma"}],
        )

        fused = rs.fuse_rrf(
            [
                {"query_index": 0, "weight": 1.2, "hits": [(1, d2), (2, d1)]},
                {"query_index": 1, "weight": 1.0, "hits": [(1, d1_q2)]},
            ],
            k=60,
            top_k=10,
        )
        self.assertEqual([d["udi"] for d in fused], ["udi1", "udi2"])
        expected_d1 = round(1.2 / 62 + 1.0 / 61, 6)
        self.assertEqual(fused[0]["rrf_score"], expected_d1)
        self.assertEqual(len(fused[0]["snippets"]), 2)
        self.assertEqual(
            fused[0]["matched_queries"],
            [{"query_index": 0, "rank": 2}, {"query_index": 1, "rank": 1}],
        )

    def test_collapse_dups_across_mtimes_prefers_non_backup_and_newer(self):
        backup = self._doc(
            "u_bak", "paper.pdf", "/home/user/Dropbox_Backups/paper.pdf", mtime="2025-01-01"
        )
        older = self._doc(
            "u_old", "paper.pdf", "/home/user/Archive/paper.pdf", mtime="2022-01-01"
        )
        newer = self._doc(
            "u_new", "paper.pdf", "/home/user/Active/paper.pdf", mtime="2024-06-01"
        )

        fused = rs.fuse_rrf(
            [
                {"query_index": 0, "weight": 1.0, "hits": [(1, backup), (2, older), (3, newer)]},
            ],
            k=60,
            collapse_dups=True,
        )
        self.assertEqual(len(fused), 1)
        self.assertEqual(fused[0]["path"], "/home/user/Active/paper.pdf")
        self.assertEqual(fused[0]["rrf_score"], round(1.0 / 61, 6))
        self.assertEqual(fused[0]["duplicate_count"], 2)

    def test_title_hint_boosts_lyx_with_extracted_title_above_untitled_pdf(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lyx_path = os.path.join(tmpdir, "notes_peierls.lyx")
            with open(lyx_path, "w", encoding="utf-8") as fh:
                fh.write(
                    "\\begin_body\n"
                    "\\begin_layout Title\n"
                    "Derivation of Peierls substition\n"
                    "\\end_layout\n"
                )
            untitled_pdf = self._doc(
                "u_pdf", "thesis.pdf", os.path.join(tmpdir, "thesis.pdf"), title=""
            )
            lyx_doc = self._doc("u_lyx", "notes_peierls.lyx", lyx_path, title="")
            fused = rs.fuse_rrf(
                [
                    {"query_index": 0, "weight": 1.0, "hits": [(1, untitled_pdf), (4, lyx_doc)]},
                ],
                k=60,
                title_hint="Peierls substitution",
            )
            self.assertEqual(fused[0]["udi"], "u_lyx")
            self.assertEqual(fused[0]["title"], "Derivation of Peierls substition")
            self.assertEqual(fused[0]["title_source"], "lyx_header")
            self.assertGreater(fused[0]["title_match_score"], 0.9)


class TestExcerptWindowing(unittest.TestCase):
    def test_term_windows_cover_multiple_terms_and_respect_cap(self):
        prefix = "a " * 600
        middle = "b " * 600
        suffix = "c " * 600
        text = f"{prefix} Berry curvature appears here. {middle} Topological invariant here. {suffix}"
        res = rs.slice_excerpt_windows(
            text=text, terms=["berry curvature", "topological"], max_chars=900
        )
        self.assertEqual(res["mode"], "term_windows")
        self.assertLessEqual(res["returned_chars"], 900)
        combined = " ".join(w["text"] for w in res["windows"])
        self.assertIn("Berry curvature", combined)
        self.assertIn("Topological", combined)

    def test_offset_fallback_and_hard_cap(self):
        text = "x" * 10000
        res = rs.slice_excerpt_windows(text=text, terms=[], offset=100, max_chars=50000)
        self.assertEqual(res["mode"], "offset_slice")
        self.assertEqual(res["returned_chars"], rs.MAX_EXCERPT_CHARS_CAP)
        self.assertTrue(res["truncated"])


class TestNativeOpen(unittest.TestCase):
    def test_resolve_open_command(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = os.path.join(tmpdir, "note.lyx")
            with open(file_path, "w", encoding="utf-8") as fh:
                fh.write("")

            self.assertEqual(
                rs.resolve_open_command(file_path, reveal_folder=False),
                ["xdg-open", file_path],
            )
            self.assertEqual(
                rs.resolve_open_command(tmpdir, reveal_folder=True),
                ["xdg-open", tmpdir],
            )

            with mock.patch("recoll_search.shutil.which", side_effect=lambda c: "/usr/bin/dolphin" if c == "dolphin" else None):
                self.assertEqual(
                    rs.resolve_open_command(file_path, reveal_folder=True),
                    ["dolphin", "--select", file_path],
                )

            with mock.patch("recoll_search.shutil.which", side_effect=lambda c: "/usr/bin/nautilus" if c == "nautilus" else None):
                self.assertEqual(
                    rs.resolve_open_command(file_path, reveal_folder=True),
                    ["nautilus", "--select", file_path],
                )

            with mock.patch("recoll_search.shutil.which", return_value=None):
                self.assertEqual(
                    rs.resolve_open_command(file_path, reveal_folder=True),
                    ["xdg-open", tmpdir],
                )

    def test_cmd_open_dry_run_and_pdf_and_missing(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lyx_path = os.path.join(tmpdir, "note.lyx")
            pdf_path = os.path.join(tmpdir, "note.pdf")
            for p in (lyx_path, pdf_path):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("")

            parser = rs.build_parser()
            args_file = parser.parse_args(["open", "--path", lyx_path, "--dry-run"])
            res_file = rs.cmd_open(args_file)
            self.assertEqual(res_file["count"], 1)
            self.assertEqual(res_file["opened"][0]["mode"], "file")
            self.assertEqual(res_file["opened"][0]["command"], ["xdg-open", lyx_path])

            with mock.patch("recoll_search.shutil.which", side_effect=lambda c: "/usr/bin/dolphin" if c == "dolphin" else None):
                args_folder = parser.parse_args(
                    ["open", "--path", lyx_path, "--folder", "--dry-run"]
                )
                res_folder = rs.cmd_open(args_folder)
                self.assertEqual(res_folder["opened"][0]["mode"], "folder")
                self.assertEqual(
                    res_folder["opened"][0]["command"], ["dolphin", "--select", lyx_path]
                )

            args_pdf = parser.parse_args(["open", "--path", lyx_path, "--pdf", "--dry-run"])
            res_pdf = rs.cmd_open(args_pdf)
            self.assertEqual(res_pdf["opened"][0]["target"], pdf_path)
            self.assertEqual(res_pdf["opened"][0]["command"], ["xdg-open", pdf_path])

            args_missing = parser.parse_args(
                ["open", "--path", os.path.join(tmpdir, "missing.lyx"), "--dry-run"]
            )
            with self.assertRaises(FileNotFoundError):
                rs.cmd_open(args_missing)


class TestMcpServer(unittest.TestCase):
    def test_initialize_notification_ping_and_unknown_method(self):
        init_resp = mcp.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "recoll-search")

        self.assertIsNone(
            mcp.handle_jsonrpc_message(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        )

        ping_resp = mcp.handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 2, "method": "ping"}
        )
        self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": 2, "result": {}})

        unknown_resp = mcp.handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}
        )
        self.assertEqual(unknown_resp["error"]["code"], -32601)

    def test_tools_list_and_tools_call_and_error_handling(self):
        list_resp = mcp.handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list"}
        )
        tools = list_resp["result"]["tools"]
        self.assertEqual(
            [t["name"] for t in tools],
            ["recoll_batch_search", "recoll_excerpt", "recoll_open", "recoll_info"],
        )
        for t in tools:
            self.assertIn("inputSchema", t)
            self.assertEqual(t["inputSchema"]["type"], "object")

        with tempfile.TemporaryDirectory() as tmpdir:
            lyx_path = os.path.join(tmpdir, "note.lyx")
            with open(lyx_path, "w", encoding="utf-8") as fh:
                fh.write("")
            call_resp = mcp.handle_jsonrpc_message(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "recoll_open",
                        "arguments": {"path": lyx_path, "dry_run": True},
                    },
                }
            )
            self.assertFalse(call_resp["result"]["isError"])
            payload = json.loads(call_resp["result"]["content"][0]["text"])
            self.assertEqual(payload["count"], 1)
            self.assertEqual(payload["opened"][0]["command"], ["xdg-open", lyx_path])

        err_resp = mcp.handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            }
        )
        self.assertTrue(err_resp["result"]["isError"])
        self.assertIn("Unknown tool", err_resp["result"]["content"][0]["text"])

    def test_serve_stdio_handles_parse_error_and_valid_lines(self):
        stdin = io.StringIO(
            "not-json\n"
            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"})
            + "\n"
        )
        stdout = io.StringIO()
        rc = mcp.serve_stdio(stdin=stdin, stdout=stdout)
        self.assertEqual(rc, 0)
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]["error"]["code"], -32700)
        self.assertEqual(lines[1], {"jsonrpc": "2.0", "id": 9, "result": {}})


class TestPreferredExtAndStrictRestrict(unittest.TestCase):
    def test_parse_ext_list_and_strict_restrict_resolution(self):
        self.assertEqual(
            rs.parse_ext_list([".PDF", " lyx, .tex ; md ", "pdf"]),
            ["pdf", "lyx", "tex", "md"],
        )
        restrict, eff_pref, excl_pref = rs.resolve_ext_preferences(
            ["pdf"], ["lyx", "tex"]
        )
        self.assertEqual(restrict, ["pdf"])
        self.assertEqual(eff_pref, [])
        self.assertEqual(excl_pref, ["lyx", "tex"])

        restrict2, eff_pref2, excl_pref2 = rs.resolve_ext_preferences(
            ["pdf", "lyx"], ["lyx", "md"]
        )
        self.assertEqual(restrict2, ["pdf", "lyx"])
        self.assertEqual(eff_pref2, ["lyx"])
        self.assertEqual(excl_pref2, ["md"])

    def test_fuse_rrf_boosts_preferred_extension(self):
        per_query_hits = [
            {
                "query_index": 0,
                "weight": 1.0,
                "hits": [
                    (
                        1,
                        {
                            "udi": "u-pdf",
                            "url": "file:///notes/a.pdf",
                            "path": "/notes/a.pdf",
                            "filename": "a.pdf",
                            "title": "A",
                            "snippets": [],
                        },
                    ),
                    (
                        2,
                        {
                            "udi": "u-tex",
                            "url": "file:///notes/b.tex",
                            "path": "/notes/b.tex",
                            "filename": "b.tex",
                            "title": "B",
                            "snippets": [],
                        },
                    ),
                ],
            }
        ]
        fused = rs.fuse_rrf(
            per_query_hits,
            preferred_ext=["tex"],
            preferred_ext_boost=1.4,
            enrich_titles=False,
        )
        self.assertEqual(fused[0]["udi"], "u-tex")
        self.assertTrue(fused[0].get("preferred_ext_match"))
        self.assertNotIn("preferred_ext_match", fused[1])


if __name__ == "__main__":
    unittest.main()
