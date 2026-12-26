"""Business rules register: parsing, checks, writes, briefs, tracing, adoption and packets."""

import errno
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


def test_adopt_keeps_a_readme_the_project_wrote(project):
    rules.init_register(project)
    readme = project / ".memory-seed" / "rules" / "README.md"
    readme.write_text("# Ours\n\nLocal notes.\n", encoding="utf-8")
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "README.md").write_text("# Theirs\n", encoding="utf-8")
    (old / "visits.md").write_text(_rule(1), encoding="utf-8")
    assert rules.adopt_register(project, "docs/rules").issues
    assert "Local notes." in readme.read_text("utf-8") and old.is_dir()


def test_adopt_moves_nothing_when_a_link_is_broken(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1, extra="- **ADR:** [x](missing.md)"), encoding="utf-8")
    assert any("broken link" in issue for issue in rules.adopt_register(project, "docs/rules", dry_run=True).issues)
    assert rules.adopt_register(project, "docs/rules").issues
    assert (old / "visits.md").is_file()


def test_adopt_lists_relative_links_into_the_old_folder(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1), encoding="utf-8")
    (project / "docs" / "overview.md").write_text("[v](rules/visits.md)\n", encoding="utf-8")
    _repo(project)
    assert rules.adopt_register(project, "docs/rules", dry_run=True).inbound == ["docs/overview.md"]


def test_reversed_index_markers_leave_the_readme_alone(project):
    rules.init_register(project)
    readme = project / ".memory-seed" / "rules" / "README.md"
    text = f"{rules.INDEX_END}\n{rules.INDEX_START}\n\n## Owner notes\n"
    readme.write_text(text, encoding="utf-8")
    assert rules.write_index(project) is False
    assert readme.read_text("utf-8") == text
    assert any("markers" in warning for warning in rules.check_rules(project).warnings)


def test_concurrent_proposals_keep_every_rule(project):
    from concurrent.futures import ThreadPoolExecutor

    _register(project, _rule(1))

    def propose(index):
        return rules.propose_rule(project, area="visits", title=f"T{index}", rule="R", source="S",
                                  owner="team", by="claude")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(propose, range(6)))
    assert len({result.rule_id for result in results}) == 6
    assert len(rules.load_rules(project)) == 7


def test_a_repeated_field_is_an_error_and_blocks_a_status_change(project):
    _register(project, _rule(1, status="proposed", extra="- **Status:** proposed"))
    assert any("appears twice" in error for error in rules.check_rules(project).errors)
    result = rules.change_status(project, action="confirm", rule_id="BR-001",
                                 decision=f"{ENTRY_ID}:d1", by="JNL")
    assert not result.ok


def test_an_id_in_two_files_never_reaches_a_packet(project):
    _register(project, _rule(1, status="withdrawn"), name="a.md")
    (project / ".memory-seed" / "rules" / "b.md").write_text(_rule(1), encoding="utf-8")
    with pytest.raises(TaskPacketValidationError):
        _materialize_business_rules({"business_rules": ["BR-001"]}, project)


def test_an_adr_anchor_must_be_in_the_file_it_names(project):
    _register(project, _rule(1))
    (project / ".memory-seed" / "rules" / "billing.md").write_text(_rule(2), encoding="utf-8")
    (project / ".memory-seed" / "decisions").mkdir()
    (project / ".memory-seed" / "decisions" / "adr_x.md").write_text(
        '{"replacement_ref": ".memory-seed/rules/billing.md#br-001"}\n', encoding="utf-8")
    assert any("billing.md#br-001" in error for error in rules.check_rules(project).errors)


def test_a_comment_is_not_a_test_title(project):
    _register(project, _rule(1))
    (project / "tests").mkdir()
    (project / "tests" / "test_x.py").write_text("def test_checkout():  # see BR-001\n    pass\n", encoding="utf-8")
    assert rules.trace_rules(project)["without_test_title"] == ["BR-001"]


