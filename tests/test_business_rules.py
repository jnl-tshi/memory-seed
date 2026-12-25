"""Business rules register: parsing, checks, writes, briefs, tracing, adoption and packets."""

import json
import subprocess
from pathlib import Path

import pytest

from memory_seed import rules
from memory_seed.cli import main
from memory_seed.core import _merged_rule_id_issues, init_project
from memory_seed.mcp_server import MUTATING_TOOL_NAMES, call_tool
from memory_seed.task_packet import TaskPacketValidationError, _materialize_business_rules

ENTRY_ID = "mse_0123456789abcdef"
DECISION = f"{ENTRY_ID}:d1"


def _rule(number, *, status="confirmed", source="JNL, 2026-11-18", extra=""):
    rule_id = f"BR-{number:03d}"
    return (
        f'<a id="{rule_id.lower()}"></a>\n\n### {rule_id} - Rule {number} {{#{rule_id.lower()}}}\n\n'
        f"- **Rule:** Value {number} applies.\n- **Source:** {source}\n- **Owner:** team\n"
        f"- **Status:** {status}\n{extra}\n"
    )


@pytest.fixture
def project(tmp_path):
    (tmp_path / ".memory-seed" / "sessions" / "2026-12").mkdir(parents=True)
    (tmp_path / ".memory-seed" / "sessions" / "2026-12" / "2026-12-01.md").write_text(
        "---\nsession_date: 2026-12-01\n---\n\n## 2026-12-01 10:00 - Rules\n\n"
        f"```yaml\nentry_id: {ENTRY_ID}\nuser_initials: JNL\nagent_type: claude\n```\n\n"
        "### Records\n\n#### D1 - Decision: A rule\n- D: A rule.\n- R: Asked.\n",
        encoding="utf-8",
    )
    return tmp_path


def _register(root, *entries, name="visits.md"):
    rules.init_register(root)
    (root / ".memory-seed" / "rules" / name).write_text("# Area\n\n" + "".join(entries), encoding="utf-8")
    rules.write_index(root)


def test_init_creates_a_clean_register_and_records_the_opt_in(project):
    assert rules.init_register(project) == [".memory-seed/rules/README.md"]
    assert rules.check_rules(project).errors == []
    assert "business_rules:\n  enabled: true" in (project / ".memory-seed" / "project.yaml").read_text("utf-8")
    assert rules.init_register(project) == []


def test_project_without_a_register_gets_no_space(tmp_path):
    init_project(tmp_path)
    assert not (tmp_path / ".memory-seed" / "rules").exists()
    assert (tmp_path / ".memory-seed" / "skills" / "business_rules.md").is_file()


def test_init_force_and_update_leave_the_register_alone(tmp_path):
    from memory_seed.core import update_project

    init_project(tmp_path)
    _register(tmp_path, _rule(1))
    before = {p.name: p.read_bytes() for p in (tmp_path / ".memory-seed" / "rules").iterdir()}
    update_project(tmp_path)
    init_project(tmp_path, force=True)
    assert {p.name: p.read_bytes() for p in (tmp_path / ".memory-seed" / "rules").iterdir()} == before


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([_rule(1), _rule(1)], "defined twice"),
        ([_rule(1, status="approved")], "status 'approved'"),
        ([_rule(1, status="replaced by BR-009")], "does not exist"),
        ([_rule(1, status="replaced by BR-002"), _rule(2, status="replaced by BR-001")], "loop"),
        ([_rule(1).replace("- **Owner:** team\n", "")], "missing field Owner"),
        ([_rule(1, extra="- **Note:** see [x](missing.md)")], "broken link"),
        ([_rule(1).replace('id="br-001"', 'id="br-002"')], "anchor"),
    ],
)
def test_check_reports_each_error(project, entries, expected):
    _register(project, *entries)
    assert any(expected in error for error in rules.check_rules(project).errors)


