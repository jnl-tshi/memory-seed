"""Draft loop, reference index and approved links, end to end on a small project."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from memory_seed.adr import promote_decision, record_reviewed_no_change, transition_adr
from memory_seed.core import apply_link_retract
from memory_seed.esr import _adr_head_reviews, _instant
from memory_seed.link_autoclassify import approve_link, approved_successors
from memory_seed.mcp_server import call_tool
from memory_seed.packet_draft import build_draft, format_report, new_draft, update_draft
from memory_seed.packet_render import render_task_packet
from memory_seed.retrieval import load_corpus
from memory_seed.task_packet import TaskPacketValidationError, compile_task_packet

SEED = Path(__file__).resolve().parents[1] / "memory_seed" / "seed" / ".memory-seed"

ADR = """---
format: memory-seed-adr/2
schema_version: 2
adr_id: adr_invoice_rounding
title: "Invoice totals round once, at the end"
topics:
  - billing
created_at: 2026-08-01T10:00:00Z
user_initials: JN
agent_type: codex
source: derived
---

# Invoice totals round once, at the end

## Current view

<!-- memory-seed-derived-current-view:start -->
Status: **Accepted**

### Decision

Sum invoice lines unrounded and round the invoice total once.
<!-- memory-seed-derived-current-view:end -->

## Event ledger

### revision-proposed - 2026-08-01T10:00:00Z

```json
{
  "event_id": "adre_00000000000000000001",
  "founding_quote": "Round the invoice total once.",
  "founding_source": "docs/CONSTITUTION.md#L1",
  "impact_provenance": "preserved",
  "source": "derived"
}
```

#### Decision

Sum invoice lines unrounded and round the invoice total once.

#### Reason

Totals must match.

#### Impact