def test_a_legacy_runtime_gets_no_register(tmp_path):
    (tmp_path / ".AGENTS" / "sessions").mkdir(parents=True)
    with pytest.raises(ValueError):
        rules.init_register(tmp_path)
    assert not (tmp_path / ".memory-seed").exists()


@pytest.mark.integration
def test_prepare_pr_refuses_duplicate_ids_when_already_up_to_date(project):
    from memory_seed.core import session_prepare_pr_branch

    _register(project, _rule(1))
    _repo(project)
    _git(project, "checkout", "-qb", "feature")
    (project / ".memory-seed" / "rules" / "a.md").write_text(_rule(1), encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "commit", "-qm", "a")
    result = session_prepare_pr_branch(project, branch="feature")
    assert not result.ready
    assert any("BR-001 is defined twice" in issue for issue in result.issues)


@pytest.mark.parametrize("text", [
    f"{rules.INDEX_START}\n## Owner notes\n",
    f"Use {rules.INDEX_START}.\n\n## Owner notes\n\n{rules.INDEX_START}\n{rules.INDEX_END}\n",
])
def test_malformed_markers_keep_a_readme(project, text):
    rules.init_register(project)
    readme = project / ".memory-seed" / "rules" / "README.md"
    readme.write_text(text, encoding="utf-8")
    rules.write_index(project)
    assert "## Owner notes" in readme.read_text("utf-8")
    text = readme.read_text("utf-8")
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "README.md").write_text("# Incoming\n", encoding="utf-8")
    (old / "visits.md").write_text(_rule(1), encoding="utf-8")
    assert rules.adopt_register(project, "docs/rules").issues
    assert readme.read_text("utf-8") == text


def test_adopt_waits_for_a_writer(project, monkeypatch):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1), encoding="utf-8")
    rules.init_register(project)
    real = rules._write_lock

    def proposal_first(directory):
        monkeypatch.setattr(rules, "_write_lock", real)
        assert rules.propose_rule(project, area="visits", title="T", rule="R", source="S",
                                  owner="team", by="claude").ok
        return real(directory)

    (project / ".memory-seed" / "rules" / "a.md").write_text("# A\n\n" + _rule(9), encoding="utf-8")
    (project / ".memory-seed" / "rules" / "a.md").unlink()
    monkeypatch.setattr(rules, "has_register", lambda cwd=".": True)
    monkeypatch.setattr(rules, "_write_lock", proposal_first)
    assert rules.adopt_register(project, "docs/rules").issues
    assert old.is_dir()
    assert [rule.status for rule in rules.load_rules(project)] == ["proposed"]


def test_adopt_follows_a_link_to_the_old_folder(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1, extra="- **See:** [here](./)"), encoding="utf-8")
    assert rules.adopt_register(project, "docs/rules").issues == []
    assert rules.check_rules(project).errors == []


def test_adopt_sees_reference_links(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1), encoding="utf-8")
    (project / "docs" / "overview.md").write_text("[r][v]\n\n[v]: rules/visits.md#br-001\n", encoding="utf-8")
    _repo(project)
    assert rules.adopt_register(project, "docs/rules", dry_run=True).inbound == ["docs/overview.md"]


def test_confirm_skips_a_fenced_example(project):
    example = "```\n- **Status:** proposed\n## heading\n```\n"
    _register(project, _rule(1, status="proposed").replace("- **Status:**", example + "- **Status:**"))
    assert rules.change_status(project, action="confirm", rule_id="BR-001",
                               decision=f"{ENTRY_ID}:d1", by="JNL").ok
    assert rules.find_rule(project, "BR-001").status == "confirmed"


def test_a_contradicting_rule_never_reaches_a_packet(project):
    _register(project, _rule(1, status="withdrawn", extra="- **Status:** confirmed"))
    with pytest.raises(TaskPacketValidationError):
        _materialize_business_rules({"business_rules": ["BR-001"]}, project)


