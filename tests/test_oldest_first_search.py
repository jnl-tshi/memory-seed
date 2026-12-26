import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from memory_seed import discovery
from memory_seed.cli import main
from memory_seed.mcp_server import TOOLS, _project_search_payload, call_tool
from memory_seed.retrieval import search_memory
from memory_seed.semantic_cache import RECENCY_FLOOR

TODAY = date(2026, 12, 26)
QUERY = "widget cache"


def entry(entry_id, stamp, title, body, extra=""):
    return (
        f"## {stamp} - {title}\n\n```yaml\nentry_id: {entry_id}\nuser_initials: JN\n"
        f"agent_type: codex\nproject_path: .\nsubproject_path: null\n{extra}```\n\n{body}\n"
    )


def decision(text):
    return f"### Decision\n\n- D: {text}\n- R: Needed."


class OldestFirstSearchTests(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(tempfile.mkdtemp(prefix="memory-seed-oldest-test-"))
        self.addCleanup(lambda: shutil.rmtree(self.cwd, ignore_errors=True))
        sessions = self.cwd / ".memory-seed" / "sessions"
        sessions.mkdir(parents=True)
        files = {
            "2026-06-01.md": entry(
                "mse_unrelated0000000", "2026-06-01 09:00", "Logo colours", decision("Use a green logo.")
            ),
            "2026-07-01.md": entry(
                "mse_original00000000", "2026-07-01 09:00", "Widget cache origin",
                decision("Start a widget cache so lookups stay local."),
            )
            + entry(
                "mse_phraseonly000000", "2026-07-01 10:00", "Zebra notes",
                "### Summary\n\n- Zebras, and one aside about the Widget\n  Cache.\n\n" + decision("Feed zebras."),
            ),
            "2026-12-20.md": entry(
                "mse_rework0000000000", "2026-12-20 09:00", "Widget cache rework",
                decision("Rework the widget cache: widget cache keys, widget cache expiry."),
                "replaces:\n  - mse_original00000000\n",
            ),
        }
        for name, text in files.items():
            (sessions / name).write_text(text, encoding="utf-8")

    def search(self, query=QUERY, **kwargs):
        return search_memory(query, self.cwd, semantic_enabled=False, today=TODAY, **kwargs)

    def ids(self, payload):
        return [row["entry_id"] for row in payload["results"]]

    def test_default_order_is_unchanged(self):
        self.assertEqual(self.search(), self.search(order="relevance"))
        self.assertNotIn("order", self.search())

    def test_oldest_lists_replaced_original_first_and_drops_unrelated(self):
        payload = self.search(order="oldest")
        self.assertEqual(
            self.ids(payload), ["mse_original00000000", "mse_phraseonly000000", "mse_rework0000000000"]
        )
        self.assertEqual(payload["order"], "oldest")
        self.assertEqual(payload["matched_count"], 3)
        self.assertEqual(payload["results"][0]["granularity"], "entry")

    def test_exact_phrase_passes_a_strict_cutoff(self):
        self.assertIn("mse_phraseonly000000", self.ids(self.search(order="oldest", min_relevance=1.0)))

    def test_exact_phrase_matches_whole_words_and_plurals(self):
        sessions = self.cwd / ".memory-seed" / "sessions"
        (sessions / "2026-05-01.md").write_text(
            entry("mse_refused000000000", "2026-05-01 09:00", "Access", decision("The request was refused.")),
            encoding="utf-8",
        )
        (sessions / "2026-05-02.md").write_text(
            entry("mse_plural0000000000", "2026-05-02 09:00", "Caches", decision("Two widget caches.")),
            encoding="utf-8",
        )
        self.assertNotIn("mse_refused000000000", self.ids(self.search("fuse", order="oldest")))
        self.assertIn("mse_plural0000000000", self.ids(self.search(order="oldest", min_relevance=1.0)))

    def test_discovery_skips_early_hits_that_cannot_be_pinned(self):
        profile = Path(".memory-seed/retrieval-profiles/design-discovery/v2.yaml")
        target = self.cwd / profile
        target.parent.mkdir(parents=True)
        repo = Path(__file__).resolve().parents[1]
        shutil.copy(repo / profile, target)
        (self.cwd / "docs").mkdir()
        shutil.copy(repo / "docs" / "CONSTITUTION.md", self.cwd / "docs" / "CONSTITUTION.md")
        sessions = self.cwd / ".memory-seed" / "sessions"
        (sessions / "2026-05-03.md").write_text(
            "".join(
                entry(f"ms-0000000{n}", f"2026-05-03 09:0{n}", "Widget cache note", "A widget cache note.")
                for n in range(1, 7)
            ),
            encoding="utf-8",
        )
        result = discovery.discovery_evidence(self.cwd, query=QUERY, order="oldest")
        self.assertFalse(result["empty"])
        self.assertEqual(result["search_hits"][0]["ref"], "mse_original00000000:d1")

    def test_top_k_applies_after_the_date_sort(self):
        payload = self.search(order="oldest", top_k=1)
        self.assertEqual(self.ids(payload), ["mse_original00000000"])
        self.assertEqual(payload["matched_count"], 3)

    def test_relevance_label_is_measured_against_the_whole_pool(self):
        row = self.search(order="oldest", top_k=2)["results"][1]
        self.assertEqual(row["entry_id"], "mse_phraseonly000000")
        self.assertEqual(row["relevance"], "weak")

    def test_date_filter_still_applies(self):
        payload = self.search(order="oldest", date_from=date(2026, 12, 1))
        self.assertEqual(self.ids(payload), ["mse_rework0000000000"])

    def test_no_match_returns_nothing(self):
        payload = self.search("qqqq", order="oldest")
        self.assertEqual(payload["results"], [])
        self.assertTrue(payload["no_match_above_threshold"])

    def test_invalid_arguments_are_rejected(self):
        for kwargs in ({"order": "newest"}, {"order": "oldest", "min_relevance": 1.5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.search(**kwargs)

    def test_mcp_tool_matches_the_service(self):
        tool = call_tool(
            "memory_search",
            {"query": QUERY, "cwd": str(self.cwd), "semantic_enabled": False, "order": "oldest"},
            today=TODAY,
        )
        self.assertEqual(tool, _project_search_payload(self.search(order="oldest")))

    def test_mcp_recency_floor_default_matches_the_library(self):
        schema = next(t for t in TOOLS if t["name"] == "memory_search")["inputSchema"]
        self.assertEqual(schema["properties"]["recency_floor"]["default"], RECENCY_FLOOR)
        tool = call_tool(
            "memory_search", {"query": QUERY, "cwd": str(self.cwd), "semantic_enabled": False}, today=TODAY
        )
        self.assertEqual(tool, _project_search_payload(self.search()))

    def test_discovery_search_pins_follow_the_order(self):
        def refs(**kwargs):
            return [hit["ref"] for hit in discovery._search_pins(self.cwd, QUERY, [], 5, **kwargs)[1]]

        self.assertEqual(refs(order="oldest")[0], "mse_original00000000:d1")
        self.assertEqual(refs()[0], "mse_rework0000000000:d1")

    def test_cli_and_mcp_discovery_pass_the_order_through(self):
        empty = {"ok": True, "empty": True, "pack": None}
        with mock.patch.object(discovery, "discovery_evidence", return_value=empty) as fake:
            with contextlib.redirect_stdout(io.StringIO()):
                main(["discovery", "evidence", "--query", QUERY, "--order", "oldest",
                      "--min-relevance", "0.5", "--cwd", str(self.cwd), "--json"])
            call_tool("memory_discovery_evidence",
                      {"query": QUERY, "cwd": str(self.cwd), "order": "oldest", "min_relevance": 0.5})
        self.assertEqual(fake.call_count, 2)
        for call in fake.call_args_list:
            self.assertEqual((call.kwargs["order"], call.kwargs["min_relevance"]), ("oldest", 0.5))


if __name__ == "__main__":
    unittest.main()