Invoices are stable.
"""


def _entry(stamp: str, entry_id: str, title: str) -> str:
    return (
        f"## 2026-08-01 {stamp} - {title}\n\n"
        f"```yaml\nentry_id: {entry_id}\nuser_initials: JN\nagent_type: codex\n"
        "project_path: .\nsubproject_path: null\n```\n\n"
        f"### Decision\n\n- D: {title}.\n- R: Totals must match.\n- F: `src/invoice.py`.\n\n"
    )


class PacketDraftTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "shop"
        memory = self.root / ".memory-seed"
        skills = memory / "skills"
        for folder in (skills, memory / "sessions", memory / "decisions", memory / "rules",
                       memory / "retrieval-profiles" / "implementation", self.root / "src"):
            folder.mkdir(parents=True)
        for name in ("agent-rules.md", "skills/session_logging.md", "skills/subagent_orientation.md",
                     "retrieval-profiles/implementation/v1.yaml", "retrieval-profiles/implementation/v2.yaml"):
            (memory / name).write_bytes((SEED / name).read_bytes())
        (self.root / "docs").mkdir()
        (self.root / "docs" / "CONSTITUTION.md").write_text(
            "# Constitution\n\n**Version:** 1.0 — **RATIFIED 2026-08-01** by JN.\n\n## 1. Vision\n\nBill correctly.\n",
            encoding="utf-8")
        (self.root / "src" / "invoice.py").write_text("def total(lines):\n    return sum(lines)\n", encoding="utf-8")
        (memory / "sessions" / "2026-08-01.md").write_text(
            _entry("09:00", "mse_draftold001", "Round invoice totals once")
            + _entry("10:00", "mse_draftnew001", "Invoice totals ignore cancelled lines"),
            encoding="utf-8")
        (memory / "decisions" / "adr_invoice_rounding.md").write_text(ADR, encoding="utf-8")
        (memory / "rules" / "billing.md").write_text(
            "# Billing\n\n### BR-001 - Invoice totals show two decimals {#br-001}\n\n"
            "- **Rule:** An invoice total is shown with two decimals.\n- **Source:** owner, 2026-08-01\n"
            "- **Owner:** JN\n- **Status:** confirmed\n", encoding="utf-8")
        for args in (("init", "-b", "main"), ("config", "user.email", "t@example.com"),
                     ("config", "user.name", "T"), ("add", "."), ("commit", "-m", "fixture")):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

    def draft(self, **changes):
        return update_draft(new_draft(), {
            "objective": "Review how invoice totals are rounded", "handoff": "review",
            "files": ["src/invoice.py"], **changes,
        })

    def test_review_renders_first_try_with_unnamed_adr_rule_and_suggestion(self) -> None:
        report = build_draft(self.root, self.draft())
        self.assertEqual([], report["problems"])
        prompt = render_task_packet(report["packet"], "p.json", handoff="review")
        self.assertIn("## Where to look first", prompt)
        self.assertIn("adr_invoice_rounding (proposed)", prompt)
        self.assertIn("BR-001 (confirmed)", prompt)
        self.assertEqual([], report["dispatch"]["business_rules"])  # found rules never bind
        self.assertNotIn("Possible missing links", prompt)
        self.assertEqual(
            [("mse_draftnew001:d1", "mse_draftold001:d1")],
            [(item["source"], item["target"]) for item in report["link_suggestions"]],
        )

    def test_every_problem_is_reported_at_once(self) -> None:
        report = build_draft(self.root, self.draft(
            objective="", handoff="implementation", files=["src/*.py"], base_branch="nope"))
        self.assertLessEqual(
            {"objective", "files", "checks", "base_branch"}, {item["field"] for item in report["problems"]})
        self.assertIsNone(report["packet"])

    def test_writing_handoff_compiles_with_a_check_and_a_named_rule_binds(self) -> None:
        report = build_draft(self.root, self.draft(
            handoff="implementation", checks=["python -m pytest"], include=["BR-001"]))
        self.assertEqual([], report["problems"])
        prompt = render_task_packet(report["packet"], "p.json", handoff="implementation")
        self.assertIn("## Business rules", prompt)
        self.assertNotIn("rules", report["packet"].get("reference_index", {}))

    def test_exclude_drops_an_index_line(self) -> None:
        report = build_draft(self.root, self.draft(exclude=["adr_invoice_rounding"]))
        self.assertEqual([], report["index"]["adrs"])

    def test_approved_link_is_written_once_and_stops_being_suggested(self) -> None:
        approved = approve_link(
            self.root, "mse_draftnew001:d1", "mse_draftold001:d1", kind="related", approved_by="JN")
        self.assertIn('approved_by: "JN"', (self.root / approved["file"]).read_text(encoding="utf-8"))
        newer = next(c for c in load_corpus(self.root, granularity="entry") if c.entry_id == "mse_draftnew001")
        self.assertIn("mse_draftold001", " ".join([*newer.related_entries, *map(str, newer.decision_edges)]))
        self.assertEqual([], build_draft(self.root, self.draft())["link_suggestions"])

    def approve(self, kind: str, minute: int) -> dict:
        return approve_link(self.root, "mse_draftnew001", "mse_draftold001", kind=kind,
                            approved_by="JN", now=datetime(2026, 8, 2, 10, minute))

    def test_approval_refuses_duplicates_and_a_shared_minute(self) -> None:
        self.approve("evolves", 0)
        for kind, minute in (("evolves", 1), ("replaces", 1), ("related", 0)):
            with self.assertRaises(ValueError):
                self.approve(kind, minute)
        self.approve("related", 1)

    def test_approved_successor_of_an_adr_head_is_queued_until_reviewed(self) -> None:
        accepted = promote_decision(
            self.root, adr_id="adr_cancelled", source_entry_id="mse_draftold001", source_decision="d1",
            title="Invoice rounding", topics=(), user_initials="JN", agent_type="codex",
            source="write-time", timestamp="2026-08-01T13:00:00")
        self.assertTrue(accepted.ok, accepted.issues)
        moved = transition_adr(
            self.root, adr_id="adr_cancelled", status="accepted", decision_ref="mse_draftold001:d1",
            update_entry_id="mse_draftold001", expected_previous_status="proposed",
            source="write-time", timestamp="2026-08-01T14:00:00")
        self.assertTrue(moved.ok, moved.issues)
        self.assertEqual([], _adr_head_reviews(self.root))
        self.approve("related", 0)
        self.assertEqual([], _adr_head_reviews(self.root))
        self.approve("replaces", 1)
        self.assertIn("approved replaces successor mse_draftnew001", " ".join(_adr_head_reviews(self.root)))
        (self.root / ".memory-seed" / "sessions" / "links" / "2026-08" / "2026-08-09.md").write_bytes(b"\xff\xfe")
        self.assertIn("approved replaces", " ".join(_adr_head_reviews(self.root)))
        self.assertTrue(record_reviewed_no_change(
            self.root, adr_id="adr_cancelled", entry_id="mse_draftnew001", reason="Still holds.",
            timestamp="2026-08-03T09:00:00").ok)
        self.assertEqual([], _adr_head_reviews(self.root))

    def test_retracting_one_decision_keeps_a_sibling_approval(self) -> None:
        path = self.root / ".memory-seed" / "sessions" / "2026-08-01.md"
        path.write_text(
            path.read_text(encoding="utf-8")
            + "## 2026-08-01 11:00 - Two changes\n\n```yaml\nentry_id: mse_drafttwo001\nuser_initials: JN\n"
            "agent_type: codex\nproject_path: .\nsubproject_path: null\n```\n\n### Records\n\n"
            "#### D1 - Decision: One\n\n- D: One.\n  - Scope: a.\n  - Disposition: done.\n- R: Why.\n\n#### D2 - Decision: Two\n\n- D: Two.\n  - Scope: a.\n  - Disposition: done.\n- R: Why.\n",
            encoding="utf-8")
        for minute, source in ((0, "d1"), (1, "d2")):
            approve_link(self.root, f"mse_drafttwo001:{source}", "mse_draftold001", kind="evolves",
                         approved_by="JN", now=datetime(2026, 8, 2, 10, minute))
        retracted = apply_link_retract(
            self.root, from_entry="mse_drafttwo001", kind="evolves", ref="d2 -> mse_draftold001",
            timestamp="2026-08-02 10:02")
        self.assertTrue(retracted.ok, retracted)
        chunks = load_corpus(self.root, granularity="entry")
        self.assertEqual(["mse_drafttwo001:d1"], [item[0] for item in approved_successors(self.root, chunks)])

    def test_retired_and_duplicated_rules_are_reported_and_listed_consistently(self) -> None:
        rules = self.root / ".memory-seed" / "rules" / "billing.md"
        rules.write_text(
            rules.read_text(encoding="utf-8")
            + "\n### BR-002 - Old invoice footer {#br-002}\n\n- **Rule:** Gone.\n- **Source:** owner\n"
            "- **Owner:** JN\n- **Status:** withdrawn\n"
            "\n### BR-001 - Invoice copy {#br-001}\n\n- **Rule:** Copy.\n- **Source:** owner\n"
            "- **Owner:** JN\n- **Status:** withdrawn\n", encoding="utf-8")
        report = build_draft(self.root, self.draft(objective="", include=["BR-002"]))
        self.assertIn("BR-002 is withdrawn", " ".join(item["message"] for item in report["problems"]))
        listed = build_draft(self.root, self.draft())["packet"]["reference_index"]["rules"]
        self.assertEqual([("BR-001", "confirmed")], [(row["id"], row["status"]) for row in listed])

    def test_retyped_edge_is_not_reported_as_approved(self) -> None:
        self.approve("evolves", 0)
        retracted = apply_link_retract(
            self.root, from_entry="mse_draftnew001", kind="evolves", ref="mse_draftold001",
            retype="refines", timestamp="2026-08-02 10:01")
        self.assertTrue(retracted.ok, retracted)
        chunks = load_corpus(self.root, granularity="entry")
        self.assertEqual([], approved_successors(self.root, chunks))

    def test_review_time_is_compared_as_an_instant(self) -> None:
        local = datetime(2026, 8, 2, 10, 0).astimezone()
        self.assertEqual(local, _instant("2026-08-02 10:00"))
        self.assertEqual(local, _instant(local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))

    def test_approving_a_retracted_link_writes_nothing(self) -> None:
        written = self.root / self.approve("related", 0)["file"]
        retracted = apply_link_retract(
            self.root, from_entry="mse_draftnew001", kind="related", ref="mse_draftold001",
            timestamp="2026-08-02 10:01")
        self.assertTrue(retracted.ok, retracted)
        before = written.read_bytes()
        with self.assertRaisesRegex(ValueError, "no effect"):
            self.approve("related", 2)
        self.assertEqual(before, written.read_bytes())

    def test_bad_ids_are_all_reported_and_the_index_stays_capped(self) -> None:
        report = build_draft(self.root, self.draft(
            objective="", include=["adr_nope", "BR-999", "constitution:v1#nope", "mse_nope:d1"]))
        said = " ".join(item["message"] for item in report["problems"])
        for identifier in ("adr_nope", "BR-999", "constitution:v1#nope", "mse_nope:d1"):
            self.assertIn(identifier, said)
        dispatch = build_draft(self.root, self.draft())["dispatch"]
        dispatch["reference_index"] = {"adrs": [f"adr_{n}" for n in range(6)]}
        with self.assertRaisesRegex(TaskPacketValidationError, "at most 5"):
            compile_task_packet(dispatch, build_draft(self.root, self.draft())["binding"], self.root)

    def test_files_to_be_created_are_named_and_the_review_criterion_is_not_a_command(self) -> None:
        report = build_draft(self.root, self.draft(
            handoff="implementation", checks=["python -m pytest"], files=["src/invoice.py", "src/invocie.py"]))
        self.assertIn("create them: src/invocie.py", format_report(report))
        prompt = render_task_packet(build_draft(self.root, self.draft())["packet"], "p.json", handoff="review")
        self.assertIn("(a criterion, not a command)", prompt)

    def test_a_malformed_mcp_draft_is_an_error_not_a_crash(self) -> None:
        for extra in ({"draft": {"files": None}}, {"draft": {"objective": None}}, {"draft": "x"}, {"files": 5}, {"files": "abc"}):
            result = call_tool("memory_task_packet_draft", {"cwd": str(self.root), **extra})
            self.assertEqual("invalid_input", result["error"]["code"])

    def test_backwards_link_is_rolled_back(self) -> None:
        with self.assertRaises(ValueError):
            approve_link(self.root, "mse_draftold001", "mse_draftnew001", kind="evolves", approved_by="JN")
        self.assertFalse((self.root / ".memory-seed" / "sessions" / "links").exists()
                         and any((self.root / ".memory-seed" / "sessions" / "links").rglob("*.md")))

    def test_mcp_draft_writes_nothing_and_renders_from_its_output(self) -> None:
        drafted = call_tool("memory_task_packet_draft", {
            "cwd": str(self.root), "objective": "Review how invoice totals are rounded",
            "handoff": "review", "files": ["src/invoice.py"]})
        self.assertTrue(drafted["ready"], drafted["problems"])
        rendered = call_tool("memory_task_packet_render", {
            "cwd": str(self.root), "packet_path": "p.json",
            "dispatch": drafted["dispatch"], "binding": drafted["binding"]})
        self.assertIn("## Where to look first", rendered["prompt"])
        status = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain", "--", "src", "docs"],
                                capture_output=True, text=True, check=True).stdout
        self.assertEqual("", status)


if __name__ == "__main__":
    unittest.main()