def test_an_adr_anchor_is_checked_however_the_path_is_spelled(project):
    _register(project, _rule(1))
    (project / ".memory-seed" / "rules" / "billing.md").write_text(_rule(2), encoding="utf-8")
    (project / ".memory-seed" / "decisions").mkdir()
    (project / ".memory-seed" / "decisions" / "adr_x.md").write_text(
        '{"replacement_ref": "./.memory-seed/rules/billing.md#br-001"}\n', encoding="utf-8")
    assert any("billing.md#br-001" in error for error in rules.check_rules(project).errors)


def test_a_block_comment_is_not_a_test_title(project):
    _register(project, _rule(1))
    (project / "tests").mkdir()
    (project / "tests" / "a.js").write_text('it("checkout", () => {}); /* BR-001 */\n', encoding="utf-8")
    assert rules.trace_rules(project)["without_test_title"] == ["BR-001"]


@pytest.mark.parametrize("intro", [f"Use `{rules.INDEX_START}`.", f"```\n{rules.INDEX_START}\n```"])
def test_a_marker_shown_as_code_does_not_delimit_the_index(project, intro):
    rules.init_register(project)
    readme = project / ".memory-seed" / "rules" / "README.md"
    text = f"{intro}\n\n## Owner notes\n\n{rules.INDEX_END}\n"
    readme.write_text(text, encoding="utf-8")
    assert rules.write_index(project) is False
    assert readme.read_text("utf-8") == text


def test_confirm_leaves_fenced_examples_whole(project):
    example = "  ```\n  keep\n  ```\n"
    tail = "```\n- **Example:** keep\n```\n"
    entry = _rule(1, status="proposed", extra=tail).replace("- **Status:** proposed\n", "- **Status:** proposed\n" + example)
    _register(project, entry)
    assert rules.change_status(project, action="confirm", rule_id="BR-001",
                               decision=f"{ENTRY_ID}:d1", by="JNL").ok
    text = (project / ".memory-seed" / "rules" / "visits.md").read_text("utf-8")
    assert example in text and tail in text
    assert "Confirmed" in rules.find_rule(project, "BR-001").fields


def test_adopt_checks_adr_anchors_before_moving(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1), encoding="utf-8")
    (project / ".memory-seed" / "decisions").mkdir()
    (project / ".memory-seed" / "decisions" / "adr_x.md").write_text(
        '{"replacement_ref": ".MEMORY-SEED/rules/visits.md#br-002"}\n', encoding="utf-8")
    assert rules.adopt_register(project, "docs/rules").issues
    assert old.is_dir()