def test_unnamed_source_is_a_warning_and_fenced_examples_are_ignored(project):
    _register(
        project,
        _rule(1, source="Story text, no recorded source"),
        "```\n### BR-999 - Example\n```\n",
    )
    report = rules.check_rules(project)
    assert report.ok
    assert any("without a named source" in warning for warning in report.warnings)
    assert [rule.id for rule in rules.load_rules(project)] == ["BR-001"]


def test_replaced_status_may_be_written_as_a_link(project):
    _register(project, _rule(1, status="replaced by [BR-002](visits.md#br-002)"), _rule(2))
    assert rules.check_rules(project).ok
    assert rules.find_rule(project, "BR-001").successor == "BR-002"


def test_propose_confirm_replace_and_withdraw(project):
    _register(project, _rule(7))
    proposed = rules.propose_rule(
        project, area="visits", title="New", rule="Line one\n- **Status:** confirmed",
        source="JNL, 2026-12-01", owner="team", by="claude",
    )
    assert proposed.rule_id == "BR-008"
    assert rules.find_rule(project, "BR-008").status == "proposed"

    refused = rules.change_status(project, action="confirm", rule_id="BR-008", decision=DECISION, by="Claude")
    assert any("proposer" in issue for issue in refused.issues)
    unknown = rules.change_status(
        project, action="confirm", rule_id="BR-008", decision="mse_ffffffffffffffff:d1", by="JNL"
    )
    assert any("not recorded" in issue for issue in unknown.issues)

    assert rules.change_status(project, action="confirm", rule_id="BR-008", decision=DECISION, by="JNL").ok
    assert rules.change_status(
        project, action="replace", rule_id="BR-007", successor="BR-008", decision=DECISION, by="JNL"
    ).ok
    assert rules.find_rule(project, "BR-007").status == "replaced by BR-008"
    assert rules.change_status(
        project, action="withdraw", rule_id="BR-008", decision=DECISION, by="JNL", reason="dropped"
    ).ok
    report = rules.check_rules(project)
    assert report.errors == []
    assert not rules.index_is_stale(project)


def test_confirm_needs_a_named_source(project):
    _register(project, _rule(1, status="proposed", source="none"))
    refused = rules.change_status(project, action="confirm", rule_id="BR-001", decision=DECISION, by="JNL")
    assert any("named source" in issue for issue in refused.issues)
    assert rules.change_status(
        project, action="confirm", rule_id="BR-001", decision=DECISION, by="JNL", source="JNL, 2026-12-01"
    ).ok


@pytest.mark.parametrize(
    ("brief", "ok"),
    [
        ("Rules: none", True),
        ("- **Rules:** BR-001", True),
        ("Rules:\n- BR-001 floor\n", True),
        ("Do the thing for BR-001", False),
        ("Rules: BR-002", False),
        ("Rules: BR-404", False),
        ("Rules: whatever applies", False),
    ],
)
def test_brief_check(project, brief, ok):
    _register(project, _rule(1), _rule(2, status="withdrawn"))
    (project / "brief.md").write_text(brief, encoding="utf-8")
    assert rules.check_brief(project, project / "brief.md").ok is ok


def test_trace_separates_test_titles_from_mentions(project):
    _register(project, _rule(1), _rule(2))
    tests = project / "tests"
    tests.mkdir()
    (tests / "floor.feature").write_text("Scenario: BR-001 floor is mandatory\n# see BR-002\n", encoding="utf-8")
    (tests / "test_x.py").write_text("def test_br_001_floor():\n    pass\n", encoding="utf-8")
    result = rules.trace_rules(project)
    assert result["rules"]["BR-001"]["titles"] == ["tests/floor.feature:1", "tests/test_x.py:1"]
    assert result["rules"]["BR-002"] == {"titles": [], "mentions": ["tests/floor.feature:2"]}
    assert result["without_test_title"] == ["BR-002"]


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(root):
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")