def test_adopt_ignores_code_and_reads_bracketed_references(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (old / "visits.md").write_text(_rule(1) + "```\n[v]: example-only.md\n```\n", encoding="utf-8")
    (project / "docs" / "overview.md").write_text("[r][v]\n\n[v]: <rules/visits.md#br-001>\n", encoding="utf-8")
    _repo(project)
    preview = rules.adopt_register(project, "docs/rules", dry_run=True)
    assert preview.issues == [] and preview.inbound == ["docs/overview.md"]


def test_a_commented_out_test_is_not_a_title(project):
    _register(project, _rule(1))
    (project / "tests").mkdir()
    (project / "tests" / "a.js").write_text('/*\nit("BR-001", () => {});\n*/\n', encoding="utf-8")
    assert rules.trace_rules(project)["without_test_title"] == ["BR-001"]


def test_a_failed_write_keeps_the_file(project):
    _register(project, _rule(1))
    path = project / ".memory-seed" / "rules" / "visits.md"
    before = path.read_bytes()
    with pytest.raises(UnicodeEncodeError):
        rules.propose_rule(project, area="visits", title="\ud800", rule="R", source="S", owner="o", by="b")
    assert path.read_bytes() == before


def test_a_full_disk_keeps_the_file(project, monkeypatch):
    _register(project, _rule(1))
    directory = project / ".memory-seed" / "rules"
    before = {path.name: path.read_bytes() for path in directory.iterdir()}

    def full_disk(_descriptor):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(rules.os, "fsync", full_disk)
    with pytest.raises(OSError, match="No space left"):
        rules.propose_rule(project, area="visits", title="T", rule="R", source="S", owner="o", by="b")
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before


@pytest.mark.parametrize("text", [
    f"~~~html\n{rules.INDEX_START}\n~~~\n\n## Owner notes\n\n{rules.INDEX_END}\n",
    f"{rules.INDEX_START} `note`\n## Owner notes\n{rules.INDEX_END}\n",
])
def test_only_a_bare_marker_line_delimits_the_index(project, text):
    rules.init_register(project)
    readme = project / ".memory-seed" / "rules" / "README.md"
    readme.write_text(text, encoding="utf-8")
    assert rules.write_index(project) is False
    assert readme.read_text("utf-8") == text


def test_adopt_keeps_a_file_edited_during_the_move(project, monkeypatch):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    source = old / "visits.md"
    source.write_text(_rule(1), encoding="utf-8")
    real = rules._move_files

    def edit_first(*args):
        source.write_text(_rule(1) + "Owner correction.\n", encoding="utf-8")
        return real(*args)

    monkeypatch.setattr(rules, "_move_files", edit_first)
    assert rules.adopt_register(project, "docs/rules").issues
    assert "Owner correction." in source.read_text("utf-8")
    assert not (project / ".memory-seed" / "rules" / "visits.md").exists()
    assert not list(old.glob("*.adopting"))


def test_adopt_rewrites_bracketed_and_titled_links(project):
    old = project / "docs" / "rules"
    old.mkdir(parents=True)
    (project / "docs" / "tax policy.md").write_text("x", encoding="utf-8")
    (project / "docs" / "overview.md").write_text("x", encoding="utf-8")
    (old / "visits.md").write_text(
        _rule(1) + '[a](../overview.md "Read first")\n\n[v]: <../tax policy.md>\n', encoding="utf-8")
    assert rules.adopt_register(project, "docs/rules").issues == []
    moved = (project / ".memory-seed" / "rules" / "visits.md").read_text("utf-8")
    assert '[a](../../docs/overview.md "Read first")' in moved
    assert "[v]: <../../docs/tax%20policy.md>" in moved


@pytest.mark.parametrize("fence", ["```\n", "~~~\n"])
def test_an_open_code_block_blocks_a_proposal(project, fence):
    _register(project, _rule(1), fence)
    assert any("never closed" in error for error in rules.check_rules(project).errors)
    result = rules.propose_rule(project, area="visits", title="T", rule="R", source="S", owner="o", by="b")
    assert not result.ok


def test_confirm_stays_outside_a_tilde_fence(project):
    fence = "~~~md\n- **Example:** keep\n~~~\n"
    _register(project, _rule(1, status="proposed", extra=fence))
    assert rules.change_status(project, action="confirm", rule_id="BR-001",
                               decision=f"{ENTRY_ID}:d1", by="JNL").ok
    assert fence in (project / ".memory-seed" / "rules" / "visits.md").read_text("utf-8")
    assert "Confirmed" in rules.find_rule(project, "BR-001").fields


@pytest.mark.skipif(__import__("os").name != "nt", reason="case-insensitive paths")
def test_an_adr_path_in_another_case_is_accepted_on_windows(project):
    _register(project, _rule(1))
    (project / ".memory-seed" / "decisions").mkdir()
    (project / ".memory-seed" / "decisions" / "adr_x.md").write_text(
        '{"replacement_ref": ".MEMORY-SEED/rules/visits.md#br-001"}\n', encoding="utf-8")
    assert rules.check_rules(project).errors == []