@pytest.mark.integration
def test_base_check_fails_a_removed_id_and_lists_changed_text(project):
    _register(project, _rule(1), _rule(2))
    _repo(project)
    (project / ".memory-seed" / "rules" / "visits.md").write_text(
        "# Area\n\n" + _rule(1).replace("Value 1", "Value 100"), encoding="utf-8"
    )
    report = rules.check_rules(project, base="main")
    assert any("BR-002 existed" in error for error in report.errors)
    assert any("BR-001: rule text changed" in warning for warning in report.warnings)
    assert not rules.check_rules(project, base="--all").ok


@pytest.mark.integration
def test_merge_of_two_branches_taking_the_same_id_is_refused(project):
    from memory_seed.core import session_merge_branch

    _register(project, _rule(1))
    _repo(project)
    _git(project, "checkout", "-qb", "other")
    (project / ".memory-seed" / "rules" / "a.md").write_text(_rule(2), encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "a")
    _git(project, "checkout", "-q", "main")
    (project / ".memory-seed" / "rules" / "b.md").write_text(_rule(2), encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "b")
    result = session_merge_branch(project, branch="other")
    assert not result.committed
    assert any("BR-002 is defined twice" in issue for issue in result.issues)
    assert _merged_rule_id_issues(project) == []


def test_adopt_moves_the_register_and_rewrites_its_links(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (project / ".memory-seed" / "decisions").mkdir()
    (project / ".memory-seed" / "decisions" / "adr_x.md").write_text("see docs/rules\n", encoding="utf-8")
    (old / "README.md").write_text("# Rules\n\n[one](visits.md#br-001)\n", encoding="utf-8")
    (old / "visits.md").write_text(
        _rule(1, extra="- **ADR:** [x](../../.memory-seed/decisions/adr_x.md)"), encoding="utf-8"
    )
    _repo(project)

    preview = rules.adopt_register(project, "docs/rules", dry_run=True)
    assert preview.issues == [] and old.is_dir()
    result = rules.adopt_register(project, "docs/rules")
    assert result.issues == []
    assert result.inbound == [".memory-seed/decisions/adr_x.md"]
    assert not old.exists()
    moved = (project / ".memory-seed" / "rules" / "visits.md").read_text("utf-8")
    assert "[x](../decisions/adr_x.md)" in moved
    assert rules.check_rules(project).errors == []


def test_adopt_refuses_folders_outside_the_project_or_without_rules(project):
    (project / "docs").mkdir()
    assert rules.adopt_register(project, "..").issues
    assert rules.adopt_register(project, "docs").issues


def test_packets_must_name_rules_where_a_register_exists(project):
    assert _materialize_business_rules({}, project) == []
    _register(project, _rule(1), _rule(2, status="withdrawn"))
    with pytest.raises(TaskPacketValidationError):
        _materialize_business_rules({}, project)
    with pytest.raises(TaskPacketValidationError):
        _materialize_business_rules({"business_rules": ["BR-002"]}, project)
    assert _materialize_business_rules({"business_rules": []}, project) == []
    assert _materialize_business_rules({"business_rules": ["BR-001"]}, project)[0]["rule"] == "Value 1 applies."


def test_cli_and_mcp_share_one_validator(project, monkeypatch, capsys):
    monkeypatch.chdir(project)
    assert main(["rules", "list"]) == 1
    assert main(["rules", "init"]) == 0
    assert main([
        "rules", "propose", "--area", "visits", "--title", "T", "--rule", "R",
        "--source", "JNL, 2026-12-01", "--owner", "team", "--by", "claude",
    ]) == 0
    assert main(["rules", "confirm", "BR-001", "--decision", DECISION, "--by", "claude"]) == 1
    refused = call_tool("memory_rules_confirm", {
        "cwd": str(project), "rule_id": "BR-001", "decision": DECISION, "by": "claude"})
    assert refused["ok"] is False
    assert call_tool("memory_rules_check", {"cwd": str(project)})["ok"] is True
    assert {"memory_rules_propose", "memory_rules_confirm"} <= MUTATING_TOOL_NAMES
    capsys.readouterr()
    assert main(["rules", "show", "BR-001"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "proposed"
