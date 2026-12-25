from __future__ import annotations

import json
import os
import re
import hashlib
import secrets
import shutil
import stat
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Mapping, Sequence

from .text_files import (
    normalize_text,
    read_json_file,
    read_text_file,
    scan_implicit_text_io,
    scan_text_encoding,
    write_json_file,
    write_text_file,
)

PACKAGE_ROOT = Path(__file__).resolve().parent
SEED_ROOT = PACKAGE_ROOT / "seed"
VERSION = "2.25"
# The published package version (pyproject.toml). Pins the MCP server that `init`
# and `update` write into agent configs; tests/test_mcp_merge.py guards the match.
PACKAGE_VERSION = "2.25.1"
MEMORY_DIR_NAME = ".memory-seed"
MANAGED_SEED_MANIFEST_PATH = f"{MEMORY_DIR_NAME}/managed-seed.json"
MANAGED_SEED_MANIFEST_SCHEMA = "memory-seed/managed-seed-digests"
MANAGED_SEED_MANIFEST_VERSION = 1

# Published v2.24.0 seed preimages that changed later on the 2.24 line. These
# let a project without a manifest take the first safe refresh: an exact known
# seed is replaceable, while any unrecognised bytes are preserved as local work.
KNOWN_LEGACY_MANAGED_SEED_DIGESTS: dict[str, frozenset[str]] = {
    f"{MEMORY_DIR_NAME}/skills/agent_collaboration.md": frozenset(
        {
            "sha256:fe67600b6a427b3f09ac3cdde51957f2063c102bd01b9095e65fd8a14ee25f1e",
            "sha256:f72018fab132734ec3a9230a6ef86f29bc2807de7c1a8173bd6b807aecd982d0",
        }
    ),
    f"{MEMORY_DIR_NAME}/skills/orientation.md": frozenset(
        {"sha256:4ac656c3302ee42ff90b9a877c7078f28fd05f1e98e622d1702a43e91bf1498b"}
    ),
    f"{MEMORY_DIR_NAME}/skills/memory_doctor.md": frozenset(
        {"sha256:937822ba25ff9a318d5dd292ccd88bca6ccd38265a7b0432da2f7591f0174d98"}
    ),
    f"{MEMORY_DIR_NAME}/skills/proposal_lifecycle.md": frozenset(
        {"sha256:a0e72e1ab4d9d9684061fa68e5961a8e96d7f374289d7c841834a8d982507866"}
    ),
    f"{MEMORY_DIR_NAME}/hooks/file-touch-decisions.py": frozenset(
        {"sha256:112743cba739d8fbfefbcec407f90e43131db7e3dfcce0c17f31ea0104887882"}
    ),
    f"{MEMORY_DIR_NAME}/hooks/prepare-commit-msg.py": frozenset(
        {"sha256:7a2252cbecf190fca5013ac049d088bb2568aa9179b3421cd6405d487e2eed7f"}
    ),
    f"{MEMORY_DIR_NAME}/hooks/session-log-check.py": frozenset(
        {"sha256:de61e1f884ef951aaee457129dc07d9816cfa135e15a9afd56c280d617e970dc"}
    ),
    f"{MEMORY_DIR_NAME}/hooks/session-start-context.py": frozenset(
        {"sha256:2089edad8c38638846e4f7b1078a0507b12a0071d4f2dda9b8370f2fc245ed3d"}
    ),
}
LEGACY_MEMORY_DIR_NAME = ".AGENTS"
BACKUP_IGNORE_ENTRY = ".memory-seed/backups/"
LOCAL_CONFIG_IGNORE_ENTRY = ".memory-seed/local.yaml"
SESSION_CHECKPOINT_IGNORE_ENTRY = ".memory-seed/.session-log-check-state"
HOOK_IMPORT_WARNING_IGNORE_ENTRY = ".memory-seed/.session-log-import-warning-stamp"
SUPERPOWERS_SDD_IGNORE_ENTRY = ".superpowers/sdd/"
DEFAULT_WORKTREE_NAMESPACES = {
    "codex": ".codex/worktrees",
    "claude": ".claude/worktrees",
    "gemini": ".gemini/worktrees",
    "cursor": ".cursor/worktrees",
}
DEFAULT_ROOT_WRITE_POLICY = "explicit-override"
DEFAULT_UNMANAGED_WRITE_POLICY = "warn"

# Entry-point "routing" files share their names with files other tools own
# (HyperFrames also uses AGENTS.md/CLAUDE.md). When one of these already exists
# and is NOT ours (no memory-system-version frontmatter), we inject a marker-
# delimited managed block that routes into .memory-seed/ instead of overwriting
# the host's content, then re-sync that block in place on later updates. Mirrors
# the JSON config merge philosophy (_merge_grouped_hook / _COPILOT_STARTUP_MARKER).
ROUTING_DESTINATIONS = {
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".github/copilot-instructions.md",
}
PROJECT_BLOCK_ROUTING_DESTINATIONS = frozenset({"AGENTS.md", "CLAUDE.md"})
_ROUTING_BLOCK_RE = re.compile(
    r"<!-- BEGIN memory-seed.*?<!-- END memory-seed -->", re.DOTALL
)
_PROJECT_BLOCK_RE = re.compile(
    r"<!-- BEGIN project[^\n]*-->(?P<body>.*?)<!-- END project -->", re.DOTALL
)
_PROJECT_BLOCK_BEGIN = "<!-- BEGIN project"
_PROJECT_BLOCK_END = "<!-- END project -->"
# The block carries no version stamp: a foreign file is host-owned and not
# version-tracked (doctor likewise skips it from version-mismatch), so the
# block is re-synced only when its *body* changes, never on a bare version bump.
_ROUTING_STANZA = (
    "<!-- BEGIN memory-seed (managed block — edits inside are overwritten on update) -->\n"
    "## Memory (Memory Seed runtime)\n"
    "\n"
    "This project has a Memory Seed runtime in `.memory-seed/`. Before substantive work, read in order:\n"
    "\n"
    "1. `.memory-seed/agent-rules.md` — operating contract (retrieval, session-log discipline, End Of Turn)\n"
    "2. `.memory-seed/index.md` — orientation, active state, inheritance\n"
    "3. `.memory-seed/policy.md` — constraints\n"
    "4. `.memory-seed/skills/index.md` — skill trigger registry\n"
    "\n"
    "Append a session entry to the active grouped session target "
    "(`.memory-seed/sessions/YYYY-MM/YYYY-MM-DD.md` by default) after meaningful work.\n"
    "Instructions above this block remain authoritative for their own domain.\n"
    "<!-- END memory-seed -->"
)

SESSION_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")
SESSION_DAY_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})$")
SESSION_MONTH_DIR_RE = re.compile(r"^(\d{4}-\d{2})$")
SESSION_USER_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_RESERVED_SESSION_STEMS = {"index", "readme", "policy"}
HEADING_RE = re.compile(r"^##\s+(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class SeedFile:
    source: Path
    destination: str
    # Agent this file belongs to (e.g. "claude"). None = agent-agnostic, always
    # installed. Agent-tagged files are installed only when that agent is selected.
    agent: str | None = None


CORE_RETRIEVAL_PROFILES = (
    ("implementation", 1),
    ("bug-investigation", 1),
    ("research", 1),
    ("adr-review", 1),
    ("refactoring", 1),
    ("architecture", 1),
    # v2 of each profile extends its v1 and turns on selectors.source_references
    # (decision S: sources followed one hop). v1 stays immutable and unchanged.
    ("implementation", 2),
    ("bug-investigation", 2),
    ("research", 2),
    ("adr-review", 2),
    ("refactoring", 2),
    ("architecture", 2),
    # Design Discovery's authority lookup (`memory-seed discovery evidence`).
    ("design-discovery", 1),
    ("design-discovery", 2),
)


def _core_retrieval_profile_destination(profile_id: str, profile_version: int) -> str:
    return (
        f"{MEMORY_DIR_NAME}/retrieval-profiles/{profile_id}/"
        f"v{profile_version}.yaml"
    )


CORE_RETRIEVAL_PROFILE_DESTINATIONS = frozenset(
    _core_retrieval_profile_destination(profile_id, profile_version)
    for profile_id, profile_version in CORE_RETRIEVAL_PROFILES
)


@dataclass(frozen=True)
class BranchStatus:
    is_git_repo: bool
    branch: str | None
    is_integration_branch: bool
    dirty: bool
    upstream: str | None
    ahead: int | None
    behind: int | None
    worktree_count: int
    recent_merge_commit: str | None
    warnings: tuple[str, ...]
    recommendation: str

    def to_dict(self) -> dict:
        return {
            "is_git_repo": self.is_git_repo,
            "branch": self.branch,
            "is_integration_branch": self.is_integration_branch,
            "dirty": self.dirty,
            "upstream": self.upstream,
            "ahead": self.ahead,
            "behind": self.behind,
            "worktree_count": self.worktree_count,
            "recent_merge_commit": self.recent_merge_commit,
            "warnings": list(self.warnings),
            "recommendation": self.recommendation,
            "worktree_guard_command": "memory-seed worktree guard --agent <agent> --write-intent",
        }


@dataclass(frozen=True)
class CommitCadence:
    """Measured checkpoint pressure for the current task branch.

    The signal is deliberately multi-dimensional: a branch can be healthy with
    a broad code change, or with several small memory decisions, but not with
    accumulating evidence across several dimensions.  It is a warning surface,
    never an automatic integration gate.
    """

    available: bool
    base_ref: str | None
    target_ref: str | None
    entries: int = 0
    decisions: int = 0
    files: int = 0
    churn: int = 0
    moderate_signals: tuple[str, ...] = ()
    high_signals: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    recommendation: str = "Cadence measurements are unavailable."

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "base_ref": self.base_ref,
            "target_ref": self.target_ref,
            "metrics": {
                "entries": self.entries,
                "decisions": self.decisions,
                "files": self.files,
                "churn": self.churn,
            },
            "thresholds": {
                "moderate": dict(_COMMIT_CADENCE_MODERATE),
                "high": dict(_COMMIT_CADENCE_HIGH),
            },
            "moderate_signals": list(self.moderate_signals),
            "high_signals": list(self.high_signals),
            "warnings": list(self.warnings),
            "recommendation": self.recommendation,
        }


@dataclass(frozen=True)
class WorktreeGuardConfig:
    root_write_policy: str
    unmanaged_write_policy: str
    namespaces: dict[str, str]
    home_lease_stale_minutes: int = 180


@dataclass(frozen=True)
class WorktreeGuardStatus:
    ok: bool
    severity: str
    agent_type: str | None
    classification: str
    safe_to_write: bool
    write_intent: bool
    current_branch: str | None
    head: str | None
    dirty: bool | None
    worktree_path: str | None
    repo_root: str | None
    expected_namespace: str | None
    actual_namespace_owner: str | None
    root_write_policy: str
    unmanaged_write_policy: str
    recommended_next_action: str
    warnings: tuple[str, ...] = ()
    cadence: CommitCadence | None = None
    is_home: bool = False

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "severity": self.severity,
            "agent_type": self.agent_type,
            "classification": self.classification,
            "is_home": self.is_home,
            "safe_to_write": self.safe_to_write,
            "write_intent": self.write_intent,
            "current_branch": self.current_branch,
            "head": self.head,
            "dirty": self.dirty,
            "worktree_path": self.worktree_path,
            "repo_root": self.repo_root,
            "expected_namespace": self.expected_namespace,
            "actual_namespace_owner": self.actual_namespace_owner,
            "root_write_policy": self.root_write_policy,
            "unmanaged_write_policy": self.unmanaged_write_policy,
            "recommended_next_action": self.recommended_next_action,
            "warnings": list(self.warnings),
            "cadence": self.cadence.to_dict() if self.cadence is not None else None,
        }


@dataclass(frozen=True)
class SkillProfile:
    description: str
    skills: tuple[str, ...]


@dataclass(frozen=True)
class SkillSelection:
    profiles: set[str]
    selected: set[str]
    ignored: set[str]
    explicit: bool


@dataclass(frozen=True)
class SkillStatus:
    core: list[str]
    installed_optional: list[str]
    selected_optional: list[str]
    ignored: list[str]
    available_optional: list[str]
    profiles: dict[str, list[str]]
    profile_descriptions: dict[str, str]
    descriptions: dict[str, str]

    def __getitem__(self, key: str):
        return getattr(self, key)


@dataclass(frozen=True)
class Runtime:
    workspace_root: Path
    memory_dir: Path
    legacy: bool = False


@dataclass(frozen=True)
class SessionDocument:
    path: Path
    session_date: str
    user: str | None
    layout: Literal["legacy-flat", "per-user-day", "month-flat", "month-user"]


@dataclass(frozen=True)
class SessionTarget:
    path: Path
    session_date: str
    user: str | None
    layout: Literal["legacy-flat", "per-user-day", "month-flat", "month-user"]


@dataclass(frozen=True)
class DiagramSidecarDocument:
    path: Path
    diagram_date: str | None
    layout: Literal["legacy-diagram", "month-diagram"]
    malformed_reason: str | None = None


@dataclass(frozen=True)
class LinkSidecarDocument:
    path: Path
    link_date: str | None
    layout: Literal["legacy-link", "month-link"]
    malformed_reason: str | None = None


@dataclass(frozen=True)
class TopicSidecarDocument:
    """Topic sidecars under ``sessions/topics`` - the third family, after
    diagrams and links.

    Exists for the same reason those do: append-only forbids reopening a
    published entry, so a topic learned about it later has nowhere else to
    live. A topic is a per-entry ATTRIBUTE rather than an edge, but its sidecar
    block identity still mirrors links and diagrams: ``(entry_id, heading
    timestamp)`` permits append-only re-attribution.
    """

    path: Path
    topic_date: str | None
    layout: Literal["legacy-topic", "month-topic"]
    malformed_reason: str | None = None


@dataclass
class InitResult:
    changed: bool
    planned: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)
    backed_up: list[str] = field(default_factory=list)
    archived: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class DoctorResult:
    ok: bool
    control_plane_ok: bool = False
    bootstrap_complete: bool = False
    missing: list[str] = field(default_factory=list)
    version_mismatches: list[dict[str, str]] = field(default_factory=list)
    bootstrap_missing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class GitHookStatus:
    is_git_repo: bool
    state: str
    message: str
    hook_path: str | None = None
    managed: bool = False
    current: bool = False
    repairable: bool = False


@dataclass
class CompactResult:
    sessions_scanned: list[str]
    headings: dict[str, list[str]]
    full_text: str
    date_range: tuple[str, str] | None


@dataclass(frozen=True)
class LinkIssue:
    file: str
    kind: str
    detail: str
    severity: Literal["error", "warning"] = "error"


@dataclass
class LinksCheckResult:
    ok: bool
    files_checked: int
    issues: list[LinkIssue] = field(default_factory=list)


@dataclass(frozen=True)
class LinkRetractResult:
    """One append-only edge correction: what was retracted, and what replaced it."""

    ok: bool
    written: bool
    path: Path | None
    entry_id: str
    timestamp: str | None
    rendered: str | None
    # The rendered `retracts:` items, one per ordinal after the comma fan-out.
    retracted: tuple[str, ...] = ()
    # The single re-authored item, comma form intact, or None for retract-only.
    reauthored: str | None = None
    # The authored key the replacement landed under (evolves / replaces /
    # related_entries), or None for retract-only.
    reauthored_key: str | None = None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectParticipant:
    slug: str
    initials: str
    display_name: str | None = None


@dataclass
class SessionLayoutMigrationResult:
    changed: bool
    planned: list[str] = field(default_factory=list)
    migrated: list[str] = field(default_factory=list)
    backed_up: list[Path] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _FlatSessionEntry:
    text: str
    entry_id: str | None
    user_initials: str | None


@dataclass(frozen=True)
class _SessionEntryRecord:
    text: str
    entry_id: str | None
    timestamp: str | None
    session_date: str
    branch: str | None
    source_path: str
    target_path: str
    user: str | None = None


@dataclass(frozen=True)
class _DiagramSidecarRecord:
    text: str
    entry_id: str | None
    adr_id: str | None
    timestamp: str | None
    diagram_date: str | None
    source_path: str
    target_path: str


@dataclass(frozen=True)
class _LinkSidecarRecord:
    text: str
    entry_id: str | None
    timestamp: str | None
    link_date: str | None
    source_path: str
    target_path: str


@dataclass(frozen=True)
class _TopicSidecarRecord:
    text: str
    entry_id: str | None
    timestamp: str | None
    topic_date: str | None
    source_path: str
    target_path: str


@dataclass
class SessionFuseResult:
    changed: bool
    merge_trigger_blocked: bool = False
    planned_entries: list[str] = field(default_factory=list)
    planned_sidecars: list[str] = field(default_factory=list)
    planned_link_sidecars: list[str] = field(default_factory=list)
    planned_topic_sidecars: list[str] = field(default_factory=list)
    removed_sources: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


@dataclass
class SessionMergeBranchResult:
    committed: bool
    merge_in_progress: bool = False
    # True when a refusal aborted the merge it had already started, leaving the
    # tree exactly as it was before the command ran. Mutually exclusive with
    # merge_in_progress: callers print "resolve manually" only for the latter.
    merge_aborted: bool = False
    merge_trigger_blocked: bool = False
    conflicts: list[str] = field(default_factory=list)
    planned_entries: list[str] = field(default_factory=list)
    planned_sidecars: list[str] = field(default_factory=list)
    planned_link_sidecars: list[str] = field(default_factory=list)
    planned_topic_sidecars: list[str] = field(default_factory=list)
    removed_sources: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    stamped_entries: list[str] = field(default_factory=list)
    source_worktree: str | None = None
    worktree_cleanup_status: str | None = None
    worktree_cleanup_detail: str | None = None
    worktree_cleanup_attempts: int = 0
    cadence: CommitCadence | None = None
    cadence_warnings: list[str] = field(default_factory=list)
    graphify_refresh_status: str | None = None
    post_merge_warnings: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    def integration_preview_contract(self) -> dict[str, Any]:
        """Stable core payload adapters must surface for a dry-run handoff."""
        return {
            "planned_entries": list(self.planned_entries),
            "planned_sidecars": list(self.planned_sidecars),
            "planned_link_sidecars": list(self.planned_link_sidecars),
            "planned_topic_sidecars": list(self.planned_topic_sidecars),
            "cadence": self.cadence.to_dict() if self.cadence is not None else None,
            "cadence_warnings": list(self.cadence_warnings),
            "issues": list(self.issues),
        }


@dataclass(frozen=True)
class _SessionFusePlan:
    source_label: str
    source_commit: str
    base_commit: str
    changed_paths: tuple[str, ...]
    import_entries: tuple[_SessionEntryRecord, ...]
    import_sidecars: tuple[_DiagramSidecarRecord, ...]
    import_link_sidecars: tuple[_LinkSidecarRecord, ...]
    import_topic_sidecars: tuple[_TopicSidecarRecord, ...]
    adr_writes: tuple[tuple[str, str], ...]
    planned_entries: tuple[str, ...]
    planned_sidecars: tuple[str, ...]
    planned_link_sidecars: tuple[str, ...]
    planned_topic_sidecars: tuple[str, ...]
    removed_sources: tuple[str, ...]


@dataclass
class SessionPreparePrBranchResult:
    ready: bool
    changed: bool = False
    merge_in_progress: bool = False
    merge_aborted: bool = False
    base_branch: str | None = None
    source_branch: str | None = None
    planned_entries: list[str] = field(default_factory=list)
    planned_sidecars: list[str] = field(default_factory=list)
    planned_link_sidecars: list[str] = field(default_factory=list)
    planned_topic_sidecars: list[str] = field(default_factory=list)
    removed_sources: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    stamped_entries: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    prep_commit: str | None = None
    branch_head: str | None = None
    issues: list[str] = field(default_factory=list)


@dataclass
class SessionOpenPrResult:
    opened: bool
    dry_run: bool = False
    merge_trigger_blocked: bool = False
    base_branch: str | None = None
    source_branch: str | None = None
    remote_name: str | None = None
    remote_url: str | None = None
    pushed: bool = False
    pr_created: bool = False
    pr_title: str | None = None
    pr_body: str | None = None
    pr_url: str | None = None
    planned_entries: list[str] = field(default_factory=list)
    planned_sidecars: list[str] = field(default_factory=list)
    planned_link_sidecars: list[str] = field(default_factory=list)
    planned_topic_sidecars: list[str] = field(default_factory=list)
    removed_sources: list[str] = field(default_factory=list)
    already_present: list[str] = field(default_factory=list)
    stamped_entries: list[str] = field(default_factory=list)
    prep_commit: str | None = field(default=None)
    branch_head: str | None = field(default=None)
    conflicts: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def iter_session_documents(sessions_dir: Path) -> Iterator[SessionDocument]:
    documents: list[SessionDocument] = []
    if not sessions_dir.is_dir():
        return iter(())

    for path in sessions_dir.iterdir():
        if path.is_file():
            match = SESSION_DATE_RE.match(path.name)
            if not match:
                continue
            date_str = match.group(1)
            if not _valid_session_date(date_str):
                continue
            documents.append(SessionDocument(path=path, session_date=date_str, user=None, layout="legacy-flat"))
            continue

        if not path.is_dir():
            continue
        day_match = SESSION_DAY_DIR_RE.match(path.name)
        if day_match:
            date_str = day_match.group(1)
            if not _valid_session_date(date_str):
                continue
            for child in path.iterdir():
                if not child.is_file() or child.suffix != ".md":
                    continue
                user = child.stem
                if user in _RESERVED_SESSION_STEMS or not SESSION_USER_SLUG_RE.match(user):
                    continue
                documents.append(SessionDocument(path=child, session_date=date_str, user=user, layout="per-user-day"))
            continue

        month_match = SESSION_MONTH_DIR_RE.match(path.name)
        if not month_match:
            continue
        month_str = month_match.group(1)
        for child in path.iterdir():
            if child.is_file():
                date_match = SESSION_DATE_RE.match(child.name)
                if not date_match:
                    continue
                date_str = date_match.group(1)
                if not _valid_session_date(date_str) or not date_str.startswith(month_str + "-"):
                    continue
                documents.append(SessionDocument(path=child, session_date=date_str, user=None, layout="month-flat"))
                continue
            if not child.is_dir():
                continue
            day_match = SESSION_DAY_DIR_RE.match(child.name)
            if not day_match:
                continue
            date_str = day_match.group(1)
            if not _valid_session_date(date_str) or not date_str.startswith(month_str + "-"):
                continue
            for user_file in child.iterdir():
                if not user_file.is_file() or user_file.suffix != ".md":
                    continue
                user = user_file.stem
                if user in _RESERVED_SESSION_STEMS or not SESSION_USER_SLUG_RE.match(user):
                    continue
                documents.append(SessionDocument(path=user_file, session_date=date_str, user=user, layout="month-user"))

    return iter(sorted(documents, key=lambda doc: (doc.session_date, doc.user or "", doc.path.as_posix())))


def _iter_dated_sidecar_documents(
    sessions_dir: Path,
    subdir: str,
    build: Callable[..., Any],
    *,
    date_field: str,
    legacy_layout: str,
    month_layout: str,
) -> Iterator[Any]:
    """Scan one dated sidecar family under ``sessions/<subdir>``.

    All three families (diagrams, links, topics) file the same way - a
    ``YYYY-MM/YYYY-MM-DD.md`` tree plus legacy flat ``YYYY-MM-DD.md`` - and
    report the same two malformations, so the scan is written once here rather
    than a third time by copy. The families differ only in their document type
    and the name of its date field, which is what the parameters carry.
    """
    documents: list[Any] = []
    root = sessions_dir / subdir
    if not root.is_dir():
        return iter(())

    def record(path: Path, date_str: str | None, layout: str, reason: str | None = None) -> None:
        documents.append(build(**{"path": path, date_field: date_str, "layout": layout, "malformed_reason": reason}))

    for path in root.iterdir():
        if path.is_file():
            date_match = SESSION_DATE_RE.match(path.name)
            if not date_match or not _valid_session_date(date_match.group(1)):
                record(path, None, legacy_layout, f"filename '{path.name}' is not a YYYY-MM-DD.md date")
                continue
            record(path, date_match.group(1), legacy_layout)
            continue

        if not path.is_dir():
            continue
        month_match = SESSION_MONTH_DIR_RE.match(path.name)
        if not month_match:
            continue
        month_str = month_match.group(1)
        for child in path.iterdir():
            if not child.is_file() or child.suffix != ".md":
                continue
            date_match = SESSION_DATE_RE.match(child.name)
            if not date_match or not _valid_session_date(date_match.group(1)):
                record(child, None, month_layout, f"filename '{child.name}' is not a YYYY-MM-DD.md date")
                continue
            date_str = date_match.group(1)
            if not date_str.startswith(month_str + "-"):
                record(child, date_str, month_layout, f"date '{date_str}' does not match month folder '{month_str}'")
                continue
            record(child, date_str, month_layout)

    return iter(sorted(documents, key=lambda doc: doc.path.as_posix()))


def iter_diagram_sidecar_documents(sessions_dir: Path) -> Iterator[DiagramSidecarDocument]:
    return _iter_dated_sidecar_documents(
        sessions_dir,
        "diagrams",
        DiagramSidecarDocument,
        date_field="diagram_date",
        legacy_layout="legacy-diagram",
        month_layout="month-diagram",
    )


def iter_topic_sidecar_documents(sessions_dir: Path) -> Iterator[TopicSidecarDocument]:
    """Topic sidecars under ``sessions/topics``; see TopicSidecarDocument."""
    return _iter_dated_sidecar_documents(
        sessions_dir,
        "topics",
        TopicSidecarDocument,
        date_field="topic_date",
        legacy_layout="legacy-topic",
        month_layout="month-topic",
    )


def iter_link_sidecar_documents(sessions_dir: Path) -> Iterator[LinkSidecarDocument]:
    """Lifecycle-edge link sidecars under ``sessions/links``, mirroring
    ``iter_diagram_sidecar_documents``. A link sidecar records
    ``replaces``/``evolves``/``related_entries`` edges authored *after* an
    entry (append-only enrichment - the entry itself is never reopened). Same
    dated layouts: ``links/YYYY-MM/YYYY-MM-DD.md`` and legacy
    ``links/YYYY-MM-DD.md``. Returns an empty iterator when the dir is absent."""
    return _iter_dated_sidecar_documents(
        sessions_dir,
        "links",
        LinkSidecarDocument,
        date_field="link_date",
        legacy_layout="legacy-link",
        month_layout="month-link",
    )


def _valid_session_date(date_str: str) -> bool:
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _validate_session_user(user: str) -> str:
    if not SESSION_USER_SLUG_RE.match(user):
        raise ValueError(
            "User slug must start with a lowercase letter or digit and contain "
            "only lowercase letters, digits, underscores, or hyphens (max 64 chars)."
        )
    if user in _RESERVED_SESSION_STEMS:
        raise ValueError(f"User slug is reserved: {user}")
    return user


def _local_config_path(target_root: Path) -> Path:
    return target_root / MEMORY_DIR_NAME / "local.yaml"


def read_local_user(target_root: Path) -> str | None:
    path = _local_config_path(target_root)
    if not path.exists():
        return None
    try:
        for line in read_text_file(path).splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if not stripped.startswith("user:"):
                continue
            user = stripped.split(":", 1)[1].strip()
            if user.startswith(("'", '"')) and user.endswith(("'", '"')) and len(user) >= 2:
                user = user[1:-1]
            return _validate_session_user(user)
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return None


def write_local_user(target_root: Path, user: str) -> None:
    user = _validate_session_user(user)
    memory_dir = target_root / MEMORY_DIR_NAME
    memory_dir.mkdir(parents=True, exist_ok=True)
    write_text_file(_local_config_path(target_root), f"user: {user}\n")
    _ensure_gitignore_entry(target_root, LOCAL_CONFIG_IGNORE_ENTRY)


def clear_local_user(target_root: Path) -> bool:
    path = _local_config_path(target_root)
    if not path.exists():
        return False
    path.unlink()
    return True


def resolve_active_user(cwd: Path | str = ".", explicit_user: str | None = None) -> str | None:
    if explicit_user:
        return _validate_session_user(explicit_user)

    env_user = os.environ.get("MEMORY_SEED_USER")
    if env_user:
        return _validate_session_user(env_user)

    runtime = resolve_runtime(cwd)
    if runtime.legacy:
        return None
    return read_local_user(runtime.workspace_root)


def session_path(sessions_dir: Path, date_str: str, user: str) -> Path:
    if not _valid_session_date(date_str):
        raise ValueError(f"Invalid session date: {date_str}")
    user = _validate_session_user(user)
    return sessions_dir / date_str[:7] / date_str / f"{user}.md"


def _session_flat_path(sessions_dir: Path, date_str: str) -> Path:
    if not _valid_session_date(date_str):
        raise ValueError(f"Invalid session date: {date_str}")
    return sessions_dir / date_str[:7] / f"{date_str}.md"


_ENTRY_ID_RE = re.compile(r"^entry_id:\s*(\S+)\s*$", re.MULTILINE)
# `edge_status` on a LINK sidecar (`sessions/links/…`) — not diagram sidecars,
# and not the drafted ADR sidecar, both of which live under `sessions/` too.
# Mirrors MetricStatus in quality.py on purpose:
# the distinction is the same one, and that module already states it —
# `unavailable` means the input does not exist yet, `not_applicable` claims we
# looked and found nothing. `measured` is implicit here (edges are listed), so
# only the two absence states need naming.
_LINK_SIDECAR_EDGE_STATUSES = frozenset({"not_applicable", "unavailable"})
_FILE_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---", re.DOTALL)
_LEGACY_ENTRY_ID_RE = r"ms-[0-9a-f]{8}"
_V2_ENTRY_ID_RE = r"mse_[0-9a-hjkmnp-tv-z]{16}"
_RELATED_ENTRY_REF_RE = re.compile(rf"(?:{_LEGACY_ENTRY_ID_RE}|{_V2_ENTRY_ID_RE})")
# Memory-Entry trailer stamping accepts both id generations plus the wider
# lowercase ids observed from other agents (e.g. 20-hex-char codex ids);
# anything else is never stamped, so a malformed id cannot poison the trailer
# channel that find_trailer_commits greps.
_TRAILER_ENTRY_ID_RE = re.compile(r"(?:ms-[0-9a-f]{8}|mse_[0-9a-z]{8,32})")
_RELATED_MEMORY_REF_RE = re.compile(r"msm_[0-9a-zA-Z]+")
_FENCED_YAML_RE = re.compile(r"^```ya?ml\s*\n(.*?)^```\s*$", re.MULTILINE | re.DOTALL)
# An entry heading with a parseable timestamp, followed immediately by its
# fenced yaml block. Used to attribute replaces refs to a source entry and
# timestamp for the forward-only guard; blocks whose heading doesn't match
# still get the plain dangling-ref scan via _FENCED_YAML_RE.
_ENTRY_TS_YAML_RE = re.compile(
    r"^##\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+-[^\n]*\n\s*```ya?ml\s*\n(.*?)^```\s*$",
    re.MULTILINE | re.DOTALL,
)
_COMMIT_TOKEN_RE = re.compile(r"-\s*['\"]?([0-9a-fA-F]+)['\"]?")
_FULL_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SUPPORTED_SCHEMA_VERSIONS = {"1", "2"}
_CROCKFORD_BASE32_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def _parse_frontmatter_scalars(block: str) -> dict[str, str]:
    """Parse the top-level ``key: value`` scalars of a frontmatter block.

    Stdlib-only (no YAML dependency): reads unindented ``key: value`` lines and
    strips matching surrounding quotes. List keys (e.g. related_entries) are
    ignored here; references inside them are scanned separately by regex.
    """
    scalars: dict[str, str] = {}
    for line in block.splitlines():
        if not line or line[0] in " \t#-":
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] in "'\"" and value[-1] == value[0]:
            value = value[1:-1]
        if key and value:
            scalars[key] = value
    return scalars


def _frontmatter_list_region(block: str, list_key: str) -> str:
    """Return the indented region following ``<list_key>:`` within a frontmatter
    block (the list items), or "" if the key is absent."""
    lines = block.splitlines()
    out: list[str] = []
    collecting = False
    for line in lines:
        if collecting:
            if line[:1] in (" ", "\t"):
                out.append(line)
                continue
            break
        if line.strip().rstrip().rstrip(":") == list_key and line.strip().endswith(":"):
            collecting = True
    return "\n".join(out)


# A ref as authored in a `replaces:`/`evolves:`/`related_entries:` list.
# `decision` is the dN ordinal when the ref targets one decision rather than a
# whole entry; None means entry-level, which is every ref written before
# 2026-07-22. `source_decision` is the authoring entry's own ordinal (the
# `dN -> ` arrow prefix, grammar v2 2026-07-24); None means unspecified, which
# for a single-decision author implicitly denotes d1 and for legacy
# multi-decision authors is simply unknown - readers never guess. `ok` False
# means the token is not a ref at all and must surface as an error rather than
# being silently reinterpreted.
@dataclass(frozen=True)
class ListRef:
    raw: str
    entry_id: str
    decision: str | None
    ok: bool
    reason: str = ""
    source_decision: str | None = None
    # Which KIND of evolution this edge records - see EVOLUTION_TYPES. None on
    # every ref written before 2026-08-09 and on every non-`evolves` kind, where
    # the distinction does not apply. `ok` stays True for an unrecognised word:
    # the token still parses as a ref, and naming the bad value is `links
    # check`'s job, not the parser's.
    evolution_type: str | None = None
    evolution_type_ok: bool = True


# When the decision-granularity mandate takes effect (JNL 2026-07-24): every
# replaces/evolves written from here on names the decision on both ends -
# `:dN` on any target that has addressable decisions (an explicit `:d1` for a
# single-decision target), and a `dN -> ` arrow prefix naming the authoring
# decision whenever the writing entry has two or more. `session append`
# enforces this hard; `links check` only advises (append-only means a
# published bare ref can never be repaired, so an error would be permanently
# red). The 09:00 minute puts the policy's own landing session - whose entries
# were legally authored bare that morning - on the quiet side of the line.
DECISION_GRANULARITY_MANDATE_SINCE = "2026-07-24 09:00"

# Ceiling on topics attributed to one entry from a sidecar. Set to the corpus
# MAXIMUM authored count (4), not the typical 1-3, so an inferred topic is
# never held to a stricter standard than the author holds themselves: the
# measured data shows entries reach 4 topics - more on multi-decision entries
# (avg 2.76 vs 2.10 for single-decision) - and an inferred fourth topic on a
# genuinely four-facet entry should not be rejected. The cap still exists for
# the reason it always did: a label applied to everything distinguishes
# nothing, and an inferring agent has no native sense of restraint.
MAX_INFERRED_TOPICS = 4

# Ceiling on topics attributed to ONE DECISION. The corpus measures ~2 topics
# per well-tagged unit (one area/subsystem + one activity/kind-of-work), so 3
# leaves room for a genuine cross-cutting add-on without licensing a list that
# labels everything. The rolled-up entry union is deliberately NOT capped: a
# six-decision entry legitimately spans more ground than a one-decision entry,
# which is what MAX_INFERRED_TOPICS - a per-ENTRY ceiling - could never express.
#
# The axis SHAPE rule in check_session_links sharpens this count; it does not
# retire it. The two bound different things: the shape rule caps the AREA side
# at one and requires an axis to be represented, but says nothing about how many
# activities a decision may carry, so without this ceiling `bugfix, refactor,
# documentation, testing` on one decision would pass. Count and shape are
# complementary, and the count is the half that still works on a vocabulary
# which has not declared its axes.
MAX_TOPICS_PER_DECISION = 3
# Shape of a controlled-vocabulary slug. Used to check that a `proposed_topic`
# REQUEST is at least well-formed - it never resolves and never enters the
# vocabulary, so shape is the only thing that can be validated about it.
TOPIC_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# A topic sidecar slug may name the decision it describes: `graph:d1`. A BARE
# slug stays legal forever rather than being a migration stage - 33 corpus
# entries record no decision at all, and a note is still about something.
_TOPIC_ORDINAL_RE = re.compile(r"^d\d+$")


def _parse_topic_slug(token: str) -> tuple[str, str | None, bool]:
    """Split a topic sidecar token into ``(slug, decision ordinal, well_formed)``.

    ``graph:d1`` attributes the topic to that entry's decision 1; a bare
    ``graph`` attributes it to the entry. A colon followed by anything that is
    not a ``dN`` ordinal is malformed rather than a slug containing a colon -
    no canonical slug contains one, so the author meant an ordinal and mistyped.
    """
    slug, sep, ordinal = token.partition(":")
    if not sep:
        return token, None, True
    ordinal = ordinal.strip()
    if not _TOPIC_ORDINAL_RE.match(ordinal):
        return slug, None, False
    return slug, ordinal, True


_BARE_ENTRY_ID_RE = re.compile(r"^(?:ms-[0-9a-f]{8}|mse_[0-9a-z]{8,32})$")
# Canonical decision ref: `<entry_id>:<dN>` with comma-separated ordinals
# allowed (`mse_x:d1,d4` / `mse_x: d1, d4`) - one authored item, one decision
# edge per ordinal. Colon rather than '#' because a '#' preceded by a space
# opens a YAML comment, so the two spellings would behave differently for a
# one-character authoring slip.
_DECISION_REF_RE = re.compile(
    r"^(ms-[0-9a-f]{8}|mse_[0-9a-z]{8,32}):\s*(d\d+(?:\s*,\s*d\d+)*)$"
)
# Accepted alias: the section chunk_id a reader can copy out of Memory Trace.
# Normalised to the pair; never emitted by writers.
_DECISION_SLUG_RE = re.compile(r"^(ms-[0-9a-f]{8}|mse_[0-9a-z]{8,32})#decisions/(d\d+)-\S*$")
# Arrow source prefix (grammar v2): `d2 -> <ref>` names WHICH of the authoring
# entry's decisions the edge belongs to. Spaces around the arrow optional.
_SOURCE_DECISION_PREFIX_RE = re.compile(r"^(d\d+)\s*->\s*(.+)$")

# The two evolution types (grammar v3, JNL 2026-08-09). `refines` is the next
# form of the same decision and is capped at ONE successor per target, which is
# what makes a lineage walkable as a line; `builds-on` is later work resting on
# a decision that stays valid, and is unlimited. Absent means NOT YET CLASSIFIED
# - never "neither" - because the 534 edges published before this grammar
# existed cannot be restamped.
EVOLUTION_TYPES = ("refines", "builds-on")
# Rides on the item as a trailing `(refines)`, beside the arrow prefix that
# already carries the source ordinal, following the 2026-07-24 precedent that
# withdrew a block-level `source_decision:` field for the same reason: a
# parallel map is a second spelling of the same fact and unreadable in a diff.
# Prose evidence does NOT ride here - a sentence on this line would be
# unreadable, so it goes in the `edge_evidence:` list instead. Tokens inline,
# prose parallel.
_EVOLUTION_TYPE_SUFFIX_RE = re.compile(r"^(.*?)\s*\(\s*([a-z-]+)\s*\)$")


def _parse_list_ref_multi(token: str) -> list[ListRef]:
    """Grammar v2 parse of one authored item into one ListRef per ordinal.

    Forms: ``<id>`` (entry-level), ``<id>:dN``, ``<id>:d1,d4`` (one ref per
    ordinal), each optionally prefixed ``dM -> `` naming the authoring
    decision. A malformed token yields a single ok=False record - never
    scraped for an id. Scraping is the 2026-07-21 defect: a `#decisions/`-
    suffixed ref matched only its entry-id prefix, so the file *looked*
    decision-level while behaving entry-level and `links check` reported
    nothing at all.
    """
    raw = token.strip().strip("'\"")
    source_decision: str | None = None
    arrow = _SOURCE_DECISION_PREFIX_RE.match(raw)
    body = raw
    if arrow:
        source_decision = arrow.group(1)
        body = arrow.group(2).strip().strip("'\"")
    # Peeled off BEFORE the ref forms are tried, so every spelling below picks up
    # the type for free rather than each growing its own optional group.
    evolution_type: str | None = None
    evolution_type_ok = True
    suffix = _EVOLUTION_TYPE_SUFFIX_RE.match(body)
    if suffix:
        body = suffix.group(1).strip().strip("'\"")
        evolution_type = suffix.group(2)
        evolution_type_ok = evolution_type in EVOLUTION_TYPES
    extra = {
        "source_decision": source_decision,
        "evolution_type": evolution_type,
        "evolution_type_ok": evolution_type_ok,
    }
    if _BARE_ENTRY_ID_RE.match(body):
        return [ListRef(raw, body, None, True, **extra)]
    match = _DECISION_REF_RE.match(body)
    if match:
        ordinals = [part.strip() for part in match.group(2).split(",") if part.strip()]
        return [
            ListRef(raw, match.group(1), ordinal, True, **extra)
            for ordinal in ordinals
        ]
    match = _DECISION_SLUG_RE.match(body)
    if match:
        return [ListRef(raw, match.group(1), match.group(2), True, **extra)]
    if "#decision" in body:
        # The singular `### Decision` shape yields `#decision` with no ordinal,
        # so the slug cannot address it - see the draft spec's "Why not the
        # section slug". Point at the form that can.
        return [ListRef(raw, "", None, False, "section anchor carries no ordinal; use <entry_id>:d1")]
    return [ListRef(raw, "", None, False, "not an entry id or <entry_id>:dN decision ref")]


# A `retracts:` item names a previously-declared lifecycle edge to REMOVE from
# the effective set - the append-only way to downgrade or delete a published
# edge without reopening (and mutating) the block that declared it. A downgrade
# is a retract of the old kind plus a fresh edge of the new kind, both authored
# additively in the correction block. Form: `<kind> <ref> [(<YYYY-MM-DD>)]`.
# The kind + ref identify the edge using the SAME grammar the edge was authored
# with, so `evolves d2 -> mse_x:d1` retracts exactly that decision edge and
# `evolves mse_x` retracts the entry-level one; the optional trailing date pins
# which day's declaration (validation + provenance), matching the user's
# "use the date and the id" handle. The block's own entry_id is the edge source.
_RETRACT_KINDS = {
    "replaces": "replaces",
    "supersedes": "replaces",
    "evolves": "evolves",
    "related_entries": "related",
    "related": "related",
}
_RETRACT_RE = re.compile(
    r"^(replaces|supersedes|evolves|related_entries|related)\s+(.+?)(?:\s*\((\d{4}-\d{2}-\d{2})\))?\s*$"
)
# The authored spellings a caller may name, published so the CLI and the MCP twin
# advertise exactly what this grammar accepts instead of restating it in two more
# places that can drift.
RETRACTABLE_KINDS = tuple(sorted(_RETRACT_KINDS))


@dataclass(frozen=True)
class RetractRef:
    raw: str
    kind: str  # canonical: replaces / evolves / related ("" when unparseable)
    ref: "ListRef | None"  # the retracted edge's target ref
    date: str | None  # original declaration date, if named
    ok: bool
    reason: str = ""


def _parse_retract(token: str) -> RetractRef:
    raw = token.strip().strip("'\"")
    match = _RETRACT_RE.match(raw)
    if not match:
        return RetractRef(raw, "", None, None, False, "not '<kind> <ref> [(YYYY-MM-DD)]'")
    kind = _RETRACT_KINDS[match.group(1)]
    refs = _parse_list_ref_multi(match.group(2))
    if len(refs) != 1 or not refs[0].ok:
        reason = refs[0].reason if refs and not refs[0].ok else "a retract names exactly one edge"
        return RetractRef(raw, kind, None, match.group(3), False, reason)
    return RetractRef(raw, kind, refs[0], match.group(3), True)


def _retract_identity(kind: str, ref: "ListRef") -> tuple[str, str, str, str]:
    """Canonical key shared by the reader (subtract) and validator (existence):
    (kind, source_ordinal, target_entry_id, target_ordinal), '' for absent."""
    return (kind, ref.source_decision or "", ref.entry_id, ref.decision or "")


_EDGE_CONF_REF_RE = re.compile(r'-\s*ref:\s*"?([^"\n]+?)"?\s*$')
_EDGE_CONF_VAL_RE = re.compile(r"confidence:\s*([0-9]*\.?[0-9]+)\s*$")


def _parse_edge_confidence(block: str) -> dict[tuple[str, str, str], float]:
    """Parse the structured `edge_confidence:` list into a per-edge confidence
    map, keyed by the KIND-AGNOSTIC identity (source_ordinal, target_id,
    target_ordinal). The stored `ref` is the exact edge token, so it parses with
    the ordinary ref grammar; the kind is intentionally not part of the key
    because the same (source, target, ordinals) triple resolves to one edge
    within a block, and consumers (the graph) join on it without needing the
    kind. A malformed ref is skipped - the field is advisory metadata, never a
    gate."""
    region = _frontmatter_list_region(block, "edge_confidence")
    out: dict[tuple[str, str, str], float] = {}
    current: str | None = None
    for line in region.splitlines():
        stripped = line.strip()
        ref_match = _EDGE_CONF_REF_RE.match(stripped)
        if ref_match:
            current = ref_match.group(1).strip()
            continue
        val_match = _EDGE_CONF_VAL_RE.match(stripped)
        if val_match and current is not None:
            parsed = _parse_list_ref_multi(current)
            if parsed and parsed[0].ok:
                ref = parsed[0]
                out[(ref.source_decision or "", ref.entry_id, ref.decision or "")] = float(val_match.group(1))
            current = None
    return out


def _parse_verified_refs(block: str) -> list[tuple[str, str, str]]:
    """Edges a human `verified:` record names, keyed like `edge_confidence`.

    Verification is an appended block (`memory-seed link verify`) that raises a
    machine-classified edge to full weight; it never creates an edge itself."""
    keys: list[tuple[str, str, str]] = []
    for line in _frontmatter_list_region(block, "verified").splitlines():
        ref_match = _EDGE_CONF_REF_RE.match(line.strip())
        if not ref_match:
            continue
        parsed = _parse_list_ref_multi(ref_match.group(1).strip())
        if parsed and parsed[0].ok:
            ref = parsed[0]
            keys.append((ref.source_decision or "", ref.entry_id, ref.decision or ""))
    return keys


def _frontmatter_list_refs(block: str, list_key: str) -> list[ListRef]:
    """Parse a frontmatter list into refs, one per authored item.

    Line-oriented on purpose. The previous approach ran a regex over the whole
    region, which produced two silent corruptions at once: a suffixed ref was
    truncated to its prefix, and an INDENTED comment inside the list had its
    ids extracted as real edges - inventing an edge nobody wrote. Comments are
    stripped here with YAML's own rule (a '#' that begins a line, or one
    preceded by whitespace), so a commented candidate can never become an edge
    regardless of how it is indented.
    """
    refs: list[ListRef] = []
    for line in _frontmatter_list_region(block, list_key).splitlines():
        text = line
        stripped = text.strip()
        if not stripped or stripped.startswith("#"):
            continue
        comment = re.search(r"(?:^|\s)#", text)
        if comment:
            text = text[: comment.start()]
        stripped = text.strip()
        if not stripped.startswith("-"):
            continue
        token = stripped[1:].strip()
        if token:
            refs.extend(_parse_list_ref_multi(token))
    return refs


def _entry_level_ref_ids(
    block: str,
    list_key: str,
    rel: str,
    issues: list,
    *,
    surface: bool,
    decision_sink: list | None = None,
) -> list[str]:
    """Entry-level target ids from a `related_entries`/`replaces`/`evolves`
    list, parsed per authored item.

    Replaces ``_TRAILER_ENTRY_ID_RE.findall(_frontmatter_list_region(...))``,
    which scraped ids out of the region text and so committed two silent
    corruptions: an id inside an indented comment became a real edge, and a
    `<entry_id>:dN` ref was truncated to its entry-id prefix and recorded as an
    entry-level edge. Parsing per item stops both — comments are dropped by
    YAML's own rule, and a decision-level ref is recognised rather than truncated.

    The returned set of entry-level ids is otherwise identical to the old scrape
    — a bare id that is unknown still surfaces as dangling downstream — so this is
    behaviour-preserving apart from removing the two corruptions.

    Decision-level refs: when ``decision_sink`` is given (the lifecycle keys of a
    SESSION ENTRY's own yaml — write-time grammar per JNL's 2026-07-24 direction),
    a decision-carrying item — a `:dN` target, an arrow `dM ->` source prefix,
    or both — is collected as ``(raw, target_entry_id, ordinal, source_decision)``
    (either of the last two may be None, never both) for deferred validation
    against the full corpus's decision ordinals. When it is None
    (``related_entries`` anywhere, and per-user file frontmatter), a decision
    ref is surfaced as misplaced exactly as before. Any other non-id token is
    skipped, as the old scrape skipped a substring it could not match.
    ``surface`` is False on a second pass over the same block so an item is
    reported once.
    """
    ids: list[str] = []
    for parsed in _frontmatter_list_refs(block, list_key):
        if not parsed.ok:
            # The old scrape silently dropped anything it could not match; keep
            # that, so a non-standard but registered id (or any stray token) is
            # not newly flagged. The two corruptions are already closed above.
            continue
        if parsed.decision is not None or parsed.source_decision is not None:
            if decision_sink is not None:
                # Collected regardless of `surface` (the heading-anchored pass
                # that knows the source entry runs surface=False); `surface`
                # gates issues, not collection.
                decision_sink.append(
                    (parsed.raw, parsed.entry_id, parsed.decision, parsed.source_decision)
                )
                # An arrow-prefixed BARE ref (`d2 -> mse_x`) is still an
                # entry-level edge on its target side - the arrow only names
                # the authoring decision - so it keeps feeding the entry-level
                # lists (lifecycle ranking, exclude_replaced) unchanged.
                if parsed.decision is None:
                    ids.append(parsed.entry_id)
            elif surface:
                issues.append(
                    LinkIssue(
                        rel,
                        "misplaced-decision-ref",
                        f"{list_key} -> {parsed.raw}: decision-level refs are valid on "
                        "replaces/evolves/related_entries (entry yaml or link sidecar), not here",
                    )
                )
            continue
        ids.append(parsed.entry_id)
    return ids


def _parse_continuity_items(region: str) -> list[dict[str, str]]:
    """Parse the indented ``continuity:`` list region into item mappings.

    Stdlib-only, shared by the validator here and the chunk extractor in
    ``semantic_cache`` so both read the identical shape. Each ``- `` starts a
    new item; ``key: value`` lines fill the current item. Malformed lines are
    kept out of items rather than guessed at - the validator reports the
    resulting missing keys."""
    items: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in region.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("- "):
            if current is not None:
                items.append(current)
            current = {}
            stripped = stripped[2:].strip()
            if not stripped:
                continue
        if current is None:
            continue
        if ":" in stripped:
            key, value = stripped.split(":", 1)
            current[key.strip()] = value.strip().strip("'\"")
    if current is not None:
        items.append(current)
    return items


_CONTINUITY_KINDS = {"rename", "migration", "removal"}
_AUTHORED_INVERSE_RE = re.compile(r"^(replaced_by|evolved_by)\s*:", re.MULTILINE)


def _fenced_yaml_blocks(text: str) -> Iterator[str]:
    for match in _FENCED_YAML_RE.finditer(text):
        yield match.group(1)


def _commit_exists(root: Path, sha: str) -> bool | None:
    """Whether ``sha`` names a commit in the repository at ``root``.

    Returns ``None`` when git itself is unavailable or unresponsive - callers
    skip the existence check in that case rather than failing (matching the
    no-``.git``-directory behavior).
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{sha}^{{commit}}"],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.returncode == 0


def find_trailer_commits(root: Path, entry_id: str) -> list[str] | None:
    """Commits (``<sha> <subject>`` lines) whose message carries a
    ``Memory-Entry: <entry_id>`` trailer, across all refs.

    The trailer is the write-path half of commit<->entry linking: the
    ``commits:`` field on an entry can only be backfilled while that entry is
    still the newest one, so the trailer provides coverage for commits made
    after the window closed. Returns ``None`` (not an error) when ``root`` is
    not a git repository or git is unavailable - the package works outside git.
    """
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", "--all", f"--grep=Memory-Entry: {entry_id}", "--format=%H %s"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return None
    if proc.returncode != 0:
        return None
    return [line for line in proc.stdout.splitlines() if line.strip()]


def commit_reference_ids(root: Path, entry_id: str, commits_field: Sequence[str] = ()) -> set[str]:
    """Full commit SHAs that link commits to this entry, from both sources:
    the entry's own ``commits:`` field and any commit carrying a
    ``Memory-Entry: <entry_id>`` trailer. Union, deduped by SHA - a commit that
    is both listed and trailered counts once. Outside a git repo the trailer
    scan is skipped, so this returns the field-only set (never fails).

    This is a caller-side signal deliberately kept out of ``build_related_entry_graph``:
    the graph reader stays pure (no subprocess) so frequent readers like
    ``memory_search`` never shell out to git. See docs/3_Spec/graph-edge-contract.md.
    """
    ids: set[str] = {sha for sha in commits_field if _FULL_COMMIT_SHA_RE.match(sha)}
    trailer = find_trailer_commits(root, entry_id)
    if trailer:
        for line in trailer:
            sha = line.split(maxsplit=1)[0].strip()
            if sha:
                ids.add(sha)
    return ids


def _git_subprocess_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an environment whose PATH cannot resolve a broken venv interpreter.

    Git for Windows resolves a hook shebang's ``python.exe`` through PATH, so a
    ``Scripts`` directory whose venv lost ``pyvenv.cfg`` (a half-removed worktree
    still hosting the calling process) makes every hook - and so every commit -
    fail with "No pyvenv.cfg file" (2026-09-24). Such entries can never run
    Python, so dropping them only removes a guaranteed failure.
    """
    env = dict(os.environ if base is None else base)
    if os.name != "nt":
        return env
    kept: list[str] = []
    for entry in env.get("PATH", "").split(os.pathsep):
        folder = Path(entry) if entry else None
        if (
            folder is not None
            and folder.name.lower() == "scripts"
            and (folder / "python.exe").is_file()
            and not (folder.parent / "pyvenv.cfg").is_file()
            and not (folder.parent / "python.exe").is_file()
        ):
            continue
        kept.append(entry)
    env["PATH"] = os.pathsep.join(kept)
    return env


def _git_text(root: Path, args: Sequence[str]) -> tuple[int, str]:
    """Run git in ``root``; on failure the output carries stderr so errors are never silent."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            env=_git_subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return proc.returncode, "\n".join(
            part for part in (proc.stdout.strip(), (proc.stderr or "").strip()) if part
        )
    return proc.returncode, proc.stdout.strip()


_COMMIT_CADENCE_MODERATE = {
    "entries": 3,
    "decisions": 5,
    "files": 8,
    "churn": 300,
}
_COMMIT_CADENCE_HIGH = {
    "entries": 6,
    "decisions": 10,
    "files": 16,
    "churn": 750,
}
_TASK_PACKET_ACTIVATION_SCHEMA = "memory-seed/task-packet-activation"
_TASK_PACKET_ACTIVATION_VERSION = 1
_TASK_PACKET_ACTIVATION_RECEIPT_SCHEMA = "memory-seed/task-packet-activation-receipt"
_TASK_PACKET_ACTIVATION_RECEIPT_VERSION = 1
_FULL_SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
_CADENCE_ENTRY_ADD_RE = re.compile(r"^\+##\s+\d{4}-\d{2}-\d{2} \d{2}:\d{2}\s+-\s*.+$")
_CADENCE_NUMBERED_DECISION_ADD_RE = re.compile(r"^\+####\s+D[1-9][0-9]*\s*[-–]\s*.+$")
_CADENCE_SINGULAR_DECISION_ADD_RE = re.compile(r"^\+###\s+Decision\s*$", re.IGNORECASE)


def _task_packet_activation_paths(root: Path, branch: str) -> tuple[Path, Path] | None:
    """Worktree-local packet artifact and append-only receipt paths.

    The Git directory is deliberately worktree-local, not the user's global
    config and not the repository's common configuration.  The deterministic
    branch digest keeps another branch from selecting this branch's packet.
    """
    code, git_dir_raw = _git_text(root, ("rev-parse", "--git-dir"))
    if code != 0 or not git_dir_raw:
        return None
    git_dir = Path(git_dir_raw)
    if not git_dir.is_absolute():
        git_dir = root / git_dir
    token = hashlib.sha256(branch.encode("utf-8")).hexdigest()
    directory = git_dir.resolve() / "memory-seed" / "task-packets"
    return directory / f"{token}.json", directory / f"{token}.jsonl"


def _packet_fingerprint_is_valid(packet: Mapping[str, Any]) -> bool:
    fingerprint = packet.get("fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint.startswith("sha256:"):
        return False
    identity = dict(packet)
    identity.pop("fingerprint", None)
    try:
        rendered = json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except (TypeError, ValueError):
        return False
    expected = "sha256:" + hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    return secrets.compare_digest(fingerprint, expected)


def _activation_receipt_matches(packet: Mapping[str, Any], receipt: object) -> bool:
    """Check the deterministic activation receipt before trusting packet state.

    This is intentionally not a security signature: a malicious repository
    writer can alter local Git metadata. It ensures ordinary callers cannot
    turn arbitrary config or skeletal JSON into provenance trailers/cadence
    authority without the complete compiler-shaped packet activation record.
    """
    if not isinstance(receipt, Mapping):
        return False
    dispatch = packet.get("dispatch")
    binding = packet.get("runtime_binding")
    evidence_pack = packet.get("evidence_pack")
    execution = dispatch.get("execution") if isinstance(dispatch, Mapping) else None
    if not isinstance(binding, Mapping) or not isinstance(evidence_pack, Mapping) or not isinstance(execution, Mapping):
        return False
    expected = {
        "schema": _TASK_PACKET_ACTIVATION_RECEIPT_SCHEMA,
        "version": _TASK_PACKET_ACTIVATION_RECEIPT_VERSION,
        "compiler": "memory_seed.task_packet.compile_task_packet",
        "activation": "memory_seed.task_packet.activate_task_packet",
        "packet_fingerprint": packet.get("fingerprint"),
        "dispatch_fingerprint": packet.get("dispatch_fingerprint"),
        "evidence_pack_fingerprint": evidence_pack.get("fingerprint"),
        "runtime_binding": dict(binding),
        "objective": dispatch.get("objective"),
        "implements": list(execution.get("implements", ())) if isinstance(execution.get("implements"), list) else None,
    }
    return dict(receipt) == expected


def _activated_packet_base_sha(root: Path) -> str | None:
    """Verified packet base for this exact worktree/branch, if activated."""
    code, branch = _git_text(root, ("branch", "--show-current"))
    if code != 0 or not branch:
        return None
    paths = _task_packet_activation_paths(root, branch)
    if paths is None:
        return None
    artifact, _ = paths
    try:
        payload = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("schema") != _TASK_PACKET_ACTIVATION_SCHEMA:
        return None
    if payload.get("version") != _TASK_PACKET_ACTIVATION_VERSION:
        return None
    packet = payload.get("packet")
    if (
        not isinstance(packet, dict)
        or packet.get("packet_schema") != "memory-seed/task-packet"
        or packet.get("packet_version") not in (1, 2)
        or not _packet_fingerprint_is_valid(packet)
    ):
        return None
    if not _activation_receipt_matches(packet, payload.get("receipt")):
        return None
    dispatch = packet.get("dispatch")
    execution = dispatch.get("execution") if isinstance(dispatch, dict) else None
    if not isinstance(execution, dict) or execution.get("write_intent") != "writing":
        return None
    binding = packet.get("runtime_binding")
    if not isinstance(binding, dict):
        return None
    base_sha = binding.get("base_sha")
    worktree = binding.get("worktree")
    if not isinstance(base_sha, str) or _FULL_SHA_RE.fullmatch(base_sha.lower()) is None:
        return None
    if binding.get("working_branch") != branch or not isinstance(worktree, str):
        return None
    try:
        same_worktree = os.path.normcase(os.path.realpath(worktree)) == os.path.normcase(os.path.realpath(root))
    except OSError:
        return None
    if not same_worktree:
        return None
    # The measured SHA, not the mutable branch name, is the packet's cadence
    # baseline.  Reject a stale or fabricated artifact rather than quietly
    # falling back to main/master and measuring the wrong stack.
    if _git_text(root, ("merge-base", "--is-ancestor", base_sha, "HEAD"))[0] != 0:
        return None
    return base_sha.lower()


def _cadence_base_ref(root: Path) -> str | None:
    """Return the local integration ref without consulting remotes or history."""
    for candidate in ("main", "master"):
        code, _ = _git_text(root, ("show-ref", "--verify", "--quiet", f"refs/heads/{candidate}"))
        if code == 0:
            return candidate
    return None


def _is_cadence_product_path(relative_path: str) -> bool:
    """Whether a changed path represents product work rather than control state."""
    normalized = relative_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.casefold()
    control_prefixes = (
        ".memory-seed/",
        ".agents/",
        ".superpowers/",
        ".codex/",
        ".claude/",
        ".gemini/",
        ".cursor/",
    )
    control_files = {"agents.md", "claude.md", "gemini.md"}
    return not normalized.startswith(control_prefixes) and normalized not in control_files


def commit_cadence(
    cwd: str | Path = ".",
    *,
    base_ref: str | None = None,
    target_ref: str = "HEAD",
) -> CommitCadence:
    """Measure branch-local checkpoint pressure without searching commit history.

    The comparison is a direct Git tree diff.  For normal work it includes the
    working tree relative to ``main``/``master``; an integration preview passes
    its source branch explicitly.  A high signal in any one dimension or two
    moderate signals recommends a checkpoint.
    """
    root = Path(cwd).resolve()
    code, top = _git_text(root, ("rev-parse", "--show-toplevel"))
    if code != 0 or not top:
        return CommitCadence(
            available=False,
            base_ref=base_ref,
            target_ref=target_ref,
            recommendation="Cadence measurements require a Git worktree.",
        )
    root = Path(top)
    # A verified active Task Packet is the authority for a packet-bound
    # worktree.  Falling back to main/master retains useful diagnostics for
    # ordinary repositories with no activated packet.
    base = base_ref or _activated_packet_base_sha(root) or _cadence_base_ref(root)
    if base is None:
        return CommitCadence(
            available=False,
            base_ref=None,
            target_ref=target_ref,
            recommendation="Cadence measurements need a local main or master branch.",
        )
    if _git_text(root, ("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"))[0] != 0:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence base does not resolve to a commit.",
        )
    if _git_text(root, ("rev-parse", "--verify", "--quiet", f"{target_ref}^{{commit}}"))[0] != 0:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence target does not resolve to a commit.",
        )

    code, comparison_base = _git_text(root, ("merge-base", base, target_ref))
    if code != 0 or not comparison_base:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence merge base could not be measured.",
        )

    # A one-tree diff deliberately includes both committed branch work and the
    # current index/worktree.  An integration preview supplies an explicit
    # source branch, which keeps the measurement read-only and branch-exact.
    range_args = (comparison_base,) if target_ref == "HEAD" else (comparison_base, target_ref)
    diff_args = ("diff", "--no-ext-diff", "--unified=0", *range_args)
    code, patch = _git_text(root, diff_args)
    if code != 0:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence diff could not be measured.",
        )
    code, changed = _git_text(root, ("diff", "--no-ext-diff", "--name-only", *range_args))
    if code != 0:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence file count could not be measured.",
        )
    code, numstat = _git_text(root, ("diff", "--no-ext-diff", "--numstat", *range_args))
    if code != 0:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence churn could not be measured.",
        )

    code, untracked = _git_text(root, ("ls-files", "--others", "--exclude-standard"))
    if code != 0:
        return CommitCadence(
            available=False,
            base_ref=base,
            target_ref=target_ref,
            recommendation="Cadence untracked-file count could not be measured.",
        )

    # ``git diff <base>`` cannot see untracked files.  They are real unchecked
    # work, so count their file/churn/text metrics directly rather than asking a
    # caller to stage them merely to obtain a warning.
    patch_lines = patch.splitlines()
    changed_paths = {
        line for line in changed.splitlines()
        if line.strip() and _is_cadence_product_path(line)
    }
    for relative in (line for line in untracked.splitlines() if line.strip()):
        candidate = root / relative
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        # Authored session entries and decisions are memory evidence even
        # though the session file itself is not product-file/churn pressure.
        patch_lines.extend("+" + line for line in text.splitlines())
        if _is_cadence_product_path(relative):
            changed_paths.add(relative)

    entries = sum(1 for line in patch_lines if _CADENCE_ENTRY_ADD_RE.match(line))
    decisions = sum(
        1
        for line in patch_lines
        if _CADENCE_NUMBERED_DECISION_ADD_RE.match(line)
        or _CADENCE_SINGULAR_DECISION_ADD_RE.match(line)
    )
    files = len(changed_paths)
    churn = 0
    for line in numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 3 or not _is_cadence_product_path(parts[2]):
            continue
        if parts[0].isdigit():
            churn += int(parts[0])
        if parts[1].isdigit():
            churn += int(parts[1])
    for relative in untracked.splitlines():
        candidate = root / relative
        if not candidate.is_file() or not _is_cadence_product_path(relative):
            continue
        try:
            churn += len(candidate.read_text(encoding="utf-8").splitlines())
        except (OSError, UnicodeDecodeError):
            # A binary/unreadable untracked file still contributes its file
            # signal; churn remains a conservative text-only measurement.
            continue

    metrics = {"entries": entries, "decisions": decisions, "files": files, "churn": churn}
    moderate = tuple(
        f"{name}={metrics[name]} (moderate threshold {_COMMIT_CADENCE_MODERATE[name]})"
        for name in _COMMIT_CADENCE_MODERATE
        if metrics[name] >= _COMMIT_CADENCE_MODERATE[name]
    )
    high = tuple(
        f"{name}={metrics[name]} (high threshold {_COMMIT_CADENCE_HIGH[name]})"
        for name in _COMMIT_CADENCE_HIGH
        if metrics[name] >= _COMMIT_CADENCE_HIGH[name]
    )
    if high or len(moderate) >= 2:
        detail = "; ".join(high or moderate)
        warnings = (f"Checkpoint cadence warning: {detail}. Commit or split this work before it grows further.",)
        recommendation = "Create a tested checkpoint before continuing broad work."
    elif moderate:
        warnings = (f"Checkpoint cadence watch: {moderate[0]}.",)
        recommendation = "Plan a checkpoint soon; another moderate dimension triggers a warning."
    else:
        warnings = ()
        recommendation = "Cadence is within the ordinary checkpoint range."
    return CommitCadence(
        available=True,
        base_ref=base,
        target_ref=target_ref,
        entries=entries,
        decisions=decisions,
        files=files,
        churn=churn,
        moderate_signals=moderate,
        high_signals=high,
        warnings=warnings,
        recommendation=recommendation,
    )


def branch_status(cwd: str | Path = ".") -> BranchStatus:
    """Read-only Git branch posture check for feature-branch guardrails."""
    root = Path(cwd).resolve()
    code, top = _git_text(root, ("rev-parse", "--show-toplevel"))
    if code != 0 or not top:
        return BranchStatus(
            is_git_repo=False,
            branch=None,
            is_integration_branch=False,
            dirty=False,
            upstream=None,
            ahead=None,
            behind=None,
            worktree_count=0,
            recent_merge_commit=None,
            warnings=("Not a Git repository.",),
            recommendation="Not a Git repository; branch-history guidance is unavailable.",
        )

    repo = Path(top)
    _, branch = _git_text(repo, ("branch", "--show-current"))
    branch = branch or None
    is_integration = branch in {"main", "master"}

    _, status_out = _git_text(repo, ("status", "--short"))
    dirty = bool(status_out.strip())

    upstream = None
    ahead = behind = None
    code, upstream_out = _git_text(repo, ("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"))
    if code == 0 and upstream_out:
        upstream = upstream_out
        code, counts = _git_text(repo, ("rev-list", "--left-right", "--count", "HEAD...@{u}"))
        if code == 0:
            parts = counts.split()
            if len(parts) == 2 and all(part.isdigit() for part in parts):
                ahead, behind = int(parts[0]), int(parts[1])

    code, worktrees = _git_text(repo, ("worktree", "list", "--porcelain"))
    worktree_count = 0
    if code == 0 and worktrees:
        worktree_count = sum(1 for line in worktrees.splitlines() if line.startswith("worktree "))

    code, merge_commit = _git_text(repo, ("log", "--merges", "-n", "1", "--format=%H"))
    if code != 0 or not merge_commit:
        merge_commit = None

    warnings: list[str] = []
    if is_integration and dirty:
        warnings.append(
            "Current integration branch has uncommitted changes; use a task branch/worktree for distinct feature work."
        )
    elif is_integration:
        warnings.append("On integration branch; create a task branch before distinct feature/proposal work.")
    if merge_commit is None:
        warnings.append("No recent merge commit found; fast-forward or direct commits produce a linear graph.")

    if not branch:
        recommendation = "Detached HEAD; create or switch to a task branch before writing feature work."
    elif is_integration:
        recommendation = (
            "For distinct feature/proposal work, create a task branch and integrate with "
            "git merge --no-ff to preserve visible branch topology."
        )
    else:
        recommendation = (
            f"Task branch '{branch}' detected; integrate into the base branch with "
            "git merge --no-ff when the work is complete."
        )

    return BranchStatus(
        is_git_repo=True,
        branch=branch,
        is_integration_branch=is_integration,
        dirty=dirty,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        worktree_count=worktree_count,
        recent_merge_commit=merge_commit,
        warnings=tuple(warnings),
        recommendation=recommendation,
    )


def _casefold_parts(path: Path) -> tuple[str, ...]:
    return tuple(part.casefold() for part in path.resolve().parts)


def _is_relative_to_casefold(child: Path, parent: Path) -> bool:
    child_parts = _casefold_parts(child)
    parent_parts = _casefold_parts(parent)
    return len(child_parts) >= len(parent_parts) and child_parts[: len(parent_parts)] == parent_parts


ALLOW_FOREIGN_PACKAGE_ENV = "MEMORY_SEED_ALLOW_FOREIGN_PACKAGE"


@dataclass(frozen=True)
class PackageProvenance:
    """Where the running ``memory_seed`` package came from, relative to the caller."""

    checkout_root: Path | None
    package_root: Path
    package_version: str
    checkout_version: str | None
    foreign: bool
    allowed: bool


def _pyproject_version(root: Path) -> str | None:
    path = root / "pyproject.toml"
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    version = data.get("project", {}).get("version")
    return version if isinstance(version, str) else None


def package_provenance(cwd: str | Path = ".") -> PackageProvenance:
    """Report whether the imported package IS the source tree the caller stands in.

    The condition is deliberately narrow: it looks for a ``memory_seed/__init__.py``
    at the caller's cwd or an ancestor - meaning the caller is standing inside a
    Memory Seed *source checkout* - and then asks whether the package that actually
    got imported lives inside that same tree.

    A seeded consumer project has no such source tree, so ``foreign`` is always
    ``False`` there and a normal ``pipx``/``uvx``/``pip`` install is never impugned.
    An editable install (``pip install -e .``, what ``verify.yml`` does) resolves
    the package *into* the checkout, so CI never trips this either - a future switch
    to a non-editable install in CI would, and the failure would look mysterious;
    that is the one place to remember this predicate exists.

    The hazard it names is real and was observed: in a git worktree
    ``uv run --no-sync`` leaves ``.venv`` empty, so no console script exists there
    and ``memory-seed`` resolves through PATH to a *globally installed, older*
    build. Reads then report phantom errors about code the checkout does not have,
    and writes regenerate files from that older code - a regression attributable to
    nothing in the diff.
    """
    package_root = Path(__file__).resolve().parent
    start = Path(cwd).resolve()
    checkout_root: Path | None = None
    for candidate in (start, *start.parents):
        if (candidate / "memory_seed" / "__init__.py").is_file():
            checkout_root = candidate
            break
    foreign = checkout_root is not None and not _is_relative_to_casefold(package_root, checkout_root)
    return PackageProvenance(
        checkout_root=checkout_root,
        package_root=package_root,
        package_version=VERSION,
        checkout_version=_pyproject_version(checkout_root) if checkout_root else None,
        foreign=foreign,
        allowed=_env_flag(ALLOW_FOREIGN_PACKAGE_ENV),
    )


def _env_flag(name: str) -> bool:
    value = os.environ.get(name, "").strip().lower()
    return value not in {"", "0", "false", "no"}


def foreign_package_message(provenance: PackageProvenance, *, command: str) -> str:
    """The refusal text. It must carry both resolved paths and the working command."""
    checkout = provenance.checkout_root.as_posix() if provenance.checkout_root else "(unknown)"
    checkout_version = provenance.checkout_version or "unknown"
    return "\n".join(
        (
            f"Refusing to run `memory-seed {command}`: the loaded memory_seed package is not the "
            "checkout you are standing in.",
            "",
            f"  loaded package : {provenance.package_root.as_posix()}  (control plane {provenance.package_version})",
            f"  checkout root  : {checkout}  (pyproject {checkout_version})",
            "",
            "Output from a foreign build is not evidence about this tree. Reads report errors for",
            "code this checkout does not contain, and writes (`docs index`, `session append`,",
            "`link audit --apply`) regenerate files from code that is not in your diff.",
            "",
            "Run this checkout's own code instead, from the checkout root:",
            "",
            "  python -X utf8 -m memory_seed.cli " + command,
            "  uv run --no-sync python -X utf8 -m memory_seed.cli " + command,
            "",
            "In a git worktree, `uv run --no-sync` leaves `.venv` empty, so the `memory-seed`",
            "console script is absent there and PATH falls through to a global install. Dropping",
            "`--no-sync`, or `pip install -e .` into the worktree venv, fixes the invocation itself.",
            "",
            f"Set {ALLOW_FOREIGN_PACKAGE_ENV}=1 to run anyway (deliberate cross-version runs).",
        )
    )


def _parse_worktree_list(porcelain: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw in porcelain.splitlines():
        if raw.startswith("worktree "):
            if current:
                items.append(current)
            current = {"path": raw[len("worktree "):].strip()}
            continue
        if current is None:
            continue
        if " " not in raw:
            # Git emits flags such as `locked` without a value. Preserve them
            # so every caller can fail closed rather than treating a locked
            # worktree as a removable clean checkout.
            if raw in {"locked", "prunable"}:
                current[raw] = ""
            continue
        key, value = raw.split(" ", 1)
        current[key] = value.strip()
    if current:
        items.append(current)
    return items


def _namespace_owner(repo_root: Path, worktree_path: Path, namespaces: dict[str, str]) -> str | None:
    for owner, namespace in sorted(namespaces.items()):
        namespace_root = repo_root / namespace
        if _is_relative_to_casefold(worktree_path, namespace_root):
            return owner
    return None


def _worktree_guard_config_for(root: Path) -> WorktreeGuardConfig:
    namespaces = dict(DEFAULT_WORKTREE_NAMESPACES)
    root_write_policy = DEFAULT_ROOT_WRITE_POLICY
    unmanaged_write_policy = DEFAULT_UNMANAGED_WRITE_POLICY
    path = _project_config_path(root)
    if not path.exists():
        return WorktreeGuardConfig(root_write_policy, unmanaged_write_policy, namespaces)
    try:
        text = read_text_file(path)
    except OSError:
        return WorktreeGuardConfig(root_write_policy, unmanaged_write_policy, namespaces)

    block = _extract_yaml_block(text, "worktrees")
    if block is None:
        return WorktreeGuardConfig(root_write_policy, unmanaged_write_policy, namespaces)

    in_namespaces = False
    stale_minutes = 180
    for raw in block.splitlines()[1:]:
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        key_match = re.match(r"^\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*(.*?)\s*$", line)
        if not key_match:
            continue
        key = key_match.group(1)
        value = key_match.group(2).strip().strip("'\"")
        if indent == 2 and key == "namespaces":
            in_namespaces = True
            continue
        if indent == 2 and key in {"root_write_policy", "unmanaged_write_policy"}:
            in_namespaces = False
            if key == "root_write_policy" and value:
                root_write_policy = value
            elif key == "unmanaged_write_policy" and value:
                unmanaged_write_policy = value
            continue
        if indent == 2 and key == "home_lease_stale_minutes":
            in_namespaces = False
            if value.isdigit() and int(value) > 0:
                stale_minutes = int(value)
            continue
        if indent >= 4 and in_namespaces and value:
            namespaces[key.lower()] = value.replace("\\", "/").strip("/")
    return WorktreeGuardConfig(root_write_policy, unmanaged_write_policy, namespaces, stale_minutes)


def worktree_guard(
    cwd: str | Path = ".",
    *,
    agent_type: str | None = None,
    write_intent: bool = False,
    allow_root_write: bool = False,
) -> WorktreeGuardStatus:
    """Classify whether the current Git worktree belongs to the calling agent.

    This is deliberately read-only. It never creates, moves, deletes, or switches
    worktrees; callers use the structured result to decide whether writing is
    appropriate.
    """
    root = Path(cwd).resolve()
    code, top = _git_text(root, ("rev-parse", "--show-toplevel"))
    normalized_agent = agent_type.strip().lower() if agent_type else None
    config = _worktree_guard_config_for(resolve_runtime(root).workspace_root)
    expected_namespace = config.namespaces.get(normalized_agent or "") if normalized_agent else None
    if code != 0 or not top:
        ok = not write_intent
        return WorktreeGuardStatus(
            ok=ok,
            severity="block" if write_intent else "warning",
            agent_type=normalized_agent,
            classification="not-a-worktree",
            safe_to_write=False,
            write_intent=write_intent,
            current_branch=None,
            head=None,
            dirty=None,
            worktree_path=None,
            repo_root=None,
            expected_namespace=expected_namespace,
            actual_namespace_owner=None,
            root_write_policy=config.root_write_policy,
            unmanaged_write_policy=config.unmanaged_write_policy,
            recommended_next_action=(
                "Move into the repository worktree assigned to this agent before editing."
                if write_intent
                else "Git worktree posture is unavailable from this path."
            ),
            warnings=("Current path is not inside a Git worktree.",),
        )

    worktree_path = Path(top).resolve()
    code, worktree_out = _git_text(worktree_path, ("worktree", "list", "--porcelain"))
    worktrees = _parse_worktree_list(worktree_out) if code == 0 else []
    repo_root = Path(worktrees[0]["path"]).resolve() if worktrees else worktree_path
    _, branch = _git_text(worktree_path, ("branch", "--show-current"))
    _, head = _git_text(worktree_path, ("rev-parse", "HEAD"))
    _, status_out = _git_text(worktree_path, ("status", "--short"))
    dirty = bool(status_out.strip())
    cadence = commit_cadence(worktree_path)

    actual_owner = _namespace_owner(repo_root, worktree_path, config.namespaces)
    from .worktree_home import is_home_worktree

    is_home = (
        _casefold_parts(worktree_path) != _casefold_parts(repo_root)
        and is_home_worktree(repo_root, worktree_path) is not None
    )
    if _casefold_parts(worktree_path) == _casefold_parts(repo_root):
        classification = "root-checkout"
    elif actual_owner and (normalized_agent is None or actual_owner == normalized_agent) and is_home and not branch:
        # A parked home is free, not a place to commit: work on a detached HEAD is
        # orphaned by the next claim.
        classification = "parked-home"
    elif actual_owner and (normalized_agent is None or actual_owner == normalized_agent):
        classification = "owned-worktree"
    elif actual_owner:
        classification = "foreign-worktree"
    else:
        classification = "unmanaged-worktree"

    warnings: list[str] = []
    safe_to_write = True
    severity = "ok"
    if classification == "owned-worktree":
        recommendation = "Current worktree matches the agent namespace; writing is allowed."
    elif classification == "parked-home":
        if write_intent:
            safe_to_write = False
            severity = "block"
            warnings.append("The home worktree is parked (detached HEAD); commits here would be orphaned.")
        recommendation = (
            f"Claim a task branch first: memory-seed worktree home --agent {actual_owner} --claim "
            f"--branch {actual_owner}/<kind>/<topic>"
        )
    elif classification == "foreign-worktree":
        safe_to_write = False
        severity = "block"
        warnings.append(
            f"Current worktree belongs to '{actual_owner}', not '{normalized_agent or 'unknown'}'."
        )
        recommendation = f"Move to {expected_namespace or 'the configured namespace'} for this agent before editing."
    elif classification == "root-checkout":
        if write_intent and not allow_root_write:
            safe_to_write = False
            severity = "block"
            warnings.append("Root checkout write intent requires --allow-root-write.")
            recommendation = "Use an agent-owned task worktree, or rerun with --allow-root-write for approved root cleanup."
        else:
            severity = "warning" if write_intent else "ok"
            recommendation = (
                "Root checkout is acceptable for read-only inspection and explicit integration work."
                if not write_intent
                else "Root write override was provided; keep this to approved integration or cleanup work."
            )
    elif classification == "unmanaged-worktree":
        policy = config.unmanaged_write_policy.lower()
        if write_intent and policy == "block":
            safe_to_write = False
            severity = "block"
            recommendation = f"Move this task into {expected_namespace or 'a configured agent namespace'} before editing."
        else:
            severity = "warning"
            recommendation = (
                f"Unmanaged worktree; expected namespace is {expected_namespace or 'not configured for this agent'}."
            )
        warnings.append("Current Git worktree is outside every configured agent namespace.")
    else:
        safe_to_write = False
        severity = "block"
        recommendation = "Move into a configured worktree before editing."

    warnings.extend(cadence.warnings)
    ok = safe_to_write if write_intent else severity != "block"
    return WorktreeGuardStatus(
        ok=ok,
        severity=severity,
        agent_type=normalized_agent,
        classification=classification,
        safe_to_write=safe_to_write,
        write_intent=write_intent,
        current_branch=branch or None,
        head=head or None,
        dirty=dirty,
        worktree_path=worktree_path.as_posix(),
        repo_root=repo_root.as_posix(),
        expected_namespace=expected_namespace,
        actual_namespace_owner=actual_owner,
        root_write_policy=config.root_write_policy,
        unmanaged_write_policy=config.unmanaged_write_policy,
        recommended_next_action=recommendation,
        warnings=tuple(warnings),
        cadence=cadence,
        is_home=is_home,
    )


# --- Entry DRAFT-body format lint (deterministic, shared by session append +
# links check). Purely STRUCTURAL: it never judges whether a turn should be one
# decision or several (that is authoring judgement) - only that the chosen shape
# is well formed. High precision (6/348 real-corpus entries flag), so it is safe
# to gate a write on. See session_logging.md for the authored templates.
# THE entry-boundary grammar - defined once, used by append, integrity/format
# checks, reorder, and the branch-fuse flows alike. An entry heading is a
# timestamped `## YYYY-MM-DD HH:MM - title` line and nothing else: a plain `##`
# heading inside an entry body is body content, not a boundary. (This module
# once carried a second, broader `^##` definition of the same name further
# down; the two grammars disagreed, so `session append` accepted a body that
# `session merge-branch` then split into a phantom ID-less entry.)
_ENTRY_HEADING_RE = re.compile(
    r"^##\s+\d{4}-\d{2}-\d{2} \d{2}:\d{2}\s+-\s*.*$", re.MULTILINE
)
# An entry's metadata block opens with a *tagged* fence and closes with a bare
# one. Keeping the two distinct is what lets a body quote fenced code without
# being mistaken for the end of the metadata.
_METADATA_FENCE_OPEN_RE = re.compile(r"^\s*```ya?ml\s*$")
_FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")
_BARE_DRAFT_RE = re.compile(r"^(D|R|A|F|T|S)\d*\s*:")         # column-0 label with no '- '
_BULLET_DRAFT_RE = re.compile(r"^-\s+(D|R|A|F|T|S)\d*\s*:")   # '- D:' list item
_INLINE_NUMBERED_DECISION_RE = re.compile(r"^-\s+D\d+\s*:")  # '- D1:' inline (should be '#### Dn')
_ENTRY_SECTION_RE = re.compile(r"^#{2,4}\s+(Summary|Decision|Decisions|Records|Implementation|Validation|Follow-up)", re.I)
_SUMMARY_HEADING_RE = re.compile(r"^###\s+Summary\s*$", re.I)
_SINGULAR_DECISION_HEADING_RE = re.compile(r"^###\s+Decision\s*$")
_RECORDS_HEADING_RE = re.compile(r"^###\s+Records\s*$", re.I)
_NUMBERED_DECISION_HEADING_RE = re.compile(r"^####\s+D\d+\s*[-–—]")  # legacy public name
# One address space serves both record kinds. New headings carry an explicit
# kind; an untyped historical ``#### Dn - name`` remains a Decision.
_NUMBERED_RECORD_CAPTURE_RE = re.compile(
    r"^####\s+D(\d+)\s*[-–—]\s*(?:(Decision|Documentation)\s*:\s*)?(.*)$",
    re.I,
)
_NUMBERED_DECISION_CAPTURE_RE = _NUMBERED_RECORD_CAPTURE_RE  # compatibility alias
# Public: the same numbered-decision grammar applied to a BARE section title
# ('D2 - name', no '#### ' prefix) as section chunks carry it. Consumers that
# detect decisions from chunk titles (e.g. Memory Trace's per-decision Trail
# rows) must use this rather than hand-rolling a lookalike, so detection can
# never drift from the write-time-validated heading grammar above.
DECISION_TITLE_ORDINAL_RE = re.compile(r"^D(\d+)\s*[-–—]\s*")
# Indent-aware: a nested '  - R:' under a '- D1:' is still a reason present.
_ANY_D_LABEL_RE = re.compile(r"^\s*-?\s*D\d*\s*:")
_ANY_R_LABEL_RE = re.compile(r"^\s*-?\s*R\d*\s*:")
_RECORD_D_LABEL_RE = re.compile(r"^\s*-\s+D\s*:\s*\S", re.I | re.M)
_RECORD_R_LABEL_RE = re.compile(r"^\s*-\s+R\s*:\s*\S", re.I | re.M)
_RECORD_SCOPE_LABEL_RE = re.compile(r"^\s{2,}-\s+Scope\s*:\s*\S", re.I | re.M)
_RECORD_DISPOSITION_LABEL_RE = re.compile(r"^\s{2,}-\s+Disposition\s*:\s*\S", re.I | re.M)
_SOURCE_LABEL_RE = re.compile(r"^\s*-\s+S\s*:\s*(.*)$")
_BACKTICK_REFERENCE_RE = re.compile(r"`([^`]+)`")


def entry_body_source_references(body: str) -> tuple[tuple[str, str | None], ...]:
    """Return authored DRAFTS source paths as ``(path, anchor)`` pairs."""
    refs: list[tuple[str, str | None]] = []
    for line in body.splitlines():
        match = _SOURCE_LABEL_RE.match(line)
        if not match:
            continue
        tokens = _BACKTICK_REFERENCE_RE.findall(match.group(1))
        if len(tokens) != 1:
            continue
        authored = tokens[0].strip().replace("\\", "/")
        path, marker, anchor = authored.partition("#")
        refs.append((path, anchor or None if marker else None))
    return tuple(refs)


def entry_body_source_issues(
    body: str,
    *,
    workspace_root: Path | None = None,
    require_existing: bool = False,
) -> list[str]:
    """Validate the machine-readable shape of authored DRAFTS ``S:`` items."""
    issues: list[str] = []
    for line_number, line in enumerate(body.splitlines(), start=1):
        match = _SOURCE_LABEL_RE.match(line)
        if not match:
            continue
        tokens = _BACKTICK_REFERENCE_RE.findall(match.group(1))
        if len(tokens) != 1:
            issues.append(
                f"S: on body line {line_number} must contain exactly one backtick-quoted source path"
            )
            continue
        authored = tokens[0].strip().replace("\\", "/")
        path_text, marker, anchor = authored.partition("#")
        path = Path(path_text)
        if not path_text or (marker and not anchor):
            issues.append(f"S: on body line {line_number} has an empty path or anchor")
            continue
        if "://" in path_text or path.is_absolute() or ".." in path.parts:
            issues.append(
                f"S: on body line {line_number} must use a repository-relative path without traversal"
            )
            continue
        if workspace_root is not None:
            root = workspace_root.resolve()
            resolved = (root / path).resolve()
            try:
                resolved.relative_to(root)
            except ValueError:
                issues.append(f"S: on body line {line_number} resolves outside the repository")
                continue
            if require_existing and not resolved.is_file():
                issues.append(
                    f"S: on body line {line_number} references missing file '{path_text}'"
                )
    return issues


def entry_body_format_issues(
    body: str,
    *,
    require_summary: bool = False,
    require_numbered_decisions: bool = False,
    require_typed_records: bool = False,
) -> list[str]:
    """Return DRAFTS-format problems in one entry BODY (text after the ```yaml
    block), or [] when well formed. Flags: bare ``D:``/``R:`` labels that are not
    ``- `` list items; DRAFTS prose with no ``### Decision``/``### Summary``
    heading; multiple decisions crammed under a singular ``### Decision`` via
    inline ``- Dn:`` (should be ``### Decisions`` + ``#### Dn - name``); and a
    decision (``D:``) with no reason (``R:`` is mandatory). Entries with no DRAFTS
    labels at all (e.g. a plain ``### Summary`` note) are never flagged - the lint
    only rejects malformed DRAFTS usage, it does not force DRAFTS on every entry.

    ``require_summary``, ``require_numbered_decisions``, and
    ``require_typed_records`` are write-time
    policies for new entries. Integrity checks leave both false so historic
    records remain readable rather than being retroactively labelled malformed
    or rewritten."""
    lines = body.splitlines()
    issues: list[str] = []
    bare = [ln for ln in lines if _BARE_DRAFT_RE.match(ln)]
    bulleted = [ln for ln in lines if _BULLET_DRAFT_RE.match(ln)]
    inline_numbered = any(_INLINE_NUMBERED_DECISION_RE.match(ln) for ln in lines)
    has_section = any(_ENTRY_SECTION_RE.match(ln) for ln in lines)
    has_summary = any(_SUMMARY_HEADING_RE.match(ln) for ln in lines)
    singular_decision = any(_SINGULAR_DECISION_HEADING_RE.match(ln) for ln in lines)
    plural_decision = any(re.match(r"^###\s+Decisions\s*$", ln, re.I) for ln in lines)
    numbered_decision = any(_NUMBERED_DECISION_HEADING_RE.match(ln) for ln in lines)
    records_heading = any(_RECORDS_HEADING_RE.match(ln) for ln in lines)
    records = entry_body_records(body)
    typed_records = [record for record in records if record.typed]
    if bare:
        labels = ", ".join(sorted({ln.split(":", 1)[0].strip() for ln in bare}))
        issues.append(f"DRAFTS labels ({labels}) are not list items - prefix each with '- ' under a section heading")
    if bare and not has_section:
        issues.append("DRAFTS prose has no '### Decision'/'### Decisions'/'### Summary' section heading")
    # Only the singular-heading case is a genuine error: a lone '### Decision'
    # holding several inline '- Dn:' bullets conflates decisions and drops the
    # per-decision structure. A well-formed '### Decisions' block with '- D1:' +
    # nested '- R:' renders fine and is left alone (avoid condemning a readable
    # historical style over pedantic '#### Dn' conformance).
    if inline_numbered and singular_decision:
        issues.append("multiple decisions under a singular '### Decision' - use '### Decisions' + '#### Dn - name' subsections")
    if (
        not typed_records
        and (bare or bulleted)
        and any(_ANY_D_LABEL_RE.match(ln) for ln in lines)
        and not any(_ANY_R_LABEL_RE.match(ln) for ln in lines)
    ):
        issues.append("a decision (D:) has no reason (R:) - R is mandatory")

    for record in typed_records:
        label = record.ordinal.upper()
        if not _RECORD_D_LABEL_RE.search(record.text):
            issues.append(f"{label} {record.kind.title()} record has no D: statement")
        if not _RECORD_SCOPE_LABEL_RE.search(record.text):
            issues.append(f"{label} {record.kind.title()} record has no nested Scope: sub-bullet")
        if record.kind == "decision":
            if not _RECORD_DISPOSITION_LABEL_RE.search(record.text):
                issues.append(f"{label} Decision record has no nested Disposition: sub-bullet")
            if not _RECORD_R_LABEL_RE.search(record.text):
                issues.append(f"{label} Decision record has no own reason (R:)")
    if require_summary and not has_summary:
        issues.append("entry has no '### Summary' section - every newly recorded entry needs context")
    if require_numbered_decisions and singular_decision:
        issues.append(
            "legacy '### Decision' is read-only - newly recorded decisions require "
            "'### Decisions' + '#### D1 - name'"
        )
    if (
        require_numbered_decisions
        and any(_ANY_D_LABEL_RE.match(ln) for ln in lines)
        and (not plural_decision or not numbered_decision)
        and not singular_decision
    ):
        issues.append(
            "new decision records require '### Decisions' + at least one "
            "'#### D1 - name' subsection"
        )
    if require_typed_records:
        if not records_heading:
            issues.append("new DRAFTS entries require a '### Records' section")
        if not records:
            issues.append("new DRAFTS entries require at least one typed record")
        untyped = [record.ordinal.upper() for record in records if not record.typed]
        if untyped:
            issues.append(
                "new record headings require a typed 'Decision:' or 'Documentation:' label: "
                + ", ".join(untyped)
            )
    return issues


def _entry_record_ordinals(body: str) -> list[str]:
    """The dN ordinals a record ref may legally target in this entry body.

    Follows the ratified identity table: numbered ``#### Dn -`` headings give
    their own ordinal, and a singular ``### Decision`` reads as ``d1`` by
    convention - which is what makes the scheme total rather than partial,
    since single-decision entries are the corpus majority. An entry with no
    decision section has no addressable decision at all.
    """
    records = entry_body_records(body)
    ordinals = [record.ordinal for record in records]
    if ordinals:
        return ordinals
    return []


def _entry_decision_ordinals(body: str) -> list[str]:
    """The dN ordinals that carry governing Decision authority."""
    return [record.ordinal for record in entry_body_decisions(body)]


@dataclass(frozen=True)
class RecordSummary:
    """One typed or legacy record at the granularity a ``:dN`` ref addresses."""

    ordinal: str  # "d1", "d2", ... — the ref suffix that targets this decision
    name: str  # heading text without the optional ``Decision:``/``Documentation:`` prefix
    text: str  # the decision's own body (D:/R:/A:/… lines), trimmed
    kind: str = "decision"  # ``decision`` or ``documentation``
    typed: bool = False  # whether the heading explicitly stated the kind


DecisionSummary = RecordSummary  # public compatibility name


def entry_body_records(body: str) -> list[RecordSummary]:
    """Return every addressable Decision or Documentation record in ``body``."""
    lines = body.splitlines()

    def section_end(start: int) -> int:
        for j in range(start + 1, len(lines)):
            if re.match(r"^#{2,4}\s", lines[j]):
                return j
        return len(lines)

    numbered = [
        (index, match)
        for index, line in enumerate(lines)
        if (match := _NUMBERED_RECORD_CAPTURE_RE.match(line))
    ]
    if numbered:
        records: list[RecordSummary] = []
        for start, match in numbered:
            authored_kind = match.group(2)
            records.append(
                RecordSummary(
                    ordinal=f"d{int(match.group(1))}",
                    name=match.group(3).strip(),
                    text="\n".join(lines[start + 1 : section_end(start)]).strip(),
                    kind=(authored_kind or "decision").casefold(),
                    typed=authored_kind is not None,
                )
            )
        return records
    for index, line in enumerate(lines):
        if _SINGULAR_DECISION_HEADING_RE.match(line):
            return [
                RecordSummary(
                    ordinal="d1",
                    name="",
                    text="\n".join(lines[index + 1 : section_end(index)]).strip(),
                    kind="decision",
                    typed=False,
                )
            ]
    return []


def entry_body_decisions(body: str) -> list[DecisionSummary]:
    """Per-decision (ordinal, name, body) for an entry body.

    Mirrors ``_entry_decision_ordinals``' identity rule so the ordinals returned
    are exactly the ones a decision-level ref may target: each ``#### Dn - name``
    subsection is one decision, and a singular ``### Decision`` reads as ``d1``
    with no name. Each decision's text runs to the next heading (``##``/``###``/
    ``####``), so a trailing ``### Validation`` or ``### Follow-up`` is never
    folded into the last decision. An entry with no decision section yields
    nothing — it has no addressable decision. This is the decision-level material
    a human, or a judgment agent, reads to narrow an edge to `:dN`; it invents no
    new signal, it just exposes what the entry already wrote.
    """
    return [record for record in entry_body_records(body) if record.kind == "decision"]


def _walk_entry_bodies(
    text: str, inspect: Callable[[str], list[str]]
) -> list[tuple[str, str]]:
    """Apply ``inspect`` to every entry body in a session file's ``text``,
    returning ``(entry_id, finding)`` pairs. Shared by the format check and its
    advisory twin so both see exactly the same body boundaries."""
    lines = text.splitlines()
    heads = [i for i, ln in enumerate(lines) if _ENTRY_HEADING_RE.match(ln)]
    out: list[tuple[str, str]] = []
    for k, start in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        block = lines[start:end]
        entry_id = next(
            (m.group(1) for ln in block if (m := re.match(r"\s*entry_id:\s*(\S+)", ln))),
            "?",
        )
        # The body is whatever follows the metadata block. Anchor to the opener
        # and its matching closer rather than counting fences: the opener is
        # '```yaml' and never equals a bare '```', so an index-based split took
        # fences[1] to be the metadata closer when it is really the opening
        # fence of a code block in the *body* - and every entry that quotes code
        # had its whole DRAFTS body dropped by this lint. Entries with no
        # metadata block (the corpus predates the convention) keep everything
        # after the heading.
        opener = next(
            (i for i, ln in enumerate(block[1:], 1) if _METADATA_FENCE_OPEN_RE.match(ln)),
            None,
        )
        closer = (
            next((i for i, ln in enumerate(block) if i > opener and _FENCE_CLOSE_RE.match(ln)), None)
            if opener is not None
            else None
        )
        body = "\n".join(block[closer + 1:] if closer is not None else block[1:])
        for finding in inspect(body):
            out.append((entry_id, finding))
    return out


# A decision count at or above this is a *smell*, not an error: the corpus norm
# is ~1.0-1.5 decisions per entry across both agents and every recent day, so an
# entry carrying three or more usually means several milestones were batched at
# merge time instead of appended as they happened.
DECISION_DENSITY_ADVISORY_THRESHOLD = 3


def entry_body_decision_count(body: str) -> int:
    """Count the durable decisions an entry body records.

    Counts ``#### Dn - name`` subsections (the multi-decision shape) and falls
    back to ``- D:`` / ``- Dn:`` bullets, so both the current and the older
    readable styles are measured the same way.
    """
    lines = body.splitlines()
    numbered = [ln for ln in lines if _NUMBERED_DECISION_HEADING_RE.match(ln)]
    if numbered:
        return len(numbered)
    return len([ln for ln in lines if _ANY_D_LABEL_RE.match(ln)])


def entry_body_advisories(body: str) -> list[str]:
    """Return non-blocking *advisories* about one entry body.

    Deliberately separate from ``entry_body_format_issues``: that function is a
    write-time gate — ``session append`` refuses a body it rejects — and these
    are judgement calls that must never block a write or fail a check. An entry
    can be perfectly well formed and still be worth splitting.
    """
    advisories: list[str] = []
    count = entry_body_decision_count(body)
    if count >= DECISION_DENSITY_ADVISORY_THRESHOLD:
        advisories.append(
            f"{count} decisions in one entry - if they were made at different times "
            "(work happened between them), append each at its milestone instead of "
            "batching them at merge; see session_logging.md 'When to append'"
        )
    return advisories


def check_entry_advisories(text: str) -> list[tuple[str, str]]:
    """``check_entry_format``'s advisory twin: (entry_id, advisory) pairs over a
    session file's text. Reported as warnings, never errors."""
    return _walk_entry_bodies(text, entry_body_advisories)


# Heading timestamps are authored inputs: the entry lint validates DRAFTS shape
# and grammar but nothing checks temporal sanity, so a stamp hours in the future
# passes silently. The grace window absorbs ordinary clock skew between
# machines; anything beyond it means the author did not read the wall clock.
ENTRY_FUTURE_TIMESTAMP_GRACE_MINUTES = 10


def entry_future_timestamp_issue(stamp: str, now: datetime | None = None) -> str | None:
    """Blocking twin of the advisory below, for NEW writes only.

    A heading beyond ``now`` plus the grace window is refused wherever a new
    entry enters memory: at append (CLI and MCP) and when merge-branch/fuse
    imports a branch's entries. Past stamps stay legal - the dry-run echo and
    labelled backfill both carry them - and published history is never
    re-judged, which is why the corpus-wide check stays advisory.
    """
    try:
        stamped = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
    except ValueError:
        return None  # format errors are reported by the caller's own parser
    moment = now if now is not None else datetime.now()
    if stamped <= moment + timedelta(minutes=ENTRY_FUTURE_TIMESTAMP_GRACE_MINUTES):
        return None
    return (
        f"heading timestamp {stamp} is in the future (clock reads {moment:%Y-%m-%d %H:%M}, "
        f"grace {ENTRY_FUTURE_TIMESTAMP_GRACE_MINUTES} min) - omit the timestamp so the "
        "writer stamps from the clock; only a dry-run echo or a past backfill may be explicit"
    )


def check_entry_timestamp_advisories(
    text: str, now: datetime | None = None
) -> list[tuple[str, str]]:
    """Advisory twin over entry *headings* (the body twins inspect DRAFT prose):
    (entry_id, advisory) pairs for entries whose ``## YYYY-MM-DD HH:MM`` heading
    datetime lies beyond ``now`` plus the clock-skew grace window. Advisory,
    never blocking: append-only forbids restamping published entries, so a
    historical corpus may legitimately contain known drifted stamps."""
    moment = now if now is not None else datetime.now()
    limit = moment + timedelta(minutes=ENTRY_FUTURE_TIMESTAMP_GRACE_MINUTES)
    lines = text.splitlines()
    heads = [i for i, ln in enumerate(lines) if _ENTRY_HEADING_RE.match(ln)]
    out: list[tuple[str, str]] = []
    for k, start in enumerate(heads):
        ts_match = _SESSION_ENTRY_HEADING_TS_RE.match(lines[start])
        if not ts_match:
            continue
        try:
            stamped = datetime.strptime(ts_match.group(1), "%Y-%m-%d %H:%M")
        except ValueError:
            continue  # an impossible date is not a *future* stamp
        if stamped <= limit:
            continue
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        entry_id = next(
            (m.group(1) for ln in lines[start:end] if (m := re.match(r"\s*entry_id:\s*(\S+)", ln))),
            "?",
        )
        out.append(
            (
                entry_id,
                f"heading timestamp {ts_match.group(1)} is in the future "
                f"(checked at {moment:%Y-%m-%d %H:%M}) - read the wall clock "
                "before stamping; restamp only if the entry is still unpublished",
            )
        )
    return out


def check_entry_format(text: str) -> list[tuple[str, str]]:
    """Run ``entry_body_format_issues`` over every entry in a session-file's
    ``text``, returning ``(entry_id, issue)`` pairs. Shared by ``links check``
    (audit over the corpus) and available for any surface that has raw text; the
    write-time gate in ``session append`` calls ``entry_body_format_issues`` on
    the single body it is about to write."""
    return _walk_entry_bodies(text, entry_body_format_issues)


def check_entry_sources(text: str) -> list[tuple[str, str]]:
    """Validate stored DRAFTS source syntax without requiring old paths to exist."""
    return _walk_entry_bodies(text, entry_body_source_issues)


def check_entry_decision_origins(text: str) -> list[tuple[str, str]]:
    """Validate optional generated decision-origin metadata.

    Older entries predate this field, so its absence is intentionally silent.
    Once declared, it must cover exactly the entry's DRAFTS records and use
    the closed ``user|agent`` tag.
    """
    body_ordinals: dict[str, set[str]] = {}
    for entry_id, ordinal in _walk_entry_bodies(text, _entry_record_ordinals):
        body_ordinals.setdefault(entry_id, set()).add(ordinal)

    issues: list[tuple[str, str]] = []
    for block in _ENTRY_TS_YAML_RE.finditer(text):
        yaml_block = block.group(2)
        id_match = _ENTRY_ID_RE.search(yaml_block)
        if not id_match:
            continue
        entry_id = id_match.group(1)
        lines = yaml_block.splitlines()
        declarations = [
            index
            for index, line in enumerate(lines)
            if re.match(
                r"""^(?:decision_origins|"decision_origins"|'decision_origins')\s*:""",
                line,
            )
        ]
        if not declarations:
            continue

        if len(declarations) > 1:
            issues.append((entry_id, "decision_origins is declared more than once"))

        expected = body_ordinals.get(entry_id, set())
        for start in declarations:
            declaration = lines[start]
            if declaration != "decision_origins:":
                issues.append(
                    (
                        entry_id,
                        "decision_origins must be an unquoted block mapping with indented "
                        "'dN: user|agent' entries",
                    )
                )

            mapping_lines: list[str] = []
            for line in lines[start + 1 :]:
                if not line.strip() or line.lstrip().startswith("#"):
                    mapping_lines.append(line)
                    continue
                if not line[0].isspace():
                    break
                mapping_lines.append(line)

            origins: dict[str, str] = {}
            for line in mapping_lines:
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                match = re.fullmatch(r"\s{2}(d[1-9][0-9]*):\s*(\S+)\s*", line)
                if not match:
                    issues.append(
                        (
                            entry_id,
                            "decision_origins must contain indented 'dN: user|agent' entries",
                        )
                    )
                    continue
                ordinal, origin = match.groups()
                if ordinal in origins:
                    issues.append((entry_id, f"decision_origins repeats {ordinal}"))
                origins[ordinal] = origin
                if origin not in {"user", "agent"}:
                    issues.append(
                        (entry_id, f"decision_origins.{ordinal} must be 'user' or 'agent'")
                    )

            missing = sorted(expected - set(origins), key=lambda item: int(item[1:]))
            unexpected = sorted(set(origins) - expected, key=lambda item: int(item[1:]))
            if missing:
                issues.append(
                    (entry_id, "decision_origins is missing " + ", ".join(missing))
                )
            if unexpected:
                issues.append(
                    (
                        entry_id,
                        "decision_origins names no body record: " + ", ".join(unexpected),
                    )
                )
    return issues
_LEGACY_OR_MODERN_ENTRY_HEADING_RE = re.compile(
    r"^##\s+\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2})?\s+-\s*.*$", re.MULTILINE
)


def _declared_entry_ids(text: str) -> list[str]:
    """The ``entry_id`` each entry in ``text`` declares in its own metadata
    fence - one per entry heading, not one per ``entry_id:`` line in the file.

    Any block inside an entry's body may cite another entry with its own
    ``entry_id:`` line - historical session files still carry receipt blocks
    from the retired Reflection Board that repeat one id per record.
    Scanning the whole file for that key, as a plain ``_ENTRY_ID_RE.findall``
    does, counts every citation as a second declaration and reports the
    entry as duplicated within its own file, alongside any real cross-file
    duplicate `links check` exists to catch. Anchoring to the first metadata
    fence after each heading - the same anchor `check_entry_metadata_fences`
    uses - keeps a citation from being mistaken for a declaration.

    Splits on ``_LEGACY_OR_MODERN_ENTRY_HEADING_RE``, not the canonical
    ``_ENTRY_HEADING_RE`` that append/fuse/reorder use: those need to refuse a
    body line that merely looks like a heading, but this function only reads
    id/fence structure, so treating a rare untimed pre-convention heading (the
    corpus predates ``## <date> <time> - <title>``) as a boundary too is safe,
    while treating it as body content is not - it swallows that legacy
    entry's own fence into whichever entry precedes it and drops its
    declared id from ``known_entries``, orphaning every topic/link sidecar
    that legitimately cites it (caught via the 2026-05-25 corpus fixture).
    """
    lines = text.splitlines()
    heads = [i for i, ln in enumerate(lines) if _LEGACY_OR_MODERN_ENTRY_HEADING_RE.match(ln)]
    declared: list[str] = []
    for k, start in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        block = lines[start:end]
        opener = next(
            (i for i, ln in enumerate(block[1:], 1) if _METADATA_FENCE_OPEN_RE.match(ln)),
            None,
        )
        if opener is None:
            continue
        closer = next(
            (i for i, ln in enumerate(block[opener + 1:], opener + 1) if _FENCE_CLOSE_RE.match(ln)),
            len(block),
        )
        entry_id = next(
            (m.group(1) for ln in block[opener + 1:closer] if (m := re.match(r"\s*entry_id:\s*(\S+)", ln))),
            None,
        )
        if entry_id:
            declared.append(entry_id)
    return declared


def check_entry_metadata_fences(text: str) -> list[tuple[str, str]]:
    """Return ``(entry_id, issue)`` pairs for entries whose ``​```yaml`` metadata
    block is opened but never closed.

    This is the *structural* twin of the DRAFT-body lints: those inspect prose
    inside a well-formed entry, and this one asks whether the entry is well
    formed at all. An unclosed metadata fence is the signature a bad three-way
    merge leaves behind - git anchors on the line-identical
    ``topics:``/``related_entries:`` runs that every entry shares, splices one
    entry's body into another, and strands the fence. Nothing else caught that:
    the ref extractors regex over raw text so the ids still resolve, the body
    lints tolerate a missing fence by shifting where the body starts, and the
    strict entry parser the fuse uses simply skips an entry it cannot parse. So
    ``links check`` passed a corrupted file and only a merge dry run objected.

    Anchoring to the *first* opener after the heading is load-bearing: an entry
    body may legitimately contain a ``​```yaml`` example, so counting fences
    across the whole block would flag well-formed entries. Entries with no
    metadata block at all are silent - the corpus predates the convention and
    append-only forbids retrofitting published history.
    """
    lines = text.splitlines()
    heads = [i for i, ln in enumerate(lines) if _ENTRY_HEADING_RE.match(ln)]
    out: list[tuple[str, str]] = []
    for k, start in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        block = lines[start:end]
        opener = next(
            (i for i, ln in enumerate(block[1:], 1) if _METADATA_FENCE_OPEN_RE.match(ln)),
            None,
        )
        if opener is None:
            continue
        if any(_FENCE_CLOSE_RE.match(ln) for ln in block[opener + 1:]):
            continue
        entry_id = next(
            (m.group(1) for ln in block if (m := re.match(r"\s*entry_id:\s*(\S+)", ln))),
            "?",
        )
        out.append(
            (
                entry_id,
                f"metadata block opened at '{block[opener].strip()}' under heading "
                f"'{block[0].strip()}' is never closed - the entry is unparseable to "
                "the fuse and its body may have been spliced from another entry by a "
                "bad merge; repair it from the merge parents rather than by hand",
            )
        )
    return out


def _note_evolution_type(
    parsed: ListRef,
    rel: str,
    kind: str,
    source_id: str,
    refines_successors: dict[tuple[str, str], list[tuple[str, str, str]]],
    evolution_type_issues: list[tuple[str, str, str, str]],
) -> None:
    """Record one ref's evolution type, for the two checks that need it.

    Shared by the entry-YAML and link-sidecar collection loops so an edge is
    judged identically wherever it was authored - the same reason the granularity
    mandate refused to let the two surfaces spell an edge differently.

    The target ordinal defaults to ``d1`` for a bare ref, because on a
    single-decision entry the bare id and ``:d1`` denote the same node (the
    2026-07-24 relaxation), and a `refines` cap that a bare ref could dodge would
    not be a cap at all.
    """
    if parsed.evolution_type is None:
        return
    if kind != "evolves" or not parsed.evolution_type_ok:
        evolution_type_issues.append((rel, kind, parsed.raw, parsed.evolution_type))
        return
    if parsed.evolution_type == "refines":
        key = (parsed.entry_id, parsed.decision or "d1")
        refines_successors.setdefault(key, []).append((rel, source_id, parsed.raw))


def existing_refines_targets(sessions_dir: Path) -> dict[tuple[str, str], str]:
    """(target_entry_id, target_ordinal) -> the entry_id that already refines it.

    The write-time half of the one-`refines`-successor rule. Scans both surfaces
    an edge can be authored on, because a cap one file could dodge is not a cap.
    Best-effort by design: an unreadable file is skipped rather than blocking a
    write, since `links check` re-derives this over the whole corpus and is the
    authoritative surface for the rule.
    """
    found: dict[tuple[str, str], str] = {}

    def absorb(text: str, block_entry_id: str) -> None:
        for parsed in _frontmatter_list_refs(text, "evolves"):
            if parsed.ok and parsed.evolution_type == "refines":
                found.setdefault((parsed.entry_id, parsed.decision or "d1"), block_entry_id)

    paths = [doc.path for doc in iter_session_documents(sessions_dir)]
    paths.extend(doc.path for doc in iter_link_sidecar_documents(sessions_dir))
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for block in _ENTRY_TS_YAML_RE.finditer(text):
            yaml_block = block.group(2)
            found_id = _ENTRY_ID_RE.search(yaml_block)
            absorb(yaml_block, found_id.group(1) if found_id else "")
    return found


def check_session_links(
    cwd: str | Path = ".", *, snapshot: "CorpusSnapshot | None" = None,
) -> LinksCheckResult:
    """Validate session-memory integrity across both legacy-flat and per-user
    layouts (multi-user Phase 3). Detects duplicate entry/file IDs, dangling
    ``related_entries``/``related_memories``/``replaces`` references,
    supersession forward-only violations (a ``replaces`` ref whose target
    postdates the referencing entry, including self-references and cycles),
    malformed or unknown ``commits:`` hashes (existence checked only when a
    ``.git`` directory is present and git responds), per-user-file
    frontmatter problems (filename/frontmatter user or date mismatch, missing
    or malformed ``hash_id``, unsupported ``schema_version``, invalid user
    slug), and decision-diagram sidecar problems under
    ``sessions/diagrams/YYYY-MM-DD.md`` and
    ``sessions/diagrams/YYYY-MM/YYYY-MM-DD.md`` (``orphan-diagram``,
    ``diagram-date-mismatch``, ``malformed-diagram``; sidecars are always
    optional). Lifecycle-edge link sidecars under ``sessions/links/…`` are
    validated the same way (``orphan-link-sidecar``,
    ``link-sidecar-date-mismatch``, ``malformed-link-sidecar``), and their
    ``replaces``/``evolves``/``related_entries`` edges join the entry-YAML
    edges in the dangling and forward-only checks. An unresolved
    ``classify_pending: true`` link block emits the non-blocking
    ``sidecar-unclassified-stub`` warning; ``edge_status: not_applicable``
    records that the block *was* examined and warrants no edge, clearing that
    warning without inventing an edge or discarding the evidence.

    Each issue names the source file and the offending value. Warnings,
    including ``sidecar-unclassified-stub``, remain in ``issues`` but do not
    make ``ok=False``; only error-severity issues fail the CLI gate.
    """
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    sessions_dir = runtime.memory_dir / "sessions"

    issues: list[LinkIssue] = []
    entry_id_files: dict[str, list[str]] = {}
    hash_id_files: dict[str, list[str]] = {}
    related_entry_refs: list[tuple[str, str]] = []
    related_memory_refs: list[tuple[str, str]] = []
    replaces_refs: list[tuple[str, str]] = []
    evolves_refs: list[tuple[str, str]] = []
    commit_refs: list[tuple[str, str]] = []
    # (rel_path, source_entry_id, ref) for refs attributable to a source entry.
    replaces_edges: list[tuple[str, str, str]] = []
    evolves_edges: list[tuple[str, str, str]] = []
    # (rel_path, source_entry_id, target_entry_id, target_ordinal). Kept apart
    # from the entry-level lists on purpose - a decision edge is never
    # projected up to its entry.
    decision_edges: list[tuple[str, str, str, str]] = []
    # Append-only retraction bookkeeping. `declared_*` record every edge a link
    # sidecar declares (so a retract can be checked to name a real one);
    # `retract_refs` collects each `retracts:` item for validation after the
    # file loop, when the full declared set + all dates are known. Entry-level
    # identity ignores the source ordinal (entry-level edges never store it);
    # decision identity is the exact 4-tuple.
    declared_entry_edges: dict[str, set[tuple[str, str]]] = {}
    declared_decision_edges: dict[str, set[tuple[str, str, str, str]]] = {}
    declared_edge_dates: dict[tuple[str, tuple], str] = {}
    retract_refs: list[tuple[str, str, str, "RetractRef"]] = []  # (rel, file_date, entry_id, retract)
    # Every lifecycle ref authored in an ENTRY's own yaml (write-time grammar,
    # 2026-07-24): (rel, source_id, kind, raw, target_id, ordinal,
    # source_ordinal) - the last two None when unspecified. Validated after the
    # file loop when every entry's ordinals are known; decision-targeting refs
    # then join decision_edges for the shared forward-only check, and the
    # granularity mandate (JNL 2026-07-24: name the decision on both ends)
    # advises on post-cutoff refs that leave an end unnamed.
    entry_yaml_lifecycle_refs: list[
        tuple[str, str, str, str, str, str | None, str | None]
    ] = []
    # (target_entry_id, target_ordinal) -> [(file, source_entry_id, raw ref)].
    # A decision may be refined by at most ONE successor - that cap is what makes
    # a lineage walkable as a line rather than a fan, and it is checkable here
    # rather than only at write time because two branches can each author a
    # `refines` without either being refused. Collected from BOTH the entry-YAML
    # and the sidecar loop, since an edge means the same thing wherever authored.
    refines_successors: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
    # (file, kind, raw ref, bad word) for a `(...)` suffix that is not one of
    # EVOLUTION_TYPES, or one on a kind where the distinction does not apply.
    evolution_type_issues: list[tuple[str, str, str, str]] = []
    # entry_id -> {"d1", "d2", ...}: which records a ref can legally target.
    entry_decision_ordinals: dict[str, set[str]] = {}
    # entry_id -> {"d1": "decision"|"documentation", ...}: lifecycle edges
    # are authority links and therefore may connect Decision records only.
    entry_record_kinds: dict[str, dict[str, str]] = {}
    # entry_id -> the topic slugs the AUTHOR wrote in the entry's own yaml, so
    # a topic sidecar can be told it is restating one rather than adding one.
    entry_authored_topics: dict[str, set[str]] = {}
    entry_timestamps: dict[str, str] = {}
    files_checked = 0

    for doc in iter_session_documents(sessions_dir):
        files_checked += 1
        try:
            rel = doc.path.relative_to(root).as_posix()
        except ValueError:
            rel = doc.path.as_posix()
        try:
            text = doc.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(LinkIssue(rel, "unreadable", str(exc)))
            continue

        for entry_id in _declared_entry_ids(text):
            entry_id_files.setdefault(entry_id, []).append(rel)

        # Structural integrity first: an unclosed metadata fence means the entry
        # cannot be parsed at all, so every lint below it is reasoning about a
        # body it cannot trust. Error severity - this shape only ever arrives
        # via corruption, never by authoring.
        for entry_id, issue in check_entry_metadata_fences(text):
            issues.append(LinkIssue(rel, "malformed-entry-yaml", f"{entry_id}: {issue}"))

        # DRAFT-body format lint: a malformed decision record (bare labels, no
        # section heading, wrong multi-decision shape, D: without R:) is an
        # integrity error so it surfaces in `esr` and blocks a bad commit once CI
        # runs links check. Structural only; see entry_body_format_issues.
        for entry_id, issue in check_entry_format(text):
            issues.append(LinkIssue(rel, "malformed-entry-format", f"{entry_id}: {issue}"))

        for entry_id, issue in check_entry_sources(text):
            issues.append(LinkIssue(rel, "malformed-entry-source", f"{entry_id}: {issue}"))

        for entry_id, issue in check_entry_decision_origins(text):
            issues.append(LinkIssue(rel, "malformed-decision-origin", f"{entry_id}: {issue}"))

        # Advisory, never an error: a well-formed entry can still be worth
        # splitting. Batching milestones is a judgement call, so this prompts
        # and never blocks a commit.
        for entry_id, advisory in check_entry_advisories(text):
            issues.append(
                LinkIssue(rel, "entry-decision-density", f"{entry_id}: {advisory}", "warning")
            )

        # Also advisory, never an error: heading timestamps are authored inputs
        # and append-only forbids restamping published entries, so a known
        # drifted-but-published stamp in a historical corpus must warn, not
        # block. Catches an agent stamping entries ahead of the wall clock.
        for entry_id, advisory in check_entry_timestamp_advisories(text):
            issues.append(
                LinkIssue(rel, "entry-future-timestamp", f"{entry_id}: {advisory}", "warning")
            )

        # Entry-level related_entries/replaces live inside each entry's fenced
        # ```yaml block, the same shape in both layouts - scan them regardless
        # of layout, unlike the per-user *file*-frontmatter checks below.
        # _entry_level_ref_ids parses per authored item: a bare-id-shaped but
        # unknown token still surfaces as dangling (the reason the old scrape
        # matched widely), while an id inside an indented comment and a
        # `<entry_id>:dN` suffix - the two silent corruptions - can no longer
        # become or truncate an edge. This is pass one of two over these blocks;
        # the forward-only pass below sets surface=False so each item reports
        # once.
        for yaml_block in _fenced_yaml_blocks(text):
            # `related_entries` may carry `:dN` since 2026-07-25 (decision-level
            # related). The discard sink here stops a decision ref being flagged
            # `misplaced` in this pass; pass two (heading-anchored) collects and
            # validates it, exactly like replaces/evolves.
            _discard_decisions: list = []
            for ref in _entry_level_ref_ids(
                yaml_block, "related_entries", rel, issues, surface=True, decision_sink=_discard_decisions
            ):
                related_entry_refs.append((rel, ref))
            # "supersedes" is the legacy spelling of "replaces" (renamed
            # 2026-07-24); <=2.19 corpora carry it, so both keys validate into
            # the same ref list forever. Writers emit only "replaces". The
            # decision sink stays None here: pass two below is heading-anchored
            # and knows the SOURCE entry, which decision validation needs.
            for key in ("replaces", "supersedes"):
                for ref in _entry_level_ref_ids(
                    yaml_block, key, rel, issues, surface=True, decision_sink=_discard_decisions
                ):
                    replaces_refs.append((rel, ref))
            for ref in _entry_level_ref_ids(
                yaml_block, "evolves", rel, issues, surface=True, decision_sink=_discard_decisions
            ):
                evolves_refs.append((rel, ref))
            for token in _COMMIT_TOKEN_RE.findall(_frontmatter_list_region(yaml_block, "commits")):
                commit_refs.append((rel, token))
            # Append-only enforcement: the computed inverses exist only in the
            # derived read layer and must never be written into stored YAML.
            inverse_match = _AUTHORED_INVERSE_RE.search(yaml_block)
            if inverse_match:
                issues.append(
                    LinkIssue(
                        rel,
                        "authored-inverse-field",
                        f"stored '{inverse_match.group(1)}:' key found; the inverse is read-time only "
                        "and must never be written into an entry",
                    )
                )
            # Structural continuity validation (artifact lineage, D6): kind is
            # closed-vocabulary, from is required, to is required for
            # rename/migration and forbidden for removal.
            continuity_region = _frontmatter_list_region(yaml_block, "continuity")
            if continuity_region.strip():
                for item in _parse_continuity_items(continuity_region):
                    kind = item.get("kind", "")
                    from_value = item.get("from", "")
                    to_value = item.get("to", "")
                    if kind not in _CONTINUITY_KINDS:
                        issues.append(
                            LinkIssue(
                                rel,
                                "malformed-continuity",
                                f"continuity kind '{kind or '(missing)'}' is not rename|migration|removal",
                            )
                        )
                        continue
                    if not from_value:
                        issues.append(
                            LinkIssue(rel, "malformed-continuity", f"continuity {kind} item has no from")
                        )
                        continue
                    if kind == "removal" and to_value:
                        issues.append(
                            LinkIssue(
                                rel,
                                "malformed-continuity",
                                f"continuity removal '{from_value}' must not have to "
                                "(a removal with a successor is a rename or a supersession)",
                            )
                        )
                    elif kind != "removal" and not to_value:
                        issues.append(
                            LinkIssue(rel, "malformed-continuity", f"continuity {kind} '{from_value}' has no to")
                        )

        # Which decisions each entry actually has, so a decision ref can be
        # checked against reality. Reuses _walk_entry_bodies rather than
        # re-deriving entry boundaries: a second body parser is exactly how two
        # views of "where does this entry end" drift apart.
        for entry_id_seen, ordinal in _walk_entry_bodies(text, _entry_record_ordinals):
            entry_decision_ordinals.setdefault(entry_id_seen, set()).add(ordinal)
        for entry_id_seen, descriptor in _walk_entry_bodies(
            text,
            lambda body: [f"{record.ordinal}:{record.kind}" for record in entry_body_records(body)],
        ):
            ordinal, kind = descriptor.split(":", 1)
            entry_record_kinds.setdefault(entry_id_seen, {})[ordinal] = kind

        # Second, heading-anchored pass: attribute each replaces/evolves ref
        # to its source entry and heading timestamp for the forward-only guard.
        for heading_ts, yaml_block in _ENTRY_TS_YAML_RE.findall(text):
            id_match = _ENTRY_ID_RE.search(yaml_block)
            source_id = id_match.group(1) if id_match else None
            if source_id:
                entry_timestamps.setdefault(source_id, heading_ts)
                authored_slugs = {
                    line.strip()[1:].strip().strip("'\"")
                    for line in _frontmatter_list_region(yaml_block, "topics").splitlines()
                    if line.strip().startswith("-")
                }
                if authored_slugs:
                    entry_authored_topics.setdefault(source_id, set()).update(
                        slug for slug in authored_slugs if slug
                    )
            # Lifecycle refs in the entry's own yaml, parsed directly so every
            # authored fact survives: target ordinal, arrow source prefix, or
            # neither. Bare refs (arrow-prefixed or not) still feed the
            # entry-level edge lists - the arrow names the authoring decision
            # without changing what the edge targets. Everything is collected
            # for deferred validation; issue surfacing happened in pass one.
            # `related` joins the lifecycle collection since 2026-07-25 for its
            # DECISION refs only: a bare related ref is already gathered by
            # related_entry_refs above (edge_list None skips re-adding it), but
            # a `:dN` related ref needs the same validation and decision_edges
            # folding as a lifecycle one. The granularity mandate stays
            # lifecycle-only - see the advisory pass.
            for key, kind, edge_list in (
                ("replaces", "replaces", replaces_edges),
                ("supersedes", "replaces", replaces_edges),
                ("evolves", "evolves", evolves_edges),
                ("related_entries", "related", None),
            ):
                for parsed in _frontmatter_list_refs(yaml_block, key):
                    if not parsed.ok or not source_id:
                        continue
                    _note_evolution_type(
                        parsed, rel, kind, source_id, refines_successors, evolution_type_issues
                    )
                    # Retraction bookkeeping. An edge authored in the entry's
                    # OWN yaml is declared every bit as much as a sidecar one,
                    # and the reader honours a `retracts:` that names it (see
                    # retrieval.entry_link_sidecars' retracted_* exports).
                    # Recording only the sidecar half made every such retract
                    # report `dangling-retract`. Latent rather than observed -
                    # this corpus carries no entry-YAML retract today, and its
                    # issue set is unchanged by this line - but the refusal
                    # reproduces on a two-file fixture and would have blocked
                    # every entry-YAML correction `apply_link_retract` writes.
                    # Identity matches the sidecar loop exactly: entry-level
                    # ignores the source ordinal, decision uses the 4-tuple.
                    if parsed.decision is None:
                        yaml_edge_identity: tuple = (kind, parsed.entry_id)
                    else:
                        yaml_edge_identity = (
                            kind, parsed.source_decision or "", parsed.entry_id, parsed.decision
                        )
                    if parsed.decision is None:
                        declared_entry_edges.setdefault(source_id, set()).add(yaml_edge_identity)
                    else:
                        declared_decision_edges.setdefault(source_id, set()).add(yaml_edge_identity)
                    declared_edge_dates.setdefault((source_id, yaml_edge_identity), heading_ts[:10])
                    if parsed.decision is None and edge_list is not None:
                        edge_list.append((rel, source_id, parsed.entry_id))
                    if parsed.decision is not None or parsed.source_decision is not None:
                        entry_yaml_lifecycle_refs.append(
                            (rel, source_id, kind, parsed.raw, parsed.entry_id, parsed.decision, parsed.source_decision)
                        )
                    elif edge_list is not None:
                        entry_yaml_lifecycle_refs.append(
                            (rel, source_id, kind, parsed.raw, parsed.entry_id, parsed.decision, parsed.source_decision)
                        )

        if doc.layout not in {"per-user-day", "month-user"}:
            continue

        if doc.user is not None and (
            not SESSION_USER_SLUG_RE.match(doc.user) or doc.user in _RESERVED_SESSION_STEMS
        ):
            issues.append(LinkIssue(rel, "invalid-user-slug", f"filename slug '{doc.user}'"))

        match = _FILE_FRONTMATTER_RE.match(text)
        if not match:
            issues.append(
                LinkIssue(rel, "missing-frontmatter", "per-user file has no leading --- frontmatter block")
            )
            continue
        block = match.group(1)
        scalars = _parse_frontmatter_scalars(block)

        fm_user = scalars.get("user")
        if fm_user is not None and fm_user != doc.user:
            issues.append(LinkIssue(rel, "user-mismatch", f"frontmatter user '{fm_user}' != filename user '{doc.user}'"))
        fm_date = scalars.get("session_date")
        if fm_date is not None and fm_date != doc.session_date:
            issues.append(LinkIssue(rel, "date-mismatch", f"frontmatter session_date '{fm_date}' != directory date '{doc.session_date}'"))
        schema_version = scalars.get("schema_version")
        if schema_version is not None and schema_version not in _SUPPORTED_SCHEMA_VERSIONS:
            issues.append(LinkIssue(rel, "unsupported-schema-version", f"schema_version '{schema_version}'"))
        hash_id = scalars.get("hash_id")
        if not hash_id:
            issues.append(LinkIssue(rel, "missing-hash-id", "per-user file frontmatter has no hash_id"))
        else:
            if not hash_id.startswith("msm_"):
                issues.append(LinkIssue(rel, "malformed-hash-id", f"hash_id '{hash_id}' lacks the msm_ prefix"))
            hash_id_files.setdefault(hash_id, []).append(rel)

        for ref in _entry_level_ref_ids(block, "related_entries", rel, issues, surface=True):
            related_entry_refs.append((rel, ref))
        for ref in _RELATED_MEMORY_REF_RE.findall(_frontmatter_list_region(block, "related_memories")):
            related_memory_refs.append((rel, ref))

    for entry_id, files in sorted(entry_id_files.items()):
        if len(files) > 1:
            where = ", ".join(sorted(set(files)))
            issues.append(LinkIssue(files[0], "duplicate-entry-id", f"entry_id {entry_id} appears {len(files)}x ({where})"))
    for hash_id, files in sorted(hash_id_files.items()):
        if len(set(files)) > 1:
            issues.append(LinkIssue(sorted(files)[0], "duplicate-hash-id", f"hash_id {hash_id} in {', '.join(sorted(set(files)))}"))

    known_entries = set(entry_id_files)
    known_hashes = set(hash_id_files)

    # Decision-diagram sidecars: old flat and new month-grouped sidecar files.
    # Optional per ENTRY - an entry without a sidecar is never an issue. A block
    # keyed by `adr_id` instead is the ADR's structural diagram; see
    # `_validate_adr_diagram_block`. Coverage over ADRs is reported by ESR as a
    # backlog, not enforced here, so landing the mechanism cannot turn 38
    # unanswered ADRs into a red gate on the commit that introduces it.
    known_adrs = known_adr_ids(cwd)
    adr_head_entries = adr_head_entry_ids(cwd)
    diagram_docs = list(iter_diagram_sidecar_documents(sessions_dir))
    # ADR diagram review is append-only: older blocks remain historical evidence, while the
    # newest block for the concern is the current review tick. Without this selection, re-filing
    # a reviewed diagram under a new head date could never clear the old block's stale warning.
    latest_adr_review: dict[str, tuple[str, str, str, int]] = {}
    for diagram_doc in diagram_docs:
        if diagram_doc.malformed_reason:
            continue
        try:
            preflight_text = diagram_doc.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for block_index, block in enumerate(_ENTRY_TS_YAML_RE.finditer(preflight_text)):
            heading_ts, yaml_block = block.groups()
            adr_id = (_parse_frontmatter_scalars(yaml_block).get("adr_id") or "").strip()
            if not adr_id:
                continue
            key = (
                diagram_doc.diagram_date or "",
                heading_ts,
                diagram_doc.path.as_posix(),
                block_index,
            )
            if key > latest_adr_review.get(adr_id, ("", "", "", -1)):
                latest_adr_review[adr_id] = key

    for diagram_doc in diagram_docs:
        files_checked += 1
        diagram_path = diagram_doc.path
        try:
            rel = diagram_path.relative_to(root).as_posix()
        except ValueError:
            rel = diagram_path.as_posix()
        if diagram_doc.malformed_reason:
            issues.append(LinkIssue(rel, "malformed-diagram", diagram_doc.malformed_reason))
            continue
        file_date = diagram_doc.diagram_date or ""
        try:
            text = diagram_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(LinkIssue(rel, "unreadable", str(exc)))
            continue
        blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
        if not blocks:
            issues.append(
                LinkIssue(rel, "malformed-diagram", "no '## <timestamp> - <title>' + ```yaml entry_id block found")
            )
            continue
        for index, block in enumerate(blocks):
            heading_ts, yaml_block = block.groups()
            section_end = blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
            # A diagram block keys on `entry_id` (a session entry's reasoning
            # diagram) OR `adr_id` (the shape of a concern, drawn once and kept).
            # The two families share this file and this grammar and nothing else,
            # so the adr branch validates its own rules and returns.
            adr_scalars = _parse_frontmatter_scalars(yaml_block)
            adr_id = (adr_scalars.get("adr_id") or "").strip()
            if adr_id:
                review_key = (file_date, heading_ts, diagram_path.as_posix(), index)
                issues.extend(
                    _validate_adr_diagram_block(
                        rel,
                        heading_ts,
                        yaml_block,
                        text[block.end():section_end],
                        adr_id=adr_id,
                        file_date=file_date,
                        known_adrs=known_adrs,
                        known_entries=known_entries,
                        entry_decision_ordinals=entry_decision_ordinals,
                        adr_head_entries=adr_head_entries,
                        entry_timestamps=entry_timestamps,
                        is_latest_review=review_key == latest_adr_review.get(adr_id),
                    )
                )
                continue
            entry_id_match = _ENTRY_ID_RE.search(yaml_block)
            if not entry_id_match:
                issues.append(LinkIssue(rel, "malformed-diagram", f"diagram block at '{heading_ts}' has no entry_id"))
                continue
            entry_id = entry_id_match.group(1)
            if entry_id not in known_entries:
                issues.append(LinkIssue(rel, "orphan-diagram", f"entry_id -> {entry_id} (no such entry_id)"))
            entry_date = entry_timestamps.get(entry_id, "")[:10]
            if entry_date and entry_date != file_date:
                issues.append(
                    LinkIssue(
                        rel,
                        "diagram-date-mismatch",
                        f"entry_id {entry_id} was logged on {entry_date}, but diagram is filed under {file_date}",
                    )
                )
            section_text = text[block.end():section_end]
            fence_lines = [line.strip() for line in section_text.splitlines() if line.strip().startswith("```")]
            mermaid_opens = sum(1 for line in fence_lines if line.startswith("```mermaid"))
            if mermaid_opens == 0:
                issues.append(LinkIssue(rel, "malformed-diagram", f"diagram block for {entry_id} has no ```mermaid block"))
            elif len(fence_lines) % 2 != 0:
                issues.append(LinkIssue(rel, "malformed-diagram", f"diagram block for {entry_id} has an unbalanced code fence"))

    # An ADR anchored behind its own live chain: a later decision already moved the concern and
    # the record still states the older position. Warning, not a gate - same reason as the diagram
    # coverage above, a rule that reddens existing records on its own landing commit cannot land.
    for adr_id, head, newest in stale_adr_anchors(cwd):
        issues.append(
            LinkIssue(
                f".memory-seed/decisions/{adr_id}.md",
                "stale-adr-anchor",
                f"rests on {head}, but {newest} is a later live decision in its own chain - the "
                "concern has moved, so the summary owes a regeneration synthesised from every "
                "live member",
                severity="warning",
            )
        )

    # Topic sidecars (sessions/topics/...): controlled-vocabulary slugs
    # attributed to an entry AFTER it was written, because append-only forbids
    # reopening the entry to add them. Modelled on the diagram family - a topic
    # is a per-entry attribute, so none of the link contract (forward-only,
    # chronology, block identity) applies. What DOES apply is the vocabulary:
    # a slug outside topics.yaml is an error, exactly as it is at write time,
    # and an inferred topic that merely restates one the author already wrote
    # is redundant rather than wrong, so it warns.
    topic_docs = list(iter_topic_sidecar_documents(sessions_dir))
    topic_index = None
    # Whether the vocabulary declares axes AT ALL. The shape rule below is armed
    # by this and by nothing else: a schema_version 1 vocabulary, or another
    # project's that never adopted the two-axis model, declares none, so the
    # rule stays dormant and `links check` behaves exactly as it did before.
    # Fail-open on undeclared, matching every other reader of this file.
    topic_axes_declared = False
    if topic_docs:
        try:
            from .topics import load_topic_index

            topic_index = load_topic_index(root)
            topic_resolution = topic_index.resolution() or {}
            topic_axes_declared = any(topic_index.axis_of(record.slug) for record in topic_index.topics)
        except Exception:  # noqa: BLE001 - a missing/broken vocabulary must not crash the check
            topic_resolution = {}
            topic_index = None
            topic_axes_declared = False
    for topic_doc in topic_docs:
        files_checked += 1
        try:
            rel = topic_doc.path.relative_to(root).as_posix()
        except ValueError:
            rel = topic_doc.path.as_posix()
        if topic_doc.malformed_reason:
            issues.append(LinkIssue(rel, "malformed-topic-sidecar", topic_doc.malformed_reason))
            continue
        file_date = topic_doc.topic_date or ""
        try:
            text = topic_doc.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(LinkIssue(rel, "unreadable", str(exc)))
            continue
        blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
        if not blocks:
            issues.append(
                LinkIssue(rel, "malformed-topic-sidecar", "no '## <timestamp> - <title>' + ```yaml entry_id block found")
            )
            continue
        # Block identity is (entry_id, heading timestamp), NOT entry_id alone -
        # the same shape the link family uses. A second block for an entry is a
        # RE-ATTRIBUTION, which append-only makes the only way to correct a
        # topic list at all: the newest block wins and the older one stays
        # readable as what was previously believed. Two blocks for one entry at
        # the SAME timestamp in one file is still an error - that is a bad merge
        # or a transcription slip, and choosing between them would be arbitrary.
        seen_topic_blocks: set[tuple[str, str]] = set()
        for _heading_ts, yaml_block in (block.groups() for block in blocks):
            entry_id_match = _ENTRY_ID_RE.search(yaml_block)
            if not entry_id_match:
                issues.append(LinkIssue(rel, "malformed-topic-sidecar", "topic block has no entry_id"))
                continue
            entry_id = entry_id_match.group(1)
            if entry_id not in known_entries:
                issues.append(LinkIssue(rel, "orphan-topic-sidecar", f"entry_id -> {entry_id} (no such entry_id)"))
                continue
            if (entry_id, _heading_ts) in seen_topic_blocks:
                issues.append(
                    LinkIssue(
                        rel,
                        "duplicate-topic-block",
                        f"{entry_id} has two topic blocks at {_heading_ts or '(unknown time)'} in one "
                        "file; re-attribute under a later heading so precedence is unambiguous",
                    )
                )
            seen_topic_blocks.add((entry_id, _heading_ts))
            entry_date = entry_timestamps.get(entry_id, "")[:10]
            if entry_date and entry_date != file_date:
                issues.append(
                    LinkIssue(
                        rel,
                        "topic-sidecar-date-mismatch",
                        f"entry_id {entry_id} was logged on {entry_date}, but topics are filed under {file_date}",
                    )
                )
            tokens: list[str] = []
            for line in _frontmatter_list_region(yaml_block, "topics").splitlines():
                stripped = line.strip()
                if not stripped.startswith("-"):
                    continue
                token = stripped[1:].strip().strip("'\"")
                if token:
                    tokens.append(token)
            if not tokens:
                issues.append(LinkIssue(rel, "malformed-topic-sidecar", f"topic block for {entry_id} lists no topics"))
                continue
            if len(set(tokens)) != len(tokens):
                issues.append(LinkIssue(rel, "malformed-topic-sidecar", f"{entry_id} repeats a topic slug"))
            # Group by the decision each topic names; None is the entry itself.
            slugs: list[str] = []
            by_decision: dict[str | None, list[str]] = {}
            for token in tokens:
                slug, ordinal, well_formed = _parse_topic_slug(token)
                if not well_formed:
                    issues.append(
                        LinkIssue(
                            rel,
                            "malformed-topic-ref",
                            f"{entry_id} -> '{token}' is not '<slug>' or '<slug>:dN'",
                        )
                    )
                    continue
                if ordinal is not None and ordinal not in entry_decision_ordinals.get(entry_id, set()):
                    issues.append(
                        LinkIssue(
                            rel,
                            "dangling-topic-decision",
                            f"{entry_id} -> '{token}' names {ordinal}, which that entry does not record",
                        )
                    )
                    continue
                slugs.append(slug)
                by_decision.setdefault(ordinal, []).append(slug)
            # The cap is per DECISION, and the rolled-up entry union is uncapped:
            # a six-decision entry legitimately spans more ground than a
            # one-decision one. Bare entry-level topics keep the per-entry
            # ceiling, since for them the entry IS the unit being labelled.
            for ordinal, group in sorted(by_decision.items(), key=lambda kv: kv[0] or ""):
                ceiling = MAX_INFERRED_TOPICS if ordinal is None else MAX_TOPICS_PER_DECISION
                if len(group) > ceiling:
                    subject = entry_id if ordinal is None else f"{entry_id}:{ordinal}"
                    issues.append(
                        LinkIssue(
                            rel,
                            "topic-sidecar-overreach",
                            f"{subject} carries {len(group)} topics; at most {ceiling} - "
                            "a label that fits everything distinguishes nothing",
                        )
                    )
                # SHAPE, not just count. The ceiling above cannot tell three
                # activities and no area from a well-formed one-of-each; a
                # declared `axis:` can. Scoped to DECISION-KEYED groups only:
                # an entry legitimately spans several areas - 177 of 453 live
                # entries do - but a decision is one act of work, so only there
                # is "one area" a real invariant. That is the same asymmetry the
                # ceiling above already draws between bare and keyed groups, and
                # it is what keeps this a write-time rule rather than a
                # retroactive verdict on the corpus.
                if ordinal is None or not topic_axes_declared or topic_index is None:
                    continue
                subject = f"{entry_id}:{ordinal}"
                # An unknown slug is already reported once below; judging it
                # here too would spend two errors on one typo.
                canonical = [topic_resolution[slug] for slug in group if slug in topic_resolution]
                axes = [topic_index.axis_of(slug) for slug in canonical]
                areas = sorted({slug for slug, axis in zip(canonical, axes) if axis == "area"})
                if len(areas) > 1:
                    issues.append(
                        LinkIssue(
                            rel,
                            "topic-sidecar-multi-area",
                            f"{subject} carries {len(areas)} area topics ({', '.join(areas)}); at most one - "
                            "a decision that is genuinely about two areas is two decisions",
                        )
                    )
                # A slug whose axis is undeterminable never fails on its own -
                # only a group where NOTHING is determinable does. So an
                # axis-less slug sitting beside an area slug is fine, and the
                # failure is a property of the group rather than of any member.
                if canonical and not any(axes):
                    issues.append(
                        LinkIssue(
                            rel,
                            "topic-sidecar-no-axis",
                            f"{subject} represents neither axis ({', '.join(sorted(canonical))}); a decision "
                            "needs at least one of area (what it is about) or activity (what kind of work)",
                        )
                    )
            for slug in slugs:
                if topic_resolution and slug not in topic_resolution:
                    issues.append(
                        LinkIssue(
                            rel,
                            "unknown-topic-slug",
                            f"{entry_id} -> '{slug}' is not a canonical slug or alias in topics.yaml",
                        )
                    )
                elif topic_resolution and topic_resolution[slug] != slug:
                    issues.append(
                        LinkIssue(
                            rel,
                            "non-canonical-topic-slug",
                            f"{entry_id} -> '{slug}' is an alias; store the canonical "
                            f"'{topic_resolution[slug]}' so one topic has one spelling",
                        )
                    )
            # Only BARE slugs can restate the author. A decision-keyed slug that
            # names a topic the author already wrote at entry level is
            # ENRICHMENT, not redundancy: it adds the per-decision attribution
            # the author never recorded, which is the whole point of keying.
            authored = entry_authored_topics.get(entry_id, set())
            restated = sorted(set(by_decision.get(None, ())) & authored)
            if restated:
                issues.append(
                    LinkIssue(
                        rel,
                        "topic-already-authored",
                        f"{entry_id} already carries {', '.join(restated)} in its own YAML; "
                        "an inferred topic adds nothing there",
                        "warning",
                    )
                )

    # Lifecycle-edge link sidecars (sessions/links/...): replaces/evolves/
    # related edges authored after an entry, keyed to the SOURCE (newer) entry.
    # Optional throughout. Edges fold into the SAME dangling + forward-only
    # checks as entry-YAML edges, attributed to the source ENTRY's heading
    # timestamp (not the sidecar's authoring time), so "B replaces A" is legal
    # iff A predates B no matter when the sidecar was written. Dangling checks
    # run inline here because the replaces/evolves dangling passes above have
    # already executed; the forward-only guard runs last and sees these edges.
    # `sidecar-unclassified-stub` is decided per ENTRY, not per block. Append-only
    # forbids editing a stub to record its own resolution, so the answer always
    # arrives as a LATER sibling block - which meant emitting the warning inline
    # made it permanent. Every verdict written beside a stub still left it reading
    # "still requires lifecycle classification" (71 of them in this corpus, and a
    # swarm's whole output would have been invisible). Collected here and resolved
    # once every block is read, on the later-and-more-specific precedence
    # `edge_status` already uses.
    pending_stub_warnings: list[tuple[str, int, str, str]] = []
    stub_resolutions: dict[str, list[tuple[str, int]]] = {}

    for link_doc in iter_link_sidecar_documents(sessions_dir):
        files_checked += 1
        link_path = link_doc.path
        try:
            rel = link_path.relative_to(root).as_posix()
        except ValueError:
            rel = link_path.as_posix()
        if link_doc.malformed_reason:
            issues.append(LinkIssue(rel, "malformed-link-sidecar", link_doc.malformed_reason))
            continue
        file_date = link_doc.link_date or ""
        try:
            text = link_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(LinkIssue(rel, "unreadable", str(exc)))
            continue
        blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
        if not blocks:
            issues.append(
                LinkIssue(rel, "malformed-link-sidecar", "no '## <timestamp> - <title>' + ```yaml entry_id block found")
            )
            continue
        for block_index, block in enumerate(blocks):
            heading_ts, yaml_block = block.groups()
            entry_id_match = _ENTRY_ID_RE.search(yaml_block)
            if not entry_id_match:
                issues.append(LinkIssue(rel, "malformed-link-sidecar", f"link block at '{heading_ts}' has no entry_id"))
                continue
            entry_id = entry_id_match.group(1)
            scalars = _parse_frontmatter_scalars(yaml_block)
            # A stub resolves two ways: edges were found, or someone looked and
            # found none. Only the first used to be expressible, so clearing the
            # warning meant inventing an edge or deleting the block — and
            # deleting it destroys the evidence that anyone looked. `edge_status`
            # gives the second answer a spelling; it governs when both are
            # present, being the later and more specific statement.
            edge_status = scalars.get("edge_status", "").strip().lower()
            if edge_status:
                if edge_status not in _LINK_SIDECAR_EDGE_STATUSES:
                    issues.append(
                        LinkIssue(
                            rel,
                            "malformed-link-sidecar",
                            f"entry_id {entry_id} has unknown edge_status '{edge_status}' "
                            f"(expected one of: {', '.join(sorted(_LINK_SIDECAR_EDGE_STATUSES))})",
                        )
                    )
                elif edge_status == "unavailable":
                    # Looked, could not determine - still unresolved.
                    pending_stub_warnings.append((heading_ts, block_index, rel, entry_id))
                elif edge_status == "not_applicable":
                    # Looked, found nothing to link - a resolution.
                    stub_resolutions.setdefault(entry_id, []).append((heading_ts, block_index))
            elif scalars.get("classify_pending", "").lower() == "true":
                pending_stub_warnings.append((heading_ts, block_index, rel, entry_id))
            elif any(
                _frontmatter_list_refs(yaml_block, kind)
                for kind in ("replaces", "supersedes", "evolves", "related_entries")
            ):
                # A block that authors an edge answers the stub beside it.
                stub_resolutions.setdefault(entry_id, []).append((heading_ts, block_index))
            if entry_id not in known_entries:
                issues.append(LinkIssue(rel, "orphan-link-sidecar", f"entry_id -> {entry_id} (no such entry_id)"))
            entry_date = entry_timestamps.get(entry_id, "")[:10]
            if entry_date and entry_date != file_date:
                issues.append(
                    LinkIssue(
                        rel,
                        "link-sidecar-date-mismatch",
                        f"entry_id {entry_id} was logged on {entry_date}, but link sidecar is filed under {file_date}",
                    )
                )
            # Parsed per authored item, not scraped from the region text: a
            # malformed ref must surface, never be reinterpreted as whatever
            # id it happens to contain. "supersedes" is the legacy key for
            # "replaces" (renamed 2026-07-24); both feed the same edge list.
            for kind, edge_list in (
                ("replaces", replaces_edges),
                ("supersedes", replaces_edges),
                ("evolves", evolves_edges),
            ):
                for parsed in _frontmatter_list_refs(yaml_block, kind):
                    if not parsed.ok:
                        issues.append(
                            LinkIssue(rel, "malformed-link-ref", f"{kind} -> {parsed.raw!r}: {parsed.reason}")
                        )
                        continue
                    _note_evolution_type(
                        parsed,
                        rel,
                        "replaces" if kind == "supersedes" else kind,
                        entry_id,
                        refines_successors,
                        evolution_type_issues,
                    )
                    if parsed.entry_id not in known_entries:
                        issues.append(
                            LinkIssue(rel, f"dangling-{kind}", f"{kind} -> {parsed.entry_id} (no such entry_id)")
                        )
                        continue
                    source_kinds = entry_record_kinds.get(entry_id, {})
                    source_kind = (
                        source_kinds.get(parsed.source_decision)
                        if parsed.source_decision is not None
                        else next(iter(source_kinds.values()), None) if len(source_kinds) == 1 else None
                    )
                    target_kinds = entry_record_kinds.get(parsed.entry_id, {})
                    target_kind = (
                        target_kinds.get(parsed.decision)
                        if parsed.decision is not None
                        else next(iter(target_kinds.values()), None) if len(target_kinds) == 1 else None
                    )
                    if source_kind == "documentation" or target_kind == "documentation":
                        issues.append(
                            LinkIssue(
                                rel,
                                "documentation-lifecycle-edge",
                                f"{kind} -> {parsed.raw}: Documentation records may use related links only",
                            )
                        )
                        continue
                    # Arrow source prefix (`dM -> <ref>`): the named decision
                    # must exist on the BLOCK's entry - the sidecar author is
                    # claiming which of that entry's decisions drives the edge.
                    if parsed.source_decision is not None and parsed.source_decision not in entry_decision_ordinals.get(
                        entry_id, set()
                    ):
                        issues.append(
                            LinkIssue(
                                rel,
                                "dangling-source-decision",
                                f"{kind} -> {parsed.raw}: {entry_id} has no {parsed.source_decision} "
                                "to author this edge from",
                            )
                        )
                        continue
                    canonical_kind = "replaces" if kind in ("replaces", "supersedes") else "evolves"
                    if parsed.decision is None:
                        edge_list.append((rel, entry_id, parsed.entry_id))
                        declared_entry_edges.setdefault(entry_id, set()).add((canonical_kind, parsed.entry_id))
                        declared_edge_dates.setdefault((entry_id, (canonical_kind, parsed.entry_id)), file_date)
                        continue
                    # Decision-level ref. Validated here but deliberately NOT
                    # added to edge_list: "D2 of B replaces D1 of A" does not
                    # license "B replaces A", so decision edges stay a
                    # distinct set rather than being projected up to entries.
                    if parsed.entry_id == entry_id:
                        issues.append(
                            LinkIssue(
                                rel,
                                "intra-entry-decision-ref",
                                f"{kind} -> {parsed.raw}: both ends are in the same entry; "
                                "decisions of one entry are contemporaneous, so there is no order to record",
                            )
                        )
                        continue
                    ordinals = entry_decision_ordinals.get(parsed.entry_id, set())
                    if parsed.decision not in ordinals:
                        issues.append(
                            LinkIssue(
                                rel,
                                "dangling-decision-ref",
                                f"{kind} -> {parsed.raw}: {parsed.entry_id} has no {parsed.decision}",
                            )
                        )
                        continue
                    decision_edges.append((rel, entry_id, parsed.entry_id, parsed.decision))
                    _dec_id = (canonical_kind, parsed.source_decision or "", parsed.entry_id, parsed.decision)
                    declared_decision_edges.setdefault(entry_id, set()).add(_dec_id)
                    declared_edge_dates.setdefault((entry_id, _dec_id), file_date)
            # related_entries in a sidecar may carry `:dN` since 2026-07-25
            # (decision-level related). A bare ref gets the dangling check it
            # always had; a decision ref gets the same validation as a
            # lifecycle decision ref (arrow source, intra-entry, dangling
            # ordinal) and folds into decision_edges with no entry-level
            # projection. Related is allowed decision-level, never mandated.
            for parsed in _frontmatter_list_refs(yaml_block, "related_entries"):
                if not parsed.ok:
                    continue  # skip, as the prior entry-level scan did
                if parsed.entry_id not in known_entries:
                    issues.append(LinkIssue(rel, "dangling-related-entry", f"related_entries -> {parsed.entry_id} (no such entry_id)"))
                    continue
                if parsed.source_decision is not None and parsed.source_decision not in entry_decision_ordinals.get(entry_id, set()):
                    issues.append(LinkIssue(rel, "dangling-source-decision", f"related -> {parsed.raw}: {entry_id} has no {parsed.source_decision} to author this edge from"))
                    continue
                if parsed.decision is None:
                    declared_entry_edges.setdefault(entry_id, set()).add(("related", parsed.entry_id))
                    declared_edge_dates.setdefault((entry_id, ("related", parsed.entry_id)), file_date)
                    continue  # bare related: valid, stays entry-level
                if parsed.entry_id == entry_id:
                    issues.append(LinkIssue(rel, "intra-entry-decision-ref", f"related -> {parsed.raw}: both ends are in the same entry; decisions of one entry are contemporaneous, so there is no order to record"))
                    continue
                if parsed.decision not in entry_decision_ordinals.get(parsed.entry_id, set()):
                    issues.append(LinkIssue(rel, "dangling-decision-ref", f"related -> {parsed.raw}: {parsed.entry_id} has no {parsed.decision}"))
                    continue
                decision_edges.append((rel, entry_id, parsed.entry_id, parsed.decision))
                _rel_dec_id = ("related", parsed.source_decision or "", parsed.entry_id, parsed.decision)
                declared_decision_edges.setdefault(entry_id, set()).add(_rel_dec_id)
                declared_edge_dates.setdefault((entry_id, _rel_dec_id), file_date)
            # `retracts:` items (append-only edge removal). Malformed items error
            # here; well-formed ones are validated against the declared set after
            # the file loop, when every declaration and its date is known.
            for _line in _frontmatter_list_region(yaml_block, "retracts").splitlines():
                _item = _line.strip()
                if not _item.startswith("- "):
                    continue
                _retract = _parse_retract(_item[2:])
                if not _retract.ok:
                    issues.append(LinkIssue(rel, "malformed-retract", f"retracts -> {_retract.raw!r}: {_retract.reason}"))
                    continue
                retract_refs.append((rel, file_date, entry_id, _retract))

    # A stub survives only when NO later block for its entry resolved it. Later
    # is (heading timestamp, block index) - the same ordering the readers use, so
    # a resolution written before the stub (an older classification, then a fresh
    # audit asking again) correctly leaves the stub standing.
    for heading_ts, block_index, rel, entry_id in pending_stub_warnings:
        if any(key > (heading_ts, block_index) for key in stub_resolutions.get(entry_id, ())):
            continue
        issues.append(
            LinkIssue(
                rel,
                "sidecar-unclassified-stub",
                f"entry_id {entry_id} still requires lifecycle classification",
                severity="warning",
            )
        )

    # Validate append-only retractions now that every declaration and its date
    # is known. A retract must name an edge the corpus actually declared for
    # this entry (else it removes nothing and the author is confused), and it
    # cannot pre-date the edge it retracts (forward-only, like every other
    # lifecycle statement). Identity matches the reader's: entry-level ignores
    # the source ordinal, decision uses the exact 4-tuple.
    for rel, file_date, entry_id, retract in retract_refs:
        ref = retract.ref
        if ref is None:
            continue
        if ref.decision is None:
            identity: tuple = (retract.kind, ref.entry_id)
            declared = declared_entry_edges.get(entry_id, set())
        else:
            identity = (retract.kind, ref.source_decision or "", ref.entry_id, ref.decision)
            declared = declared_decision_edges.get(entry_id, set())
        if identity not in declared:
            issues.append(
                LinkIssue(
                    rel,
                    "dangling-retract",
                    f"retracts -> {retract.raw}: {entry_id} never declared a {retract.kind} edge to "
                    f"{ref.entry_id}{':' + ref.decision if ref.decision else ''} - nothing to retract",
                )
            )
            continue
        declared_date = declared_edge_dates.get((entry_id, identity), "")
        if declared_date and file_date and file_date < declared_date:
            issues.append(
                LinkIssue(
                    rel,
                    "retract-before-declaration",
                    f"retracts -> {retract.raw}: filed {file_date} but the edge was first declared {declared_date}; "
                    "a retraction cannot pre-date the edge it removes",
                )
            )
    for rel, ref in related_entry_refs:
        if ref not in known_entries:
            issues.append(LinkIssue(rel, "dangling-related-entry", f"related_entries -> {ref} (no such entry_id)"))
    for rel, ref in related_memory_refs:
        if ref not in known_hashes:
            issues.append(LinkIssue(rel, "dangling-related-memory", f"related_memories -> {ref} (no such hash_id)"))
    for rel, ref in replaces_refs:
        if ref not in known_entries:
            issues.append(LinkIssue(rel, "dangling-replaces", f"replaces -> {ref} (no such entry_id)"))
    for rel, ref in evolves_refs:
        if ref not in known_entries:
            issues.append(LinkIssue(rel, "dangling-evolves", f"evolves -> {ref} (no such entry_id)"))

    # commits: entries store full 40-character SHAs (validation stays
    # unambiguous; display may shorten). Existence is checked only when a .git
    # directory is present at the runtime root AND git itself answers - the
    # package works outside git repos, so absence skips, never fails.
    if commit_refs:
        git_present = (root / ".git").exists()
        # A shallow clone (CI checkouts default to depth 1) genuinely lacks
        # historical commits, so "no such commit" cannot be distinguished from
        # "outside the fetched window". Absence of evidence is not evidence of
        # absence there - skip unknown-commit validation rather than raise
        # false integrity errors. Malformed-hash checks still run.
        if git_present:
            code, shallow = _git_text(root, ("rev-parse", "--is-shallow-repository"))
            if code == 0 and shallow.strip() == "true":
                git_present = False
        commit_known: dict[str, bool | None] = {}
        for rel_path, token in commit_refs:
            if not _FULL_COMMIT_SHA_RE.match(token):
                issues.append(
                    LinkIssue(rel_path, "malformed-commit-hash", f"commits -> {token} (full 40-character lowercase SHA required)")
                )
                continue
            if not git_present:
                continue
            if token not in commit_known:
                commit_known[token] = _commit_exists(root, token)
            if commit_known[token] is False:
                issues.append(LinkIssue(rel_path, "unknown-commit", f"commits -> {token} (no such commit in this repository)"))

    # Forward-only guard: replaces/evolves may only point at entries that
    # already existed when the referencing entry was written. Acyclicity of
    # each lifecycle graph depends on this holding, so violations are errors,
    # not warnings. Refs without a resolvable source or target timestamp fall
    # through to the dangling check above rather than failing here. The two
    # edge kinds are guarded independently - an evolves + replaces pair
    # between the same two entries is legal, and cycles are checked within
    # each kind, never across kinds.
    def _forward_only_guard(
        edges: list[tuple[str, str, str]],
        field: str,
        self_message: str,
        cycle_noun: str,
    ) -> None:
        adjacency: dict[str, set[str]] = {}
        edge_file: dict[str, str] = {}
        for rel_path, source_id, ref in edges:
            edge_file.setdefault(source_id, rel_path)
            if ref == source_id:
                issues.append(LinkIssue(rel_path, f"self-{field}", f"{field} -> {ref} ({self_message})"))
                continue
            source_ts = entry_timestamps.get(source_id)
            target_ts = entry_timestamps.get(ref)
            if source_ts and target_ts and target_ts > source_ts:
                issues.append(
                    LinkIssue(
                        rel_path,
                        f"{field}-postdates",
                        f"{field} -> {ref} ({target_ts}) postdates the referencing entry {source_id} ({source_ts})",
                    )
                )
            if ref in known_entries:
                adjacency.setdefault(source_id, set()).add(ref)

        # Cycle guard: the postdates check leaves same-minute entries
        # unordered, so a cycle is still constructible there; a DFS closes
        # that residual hole.
        state: dict[str, int] = {}  # absent=unvisited, 1=in-stack, 2=done
        for start in sorted(adjacency):
            if state.get(start):
                continue
            stack: list[tuple[str, Iterator[str]]] = [(start, iter(sorted(adjacency.get(start, ()))))]
            state[start] = 1
            path = [start]
            while stack:
                node, neighbours = stack[-1]
                advanced = False
                for neighbour in neighbours:
                    if state.get(neighbour) == 1:
                        cycle = " -> ".join(path[path.index(neighbour):] + [neighbour])
                        issues.append(
                            LinkIssue(edge_file.get(neighbour, ""), f"{field}-cycle", f"{cycle_noun} cycle: {cycle}")
                        )
                        continue
                    if state.get(neighbour) == 2:
                        continue
                    state[neighbour] = 1
                    path.append(neighbour)
                    stack.append((neighbour, iter(sorted(adjacency.get(neighbour, ())))))
                    advanced = True
                    break
                if not advanced:
                    state[node] = 2
                    path.pop()
                    stack.pop()

    _forward_only_guard(replaces_edges, "replaces", "entry replaces itself", "supersession")
    _forward_only_guard(evolves_edges, "evolves", "entry evolves itself", "evolution")

    # An unrecognised type, or a type on a kind that has none. ERROR rather than
    # advisory: unlike the granularity mandate this is not a fact that was
    # unrecoverably omitted, it is a word nobody can act on, and `retracts:`
    # gives an append-only route to replace the edge with a well-formed one.
    for rel_path, kind, raw, word in evolution_type_issues:
        if kind == "evolves":
            detail = f"'{word}' is not an evolution type; use {' or '.join(EVOLUTION_TYPES)}"
        else:
            detail = (
                f"'{word}' names a kind of evolution, so it cannot ride on a {kind} edge"
            )
        issues.append(LinkIssue(rel_path, "unknown-evolution-type", f"{kind} -> {raw}: {detail}"))

    # At most one `refines` successor per decision. This is the whole point of
    # the type: `refines` is the spine and must stay a line, while `builds-on` is
    # unbounded by design. Enforced as an ERROR because it is satisfiable -
    # `retracts:` downgrades the loser to `builds-on` in a new block, without
    # editing the published one. `session append` refuses the same thing at write
    # time, but two branches can each author a `refines` with neither refused, so
    # this is the primary surface rather than the backstop.
    for (target_id, target_ordinal), claims in sorted(refines_successors.items()):
        if len(claims) < 2:
            continue
        listed = "; ".join(f"{source_id} ({raw})" for _, source_id, raw in sorted(claims))
        for rel_path, _, _ in claims:
            issues.append(
                LinkIssue(
                    rel_path,
                    "multiple-refines-successors",
                    f"{target_id}:{target_ordinal} is refined by {len(claims)} decisions - {listed}. "
                    "A decision has at most one next form; retract all but one and re-author them "
                    "as builds-on",
                )
            )

    # One-link-per-chain (JNL 2026-08-09), retrospective surface: a decision
    # that evolves two targets where one is a chain-ancestor of the other
    # restates history the chain already carries - within one chain, an entry
    # links its evolution once, at the head. WARNING on published history (the
    # corpus predates the rule and append-only makes the shapes permanent);
    # `session append` refuses the same shape hard - the two-tier pattern.
    try:
        from .retrieval import augment_chunks_with_link_sidecars
        from .semantic_cache import build_refines_spine, extract_memory_chunks

        chain_chunks = (
            snapshot.chunks("entry", "augmented") if snapshot is not None
            else augment_chunks_with_link_sidecars(extract_memory_chunks(cwd, granularity="entry"), cwd)
        )
        chain_spine = build_refines_spine(chain_chunks)
    except Exception:
        chain_chunks, chain_spine = [], None
    if chain_spine is not None:
        for chunk in chain_chunks:
            if not chunk.entry_id:
                continue
            grouped: dict[str, dict[tuple[str, str], str]] = {}
            for edge in chunk.decision_edges:
                if not edge or edge[0] != "evolves" or len(edge) < 3:
                    continue
                source_ordinal = edge[1] or ""
                target_ordinal = edge[3] if len(edge) > 3 else ""
                decision_key = chain_spine.key(edge[2], target_ordinal or None)
                raw = f"{edge[2]}:{target_ordinal}" if target_ordinal else edge[2]
                grouped.setdefault(source_ordinal, {}).setdefault(decision_key, raw)
            for source_ordinal, targets in grouped.items():
                if len(targets) < 2:
                    continue
                unique = list(targets.items())
                for first in range(len(unique)):
                    key_a, raw_a = unique[first]
                    chain = chain_spine.chain_through(*key_a)
                    if not chain:
                        continue
                    chain_set = set(chain)
                    for second in range(first + 1, len(unique)):
                        key_b, raw_b = unique[second]
                        if key_b not in chain_set:
                            continue
                        source = f"{chunk.entry_id}:{source_ordinal}" if source_ordinal else chunk.entry_id
                        issues.append(
                            LinkIssue(
                                chunk.source_path,
                                "redundant-chain-edge",
                                f"{source} evolves both {raw_a} and {raw_b}, members of ONE chain - "
                                "the chain already carries that history; the edge belongs at the "
                                "head, the earlier member is `related` at most",
                                severity="warning",
                            )
                        )

        # The gate flip (JNL 2026-08-09, LAST step of the critical path): an
        # EFFECTIVE `evolves` edge without a type is an ERROR, with no cutoff -
        # the cutoff was explicitly rejected. Judged over the effective graph,
        # never over authored tokens: the backfill typed every live edge via
        # retract-and-retype, so the untyped originals still sitting in
        # published files are retracted and must not fire. It is satisfiable
        # corpus-wide for the same reason every hard link rule is - `retracts:`
        # plus a typed re-author closes any instance without editing a
        # published block. An entry-level target counts as typed when ANY typed
        # evolves decision edge covers that target.
        for chunk in chain_chunks:
            if not chunk.entry_id:
                continue
            typed_targets: set[str] = set()
            untyped_decision_edges: list[str] = []
            for edge in chunk.decision_edges:
                if not edge or edge[0] != "evolves" or len(edge) < 3:
                    continue
                edge_type = edge[4] if len(edge) > 4 else ""
                if edge_type:
                    typed_targets.add(edge[2])
                else:
                    target_ordinal = edge[3] if len(edge) > 3 else ""
                    untyped_decision_edges.append(
                        f"{edge[2]}:{target_ordinal}" if target_ordinal else edge[2]
                    )
            for raw in untyped_decision_edges:
                issues.append(
                    LinkIssue(
                        chunk.source_path,
                        "untyped-evolves",
                        f"{chunk.entry_id} evolves {raw} with no evolution type - every effective "
                        "evolves edge carries (refines) or (builds-on); retract the untyped edge "
                        "and re-author it typed in a new sidecar block",
                    )
                )
            for target in chunk.evolves:
                if target in typed_targets:
                    continue
                issues.append(
                    LinkIssue(
                        chunk.source_path,
                        "untyped-evolves",
                        f"{chunk.entry_id} evolves {target} with no evolution type - every effective "
                        "evolves edge carries (refines) or (builds-on); retract the untyped edge "
                        "and re-author it typed in a new sidecar block",
                    )
                )

    # Entry-yaml lifecycle refs validate here, mirroring the sidecar checks
    # exactly (dangling target, dangling ordinal, intra-entry, arrow source
    # ordinal); decision-targeting refs then join decision_edges so the
    # forward-only check below covers both sources. Bare refs already passed
    # through the entry-level dangling/forward-only guards above.
    for rel_path, source_id, kind, raw, target_id, ordinal, source_ordinal in entry_yaml_lifecycle_refs:
        if source_ordinal is not None and source_ordinal not in entry_decision_ordinals.get(source_id, set()):
            issues.append(
                LinkIssue(
                    rel_path,
                    "dangling-source-decision",
                    f"{kind} -> {raw}: {source_id} has no {source_ordinal} to author this edge from",
                )
            )
        if kind != "related":
            source_kinds = entry_record_kinds.get(source_id, {})
            source_kind = (
                source_kinds.get(source_ordinal)
                if source_ordinal is not None
                else next(iter(source_kinds.values()), None) if len(source_kinds) == 1 else None
            )
            target_kinds = entry_record_kinds.get(target_id, {})
            target_kind = (
                target_kinds.get(ordinal)
                if ordinal is not None
                else next(iter(target_kinds.values()), None) if len(target_kinds) == 1 else None
            )
            if source_kind == "documentation" or target_kind == "documentation":
                issues.append(
                    LinkIssue(
                        rel_path,
                        "documentation-lifecycle-edge",
                        f"{kind} -> {raw}: Documentation records may use related links only",
                    )
                )
                continue
        if ordinal is None:
            continue
        if target_id not in known_entries:
            issues.append(
                LinkIssue(rel_path, f"dangling-{kind}", f"{kind} -> {raw} (no such entry_id)")
            )
            continue
        if target_id == source_id:
            issues.append(
                LinkIssue(
                    rel_path,
                    "intra-entry-decision-ref",
                    f"{kind} -> {raw}: both ends are in the same entry; "
                    "decisions of one entry are contemporaneous, so there is no order to record",
                )
            )
            continue
        if ordinal not in entry_decision_ordinals.get(target_id, set()):
            issues.append(
                LinkIssue(
                    rel_path,
                    "dangling-decision-ref",
                    f"{kind} -> {raw}: {target_id} has no {ordinal}",
                )
            )
            continue
        decision_edges.append((rel_path, source_id, target_id, ordinal))

    # Granularity mandate advisories (JNL 2026-07-24: every replaces/evolves
    # names the decision on both ends). Warnings, never errors: published
    # entries are append-only, so an error here would be permanently
    # unsatisfiable. The cutoff sits after the last bare-authored entry of the
    # policy's landing day for the same reason - a warning nobody can act on
    # is noise, not lint. `session append` enforces the same rules as hard
    # errors, so post-cutoff entries only reach this state via hand edits.
    for rel_path, source_id, kind, raw, target_id, ordinal, source_ordinal in entry_yaml_lifecycle_refs:
        source_ts = entry_timestamps.get(source_id, "")
        if not source_ts or source_ts < DECISION_GRANULARITY_MANDATE_SINCE:
            continue
        target_ordinals = entry_decision_ordinals.get(target_id, set())
        # :d1 on a SINGLE-decision target is redundant on ANY kind (related
        # included): bare is canonical, :d1 denotes the same edge. Warning, not
        # an error - published entries are append-only.
        if ordinal is not None and len(target_ordinals) == 1:
            issues.append(
                LinkIssue(
                    rel_path,
                    "redundant-decision-ref",
                    f"{kind} -> {raw}: {target_id} has a single decision, so :{ordinal} adds "
                    f"nothing - the bare id denotes the same edge",
                    "warning",
                )
            )
        # The granularity MANDATE advisories below are lifecycle-only. Related
        # is allowed decision-level but never required to be (2026-07-25), so a
        # bare related ref to a multi-decision target is fine, not a gap.
        if kind == "related":
            continue
        # Bare ref to a MULTI-decision target: which one? Advisory only, since a
        # published entry cannot be restamped.
        if ordinal is None and len(target_ordinals) >= 2:
            listed = ",".join(sorted(target_ordinals, key=lambda o: int(o[1:])))
            issues.append(
                LinkIssue(
                    rel_path,
                    "unaddressed-target-decision",
                    f"{kind} -> {raw}: {target_id} has decisions ({listed}); the 2026-07-24 "
                    f"grammar names the one affected - use {target_id}:d1 style",
                    "warning",
                )
            )
        if source_ordinal is None and len(entry_decision_ordinals.get(source_id, set())) >= 2:
            issues.append(
                LinkIssue(
                    rel_path,
                    "unattributed-source-decision",
                    f"{kind} -> {raw}: {source_id} has multiple decisions; use 'dN -> {raw}' "
                    "to name which of its decisions authors this edge",
                    "warning",
                )
            )

    # Decision edges get the same forward-only check, resolving each end to its
    # ENTRY's heading timestamp - a decision carries no time of its own. Both
    # ends are guaranteed to be in different entries (intra-entry refs are
    # rejected above), so the two timestamps are always distinct entry
    # timestamps and this never faces a tie.
    for rel_path, source_id, target_id, ordinal in decision_edges:
        source_ts = entry_timestamps.get(source_id)
        target_ts = entry_timestamps.get(target_id)
        if source_ts and target_ts and target_ts > source_ts:
            issues.append(
                LinkIssue(
                    rel_path,
                    "decision-ref-postdates",
                    f"{target_id}:{ordinal} ({target_ts}) postdates the referencing entry {source_id} ({source_ts})",
                )
            )

    # Source references use the same continuity-aware resolver as retrieval. A
    # moved artifact therefore stays healthy when its alias is declared, while
    # a genuinely missing historical source is advisory: published entries are
    # append-only and must not be rewritten merely to repair navigation.
    from .retrieval import load_corpus

    source_chunks = (
        snapshot.chunks("entry", "augmented")
        if snapshot is not None
        else load_corpus(root, "entry")
    )
    for chunk in source_chunks:
        for source_ref in chunk.source_refs:
            if source_ref.status != "missing":
                continue
            issues.append(
                LinkIssue(
                    chunk.source_path,
                    "missing-entry-source",
                    f"{chunk.entry_id}: source '{source_ref.path}' cannot be resolved",
                    "warning",
                )
            )

    return LinksCheckResult(
        ok=not any(issue.severity == "error" for issue in issues),
        files_checked=files_checked,
        issues=issues,
    )


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class _SessionFileMutation:
    """Internal author receipt; never part of a public session result payload.

    ``None`` is an absent preimage, distinct from an existing empty file. The
    postimage is computed by the writer, not read back from a path another
    actor may have changed after the write. Creation and append each emit a
    receipt, so a transaction can verify the complete ownership chain.
    """

    path: Path
    preimage: bytes | None
    postimage: bytes
    created: bool


def _write_session_file(
    path: Path,
    content: str,
    *,
    preimage: bytes | None,
    observer: Callable[[_SessionFileMutation], None] | None = None,
) -> bool:
    postimage = normalize_text(content).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Exclusive creation cannot overwrite or claim a raced-in file.
        with (path.open("xb") if preimage is None else path.open("wb")) as stream:
            stream.write(postimage)
    except FileExistsError:
        return False
    if observer is not None:
        observer(_SessionFileMutation(path, preimage, postimage, preimage is None))
    return True


def _ensure_per_user_session_file(
    path: Path, date_str: str, user: str,
    *, _mutation_observer: Callable[[_SessionFileMutation], None] | None = None,
) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    hash_id = "msm_" + secrets.token_hex(16)
    _write_session_file(
        path,
        "\n".join(
            [
                "---",
                "schema_version: 2",
                f"session_date: {date_str}",
                f"hash_id: {hash_id}",
                f"user: {user}",
                f"created_at: {_utc_timestamp()}",
                "---",
                "",
            ]
        ),
        preimage=None,
        observer=_mutation_observer,
    )


def _multi_user_segment(workspace_root: Path | str, cwd: Path | str | None = None) -> str | None:
    """The active user's path segment, but only once the project has 2+ participants.

    A configured user alone isn't enough to fragment shared paths: per-user session files (and
    per-user home worktrees) exist to avoid concurrent-author conflicts, which isn't a concern until
    there is a second participant to conflict with.
    """
    user = resolve_active_user(cwd if cwd is not None else workspace_root)
    if user is None:
        return None
    if len(read_project_participants(Path(workspace_root))) < 2:
        return None
    return user


def session_target(
    cwd: Path | str = ".",
    date_str: str | None = None,
    explicit_user: str | None = None,
    create: bool = False,
    *,
    _mutation_observer: Callable[[_SessionFileMutation], None] | None = None,
) -> SessionTarget:
    runtime = resolve_runtime(cwd)
    if runtime.legacy:
        sessions_dir = runtime.memory_dir / "sessions"
    else:
        sessions_dir = runtime.workspace_root / MEMORY_DIR_NAME / "sessions"
    date_value = date_str or datetime.now().strftime("%Y-%m-%d")
    if not _valid_session_date(date_value):
        raise ValueError(f"Invalid session date: {date_value}")

    if explicit_user is not None:
        # An explicit --user override bypasses the participant gate (a
        # deliberate one-shot choice, e.g. testing migration by hand).
        user = resolve_active_user(cwd, explicit_user=explicit_user)
    else:
        user = _multi_user_segment(runtime.workspace_root, cwd)
    if user is None:
        path = _session_flat_path(sessions_dir, date_value)
        if create:
            _write_session_file(path, "", preimage=None, observer=_mutation_observer)
        return SessionTarget(path=path, session_date=date_value, user=None, layout="month-flat")

    path = session_path(sessions_dir, date_value, user)
    if create:
        _ensure_per_user_session_file(path, date_value, user, _mutation_observer=_mutation_observer)
    return SessionTarget(path=path, session_date=date_value, user=user, layout="month-user")


_USER_INITIALS_RE = re.compile(r"^user_initials:\s*(\S+)\s*$", re.MULTILINE)
_REORDER_HEADING_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+-\s*(.*)$")
_APPEND_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


def _known_entry_ids_and_timestamps(sessions_dir: Path) -> tuple[set[str], dict[str, str]]:
    """All entry ids in the corpus, plus id -> heading timestamp where the
    entry block is heading-anchored (refs to un-anchored ids skip the
    forward-only check, matching links check)."""
    known: set[str] = set()
    timestamps: dict[str, str] = {}
    for doc in iter_session_documents(sessions_dir):
        try:
            text = read_text_file(doc.path)
        except (OSError, UnicodeDecodeError):
            continue
        known.update(_ENTRY_ID_RE.findall(text))
        for heading_ts, yaml_block in _ENTRY_TS_YAML_RE.findall(text):
            id_match = _ENTRY_ID_RE.search(yaml_block)
            if id_match:
                timestamps.setdefault(id_match.group(1), heading_ts)
    return known, timestamps


@dataclass(frozen=True)
class SessionAppendResult:
    ok: bool
    path: Path | None = None
    entry_id: str | None = None
    timestamp: str | None = None
    issues: tuple[str, ...] = ()
    written: bool = False
    # The exact entry block a real call would append — heading, YAML, body.
    # Populated only on a passing dry run: that is the moment an agent needs to
    # SEE the final output before committing to the write; a real write already
    # confirms itself with id/path, and echoing the body back would just bloat
    # every payload with text the caller sent in.
    rendered: str | None = None
    # Semantic fields authored through the decision envelope live in their
    # respective sidecars.  A successful write returns the durable receipt;
    # a dry run additionally returns the exact sidecar blocks for inspection.
    sidecar_paths: tuple[Path, ...] = ()
    rendered_sidecars: dict[str, str] | None = None
    journal_path: Path | None = None


@dataclass(frozen=True)
class TopicAmendResult:
    """Receipt for an append-only decision-topic correction."""

    ok: bool
    path: Path | None = None
    entry_id: str | None = None
    decision: str | None = None
    timestamp: str | None = None
    issues: tuple[str, ...] = ()
    written: bool = False
    rendered: str | None = None


def amend_topic_sidecar(
    *,
    entry_id: str,
    decision: str,
    area: str,
    activities: Sequence[str],
    reason: str,
    cwd: str | Path = ".",
    timestamp: str | None = None,
    dry_run: bool = False,
) -> TopicAmendResult:
    """Append a corrected topic snapshot for one existing decision.

    Topic sidecars are state snapshots, so an amendment must restate every
    existing sibling attribution as well as the changed decision.  The entry's
    authored YAML is deliberately not consulted as amendment input: it is a
    separate provenance channel and remains historical evidence.
    """
    runtime = resolve_runtime(cwd)
    sessions_dir = runtime.memory_dir / "sessions"
    issues: list[str] = []
    entry_date = ""
    ordinals: set[str] = set()
    entry_timestamp = ""
    for doc in iter_session_documents(sessions_dir):
        try:
            text = doc.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
        for index, block in enumerate(blocks):
            found = _ENTRY_ID_RE.search(block.group(2))
            if not found or found.group(1) != entry_id:
                continue
            entry_date = doc.session_date
            entry_timestamp = block.group(1)
            body_end = blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
            ordinals = set(_entry_record_ordinals(text[block.end():body_end]))
            break
        if entry_date:
            break
    if not entry_date:
        issues.append(f"entry_id {entry_id!r} does not exist in a session log")
    if decision not in ordinals:
        available = ", ".join(sorted(ordinals, key=lambda item: int(item[1:]))) or "none"
        issues.append(f"decision {decision!r} is not recorded by {entry_id} (available: {available})")

    try:
        from .topics import load_topic_index

        topic_index = load_topic_index(runtime.workspace_root)
        resolution = topic_index.resolution()
    except Exception as exc:  # noqa: BLE001 - report the vocabulary failure with the amendment
        topic_index = None
        resolution = {}
        issues.append(f"cannot load topics.yaml: {exc}")
    if topic_index is not None and not topic_index.exists:
        issues.append("topics.yaml is required to amend decision topics")

    requested = [area, *activities]
    canonical: list[str] = []
    for slug in requested:
        resolved = resolution.get(slug)
        if resolved is None:
            issues.append(f"topic {slug!r} is not a canonical slug in topics.yaml")
        elif resolved != slug:
            issues.append(f"topic {slug!r} is an alias; use canonical slug {resolved!r}")
        elif resolved not in canonical:
            canonical.append(resolved)
    if not area:
        issues.append("area is required")
    if not activities:
        issues.append("at least one activity is required")
    if len(canonical) > MAX_TOPICS_PER_DECISION:
        issues.append(f"{decision} carries {len(canonical)} topics; at most {MAX_TOPICS_PER_DECISION}")
    if topic_index is not None and resolution:
        if area in resolution and topic_index.axis_of(area) != "area":
            issues.append(f"topic {area!r} is not an area topic")
        for activity in activities:
            if activity in resolution and topic_index.axis_of(activity) != "activity":
                issues.append(f"topic {activity!r} is not an activity topic")

    # Reuse the authoritative reader for precedence, then re-render its complete
    # current state.  This is what prevents a partial correction from silently
    # deleting unrelated decisions in the newest snapshot.
    from .retrieval import entry_topic_sidecars

    current = entry_topic_sidecars(runtime.workspace_root).get(entry_id, {})
    current_pairs = current.get("decision_topics", ())
    snapshot: dict[str, list[str]] = {}
    for ordinal, slug in current_pairs:
        snapshot.setdefault(ordinal, []).append(slug)
    snapshot[decision] = canonical
    if not any(snapshot.values()):
        issues.append("an amendment must leave at least one topic attribution")
    if topic_index is not None:
        for ordinal, slugs in snapshot.items():
            for slug in slugs:
                if resolution.get(slug) != slug:
                    issues.append(f"existing sidecar topic {slug!r} is not canonical; repair it before amending")
            if ordinal and len(slugs) > MAX_TOPICS_PER_DECISION:
                issues.append(f"existing {ordinal} snapshot exceeds {MAX_TOPICS_PER_DECISION} topics")

    latest_timestamp = entry_timestamp
    topics_dir = sessions_dir / "topics"
    if topics_dir.is_dir():
        for doc in iter_topic_sidecar_documents(sessions_dir):
            try:
                text = doc.path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for block in _ENTRY_TS_YAML_RE.finditer(text):
                found = _ENTRY_ID_RE.search(block.group(2))
                if found and found.group(1) == entry_id:
                    latest_timestamp = max(latest_timestamp, block.group(1))
    if timestamp is None:
        try:
            candidate = datetime.strptime(latest_timestamp, "%Y-%m-%d %H:%M") + timedelta(minutes=1)
            timestamp = candidate.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            issues.append(f"cannot derive a later timestamp from {latest_timestamp!r}")
            timestamp = ""
    if timestamp:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", timestamp):
            issues.append("timestamp must be YYYY-MM-DD HH:MM")
        elif timestamp[:10] != entry_date:
            issues.append(f"timestamp date must remain the entry date {entry_date}")
        elif timestamp <= latest_timestamp:
            issues.append(f"timestamp must be later than the current sidecar snapshot ({latest_timestamp})")
    if timestamp and timestamp[:10] == entry_date and timestamp[11:] == "00:00" and latest_timestamp.endswith("23:59"):
        issues.append("no later minute remains on the entry date for this amendment")
    if not reason.strip():
        issues.append("reason is required so the correction remains auditable")
    if issues:
        return TopicAmendResult(ok=False, entry_id=entry_id, decision=decision, issues=tuple(issues))

    buckets: dict[str, list[str]] = {"area": [], "activity": []}
    for ordinal, slugs in snapshot.items():
        for slug in slugs:
            axis = topic_index.axis_of(slug) if topic_index is not None else ""
            token = f"{slug}:{ordinal}" if ordinal else slug
            if axis in buckets:
                buckets[axis].append(token)
            else:
                issues.append(f"topic {slug!r} has no declared area/activity axis")
    if issues:
        return TopicAmendResult(ok=False, entry_id=entry_id, decision=decision, issues=tuple(issues))
    title_reason = " ".join(reason.split())
    rendered_lines = [
        f"## {timestamp} - Amend decision topics: {title_reason}",
        "",
        "```yaml",
        f"entry_id: {entry_id}",
        # This is a human-reviewed correction made after the original entry,
        # not a claim that the original author knew the replacement at write
        # time.  Readers preserve it as a distinct, declared provenance value.
        "source: human-amendment",
        "topics:",
    ]
    for axis in ("area", "activity"):
        if buckets[axis]:
            rendered_lines.append(f"  {axis}:")
            rendered_lines.extend(f"    - {token}" for token in buckets[axis])
    rendered_lines.extend(["```", ""])
    rendered = "\n".join(rendered_lines)
    path = runtime.workspace_root / _topic_target_relative_path(entry_date)
    if dry_run:
        return TopicAmendResult(
            ok=True, path=path, entry_id=entry_id, decision=decision, timestamp=timestamp, rendered=rendered
        )
    existing = read_text_file(path) if path.exists() else ""
    records = _split_topic_sidecar_records(
        existing, source_path=_topic_target_relative_path(entry_date), topic_date=entry_date
    )
    records.append(
        _TopicSidecarRecord(
            text=rendered,
            entry_id=entry_id,
            timestamp=timestamp,
            topic_date=entry_date,
            source_path=_topic_target_relative_path(entry_date),
            target_path=_topic_target_relative_path(entry_date),
        )
    )
    _write_chronological_topic_sidecar_file(path, entry_date, records)
    return TopicAmendResult(ok=True, path=path, entry_id=entry_id, decision=decision, timestamp=timestamp, written=True)


@dataclass(frozen=True)
class _DecisionSidecarWrite:
    """Validated, decision-scoped payload ready for sidecar rendering."""

    decision: str
    # Attribution is stored with the entry rather than a sidecar: it answers
    # who caused the decision, not how it is indexed or evidenced in Git.
    origin: str | None
    topics: tuple[str, ...]
    related_entries: tuple[str, ...]
    replaces: tuple[str, ...]
    evolves: tuple[str, ...]
    # (rendered_ref, why) for every edge that carried evidence. Prose, so it
    # renders into the parallel `edge_evidence:` list rather than onto the ref
    # line - a sentence inline would make the item unreadable, which is the
    # opposite of what put the evolution type inline.
    evidence: tuple[tuple[str, str], ...] = ()
    adr: "_AdrPromotionWrite | None" = None
    # Kept apart from `topics` so the sidecar can DECLARE each slug's axis
    # instead of leaving a reader to look it up. `topics` stays as the flat
    # union for anything that only wants the slugs.
    area: str | None = None
    activities: tuple[str, ...] = ()
    proposed_topic: str | None = None
    proposed_axis: str | None = None


@dataclass(frozen=True)
class _AdrPromotionWrite:
    adr_id: str
    title: str
    direct_predecessors: tuple[tuple[str, str], ...]


def _normalise_decision_sidecars(
    decisions: Sequence[Mapping[str, Any]],
    *,
    own_ordinals: set[str],
    own_record_kinds: Mapping[str, str],
    topic_resolution: Mapping[str, str],
    topic_axes: Mapping[str, str],
) -> tuple[list[_DecisionSidecarWrite], list[str]]:
    """Turn the v1 decision envelope into existing sidecar grammar.

    The public envelope is deliberately ergonomic (``area``/``activity`` and
    a decision-local link map); durable sidecars retain their established
    grammar.  This keeps all current link/topic readers, validators and fuse
    code authoritative instead of teaching each one a second representation.
    """
    issues: list[str] = []
    normalised: list[_DecisionSidecarWrite] = []
    seen_decisions: set[str] = set()
    allowed_link_keys = {"related_entries", "replaces", "evolves"}

    for index, raw in enumerate(decisions, start=1):
        if not isinstance(raw, Mapping):
            issues.append(f"decisions[{index}] must be an object")
            continue
        decision = raw.get("decision")
        if not isinstance(decision, str) or not decision:
            issues.append(f"decisions[{index}].decision must name a body ordinal such as 'd1'")
            continue
        if decision not in own_ordinals:
            available = ", ".join(sorted(own_ordinals, key=lambda item: int(item[1:]))) or "none"
            issues.append(f"decisions[{index}].decision '{decision}' is not recorded in the body (available: {available})")
            continue
        if decision in seen_decisions:
            issues.append(f"decisions[{index}].decision '{decision}' appears more than once")
            continue
        seen_decisions.add(decision)

        origin = raw.get("origin")
        if origin is not None and (
            not isinstance(origin, str) or origin not in {"user", "agent"}
        ):
            issues.append(
                f"decisions[{index}].origin must be 'user' or 'agent' when supplied"
            )

        raw_topics = raw.get("topics", {})
        if raw_topics is None:
            raw_topics = {}
        if not isinstance(raw_topics, Mapping):
            issues.append(f"decisions[{index}].topics must be an object with optional area and activity")
            raw_topics = {}
        unknown_topic_keys = set(raw_topics) - {"area", "activity", "source", "proposed_topic"}
        if unknown_topic_keys:
            issues.append(
                f"decisions[{index}].topics has unsupported field(s): {', '.join(sorted(str(key) for key in unknown_topic_keys))}"
            )
        source = raw_topics.get("source")
        if source is not None and source != "write-time":
            issues.append(f"decisions[{index}].topics.source must be 'write-time' when supplied")

        raw_area = raw_topics.get("area")
        if raw_area is not None and not isinstance(raw_area, str):
            issues.append(f"decisions[{index}].topics.area must be one controlled-vocabulary slug")
        raw_activity = raw_topics.get("activity")
        if raw_activity is None:
            activity_values: list[str] = []
        elif isinstance(raw_activity, str):
            activity_values = [raw_activity]
        elif isinstance(raw_activity, Sequence) and not isinstance(raw_activity, (str, bytes)) and all(
            isinstance(value, str) for value in raw_activity
        ):
            activity_values = list(raw_activity)
        else:
            issues.append(f"decisions[{index}].topics.activity must be a slug or a list of slugs")
            activity_values = []
        raw_topic_values = ([raw_area] if isinstance(raw_area, str) else []) + activity_values
        canonical_topics: list[str] = []
        for slug in raw_topic_values:
            canonical = topic_resolution.get(slug)
            if canonical is None:
                issues.append(f"decisions[{index}].topics -> unknown topic '{slug}' (not a canonical slug or alias in topics.yaml)")
            elif canonical not in canonical_topics:
                canonical_topics.append(canonical)
        if isinstance(raw_area, str):
            canonical_area = topic_resolution.get(raw_area)
            if canonical_area and topic_axes and topic_axes.get(canonical_area) != "area":
                issues.append(
                    f"decisions[{index}].topics.area '{raw_area}' is not an area topic in topics.yaml"
                )
        for activity in activity_values:
            canonical_activity = topic_resolution.get(activity)
            if canonical_activity and topic_axes and topic_axes.get(canonical_activity) != "activity":
                issues.append(
                    f"decisions[{index}].topics.activity '{activity}' is not an activity topic in topics.yaml"
                )
        if len(canonical_topics) > MAX_TOPICS_PER_DECISION:
            issues.append(
                f"decisions[{index}] ({decision}) carries {len(canonical_topics)} topics; at most {MAX_TOPICS_PER_DECISION}"
            )

        # Both axes are MANDATORY per decision, matching what the MCP schema has
        # required since 2026-07-31. The CLI accepted a decision with neither and
        # that asymmetry is the leak: decision-keyed attribution fell 92% -> 8%
        # between July and August while coverage stayed at 100%, because entries
        # kept being written through the entry-level path.
        if not isinstance(raw_area, str) or not raw_area.strip():
            issues.append(f"decisions[{index}] ({decision}) needs topics.area - one controlled-vocabulary Area slug")
        if not activity_values:
            issues.append(
                f"decisions[{index}] ({decision}) needs topics.activity - at least one controlled-vocabulary Activity slug"
            )

        # A REQUEST for vocabulary that does not exist yet. Never a topic: it does
        # not resolve, is never returned as an attribution, and cannot enter
        # topics.yaml by being used. It rides alongside the still-mandatory real
        # Area + Activity so the write is never blocked, and ESR surfaces it for
        # adjudication with the requesting decision as evidence. This is the
        # PROPOSE side of the split propose_topic_children.py already enforces -
        # the promotion rule is evidence, not usage.
        raw_proposed = raw_topics.get("proposed_topic")
        proposed_topic = proposed_axis = None
        if raw_proposed is not None:
            # `{slug, axis}`, not a bare string: a request nobody can place on an
            # axis cannot be adjudicated. "Add `swarm-orchestration`" is not
            # answerable until you know whether it is a thing being worked on or
            # a kind of work, and the requester is the one who knows.
            if not isinstance(raw_proposed, Mapping):
                issues.append(
                    f"decisions[{index}].topics.proposed_topic must be an object "
                    "{slug, axis} - a request without an axis cannot be ruled on"
                )
            else:
                unknown = set(raw_proposed) - {"slug", "axis"}
                if unknown:
                    issues.append(
                        f"decisions[{index}].topics.proposed_topic has unsupported field(s): "
                        f"{', '.join(sorted(str(key) for key in unknown))}"
                    )
                slug = raw_proposed.get("slug")
                axis = raw_proposed.get("axis")
                if not isinstance(slug, str) or not slug.strip():
                    issues.append(f"decisions[{index}].topics.proposed_topic.slug must be a non-empty string")
                elif not TOPIC_SLUG_RE.fullmatch(slug.strip()):
                    issues.append(
                        f"decisions[{index}].topics.proposed_topic.slug '{slug}' is not slug-shaped "
                        "(lowercase letters, digits, hyphens, underscores)"
                    )
                elif topic_resolution.get(slug.strip()):
                    issues.append(
                        f"decisions[{index}].topics.proposed_topic.slug '{slug}' already resolves in "
                        "topics.yaml - use it as area or activity instead of requesting it"
                    )
                elif axis not in ("area", "activity"):
                    issues.append(
                        f"decisions[{index}].topics.proposed_topic.axis must be 'area' or 'activity' "
                        f"(got {axis!r})"
                    )
                else:
                    proposed_topic, proposed_axis = slug.strip(), axis

        raw_links = raw.get("links", {})
        if raw_links is None:
            raw_links = {}
        if not isinstance(raw_links, Mapping):
            issues.append(f"decisions[{index}].links must be an object")
            raw_links = {}
        unknown_link_keys = set(raw_links) - allowed_link_keys
        if unknown_link_keys:
            issues.append(
                f"decisions[{index}].links has unsupported field(s): {', '.join(sorted(str(key) for key in unknown_link_keys))}"
            )
        if own_record_kinds.get(decision) == "documentation" and any(
            raw_links.get(kind) for kind in ("replaces", "evolves")
        ):
            issues.append(
                f"decisions[{index}] ({decision}) is Documentation; "
                "Documentation records may use related_entries only and cannot replace or evolve authority"
            )

        rendered_links: dict[str, tuple[str, ...]] = {}
        evidence_pairs: list[tuple[str, str]] = []
        for kind in sorted(allowed_link_keys):
            raw_refs = raw_links.get(kind, [])
            if raw_refs is None:
                raw_refs = []
            if not isinstance(raw_refs, Sequence) or isinstance(raw_refs, (str, bytes)) or not all(
                isinstance(value, (str, Mapping)) for value in raw_refs
            ):
                issues.append(
                    f"decisions[{index}].links.{kind} must be a list of references "
                    "(a string, or an object {ref, why, type})"
                )
                raw_refs = []
            # A lifecycle edge must say WHY, on the same argument that put the
            # granularity mandate at write time: the author knows the reason
            # exactly once, and append-only makes it unrecoverable afterwards.
            # `related_entries` stays casual and needs none - the same
            # lifecycle-only split the 2026-07-24 mandate already draws.
            evidence_required = kind in {"replaces", "evolves"}
            refs: list[str] = []
            for item in raw_refs:
                if isinstance(item, Mapping):
                    unknown = set(item) - {"ref", "why", "type"}
                    if unknown:
                        issues.append(
                            f"decisions[{index}].links.{kind} has unsupported field(s): "
                            f"{', '.join(sorted(str(key) for key in unknown))}"
                        )
                    ref, why, edge_type = item.get("ref"), item.get("why"), item.get("type")
                else:
                    ref, why, edge_type = item, None, None
                if not isinstance(ref, str) or not ref.strip():
                    issues.append(f"decisions[{index}].links.{kind} needs a non-empty ref")
                    continue
                ref = ref.strip()
                if "->" in ref:
                    issues.append(
                        f"decisions[{index}].links.{kind} must omit the source prefix; decision '{decision}' supplies it"
                    )
                    continue
                if edge_type is not None and kind != "evolves":
                    issues.append(
                        f"decisions[{index}].links.{kind} -> {ref}: 'type' applies only to evolves "
                        f"({' / '.join(EVOLUTION_TYPES)} name a kind of evolution)"
                    )
                    edge_type = None
                elif kind == "evolves":
                    if not isinstance(edge_type, str) or edge_type not in EVOLUTION_TYPES:
                        issues.append(
                            f"decisions[{index}].links.evolves -> {ref}: needs type "
                            f"'{EVOLUTION_TYPES[0]}' (the next form of that decision, at most one "
                            f"per target) or '{EVOLUTION_TYPES[1]}' (later work resting on it)"
                        )
                        edge_type = None
                if evidence_required and (not isinstance(why, str) or not why.strip()):
                    issues.append(
                        f"decisions[{index}].links.{kind} -> {ref}: needs 'why' - one line of "
                        "evidence for the edge, recorded now because it is unrecoverable later"
                    )
                rendered = f"{decision} -> {ref}" + (f" ({edge_type})" if edge_type else "")
                refs.append(rendered)
                if isinstance(why, str) and why.strip():
                    evidence_pairs.append((rendered, " ".join(why.split())))
            rendered_links[kind] = tuple(refs)

        adr_write: _AdrPromotionWrite | None = None
        raw_adr = raw.get("adr")
        if own_record_kinds.get(decision) == "documentation" and raw_adr is not None:
            issues.append(
                f"decisions[{index}] ({decision}) is Documentation; "
                "Documentation records cannot promote or review ADR authority"
            )
            raw_adr = None
        if raw_adr is not None:
            if not isinstance(raw_adr, Mapping):
                issues.append(f"decisions[{index}].adr must be an object")
            else:
                unknown_adr_keys = set(raw_adr) - {
                    "disposition", "adr_id", "title", "direct_predecessors"
                }
                if unknown_adr_keys:
                    issues.append(
                        f"decisions[{index}].adr has unsupported field(s): "
                        + ", ".join(sorted(str(key) for key in unknown_adr_keys))
                    )
                if raw_adr.get("disposition") != "promote":
                    issues.append(f"decisions[{index}].adr.disposition must be 'promote'")
                adr_id = raw_adr.get("adr_id")
                adr_title = raw_adr.get("title")
                if not isinstance(adr_id, str) or not adr_id.strip():
                    issues.append(f"decisions[{index}].adr.adr_id must be a non-empty ADR id")
                if not isinstance(adr_title, str) or not adr_title.strip():
                    issues.append(f"decisions[{index}].adr.title must be non-empty")
                predecessor_values = raw_adr.get("direct_predecessors", [])
                predecessors: list[tuple[str, str]] = []
                if not isinstance(predecessor_values, Sequence) or isinstance(
                    predecessor_values, (str, bytes)
                ):
                    issues.append(f"decisions[{index}].adr.direct_predecessors must be a list")
                    predecessor_values = []
                for predecessor_index, predecessor in enumerate(predecessor_values, start=1):
                    if not isinstance(predecessor, Mapping):
                        issues.append(
                            f"decisions[{index}].adr.direct_predecessors[{predecessor_index}] must be an object"
                        )
                        continue
                    predecessor_decision = predecessor.get("decision")
                    assertion = predecessor.get("relation_assertion") or predecessor.get("assertion")
                    if not isinstance(predecessor_decision, str) or not predecessor_decision.strip():
                        issues.append(
                            f"decisions[{index}].adr.direct_predecessors[{predecessor_index}].decision must be non-empty"
                        )
                    if not isinstance(assertion, str) or not assertion.strip():
                        issues.append(
                            f"decisions[{index}].adr.direct_predecessors[{predecessor_index}].relation_assertion must be non-empty"
                        )
                    if isinstance(predecessor_decision, str) and isinstance(assertion, str):
                        predecessors.append((predecessor_decision, assertion))
                if isinstance(adr_id, str) and isinstance(adr_title, str):
                    adr_write = _AdrPromotionWrite(
                        adr_id=adr_id.strip(),
                        title=adr_title.strip(),
                        direct_predecessors=tuple(predecessors),
                    )

        normalised.append(
            _DecisionSidecarWrite(
                decision=decision,
                origin=(
                    origin
                    if isinstance(origin, str) and origin in {"user", "agent"}
                    else None
                ),
                topics=tuple(canonical_topics),
                related_entries=rendered_links["related_entries"],
                replaces=rendered_links["replaces"],
                evolves=rendered_links["evolves"],
                evidence=tuple(evidence_pairs),
                adr=adr_write,
                area=topic_resolution.get(raw_area) if isinstance(raw_area, str) else None,
                activities=tuple(
                    canonical
                    for canonical in (topic_resolution.get(value) for value in activity_values)
                    if canonical
                ),
                proposed_topic=proposed_topic,
                proposed_axis=proposed_axis,
            )
        )
    return normalised, issues


def _decision_sidecar_journal_path(runtime: Runtime, entry_id: str) -> Path:
    """Local, non-authoritative staging record for a composite write."""
    return runtime.memory_dir / "transactions" / "decision-sidecar" / f"{entry_id}.json"


def _decision_sidecar_journal(
    *,
    entry_id: str,
    timestamp: str,
    entry_path: Path,
    rendered_entry: str,
    sidecar_paths: Mapping[str, Path],
    rendered_sidecars: Mapping[str, str],
) -> dict[str, Any]:
    """The exact plan a retry may finish, never a source of memory truth."""
    return {
        "schema_version": 1,
        "status": "pending",
        "entry_id": entry_id,
        "timestamp": timestamp,
        "entry": {"path": str(entry_path), "rendered": rendered_entry},
        "sidecars": {
            kind: {"path": str(path), "rendered": rendered_sidecars[kind]}
            for kind, path in sidecar_paths.items()
        },
    }


def session_append_entry(
    cwd: Path | str = ".",
    *,
    title: str,
    body: str,
    user_initials: str,
    agent_type: str,
    topics: Sequence[str] = (),
    related_entries: Sequence[str] = (),
    replaces: Sequence[str] = (),
    evolves: Sequence[str] = (),
    decisions: Sequence[Mapping[str, Any]] = (),
    adr_review_contexts: Sequence[Mapping[str, Any]] = (),
    adr_review_outcomes: Mapping[str, tuple[str, Mapping[str, Any]]] | None = None,
    project_path: str = ".",
    subproject_path: str | None = None,
    branch: str | None = None,
    auto_branch: bool = True,
    timestamp: str | None = None,
    explicit_user: str | None = None,
    dry_run: bool = False,
    snapshot: "CorpusSnapshot | None" = None,
    _mutation_observer: Callable[[_SessionFileMutation], None] | None = None,
) -> SessionAppendResult:
    """Append a session entry with every structural guarantee enforced.

    The tool owns structure, the agent owns voice: target resolution, heading
    timestamp, canonical entry id, YAML shape, ref/topic validation, and
    chronological append are handled here; ``title``, ``topics``, lifecycle
    classification, and the typed DRAFTS ``body`` prose arrive verbatim and are
    never reworded.

    Guards (all reported together; nothing is written when any fails):
    - timestamp defaults to now and must not sort before the file's last
      entry - when the previous heading claims a FUTURE time relative to the
      clock, this errors loudly rather than silently propagating drift; the
      agent fixes it consciously (``--timestamp`` or ``session reorder``).
    - every ``related_entries``/``replaces``/``evolves`` ref must exist
      (kills fabricated ids) and must not postdate this entry (forward-only,
      same rule links check enforces after the fact).
    - topics must resolve in the controlled vocabulary; aliases are stored as
      their canonical slug.
    - the generated id colliding with an existing one means identical
      metadata - almost certainly a double-append - and errors.
    - ``branch`` is captured from git automatically unless supplied or
      ``auto_branch=False``. It records the HEAD of the working tree that owns
      the memory dir, so it is omitted whenever that HEAD would not be this
      session's branch: detached, not a repository, or the memory dir belongs
      to a different working tree than the caller (untracked ``.memory-seed``
      seen from a worktree; a submodule under a superproject). It cannot detect
      two agents sharing one checkout - their HEAD is identical - so pass
      ``--branch`` explicitly when several sessions share a working tree.

    ``dry_run=True`` runs every guard and returns the id, timestamp, target
    path and ``rendered`` - the exact entry block a real call would append -
    without touching the filesystem. It answers "what id will this get, would
    it be accepted, and what will it look like?" in one step - the pre-flight
    an agent needs before committing to the write. To commit to the previewed
    bytes, pass the previewed ``timestamp`` back on the real call: the id is a
    hash of the timestamp, so letting the clock stamp afresh across a minute
    boundary mints a different id than the one inspected. The echo is still
    the server's clock, one call older; the chronology guard still refuses it
    loudly if the file moved on in between.
    """
    issues: list[str] = []
    ts = timestamp or datetime.now().strftime("%Y-%m-%d %H:%M")
    if not _APPEND_TS_RE.match(ts):
        return SessionAppendResult(ok=False, issues=(f"invalid timestamp '{ts}' (expected 'YYYY-MM-DD HH:MM')",))
    date_part = ts[:10]
    if not _valid_session_date(date_part):
        return SessionAppendResult(ok=False, issues=(f"invalid session date '{date_part}'",))
    future_issue = entry_future_timestamp_issue(ts)
    if future_issue:
        return SessionAppendResult(ok=False, issues=(future_issue,))

    target = session_target(cwd, date_str=date_part, explicit_user=explicit_user, create=False)
    runtime = resolve_runtime(cwd)
    sessions_dir = runtime.memory_dir / "sessions"

    if target.path.exists():
        text = read_text_file(target.path)
        if target.layout == "month-flat" and text.strip() and not text.startswith("---\n"):
            issues.append(
                "existing flat session file has no canonical file frontmatter; "
                "refusing to grandfather a headerless file through session append"
            )
        heading_times = [
            match.group(1)
            for match in (_REORDER_HEADING_RE.match(m.group(0)) for m in _ENTRY_HEADING_RE.finditer(text))
            if match
        ]
        if heading_times and heading_times[-1] > ts:
            issues.append(
                f"chronology conflict: the file's last entry claims {heading_times[-1]} but this entry "
                f"would be stamped {ts}. Fix consciously: pass --timestamp, correct the clock drift at "
                "its source, or repair prior order with 'session reorder'. Refusing to append out of order."
            )

    known, entry_ts = _known_entry_ids_and_timestamps(sessions_dir)
    # Decision-level refs (`mse_x:dN`) are valid in replaces/evolves at write
    # time (JNL's 2026-07-24 direction): the author is the one party who knows
    # which decision an edge targets, so the grammar meets them at authoring.
    # Ordinals are parsed lazily - only when a decision ref is actually present
    # does the corpus get a body pass.
    _corpus_ordinals: dict[str, set[str]] | None = None
    _corpus_record_kinds: dict[str, dict[str, str]] | None = None

    def _ordinals() -> dict[str, set[str]]:
        nonlocal _corpus_ordinals, _corpus_record_kinds
        if _corpus_ordinals is None:
            _corpus_ordinals = {}
            _corpus_record_kinds = {}
            for doc in iter_session_documents(sessions_dir):
                try:
                    text = doc.path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for seen_id, descriptor in _walk_entry_bodies(
                    text,
                    lambda entry_body: [
                        f"{record.ordinal}:{record.kind}"
                        for record in entry_body_records(entry_body)
                    ],
                ):
                    ordinal, kind = descriptor.split(":", 1)
                    _corpus_ordinals.setdefault(seen_id, set()).add(ordinal)
                    _corpus_record_kinds.setdefault(seen_id, {})[ordinal] = kind
        return _corpus_ordinals

    def _record_kinds() -> dict[str, dict[str, str]]:
        _ordinals()
        return _corpus_record_kinds or {}

    # The entry's own decisions come from the body being appended.  Both the
    # decision envelope and legacy lifecycle grammar validate against them.
    own_records = {record.ordinal: record for record in entry_body_records(body)}
    own_ordinals = set(own_records)
    own_listed = ",".join(sorted(own_ordinals, key=lambda o: int(o[1:])))

    # Decision envelopes are the new write-time authority for semantic fields.
    # Keeping them mutually exclusive with the legacy entry-YAML parameters
    # prevents one write from publishing two competing homes for an edge or
    # topic while leaving older CLI/API callers fully compatible.
    if decisions and any((topics, related_entries, replaces, evolves)):
        issues.append(
            "decisions cannot be combined with legacy topics/related_entries/replaces/evolves; "
            "semantic fields must have one sidecar authority"
        )

    canonical_topics: list[str] = []
    topic_resolution: Mapping[str, str] = {}
    topic_axes: Mapping[str, str] = {}
    has_decision_topics = any(
        isinstance(decision, Mapping) and bool(decision.get("topics")) for decision in decisions
    ) if isinstance(decisions, Sequence) and not isinstance(decisions, (str, bytes)) else False
    if topics or has_decision_topics:
        from .topics import load_topic_index

        index = load_topic_index(cwd)
        topic_resolution = index.resolution()
        topic_axes = {
            slug: index.axis_of(slug)
            for slug in set(topic_resolution.values())
        }
        # Projects with a v1 vocabulary deliberately have no axis enforcement;
        # topic membership is still valid during that migration state.
        if not any(topic_axes.values()):
            topic_axes = {}
        if not topic_resolution:
            issues.append("topics given but no controlled vocabulary exists (.memory-seed/topics.yaml)")
        else:
            for topic in topics:
                slug = topic_resolution.get(topic)
                if slug is None:
                    issues.append(f"unknown topic '{topic}' (not a canonical slug or alias in topics.yaml)")
                elif slug not in canonical_topics:
                    canonical_topics.append(slug)

    decision_writes: list[_DecisionSidecarWrite] = []
    if decisions:
        if not isinstance(decisions, Sequence) or isinstance(decisions, (str, bytes)):
            issues.append("decisions must be a list of decision objects")
        else:
            decision_writes, decision_issues = _normalise_decision_sidecars(
                decisions,
                own_ordinals=own_ordinals,
                own_record_kinds={ordinal: record.kind for ordinal, record in own_records.items()},
                topic_resolution=topic_resolution,
                topic_axes=topic_axes,
            )
            issues.extend(decision_issues)

    sidecar_related_entries = [
        ref for decision in decision_writes for ref in decision.related_entries
    ]
    sidecar_replaces = [ref for decision in decision_writes for ref in decision.replaces]
    sidecar_evolves = [ref for decision in decision_writes for ref in decision.evolves]

    # Write-time half of the one-`refines`-successor rule. Refused here because
    # this is the one moment the ref is unwritten and a keystroke fixes it; the
    # corpus-wide guarantee is `links check`'s, since two branches can each get
    # past this check independently.
    claimed_refines = [
        parsed
        for ref in sidecar_evolves
        for parsed in _parse_list_ref_multi(ref)
        if parsed.ok and parsed.evolution_type == "refines"
    ]
    if claimed_refines:
        # This is deliberately NOT a snapshot view: it is the append-only
        # authored-assertion/retraction ledger used for the write-time rival
        # check. A derived augmented spine has different semantics here (and
        # would hide the raw assertion this guard must diagnose).
        taken = existing_refines_targets(sessions_dir)
        # An interrupted write is recovered by replaying the SAME payload, and a
        # replay re-authors its own edges. An entry does not conflict with
        # itself, so its own id is not a rival claim - without this, recovery
        # would be refused by the very rule the first attempt satisfied.
        own_id = generate_session_entry_id(
            timestamp=ts,
            title=title,
            user_initials=user_initials,
            agent_type=agent_type,
            project_path=project_path,
            subproject_path=subproject_path,
        )
        seen_here: dict[tuple[str, str], str] = {}
        for parsed in claimed_refines:
            key = (parsed.entry_id, parsed.decision or "d1")
            holder = taken.get(key) or seen_here.get(key)
            if holder == own_id:
                holder = None
            if holder:
                issues.append(
                    f"evolves -> {parsed.raw}: {key[0]}:{key[1]} is already refined by {holder}. "
                    "A decision has one next form - record this as (builds-on), or retract the "
                    "existing edge first if this is genuinely the successor"
                )
            else:
                seen_here[key] = "this entry"

    # One-link-per-chain (JNL 2026-08-09): within one chain, a decision links
    # its evolution ONCE - at the head. Two evolves targets where one is a
    # chain-ancestor of the other restate history the chain already carries -
    # redundant at best, head-ambiguity at worst. Refused here for the same
    # reason as the granularity mandate: this is the one moment the edge is
    # unwritten and a keystroke fixes it. Cross-chain multi-evolves stays fully
    # legal - the rule is per chain, not per entry. The corpus is read only
    # when some decision actually names two or more evolves targets.
    multi_target_decisions = [
        (decision, [p for ref in decision.evolves for p in _parse_list_ref_multi(ref) if p.ok])
        for decision in decision_writes
        if len(decision.evolves) >= 2
    ]
    if any(len(parsed_refs) >= 2 for _d, parsed_refs in multi_target_decisions):
        try:
            from .corpus_cache import get_corpus_snapshot
            from .semantic_cache import build_refines_spine

            if snapshot is None:
                snapshot = get_corpus_snapshot(cwd)
            chain_chunks = snapshot.chunks("entry", "augmented")
            spine = build_refines_spine(chain_chunks)
        except Exception:
            spine = None  # best-effort like existing_refines_targets; links check re-derives
        if spine is not None:
            for decision, parsed_refs in multi_target_decisions:
                keys = [(spine.key(p.entry_id, p.decision or None), p) for p in parsed_refs]
                for first in range(len(keys)):
                    for second in range(first + 1, len(keys)):
                        (key_a, parsed_a), (key_b, parsed_b) = keys[first], keys[second]
                        if key_a == key_b:
                            continue
                        chain = spine.chain_through(*key_a)
                        if key_b not in chain:
                            continue
                        nearer = parsed_a if chain.index(key_a) > chain.index(key_b) else parsed_b
                        farther = parsed_b if nearer is parsed_a else parsed_a
                        issues.append(
                            f"decision {decision.decision}: evolves -> {parsed_a.raw} and {parsed_b.raw} "
                            "are members of ONE chain - a chain is linked once, at its head. Keep the "
                            f"edge to {nearer.raw} and move {farther.raw} to related_entries"
                        )

    # Entry YAML no longer accepts lifecycle links (JNL 2026-08-09). A raw ref in
    # an entry's own frontmatter gives a human reading the Markdown nothing - the
    # id is opaque without a lookup, and an agent resolves it through MCP either
    # way - so it is noise in the file that holds narrative. Invariant #6 already
    # draws this line: "narrow sidecars may own explicit promotion or lifecycle
    # facts while referenced entries own narrative rationale and evidence". The
    # decisions envelope becomes the sole write path, which also makes the
    # per-edge `why` and evolution type reachable - the flags have nowhere to put
    # them. Published entries keep their 772 refs and are read forever; only new
    # writes are closed off.
    for arg_name, values in (
        ("related_entries", related_entries),
        ("replaces", replaces),
        ("evolves", evolves),
    ):
        if values:
            issues.append(
                f"{arg_name} is no longer accepted in entry YAML; declare the edge on the decision "
                f"it belongs to via the decisions envelope (decisions[].links.{arg_name}), which is "
                "where its evidence and evolution type live"
            )

    # The granularity mandate (JNL 2026-07-24) is HARD here, unlike the
    # links-check advisory: this is the one moment the ref is still unwritten,
    # so demanding precision costs a keystroke now instead of a permanent gap.
    # When it has two or more, every lifecycle ref must say which decision
    # authors it.
    for kind, refs in (
        ("related_entries", [*related_entries, *sidecar_related_entries]),
        ("replaces", [*replaces, *sidecar_replaces]),
        ("evolves", [*evolves, *sidecar_evolves]),
    ):
        for ref in refs:
            parsed_items = _parse_list_ref_multi(ref)
            first = parsed_items[0]
            if not first.ok:
                # Grandfathered non-standard ids (registered but outside the
                # id grammar) keep the raw-membership check they always had;
                # the mandate cannot reason about them.
                if ref not in known:
                    issues.append(f"{kind} -> {ref}: no such entry_id (refs must never be invented)")
                elif ref in entry_ts and entry_ts[ref] > ts:
                    issues.append(f"{kind} -> {ref}: target is newer ({entry_ts[ref]}) than this entry ({ts}); edges point backward in time")
                continue
            target_id = first.entry_id
            if target_id not in known:
                issues.append(f"{kind} -> {ref}: no such entry_id (refs must never be invented)")
                continue
            if target_id in entry_ts and entry_ts[target_id] > ts:
                issues.append(
                    f"{kind} -> {ref}: target is newer ({entry_ts[target_id]}) than this entry ({ts}); edges point backward in time"
                )
                continue
            target_ordinals = _ordinals().get(target_id, set())
            for item in parsed_items:
                if item.decision is not None and item.decision not in target_ordinals:
                    issues.append(f"{kind} -> {ref}: {target_id} has no {item.decision}")
                if kind != "related_entries":
                    target_kinds = _record_kinds().get(target_id, {})
                    target_kind = (
                        target_kinds.get(item.decision)
                        if item.decision is not None
                        else next(iter(target_kinds.values()), None) if len(target_kinds) == 1 else None
                    )
                    if target_kind == "documentation":
                        issues.append(
                            f"{kind} -> {ref}: Documentation records may use related_entries only"
                        )
            # `:dN` and the arrow prefix are VALIDATED on all three kinds -
            # since 2026-07-25 `related_entries` may also carry them (decision-
            # level related, JNL's direction: lay the grammar so one swarm run
            # can emit the finest granularity). What differs is the MANDATE:
            # replaces/evolves must name the decision when there is a choice;
            # related may, but need not (it stays casual for hand-authoring).
            # These redundancy/existence checks apply everywhere `:dN` appears.
            if first.decision is not None and len(target_ordinals) == 1:
                issues.append(
                    f"{kind} -> {ref}: {target_id} has a single decision, so ':{first.decision}' adds nothing "
                    f"- use the bare id '{target_id}' (name a decision only when there is a choice)"
                )
            if first.source_decision is not None and first.source_decision not in own_ordinals:
                issues.append(
                    f"{kind} -> {ref}: this entry has no {first.source_decision}"
                    + (f" (its decisions are {own_listed})" if own_ordinals else " (it has no decision section)")
                )
            # The granularity MANDATE is lifecycle-only: related is allowed
            # decision-level but never required to be.
            if kind == "related_entries":
                continue
            if first.decision is None and len(target_ordinals) >= 2:
                listed = ",".join(sorted(target_ordinals, key=lambda o: int(o[1:])))
                issues.append(
                    f"{kind} -> {ref}: {target_id} has {len(target_ordinals)} decisions ({listed}); name the "
                    f"one affected - '{target_id}:d1' style, comma-separated for several (2026-07-24 grammar)"
                )
            # The source-ordinal mandate that used to live here is GONE, not
            # relaxed. Every ref now arrives from the decisions envelope, which
            # renders `f"{decision} -> {ref}"` unconditionally, so
            # `first.source_decision` can never be None and the branch could not
            # fire. A guard that cannot fire is worse than no guard: it reads as
            # covered. `links check` keeps its advisory, which still speaks to
            # the 772 refs published while entry YAML accepted them.

    entry_id = generate_session_entry_id(
        timestamp=ts,
        title=title,
        user_initials=user_initials,
        agent_type=agent_type,
        project_path=project_path,
        subproject_path=subproject_path,
    )
    entry_already_exists = entry_id in known

    resolved_branch = branch
    if resolved_branch is None and auto_branch:
        resolved_branch = _auto_captured_branch(runtime.workspace_root, cwd)

    # Write-time DRAFT-format gate: the tool owns structure, so it refuses to
    # write a malformed decision record (bare labels, missing R:, wrong
    # multi-decision shape). The message names the fix; see session_logging.md.
    for issue in entry_body_format_issues(
        body,
        require_summary=True,
        require_typed_records=True,
    ):
        issues.append(f"body format: {issue}")
    for issue in entry_body_source_issues(
        body,
        workspace_root=runtime.workspace_root,
        require_existing=True,
    ):
        issues.append(f"body sources: {issue}")

    yaml_lines = [
        f"entry_id: {entry_id}",
        f"user_initials: {user_initials}",
        f"agent_type: {agent_type}",
        f"project_path: {project_path}",
        f"subproject_path: {subproject_path if subproject_path else 'null'}",
    ]
    if resolved_branch:
        yaml_lines.append(f"branch: {resolved_branch}")
    supplied_origins = [decision.origin for decision in decision_writes]
    if any(origin is not None for origin in supplied_origins):
        covered_ordinals = {decision.decision for decision in decision_writes}
        if any(origin is None for origin in supplied_origins) or covered_ordinals != own_ordinals:
            issues.append(
                "decision origins must cover every body record when any origin is supplied"
            )
        else:
            yaml_lines.append("decision_origins:")
            yaml_lines.extend(
                f"  {decision.decision}: {decision.origin}"
                for decision in decision_writes
            )
    for key, values in (
        ("topics", canonical_topics),
        ("related_entries", list(related_entries)),
        ("replaces", list(replaces)),
        ("evolves", list(evolves)),
    ):
        if values:
            yaml_lines.append(f"{key}:")
            yaml_lines.extend(f"  - {value}" for value in values)

    block = "\n".join(
        [f"## {ts} - {title}", "", "```yaml", *yaml_lines, "```", "", body.strip(), ""]
    )
    rendered_sidecars: dict[str, str] = {}
    topic_tokens = [
        f"{slug}:{decision.decision}"
        for decision in decision_writes
        for slug in decision.topics
    ]
    # Both lists DECLARE the axis structurally, in the nested shape
    # `entry_topic_sidecars` has read since 2026-07-27. The flat form it also
    # accepts leaves the axis to be looked up in topics.yaml, which makes a
    # sidecar unreadable on its own terms - you cannot tell which slug is the
    # thing worked on and which is the kind of work. The nested form degrades
    # safely: a reader that does not know the sub-keys still collects the same
    # `- ` lines, so it sees a correct if axis-blind list rather than none.
    def _axis_lines(key: str, buckets: dict[str, list[str]]) -> list[str]:
        if not any(buckets.values()):
            return []
        lines = [f"{key}:"]
        for axis in ("area", "activity"):
            if buckets[axis]:
                lines.append(f"  {axis}:")
                lines.extend(f"    - {token}" for token in buckets[axis])
        return lines

    assigned: dict[str, list[str]] = {"area": [], "activity": []}
    # A requested slug goes under its OWN key, never into `topics:`. Every topic
    # reader treats that list as resolvable vocabulary, so a request sitting in
    # it would become a topic by being read - precisely what the PROPOSE/ASSIGN
    # split exists to prevent. It carries an axis too: a request nobody can
    # place on an axis cannot be ruled on.
    requested: dict[str, list[str]] = {"area": [], "activity": []}
    for decision in decision_writes:
        if decision.area:
            assigned["area"].append(f"{decision.area}:{decision.decision}")
        for activity in decision.activities:
            assigned["activity"].append(f"{activity}:{decision.decision}")
        if decision.proposed_topic and decision.proposed_axis:
            requested[decision.proposed_axis].append(f"{decision.proposed_topic}:{decision.decision}")
    if topic_tokens:
        rendered_sidecars["topics"] = "\n".join(
            [
                f"## {ts} - {title}",
                "",
                "```yaml",
                f"entry_id: {entry_id}",
                "source: write-time",
                *_axis_lines("topics", assigned),
                *_axis_lines("proposed_topics", requested),
                "```",
                "",
            ]
        )
    sidecar_link_values = {
        "related_entries": sidecar_related_entries,
        "replaces": sidecar_replaces,
        "evolves": sidecar_evolves,
    }
    if any(sidecar_link_values.values()):
        link_lines = [f"## {ts} - {title}", "", "```yaml", f"entry_id: {entry_id}", "source: write-time"]
        for key, values in sidecar_link_values.items():
            if values:
                link_lines.append(f"{key}:")
                link_lines.extend(f"  - {value}" for value in values)
        # Prose evidence, keyed by the exact rendered ref token so it joins the
        # edge with the ordinary ref grammar - the same identity `edge_confidence`
        # uses. A sibling key `links check` does not collect, so it costs no
        # parser change to write.
        evidence_lines = [pair for decision in decision_writes for pair in decision.evidence]
        if evidence_lines:
            link_lines.append("edge_evidence:")
            for ref, why in evidence_lines:
                # Backslash-escaped rather than stripped: a double-quoted YAML
                # scalar accepts \" and \\, and silently dropping a character an
                # author wrote would corrupt the evidence to protect the parser.
                escaped = why.replace("\\", "\\\\").replace('"', '\\"')
                link_lines.append(f'  - ref: "{ref}"')
                link_lines.append(f'    why: "{escaped}"')
        rendered_sidecars["links"] = "\n".join([*link_lines, "```", ""])

    # A reviewed MCP retry publishes its ADR ledger events in the same
    # recoverable, parent-first transaction as the session and link/topic
    # sidecars. The receipt gate lives at the MCP boundary, but the core still
    # validates the exact matched set so direct callers cannot manufacture a
    # partial review transaction.
    if adr_review_contexts:
        from .adr import (
            append_outcome_event,
            canonical_decision_refs,
            load_adr_for_write,
            render_adr,
            validate_adr,
        )

        outcomes = adr_review_outcomes or {}
        matched_adr_ids = {
            str(context.get("adr_id", ""))
            for context in adr_review_contexts
            if context.get("adr_id")
        }
        if set(outcomes) != matched_adr_ids:
            issues.append("ADR review outcomes do not exactly match the reviewed ADR set")
        raw_decisions = {
            str(item.get("decision")): item
            for item in decisions
            if isinstance(item, Mapping) and item.get("decision")
        }
        for context in adr_review_contexts:
            adr_id = str(context.get("adr_id", ""))
            outcome_pair = outcomes.get(adr_id)
            if not adr_id or outcome_pair is None:
                continue
            ordinal, raw_outcome = outcome_pair
            adr_path = runtime.memory_dir / "decisions" / f"{adr_id}.md"
            if not adr_path.is_file():
                issues.append(f"ADR review target {adr_id} no longer exists")
                continue
            record, existing_adr_issues = load_adr_for_write(adr_path, cwd)
            if record is None:
                issues.extend(f"ADR {adr_id}: {issue}" for issue in existing_adr_issues)
                continue
            matched_decisions = tuple(
                str(ref) for ref in context.get("matched_decisions", ()) if ref
            )
            outcome = dict(raw_outcome)
            if outcome.get("outcome") not in {"revise", "no-change"}:
                issues.append(f"ADR {adr_id} has unsupported review outcome")
                continue
            assertions: dict[str, str] = {}
            authored = raw_decisions.get(ordinal)
            links = authored.get("links", {}) if isinstance(authored, Mapping) else {}
            if isinstance(links, Mapping):
                for kind in ("evolves", "replaces"):
                    values = links.get(kind, ())
                    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
                        continue
                    for raw_ref in values:
                        # Bare ref string, or the {ref, why, type} object the
                        # evidence mandate introduced. Same reason as
                        # `adr.lifecycle_targets`: an unrecognised shape here
                        # reads as "no assertion" and would fail the write for a
                        # link the author did supply.
                        if isinstance(raw_ref, Mapping):
                            raw_ref = raw_ref.get("ref")
                        if not isinstance(raw_ref, str) or not raw_ref.strip():
                            continue
                        for target_ref in canonical_decision_refs(cwd, raw_ref.strip()):
                            if target_ref in matched_decisions:
                                assertions[target_ref] = (
                                    f"link:{entry_id}:{ordinal}:{kind}:{target_ref}"
                                )
            if outcome.get("outcome") == "revise":
                missing_assertions = sorted(set(matched_decisions) - set(assertions))
                if missing_assertions:
                    issues.append(
                        f"ADR {adr_id} revise outcome has no lifecycle assertion for: "
                        + ", ".join(missing_assertions)
                    )
                outcome["assertions"] = assertions
            append_outcome_event(
                record,
                outcome=outcome,
                decision_ref=f"{entry_id}:{ordinal}",
                matched_decisions=matched_decisions,
                update_entry_id=entry_id,
                timestamp=f"{ts.replace(' ', 'T')}:00",
            )
            adr_issues = validate_adr(
                record,
                cwd,
                pending_decisions=(f"{entry_id}:{ordinal}",),
                pending_entries=(entry_id,),
            )
            issues.extend(f"ADR {adr_id}: {issue}" for issue in adr_issues)
            rendered_sidecars[f"adr:{adr_id}"] = render_adr(record)

    sidecar_paths: dict[str, Path] = {}
    if "topics" in rendered_sidecars:
        sidecar_paths["topics"] = runtime.workspace_root / _topic_target_relative_path(date_part)
    if "links" in rendered_sidecars:
        sidecar_paths["links"] = runtime.workspace_root / _link_target_relative_path(date_part)
    for kind in sorted(rendered_sidecars):
        if kind.startswith("adr:"):
            adr_id = kind.split(":", 1)[1]
            sidecar_paths[kind] = runtime.memory_dir / "decisions" / f"{adr_id}.md"
    journal_path = _decision_sidecar_journal_path(runtime, entry_id) if sidecar_paths else None
    journal = _decision_sidecar_journal(
        entry_id=entry_id,
        timestamp=ts,
        entry_path=target.path,
        rendered_entry=block,
        sidecar_paths=sidecar_paths,
        rendered_sidecars=rendered_sidecars,
    ) if journal_path else None

    # A pending transaction is the sole exception to the ordinary duplicate-id
    # refusal: it may finish only the exact entry and sidecar bytes it staged
    # before an interruption.  This is deliberately checked before the normal
    # write path, because an interruption after publishing the entry otherwise
    # makes the duplicate guard prevent the receipt from ever completing.
    recovering = False
    if journal_path is not None and journal is not None and journal_path.exists():
        try:
            existing_journal = read_json_file(journal_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            issues.append(f"cannot recover decision-sidecar journal {journal_path}: {exc}")
        else:
            if not isinstance(existing_journal, dict) or existing_journal.get("status") != "pending":
                issues.append(f"decision-sidecar journal {journal_path} is not a recoverable pending transaction")
            else:
                comparable = {key: value for key, value in existing_journal.items() if key != "status"}
                expected = {key: value for key, value in journal.items() if key != "status"}
                if comparable != expected:
                    issues.append(
                        f"pending decision-sidecar journal {journal_path} conflicts with this write; refusing to mix transactions"
                    )
                else:
                    recovering = True

    if entry_already_exists:
        if not recovering:
            issues.append(
                f"generated id {entry_id} already exists - identical metadata (timestamp/title/initials/agent/paths); "
                "this looks like a double-append"
            )
        else:
            existing_entry = read_text_file(target.path) if target.path.exists() else ""
            if block.rstrip() not in existing_entry:
                issues.append(
                    f"pending decision-sidecar journal {journal_path} names an existing id but not its exact staged entry; "
                    "refusing to duplicate or overwrite history"
                )

    if issues:
        return SessionAppendResult(ok=False, path=target.path, timestamp=ts, issues=tuple(issues))

    # Every guard has passed and the block is assembled. A dry run stops here
    # with the exact bytes a real call would append - still short of the only
    # write in this function, and short of the create=True re-resolution below,
    # so it cannot bring a file into being. Seeing the final output before
    # committing to the write is the point of the dummy pass.
    if dry_run:
        return SessionAppendResult(
            ok=True,
            path=target.path,
            entry_id=entry_id,
            timestamp=ts,
            written=False,
            rendered=block,
            sidecar_paths=tuple(sidecar_paths.values()),
            rendered_sidecars=rendered_sidecars or None,
            journal_path=journal_path,
        )

    # Stage the recovery receipt before publishing any durable artifact. Publish
    # the parent entry before its enrichment sidecars: an interrupted write can
    # then be incomplete, but never exposes a sidecar whose parent is absent to
    # readers and link validation. A retry reuses the exact staged plan.
    if journal_path is not None and journal is not None:
        if not journal_path.exists():
            write_json_file(journal_path, journal)

    target = session_target(cwd, date_str=date_part, explicit_user=explicit_user, create=True,
                            _mutation_observer=_mutation_observer)
    # Render from the same byte snapshot reported as the mutation preimage.
    # Match read_text_file's universal-newline decoding without a second read.
    preimage = target.path.read_bytes() if target.path.exists() else None
    existing = preimage.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n") if preimage is not None else ""
    if block.rstrip() not in existing:
        if existing.strip():
            new_text = existing.rstrip("\n") + "\n\n" + block
        else:
            new_text = _session_file_prefix(
                existing, date_part, user=target.user
            ) + block
        if not _write_session_file(target.path, new_text, preimage=preimage, observer=_mutation_observer):
            raise FileExistsError(f"Session target was concurrently created: {target.path}")

    if "topics" in rendered_sidecars:
        topic_path = sidecar_paths["topics"]
        existing_topics = read_text_file(topic_path) if topic_path.exists() else ""
        if rendered_sidecars["topics"].rstrip() not in existing_topics:
            topic_records = _split_topic_sidecar_records(
                existing_topics,
                source_path=_topic_target_relative_path(date_part),
                topic_date=date_part,
            )
            topic_records.append(
                _TopicSidecarRecord(
                    text=rendered_sidecars["topics"],
                    entry_id=entry_id,
                    timestamp=ts,
                    topic_date=date_part,
                    source_path=_topic_target_relative_path(date_part),
                    target_path=_topic_target_relative_path(date_part),
                )
            )
            _write_chronological_topic_sidecar_file(topic_path, date_part, topic_records)
    if "links" in rendered_sidecars:
        link_path = sidecar_paths["links"]
        existing_links = read_text_file(link_path) if link_path.exists() else ""
        if rendered_sidecars["links"].rstrip() not in existing_links:
            link_records = _split_link_sidecar_records(
                existing_links,
                source_path=_link_target_relative_path(date_part),
                link_date=date_part,
            )
            link_records.append(
                _LinkSidecarRecord(
                    text=rendered_sidecars["links"],
                    entry_id=entry_id,
                    timestamp=ts,
                    link_date=date_part,
                    source_path=_link_target_relative_path(date_part),
                    target_path=_link_target_relative_path(date_part),
                )
            )
            _write_chronological_link_sidecar_file(link_path, date_part, link_records)

    for kind, adr_path in sidecar_paths.items():
        if not kind.startswith("adr:"):
            continue
        existing_adr = read_text_file(adr_path) if adr_path.exists() else ""
        if existing_adr != rendered_sidecars[kind]:
            write_text_file(adr_path, rendered_sidecars[kind])

    if journal_path is not None and journal is not None:
        if block.rstrip() not in read_text_file(target.path):
            raise RuntimeError(f"decision-sidecar entry verification failed for {target.path}; journal remains pending")
        for kind, sidecar_path in sidecar_paths.items():
            if rendered_sidecars[kind].rstrip() not in read_text_file(sidecar_path):
                raise RuntimeError(f"decision-sidecar {kind} verification failed for {sidecar_path}; journal remains pending")
        journal["status"] = "complete"
        journal["recovered"] = recovering
        journal["receipt"] = {
            "entry_path": str(target.path),
            "sidecar_paths": [str(path) for path in sidecar_paths.values()],
        }
        write_json_file(journal_path, journal)
    return SessionAppendResult(
        ok=True,
        path=target.path,
        entry_id=entry_id,
        timestamp=ts,
        written=True,
        sidecar_paths=tuple(sidecar_paths.values()),
        journal_path=journal_path,
    )


def _auto_captured_branch(workspace_root: Path, cwd: Path | str) -> str | None:
    """The branch to stamp on an entry, or ``None`` when no honest answer exists.

    ``branch:`` records the HEAD of the working tree that owns the memory dir,
    which is only meaningful when the caller is *in* that working tree. When the
    memory dir was reached by walking up out of the caller's own checkout the
    two disagree, and neither HEAD is the right answer: the session is on one
    branch while the entry file lands in another tree's ``.memory-seed`` and
    will be committed on that tree's branch. Two layouts reach it - an untracked
    ``.memory-seed`` seen from a worktree (worktree isolation is a consequence
    of the memory dir being *committed*, not of worktrees as such), and a
    submodule whose superproject owns the memory dir.

    So this omits, on the same principle as the pre-existing detached-HEAD and
    not-a-repository cases: a wrong ``branch:`` is durable append-only history,
    and the caller that actually knows can always pass ``--branch``.

    Note what this deliberately does NOT catch: two agents sharing one checkout.
    Their HEAD is genuinely identical, so git cannot tell them apart - see
    docs/2_Todo/branch-field-provenance.md, which is the open half of the
    question and needs a decision rather than a heuristic.
    """
    lines = _git_capture(workspace_root, "rev-parse", "--abbrev-ref", "HEAD")
    if not lines or not lines[0].strip() or lines[0].strip() == "HEAD":
        return None
    caller = Path(cwd).resolve()
    if caller.is_file():
        caller = caller.parent
    if _git_capture(caller, "rev-parse", "--show-toplevel") != _git_capture(
        workspace_root, "rev-parse", "--show-toplevel"
    ):
        return None
    return lines[0].strip()


def _git_capture(root: Path, *args: str) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.splitlines()


@dataclass(frozen=True)
class SessionReorderResult:
    path: Path
    ok: bool
    changed: bool
    applied: bool
    order_before: tuple[str, ...] = ()
    order_after: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


def session_reorder(
    cwd: Path | str = ".",
    *,
    date_str: str,
    explicit_user: str | None = None,
    apply: bool = False,
) -> SessionReorderResult:
    """Restore chronological order in one day's session file - a pure block
    permutation, never a content edit.

    Entries are `## YYYY-MM-DD HH:MM - title` blocks; the file's bytes are
    split into preamble + entry spans and the spans are stably re-sorted by
    heading timestamp (ties keep their original relative order). Every
    entry's bytes - ids, refs, body - are untouched: order is presentation,
    content is history, so this stays inside the append-only contract. The
    function refuses (ok=False) rather than guess when any `## ` heading
    does not parse as a timestamped entry or the file does not end with a
    newline (both would make a byte-exact permutation ambiguous). Dry-run by
    default; ``apply=True`` writes. Intended for repairing misordered logs
    that block ``session merge-branch``'s chronology gate - run
    ``links check`` after applying.
    """
    target = session_target(cwd, date_str=date_str, explicit_user=explicit_user, create=False)
    path = target.path
    if not path.exists():
        return SessionReorderResult(path=path, ok=False, changed=False, applied=False, issues=(f"no session file for {date_str}",))
    text = read_text_file(path)
    matches = list(_ENTRY_HEADING_RE.finditer(text))
    if not matches:
        return SessionReorderResult(path=path, ok=True, changed=False, applied=False, issues=("no entries found",))

    issues: list[str] = []
    # (timestamp, original_index, bytes). Ties keep their original relative
    # order, matching the stable tie-break every session writer uses - see
    # _session_record_sort_key. Sorting ties on entry_id would be deterministic
    # but arbitrary, and would discard real append order.
    blocks: list[tuple[str, int, str]] = []
    for index, match in enumerate(matches):
        heading = match.group(0)
        parsed = _REORDER_HEADING_RE.match(heading)
        if not parsed:
            issues.append(f"heading is not a timestamped entry: {heading!r}")
            continue
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.start():end]
        if not block.endswith("\n"):
            issues.append(f"entry at {parsed.group(1)} does not end with a newline; permutation would not be byte-exact")
        blocks.append((parsed.group(1), index, block))
    if issues:
        return SessionReorderResult(path=path, ok=False, changed=False, applied=False, issues=tuple(issues))

    preamble = text[: matches[0].start()]
    ordered = sorted(blocks, key=lambda item: (item[0], item[1]))
    order_before = tuple(f"{ts} - {_REORDER_HEADING_RE.match(block.splitlines()[0]).group(2)}" for ts, _i, block in blocks)
    order_after = tuple(f"{ts} - {_REORDER_HEADING_RE.match(block.splitlines()[0]).group(2)}" for ts, _i, block in ordered)
    changed = [item[1] for item in ordered] != [item[1] for item in blocks]
    if not changed:
        return SessionReorderResult(path=path, ok=True, changed=False, applied=False, order_before=order_before, order_after=order_after)

    new_text = preamble + "".join(block for _ts, _i, block in ordered)
    # Byte-exact permutation guarantee: same content, only order differs.
    if sorted(new_text) != sorted(text):
        return SessionReorderResult(
            path=path, ok=False, changed=True, applied=False,
            order_before=order_before, order_after=order_after,
            issues=("internal error: permutation would alter file bytes; refusing",),
        )
    if apply:
        write_text_file(path, new_text)
    return SessionReorderResult(
        path=path, ok=True, changed=True, applied=apply,
        order_before=order_before, order_after=order_after,
    )


def _flat_session_entries(text: str) -> list[_FlatSessionEntry]:
    matches = list(_ENTRY_HEADING_RE.finditer(text))
    entries: list[_FlatSessionEntry] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        entry_text = text[match.start():end].rstrip() + "\n"
        entry_id_match = _ENTRY_ID_RE.search(entry_text)
        initials_match = _USER_INITIALS_RE.search(entry_text)
        entries.append(
            _FlatSessionEntry(
                text=entry_text,
                entry_id=entry_id_match.group(1) if entry_id_match else None,
                user_initials=initials_match.group(1) if initials_match else None,
            )
        )
    return entries


def _participant_slug_by_initials(target_root: Path) -> tuple[dict[str, str], list[str]]:
    mapping: dict[str, str] = {}
    issues: list[str] = []
    for participant in read_project_participants(target_root):
        key = participant.initials.strip()
        if not key:
            continue
        if key in mapping and mapping[key] != participant.slug:
            issues.append(f"duplicate participant initials {key}: {mapping[key]}, {participant.slug}")
        else:
            mapping[key] = participant.slug
    return mapping, issues


def _append_session_entries(path: Path, entries: list[_FlatSessionEntry]) -> None:
    existing = read_text_file(path) if path.exists() else ""
    prefix = existing
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"
    body = "\n".join(entry.text.rstrip() for entry in entries).rstrip() + "\n"
    write_text_file(path, prefix + body)


def migrate_session_layout(cwd: str | Path = ".", dry_run: bool = False) -> SessionLayoutMigrationResult:
    """Migrate legacy flat session files into per-day/per-user files.

    The migration is deliberately conservative: every legacy entry must carry a
    ``user_initials`` value that maps to a ``participants:`` entry in
    ``.memory-seed/project.yaml``. Existing per-user files are appended to only
    when none of the incoming entry IDs already exist there. On apply, each
    migrated flat source is backed up and then removed so permanent dual-read
    compatibility does not create duplicate entry IDs.
    """
    runtime = resolve_runtime(cwd)
    target_root = runtime.workspace_root
    sessions_dir = runtime.memory_dir / "sessions"
    initials_to_slug, participant_issues = _participant_slug_by_initials(target_root)

    grouped: dict[Path, list[_FlatSessionEntry]] = {}
    source_docs: list[SessionDocument] = []
    issues: list[str] = list(participant_issues)

    for doc in iter_session_documents(sessions_dir):
        if doc.layout != "legacy-flat":
            continue
        try:
            text = doc.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(f"{doc.path.name}: unreadable ({exc})")
            continue
        entries = _flat_session_entries(text)
        if not entries:
            continue
        source_docs.append(doc)
        for entry in entries:
            if not entry.user_initials:
                issues.append(f"{doc.path.name}: entry has no user_initials")
                continue
            slug = initials_to_slug.get(entry.user_initials)
            if slug is None:
                issues.append(f"{doc.path.name}: no participant slug for user_initials {entry.user_initials}")
                continue
            target = session_path(sessions_dir, doc.session_date, slug)
            grouped.setdefault(target, []).append(entry)

    if issues:
        return SessionLayoutMigrationResult(changed=False, issues=issues)

    planned = sorted(
        {
            f"{doc.session_date}.md -> {target.relative_to(sessions_dir).as_posix()}"
            for doc in source_docs
            for target in grouped
            if target.parent.name == doc.session_date
        }
    )
    if not grouped:
        return SessionLayoutMigrationResult(changed=False, planned=planned)

    for target, entries in grouped.items():
        if not target.exists():
            continue
        existing = target.read_text(encoding="utf-8")
        existing_ids = set(_ENTRY_ID_RE.findall(existing))
        incoming_ids = {entry.entry_id for entry in entries if entry.entry_id}
        duplicates = sorted(existing_ids & incoming_ids)
        if duplicates:
            issues.append(
                f"{target.relative_to(sessions_dir).as_posix()}: existing entry_id(s) block safe merge: "
                + ", ".join(duplicates)
            )
    if issues:
        return SessionLayoutMigrationResult(changed=False, planned=planned, issues=issues)

    if dry_run:
        return SessionLayoutMigrationResult(changed=False, planned=planned)

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backed_up: list[Path] = []
    migrated: list[str] = []

    for target, entries in sorted(grouped.items(), key=lambda item: item[0].relative_to(sessions_dir).as_posix()):
        user = target.stem
        date_str = target.parent.name
        _ensure_per_user_session_file(target, date_str, user)
        _append_session_entries(target, entries)
        migrated.append(target.relative_to(sessions_dir).as_posix())

    for doc in source_docs:
        backup_relative = Path(MEMORY_DIR_NAME) / "backups" / timestamp / "sessions" / doc.path.name
        backup_path = target_root / backup_relative
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        _copy_text_file(doc.path, backup_path)
        doc.path.unlink()
        backed_up.append(backup_relative)

    return SessionLayoutMigrationResult(
        changed=bool(migrated or backed_up),
        planned=planned,
        migrated=migrated,
        backed_up=backed_up,
    )


def _backup_session_source(target_root: Path, sessions_dir: Path, source: Path, timestamp: str) -> Path:
    source_rel = source.relative_to(sessions_dir)
    backup_relative = Path(MEMORY_DIR_NAME) / "backups" / timestamp / "sessions" / source_rel
    backup_path = target_root / backup_relative
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    _copy_text_file(source, backup_path)
    return backup_relative


def _source_entries_for_append(path: Path) -> list[_FlatSessionEntry]:
    return _flat_session_entries(path.read_text(encoding="utf-8"))


def _hash_id_from_file_frontmatter(text: str) -> str | None:
    match = _FILE_FRONTMATTER_RE.match(text)
    if not match:
        return None
    return _parse_frontmatter_scalars(match.group(1)).get("hash_id")


_SESSION_ENTRY_HEADING_TS_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s+-")


def _session_doc_from_relative_path(rel_path: str) -> tuple[str, str | None, str] | None:
    path = Path(rel_path)
    parts = path.parts
    if len(parts) < 3 or parts[0] != MEMORY_DIR_NAME or parts[1] != "sessions":
        return None
    rest = parts[2:]
    if not rest or rest[0] == "diagrams":
        return None
    if len(rest) == 1:
        match = SESSION_DATE_RE.match(rest[0])
        if not match or not _valid_session_date(match.group(1)):
            return None
        return match.group(1), None, "legacy-flat"
    if len(rest) == 2:
        day_match = SESSION_DAY_DIR_RE.match(rest[0])
        if day_match and rest[1].endswith(".md"):
            date_str = day_match.group(1)
            user = Path(rest[1]).stem
            if _valid_session_date(date_str) and SESSION_USER_SLUG_RE.match(user) and user not in _RESERVED_SESSION_STEMS:
                return date_str, user, "per-user-day"
        month_match = SESSION_MONTH_DIR_RE.match(rest[0])
        date_match = SESSION_DATE_RE.match(rest[1])
        if month_match and date_match:
            month_str = month_match.group(1)
            date_str = date_match.group(1)
            if _valid_session_date(date_str) and date_str.startswith(month_str + "-"):
                return date_str, None, "month-flat"
    if len(rest) == 3:
        month_match = SESSION_MONTH_DIR_RE.match(rest[0])
        day_match = SESSION_DAY_DIR_RE.match(rest[1])
        if month_match and day_match and rest[2].endswith(".md"):
            month_str = month_match.group(1)
            date_str = day_match.group(1)
            user = Path(rest[2]).stem
            if (
                _valid_session_date(date_str)
                and date_str.startswith(month_str + "-")
                and SESSION_USER_SLUG_RE.match(user)
                and user not in _RESERVED_SESSION_STEMS
            ):
                return date_str, user, "month-user"
    return None


def _diagram_doc_from_relative_path(rel_path: str) -> tuple[str | None, str] | None:
    path = Path(rel_path)
    parts = path.parts
    if len(parts) < 4 or parts[0] != MEMORY_DIR_NAME or parts[1] != "sessions" or parts[2] != "diagrams":
        return None
    rest = parts[3:]
    if len(rest) == 1:
        match = SESSION_DATE_RE.match(rest[0])
        if match and _valid_session_date(match.group(1)):
            return match.group(1), "legacy-diagram"
        return None, "legacy-diagram"
    if len(rest) == 2:
        month_match = SESSION_MONTH_DIR_RE.match(rest[0])
        date_match = SESSION_DATE_RE.match(rest[1])
        if month_match and date_match:
            month_str = month_match.group(1)
            date_str = date_match.group(1)
            if _valid_session_date(date_str) and date_str.startswith(month_str + "-"):
                return date_str, "month-diagram"
        return None, "month-diagram"
    return None


_ADR_DIAGRAM_STATUSES = {"not_applicable"}


def known_adr_ids(cwd: Path | str = ".") -> set[str]:
    """ADR ids from ``.memory-seed/decisions/``. The filename IS the id (held
    true across all 38 records at 2026-08-07), so this needs no ADR parser and
    therefore no import of ``adr`` into this module."""
    directory = resolve_runtime(cwd).memory_dir / "decisions"
    if not directory.is_dir():
        return set()
    return {path.stem for path in directory.glob("*.md")}


def adr_head_entry_ids(cwd: Path | str = ".") -> dict[str, str]:
    """``adr_id`` -> the entry_id of its CURRENT authoritative decision.

    This is what anchors an ADR diagram in time. An entry diagram is filed under
    its entry's session date; an ADR has no session, and filing under the day it
    was drawn anchors it to nothing that can go stale. Filing it under the date
    of the decision it draws means the diagram sits beside its ground truth -
    and when the ADR's head later moves to a newer decision, the file date stops
    matching, which is exactly the signal that the picture predates the decision
    it claims to show.

    Only real decision heads are returned: a ``founding:`` pseudo-ref is a
    placeholder for "this concern as recorded in a control file", not a node in
    the lineage, so it has no date to lend. Callers fall back to the heading
    date for those. Silent on any failure - a diagram rule must not be able to
    break `links check` over an unrelated ADR parse error.
    """
    directory = resolve_runtime(cwd).memory_dir / "decisions"
    if not directory.is_dir():
        return {}
    heads: dict[str, str] = {}
    try:
        from .adr import parse_adr, replay_adr
    except ImportError:
        return {}
    for path in sorted(directory.glob("*.md")):
        try:
            head = replay_adr(parse_adr(path)).authoritative_decision
        except Exception:  # noqa: BLE001 - one bad ADR must not blind the rest
            continue
        if head and not head.startswith("founding:"):
            heads[path.stem] = head.split(":", 1)[0]
    return heads


def stale_adr_anchors(cwd: Path | str = ".") -> list[tuple[str, str, str]]:
    """``(adr_id, head, newest_live)`` for ADRs anchored behind their own live chain.

    The rule this enforces: an ADR's summary is a synthesis of every member of its chain that has
    not been completely replaced, and when the most recent authoritative decision that evolves the
    concern shifts, the summary must be regenerated. So an ADR whose newest LIVE member is not the
    decision it rests on is stale by construction - a later decision already moved the concern and
    the record still states the older position.

    Live means not retired by a `replaces` edge. Members joined by `evolves` all stay live, because
    an evolution adds to a position rather than retiring it.

    Reported as a WARNING, never a gate, for the same reason ADR diagram coverage is: a rule that
    turns existing records red on the commit that introduces it is a rule nobody can land. Silent
    on any failure - this must not be able to break `links check` over an unrelated parse error.
    """
    directory = resolve_runtime(cwd).memory_dir / "decisions"
    if not directory.is_dir():
        return []
    try:
        from .adr import adr_membership, parse_adr, replay_adr
        from .retrieval import entry_link_sidecars
    except ImportError:
        return []

    try:
        sidecars = entry_link_sidecars(cwd)
    except Exception:  # noqa: BLE001
        return []
    # A sidecar block declares edges from its OWN entry outward, so the declaring end is the newer
    # one: `<entry>:<ord> --replaces--> <target>` retires the target.
    retired: set[str] = set()
    for entry_id, sidecar in sidecars.items():
        for kind, source_ord, target_entry, target_ord, *_ in sidecar.get("decision_edges", ()):
            if kind == "replaces":
                retired.add(f"{target_entry}:{target_ord}")

    _, timestamps = _known_entry_ids_and_timestamps(resolve_runtime(cwd).memory_dir / "sessions")

    def when(ref: str) -> str:
        return timestamps.get(ref.split(":", 1)[0], "")

    stale: list[tuple[str, str, str]] = []
    for path in sorted(directory.glob("*.md")):
        try:
            record = parse_adr(path)
            state = replay_adr(record)
        except Exception:  # noqa: BLE001 - one bad ADR must not blind the rest
            continue
        head = state.authoritative_decision
        if not head or head.startswith("founding:"):
            continue  # a placeholder head has no chain position to fall behind
        members = {r for r in adr_membership(record) if not r.startswith("founding:")}
        for event in record.events:
            members |= {r for r in (event.supporting_decisions or ())
                        if not r.startswith("founding:")}
        head_timestamp = when(head)
        later = [ref for ref in members - retired if when(ref) > head_timestamp]
        if later:
            stale.append((record.adr_id, head, max(later, key=when)))
    return stale


def _validate_adr_diagram_block(
    rel: str,
    heading_ts: str,
    yaml_block: str,
    section_text: str,
    *,
    adr_id: str,
    file_date: str,
    known_adrs: set[str],
    known_entries: set[str],
    entry_decision_ordinals: dict[str, set[str]],
    adr_head_entries: dict[str, str],
    entry_timestamps: dict[str, str],
    is_latest_review: bool = True,
) -> list[LinkIssue]:
    """An ADR diagram answers 'what shape is this concern?' - and the answer may
    be 'none'. Rules, all mechanical:

    * the ``adr_id`` must resolve to a real ADR (``orphan-diagram``);
    * ``grounded_in`` refs must exist, with a real ordinal on a real entry
      (``dangling-diagram-ref``) - a diagram claiming to draw decisions that do
      not exist is worth less than no diagram;
    * the file date must match the session date of the ADR's CURRENT
      authoritative decision. This is the REVIEW TICK, and the mechanism that
      clears it (JNL, 2026-08-07): an ADR is reviewed once for whether it
      deserves a diagram, the verdict is recorded, and when the ADR later
      EVOLVES onto a new decision the file date stops matching - which is the
      tick being removed and another review being asked for. It is a
      ``needs-diagram-review`` WARNING, never an error: nothing here mandates
      that an ADR have a diagram, so nothing can fail for a project that has
      not adopted the convention. An ADR still at a ``founding:`` placeholder
      has no head date, and falls back to the date the block was drawn;
    * a block must carry Mermaid unless it declares
      ``diagram_status: not_applicable``, which is the sanctioned way to record
      that someone looked and there was nothing structural to draw - the same
      shape as a link sidecar's ``edge_status``.
    """
    issues: list[LinkIssue] = []
    if adr_id not in known_adrs:
        issues.append(LinkIssue(rel, "orphan-diagram", f"adr_id -> {adr_id} (no such ADR)"))
    head_entry = adr_head_entries.get(adr_id)
    head_date = entry_timestamps.get(head_entry, "")[:10] if head_entry else ""
    expected_date, anchor = (
        (head_date, f"its authoritative decision on {head_entry}")
        if head_date
        else (heading_ts[:10], "the date it was drawn (no authoritative decision yet)")
    )
    if is_latest_review and file_date and expected_date and expected_date != file_date:
        issues.append(
            LinkIssue(
                rel,
                "needs-diagram-review",
                f"adr_id {adr_id} was reviewed against {file_date} but its authority is now "
                f"{expected_date} ({anchor}) - the ADR evolved, so look again at whether it "
                "deserves a diagram and re-file the answer under the new date",
                severity="warning",
            )
        )
    for parsed in _frontmatter_list_refs(yaml_block, "grounded_in"):
        if not parsed.ok:
            issues.append(
                LinkIssue(rel, "malformed-diagram", f"grounded_in -> {parsed.raw!r}: {parsed.reason}")
            )
            continue
        if parsed.entry_id not in known_entries:
            issues.append(
                LinkIssue(rel, "dangling-diagram-ref", f"grounded_in -> {parsed.entry_id} (no such entry_id)")
            )
            continue
        if parsed.decision is not None and parsed.decision not in entry_decision_ordinals.get(parsed.entry_id, set()):
            issues.append(
                LinkIssue(
                    rel,
                    "dangling-diagram-ref",
                    f"grounded_in -> {parsed.raw}: {parsed.entry_id} has no {parsed.decision}",
                )
            )
    status = (_parse_frontmatter_scalars(yaml_block).get("diagram_status") or "").strip().lower()
    if status and status not in _ADR_DIAGRAM_STATUSES:
        issues.append(
            LinkIssue(
                rel,
                "malformed-diagram",
                f"adr_id {adr_id} has unknown diagram_status '{status}' "
                f"(expected one of: {', '.join(sorted(_ADR_DIAGRAM_STATUSES))})",
            )
        )
        return issues
    fence_lines = [line.strip() for line in section_text.splitlines() if line.strip().startswith("```")]
    mermaid_opens = sum(1 for line in fence_lines if line.startswith("```mermaid"))
    if status == "not_applicable":
        # An answer of "nothing to draw" that then draws something is a
        # contradiction, not a harmless extra.
        if mermaid_opens:
            issues.append(
                LinkIssue(
                    rel,
                    "malformed-diagram",
                    f"adr_id {adr_id} declares diagram_status: not_applicable but carries a ```mermaid block",
                )
            )
        return issues
    if mermaid_opens == 0:
        issues.append(
            LinkIssue(
                rel,
                "malformed-diagram",
                f"adr_id {adr_id} block has no ```mermaid block and no diagram_status",
            )
        )
    elif len(fence_lines) % 2 != 0:
        issues.append(
            LinkIssue(rel, "malformed-diagram", f"adr_id {adr_id} block has an unbalanced code fence")
        )
    return issues


def _link_doc_from_relative_path(rel_path: str) -> tuple[str | None, str] | None:
    """Classify a path under ``sessions/links``, mirroring ``_diagram_doc_from_relative_path``."""
    path = Path(rel_path)
    parts = path.parts
    if len(parts) < 4 or parts[0] != MEMORY_DIR_NAME or parts[1] != "sessions" or parts[2] != "links":
        return None
    rest = parts[3:]
    if len(rest) == 1:
        match = SESSION_DATE_RE.match(rest[0])
        if match and _valid_session_date(match.group(1)):
            return match.group(1), "legacy-link"
        return None, "legacy-link"
    if len(rest) == 2:
        month_match = SESSION_MONTH_DIR_RE.match(rest[0])
        date_match = SESSION_DATE_RE.match(rest[1])
        if month_match and date_match:
            month_str = month_match.group(1)
            date_str = date_match.group(1)
            if _valid_session_date(date_str) and date_str.startswith(month_str + "-"):
                return date_str, "month-link"
        return None, "month-link"
    return None


def _topic_doc_from_relative_path(rel_path: str) -> tuple[str | None, str] | None:
    """Classify a path under ``sessions/topics``, mirroring the link family."""
    path = Path(rel_path)
    parts = path.parts
    if len(parts) < 4 or parts[0] != MEMORY_DIR_NAME or parts[1] != "sessions" or parts[2] != "topics":
        return None
    rest = parts[3:]
    if len(rest) == 1:
        match = SESSION_DATE_RE.match(rest[0])
        if match and _valid_session_date(match.group(1)):
            return match.group(1), "legacy-topic"
        return None, "legacy-topic"
    if len(rest) == 2:
        month_match = SESSION_MONTH_DIR_RE.match(rest[0])
        date_match = SESSION_DATE_RE.match(rest[1])
        if month_match and date_match:
            month_str = month_match.group(1)
            date_str = date_match.group(1)
            if _valid_session_date(date_str) and date_str.startswith(month_str + "-"):
                return date_str, "month-topic"
        return None, "month-topic"
    return None


def _unfusable_session_path_reason(rel_path: str) -> str:
    """Why the fuse will not touch this path, in words an operator can act on."""
    return (
        "changed under .memory-seed/ but is not recognized by any session/diagram/link/topic/ADR "
        "classifier."
    )



def _fuse_stage_pathspecs(root: Path) -> tuple[str, ...]:
    """Trees the fuse stages after writing: sessions, plus decisions when the project has any.

    ADR records were previously omitted, so the fuse wrote a reconciled record into the working
    tree and `git commit` then took the INDEX - still base content from the reset - silently
    dropping a branch's ADR event. `decisions/` is included only when it exists, because a pathspec
    matching nothing makes `git add` fail, and most projects (and every fixture without ADRs) have
    no such directory.
    """
    specs = [f"{MEMORY_DIR_NAME}/sessions"]
    if (root / MEMORY_DIR_NAME / "decisions").is_dir():
        specs.append(f"{MEMORY_DIR_NAME}/decisions")
    return tuple(specs)


def _is_recognized_session_tree_path(rel_path: str) -> bool:
    """True if a ``.memory-seed/sessions`` path is one the fuse can rebuild from parsed records.

    Used both to decide whether a conflicted path is a session-tree conflict (fusable via
    ``session merge-branch``) versus a foreign conflict (requires manual resolution), and to guard
    the base-reset loop before it discards branch-touched content: a changed path under
    ``sessions/`` that no classifier recognizes must never be silently reset to base, because
    nothing downstream would put it back. Kept as one function so the guard's recognizer set and
    the fuse's handled set cannot drift apart.
    """
    return (
        _session_doc_from_relative_path(rel_path) is not None
        or _diagram_doc_from_relative_path(rel_path) is not None
        or _link_doc_from_relative_path(rel_path) is not None
        or _topic_doc_from_relative_path(rel_path) is not None
        or _is_adr_relative_path(rel_path)
    )


def _is_adr_relative_path(rel_path: str) -> bool:
    """True for an ADR record, the fifth family the fuse rebuilds and the only one outside sessions/.

    Recognizing a path ASSERTS the fuse can rebuild it from parsed records after the base reset, so
    this was reverted once (2026-08-08) when the assertion was false: the reconciled record was
    written to the working tree but the staging step covered only ``sessions/``, so the commit took
    the index - still base content from the reset - and the branch's ADR event was silently lost.
    The staging fix makes the assertion true, and a probe that modifies an existing ADR now merges
    with its event intact. Do not re-open this recognizer without that probe passing.
    """
    prefix = f"{MEMORY_DIR_NAME}/decisions/"
    return rel_path.startswith(prefix) and rel_path.endswith(".md")


def _session_target_relative_path(date_str: str, user: str | None = None) -> str:
    if user:
        return (Path(MEMORY_DIR_NAME) / "sessions" / date_str[:7] / date_str / f"{user}.md").as_posix()
    return (Path(MEMORY_DIR_NAME) / "sessions" / date_str[:7] / f"{date_str}.md").as_posix()


def _diagram_target_relative_path(date_str: str) -> str:
    return (Path(MEMORY_DIR_NAME) / "sessions" / "diagrams" / date_str[:7] / f"{date_str}.md").as_posix()


def _link_target_relative_path(date_str: str) -> str:
    return (Path(MEMORY_DIR_NAME) / "sessions" / "links" / date_str[:7] / f"{date_str}.md").as_posix()


def _topic_target_relative_path(date_str: str) -> str:
    return (Path(MEMORY_DIR_NAME) / "sessions" / "topics" / date_str[:7] / f"{date_str}.md").as_posix()


def _split_entry_records(text: str, *, source_path: str, session_date: str, user: str | None) -> list[_SessionEntryRecord]:
    matches = list(_ENTRY_HEADING_RE.finditer(text))
    records: list[_SessionEntryRecord] = []
    target_path = _session_target_relative_path(session_date, user)
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        entry_text = text[match.start():end].rstrip() + "\n"
        heading_line = match.group(0)
        timestamp_match = _SESSION_ENTRY_HEADING_TS_RE.match(heading_line)
        timestamp = timestamp_match.group(1) if timestamp_match else None
        yaml_match = _FENCED_YAML_RE.search(entry_text)
        yaml_block = yaml_match.group(1) if yaml_match else ""
        entry_id_match = _ENTRY_ID_RE.search(yaml_block)
        scalars = _parse_frontmatter_scalars(yaml_block)
        records.append(
            _SessionEntryRecord(
                text=entry_text,
                entry_id=entry_id_match.group(1) if entry_id_match else None,
                timestamp=timestamp,
                session_date=session_date,
                branch=scalars.get("branch"),
                source_path=source_path,
                target_path=target_path,
                user=user,
            )
        )
    return records


def _session_file_prefix(text: str, date_str: str, *, user: str | None = None) -> str:
    first_heading = _ENTRY_HEADING_RE.search(text)
    if first_heading:
        prefix = text[:first_heading.start()].rstrip()
        if prefix:
            return prefix + "\n\n"
    if user:
        return ""
    return (
        "---\n"
        "tags:\n"
        "  - session-log\n"
        "  - memory-seed\n"
        f"session_date: {date_str}\n"
        "---\n\n"
    )


def _diagram_file_prefix(text: str, date_str: str) -> str:
    first_heading = _ENTRY_HEADING_RE.search(text)
    if first_heading:
        prefix = text[:first_heading.start()].rstrip()
        if prefix:
            return prefix + "\n\n"
    return (
        "---\n"
        "tags:\n"
        "  - session-log-diagrams\n"
        f"diagram_date: {date_str}\n"
        "---\n\n"
    )


def _link_file_prefix(text: str, date_str: str) -> str:
    first_heading = _ENTRY_HEADING_RE.search(text)
    if first_heading:
        prefix = text[:first_heading.start()].rstrip()
        if prefix:
            return prefix + "\n\n"
    return (
        "---\n"
        "tags:\n"
        "  - session-log-links\n"
        f"link_date: {date_str}\n"
        "---\n\n"
    )


def _topic_file_prefix(text: str, date_str: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[: end + 4].rstrip() + "\n\n"
    return (
        "---\n"
        "tags:\n"
        "  - session-log-topics\n"
        f"topic_date: {date_str}\n"
        "---\n\n"
    )


def _split_diagram_records(text: str, *, source_path: str, diagram_date: str | None) -> list[_DiagramSidecarRecord]:
    blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
    records: list[_DiagramSidecarRecord] = []
    for index, block in enumerate(blocks):
        section_end = blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
        block_text = text[block.start():section_end].rstrip() + "\n"
        timestamp, yaml_block = block.groups()
        entry_id_match = _ENTRY_ID_RE.search(yaml_block)
        adr_id = (_parse_frontmatter_scalars(yaml_block).get("adr_id") or "").strip() or None
        target_date = diagram_date or timestamp[:10]
        records.append(
            _DiagramSidecarRecord(
                text=block_text,
                entry_id=entry_id_match.group(1) if entry_id_match else None,
                adr_id=adr_id,
                timestamp=timestamp,
                diagram_date=diagram_date,
                source_path=source_path,
                target_path=_diagram_target_relative_path(target_date),
            )
        )
    return records


def _split_link_sidecar_records(text: str, *, source_path: str, link_date: str | None) -> list[_LinkSidecarRecord]:
    blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
    records: list[_LinkSidecarRecord] = []
    for index, block in enumerate(blocks):
        section_end = blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
        block_text = text[block.start():section_end].rstrip() + "\n"
        timestamp, yaml_block = block.groups()
        entry_id_match = _ENTRY_ID_RE.search(yaml_block)
        target_date = link_date or timestamp[:10]
        records.append(
            _LinkSidecarRecord(
                text=block_text,
                entry_id=entry_id_match.group(1) if entry_id_match else None,
                timestamp=timestamp,
                link_date=link_date,
                source_path=source_path,
                target_path=_link_target_relative_path(target_date),
            )
        )
    return records


def _split_topic_sidecar_records(
    text: str, *, source_path: str, topic_date: str | None
) -> list[_TopicSidecarRecord]:
    blocks = list(_ENTRY_TS_YAML_RE.finditer(text))
    records: list[_TopicSidecarRecord] = []
    for index, block in enumerate(blocks):
        section_end = blocks[index + 1].start() if index + 1 < len(blocks) else len(text)
        block_text = text[block.start():section_end].rstrip() + "\n"
        timestamp, yaml_block = block.groups()
        entry_id_match = _ENTRY_ID_RE.search(yaml_block)
        target_date = topic_date or timestamp[:10]
        records.append(
            _TopicSidecarRecord(
                text=block_text,
                entry_id=entry_id_match.group(1) if entry_id_match else None,
                timestamp=timestamp,
                topic_date=topic_date,
                source_path=source_path,
                target_path=_topic_target_relative_path(target_date),
            )
        )
    return records


def _git_lines(root: Path, args: Sequence[str]) -> tuple[int, list[str]]:
    code, text = _git_text(root, args)
    if code != 0 or not text:
        return code, []
    return code, [line for line in text.splitlines() if line.strip()]


_GIT_SHOW_DECODE_ERROR = object()


def _git_show_text(root: Path, ref: str, rel_path: str) -> str | None | object:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "show", f"{ref}:{rel_path}"],
            capture_output=True,
            text=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return _GIT_SHOW_DECODE_ERROR


def _git_ref_paths(root: Path, ref: str) -> list[str]:
    code, lines = _git_lines(
        root,
        (
            "ls-tree", "-r", "--name-only", ref, "--",
            f"{MEMORY_DIR_NAME}/sessions", f"{MEMORY_DIR_NAME}/decisions",
        ),
    )
    if code != 0:
        return []
    return lines


def _changed_session_paths(root: Path, base: str, branch: str) -> set[str] | None:
    """Session/diagram/link/topic paths changed on ``branch`` relative to its merge-base with ``base``.

    Uses a three-dot diff (``base...branch`` == merge-base(base, branch)..branch) so only the
    branch's own additions are in scope. Two-dot would also surface base's post-divergence session
    appends - which matters here because every integration merge appends to the same dated files.
    Scoping the branch-side record walk to this set keeps fuse from validating unchanged base-tree
    files (e.g. legacy pre-schema logs that carry no entry_id) that were never part of the branch.

    Returns ``None`` when the diff command itself fails (e.g. no merge-base / unrelated histories),
    distinct from a legitimate empty diff (empty set). Callers must treat ``None`` as an error rather
    than "nothing changed", or a git failure would silently filter out every branch record and make
    the fuse report success while importing nothing.
    """
    code, lines = _git_lines(
        root,
        (
            "diff", "--name-only", f"{base}...{branch}", "--",
            f"{MEMORY_DIR_NAME}/sessions", f"{MEMORY_DIR_NAME}/decisions",
        ),
    )
    if code != 0:
        return None
    return set(lines)


def _entry_records_from_ref(
    root: Path,
    ref: str,
    *,
    only_paths: set[str] | None = None,
    decode_issues: list[str] | None = None,
) -> list[_SessionEntryRecord]:
    records: list[_SessionEntryRecord] = []
    for rel_path in _git_ref_paths(root, ref):
        if only_paths is not None and rel_path not in only_paths:
            continue
        doc = _session_doc_from_relative_path(rel_path)
        if doc is None:
            continue
        date_str, user, _layout = doc
        text = _git_show_text(root, ref, rel_path)
        if text is _GIT_SHOW_DECODE_ERROR:
            if decode_issues is not None:
                decode_issues.append(f"could not decode {rel_path} as UTF-8")
            continue
        if text is None:
            continue
        records.extend(_split_entry_records(text, source_path=rel_path, session_date=date_str, user=user))
    return records


def _entries_from_ref(root: Path, ref: str) -> dict[str, _SessionEntryRecord]:
    entries: dict[str, _SessionEntryRecord] = {}
    for record in _entry_records_from_ref(root, ref):
        if record.entry_id and record.entry_id not in entries:
            entries[record.entry_id] = record
    return entries


def _sidecar_records_from_ref(
    root: Path,
    ref: str,
    *,
    only_paths: set[str] | None = None,
    decode_issues: list[str] | None = None,
) -> list[_DiagramSidecarRecord]:
    records: list[_DiagramSidecarRecord] = []
    for rel_path in _git_ref_paths(root, ref):
        if only_paths is not None and rel_path not in only_paths:
            continue
        doc = _diagram_doc_from_relative_path(rel_path)
        if doc is None:
            continue
        diagram_date, _layout = doc
        text = _git_show_text(root, ref, rel_path)
        if text is _GIT_SHOW_DECODE_ERROR:
            if decode_issues is not None:
                decode_issues.append(f"could not decode {rel_path} as UTF-8")
            continue
        if text is None:
            continue
        records.extend(_split_diagram_records(text, source_path=rel_path, diagram_date=diagram_date))
    return records


def _sidecars_from_ref(root: Path, ref: str) -> dict[str, _DiagramSidecarRecord]:
    sidecars: dict[str, _DiagramSidecarRecord] = {}
    for record in _sidecar_records_from_ref(root, ref):
        if record.entry_id and record.entry_id not in sidecars:
            sidecars[record.entry_id] = record
    return sidecars


def _link_sidecar_records_from_ref(
    root: Path,
    ref: str,
    *,
    only_paths: set[str] | None = None,
    decode_issues: list[str] | None = None,
) -> list[_LinkSidecarRecord]:
    records: list[_LinkSidecarRecord] = []
    for rel_path in _git_ref_paths(root, ref):
        if only_paths is not None and rel_path not in only_paths:
            continue
        doc = _link_doc_from_relative_path(rel_path)
        if doc is None:
            continue
        link_date, _layout = doc
        text = _git_show_text(root, ref, rel_path)
        if text is _GIT_SHOW_DECODE_ERROR:
            if decode_issues is not None:
                decode_issues.append(f"could not decode {rel_path} as UTF-8")
            continue
        if text is None:
            continue
        records.extend(_split_link_sidecar_records(text, source_path=rel_path, link_date=link_date))
    return records


def _link_sidecars_from_ref(root: Path, ref: str) -> dict[tuple[str, str], _LinkSidecarRecord]:
    """Blocks keyed by (entry_id, heading timestamp) - one entry may carry
    several dated blocks, each an immutable declaration (see _plan_session_fuse)."""
    sidecars: dict[tuple[str, str], _LinkSidecarRecord] = {}
    for record in _link_sidecar_records_from_ref(root, ref):
        if record.entry_id:
            key = (record.entry_id, record.timestamp or "")
            if key not in sidecars:
                sidecars[key] = record
    return sidecars


def _topic_sidecar_records_from_ref(
    root: Path,
    ref: str,
    *,
    only_paths: set[str] | None = None,
    decode_issues: list[str] | None = None,
) -> list[_TopicSidecarRecord]:
    records: list[_TopicSidecarRecord] = []
    for rel_path in _git_ref_paths(root, ref):
        if only_paths is not None and rel_path not in only_paths:
            continue
        doc = _topic_doc_from_relative_path(rel_path)
        if doc is None:
            continue
        topic_date, _layout = doc
        text = _git_show_text(root, ref, rel_path)
        if text is _GIT_SHOW_DECODE_ERROR:
            if decode_issues is not None:
                decode_issues.append(f"could not decode {rel_path} as UTF-8")
            continue
        if text is None:
            continue
        records.extend(_split_topic_sidecar_records(text, source_path=rel_path, topic_date=topic_date))
    return records


def _working_tree_entries(root: Path, rel_path: str, *, date_str: str, user: str | None) -> list[_SessionEntryRecord]:
    path = root / rel_path
    if not path.exists():
        return []
    text = read_text_file(path)
    return _split_entry_records(text, source_path=rel_path, session_date=date_str, user=user)


def _working_tree_sidecars(root: Path, rel_path: str, *, diagram_date: str) -> list[_DiagramSidecarRecord]:
    path = root / rel_path
    if not path.exists():
        return []
    text = read_text_file(path)
    return _split_diagram_records(text, source_path=rel_path, diagram_date=diagram_date)


def _working_tree_link_sidecars(root: Path, rel_path: str, *, link_date: str) -> list[_LinkSidecarRecord]:
    path = root / rel_path
    if not path.exists():
        return []
    text = read_text_file(path)
    return _split_link_sidecar_records(text, source_path=rel_path, link_date=link_date)


def _ref_has_path(root: Path, ref: str, rel_path: str) -> bool:
    code, _ = _git_text(root, ("cat-file", "-e", f"{ref}:{rel_path}"))
    return code == 0


def _fuse_existing_side_phrase(
    root: Path,
    plan: "_SessionFusePlan",
    target_rel: str,
    *,
    working_tree_is_base: bool,
) -> tuple[str, bool]:
    """Name the copy the apply phase validated as the "existing" side of ``target_rel``.

    Apply-phase checks read the WORKING TREE, which is often not the branch
    being merged. ``session_merge_branch`` and ``session_prepare_pr_branch``
    reset every branch-touched session path that also exists on base back to
    base's committed content before applying, so for those paths a refusal about
    "existing" records is a repair job on BASE, not on the branch. Unattributed,
    exactly that refusal sent a real repair onto the branch on 2026-08-09 and
    deadlocked it.

    Two conditions gate the base claim, not one: the caller must have performed
    the reset (``working_tree_is_base``) AND the path must exist on base. A
    branch-new file is present in the working tree only because git's merge put
    the BRANCH's copy there, and a standalone ``session fuse --apply`` after a
    raw ``git merge --no-ff --no-commit`` validates git's merge result. Claiming
    "base" for either would just mirror the misdirection.

    Returns ``(phrase, is_base)``.
    """
    if working_tree_is_base and _ref_has_path(root, plan.base_commit, target_rel):
        return (
            f"the BASE side - the committed content at {plan.base_commit[:7]} this merge reset the path to",
            True,
        )
    if working_tree_is_base:
        return (f"the working-tree copy, which branch {plan.source_label} contributed", False)
    return ("the current working-tree copy, which is git's in-progress merge result", False)


def _fuse_existing_note(
    root: Path, plan: "_SessionFusePlan", target_rel: str, *, working_tree_is_base: bool
) -> str:
    """Attribution tail for a refusal about the state of the EXISTING copy."""
    phrase, is_base = _fuse_existing_side_phrase(
        root, plan, target_rel, working_tree_is_base=working_tree_is_base
    )
    if is_base:
        return (
            f" (validated against {phrase}; a repair to this file must land on base "
            "before any branch touching it can merge)"
        )
    return f" (validated against {phrase})"


def _fuse_immutable_note(
    root: Path, plan: "_SessionFusePlan", target_rel: str, *, working_tree_is_base: bool
) -> str:
    """Attribution tail for a refusal comparing an existing record to an imported one."""
    phrase, _is_base = _fuse_existing_side_phrase(
        root, plan, target_rel, working_tree_is_base=working_tree_is_base
    )
    return f" (existing copy: {phrase}; the differing record comes from branch {plan.source_label})"


def _fuse_imported_note(plan: "_SessionFusePlan") -> str:
    """Attribution tail for a refusal about the IMPORTED records' ordering.

    The existing records were already validated as chronological one check
    earlier, so the disorder is contributed by the imported side.
    """
    return f" (the out-of-order records are imported from branch {plan.source_label}; the existing copy validated clean)"


def _working_tree_topic_sidecars(root: Path, rel_path: str, *, topic_date: str) -> list[_TopicSidecarRecord]:
    path = root / rel_path
    if not path.exists():
        return []
    text = read_text_file(path)
    return _split_topic_sidecar_records(text, source_path=rel_path, topic_date=topic_date)


# The one ordering every session-file writer uses. Timestamps are fixed-width,
# so lexicographic equals chronological.
#
# Ties are broken by INPUT ORDER, not by any field. Heading stamps are
# minute-resolution, so ties are common, and callers build the list as
# [existing-file-order..., incoming...]:
#
#   * `sorted` is stable, so entries already in the file keep their relative
#     order - a fuse never re-positions history it did not touch;
#   * incoming entries land after existing ones sharing that minute, which is
#     what "append" means;
#   * both inputs are themselves deterministic (file order; `import_entries` is
#     pre-sorted by (timestamp, entry_id)), so the result is reproducible.
#
# Tie-breaking on entry_id instead would be deterministic but semantically
# arbitrary - ids are metadata hashes, so it reorders same-minute entries into a
# meaningless sequence and discards the append order, which is real evidence of
# what happened first.
def _session_record_sort_key(
    record: _SessionEntryRecord | _DiagramSidecarRecord | _LinkSidecarRecord | _TopicSidecarRecord,
) -> tuple[str]:
    return (record.timestamp or "",)


def _records_are_chronological(
    records: Sequence[_SessionEntryRecord | _DiagramSidecarRecord | _LinkSidecarRecord | _TopicSidecarRecord],
) -> bool:
    timestamps = [record.timestamp for record in records]
    if any(timestamp is None for timestamp in timestamps):
        return False
    return list(timestamps) == sorted(timestamps)


def _write_chronological_session_file(path: Path, date_str: str, records: Sequence[_SessionEntryRecord], *, user: str | None = None) -> None:
    existing_text = read_text_file(path) if path.exists() else ""
    prefix = _session_file_prefix(existing_text, date_str, user=user)
    ordered = sorted(records, key=_session_record_sort_key)
    # Records are rstripped, so a double newline leaves exactly one blank line
    # between entries - the same separation a hand-appended log has. A single
    # "\n" here butts each heading against the previous entry's last line.
    body = "\n\n".join(record.text.rstrip() for record in ordered).rstrip()
    write_text_file(path, prefix + body + "\n")


def _write_chronological_diagram_file(path: Path, date_str: str, records: Sequence[_DiagramSidecarRecord]) -> None:
    existing_text = read_text_file(path) if path.exists() else ""
    prefix = _diagram_file_prefix(existing_text, date_str)
    ordered = sorted(records, key=_session_record_sort_key)
    # Same blank-line separation contract as the session-file writer above.
    body = "\n\n".join(record.text.rstrip() for record in ordered).rstrip()
    write_text_file(path, prefix + body + "\n")


def _write_chronological_link_sidecar_file(path: Path, date_str: str, records: Sequence[_LinkSidecarRecord]) -> None:
    existing_text = read_text_file(path) if path.exists() else ""
    prefix = _link_file_prefix(existing_text, date_str)
    ordered = sorted(records, key=_session_record_sort_key)
    # Same blank-line separation contract as the session-file writer above.
    body = "\n\n".join(record.text.rstrip() for record in ordered).rstrip()
    write_text_file(path, prefix + body + "\n")


def _write_chronological_topic_sidecar_file(path: Path, date_str: str, records: Sequence[_TopicSidecarRecord]) -> None:
    existing_text = read_text_file(path) if path.exists() else ""
    prefix = _topic_file_prefix(existing_text, date_str)
    ordered = sorted(records, key=_session_record_sort_key)
    body = "\n\n".join(record.text.rstrip() for record in ordered).rstrip()
    write_text_file(path, prefix + body + "\n")


# The authored spelling a writer emits for each canonical retract kind. Readers
# accept five spellings (`supersedes`/`related` are legacy aliases); writers emit
# one, the same discipline `replaces` has carried since the 2026-07-24 rename.
_RETRACT_AUTHORED_KIND = {"replaces": "replaces", "evolves": "evolves", "related": "related_entries"}
# What a retype may name: an evolution TYPE (which implies the `evolves:` key and
# rides as a trailing token) or an edge KIND (which names the key outright).
_RETYPE_KEYS = {
    "replaces": "replaces",
    "supersedes": "replaces",
    "evolves": "evolves",
    "related": "related_entries",
    "related_entries": "related_entries",
}
_LINK_HEADING_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


def _link_ref_token(ref: ListRef) -> str:
    """Render one parsed ref back to its authored spelling.

    Arrow prefix first, type suffix last - the order `_parse_list_ref_multi`
    peels them off in, so a token round-trips through the parser unchanged.
    """
    body = ref.entry_id
    if ref.decision:
        body = f"{body}:{ref.decision}"
    if ref.source_decision:
        body = f"{ref.source_decision} -> {body}"
    if ref.evolution_type:
        body = f"{body} ({ref.evolution_type})"
    return body


@dataclass(frozen=True)
class _DeclaredEdgeIndex:
    entry_timestamps: dict[str, str]
    entry_edges: dict[str, set[tuple[str, str]]]
    decision_edges: dict[str, set[tuple[str, str, str, str]]]
    dates: dict[tuple[str, tuple], str]


def _declared_lifecycle_edges(sessions_dir: Path) -> _DeclaredEdgeIndex:
    """Write-time twin of the declaration bookkeeping inside ``check_session_links``.

    Same two surfaces (entry YAML and link sidecars), same identity - entry-level
    ignores the source ordinal, decision-level is the exact 4-tuple - and the same
    first-declaration-wins date, with the entry pass running first so an edge
    authored in an entry's own YAML dates from that entry. Existing at all is the
    point: a retract must name an edge the corpus really declared, and the write
    path has to answer that question BEFORE it appends, using the same vocabulary
    the checker would use afterwards. Best-effort like ``existing_refines_targets``:
    an unreadable file is skipped rather than blocking a write, because
    ``links check`` re-derives all of this and remains the authoritative surface.
    """
    entry_timestamps: dict[str, str] = {}
    entry_edges: dict[str, set[tuple[str, str]]] = {}
    decision_edges: dict[str, set[tuple[str, str, str, str]]] = {}
    dates: dict[tuple[str, tuple], str] = {}

    def absorb(yaml_block: str, source_id: str, declared_date: str) -> None:
        for key, kind in (
            ("replaces", "replaces"),
            ("supersedes", "replaces"),
            ("evolves", "evolves"),
            ("related_entries", "related"),
        ):
            for parsed in _frontmatter_list_refs(yaml_block, key):
                if not parsed.ok:
                    continue
                identity: tuple
                if parsed.decision is None:
                    identity = (kind, parsed.entry_id)
                    entry_edges.setdefault(source_id, set()).add(identity)
                else:
                    identity = (kind, parsed.source_decision or "", parsed.entry_id, parsed.decision)
                    decision_edges.setdefault(source_id, set()).add(identity)
                dates.setdefault((source_id, identity), declared_date)

    def blocks(path: Path) -> list[tuple[str, str]]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return []
        return _ENTRY_TS_YAML_RE.findall(text)

    for doc in iter_session_documents(sessions_dir):
        for heading_ts, yaml_block in blocks(doc.path):
            found = _ENTRY_ID_RE.search(yaml_block)
            if not found:
                continue
            entry_timestamps.setdefault(found.group(1), heading_ts)
            absorb(yaml_block, found.group(1), heading_ts[:10])
    for link_doc in iter_link_sidecar_documents(sessions_dir):
        if link_doc.malformed_reason:
            continue
        file_date = link_doc.link_date or ""
        for heading_ts, yaml_block in blocks(link_doc.path):
            found = _ENTRY_ID_RE.search(yaml_block)
            if not found:
                continue
            absorb(yaml_block, found.group(1), file_date or heading_ts[:10])
    return _DeclaredEdgeIndex(entry_timestamps, entry_edges, decision_edges, dates)


def apply_link_retract(
    cwd: str | Path = ".",
    *,
    from_entry: str,
    kind: str,
    ref: str,
    retype: str | None = None,
    note: str | None = None,
    date_pin: str | None = None,
    timestamp: str | None = None,
    dry_run: bool = False,
) -> LinkRetractResult:
    """Append one `retracts:` correction block, optionally re-typing the edge.

    Retract-and-retype is the mandated append-only fix for
    ``multiple-refines-successors``, ``unknown-evolution-type`` and
    ``untyped-evolves``: the published block is never reopened, so the correction
    is a fresh block that names the old edge in ``retracts:`` and re-authors it
    under the key it should have had. Every such block was hand-formatted markdown
    until this writer existed.

    The block lands in the SOURCE entry's dated link sidecar under a fresh
    authoring wall-clock heading (block identity is ``(entry_id, heading
    timestamp)``, so a later correction joins the same entry rather than colliding
    with it). A comma multi-ordinal ``ref`` (``mse_x:d1,d3``) fans out to one
    retract line per ordinal, because ``_parse_retract`` refuses a retract that
    names more than one edge, while the re-authored line keeps the comma form,
    which the ordinary ref grammar allows.

    Refuses BEFORE writing anything - malformed kind or ref, unknown source entry,
    an edge the corpus never declared (the checker's ``dangling-retract``), a
    retraction that pre-dates its declaration (``retract-before-declaration``), a
    ``--date-pin`` that is not the declaration date, and a ``refines`` retype whose
    successor slot another entry already holds.
    """
    runtime = resolve_runtime(cwd)
    sessions_dir = runtime.memory_dir / "sessions"
    issues: list[str] = []

    def refusal() -> LinkRetractResult:
        return LinkRetractResult(
            ok=False,
            written=False,
            path=None,
            entry_id=from_entry,
            timestamp=None,
            rendered=None,
            issues=tuple(issues),
        )

    authored = kind.strip()
    canonical_kind = _RETRACT_KINDS.get(authored)
    if canonical_kind is None:
        issues.append(
            f"kind {authored!r} is not retractable (expected one of: {', '.join(sorted(_RETRACT_KINDS))})"
        )
    refs = _parse_list_ref_multi(ref)
    for item in refs:
        if not item.ok:
            issues.append(f"ref {item.raw!r}: {item.reason}")
    if date_pin is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_pin.strip()):
        issues.append(f"date-pin {date_pin!r} is not YYYY-MM-DD")
    retype_key: str | None = None
    retype_type: str | None = None
    if retype is not None:
        cleaned = retype.strip()
        if cleaned in EVOLUTION_TYPES:
            retype_key, retype_type = "evolves", cleaned
        elif cleaned in _RETYPE_KEYS:
            retype_key = _RETYPE_KEYS[cleaned]
        else:
            issues.append(
                f"retype {cleaned!r} is neither an edge kind ({', '.join(sorted(set(_RETYPE_KEYS.values())))}) "
                f"nor an evolution type ({', '.join(EVOLUTION_TYPES)})"
            )
    stamp = (timestamp or datetime.now().strftime("%Y-%m-%d %H:%M")).strip()
    if not _LINK_HEADING_TS_RE.match(stamp):
        issues.append(f"timestamp {stamp!r} is not 'YYYY-MM-DD HH:MM'")
    if issues:
        return refusal()

    index = _declared_lifecycle_edges(sessions_dir)
    entry_ts = index.entry_timestamps.get(from_entry)
    if entry_ts is None:
        issues.append(f"from_entry {from_entry}: no such entry_id - a retract is authored by the edge's SOURCE entry")
        return refusal()
    date_str = entry_ts[:10]
    pin = date_pin.strip() if date_pin else None

    for item in refs:
        identity: tuple
        if item.decision is None:
            identity = (canonical_kind, item.entry_id)
            declared = index.entry_edges.get(from_entry, set())
        else:
            identity = (canonical_kind, item.source_decision or "", item.entry_id, item.decision)
            declared = index.decision_edges.get(from_entry, set())
        target = f"{item.entry_id}{':' + item.decision if item.decision else ''}"
        if identity not in declared:
            issues.append(
                f"retracts -> {authored} {_link_ref_token(item)}: {from_entry} never declared a "
                f"{canonical_kind} edge to {target} - nothing to retract"
            )
            continue
        declared_date = index.dates.get((from_entry, identity), "")
        if not declared_date:
            continue
        if date_str < declared_date:
            issues.append(
                f"retracts -> {authored} {_link_ref_token(item)}: would be filed {date_str} but the edge was "
                f"first declared {declared_date}; a retraction cannot pre-date the edge it removes"
            )
        if pin and pin != declared_date:
            issues.append(
                f"date-pin {pin} is not the declaration date of {canonical_kind} {target} "
                f"(first declared {declared_date}); the pin names the ORIGINAL declaration"
            )
    if retype_type == "refines":
        # Write-time half of the one-refines-successor cap. The holder that
        # matters is a DIFFERENT source entry: when the slot is held by the very
        # edge being retracted here, this call IS the retype, not a conflict.
        taken = existing_refines_targets(sessions_dir)
        for item in refs:
            holder = taken.get((item.entry_id, item.decision or "d1"))
            if holder and holder != from_entry:
                issues.append(
                    f"retype refines refused: {item.entry_id}:{item.decision or 'd1'} is already refined by "
                    f"{holder}; a decision has at most one refines successor"
                )
    if issues:
        return refusal()

    rel = _link_target_relative_path(date_str)
    path = runtime.workspace_root / rel
    existing = read_text_file(path) if path.exists() else ""
    if existing.strip():
        frontmatter = _FILE_FRONTMATTER_RE.match(existing)
        scalars = _parse_frontmatter_scalars(frontmatter.group(1)) if frontmatter else {}
        if scalars.get("link_date") and scalars["link_date"] != date_str:
            issues.append(f"{rel}: existing link_date {scalars['link_date']} does not match {date_str}")
        body_after_frontmatter = existing[frontmatter.end():] if frontmatter else existing
        if body_after_frontmatter.strip() and not _ENTRY_TS_YAML_RE.search(existing):
            # Rewriting the file from parsed records would silently drop content
            # the parser cannot see, so an unparseable sidecar refuses the write.
            issues.append(f"{rel}: existing link sidecar has no parseable '## <timestamp>' + ```yaml blocks")
        for heading_ts, yaml_block in _ENTRY_TS_YAML_RE.findall(existing):
            found = _ENTRY_ID_RE.search(yaml_block)
            if heading_ts == stamp and found and found.group(1) == from_entry:
                issues.append(
                    f"{rel}: a link block for {from_entry} already carries heading timestamp {stamp}; "
                    "block identity is (entry_id, heading timestamp) - pass a distinct timestamp"
                )
        if issues:
            return refusal()

    retract_items = [
        f"{_RETRACT_AUTHORED_KIND[canonical_kind]} {_link_ref_token(item)}" + (f" ({pin})" if pin else "")
        for item in refs
    ]
    reauthored: str | None = None
    if retype_key:
        base = refs[0]
        ordinals = [item.decision for item in refs if item.decision]
        token = base.entry_id
        if ordinals:
            token = f"{token}:{','.join(ordinals)}"
        if base.source_decision:
            token = f"{base.source_decision} -> {token}"
        if retype_type:
            token = f"{token} ({retype_type})"
        reauthored = token

    lines = [
        f"## {stamp} - edge retracted{' and retyped' if retype_key else ''}",
        "",
        "```yaml",
        f"entry_id: {from_entry}",
        "retracts:",
    ]
    lines.extend(f"  - {item}" for item in retract_items)
    if retype_key and reauthored:
        lines.append(f"{retype_key}:")
        lines.append(f"  - {reauthored}")
    if note:
        lines.append(f"note: {note.strip()}")
    lines.extend(["```", ""])
    block = "\n".join(lines) + "\n"

    result = LinkRetractResult(
        ok=True,
        written=False,
        path=path,
        entry_id=from_entry,
        timestamp=stamp,
        rendered=block,
        retracted=tuple(retract_items),
        reauthored=reauthored,
        reauthored_key=retype_key,
    )
    if dry_run:
        return result

    path.parent.mkdir(parents=True, exist_ok=True)
    records = _split_link_sidecar_records(existing, source_path=rel, link_date=date_str)
    records.append(
        _LinkSidecarRecord(
            text=block,
            entry_id=from_entry,
            timestamp=stamp,
            link_date=date_str,
            source_path=rel,
            target_path=rel,
        )
    )
    _write_chronological_link_sidecar_file(path, date_str, records)
    return LinkRetractResult(
        ok=True,
        written=True,
        path=path,
        entry_id=from_entry,
        timestamp=stamp,
        rendered=block,
        retracted=result.retracted,
        reauthored=reauthored,
        reauthored_key=retype_key,
    )


def _git_dir(root: Path) -> Path | None:
    code, git_dir = _git_text(root, ("rev-parse", "--git-dir"))
    if code != 0 or not git_dir:
        return None
    path = Path(git_dir)
    if not path.is_absolute():
        path = root / path
    return path


def _stamp_memory_entry_trailers(root: Path, planned_entries: Sequence[str]) -> list[str]:
    """Append ``Memory-Entry: <entry_id>`` trailers to the prepared MERGE_MSG.

    Takes the fuse's planned-entry lines (``"<entry_id> <timestamp> -> <path>"``),
    keeps the first occurrence of each well-formed id (no cap - a partial list
    would make ``find_trailer_commits`` silently miss entries), and appends one
    trailer line per id below the existing message content. Returns the stamped
    ids; returns ``[]`` without raising on any failure so trailer stamping can
    never abort a merge.
    """
    stamped: list[str] = []
    for planned in planned_entries:
        entry_id = planned.split(" ", 1)[0]
        if entry_id and entry_id not in stamped and _TRAILER_ENTRY_ID_RE.fullmatch(entry_id):
            stamped.append(entry_id)
    if not stamped:
        return []
    git_dir = _git_dir(root)
    if git_dir is None:
        return []
    merge_msg = git_dir / "MERGE_MSG"
    try:
        message = merge_msg.read_text(encoding="utf-8") if merge_msg.exists() else ""
    except (OSError, UnicodeDecodeError):
        return []
    if not message.strip():
        return []
    # Dedupe against Memory-Entry trailers already in the message (a hook may
    # have stamped some) so none is written twice.
    already = {
        line.strip()[len("Memory-Entry:"):].strip()
        for line in message.splitlines()
        if line.strip().startswith("Memory-Entry:")
    }
    missing = [entry_id for entry_id in stamped if entry_id not in already]
    if not missing:
        return stamped
    trailer_block = "".join(f"Memory-Entry: {entry_id}\n" for entry_id in missing)
    body = message.rstrip("\n")
    last_line = body.rsplit("\n", 1)[-1] if body else ""
    # Append CONTIGUOUSLY to an existing trailer block: a blank line splits it,
    # and git's trailer parser (and Memory Trace's merge geometry) reads only the
    # final contiguous block, silently dropping every earlier Memory-Entry.
    # Blank-line-separate only when the message ends in prose.
    joiner = "\n" if re.match(r"[A-Za-z][A-Za-z0-9-]*: ", last_line) else "\n\n"
    try:
        merge_msg.write_text(body + joiner + trailer_block, encoding="utf-8")
    except OSError:
        return []
    return stamped


def _expected_memory_entry_trailers(planned_entries: Sequence[str]) -> list[str]:
    """Return the valid, deduplicated trailers a fuse merge is meant to carry."""
    expected: list[str] = []
    for planned in planned_entries:
        entry_id = planned.split(" ", 1)[0]
        if entry_id and entry_id not in expected and _TRAILER_ENTRY_ID_RE.fullmatch(entry_id):
            expected.append(entry_id)
    return expected


def _merge_head_commits(root: Path) -> list[str] | None:
    """Read MERGE_HEAD, with ``None`` for unreadable or corrupt state."""
    git_dir = _git_dir(root)
    if git_dir is None:
        return None
    merge_head = git_dir / "MERGE_HEAD"
    try:
        text = merge_head.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        return None
    commits = [line.strip() for line in text.splitlines() if line.strip()]
    if not commits or any(_FULL_COMMIT_SHA_RE.fullmatch(commit) is None for commit in commits):
        return None
    return commits


def _commit_memory_entry_trailers(root: Path, commit: str) -> list[str] | None:
    """Return Git's final-block ``Memory-Entry`` trailer values for a commit."""
    code, output = _git_text(
        root,
        ("show", "-s", "--format=%(trailers:key=Memory-Entry,valueonly,separator=%x1e)", commit),
    )
    if code != 0:
        return None
    trailers = output.split("\x1e") if output else []
    if any(_TRAILER_ENTRY_ID_RE.fullmatch(entry_id) is None for entry_id in trailers):
        return None
    return trailers


def _reconcile_failed_merge_commit(
    root: Path,
    pre_commit_head: str | None,
    expected_source_tip: str,
    expected_trailer_entries: Sequence[str],
) -> bool:
    """Return whether a failed commit report nevertheless landed this merge.

    A non-zero ``git commit`` result (including ``_git_text``'s timeout
    result) is authoritative unless all independently observable facts prove
    the commit completed. This intentionally fails closed: unreadable Git
    plumbing, an unchanged or non-merge HEAD, a different parent, a missing
    trailer, or any remaining merge state leaves the original failure
    inspectable for a human.
    """
    merge_heads = _merge_head_commits(root)
    if pre_commit_head is None or merge_heads is None or merge_heads:
        return False
    head = _resolve_commit(root, "HEAD")
    if head is None or head == pre_commit_head:
        return False
    code, parents_out = _git_text(root, ("show", "-s", "--format=%P", head))
    parents = parents_out.split() if code == 0 else []
    # ``session_merge_branch`` always makes one ordinary two-parent merge. The
    # recorded pre-commit HEAD and exact source tip jointly bind it to this
    # operation rather than a coincidental concurrent HEAD advance.
    if parents != [pre_commit_head, expected_source_tip]:
        return False
    trailers = _commit_memory_entry_trailers(root, head)
    expected = list(expected_trailer_entries)
    if trailers is None or any(_TRAILER_ENTRY_ID_RE.fullmatch(entry_id) is None for entry_id in expected):
        return False
    return trailers == expected


def _resolve_commit(root: Path, ref: str) -> str | None:
    code, commit = _git_text(root, ("rev-parse", f"{ref}^{{commit}}"))
    return commit if code == 0 and commit else None


def _git_is_ancestor(root: Path, ancestor: str, descendant: str) -> bool:
    """Whether ``ancestor`` is provably reachable from ``descendant``."""
    code, _output = _git_text(root, ("merge-base", "--is-ancestor", ancestor, descendant))
    return code == 0


def _entry_records_with_id(root: Path, ref: str, entry_id: str) -> list[_SessionEntryRecord]:
    """Read every occurrence of one entry identity at a Git ref.

    The normal fuse parser reports duplicate identities in the source diff.  The
    transitive proof is deliberately stricter: a durable merge receipt can only
    vouch for one exact record, not a choice among same-id copies in a parent.
    """
    return [record for record in _entry_records_from_ref(root, ref) if record.entry_id == entry_id]


def _resolve_local_branch(root: Path, branch: str) -> str | None:
    """Resolve only a current local branch, never a generic Git revision."""
    if not branch or branch != branch.strip() or branch.startswith("refs/") or branch in {"HEAD", "@"}:
        return None
    code, _output = _git_text(root, ("check-ref-format", "--branch", branch))
    if code != 0:
        return None
    code, commit = _git_text(root, ("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"))
    return commit if code == 0 and _FULL_COMMIT_SHA_RE.fullmatch(commit) else None


def _exact_entry_records(root: Path, ref: str, entry: _SessionEntryRecord) -> list[_SessionEntryRecord]:
    """Return exact-text instances of an entry, after enforcing ID cardinality."""
    assert entry.entry_id is not None
    records = _entry_records_with_id(root, ref, entry.entry_id)
    return records if len(records) == 1 and records[0].text == entry.text else []


def _has_exact_final_receipt(root: Path, commit: str, entry_id: str) -> bool:
    """Require one valid receipt in Git's final trailer block, with no raw duplicate."""
    trailers = _commit_memory_entry_trailers(root, commit)
    if trailers is None or trailers.count(entry_id) != 1:
        return False
    code, message = _git_text(root, ("show", "-s", "--format=%B", commit))
    if code != 0:
        return False
    raw_values: list[str] = []
    for line in message.splitlines():
        stripped = line.strip()
        if not stripped.startswith("Memory-Entry:"):
            continue
        value = stripped[len("Memory-Entry:"):].strip()
        if _TRAILER_ENTRY_ID_RE.fullmatch(value) is None:
            return False
        raw_values.append(value)
    return raw_values.count(entry_id) == 1


def _first_parent_history_has_entry(
    root: Path,
    *,
    start: str,
    stop_before: str,
    entry_id: str,
) -> bool:
    """Detect deletion/re-add laundering before a later carrier merge."""
    current = start
    while current and current != stop_before:
        if _entry_records_with_id(root, current, entry_id):
            return True
        code, parents = _git_text(root, ("show", "-s", "--format=%P", current))
        if code != 0:
            return True
        parent_ids = parents.split()
        current = parent_ids[0] if parent_ids else ""
    # A first-parent segment that never reaches the bounded merge base is not
    # evidence for this integration.  Treat it like an unreadable history
    # rather than allowing a receipt from some unrelated ancestry to leak in.
    return current != stop_before


def _carrier_merge_for_segment(
    root: Path,
    *,
    segment_tip: str,
    window_start: str,
    allowed_commits: set[str],
    entry: _SessionEntryRecord,
) -> tuple[str, str] | None:
    """Find the one first-parent carrier that introduced an exact record.

    The walk stops at the first parent without the identity.  That is the only
    place a carrier merge may introduce it on this aggregate workstream; later
    disappearance and byte-identical re-addition cannot masquerade as the
    original receipt because the older first-parent segment is checked too.
    """
    assert entry.entry_id is not None
    current = segment_tip
    while current and current != window_start:
        if current not in allowed_commits or not _exact_entry_records(root, current, entry):
            return None
        code, parents_text = _git_text(root, ("show", "-s", "--format=%P", current))
        parents = parents_text.split() if code == 0 else []
        if not parents:
            return None
        first_parent = parents[0]
        first_records = _entry_records_with_id(root, first_parent, entry.entry_id)
        if first_records:
            if not _exact_entry_records(root, first_parent, entry):
                return None
            current = first_parent
            continue
        # A missing first-parent record is a first introduction only when this
        # is an ordinary, uniquely attributable two-parent carrier merge.
        if len(parents) != 2 or not _exact_entry_records(root, parents[1], entry):
            return None
        if not _git_is_ancestor(root, window_start, first_parent):
            return None
        if _first_parent_history_has_entry(
            root, start=first_parent, stop_before=window_start, entry_id=entry.entry_id
        ):
            return None
        if not _has_exact_final_receipt(root, current, entry.entry_id):
            return None
        return current, parents[1]
    return None


def _transitive_entry_proof_issue(
    root: Path,
    *,
    source_commit: str,
    base_commit: str,
    entry: _SessionEntryRecord,
) -> str | None:
    """Prove recursively that aggregate carriers preserved an exact child entry.

    ``branch:`` is the entry's authorship, not a label to rewrite at every
    integration boundary.  We therefore permit a foreign-attributed record only
    when Git's durable topology and every prior merge's ``Memory-Entry``
    receipt jointly show its exact path.  Each aggregate workstream owns one
    continuous first-parent segment and one two-parent carrier merge; the
    carrier's non-first parent is either the declared child branch or the next
    recursively proven aggregate.  Any missing, copied, altered, reintroduced,
    octopus, unreceipted, or multiply-explained path remains a refusal.

    Branch refs are intentionally part of the proof.  They bind the immutable
    authored ``branch:`` value to a real child history instead of trusting a
    copied YAML scalar, and a deleted/unresolvable ref fails closed.
    """
    if not entry.entry_id or not entry.branch:
        return "the entry has no declared child branch"
    child_tip = _resolve_local_branch(root, entry.branch)
    if child_tip is None:
        return (
            f"declared child branch {entry.branch!r} is not a current local branch; "
            "restore the exact local child branch ref (rather than editing branch:) and retry"
        )
    if not _git_is_ancestor(root, child_tip, source_commit):
        return f"declared child branch {entry.branch!r} is not an ancestor of the aggregate source"
    if not _exact_entry_records(root, child_tip, entry):
        return "the declared child branch does not contain one byte-identical entry"
    if not _exact_entry_records(root, source_commit, entry):
        return "the aggregate source does not contain one byte-identical entry"
    code, window_start = _git_text(root, ("merge-base", base_commit, source_commit))
    if code != 0 or _FULL_COMMIT_SHA_RE.fullmatch(window_start) is None:
        return "could not determine the bounded base-to-source evidence window"
    code, commits = _git_lines(root, ("rev-list", f"{window_start}..{source_commit}"))
    if code != 0:
        return "could not inspect the bounded base-to-source evidence window"
    allowed_commits = set(commits)
    if not allowed_commits:
        return "the bounded base-to-source evidence window is empty"

    current = source_commit
    visited: set[str] = set()
    while current != child_tip:
        if current in visited:
            return "the carrier path is cyclic or otherwise ambiguous"
        visited.add(current)
        carrier = _carrier_merge_for_segment(
            root,
            segment_tip=current,
            window_start=window_start,
            allowed_commits=allowed_commits,
            entry=entry,
        )
        if carrier is None:
            return (
                "no unique two-parent, byte-continuous carrier merge with one final "
                "Memory-Entry receipt proves the inherited entry"
            )
        _merge_commit, carrying_parent = carrier
        current = carrying_parent
    return None if _exact_entry_records(root, child_tip, entry) else "the child entry changed during proof"


def _current_branch_name(root: Path) -> str | None:
    code, branch = _git_text(root, ("branch", "--show-current"))
    return branch if code == 0 and branch else None


def _git_dirty_paths(root: Path) -> list[str] | None:
    # Admission preflight must not refresh even the index's stat cache.
    code, status_out = _git_text(root, ("--no-optional-locks", "status", "--short"))
    if code != 0:
        return None
    return [line.strip() for line in status_out.splitlines() if line.strip()]


def _format_dirty_paths_issue(dirty_paths: Sequence[str]) -> str:
    listing = "; ".join(dirty_paths[:10])
    if len(dirty_paths) > 10:
        listing += f"; ... ({len(dirty_paths) - 10} more)"
    return f"working tree is not clean; commit or stash these paths first: {listing}"


def _resolve_pr_base_branch(
    root: Path,
    explicit_base_branch: str | None,
    *,
    source_branch: str,
) -> tuple[str | None, str | None, str | None, str | None]:
    def _candidate(display: str, ref: str) -> tuple[str, str, str] | None:
        commit = _resolve_commit(root, ref)
        if commit is None:
            return None
        return (display, ref, commit)

    if explicit_base_branch:
        display = explicit_base_branch.removeprefix("origin/")
        refs = (explicit_base_branch,) if explicit_base_branch.startswith("origin/") else (f"origin/{display}", explicit_base_branch)
        for ref in refs:
            candidate = _candidate(display, ref)
            if candidate is not None:
                return candidate[0], candidate[1], candidate[2], None
        return None, None, None, f"base branch does not resolve to a commit: {explicit_base_branch}"

    ordered: list[tuple[str, str, str]] = []
    by_display: dict[str, tuple[str, str, str]] = {}
    for display in ("main", "master"):
        for ref in (f"origin/{display}", display):
            candidate = _candidate(display, ref)
            if candidate is None:
                continue
            if display not in by_display:
                by_display[display] = candidate
                ordered.append(candidate)
            break

    code, remote_head = _git_text(root, ("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"))
    if code == 0 and remote_head:
        display = remote_head.rsplit("/", 1)[-1]
        if display not in by_display:
            candidate = _candidate(display, f"origin/{display}") or _candidate(display, display)
            if candidate is not None:
                by_display[display] = candidate
                ordered.append(candidate)

    ordered = [item for item in ordered if item[0] != source_branch]
    if not ordered:
        return None, None, None, "could not infer a PR base branch; pass --base-branch explicitly"
    if len(ordered) > 1:
        names = ", ".join(item[0] for item in ordered)
        return None, None, None, f"ambiguous PR base branch ({names}); pass --base-branch explicitly"
    return ordered[0][0], ordered[0][1], ordered[0][2], None


def _refresh_pr_base_branch(root: Path, *, remote_name: str, base_branch: str) -> str | None:
    """Refresh the remote-tracking base used by a real PR preparation.

    Preparing against a stale ``origin/main`` only makes the later host merge
    *appear* clean. Fetch the selected branch into its normal tracking ref
    before the task branch is changed; a non-fast-forward remote rewrite fails
    closed because this refspec deliberately does not force it.
    """
    refspec = f"refs/heads/{base_branch}:refs/remotes/{remote_name}/{base_branch}"
    code, output = _git_text(root, ("fetch", "--no-tags", remote_name, refspec))
    if code == 0:
        return None
    detail = f": {output}" if output else ""
    return (
        f"could not refresh {remote_name}/{base_branch} before branch preparation; "
        f"the task branch was not modified{detail}"
    )


def _plan_session_fuse(
    root: Path,
    *,
    source_ref: str,
    base_ref: str,
    source_label: str,
) -> tuple[_SessionFusePlan | None, list[str]]:
    source_commit = _resolve_commit(root, source_ref)
    if source_commit is None:
        return None, [f"source ref does not resolve to a commit: {source_ref}"]
    base_commit = _resolve_commit(root, base_ref)
    if base_commit is None:
        return None, [f"base ref does not resolve to a commit: {base_ref}"]
    merge_base_code, merge_bases = _git_lines(
        root, ("merge-base", "--all", base_commit, source_commit)
    )
    if merge_base_code != 0 or len(merge_bases) != 1:
        return None, ["session fuse requires one unique merge base"]

    changed_paths = _changed_session_paths(root, base_commit, source_commit)
    if changed_paths is None:
        return None, [f"could not compute changed session files for source {source_label} against base {base_ref}"]

    issues: list[str] = []
    base_paths = set(_git_ref_paths(root, base_commit))
    base_entry_records = _entry_records_from_ref(root, base_commit)
    source_entry_records = _entry_records_from_ref(
        root,
        source_commit,
        only_paths=changed_paths,
        decode_issues=issues,
    )
    base_sidecar_records = _sidecar_records_from_ref(root, base_commit)
    source_sidecar_records = _sidecar_records_from_ref(
        root,
        source_commit,
        only_paths=changed_paths,
        decode_issues=issues,
    )
    base_link_sidecar_records = _link_sidecar_records_from_ref(root, base_commit)
    source_link_sidecar_records = _link_sidecar_records_from_ref(
        root,
        source_commit,
        only_paths=changed_paths,
        decode_issues=issues,
    )
    base_topic_sidecar_records = _topic_sidecar_records_from_ref(root, base_commit)
    source_topic_sidecar_records = _topic_sidecar_records_from_ref(
        root,
        source_commit,
        only_paths=changed_paths,
        decode_issues=issues,
    )
    parsed_topic_paths = {record.source_path for record in source_topic_sidecar_records}
    for rel_path in sorted(changed_paths):
        if _topic_doc_from_relative_path(rel_path) is not None and rel_path not in parsed_topic_paths:
            issues.append(f"{rel_path}: topic sidecar has no parseable timestamped entry blocks")

    base_entries: dict[str, _SessionEntryRecord] = {}
    source_entries: dict[str, _SessionEntryRecord] = {}
    # Keyed by (authority identity, heading timestamp), same as the link family - see the
    # block-identity comment at the diagram collection loop below.
    base_sidecars: dict[tuple[str, str], _DiagramSidecarRecord] = {}
    source_sidecars: dict[tuple[str, str], _DiagramSidecarRecord] = {}
    # Keyed by (entry_id, heading timestamp) - see the block-identity comment at
    # the collection loop below.
    base_link_sidecars: dict[tuple[str, str], _LinkSidecarRecord] = {}
    source_link_sidecars: dict[tuple[str, str], _LinkSidecarRecord] = {}
    base_topic_sidecars: dict[tuple[str, str], _TopicSidecarRecord] = {}
    source_topic_sidecars: dict[tuple[str, str], _TopicSidecarRecord] = {}

    import_entries: list[_SessionEntryRecord] = []
    imported_ids: set[str] = set()
    import_sidecars: list[_DiagramSidecarRecord] = []
    import_link_sidecars: list[_LinkSidecarRecord] = []
    import_topic_sidecars: list[_TopicSidecarRecord] = []

    seen_source_entries: set[str] = set()
    duplicate_source_entries: set[str] = set()
    for record in base_entry_records:
        if record.entry_id and record.entry_id not in base_entries:
            base_entries[record.entry_id] = record
    for record in source_entry_records:
        if not record.entry_id:
            issues.append(f"{record.source_path}: session entry at {record.timestamp or '(unknown time)'} has no entry_id")
            continue
        if record.entry_id in seen_source_entries:
            duplicate_source_entries.add(record.entry_id)
            continue
        seen_source_entries.add(record.entry_id)
        source_entries[record.entry_id] = record
    for entry_id in sorted(duplicate_source_entries):
        issues.append(f"source {source_label}: duplicate session entry_id blocks safe fuse: {entry_id}")

    # Diagram sidecar block identity is (authority identity, heading timestamp),
    # where authority identity is either entry:<entry_id> or adr:<adr_id>. It is
    # NOT the bare authority identity - the same rule the link family uses, and
    # for the same reason. Keying by identity made the first block the only block forever, so
    # the sole route to a diagram that renders was editing the published one:
    # that missing append path is precisely why Constitution v1.4 needed a
    # human-gated in-place Mermaid repair exception. Appending a NEW dated block
    # supersedes under most-recent-wins while the original stays readable as
    # what was authored, which makes that exception non-load-bearing.
    seen_source_sidecars: set[tuple[str, str]] = set()
    duplicate_source_sidecars: set[tuple[str, str]] = set()
    for record in base_sidecar_records:
        identity = f"entry:{record.entry_id}" if record.entry_id else (f"adr:{record.adr_id}" if record.adr_id else None)
        if identity:
            key = (identity, record.timestamp or "")
            if key not in base_sidecars:
                base_sidecars[key] = record
    for record in source_sidecar_records:
        if record.entry_id and record.adr_id:
            issues.append(
                f"{record.source_path}: diagram sidecar block at {record.timestamp or '(unknown time)'} "
                "has both entry_id and adr_id"
            )
            continue
        identity = f"entry:{record.entry_id}" if record.entry_id else (f"adr:{record.adr_id}" if record.adr_id else None)
        if not identity:
            issues.append(
                f"{record.source_path}: diagram sidecar block at {record.timestamp or '(unknown time)'} "
                "has no entry_id or adr_id"
            )
            continue
        key = (identity, record.timestamp or "")
        if key in seen_source_sidecars:
            duplicate_source_sidecars.add(key)
            continue
        seen_source_sidecars.add(key)
        source_sidecars[key] = record
    for identity, timestamp in sorted(duplicate_source_sidecars):
        issues.append(
            f"source {source_label}: duplicate diagram sidecar blocks safe fuse: "
            f"{identity} at {timestamp or '(unknown time)'}"
        )

    # Link sidecar block identity is (entry_id, heading timestamp), NOT entry_id
    # alone. One entry legitimately accrues several blocks over time - the first
    # sweep's classification, then a later audit adding an edge the first never
    # saw. Keying by entry_id made the first block the only block forever: any
    # later edge was an in-place modification append-only rightly refuses, and
    # by cycle 5 of the judgment programme eight validated edges were withheld
    # on exactly this. Appending a NEW dated block is the append-only-compatible
    # way to record a later declaration; the reader (entry_link_sidecars)
    # already unions blocks per entry. A block whose heading timestamp is edited
    # reads as delete+add: the base block survives the fuse (removals are never
    # honoured) and the re-stamped one imports beside it - noisy but lossless.
    seen_source_link_sidecars: set[tuple[str, str]] = set()
    duplicate_source_link_sidecars: set[tuple[str, str]] = set()
    for record in base_link_sidecar_records:
        if record.entry_id:
            key = (record.entry_id, record.timestamp or "")
            if key not in base_link_sidecars:
                base_link_sidecars[key] = record
    for record in source_link_sidecar_records:
        if not record.entry_id:
            issues.append(f"{record.source_path}: link sidecar block at {record.timestamp or '(unknown time)'} has no entry_id")
            continue
        key = (record.entry_id, record.timestamp or "")
        if key in seen_source_link_sidecars:
            duplicate_source_link_sidecars.add(key)
            continue
        seen_source_link_sidecars.add(key)
        source_link_sidecars[key] = record
    for entry_id, timestamp in sorted(duplicate_source_link_sidecars):
        issues.append(
            f"source {source_label}: duplicate link sidecar blocks safe fuse: {entry_id} at {timestamp or '(unknown time)'}"
        )

    # Topic sidecar block identity is also (entry_id, heading timestamp).
    # Re-attribution appends a later block; the reader selects the most recent
    # block wholesale, preserving the older attribution as authored history.
    seen_source_topic_sidecars: set[tuple[str, str]] = set()
    duplicate_source_topic_sidecars: set[tuple[str, str]] = set()
    for record in base_topic_sidecar_records:
        if record.entry_id:
            key = (record.entry_id, record.timestamp or "")
            if key not in base_topic_sidecars:
                base_topic_sidecars[key] = record
    for record in source_topic_sidecar_records:
        if not record.entry_id:
            issues.append(
                f"{record.source_path}: topic sidecar block at "
                f"{record.timestamp or '(unknown time)'} has no entry_id"
            )
            continue
        key = (record.entry_id, record.timestamp or "")
        if key in seen_source_topic_sidecars:
            duplicate_source_topic_sidecars.add(key)
            continue
        seen_source_topic_sidecars.add(key)
        source_topic_sidecars[key] = record
    for entry_id, timestamp in sorted(duplicate_source_topic_sidecars):
        issues.append(
            f"source {source_label}: duplicate topic sidecar blocks safe fuse: "
            f"{entry_id} at {timestamp or '(unknown time)'}"
        )

    for entry_id, source_entry in sorted(source_entries.items(), key=lambda item: (item[1].timestamp or "", item[0])):
        base_entry = base_entries.get(entry_id)
        if base_entry is not None:
            if base_entry.text != source_entry.text:
                issues.append(f"{source_entry.source_path}: existing entry_id modified on source: {entry_id}")
            continue
        if not source_entry.timestamp:
            issues.append(f"{source_entry.source_path}: entry_id {entry_id} has no parseable timestamp heading")
            continue
        if source_entry.timestamp[:10] != source_entry.session_date:
            issues.append(
                f"{source_entry.source_path}: entry_id {entry_id} heading date {source_entry.timestamp[:10]} "
                f"does not match session date {source_entry.session_date}"
            )
            continue
        future_issue = entry_future_timestamp_issue(source_entry.timestamp)
        if future_issue:
            issues.append(f"{source_entry.source_path}: entry_id {entry_id} {future_issue}")
            continue
        proof_issue = (
            _transitive_entry_proof_issue(
                root,
                source_commit=source_commit,
                base_commit=base_commit,
                entry=source_entry,
            )
            if source_entry.branch != source_label
            else None
        )
        if proof_issue:
            issues.append(
                f"{source_entry.source_path}: entry_id {entry_id} has branch {source_entry.branch or '(missing)'}; "
                f"expected {source_label} or one unique receipted ancestor merge; {proof_issue}"
            )
            continue
        if source_entry.branch in {"main", "master"}:
            issues.append(f"{source_entry.source_path}: entry_id {entry_id} records integration branch {source_entry.branch}")
            continue
        import_entries.append(source_entry)
        imported_ids.add(entry_id)

    base_adr_ids = {
        Path(path).stem
        for path in base_paths
        if _is_adr_relative_path(path)
    }
    source_adr_ids = {
        Path(path).stem
        for path in changed_paths
        if _is_adr_relative_path(path) and _git_show_text(root, source_commit, path) is not None
    }
    for (identity, _block_ts), source_sidecar in sorted(
        source_sidecars.items(), key=lambda item: (item[1].timestamp or "", item[0])
    ):
        base_sidecar = base_sidecars.get((identity, _block_ts))
        if base_sidecar is not None:
            # Same (entry_id, timestamp) block on both sides: its text is
            # immutable. A NEW timestamp for a known entry_id is not a
            # modification - it is a later declaration, imported below.
            if base_sidecar.text != source_sidecar.text:
                issues.append(f"{source_sidecar.source_path}: existing diagram sidecar modified for {identity}")
            continue
        if source_sidecar.adr_id:
            if source_sidecar.adr_id not in base_adr_ids | source_adr_ids:
                issues.append(
                    f"{source_sidecar.source_path}: diagram sidecar references adr_id {source_sidecar.adr_id} "
                    "without an ADR on the base branch or accepted for this fuse"
                )
                continue
            if source_sidecar.timestamp is None:
                issues.append(
                    f"{source_sidecar.source_path}: diagram sidecar for adr_id {source_sidecar.adr_id} "
                    "has no parseable timestamp"
                )
                continue
            if source_sidecar.diagram_date and source_sidecar.diagram_date != source_sidecar.timestamp[:10]:
                issues.append(
                    f"{source_sidecar.source_path}: diagram date {source_sidecar.diagram_date} does not match "
                    f"heading date {source_sidecar.timestamp[:10]} for adr_id {source_sidecar.adr_id}"
                )
                continue
            import_sidecars.append(source_sidecar)
            continue
        entry_id = source_sidecar.entry_id
        assert entry_id is not None
        parent_entry = source_entries.get(entry_id) if entry_id in imported_ids else base_entries.get(entry_id)
        if parent_entry is None:
            issues.append(
                f"{source_sidecar.source_path}: diagram sidecar references entry_id {entry_id} "
                "without a parent entry on the base branch or accepted for this fuse"
            )
            continue
        if parent_entry.timestamp is None:
            issues.append(f"{source_sidecar.source_path}: parent entry_id {entry_id} has no parseable timestamp")
            continue
        if source_sidecar.timestamp is None:
            issues.append(f"{source_sidecar.source_path}: diagram sidecar for entry_id {entry_id} has no parseable timestamp")
            continue
        if source_sidecar.diagram_date and source_sidecar.diagram_date != parent_entry.timestamp[:10]:
            issues.append(
                f"{source_sidecar.source_path}: diagram date {source_sidecar.diagram_date} does not match "
                f"entry date {parent_entry.timestamp[:10]} for {entry_id}"
            )
            continue
        import_sidecars.append(source_sidecar)

    for (entry_id, _block_ts), source_link_sidecar in sorted(
        source_link_sidecars.items(), key=lambda item: (item[1].timestamp or "", item[0])
    ):
        base_link_sidecar = base_link_sidecars.get((entry_id, _block_ts))
        if base_link_sidecar is not None:
            # Same (entry_id, timestamp) block on both sides: its text is
            # immutable. A NEW timestamp for a known entry_id is not a
            # modification - it is a later declaration, imported below.
            if base_link_sidecar.text != source_link_sidecar.text:
                issues.append(f"{source_link_sidecar.source_path}: existing link sidecar modified for entry_id {entry_id}")
            continue
        parent_entry = source_entries.get(entry_id) if entry_id in imported_ids else base_entries.get(entry_id)
        if parent_entry is None:
            issues.append(
                f"{source_link_sidecar.source_path}: link sidecar references entry_id {entry_id} "
                "without a parent entry on the base branch or accepted for this fuse"
            )
            continue
        if parent_entry.timestamp is None:
            issues.append(f"{source_link_sidecar.source_path}: parent entry_id {entry_id} has no parseable timestamp")
            continue
        if source_link_sidecar.timestamp is None:
            issues.append(f"{source_link_sidecar.source_path}: link sidecar for entry_id {entry_id} has no parseable timestamp")
            continue
        if source_link_sidecar.link_date and source_link_sidecar.link_date != parent_entry.timestamp[:10]:
            issues.append(
                f"{source_link_sidecar.source_path}: link date {source_link_sidecar.link_date} does not match "
                f"entry date {parent_entry.timestamp[:10]} for {entry_id}"
            )
            continue
        import_link_sidecars.append(source_link_sidecar)

    for (entry_id, _block_ts), source_topic_sidecar in sorted(
        source_topic_sidecars.items(), key=lambda item: (item[1].timestamp or "", item[0])
    ):
        base_topic_sidecar = base_topic_sidecars.get((entry_id, _block_ts))
        if base_topic_sidecar is not None:
            if base_topic_sidecar.text != source_topic_sidecar.text:
                issues.append(
                    f"{source_topic_sidecar.source_path}: existing topic sidecar modified "
                    f"for entry_id {entry_id}"
                )
            continue
        parent_entry = source_entries.get(entry_id) if entry_id in imported_ids else base_entries.get(entry_id)
        if parent_entry is None:
            issues.append(
                f"{source_topic_sidecar.source_path}: topic sidecar references entry_id {entry_id} "
                "without a parent entry on the base branch or accepted for this fuse"
            )
            continue
        if parent_entry.timestamp is None:
            issues.append(f"{source_topic_sidecar.source_path}: parent entry_id {entry_id} has no parseable timestamp")
            continue
        if source_topic_sidecar.timestamp is None:
            issues.append(
                f"{source_topic_sidecar.source_path}: topic sidecar for entry_id {entry_id} "
                "has no parseable timestamp"
            )
            continue
        if source_topic_sidecar.topic_date and source_topic_sidecar.topic_date != parent_entry.timestamp[:10]:
            issues.append(
                f"{source_topic_sidecar.source_path}: topic date {source_topic_sidecar.topic_date} "
                f"does not match entry date {parent_entry.timestamp[:10]} for {entry_id}"
            )
            continue
        import_topic_sidecars.append(source_topic_sidecar)

    # ADRs are full rendered projections over append-only event ledgers, so
    # they reconcile structurally rather than with line-based text merging.
    # Source events may refer to session entries imported by this same plan;
    # admit those identities during validation but write sessions first.
    from .adr import (
        frontmatter_issues,
        parse_adr_text,
        reconcile_adr_records,
        render_adr,
        unknown_event_kinds,
        validate_adr,
    )

    adr_writes: list[tuple[str, str]] = []
    pending_entries = tuple(record.entry_id for record in import_entries if record.entry_id)
    pending_decisions: list[str] = []
    for record in import_entries:
        if not record.entry_id:
            continue
        pending_decisions.extend(
            f"{record.entry_id}:{ordinal}"
            for ordinal in _entry_decision_ordinals(record.text)
        )
    adr_prefix = f"{MEMORY_DIR_NAME}/decisions/"
    for rel_path in sorted(path for path in changed_paths if path.startswith(adr_prefix) and path.endswith(".md")):
        source_text = _git_show_text(root, source_commit, rel_path)
        if source_text is _GIT_SHOW_DECODE_ERROR:
            issues.append(f"could not decode {rel_path} as UTF-8")
            continue
        if source_text is None:
            # Deletions are never imported by the append-only fuse.
            continue
        # Check BEFORE parsing: an unrecognised event kind is invisible to the parser, so every
        # downstream message would blame the ledger for what is really a stale build.
        unknown_kinds = unknown_event_kinds(source_text)
        if unknown_kinds:
            issues.append(
                f"{rel_path}: uses ADR event kind(s) {', '.join(unknown_kinds)} that this build "
                "does not understand. Land the parser change (memory_seed/adr.py) as its own merge "
                "first, then merge the ledger data."
            )
            continue
        frontmatter_problems = frontmatter_issues(source_text)
        if frontmatter_problems:
            issues.extend(f"{rel_path}: {issue}" for issue in frontmatter_problems)
            continue
        try:
            incoming_adr = parse_adr_text(source_text, path=root / rel_path)
        except (ValueError, json.JSONDecodeError) as exc:
            issues.append(f"{rel_path}: {exc}")
            continue
        if render_adr(incoming_adr) != source_text:
            issues.append(f"{rel_path}: derived Current view is stale on source")
            continue
        base_text = _git_show_text(root, base_commit, rel_path)
        if base_text is _GIT_SHOW_DECODE_ERROR:
            issues.append(f"could not decode base {rel_path} as UTF-8")
            continue
        if base_text is None:
            merged_adr = incoming_adr
        else:
            try:
                base_adr = parse_adr_text(base_text, path=root / rel_path)
            except (ValueError, json.JSONDecodeError) as exc:
                issues.append(f"base {rel_path}: {exc}")
                continue
            if render_adr(base_adr) != base_text:
                issues.append(f"base {rel_path}: derived Current view is stale")
                continue
            merged_adr, merge_issues = reconcile_adr_records(base_adr, incoming_adr)
            issues.extend(f"{rel_path}: {issue}" for issue in merge_issues)
            if merged_adr is None:
                continue
        adr_issues = validate_adr(
            merged_adr,
            root,
            pending_decisions=pending_decisions,
            pending_entries=pending_entries,
        )
        issues.extend(f"{rel_path}: {issue}" for issue in adr_issues)
        rendered_adr = render_adr(merged_adr)
        if base_text != rendered_adr:
            adr_writes.append((rel_path, rendered_adr))

    if issues:
        return None, issues

    planned_entries: list[str] = []
    planned_sidecars: list[str] = []
    planned_link_sidecars: list[str] = []
    planned_topic_sidecars: list[str] = []
    removed_sources: list[str] = []

    for entry in import_entries:
        planned_entries.append(f"{entry.entry_id} {entry.timestamp} -> {entry.target_path}")
        if entry.source_path != entry.target_path and entry.source_path not in base_paths:
            if entry.source_path not in removed_sources:
                removed_sources.append(entry.source_path)

    for sidecar in import_sidecars:
        identity = sidecar.entry_id or f"adr:{sidecar.adr_id}"
        planned_sidecars.append(f"{identity} {sidecar.timestamp} -> {sidecar.target_path}")
        if sidecar.source_path != sidecar.target_path and sidecar.source_path not in base_paths:
            if sidecar.source_path not in removed_sources:
                removed_sources.append(sidecar.source_path)

    for link_sidecar in import_link_sidecars:
        planned_link_sidecars.append(f"{link_sidecar.entry_id} {link_sidecar.timestamp} -> {link_sidecar.target_path}")
        if link_sidecar.source_path != link_sidecar.target_path and link_sidecar.source_path not in base_paths:
            if link_sidecar.source_path not in removed_sources:
                removed_sources.append(link_sidecar.source_path)

    for topic_sidecar in import_topic_sidecars:
        planned_topic_sidecars.append(
            f"{topic_sidecar.entry_id} {topic_sidecar.timestamp} -> {topic_sidecar.target_path}"
        )
        if topic_sidecar.source_path != topic_sidecar.target_path and topic_sidecar.source_path not in base_paths:
            if topic_sidecar.source_path not in removed_sources:
                removed_sources.append(topic_sidecar.source_path)

    for rel_path, _rendered in adr_writes:
        planned_sidecars.append(f"ADR -> {rel_path}")

    return _SessionFusePlan(
        source_label=source_label,
        source_commit=source_commit,
        base_commit=base_commit,
        changed_paths=tuple(sorted(changed_paths)),
        import_entries=tuple(import_entries),
        import_sidecars=tuple(import_sidecars),
        import_link_sidecars=tuple(import_link_sidecars),
        import_topic_sidecars=tuple(import_topic_sidecars),
        adr_writes=tuple(adr_writes),
        planned_entries=tuple(planned_entries),
        planned_sidecars=tuple(planned_sidecars),
        planned_link_sidecars=tuple(planned_link_sidecars),
        planned_topic_sidecars=tuple(planned_topic_sidecars),
        removed_sources=tuple(removed_sources),
    ), []


def _apply_session_fuse_plan(
    root: Path, plan: _SessionFusePlan, *, working_tree_is_base: bool = False
) -> SessionFuseResult:
    """Write the planned records into the working tree, or refuse.

    ``working_tree_is_base`` is set only by callers that have already reset every
    branch-touched, base-existing session path to base content. It does not change
    any decision - it only lets a refusal name which side's copy it just read.
    """

    def existing_note(target_rel: str) -> str:
        return _fuse_existing_note(root, plan, target_rel, working_tree_is_base=working_tree_is_base)

    def immutable_note(target_rel: str) -> str:
        return _fuse_immutable_note(root, plan, target_rel, working_tree_is_base=working_tree_is_base)

    imported_note = _fuse_imported_note(plan)

    planned_entries = list(plan.planned_entries)
    planned_sidecars = list(plan.planned_sidecars)
    planned_link_sidecars = list(plan.planned_link_sidecars)
    planned_topic_sidecars = list(plan.planned_topic_sidecars)
    removed_sources = list(plan.removed_sources)
    already_present: list[str] = []

    entries_by_target: dict[str, list[_SessionEntryRecord]] = {}
    for entry in plan.import_entries:
        entries_by_target.setdefault(entry.target_path, []).append(entry)

    sidecars_by_target: dict[str, list[_DiagramSidecarRecord]] = {}
    for sidecar in plan.import_sidecars:
        sidecars_by_target.setdefault(sidecar.target_path, []).append(sidecar)

    link_sidecars_by_target: dict[str, list[_LinkSidecarRecord]] = {}
    for link_sidecar in plan.import_link_sidecars:
        link_sidecars_by_target.setdefault(link_sidecar.target_path, []).append(link_sidecar)

    topic_sidecars_by_target: dict[str, list[_TopicSidecarRecord]] = {}
    for topic_sidecar in plan.import_topic_sidecars:
        topic_sidecars_by_target.setdefault(topic_sidecar.target_path, []).append(topic_sidecar)

    session_writes: list[tuple[Path, str, str | None, list[_SessionEntryRecord]]] = []
    diagram_writes: list[tuple[Path, str, list[_DiagramSidecarRecord]]] = []
    link_sidecar_writes: list[tuple[Path, str, list[_LinkSidecarRecord]]] = []
    topic_sidecar_writes: list[tuple[Path, str, list[_TopicSidecarRecord]]] = []

    for target_rel, incoming in entries_by_target.items():
        target_path = root / target_rel
        date_str = incoming[0].session_date
        user = incoming[0].user
        existing = _working_tree_entries(root, target_rel, date_str=date_str, user=user)
        if not _records_are_chronological(existing):
            return SessionFuseResult(
                changed=False,
                issues=[f"{target_rel}: existing entries are not chronological{existing_note(target_rel)}"],
            )
        by_id = {record.entry_id: record for record in existing if record.entry_id}
        writable_records = list(existing)
        for record in incoming:
            current = by_id.get(record.entry_id)
            if current is not None:
                if current.text == record.text:
                    already_present.append(record.entry_id or "")
                    continue
                return SessionFuseResult(
                    changed=False,
                    issues=[
                        f"{target_rel}: entry_id {record.entry_id} already exists with different text"
                        f"{immutable_note(target_rel)}"
                    ],
                )
            writable_records.append(record)
        writable_records = sorted(writable_records, key=_session_record_sort_key)
        if not _records_are_chronological(writable_records):
            return SessionFuseResult(
                changed=False,
                issues=[f"{target_rel}: imported entries are not chronological{imported_note}"],
            )
        session_writes.append((target_path, date_str, user, writable_records))

    for target_rel, incoming in sidecars_by_target.items():
        target_path = root / target_rel
        date_str = incoming[0].target_path.rsplit("/", 1)[-1].removesuffix(".md")
        existing = _working_tree_sidecars(root, target_rel, diagram_date=date_str)
        if not _records_are_chronological(existing):
            return SessionFuseResult(
                changed=False,
                issues=[f"{target_rel}: existing diagram blocks are not chronological{existing_note(target_rel)}"],
            )
        # Block identity is (authority identity, heading timestamp) - see the
        # comment on the planning side (base_sidecars/source_sidecars above).
        # Keying this dedup check by entry_id alone silently excluded every
        # adr_id-authored block (entry_id is None for those), so an ADR diagram
        # could never be recognised as already present: a brand-new diagram-
        # sidecar file that git's own merge already placed in the working tree
        # got the identical block appended a second time here, unconditionally,
        # every fuse. Entry-authored blocks were never affected - entry_id is
        # never None for those - which is why this only ever showed up on ADR
        # reviews.
        def _sidecar_identity(record: _DiagramSidecarRecord) -> tuple[str, str] | None:
            authority = f"entry:{record.entry_id}" if record.entry_id else (
                f"adr:{record.adr_id}" if record.adr_id else None
            )
            return (authority, record.timestamp or "") if authority else None

        by_identity = {
            key: record
            for record in existing
            if (key := _sidecar_identity(record)) is not None
        }
        writable_records = list(existing)
        for record in incoming:
            identity = _sidecar_identity(record)
            current = by_identity.get(identity) if identity is not None else None
            if current is not None:
                if current.text == record.text:
                    already_present.append(record.entry_id or record.adr_id or "")
                    continue
                label = f"entry_id {record.entry_id}" if record.entry_id else f"adr_id {record.adr_id}"
                return SessionFuseResult(
                    changed=False,
                    issues=[
                        f"{target_rel}: diagram for {label} already exists with different text"
                        f"{immutable_note(target_rel)}"
                    ],
                )
            writable_records.append(record)
        writable_records = sorted(writable_records, key=_session_record_sort_key)
        if not _records_are_chronological(writable_records):
            return SessionFuseResult(
                changed=False,
                issues=[f"{target_rel}: imported diagram blocks are not chronological{imported_note}"],
            )
        diagram_writes.append((target_path, date_str, writable_records))

    for target_rel, incoming in link_sidecars_by_target.items():
        target_path = root / target_rel
        date_str = incoming[0].target_path.rsplit("/", 1)[-1].removesuffix(".md")
        existing = _working_tree_link_sidecars(root, target_rel, link_date=date_str)
        if not _records_are_chronological(existing):
            return SessionFuseResult(
                changed=False,
                issues=[
                    f"{target_rel}: existing link sidecar blocks are not chronological{existing_note(target_rel)}"
                ],
            )
        # Block identity is (entry_id, heading timestamp), matching the plan
        # phase: one entry may carry several dated blocks, and only a block with
        # the SAME identity is compared for immutability.
        by_key = {
            (record.entry_id, record.timestamp or ""): record for record in existing if record.entry_id
        }
        writable_records = list(existing)
        for record in incoming:
            current = by_key.get((record.entry_id or "", record.timestamp or ""))
            if current is not None:
                if current.text == record.text:
                    already_present.append(record.entry_id or "")
                    continue
                return SessionFuseResult(
                    changed=False,
                    issues=[
                        f"{target_rel}: link sidecar for entry_id {record.entry_id} already exists with "
                        f"different text{immutable_note(target_rel)}"
                    ],
                )
            writable_records.append(record)
        writable_records = sorted(writable_records, key=_session_record_sort_key)
        if not _records_are_chronological(writable_records):
            return SessionFuseResult(
                changed=False,
                issues=[f"{target_rel}: imported link sidecar blocks are not chronological{imported_note}"],
            )
        link_sidecar_writes.append((target_path, date_str, writable_records))

    for target_rel, incoming in topic_sidecars_by_target.items():
        target_path = root / target_rel
        date_str = incoming[0].target_path.rsplit("/", 1)[-1].removesuffix(".md")
        existing = _working_tree_topic_sidecars(root, target_rel, topic_date=date_str)
        if not _records_are_chronological(existing):
            return SessionFuseResult(
                changed=False,
                issues=[
                    f"{target_rel}: existing topic sidecar blocks are not chronological{existing_note(target_rel)}"
                ],
            )
        by_key = {
            (record.entry_id, record.timestamp or ""): record for record in existing if record.entry_id
        }
        writable_records = list(existing)
        for record in incoming:
            current = by_key.get((record.entry_id or "", record.timestamp or ""))
            if current is not None:
                if current.text == record.text:
                    already_present.append(record.entry_id or "")
                    continue
                return SessionFuseResult(
                    changed=False,
                    issues=[
                        f"{target_rel}: topic sidecar for entry_id {record.entry_id} "
                        f"already exists with different text{immutable_note(target_rel)}"
                    ],
                )
            writable_records.append(record)
        writable_records = sorted(writable_records, key=_session_record_sort_key)
        if not _records_are_chronological(writable_records):
            return SessionFuseResult(
                changed=False,
                issues=[f"{target_rel}: imported topic sidecar blocks are not chronological{imported_note}"],
            )
        topic_sidecar_writes.append((target_path, date_str, writable_records))

    for target_path, date_str, user, writable_records in session_writes:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if user and not target_path.exists():
            _ensure_per_user_session_file(target_path, date_str, user)
        _write_chronological_session_file(target_path, date_str, writable_records, user=user)

    for target_path, date_str, writable_records in diagram_writes:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        _write_chronological_diagram_file(target_path, date_str, writable_records)

    for target_path, date_str, writable_records in link_sidecar_writes:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        _write_chronological_link_sidecar_file(target_path, date_str, writable_records)

    for target_path, date_str, writable_records in topic_sidecar_writes:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        _write_chronological_topic_sidecar_file(target_path, date_str, writable_records)

    for target_rel, rendered_adr in plan.adr_writes:
        target_path = root / target_rel
        target_path.parent.mkdir(parents=True, exist_ok=True)
        write_text_file(target_path, rendered_adr)

    for source_rel in removed_sources:
        source_path = root / source_rel
        if source_path.exists() and source_path.is_file():
            source_path.unlink()

    return SessionFuseResult(
        changed=bool(
            planned_entries
            or planned_sidecars
            or planned_link_sidecars
            or planned_topic_sidecars
            or removed_sources
        ),
        planned_entries=planned_entries,
        planned_sidecars=planned_sidecars,
        planned_link_sidecars=planned_link_sidecars,
        planned_topic_sidecars=planned_topic_sidecars,
        removed_sources=removed_sources,
        already_present=already_present,
    )


def session_fuse(
    cwd: str | Path = ".",
    *,
    branch: str,
    base: str = "HEAD",
    apply: bool = False,
    user_approved: bool = False,
    working_tree_is_base: bool = False,
) -> SessionFuseResult:
    """Fuse branch-local session entries into the current working tree.

    The command is intentionally Memory Seed-aware instead of relying on Git's
    line-oriented merge drivers: branch-only entries must carry ``branch:
    <branch>``, existing entries are immutable, target paths normalize to the
    current month-grouped layout, and apply mode is guarded by an in-progress
    Git merge.

    ``working_tree_is_base`` is internal: ``session_merge_branch`` sets it after
    resetting branch-touched session paths to base content, so a refusal can say
    which side's copy it validated. It changes no decision, only wording.

    """
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    if not (root / ".git").exists():
        return SessionFuseResult(changed=False, issues=["session fuse requires a Git repository"])
    if branch in {"main", "master"}:
        return SessionFuseResult(changed=False, issues=["source branch must not be main or master"])

    branch_commit = _resolve_commit(root, branch)
    if branch_commit is None:
        return SessionFuseResult(changed=False, issues=[f"source branch does not resolve to a commit: {branch}"])
    base_commit = _resolve_commit(root, base)
    if base_commit is None:
        return SessionFuseResult(changed=False, issues=[f"base ref does not resolve to a commit: {base}"])

    if apply:
        # Authorization before mechanics: apply mode writes, so under
        # merge_trigger 'manual' it needs the user's explicit go-ahead. Preview
        # mode (apply=False) is never gated. This closes the bypass where a raw
        # `git merge --no-ff --no-commit X` followed by `session fuse --apply`
        # would land a branch without the approval the handoff commands require.
        # session_merge_branch clears the same gate itself and passes
        # user_approved=True for its internal apply.
        block = _merge_trigger_block(root, user_approved)
        if block:
            return SessionFuseResult(changed=False, merge_trigger_blocked=True, issues=[block])
        merge_heads = _merge_head_commits(root)
        if merge_heads is None:
            return SessionFuseResult(changed=False, issues=["could not inspect MERGE_HEAD; refusing to apply fuse"])
        if not merge_heads:
            return SessionFuseResult(changed=False, issues=["--apply requires an in-progress git merge"])
        if branch_commit not in merge_heads:
            return SessionFuseResult(
                changed=False,
                issues=[f"--apply source branch {branch} ({branch_commit}) is not listed in MERGE_HEAD"],
            )

    plan, issues = _plan_session_fuse(root, source_ref=branch, base_ref=base, source_label=branch)
    if issues:
        return SessionFuseResult(changed=False, issues=issues)
    assert plan is not None
    if (plan.source_commit != branch_commit or plan.base_commit != base_commit
            or _resolve_commit(root, branch) != branch_commit
            or _resolve_commit(root, base) != base_commit):
        return SessionFuseResult(changed=False, issues=["integration refs changed during fuse planning"])
    if apply and (_resolve_commit(root, "HEAD") != base_commit
                  or _merge_head_commits(root) != [branch_commit]):
        return SessionFuseResult(changed=False, issues=["integration parents changed before fuse apply"])
    if not apply:
        return SessionFuseResult(
            changed=False,
            planned_entries=list(plan.planned_entries),
            planned_sidecars=list(plan.planned_sidecars),
            planned_link_sidecars=list(plan.planned_link_sidecars),
            planned_topic_sidecars=list(plan.planned_topic_sidecars),
            removed_sources=list(plan.removed_sources),
        )
    return _apply_session_fuse_plan(root, plan, working_tree_is_base=working_tree_is_base)


def _merge_trigger_block(root: Path, user_approved: bool) -> str | None:
    """Return a block message when ``merge_trigger`` is ``manual`` and the caller
    has not supplied explicit user authorization, else ``None``.

    The handoff functions (``session_merge_branch``, ``session_open_pr``) call
    this before any irreversible step. ``user_approved`` is the token that
    represents a human saying "go" — the CLI's ``--user-approved`` flag. An agent
    is contractually barred from supplying it on its own initiative, and the
    unattended MCP path never sets it (it declines outright instead). Under the
    default ``automatic`` trigger this is always ``None``, so unconfigured
    projects are unaffected.
    """
    if user_approved:
        return None
    if read_merge_trigger(root) != "manual":
        return None
    return (
        "merge_trigger is 'manual'; landing this branch needs explicit user "
        "authorization. Re-run with --user-approved once the user has approved it."
    )


def _source_branch_worktree(root: Path, branch: str) -> tuple[Path | None, str | None]:
    """Return the registered non-primary worktree for ``branch`` if one exists.

    A merge branch can be a bare ref, so the absence of a worktree is a normal
    no-op. This deliberately identifies only the branch being integrated;
    post-merge hygiene must not sweep unrelated worktrees as a side effect.
    """
    code, porcelain = _git_text(root, ("worktree", "list", "--porcelain"))
    if code != 0:
        return None, "could not enumerate registered worktrees"
    for index, item in enumerate(_parse_worktree_list(porcelain)):
        branch_ref = item.get("branch", "")
        if branch_ref.removeprefix("refs/heads/") != branch:
            continue
        if index == 0:
            return None, "source branch resolves to the primary worktree"
        raw_path = item.get("path", "")
        try:
            path = Path(raw_path).resolve()
        except (OSError, ValueError):
            return None, "source worktree path could not be resolved"
        if "locked" in item or "prunable" in item:
            return path, "source worktree is locked or prunable"
        return path, None
    return None, None


def _worktree_admin_identity(
    root: Path, path: Path, branch: str
) -> tuple[Path | None, tuple[int, int] | None, str | None]:
    """Prove that ``path`` is this repository's registered secondary checkout.

    The returned Git administrative path is captured before removal.  It lets a
    post-failure residue pass distinguish the exact checkout Git started
    removing from an arbitrary directory at the same filesystem location.
    """
    root = root.resolve()
    path = path.resolve()
    if _casefold_parts(path) == _casefold_parts(root):
        return None, None, "source worktree resolves to the primary checkout"
    if _is_relative_to_casefold(root, path):
        return None, None, "source worktree is an ancestor of the primary checkout"
    try:
        path_stat = path.lstat()
        attributes = getattr(path_stat, "st_file_attributes", 0)
    except OSError:
        return None, None, "source worktree path could not be inspected"
    directory_identity = (path_stat.st_dev, path_stat.st_ino)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if path.is_symlink() or (reparse_flag and attributes & reparse_flag):
        return None, None, "source worktree path is a symlink or reparse point"

    marker = path / ".git"
    try:
        marker_text = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None, None, "source worktree .git pointer could not be read"
    if not marker.is_file() or not marker_text.lower().startswith("gitdir:"):
        return None, None, "source worktree does not have a valid .git pointer"
    raw_admin = marker_text.split(":", 1)[1].strip()
    admin = Path(raw_admin)
    if not admin.is_absolute():
        admin = marker.parent / admin
    try:
        admin = admin.resolve()
    except (OSError, ValueError):
        return None, None, "source worktree Git administration path could not be resolved"

    code, common_text = _git_text(root, ("rev-parse", "--git-common-dir"))
    if code != 0 or not common_text:
        return None, None, "repository Git administration directory could not be resolved"
    common = Path(common_text)
    if not common.is_absolute():
        common = root / common
    registered_admin_root = common.resolve() / "worktrees"
    if (
        not _is_relative_to_casefold(admin, registered_admin_root)
        or _casefold_parts(admin.parent) != _casefold_parts(registered_admin_root)
    ):
        return None, None, "source worktree .git pointer is outside this repository's worktree registry"

    code, current_branch = _git_text(path, ("branch", "--show-current"))
    if code != 0 or current_branch != branch:
        return None, None, "source worktree branch identity changed before cleanup"
    return admin, directory_identity, None


def _remove_verified_tree(target: Path) -> None:
    """Recursively delete one already-verified exact target, clearing read-only bits."""
    removal_target = target
    if os.name == "nt":
        raw = str(target)
        if raw.startswith("\\\\"):
            removal_target = Path("\\\\?\\UNC\\" + raw[2:])
        elif not raw.startswith("\\\\?\\"):
            removal_target = Path("\\\\?\\" + raw)

    def _clear_readonly(function: Callable[[str], None], name: str, _exc_info: object) -> None:
        os.chmod(name, stat.S_IWRITE)
        function(name)

    shutil.rmtree(removal_target, onerror=_clear_readonly)


# What a deregistered worktree's administration directory may still hold. On
# Windows `git worktree remove` can delete the registration files (`gitdir`,
# `HEAD`, `index`) and then fail on the rest, and git ignores what it leaves.
# Anything outside this set is not git's leftover, so the stub is retained.
_WORKTREE_ADMIN_STUB_ENTRIES = frozenset(
    {
        "ORIG_HEAD",
        "HEAD",
        "index",
        "commondir",
        "config.worktree",
        "COMMIT_EDITMSG",
        "AUTO_MERGE",
        "logs",
        "refs",
    }
)


def _remove_worktree_admin_stub(
    root: Path,
    expected_admin: Path,
    *,
    remover: Callable[[Path], None] | None = None,
    attempts: int = 3,
    delay_seconds: float = 0.5,
) -> tuple[bool, str]:
    """Remove the exact ``.git/worktrees/<name>`` stub a partial removal left.

    Acts only on the administration path proven before removal, and only once
    it has lost its ``gitdir`` file (git no longer registers it) and holds
    nothing beyond git's own leftovers. The observed deletion failures were
    transient locks, so it retries briefly; a stub that survives is reported,
    never raised.
    """
    stub = expected_admin
    if not stub.exists():
        return True, ""
    code, common_text = _git_text(root, ("rev-parse", "--git-common-dir"))
    if code != 0 or not common_text:
        return False, f"Git administration stub {stub} kept: registry could not be resolved"
    common = Path(common_text)
    if not common.is_absolute():
        common = root / common
    try:
        registry = common.resolve() / "worktrees"
        resolved = stub.resolve()
        attributes = getattr(stub.lstat(), "st_file_attributes", 0)
        entries = {child.name for child in stub.iterdir()}
    except OSError:
        return False, f"Git administration stub {stub} kept: it could not be inspected"
    if _casefold_parts(resolved.parent) != _casefold_parts(registry):
        return False, f"Git administration stub {stub} kept: it is outside the worktree registry"
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if stub.is_symlink() or (reparse_flag and attributes & reparse_flag):
        return False, f"Git administration stub {stub} kept: it is a symlink or reparse point"
    if "gitdir" in entries:
        return False, f"Git administration stub {stub} kept: it still registers a worktree"
    unexpected = sorted(entries - _WORKTREE_ADMIN_STUB_ENTRIES)
    if unexpected:
        return False, f"Git administration stub {stub} kept: unexpected entries {', '.join(unexpected)}"

    last_error: OSError | None = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(delay_seconds)
        try:
            (remover or _remove_verified_tree)(stub)
        except OSError as exc:
            last_error = exc
        if not stub.exists():
            return True, "removed Git administration stub"
    reason = str(last_error) if last_error else "it was not deleted"
    return False, f"Git administration stub {stub} remains after {attempts} attempt(s): {reason}"


def _remove_deregistered_worktree_residue(
    root: Path,
    path: Path,
    branch: str,
    expected_admin: Path,
    expected_directory_identity: tuple[int, int],
    *,
    remover: Callable[[Path], None] | None = None,
) -> tuple[bool, str]:
    """Remove one exact directory left by a partial ``git worktree remove``.

    This is intentionally narrower than worktree GC.  It may act only on the
    source checkout whose Git identity was proven immediately before this merge
    attempted removal; it never discovers or sweeps other residue.
    """
    code, porcelain = _git_text(root, ("worktree", "list", "--porcelain"))
    if code != 0:
        return False, "could not re-read registered worktrees after removal failure"
    target_parts = _casefold_parts(path.resolve())
    for item in _parse_worktree_list(porcelain):
        raw = item.get("path")
        if not raw:
            continue
        try:
            registered = Path(raw).resolve()
        except (OSError, ValueError):
            return False, "a registered worktree path could not be resolved"
        if _casefold_parts(registered) == target_parts:
            return False, "source worktree remains registered after removal failure"

    if not path.exists():
        return True, "Git removed the directory despite reporting failure"
    try:
        resolved = path.resolve()
        path_stat = path.lstat()
        attributes = getattr(path_stat, "st_file_attributes", 0)
    except OSError:
        return False, "residual source worktree path could not be inspected"
    if _casefold_parts(resolved) != target_parts:
        return False, "residual source worktree path identity changed"
    if (path_stat.st_dev, path_stat.st_ino) != expected_directory_identity:
        return False, "residual source worktree directory was replaced after Git removal began"
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if path.is_symlink() or (reparse_flag and attributes & reparse_flag):
        return False, "residual source worktree became a symlink or reparse point"

    marker = path / ".git"
    if marker.exists():
        try:
            marker_text = marker.read_text(encoding="utf-8").strip()
            raw_admin = marker_text.split(":", 1)[1].strip()
            actual_admin = Path(raw_admin)
            if not actual_admin.is_absolute():
                actual_admin = marker.parent / actual_admin
            actual_admin = actual_admin.resolve()
        except (OSError, UnicodeError, ValueError, IndexError):
            return False, "residual source worktree .git pointer could not be verified"
        if _casefold_parts(actual_admin) != _casefold_parts(expected_admin):
            return False, "residual source worktree .git identity changed"

    merged_code, _ = _git_text(root, ("merge-base", "--is-ancestor", branch, "HEAD"))
    if merged_code != 0:
        return False, "source branch is no longer confirmed merged into HEAD"

    try:
        (remover or _remove_verified_tree)(path)
    except OSError as exc:
        return False, f"verified residue removal failed: {exc}"
    if path.exists():
        return False, "verified residue removal returned without deleting the directory"
    return True, "removed verified directory residue after Git deregistration"


def _process_host_paths() -> list[Path]:
    """Paths the current process depends on: its working directory and interpreter."""
    paths: list[Path] = []
    for candidate in (lambda: Path.cwd(), lambda: Path(sys.executable), lambda: Path(sys.prefix)):
        try:
            value = candidate()
        except (OSError, ValueError):
            continue
        if str(value):
            paths.append(value)
    return paths


def _worktree_hosting_paths(worktree: Path) -> list[str]:
    """Return which of this process's host paths live inside ``worktree``."""
    try:
        target = worktree.resolve()
    except OSError:
        return []
    hosted: list[str] = []
    for host in _process_host_paths():
        try:
            resolved = host.resolve()
        except OSError:
            continue
        if resolved == target or target in resolved.parents:
            hosted.append(str(host))
    return hosted


def _cleanup_merged_source_worktree(
    root: Path, branch: str
) -> tuple[str | None, str | None, str | None, int]:
    """Attempt the narrow, post-commit cleanup for one integrated branch.

    The existing worktree-GC remover owns bounded Git retries.  If Git partly
    succeeds by deregistering the checkout but leaves its directory behind, an
    exact-target fallback removes only the checkout whose Git identity was
    proven immediately before removal.  Any failed proof remains visible as a
    cleanup-pending result; the successful merge is never rolled back.
    """
    path, discovery_issue = _source_branch_worktree(root, branch)
    if path is None:
        return None, "retained", discovery_issue or "no registered source worktree", 0
    if discovery_issue:
        return str(path), "retained", discovery_issue, 0

    code, status = _git_text(path, ("status", "--porcelain"))
    if code != 0:
        return str(path), "retained", "could not verify source worktree cleanliness", 0
    if status.strip():
        return str(path), "retained", "source worktree has uncommitted or untracked changes", 0

    admin, directory_identity, identity_issue = _worktree_admin_identity(root, path, branch)
    if admin is None or directory_identity is None:
        return str(path), "retained", identity_issue or "source worktree identity could not be proven", 0

    merged_code, _ = _git_text(root, ("merge-base", "--is-ancestor", branch, "HEAD"))
    if merged_code != 0:
        return str(path), "retained", "source branch is not confirmed merged into HEAD", 0

    # A home worktree is the agent's durable environment: park it (detach at the merge
    # commit, release its lease) instead of removing it. Parking deletes nothing, so a
    # caller running from inside the home is the normal case, not a hazard.
    from .worktree_home import is_home_worktree, park_home

    if is_home_worktree(root, path):
        merge_commit = _resolve_commit(root, "HEAD")
        parked, park_detail = park_home(root, path, merge_commit)
        return str(path), "parked" if parked else "retained", park_detail, 1

    # Never remove the checkout the caller itself runs from. On Windows the
    # running interpreter stays locked while everything around it is deleted,
    # leaving a venv that breaks every later git hook for that process.
    hosted = _worktree_hosting_paths(path)
    if hosted:
        return (
            str(path),
            "cleanup-pending",
            "the calling process runs from this worktree ("
            + ", ".join(hosted)
            + "); leave the worktree, then remove it from the primary checkout",
            0,
        )

    # Keep the ordinary lock-aware Git remover in one place.  The fallback below
    # is available only after this exact checkout has been deregistered.
    from .worktree_gc import _remove_one_worktree

    removed, attempts, detail = _remove_one_worktree(root, str(path), max_attempts=3)
    if removed:
        return str(path), "removed", detail, attempts

    # Windows may deregister a worktree while failing to delete its directory.
    # Re-read registration so callers can distinguish a hidden Trace worktree
    # from an active checkout that was retained for later attention.
    remaining, _ = _source_branch_worktree(root, branch)
    if remaining is None:
        residue_removed, residue_detail = _remove_deregistered_worktree_residue(
            root, path, branch, admin, directory_identity
        )
        # The admin stub is independent of the checkout directory: Git often
        # deletes the checkout and leaves `.git/worktrees/<name>` behind.
        stub_removed, stub_detail = _remove_worktree_admin_stub(root, admin)
        details = "; ".join(item for item in (residue_detail, stub_detail) if item)
        if residue_removed and stub_removed:
            return str(path), "removed", details, attempts + 1
        return str(path), "cleanup-pending", f"{detail}; {details}", attempts + 1
    return str(path), "retained", detail, attempts


def _abort_refused_merge(
    root: Path, result: SessionMergeBranchResult | SessionPreparePrBranchResult
) -> None:
    """Undo the merge a refusal is about to return from, and say so.

    Every caller of this has already decided the merge cannot proceed and has
    nothing for a human to resolve in the tree: the refusal is about record
    content or git plumbing, not about conflicting lines. Leaving MERGE_HEAD
    behind in that state only strands the next command ("a git merge is already
    in progress"), which is how a 2026-08-09 refusal deadlocked a branch. A
    GENUINE content conflict is never routed here - it keeps the merge in
    progress for the named conflict owner.

    Appends its own line AFTER the caller's refusal, so ``issues[0]`` stays the
    reason. A failed abort keeps ``merge_in_progress`` true and reports why.
    """
    merge_heads = _merge_head_commits(root)
    if merge_heads is None:
        result.merge_in_progress = True
        result.issues.append("could not inspect MERGE_HEAD; leaving repository state untouched")
        return
    if not merge_heads:
        result.merge_in_progress = False
        return
    code, out = _git_text(root, ("merge", "--abort"))
    if code != 0:
        result.merge_in_progress = True
        result.issues.append(
            f"merge left in progress and could not be aborted automatically: {out or '(no output)'}"
        )
        return
    result.merge_in_progress = False
    result.merge_aborted = True
    result.issues.append("merge aborted automatically; nothing was committed")


def _merged_rule_id_issues(root: Path) -> list[str]:
    """Two branches can add the same BR ID in different files; Git merges that cleanly."""
    from .rules import duplicate_id_issues, has_register

    return duplicate_id_issues(root) if has_register(root) else []


def session_merge_branch(
    cwd: str | Path = ".",
    *,
    branch: str,
    dry_run: bool = False,
    user_approved: bool = False,
) -> SessionMergeBranchResult:
    """Merge a task branch and fuse its branch-local session memory in one step.

    Wraps the documented integration dance (fuse dry-run, ``git merge --no-ff
    --no-commit``, ``session fuse --apply``, commit) into a single command so
    orchestrators cannot skip the fuse step and let a raw line-merge land
    session entries out of chronological order. Fails closed: any fuse issue
    aborts before the merge starts, and any non-session conflict leaves the
    merge in progress for manual resolution instead of guessing.
    """
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    if not (root / ".git").exists():
        return SessionMergeBranchResult(committed=False, issues=["session merge-branch requires a Git repository"])
    if branch in {"main", "master"}:
        return SessionMergeBranchResult(committed=False, issues=["source branch must not be main or master"])

    branch_commit = _resolve_commit(root, branch)
    if branch_commit is None:
        return SessionMergeBranchResult(committed=False, issues=[f"source branch does not resolve to a commit: {branch}"])
    base_commit = _resolve_commit(root, "HEAD")
    if base_commit is None:
        return SessionMergeBranchResult(committed=False, issues=["HEAD does not resolve to a commit"])

    merge_heads = _merge_head_commits(root)
    if merge_heads is None:
        return SessionMergeBranchResult(
            committed=False,
            merge_in_progress=True,
            issues=["could not inspect MERGE_HEAD; leaving repository state untouched"],
        )
    if merge_heads:
        return SessionMergeBranchResult(
            committed=False,
            merge_in_progress=True,
            issues=["a git merge is already in progress; finish or abort it before session merge-branch"],
        )
    dirty_paths = _git_dirty_paths(root)
    if dirty_paths is None:
        return SessionMergeBranchResult(committed=False, issues=["could not read git status"])
    if dirty_paths:
        listing = "; ".join(dirty_paths[:10])
        if len(dirty_paths) > 10:
            listing += f"; ... ({len(dirty_paths) - 10} more)"
        return SessionMergeBranchResult(
            committed=False,
            issues=[f"working tree is not clean; commit or stash these paths first: {listing}"],
        )

    # merge_trigger gate: under 'manual', a real merge needs explicit user
    # authorization. A dry run only previews and is never gated. Placed after the
    # cheap validations so a bad branch name still reports a branch error first.
    if not dry_run:
        block = _merge_trigger_block(root, user_approved)
        if block:
            return SessionMergeBranchResult(committed=False, merge_trigger_blocked=True, issues=[block])

    # Fuse dry-run gate: any session-memory problem (modified existing entry,
    # missing entry_id/branch provenance, duplicate ids, ...) aborts before the
    # git merge ever starts, so a fail-closed result has no merge state to clean.
    preview = session_fuse(root, branch=branch, base="HEAD", apply=False)
    if preview.issues:
        return SessionMergeBranchResult(committed=False, issues=list(preview.issues))
    if _resolve_commit(root, branch) != branch_commit or _resolve_commit(root, "HEAD") != base_commit:
        return SessionMergeBranchResult(committed=False, issues=["integration refs changed before preview completed"])

    source_worktree, source_worktree_issue = _source_branch_worktree(root, branch)
    cadence = commit_cadence(root, base_ref="HEAD", target_ref=branch)
    result = SessionMergeBranchResult(
        committed=False,
        planned_entries=list(preview.planned_entries),
        planned_sidecars=list(preview.planned_sidecars),
        planned_link_sidecars=list(preview.planned_link_sidecars),
        planned_topic_sidecars=list(preview.planned_topic_sidecars),
        removed_sources=list(preview.removed_sources),
        already_present=list(preview.already_present),
        source_worktree=str(source_worktree) if source_worktree is not None else None,
        worktree_cleanup_status="planned" if source_worktree is not None else None,
        worktree_cleanup_detail=source_worktree_issue,
        cadence=cadence,
        cadence_warnings=list(cadence.warnings),
    )
    if dry_run:
        return result

    if _resolve_commit(root, branch) != branch_commit or _resolve_commit(root, "HEAD") != base_commit:
        result.issues.append("integration refs changed before merge")
        return result
    merge_code, merge_out = _git_text(root, ("merge", "--no-ff", "--no-commit", branch))
    # Exit code 1 is ambiguous (conflict vs. real failure); the presence of
    # MERGE_HEAD is the reliable signal that a merge actually started.
    merge_heads = _merge_head_commits(root)
    if merge_heads is None:
        result.merge_in_progress = True
        result.issues.append("could not inspect MERGE_HEAD after git merge; leaving repository state untouched")
        return result
    if not merge_heads:
        if merge_code != 0:
            result.issues.append(f"git merge failed without starting a merge: {merge_out or '(no output)'}")
        # rc 0 with no MERGE_HEAD: branch is already merged into HEAD.
        return result
    if _resolve_commit(root, "HEAD") != base_commit or merge_heads != [branch_commit]:
        result.issues.append("integration parents changed during merge")
        _abort_refused_merge(root, result)
        return result

    code, conflicted = _git_lines(root, ("diff", "--name-only", "--diff-filter=U"))
    if code != 0:
        result.issues.append("could not enumerate conflicted paths")
        _abort_refused_merge(root, result)
        return result
    # The one exit that keeps the merge in progress: a real content conflict has
    # a named owner who must resolve it in the tree.
    non_session = [path for path in conflicted if not _is_recognized_session_tree_path(path)]
    if non_session:
        result.merge_in_progress = True
        result.conflicts = non_session
        return result

    # Reset every branch-touched session path that also exists on base back to
    # base's committed content. This guarantees the fuse apply below never sees
    # conflict markers, and it undoes any silent git auto-merge that landed
    # entries by physical position instead of timestamp without a conflict.
    changed_paths = _changed_session_paths(root, base_commit, branch_commit)
    if changed_paths is None:
        result.issues.append(f"could not compute changed session files for branch {branch}")
        _abort_refused_merge(root, result)
        return result
    base_paths = set(_git_ref_paths(root, base_commit))
    for rel_path in sorted(changed_paths & base_paths):
        if not _is_recognized_session_tree_path(rel_path):
            result.issues.append(
                f"{rel_path}: {_unfusable_session_path_reason(rel_path)} Refusing to reset it to base "
                "content, which would silently discard branch work."
            )
            _abort_refused_merge(root, result)
            return result
        code, _ = _git_text(root, ("checkout", base_commit, "--", rel_path))
        if code != 0:
            result.issues.append(f"could not reset {rel_path} to base content")
            _abort_refused_merge(root, result)
            return result

    # This function already cleared the merge_trigger gate above, so authorize
    # its own internal apply rather than re-asking a question already answered.
    applied = session_fuse(
        root,
        branch=branch,
        base=base_commit,
        apply=True,
        user_approved=True,
        working_tree_is_base=True,
    )
    if applied.issues:
        result.issues.extend(applied.issues)
        _abort_refused_merge(root, result)
        return result
    result.planned_entries = list(applied.planned_entries)
    result.planned_sidecars = list(applied.planned_sidecars)
    result.planned_link_sidecars = list(applied.planned_link_sidecars)
    result.planned_topic_sidecars = list(applied.planned_topic_sidecars)
    result.removed_sources = list(applied.removed_sources)
    result.already_present = list(applied.already_present)

    duplicates = _merged_rule_id_issues(root)
    if duplicates:
        result.issues.extend(duplicates)
        _abort_refused_merge(root, result)
        return result

    # The clean-tree precondition makes this sweep safe: the only changes under
    # sessions/ at this point are the merge itself plus fuse's writes/removals.
    code, _ = _git_text(root, ("add", "-A", "--", *_fuse_stage_pathspecs(root)))
    if code != 0:
        result.issues.append("could not stage fused session files")
        _abort_refused_merge(root, result)
        return result

    code, remaining = _git_lines(root, ("diff", "--name-only", "--diff-filter=U"))
    if code != 0 or remaining:
        listing = ", ".join(remaining) if remaining else "(unknown)"
        result.issues.append(f"unmerged paths remain after fuse: {listing}")
        _abort_refused_merge(root, result)
        return result

    # Memory-Entry trailer stamping (approved plan, 2026-07-11): one trailer
    # per entry this fuse imports, appended below git's prepared merge message
    # so find_trailer_commits resolves each fused entry to this merge commit.
    # planned_entries is diffed against the base commit, so entries that
    # reached base earlier are never claimed; already_present only records
    # working-tree placement by git's own auto-merge and does not exclude.
    # Best-effort: a stamping failure must not abort an otherwise-clean merge.
    result.stamped_entries = _stamp_memory_entry_trailers(root, result.planned_entries)

    # Capture the exact merge-state base immediately before the commit attempt:
    # it is evidence needed to distinguish this operation's landed merge from
    # any unrelated HEAD movement after a timeout or other subprocess failure.
    pre_commit_head = _resolve_commit(root, "HEAD")
    code, commit_out = _git_text(root, ("commit", "--no-edit"))
    if code != 0 and not _reconcile_failed_merge_commit(
        root,
        pre_commit_head,
        branch_commit,
        _expected_memory_entry_trailers(result.planned_entries),
    ):
        merge_heads = _merge_head_commits(root)
        result.merge_in_progress = merge_heads is None or bool(merge_heads)
        if merge_heads is None:
            result.issues.append("could not inspect MERGE_HEAD; leaving repository state untouched")
        result.issues.append(f"git commit failed: {commit_out or '(no output)'}")
        return result

    result.committed = True
    # Optional, derived Graphify index. The merge is already committed; an
    # unavailable or failed refresh is a visible warning, never a merge refusal.
    try:
        from .graphify_refresh import refresh_after_merge

        graphify_result = refresh_after_merge(root)
        result.graphify_refresh_status = graphify_result.status
        if graphify_result.warning:
            result.post_merge_warnings.append(graphify_result.warning)
    except Exception as exc:
        result.post_merge_warnings.append(f"Graphify index refresh failed after merge: {exc}")
    if result.source_worktree is not None:
        cleanup_path, cleanup_status, cleanup_detail, cleanup_attempts = _cleanup_merged_source_worktree(
            root, branch
        )
        result.source_worktree = cleanup_path or result.source_worktree
        result.worktree_cleanup_status = cleanup_status
        result.worktree_cleanup_detail = cleanup_detail
        result.worktree_cleanup_attempts = cleanup_attempts
    return result


def session_prepare_pr_branch(
    cwd: str | Path = ".",
    *,
    branch: str,
    base_branch: str | None = None,
    dry_run: bool = False,
) -> SessionPreparePrBranchResult:
    """Prepare a task branch for host-side PR merge by replaying chronology locally.

    The current worktree must already be on ``branch``. The command merges the
    target base branch into the task branch, resets any branch-touched session
    files back to base content, reapplies the branch's own session entries in
    chronological order, and commits the merge. This makes the later host merge
    trivially clean without teaching GitHub how to reorder append-only logs.
    """
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    if not (root / ".git").exists():
        return SessionPreparePrBranchResult(ready=False, issues=["session prepare-pr requires a Git repository"])
    if branch in {"main", "master"}:
        return SessionPreparePrBranchResult(ready=False, issues=["source branch must not be main or master"])

    current_branch = _current_branch_name(root)
    if not current_branch:
        return SessionPreparePrBranchResult(ready=False, issues=["detached HEAD; switch to the task branch before preparing a PR"])
    if current_branch != branch:
        return SessionPreparePrBranchResult(
            ready=False,
            issues=[f"current branch is {current_branch}; switch to {branch} before preparing a PR"],
            source_branch=current_branch,
        )

    dirty_paths = _git_dirty_paths(root)
    if dirty_paths is None:
        return SessionPreparePrBranchResult(ready=False, issues=["could not read git status"], source_branch=branch)
    if dirty_paths:
        return SessionPreparePrBranchResult(
            ready=False,
            source_branch=branch,
            issues=[_format_dirty_paths_issue(dirty_paths)],
        )

    merge_heads = _merge_head_commits(root)
    if merge_heads is None:
        return SessionPreparePrBranchResult(
            ready=False,
            merge_in_progress=True,
            source_branch=branch,
            issues=["could not inspect MERGE_HEAD; leaving repository state untouched"],
        )
    if merge_heads:
        return SessionPreparePrBranchResult(
            ready=False,
            merge_in_progress=True,
            source_branch=branch,
            issues=["a git merge is already in progress; finish or abort it before session prepare-pr"],
        )

    resolved_base_branch, base_ref, _base_commit, base_issue = _resolve_pr_base_branch(
        root,
        base_branch,
        source_branch=branch,
    )
    if base_issue:
        return SessionPreparePrBranchResult(ready=False, source_branch=branch, issues=[base_issue])
    assert resolved_base_branch is not None and base_ref is not None
    if resolved_base_branch == branch:
        return SessionPreparePrBranchResult(
            ready=False,
            base_branch=resolved_base_branch,
            source_branch=branch,
            issues=["source branch and PR base branch must differ"],
        )

    plan, issues = _plan_session_fuse(root, source_ref=branch, base_ref=base_ref, source_label=branch)
    if issues:
        return SessionPreparePrBranchResult(
            ready=False,
            base_branch=resolved_base_branch,
            source_branch=branch,
            issues=issues,
        )
    assert plan is not None
    if (_resolve_commit(root, "HEAD") != plan.source_commit
            or _resolve_commit(root, branch) != plan.source_commit
            or _resolve_commit(root, base_ref) != plan.base_commit):
        return SessionPreparePrBranchResult(
            ready=False,
            base_branch=resolved_base_branch,
            source_branch=branch,
            issues=["integration refs changed during PR preparation planning"],
        )

    result = SessionPreparePrBranchResult(
        ready=False,
        base_branch=resolved_base_branch,
        source_branch=branch,
        planned_entries=list(plan.planned_entries),
        planned_sidecars=list(plan.planned_sidecars),
        planned_link_sidecars=list(plan.planned_link_sidecars),
        planned_topic_sidecars=list(plan.planned_topic_sidecars),
        removed_sources=list(plan.removed_sources),
    )
    if dry_run:
        result.ready = True
        result.branch_head = plan.source_commit
        return result

    if (_resolve_commit(root, "HEAD") != plan.source_commit
            or _resolve_commit(root, branch) != plan.source_commit
            or _resolve_commit(root, base_ref) != plan.base_commit):
        result.issues.append("integration refs changed before PR preparation merge")
        return result
    merge_code, merge_out = _git_text(
        root,
        ("merge", "--no-ff", "--no-commit", "-m", f"Merge branch '{resolved_base_branch}' into {branch}", plan.base_commit),
    )
    merge_heads = _merge_head_commits(root)
    if merge_heads is None:
        result.merge_in_progress = True
        result.issues.append("could not inspect MERGE_HEAD after git merge; leaving repository state untouched")
        return result
    if not merge_heads:
        if merge_code != 0:
            result.issues.append(f"git merge failed without starting a merge: {merge_out or '(no output)'}")
            return result
        # Already up to date with base: nothing to rewrite or commit.
        duplicates = _merged_rule_id_issues(root)
        if duplicates:
            result.issues.extend(duplicates)
            return result
        result.ready = True
        result.changed = False
        result.branch_head = _resolve_commit(root, "HEAD")
        return result
    if _resolve_commit(root, "HEAD") != plan.source_commit or merge_heads != [plan.base_commit]:
        result.issues.append("integration parents changed during PR preparation merge")
        _abort_refused_merge(root, result)
        return result

    code, conflicted = _git_lines(root, ("diff", "--name-only", "--diff-filter=U"))
    if code != 0:
        result.issues.append("could not enumerate conflicted paths")
        _abort_refused_merge(root, result)
        return result
    # As in session_merge_branch, a real content conflict is the sole exit that
    # keeps the merge in progress for its human owner.
    non_session = [path for path in conflicted if not _is_recognized_session_tree_path(path)]
    if non_session:
        result.merge_in_progress = True
        result.conflicts = non_session
        return result

    base_paths = set(_git_ref_paths(root, plan.base_commit))
    for rel_path in sorted(set(plan.changed_paths) & base_paths):
        if not _is_recognized_session_tree_path(rel_path):
            result.issues.append(
                f"{rel_path}: {_unfusable_session_path_reason(rel_path)} Refusing to reset it to base "
                "content, which would silently discard branch work."
            )
            _abort_refused_merge(root, result)
            return result
        code, _ = _git_text(root, ("checkout", plan.base_commit, "--", rel_path))
        if code != 0:
            result.issues.append(f"could not reset {rel_path} to base content")
            _abort_refused_merge(root, result)
            return result

    if (_resolve_commit(root, "HEAD") != plan.source_commit
            or _resolve_commit(root, branch) != plan.source_commit
            or _resolve_commit(root, base_ref) != plan.base_commit
            or _merge_head_commits(root) != [plan.base_commit]):
        result.issues.append("integration parents changed before PR preparation fuse")
        _abort_refused_merge(root, result)
        return result

    applied = _apply_session_fuse_plan(root, plan, working_tree_is_base=True)
    if applied.issues:
        result.issues.extend(applied.issues)
        _abort_refused_merge(root, result)
        return result
    result.planned_entries = list(applied.planned_entries)
    result.planned_sidecars = list(applied.planned_sidecars)
    result.planned_link_sidecars = list(applied.planned_link_sidecars)
    result.planned_topic_sidecars = list(applied.planned_topic_sidecars)
    result.removed_sources = list(applied.removed_sources)
    result.already_present = list(applied.already_present)

    code, _ = _git_text(root, ("add", "-A", "--", *_fuse_stage_pathspecs(root)))
    if code != 0:
        result.issues.append("could not stage prepared session files")
        _abort_refused_merge(root, result)
        return result

    code, remaining = _git_lines(root, ("diff", "--name-only", "--diff-filter=U"))
    if code != 0 or remaining:
        listing = ", ".join(remaining) if remaining else "(unknown)"
        result.issues.append(f"unmerged paths remain after branch prep: {listing}")
        _abort_refused_merge(root, result)
        return result

    duplicates = _merged_rule_id_issues(root)
    if duplicates:
        result.issues.extend(duplicates)
        _abort_refused_merge(root, result)
        return result

    result.stamped_entries = _stamp_memory_entry_trailers(root, result.planned_entries)

    code, commit_out = _git_text(root, ("commit", "--no-edit"))
    if code != 0:
        merge_heads = _merge_head_commits(root)
        result.merge_in_progress = merge_heads is None or bool(merge_heads)
        if merge_heads is None:
            result.issues.append("could not inspect MERGE_HEAD; leaving repository state untouched")
        result.issues.append(f"git commit failed: {commit_out or '(no output)'}")
        return result

    result.ready = True
    result.changed = True
    result.prep_commit = _resolve_commit(root, "HEAD")
    result.branch_head = result.prep_commit
    return result


def _gh_text(root: Path, args: Sequence[str]) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            cwd=str(root),
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return 1, "", ""
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _gh_json(root: Path, args: Sequence[str]) -> tuple[int, object | None]:
    code, out, _err = _gh_text(root, args)
    if code != 0 or not out:
        return code, None
    try:
        return code, json.loads(out)
    except json.JSONDecodeError:
        return code, None


def _format_pr_body(
    *,
    source_branch: str,
    base_branch: str,
    planned_entries: Sequence[str],
    planned_sidecars: Sequence[str],
    planned_link_sidecars: Sequence[str],
    planned_topic_sidecars: Sequence[str],
    removed_sources: Sequence[str],
    changed: bool,
) -> str:
    lines = [
        "## Summary",
        "",
        f"- Prepared `{source_branch}` for host-side merge into `{base_branch}`.",
        (
            "- Branch-side session chronology preparation ran and rewrote branch-local session files as needed."
            if changed else
            "- Branch-side session chronology preparation found nothing to rewrite."
        ),
        "",
        "## Session entries",
        "",
    ]
    if planned_entries:
        lines.extend(f"- `{planned}`" for planned in planned_entries)
    else:
        lines.append("- None.")
    lines.extend(["", "## Diagram sidecars", ""])
    if planned_sidecars:
        lines.extend(f"- `{planned}`" for planned in planned_sidecars)
    else:
        lines.append("- None.")
    lines.extend(["", "## Link sidecars", ""])
    if planned_link_sidecars:
        lines.extend(f"- `{planned}`" for planned in planned_link_sidecars)
    else:
        lines.append("- None.")
    lines.extend(["", "## Topic sidecars", ""])
    if planned_topic_sidecars:
        lines.extend(f"- `{planned}`" for planned in planned_topic_sidecars)
    else:
        lines.append("- None.")
    lines.extend(["", "## Source path removals", ""])
    if removed_sources:
        lines.extend(f"- `{source}`" for source in removed_sources)
    else:
        lines.append("- None.")
    lines.extend(
        [
            "",
            "## Validation",
            "",
            f"- `memory-seed session prepare-pr --branch {source_branch} --base-branch {base_branch}` passed.",
        ]
    )
    return "\n".join(lines)


def session_open_pr(
    cwd: str | Path = ".",
    *,
    branch: str,
    base_branch: str | None = None,
    remote_name: str = "origin",
    dry_run: bool = False,
    user_approved: bool = False,
) -> SessionOpenPrResult:
    """Prepare a branch, push it normally, and open a PR with `gh`.

    A declared `integration_mode: pr` authorizes this normal non-force path
    only. Missing origin/gh/auth or a failed fresh-base fetch fail closed before
    the branch is modified. Under `merge_trigger: manual`, opening the PR is the
    handoff and needs explicit user authorization (`user_approved`); a dry run
    only previews and is never gated.
    """
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    if not (root / ".git").exists():
        return SessionOpenPrResult(opened=False, dry_run=dry_run, issues=["session open-pr requires a Git repository"])

    if not dry_run:
        block = _merge_trigger_block(root, user_approved)
        if block:
            return SessionOpenPrResult(
                opened=False, dry_run=dry_run, source_branch=branch, merge_trigger_blocked=True, issues=[block]
            )

    dirty_paths = _git_dirty_paths(root)
    if dirty_paths is None:
        return SessionOpenPrResult(opened=False, dry_run=dry_run, source_branch=branch, issues=["could not read git status"])
    if dirty_paths:
        return SessionOpenPrResult(
            opened=False,
            dry_run=dry_run,
            source_branch=branch,
            issues=[_format_dirty_paths_issue(dirty_paths)],
        )

    remote_url_code, remote_url = _git_text(root, ("remote", "get-url", remote_name))
    if remote_url_code != 0 or not remote_url:
        return SessionOpenPrResult(
            opened=False,
            dry_run=dry_run,
            source_branch=branch,
            remote_name=remote_name,
            issues=[f"missing remote '{remote_name}'; use local-merge or add that remote first"],
        )

    resolved_base_branch, _base_ref, _base_commit, base_issue = _resolve_pr_base_branch(
        root, base_branch, source_branch=branch,
    )
    if base_issue:
        return SessionOpenPrResult(
            opened=False, dry_run=dry_run, source_branch=branch, remote_name=remote_name,
            remote_url=remote_url, issues=[base_issue],
        )
    assert resolved_base_branch is not None and _base_ref is not None
    # Ordinary session provenance is planned after the tracking ref is refreshed
    # during PR preparation; this preflight only checks the host tooling.
    code, _out, _err = _gh_text(root, ("--version",))
    if code != 0:
        return SessionOpenPrResult(
            opened=False,
            dry_run=dry_run,
            source_branch=branch,
            remote_name=remote_name,
            remote_url=remote_url,
            issues=["gh is not available; use local-merge or install/authenticate gh first"],
        )
    code, _out, _err = _gh_text(root, ("auth", "status"))
    if code != 0:
        return SessionOpenPrResult(
            opened=False,
            dry_run=dry_run,
            source_branch=branch,
            remote_name=remote_name,
            remote_url=remote_url,
            issues=["gh is not authenticated; use local-merge or authenticate gh first"],
        )

    if not dry_run:
        refresh_issue = _refresh_pr_base_branch(
            root,
            remote_name=remote_name,
            base_branch=resolved_base_branch,
        )
        if refresh_issue:
            return SessionOpenPrResult(
                opened=False,
                base_branch=resolved_base_branch,
                source_branch=branch,
                remote_name=remote_name,
                remote_url=remote_url,
                issues=[refresh_issue],
            )

    prepared = session_prepare_pr_branch(root, branch=branch, base_branch=base_branch, dry_run=dry_run)
    result = SessionOpenPrResult(
        opened=False,
        dry_run=dry_run,
        base_branch=prepared.base_branch,
        source_branch=prepared.source_branch or branch,
        remote_name=remote_name,
        remote_url=remote_url,
        planned_entries=list(prepared.planned_entries),
        planned_sidecars=list(prepared.planned_sidecars),
        planned_link_sidecars=list(prepared.planned_link_sidecars),
        planned_topic_sidecars=list(prepared.planned_topic_sidecars),
        removed_sources=list(prepared.removed_sources),
        already_present=list(prepared.already_present),
        stamped_entries=list(prepared.stamped_entries),
        prep_commit=prepared.prep_commit,
        branch_head=prepared.branch_head,
        conflicts=list(prepared.conflicts),
        issues=list(prepared.issues),
    )
    if result.issues or result.conflicts or not prepared.ready:
        return result

    assert result.base_branch is not None
    result.pr_title = f"Integrate {result.source_branch} into {result.base_branch}"
    result.pr_body = _format_pr_body(
        source_branch=result.source_branch or branch,
        base_branch=result.base_branch,
        planned_entries=result.planned_entries,
        planned_sidecars=result.planned_sidecars,
        planned_link_sidecars=result.planned_link_sidecars,
        planned_topic_sidecars=result.planned_topic_sidecars,
        removed_sources=result.removed_sources,
        changed=prepared.changed,
    )
    if dry_run:
        return result

    code, push_out = _git_text(root, ("push", "--set-upstream", remote_name, branch))
    if code != 0:
        result.issues.append(push_out or f"git push to {remote_name} failed")
        return result
    result.pushed = True
    result.branch_head = _resolve_commit(root, "HEAD")

    code, pr_out, pr_err = _gh_text(
        root,
        (
            "pr",
            "create",
            "--base",
            result.base_branch,
            "--head",
            branch,
            "--title",
            result.pr_title,
            "--body",
            result.pr_body,
        ),
    )
    if code != 0:
        result.issues.append(pr_err or pr_out or "gh pr create failed")
        return result
    result.pr_created = True
    result.pr_url = pr_out.splitlines()[-1].strip() if pr_out else None
    result.opened = True
    return result


def migrate_session_month_layout(cwd: str | Path = ".", dry_run: bool = False) -> SessionLayoutMigrationResult:
    """Migrate old flat/day session paths into the month-grouped layout.

    This is separate from ``migrate sessions-layout``: it preserves whether a
    source was flat or per-user and only changes the filesystem grouping. It is
    explicit, idempotent, backs up sources before removal, and blocks unsafe
    target merges with duplicate ``entry_id`` or per-user ``hash_id`` values.
    """
    runtime = resolve_runtime(cwd)
    target_root = runtime.workspace_root
    sessions_dir = runtime.memory_dir / "sessions"
    if not sessions_dir.is_dir():
        return SessionLayoutMigrationResult(changed=False)

    participant_slugs = {participant.slug for participant in read_project_participants(target_root)}
    sources: list[tuple[Path, Path, str]] = []
    issues: list[str] = []

    for doc in iter_session_documents(sessions_dir):
        if doc.layout == "legacy-flat":
            target = _session_flat_path(sessions_dir, doc.session_date)
        elif doc.layout == "per-user-day" and doc.user is not None:
            if participant_slugs and doc.user not in participant_slugs:
                issues.append(f"{doc.path.relative_to(sessions_dir).as_posix()}: unknown user '{doc.user}'")
                continue
            target = session_path(sessions_dir, doc.session_date, doc.user)
        else:
            continue
        if doc.path == target:
            continue
        sources.append((doc.path, target, "session"))

    for diagram_doc in iter_diagram_sidecar_documents(sessions_dir):
        if diagram_doc.layout != "legacy-diagram":
            if diagram_doc.malformed_reason:
                issues.append(f"{diagram_doc.path.relative_to(sessions_dir).as_posix()}: {diagram_doc.malformed_reason}")
            continue
        if diagram_doc.malformed_reason or not diagram_doc.diagram_date:
            issues.append(f"{diagram_doc.path.relative_to(sessions_dir).as_posix()}: {diagram_doc.malformed_reason}")
            continue
        target = sessions_dir / "diagrams" / diagram_doc.diagram_date[:7] / f"{diagram_doc.diagram_date}.md"
        if diagram_doc.path != target:
            sources.append((diagram_doc.path, target, "diagram"))

    planned = sorted(
        f"{source.relative_to(sessions_dir).as_posix()} -> {target.relative_to(sessions_dir).as_posix()}"
        for source, target, _ in sources
    )
    if issues:
        return SessionLayoutMigrationResult(changed=False, planned=planned, issues=issues)
    if not sources:
        return SessionLayoutMigrationResult(changed=False, planned=planned)

    for source, target, kind in sources:
        try:
            source_text = source.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(f"{source.relative_to(sessions_dir).as_posix()}: unreadable ({exc})")
            continue
        if not target.exists():
            continue
        try:
            target_text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            issues.append(f"{target.relative_to(sessions_dir).as_posix()}: unreadable ({exc})")
            continue
        source_ids = set(_ENTRY_ID_RE.findall(source_text))
        target_ids = set(_ENTRY_ID_RE.findall(target_text))
        duplicates = sorted(source_ids & target_ids)
        if duplicates:
            issues.append(
                f"{target.relative_to(sessions_dir).as_posix()}: duplicate entry_id(s) block safe merge: "
                + ", ".join(duplicates)
            )
        if kind == "session":
            source_hash = _hash_id_from_file_frontmatter(source_text)
            target_hash = _hash_id_from_file_frontmatter(target_text)
            if source_hash and target_hash and source_hash == target_hash:
                issues.append(
                    f"{target.relative_to(sessions_dir).as_posix()}: duplicate hash_id blocks safe merge: {source_hash}"
                )
        if kind == "session" and target.exists() and not _flat_session_entries(source_text):
            issues.append(f"{source.relative_to(sessions_dir).as_posix()}: no session entry headings to append")

    if issues:
        return SessionLayoutMigrationResult(changed=False, planned=planned, issues=issues)
    if dry_run:
        return SessionLayoutMigrationResult(changed=False, planned=planned)

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backed_up: list[Path] = []
    migrated: list[str] = []

    for source, _, _ in sources:
        backed_up.append(_backup_session_source(target_root, sessions_dir, source, timestamp))

    for source, target, kind in sorted(sources, key=lambda item: item[1].relative_to(sessions_dir).as_posix()):
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if kind == "session":
                _append_session_entries(target, _source_entries_for_append(source))
            else:
                existing = target.read_text(encoding="utf-8")
                addition = source.read_text(encoding="utf-8").rstrip()
                separator = "\n\n" if existing and not existing.endswith("\n\n") else ""
                write_text_file(target, existing + separator + addition + "\n")
        else:
            _copy_text_file(source, target)
        source.unlink()
        migrated.append(target.relative_to(sessions_dir).as_posix())

    return SessionLayoutMigrationResult(
        changed=bool(migrated or backed_up),
        planned=planned,
        migrated=migrated,
        backed_up=backed_up,
    )


SEED_FILES = [
    SeedFile(SEED_ROOT / "AGENTS.md", "AGENTS.md"),
    # Passive Graphify scope template. It never enables a build by itself.
    SeedFile(SEED_ROOT / ".graphifyignore", ".graphifyignore"),
    SeedFile(SEED_ROOT / "CLAUDE.md", "CLAUDE.md", agent="claude"),
    SeedFile(SEED_ROOT / "GEMINI.md", "GEMINI.md", agent="gemini"),
    SeedFile(SEED_ROOT / ".github" / "copilot-instructions.md", ".github/copilot-instructions.md", agent="copilot"),
    # End-of-session routine command shortcuts (the routine itself lives in
    # agent-rules.md). Seeded only for agents with a verified repo-level custom-
    # command mechanism: Claude (.claude/commands/*.md) and Gemini
    # (.gemini/commands/*.toml). Codex/Cursor invoke the routine via agent-rules.md.
    SeedFile(SEED_ROOT / ".claude" / "commands" / "esr.md", ".claude/commands/esr.md", agent="claude"),
    SeedFile(SEED_ROOT / ".gemini" / "commands" / "esr.toml", ".gemini/commands/esr.toml", agent="gemini"),
    # Start-of-session orientation command shortcuts (routine in
    # .memory-seed/skills/orientation.md; Codex/Cursor invoke it via agent-rules.md).
    SeedFile(SEED_ROOT / ".claude" / "commands" / "situate.md", ".claude/commands/situate.md", agent="claude"),
    SeedFile(SEED_ROOT / ".gemini" / "commands" / "situate.toml", ".gemini/commands/situate.toml", agent="gemini"),
    SeedFile(SEED_ROOT / ".agents" / "README.md", ".agents/README.md"),
    SeedFile(SEED_ROOT / ".agents" / "developer.md", ".agents/developer.md"),
    SeedFile(SEED_ROOT / ".agents" / "content-creator.md", ".agents/content-creator.md"),
    SeedFile(SEED_ROOT / ".agents" / "researcher.md", ".agents/researcher.md"),
    SeedFile(SEED_ROOT / ".agents" / "sales-rep.md", ".agents/sales-rep.md"),
    SeedFile(SEED_ROOT / ".agents" / "solo-founder.md", ".agents/solo-founder.md"),
    SeedFile(SEED_ROOT / ".agents" / "copywriter.md", ".agents/copywriter.md"),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "agent-rules.md",
        ".memory-seed/agent-rules.md",
    ),
    SeedFile(SEED_ROOT / MEMORY_DIR_NAME / "archive" / ".gitkeep", ".memory-seed/archive/.gitkeep"),
    # Deploy-once project-local topic vocabulary (destination is runtime-local
    # under .memory-seed/, so update never overwrites project curation).
    SeedFile(SEED_ROOT / MEMORY_DIR_NAME / "topics.yaml", ".memory-seed/topics.yaml"),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "project-bootstrap.md",
        ".memory-seed/project-bootstrap.md",
    ),
    *(
        SeedFile(
            SEED_ROOT
            / MEMORY_DIR_NAME
            / "retrieval-profiles"
            / profile_id
            / f"v{profile_version}.yaml",
            _core_retrieval_profile_destination(profile_id, profile_version),
        )
        for profile_id, profile_version in CORE_RETRIEVAL_PROFILES
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "security_triage.md",
        ".memory-seed/skills/security_triage.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "copywriter-conversion.md",
        ".memory-seed/skills/copywriter-conversion.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "code_search.md",
        ".memory-seed/skills/code_search.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "decision_marking.md",
        ".memory-seed/skills/decision_marking.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "graphify_analysis.md",
        ".memory-seed/skills/graphify_analysis.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "agent_collaboration.md",
        ".memory-seed/skills/agent_collaboration.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "superpowers_integration.md",
        ".memory-seed/skills/superpowers_integration.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "history_retrieval.md",
        ".memory-seed/skills/history_retrieval.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "session_logging.md",
        ".memory-seed/skills/session_logging.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "compact_mermaid_diagrams.md",
        ".memory-seed/skills/compact_mermaid_diagrams.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "orientation.md",
        ".memory-seed/skills/orientation.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "end_of_turn.md",
        ".memory-seed/skills/end_of_turn.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "worktree_reconciliation.md",
        ".memory-seed/skills/worktree_reconciliation.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "business_rules.md",
        ".memory-seed/skills/business_rules.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "adr_sweep.md",
        ".memory-seed/skills/adr_sweep.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "memory_hygiene.md",
        ".memory-seed/skills/memory_hygiene.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "risk_signaling.md",
        ".memory-seed/skills/risk_signaling.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "subagent_orientation.md",
        ".memory-seed/skills/subagent_orientation.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "skill_architecture.md",
        ".memory-seed/skills/skill_architecture.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "proposal_lifecycle.md",
        ".memory-seed/skills/proposal_lifecycle.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "design_discovery.md",
        ".memory-seed/skills/design_discovery.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "subproject_runtime.md",
        ".memory-seed/skills/subproject_runtime.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "link_swarm.md",
        ".memory-seed/skills/link_swarm.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "topic_swarm.md",
        ".memory-seed/skills/topic_swarm.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "index.md",
        ".memory-seed/skills/index.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "data_architecture.md",
        ".memory-seed/skills/data_architecture.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "developer-rendered-ui-debugging.md",
        ".memory-seed/skills/developer-rendered-ui-debugging.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "local_compilation.md",
        ".memory-seed/skills/local_compilation.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "systematic_debugging.md",
        ".memory-seed/skills/systematic_debugging.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "memory_consolidation.md",
        ".memory-seed/skills/memory_consolidation.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "memory_doctor.md",
        ".memory-seed/skills/memory_doctor.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "release_publishing.md",
        ".memory-seed/skills/release_publishing.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "document_ingestion.md",
        ".memory-seed/skills/document_ingestion.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "docx_render_windows.md",
        ".memory-seed/skills/docx_render_windows.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "skills" / "office_document_editing.md",
        ".memory-seed/skills/office_document_editing.md",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "sessions" / ".gitkeep",
        ".memory-seed/sessions/.gitkeep",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "hooks" / "session-log-check.py",
        ".memory-seed/hooks/session-log-check.py",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "hooks" / "memory-retrieval-check.py",
        ".memory-seed/hooks/memory-retrieval-check.py",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "hooks" / "session-start-context.py",
        ".memory-seed/hooks/session-start-context.py",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "hooks" / "prepare-commit-msg.py",
        ".memory-seed/hooks/prepare-commit-msg.py",
    ),
    SeedFile(
        SEED_ROOT / MEMORY_DIR_NAME / "hooks" / "file-touch-decisions.py",
        ".memory-seed/hooks/file-touch-decisions.py",
    ),
]

# Shim written into .git/hooks/ so git runs the repo-tracked trailer stamper.
# Non-Windows installs use this portable shell delegator; Windows installs use
# an absolute-Python wrapper from _git_prepare_commit_msg_shim().
_GIT_PREPARE_COMMIT_MSG_SHIM = """#!/bin/sh
# Installed by memory-seed (hooks install): stamps Memory-Entry and
# Memory-Implements trailers. Delegates to the repo-tracked script.
root="$(git rev-parse --show-toplevel)" || exit 0
script="$root/.memory-seed/hooks/prepare-commit-msg.py"
[ -f "$script" ] || exit 0
if command -v python3 >/dev/null 2>&1; then
  python3 "$script" "$@"
else
  python "$script" "$@"
fi
"""


def _git_prepare_commit_msg_shim() -> str:
    if os.name != "nt":
        return _GIT_PREPARE_COMMIT_MSG_SHIM
    # Git for Windows normally runs shell hooks, but some locked-down Windows
    # sessions fail before the shell script starts. An absolute-Python shebang
    # avoids sh/env and delegates to the repo-tracked standalone script.
    return f"""#!{sys.executable}
# Installed by memory-seed (hooks install): stamps Memory-Entry and
# Memory-Implements trailers. Delegates to the repo-tracked script.
import runpy
import subprocess
import sys
from pathlib import Path


def main():
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
    except Exception:
        return 0
    if proc.returncode != 0:
        return 0
    root = proc.stdout.strip()
    if not root:
        return 0
    script = Path(root) / ".memory-seed" / "hooks" / "prepare-commit-msg.py"
    if not script.is_file():
        return 0
    old_argv = sys.argv[:]
    try:
        sys.argv = [str(script), *sys.argv[1:]]
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        # The repo-tracked hook reserves a non-zero exit only for an explicit
        # cadence refusal.  All operational failures are handled by that script
        # as success, so propagate this one policy decision on Windows too.
        return exc.code if isinstance(exc.code, int) else 0
    except Exception:
        return 0
    finally:
        sys.argv = old_argv
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""


def _git_common_hooks_dir(root: Path) -> Path | None:
    git_dir_lines = _git_capture(root, "rev-parse", "--git-common-dir")
    if not git_dir_lines:
        return None
    git_dir = Path(git_dir_lines[0].strip())
    if not git_dir.is_absolute():
        git_dir = root / git_dir
    return git_dir / "hooks"


def git_hook_status(cwd: Path | str = ".") -> GitHookStatus:
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    hooks_dir = _git_common_hooks_dir(root)
    if hooks_dir is None:
        return GitHookStatus(
            is_git_repo=False,
            state="no-git",
            message="No git repository found.",
        )

    hook_path = hooks_dir / "prepare-commit-msg"
    hook_path_str = hook_path.as_posix()
    if not hook_path.exists():
        return GitHookStatus(
            is_git_repo=True,
            state="missing",
            message="Memory-Entry trailer hook is missing. Run `memory-seed hooks repair`.",
            hook_path=hook_path_str,
            repairable=True,
        )

    existing = read_text_file(hook_path)
    if "Installed by memory-seed" not in existing:
        return GitHookStatus(
            is_git_repo=True,
            state="foreign",
            message=(
                "A foreign prepare-commit-msg hook is installed; Memory Seed will not overwrite it. "
                "Merge the Memory Seed hook manually if commit trailers are required."
            ),
            hook_path=hook_path_str,
        )

    shim = _git_prepare_commit_msg_shim()
    if existing != shim:
        return GitHookStatus(
            is_git_repo=True,
            state="stale-managed",
            message="Memory Seed prepare-commit-msg hook is stale. Run `memory-seed hooks repair`.",
            hook_path=hook_path_str,
            managed=True,
            repairable=True,
        )

    if os.name == "nt":
        first_line = existing.splitlines()[0] if existing.splitlines() else ""
        if first_line.startswith("#!") and not Path(first_line[2:]).exists():
            return GitHookStatus(
                is_git_repo=True,
                state="broken-python",
                message=(
                    "Memory Seed prepare-commit-msg hook points at a missing Python executable. "
                    "Run `memory-seed hooks repair`."
                ),
                hook_path=hook_path_str,
                managed=True,
                repairable=True,
            )

    script = root / MEMORY_DIR_NAME / "hooks" / "prepare-commit-msg.py"
    if not script.is_file():
        return GitHookStatus(
            is_git_repo=True,
            state="script-missing",
            message=(
                "Memory Seed git hook is installed, but .memory-seed/hooks/prepare-commit-msg.py "
                "is missing. Run `memory-seed update`."
            ),
            hook_path=hook_path_str,
            managed=True,
        )

    return GitHookStatus(
        is_git_repo=True,
        state="current",
        message="Memory Seed prepare-commit-msg hook is current.",
        hook_path=hook_path_str,
        managed=True,
        current=True,
    )


def install_git_hooks(cwd: Path | str = ".") -> list[str]:
    """Write the prepare-commit-msg shim into .git/hooks (idempotent).

    Returns the list of actions taken; empty when there is no git repository.
    An existing hook that memory-seed did not write is left untouched and
    reported instead of overwritten.
    """
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    # --git-common-dir, not --git-dir: in a linked worktree git resolves hooks
    # from the COMMON dir - installing there covers every linked worktree.
    hooks_dir = _git_common_hooks_dir(root)
    if hooks_dir is None:
        return []
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "prepare-commit-msg"
    shim = _git_prepare_commit_msg_shim()
    if hook_path.exists():
        existing = read_text_file(hook_path)
        if "Installed by memory-seed" in existing:
            if existing == shim:
                return [f"prepare-commit-msg: already installed ({hook_path})"]
            try:
                write_text_file(hook_path, shim)
            except OSError as exc:
                return [f"prepare-commit-msg: NOT refreshed - could not write {hook_path}: {exc}"]
            return [f"prepare-commit-msg: refreshed ({hook_path})"]
        return [
            f"prepare-commit-msg: NOT installed - a hook that memory-seed did not write "
            f"already exists at {hook_path}; merge the shim manually"
        ]
    try:
        write_text_file(hook_path, shim)
    except OSError as exc:
        return [f"prepare-commit-msg: NOT installed - could not write {hook_path}: {exc}"]
    try:
        hook_path.chmod(0o755)
    except OSError:
        pass
    return [f"prepare-commit-msg: installed ({hook_path})"]

CORE_SKILL_NAMES = (
    "decision_marking.md",
    "session_logging.md",
    "history_retrieval.md",
    "orientation.md",
    "end_of_turn.md",
    "worktree_reconciliation.md",
    "business_rules.md",
    "adr_sweep.md",
    "memory_hygiene.md",
    "risk_signaling.md",
    "subagent_orientation.md",
    "memory_doctor.md",
    "memory_consolidation.md",
    "subproject_runtime.md",
    # Task Packets keep delegated workers aligned with ADRs and decisions, so the
    # collaboration skill that defines them ships with every runtime.
    "agent_collaboration.md",
)

# Profiles that no longer exist. Project configs naming them are migrated by
# `update`; asking for them explicitly gets this explanation instead.
REMOVED_SKILL_PROFILES: dict[str, str] = {
    "collaboration": (
        "The 'collaboration' skill profile was removed: agent_collaboration.md "
        "(Task Packets and handoffs) is now a core skill and is always installed."
    ),
}

SKILL_PROFILES: dict[str, SkillProfile] = {
    "coding": SkillProfile(
        "Source exploration, systematic debugging, local validation, rendered-UI debugging, and durable data-structure work.",
        (
            "code_search.md",
            "graphify_analysis.md",
            "local_compilation.md",
            "systematic_debugging.md",
            "data_architecture.md",
            "developer-rendered-ui-debugging.md",
            "superpowers_integration.md",
        ),
    ),
    "security": SkillProfile(
        "Security-sensitive review, secret handling, and permission-risk triage.",
        ("security_triage.md",),
    ),
    "planning": SkillProfile(
        "Proposal lifecycle management and evidence-backed consequential design discovery.",
        ("proposal_lifecycle.md", "design_discovery.md"),
    ),
    "release": SkillProfile(
        "Package publishing, tags, changelog, and release verification.",
        ("release_publishing.md",),
    ),
    "documents": SkillProfile(
        "Document ingestion, Office editing, and Windows DOCX render QA.",
        ("document_ingestion.md", "office_document_editing.md", "docx_render_windows.md"),
    ),
    "marketing": SkillProfile(
        "Conversion copy, launch copy, CTAs, and product-positioning text.",
        ("copywriter-conversion.md",),
    ),
    "diagramming": SkillProfile(
        "Compact Mermaid layout plus Mermaid-first D2 selection guidance.",
        ("compact_mermaid_diagrams.md",),
    ),
    "governance": SkillProfile(
        "Skill architecture, trigger registry, profile, and seed/live parity maintenance.",
        ("skill_architecture.md",),
    ),
    "curation": SkillProfile(
        "Large-scale memory-graph curation: model-swarm lifecycle-edge and topic enrichment over a mature corpus.",
        ("link_swarm.md", "topic_swarm.md"),
    ),
}

OPTIONAL_SKILL_NAMES = tuple(
    sorted({skill for profile in SKILL_PROFILES.values() for skill in profile.skills})
)

SKILL_DESCRIPTIONS = {
    "business_rules.md": "Keep a business project's rules register, separate from ADRs.",
    "adr_sweep.md": "Review ADR coverage and freshness with evidence-backed advisory recommendations.",
    "agent_collaboration.md": "Coordinate branch, worktree, and multi-agent handoff workflows.",
    "code_search.md": "Use precise repository search and symbol lookup before broad reads.",
    "decision_marking.md": "Leave non-authoritative hard or soft decision breadcrumbs in supported agent rollouts.",
    "compact_mermaid_diagrams.md": "Produce compact Mermaid diagrams and decide when D2 is justified.",
    "copywriter-conversion.md": "Write conversion-focused product and launch copy.",
    "data_architecture.md": "Handle durable schema, cache, ranking, and retrieval-contract changes.",
    "design_discovery.md": "Assess consequential choices through reuse, evidence, alternatives, and proportionate trials.",
    "developer-rendered-ui-debugging.md": "Debug rendered browser UI: stale assets, hit targets, SVG/canvas, panes.",
    "docx_render_windows.md": "Render DOCX pages to images for Windows visual QA.",
    "document_ingestion.md": "Convert binary documents into readable Markdown/text.",
    "graphify_analysis.md": "Run Graphify structural analysis for architecture, dependency-impact, and call-path evidence.",
    "link_swarm.md": "Enrich lifecycle edges at scale via a human-gated model-judgment swarm.",
    "local_compilation.md": "Validate local build, test, package, and CLI behavior.",
    "office_document_editing.md": "Create or edit Office documents programmatically.",
    "proposal_lifecycle.md": "Move proposal docs through inbox, todo, completed, and reference states.",
    "release_publishing.md": "Prepare and verify package releases.",
    "security_triage.md": "Triage security, privacy, and destructive-operation risks.",
    "skill_architecture.md": "Design and maintain skill/profile boundaries and trigger registry entries.",
    "superpowers_integration.md": "Route optional Superpowers delegation while retaining Memory Seed safety and integration ownership.",
    "systematic_debugging.md": "Diagnose unexpected behaviour with causal hypotheses, discriminating tests, and fresh verification.",
    "topic_swarm.md": "Backfill decision-level topics at scale via a pilot-gated, human-approved judgment swarm.",
    "worktree_reconciliation.md": "Reconcile worktree-local session history with Git evidence before cleanup.",
}

PROPOSAL_LIFECYCLE_ARTIFACTS = (
    "docs/inbox/.gitkeep",
    "docs/todo/.gitkeep",
    "docs/todo/completed/.gitkeep",
    "docs/reference/.gitkeep",
)

_CLAUDE_HOOK_COMMAND = "python3 .memory-seed/hooks/session-log-check.py"
_CODEX_HOOK_COMMAND = "python3 .memory-seed/hooks/session-log-check.py --codex"
_CURSOR_HOOK_COMMAND = "python3 .memory-seed/hooks/session-log-check.py --cursor"
_GEMINI_HOOK_COMMAND = "python3 .memory-seed/hooks/session-log-check.py --gemini"

_CLAUDE_RETRIEVAL_COMMAND = "python3 .memory-seed/hooks/memory-retrieval-check.py"
_CODEX_RETRIEVAL_COMMAND = "python3 .memory-seed/hooks/memory-retrieval-check.py --codex"
_CURSOR_RETRIEVAL_COMMAND = "python3 .memory-seed/hooks/memory-retrieval-check.py --cursor"
_GEMINI_RETRIEVAL_COMMAND = "python3 .memory-seed/hooks/memory-retrieval-check.py --gemini"

# PostToolUse file-touch hook: when an edit touches a file named in a live
# decision's F: refs, inject that decision + lifecycle status + the duty to
# record replaces/evolves if contradicted. Mid-turn by design - the only point
# a single-turn headless session can still be influenced (field evidence E8).
# The hook filters tool_name itself, so no matcher is needed in the config.
_CLAUDE_FILE_TOUCH_COMMAND = "python3 .memory-seed/hooks/file-touch-decisions.py"

# SessionStart orientation hook: routes agents through AGENTS.md, consumes the
# shared situate report, and injects the measured direct-or-summarize route for
# the whole latest session file. It never injects entry bodies or invokes a
# model. Fires once per session, unlike the per-prompt reminder.
_CLAUDE_STARTUP_COMMAND = "python3 .memory-seed/hooks/session-start-context.py"
_CODEX_STARTUP_COMMAND = "python3 .memory-seed/hooks/session-start-context.py --codex"
_CURSOR_STARTUP_COMMAND = "python3 .memory-seed/hooks/session-start-context.py --cursor"
_GEMINI_STARTUP_COMMAND = "python3 .memory-seed/hooks/session-start-context.py --gemini"
_COPILOT_STARTUP_COMMAND = "python3 .memory-seed/hooks/session-start-context.py --copilot"
_COPILOT_STOP_COMMAND = "python3 .memory-seed/hooks/session-log-check.py --copilot"
_COPILOT_FILE_TOUCH_COMMAND = "python3 .memory-seed/hooks/file-touch-decisions.py --copilot"

_MCP_SERVER_COMMAND = "uvx"
# Pinned so `uvx` cannot keep serving a stale cached build: an unpinned
# `--from memory-seed` respawned a 2.21.0 server after 2.22 was installed
# (2026-09-23). `update` rewrites the pin, so it moves with each upgrade.
_MCP_SERVER_ARGS = ["--from", f"memory-seed=={PACKAGE_VERSION}", "memory-seed-mcp", "--stdio"]
_MCP_SERVER_KEY = "memory-seed"
# Commands the _merge_*_mcp upserts will overwrite. Anything else on our key is
# left alone, which is what lets a checkout point .mcp.json at its own build
# (`uv run --no-sync python -m memory_seed.mcp_server`) and keep it across an
# update. DO NOT add "uv" here: this repo dogfoods itself through exactly that
# entry, and adding it would silently revert the config on the next update, at
# which point the MCP server goes back to the published package and the
# attention log stops accumulating with nothing to show it stopped.
# tests/test_mcp_local_build.py pins this.
_OWN_MCP_COMMANDS = {"uvx", "memory-seed-mcp"}

# GitHub Copilot CLI integration. Its MCP config is repo-local at .github/mcp.json
# with a distinct schema (type + tools). Current Copilot CLI and cloud agents process
# command-hook output for sessionStart, agentStop, and postToolUse, including resumed
# and non-interactive sessions where prompt hooks do not fire. The commands use lower-
# camel event names so their payload/output contract is unambiguous. VS Code also reads
# this file, so each --copilot script ignores VS Code-compatible payloads and lets the
# Claude-format workspace hooks own editor events without duplicate processing.
# type "stdio" (over the also-valid "local") is the GitHub-documented preferred
# value for compatibility with VS Code and other MCP clients.
_COPILOT_MCP_EXPECTED = {
    "type": "stdio",
    "command": _MCP_SERVER_COMMAND,
    "args": _MCP_SERVER_ARGS,
    "tools": ["*"],
}
# VS Code (Copilot Chat / agent mode) reads MCP servers from .vscode/mcp.json under
# the "servers" key (NOT "mcpServers" like the CLI / Cursor configs).
_VSCODE_MCP_EXPECTED = {
    "type": "stdio",
    "command": _MCP_SERVER_COMMAND,
    "args": _MCP_SERVER_ARGS,
}
_COPILOT_STARTUP_MARKER = "memory-seed:"

BOOTSTRAP_GENERATED_FILES = [
    ".memory-seed/index.md",
    ".memory-seed/policy.md",
]


def get_version() -> str:
    return VERSION


def generate_session_entry_id(
    *,
    timestamp: str,
    title: str,
    user_initials: str,
    agent_type: str,
    project_path: str,
    subproject_path: str | None,
) -> str:
    metadata = "\n".join(
        (
            timestamp.strip(),
            title.strip(),
            user_initials.strip(),
            agent_type.strip(),
            project_path.strip(),
            "" if subproject_path is None else subproject_path.strip(),
        )
    )
    digest = hashlib.sha256(metadata.encode("utf-8")).digest()[:10]
    return f"mse_{_base32_crockford(digest)}"


def _base32_crockford(data: bytes) -> str:
    value = int.from_bytes(data, "big")
    chars: list[str] = []
    total_chars = (len(data) * 8 + 4) // 5
    for shift in range((total_chars - 1) * 5, -1, -5):
        chars.append(_CROCKFORD_BASE32_ALPHABET[(value >> shift) & 0b11111])
    return "".join(chars)


def _home_dir() -> Path | None:
    try:
        return Path.home().resolve()
    except (OSError, RuntimeError):
        return None


def _legacy_runtime_dir(candidate: Path) -> Path | None:
    """The legacy runtime folder in ``candidate``, matched by its exact on-disk name.

    ``.AGENTS`` is the legacy runtime. On case-insensitive filesystems (Windows,
    default macOS) a plain ``is_dir()`` also matches ``.agents``, which is Memory
    Seed's own persona folder and the cross-agent skills folder other tools use.
    """
    legacy = candidate / LEGACY_MEMORY_DIR_NAME
    if not legacy.is_dir():
        return None
    try:
        names = {entry.name for entry in os.scandir(candidate)}
    except OSError:
        return None
    return legacy if LEGACY_MEMORY_DIR_NAME in names else None


def resolve_runtime(cwd: str | Path = ".") -> Runtime:
    start = Path(cwd).resolve()
    if start.exists() and start.is_file():
        start = start.parent

    for candidate in (start, *start.parents):
        memory_dir = candidate / MEMORY_DIR_NAME
        if memory_dir.is_dir():
            return Runtime(
                workspace_root=candidate,
                memory_dir=memory_dir.resolve(),
                legacy=False,
            )

    home = _home_dir()
    for candidate in (start, *start.parents):
        if home is not None and _is_relative_to_casefold(home, candidate):
            # Never adopt a legacy runtime at or above the home folder: ~/.agents is the
            # shared user-level skills folder other agents use, not a Memory Seed project.
            break
        memory_dir = _legacy_runtime_dir(candidate)
        if memory_dir is not None:
            return Runtime(
                workspace_root=candidate,
                memory_dir=memory_dir.resolve(),
                legacy=True,
            )

    return Runtime(
        workspace_root=start,
        memory_dir=start / MEMORY_DIR_NAME,
        legacy=False,
    )


def _merge_cursor_hook(target_root: Path) -> bool:
    """Upsert the session-log afterAgentResponse hook in .cursor/hooks.json."""
    return _merge_cursor_event_hook(
        target_root / ".cursor" / "hooks.json",
        "afterAgentResponse",
        _CURSOR_HOOK_COMMAND,
        "session-log-check.py",
    )


def _merge_gemini_hook(target_root: Path) -> bool:
    """Upsert the session-log AfterAgent hook in .gemini/settings.json.

    Gemini's turn-end event is `AfterAgent` (it has no `Stop` event). Earlier
    versions wrote `Stop`, which never fired; _strip_gemini_dead_hooks removes it.
    """
    return _merge_grouped_hook(
        target_root / ".gemini" / "settings.json",
        "AfterAgent",
        _GEMINI_HOOK_COMMAND,
        "session-log-check.py",
    )


def _merge_codex_hook(target_root: Path) -> bool:
    """Upsert the session-log Stop hook in .codex/hooks.json."""
    return _merge_grouped_hook(
        target_root / ".codex" / "hooks.json",
        "Stop",
        _CODEX_HOOK_COMMAND,
        "session-log-check.py",
    )


def _merge_claude_hook(target_root: Path) -> bool:
    """Upsert the session-log Stop hook in .claude/settings.json."""
    return _merge_grouped_hook(
        target_root / ".claude" / "settings.json",
        "Stop",
        _CLAUDE_HOOK_COMMAND,
        "session-log-check.py",
    )


def _merge_claude_file_touch_hook(target_root: Path) -> bool:
    """Upsert the file-touch decision-surfacing PostToolUse hook in .claude/settings.json."""
    return _merge_grouped_hook(
        target_root / ".claude" / "settings.json",
        "PostToolUse",
        _CLAUDE_FILE_TOUCH_COMMAND,
        "file-touch-decisions.py",
    )


def _merge_grouped_hook(config_path: Path, event: str, command: str, script_name: str) -> bool:
    """Upsert a command hook under hooks.<event> in matcher-group form.

    Used for Claude Code, Codex, and Gemini, which share the
    hooks.<event>[].hooks[].{type, command} shape.

    Identifies our entry by script_name (the stable filename). If an entry
    with that script is found with a different command, updates it in place.
    Returns True if the file was written, False if already current.
    """
    data: dict = {}
    if config_path.exists():
        try:
            data = read_json_file(config_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    for group in data.get("hooks", {}).get(event, []):
        for hook in group.get("hooks", []):
            if hook.get("command") == command:
                return False
            if script_name in (hook.get("command") or ""):
                hook["command"] = command
                write_json_file(config_path, data)
                return True

    data.setdefault("hooks", {}).setdefault(event, []).append(
        {"hooks": [{"type": "command", "command": command}]}
    )

    write_json_file(config_path, data)

    return True


def _merge_cursor_event_hook(config_path: Path, event: str, command: str, script_name: str) -> bool:
    """Upsert a command hook under hooks.<event> in Cursor's flat list form.

    Identifies our entry by script_name. Updates in place if command changed.
    Returns True if the file was written, False if already current.
    """
    data: dict = {}
    if config_path.exists():
        try:
            data = read_json_file(config_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    data.setdefault("version", 1)
    for entry in data.get("hooks", {}).get(event, []):
        if entry.get("command") == command:
            return False
        if script_name in (entry.get("command") or ""):
            entry["command"] = command
            write_json_file(config_path, data)
            return True

    data.setdefault("hooks", {}).setdefault(event, []).append({"command": command})

    write_json_file(config_path, data)

    return True


def _merge_claude_retrieval_hook(target_root: Path) -> bool:
    return _merge_grouped_hook(
        target_root / ".claude" / "settings.json",
        "UserPromptSubmit",
        _CLAUDE_RETRIEVAL_COMMAND,
        "memory-retrieval-check.py",
    )


def _merge_codex_retrieval_hook(target_root: Path) -> bool:
    return _merge_grouped_hook(
        target_root / ".codex" / "hooks.json",
        "UserPromptSubmit",
        _CODEX_RETRIEVAL_COMMAND,
        "memory-retrieval-check.py",
    )


def _merge_gemini_retrieval_hook(target_root: Path) -> bool:
    # Gemini's prompt-submit event is `BeforeAgent` (fires after the user submits,
    # before planning). It has no `UserPromptSubmit` event; the old wiring was dead.
    return _merge_grouped_hook(
        target_root / ".gemini" / "settings.json",
        "BeforeAgent",
        _GEMINI_RETRIEVAL_COMMAND,
        "memory-retrieval-check.py",
    )


def _merge_cursor_retrieval_hook(target_root: Path) -> bool:
    return _merge_cursor_event_hook(
        target_root / ".cursor" / "hooks.json",
        "sessionStart",
        _CURSOR_RETRIEVAL_COMMAND,
        "memory-retrieval-check.py",
    )


def _merge_claude_startup_hook(target_root: Path) -> bool:
    return _merge_grouped_hook(
        target_root / ".claude" / "settings.json",
        "SessionStart",
        _CLAUDE_STARTUP_COMMAND,
        "session-start-context.py",
    )


def _merge_codex_startup_hook(target_root: Path) -> bool:
    return _merge_grouped_hook(
        target_root / ".codex" / "hooks.json",
        "SessionStart",
        _CODEX_STARTUP_COMMAND,
        "session-start-context.py",
    )


def _merge_gemini_startup_hook(target_root: Path) -> bool:
    return _merge_grouped_hook(
        target_root / ".gemini" / "settings.json",
        "SessionStart",
        _GEMINI_STARTUP_COMMAND,
        "session-start-context.py",
    )


def _merge_cursor_startup_hook(target_root: Path) -> bool:
    return _merge_cursor_event_hook(
        target_root / ".cursor" / "hooks.json",
        "sessionStart",
        _CURSOR_STARTUP_COMMAND,
        "session-start-context.py",
    )


def _merge_claude_mcp(target_root: Path) -> bool:
    """Upsert the memory-seed-mcp stdio server entry in the project-root .mcp.json.

    Claude Code discovers project-scope MCP servers from .mcp.json, not from
    .claude/settings.json (that key is silently ignored by Claude Code).
    _strip_claude_settings_mcp removes the legacy settings.json entry.
    """
    mcp_path = target_root / ".mcp.json"
    expected = {"command": _MCP_SERVER_COMMAND, "args": _MCP_SERVER_ARGS}

    data: dict = {}
    if mcp_path.exists():
        try:
            data = read_json_file(mcp_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    existing = data.get("mcpServers", {}).get(_MCP_SERVER_KEY, {})
    if existing == expected:
        return False
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if existing and not is_ours:
        return False  # a different server is using this key; don't overwrite

    data.setdefault("mcpServers", {})[_MCP_SERVER_KEY] = expected

    write_json_file(mcp_path, data)

    return True


def _strip_claude_settings_mcp(target_root: Path) -> bool:
    """Remove the legacy memory-seed MCP entry from .claude/settings.json.

    Versions 2.2.0-2.3.0 wrote the server into .claude/settings.json > mcpServers,
    which Claude Code never reads. Now that the server lives in .mcp.json, drop the
    dead entry so it does not mislead. Only our own entry is removed; a foreign
    server under the same key is left untouched.
    """
    settings_path = target_root / ".claude" / "settings.json"
    if not settings_path.exists():
        return False
    try:
        data = read_json_file(settings_path)
    except (json.JSONDecodeError, OSError):
        return False

    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or _MCP_SERVER_KEY not in servers:
        return False

    existing = servers.get(_MCP_SERVER_KEY, {})
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if not is_ours:
        return False  # foreign server under the same key; leave it alone

    del servers[_MCP_SERVER_KEY]
    if not servers:
        del data["mcpServers"]

    write_json_file(settings_path, data)

    return True


def _strip_gemini_dead_hooks(target_root: Path) -> bool:
    """Remove our stale Stop / UserPromptSubmit hook entries from .gemini/settings.json.

    Gemini exposes no `Stop` or `UserPromptSubmit` event, so entries earlier versions
    wrote there never fired. The merge functions now write the correct events
    (`AfterAgent` / `BeforeAgent` / `SessionStart`); this strips the dead ones so
    `update` migrates existing projects. Only our own entries (identified by script
    filename) are removed; foreign hooks under those events are left untouched.
    """
    settings_path = target_root / ".gemini" / "settings.json"
    if not settings_path.exists():
        return False
    try:
        data = read_json_file(settings_path)
    except (json.JSONDecodeError, OSError):
        return False

    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False

    our_scripts = ("session-log-check.py", "memory-retrieval-check.py")

    def _group_is_ours(group: dict) -> bool:
        inner = group.get("hooks", []) if isinstance(group, dict) else []
        return any(
            any(s in (h.get("command") or "") for s in our_scripts) for h in inner
        )

    changed = False
    for event in ("Stop", "UserPromptSubmit"):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept = [g for g in groups if not _group_is_ours(g)]
        if len(kept) == len(groups):
            continue  # nothing of ours under this event
        changed = True
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]

    if not changed:
        return False

    write_json_file(settings_path, data)
    return True


def _merge_cursor_mcp(target_root: Path) -> bool:
    """Upsert the memory-seed-mcp stdio server entry in .cursor/mcp.json."""
    mcp_path = target_root / ".cursor" / "mcp.json"
    expected = {"command": _MCP_SERVER_COMMAND, "args": _MCP_SERVER_ARGS}

    data: dict = {}
    if mcp_path.exists():
        try:
            data = read_json_file(mcp_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    existing = data.get("mcpServers", {}).get(_MCP_SERVER_KEY, {})
    if existing == expected:
        return False
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if existing and not is_ours:
        return False  # a different server is using this key; don't overwrite

    data.setdefault("mcpServers", {})[_MCP_SERVER_KEY] = expected

    write_json_file(mcp_path, data)

    return True


def _merge_gemini_mcp(target_root: Path) -> bool:
    """Upsert the memory-seed-mcp stdio server entry in .gemini/settings.json."""
    settings_path = target_root / ".gemini" / "settings.json"
    expected = {"command": _MCP_SERVER_COMMAND, "args": _MCP_SERVER_ARGS}

    data: dict = {}
    if settings_path.exists():
        try:
            data = read_json_file(settings_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    existing = data.get("mcpServers", {}).get(_MCP_SERVER_KEY, {})
    if existing == expected:
        return False
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if existing and not is_ours:
        return False  # a different server is using this key; don't overwrite

    data.setdefault("mcpServers", {})[_MCP_SERVER_KEY] = expected

    write_json_file(settings_path, data)

    return True


def _merge_copilot_mcp(target_root: Path) -> bool:
    """Upsert the memory-seed-mcp stdio server entry in repo-local .github/mcp.json.

    GitHub Copilot CLI auto-loads MCP servers from a workspace .github/mcp.json.
    Its schema differs from the other clients (type + tools fields), so it has its
    own expected dict. Only our own entry is touched; a foreign server under the
    same key is left alone.
    """
    mcp_path = target_root / ".github" / "mcp.json"

    data: dict = {}
    if mcp_path.exists():
        try:
            data = read_json_file(mcp_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    existing = data.get("mcpServers", {}).get(_MCP_SERVER_KEY, {})
    if existing == _COPILOT_MCP_EXPECTED:
        return False
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if existing and not is_ours:
        return False  # a different server is using this key; don't overwrite

    data.setdefault("mcpServers", {})[_MCP_SERVER_KEY] = dict(_COPILOT_MCP_EXPECTED)

    write_json_file(mcp_path, data)

    return True


def _merge_vscode_mcp(target_root: Path) -> bool:
    """Upsert the memory-seed-mcp stdio server entry in .vscode/mcp.json.

    VS Code (Copilot agent mode) uses the `servers` key, unlike the `mcpServers`
    key in .mcp.json / .cursor/mcp.json / .github/mcp.json. Only our own entry is
    touched; a foreign server under the same key is left alone.
    """
    mcp_path = target_root / ".vscode" / "mcp.json"

    data: dict = {}
    if mcp_path.exists():
        try:
            data = read_json_file(mcp_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    existing = data.get("servers", {}).get(_MCP_SERVER_KEY, {})
    if existing == _VSCODE_MCP_EXPECTED:
        return False
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if existing and not is_ours:
        return False  # a different server is using this key; don't overwrite

    data.setdefault("servers", {})[_MCP_SERVER_KEY] = dict(_VSCODE_MCP_EXPECTED)

    write_json_file(mcp_path, data)

    return True


def _merge_copilot_startup_hook(target_root: Path) -> bool:
    """Upsert Copilot CLI/cloud command hooks without clobbering foreign entries.

    Older releases installed a sessionStart prompt. Prompt hooks miss resume,
    non-interactive, and cloud runs, so that owned entry is removed during upgrade
    and replaced by command hooks for startup, end-of-turn logging, and file-touch
    decision surfacing. Script filenames are stable upsert identities.
    """
    config_path = target_root / ".github" / "hooks" / "memory-seed.json"

    data: dict = {}
    if config_path.exists():
        try:
            data = read_json_file(config_path)
        except (json.JSONDecodeError, OSError):
            data = {}

    data.setdefault("version", 1)
    hooks = data.setdefault("hooks", {})
    changed = False

    startup_entries = hooks.setdefault("sessionStart", [])
    kept_startup = [
        entry
        for entry in startup_entries
        if not (
            isinstance(entry, dict)
            and entry.get("type") == "prompt"
            and (entry.get("prompt") or "").startswith(_COPILOT_STARTUP_MARKER)
        )
    ]
    if len(kept_startup) != len(startup_entries):
        hooks["sessionStart"] = kept_startup
        changed = True

    expected = (
        ("sessionStart", _COPILOT_STARTUP_COMMAND, "session-start-context.py"),
        ("agentStop", _COPILOT_STOP_COMMAND, "session-log-check.py"),
        ("postToolUse", _COPILOT_FILE_TOUCH_COMMAND, "file-touch-decisions.py"),
    )
    for event, command, script_name in expected:
        entries = hooks.setdefault(event, [])
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            existing_command = entry.get("command") or ""
            if existing_command == command and entry.get("type") == "command":
                break
            if script_name in existing_command:
                entry.clear()
                entry.update({"type": "command", "command": command})
                changed = True
                break
        else:
            entries.append({"type": "command", "command": command})
            changed = True

    if changed:
        write_json_file(config_path, data)
    return changed


# Header line for our entry in .codex/config.toml. Codex accepts both the bare
# and quoted single-segment table-key forms; we write the bare form.
_CODEX_MCP_HEADER_RE = re.compile(
    r'^\[mcp_servers\.(?:memory-seed|"memory-seed")\]\s*$'
)


def _codex_expected() -> dict:
    """The MCP table we want present under [mcp_servers.memory-seed]."""
    return {"command": _MCP_SERVER_COMMAND, "args": _MCP_SERVER_ARGS}


def _codex_standard_header_index(lines: list[str]) -> int | None:
    """Index of the standard ``[mcp_servers.memory-seed]`` header line, or None.

    The in-place stale-update path can only rewrite an entry written with this
    header form. Shared by _merge_codex_mcp (to decide whether it can migrate)
    and _codex_mcp_status (to decide stale-fixable vs stale-manual), so the two
    always agree on what counts as auto-fixable.
    """
    return next(
        (i for i, ln in enumerate(lines) if _CODEX_MCP_HEADER_RE.match(ln)),
        None,
    )


def _render_codex_mcp_block() -> str:
    """Render our fixed [mcp_servers.memory-seed] TOML table.

    args is a TOML array of strings, which is JSON-compatible, so json.dumps
    produces valid TOML for it.
    """
    return (
        f"[mcp_servers.{_MCP_SERVER_KEY}]\n"
        f'command = "{_MCP_SERVER_COMMAND}"\n'
        f"args = {json.dumps(_MCP_SERVER_ARGS)}\n"
    )


def _merge_codex_mcp(target_root: Path) -> bool:
    """Upsert the memory-seed-mcp stdio server in the project .codex/config.toml.

    Codex reads project-scoped MCP servers from .codex/config.toml under
    [mcp_servers.<name>] (trusted projects only). This is a zero-dependency text
    upsert: tomllib (stdlib, Python >=3.11) is used only to *inspect* current
    state; writes are line-based so existing content and comments are preserved.

    Returns True if the file was written, False if already current.

    Known limitation (in-place stale-entry update only): rewriting a present-but-
    outdated entry while preserving comments relies on finding the standard
    ``[mcp_servers.memory-seed]`` header line. Detection itself is robust (tomllib
    parses semantically), but if a user *hand-wrote* the entry in a form that has
    no such header line — dotted keys (``mcp_servers.memory-seed.command = ...``),
    an inline subtable under ``[mcp_servers]``, a fully inline
    ``mcp_servers = { ... }``, or a header with a trailing comment / leading
    indentation — and the entry is stale, this no-ops (returns False) rather than
    risk a duplicate-key / invalid-TOML write. The no-op is intentionally not
    silent: ``doctor`` classifies this case via _codex_mcp_status as a
    ``stale-manual`` warning telling the user to fix it by hand. Memory Seed only
    ever writes the standard header form, so this path is only reachable through
    manual edits.
    """
    config_path = target_root / ".codex" / "config.toml"
    block = _render_codex_mcp_block()

    text = ""
    parsed: dict = {}
    if config_path.exists():
        try:
            text = config_path.read_text(encoding="utf-8")
            parsed = tomllib.loads(text)
        except (tomllib.TOMLDecodeError, OSError):
            text = ""
            parsed = {}

    existing = parsed.get("mcp_servers", {}).get(_MCP_SERVER_KEY, {})
    if existing == _codex_expected():
        return False
    if existing:
        is_ours = (
            existing.get("command") in _OWN_MCP_COMMANDS
            or "memory-seed-mcp" in existing.get("args", [])
        )
        if not is_ours:
            return False  # a different server holds this key; don't overwrite

    if not existing:
        # Append our block, preserving everything above it.
        new_text = text
        if new_text and not new_text.endswith("\n"):
            new_text += "\n"
        if new_text:
            new_text += "\n"
        new_text += block
    else:
        # Stale entry: replace just our table's lines (header to next table/EOF).
        lines = text.splitlines(keepends=True)
        start = _codex_standard_header_index(lines)
        if start is None:
            # No standard header to anchor the rewrite. Don't risk a duplicate
            # key; leave it for the user. doctor() flags this as stale-manual.
            return False
        end = start + 1
        while end < len(lines) and not lines[end].lstrip().startswith("["):
            end += 1
        replacement = block if block.endswith("\n") else block + "\n"
        new_text = "".join(lines[:start]) + replacement + "".join(lines[end:])

    write_text_file(config_path, new_text)
    return True


# ---- Agent registry & selection ------------------------------------------

KNOWN_AGENTS = ("claude", "codex", "cursor", "gemini", "copilot")

# Per-agent hook/MCP merge operations: (merge_fn, destination-for-reporting).
# init/update run only the operations for selected agents. Order within an agent
# is independent — each merge is idempotent and targets distinct keys/files.
_AGENT_MERGES: dict[str, tuple[tuple, ...]] = {
    "claude": (
        (_merge_claude_hook, ".claude/settings.json"),
        (_merge_claude_retrieval_hook, ".claude/settings.json"),
        (_merge_claude_startup_hook, ".claude/settings.json"),
        (_merge_claude_file_touch_hook, ".claude/settings.json"),
        (_merge_claude_mcp, ".mcp.json"),
        (_strip_claude_settings_mcp, ".claude/settings.json"),
    ),
    "codex": (
        (_merge_codex_hook, ".codex/hooks.json"),
        (_merge_codex_retrieval_hook, ".codex/hooks.json"),
        (_merge_codex_startup_hook, ".codex/hooks.json"),
        (_merge_codex_mcp, ".codex/config.toml"),
    ),
    "cursor": (
        (_merge_cursor_hook, ".cursor/hooks.json"),
        (_merge_cursor_retrieval_hook, ".cursor/hooks.json"),
        (_merge_cursor_startup_hook, ".cursor/hooks.json"),
        (_merge_cursor_mcp, ".cursor/mcp.json"),
    ),
    "gemini": (
        (_merge_gemini_hook, ".gemini/settings.json"),
        (_merge_gemini_retrieval_hook, ".gemini/settings.json"),
        (_merge_gemini_startup_hook, ".gemini/settings.json"),
        (_merge_gemini_mcp, ".gemini/settings.json"),
        (_strip_gemini_dead_hooks, ".gemini/settings.json"),
    ),
    "copilot": (
        (_merge_copilot_mcp, ".github/mcp.json"),
        (_merge_copilot_startup_hook, ".github/hooks/memory-seed.json"),
        (_merge_vscode_mcp, ".vscode/mcp.json"),
    ),
}


def _agent_merges(selected: set[str]) -> list[tuple]:
    """Flatten merge ops for the selected agents, in deterministic KNOWN_AGENTS order."""
    ops: list[tuple] = []
    for agent in KNOWN_AGENTS:
        if agent in selected:
            ops.extend(_AGENT_MERGES[agent])
    return ops


# ---- Uninstall (for `agents remove`) -------------------------------------
# Strip-in-place is the default: remove only OUR entries (our hook scripts / MCP
# key) from a config file and leave any foreign content. Delete a config file only
# when nothing of value remains. Never delete a shared directory (.github, .vscode).

_OUR_HOOK_SCRIPTS = (
    "session-log-check.py",
    "memory-retrieval-check.py",
    "session-start-context.py",
    "file-touch-decisions.py",
)


def _command_is_ours(command: str | None) -> bool:
    c = command or ""
    return any(s in c for s in _OUR_HOOK_SCRIPTS)


def _load_json(path: Path) -> dict | None:
    try:
        data = read_json_file(path)
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _write_json_or_delete(path: Path, data: dict) -> None:
    """Write JSON, or delete the file if `data` is empty (it was wholly ours)."""
    if not data:
        try:
            path.unlink()
        except OSError:
            pass
        return
    write_json_file(path, data)


def _strip_grouped_hooks(config_path: Path) -> bool:
    """Remove our hook groups from a grouped-format config (Claude/Codex/Gemini)."""
    if not config_path.exists():
        return False
    data = _load_json(config_path)
    if data is None:
        return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks.keys()):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept = []
        for g in groups:
            inner = g.get("hooks", []) if isinstance(g, dict) else []
            if any(_command_is_ours(h.get("command")) for h in inner):
                changed = True
            else:
                kept.append(g)
        if len(kept) != len(groups):
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
    if not changed:
        return False
    if not hooks:
        del data["hooks"]
    _write_json_or_delete(config_path, data)
    return True


def _strip_cursor_hooks(config_path: Path) -> bool:
    """Remove our hook entries from Cursor's flat-list config."""
    if not config_path.exists():
        return False
    data = _load_json(config_path)
    if data is None:
        return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks.keys()):
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        kept = [
            e for e in entries
            if not (isinstance(e, dict) and _command_is_ours(e.get("command")))
        ]
        if len(kept) != len(entries):
            changed = True
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
    if not changed:
        return False
    if not hooks:
        data.pop("hooks", None)
    if set(data.keys()) <= {"version"}:
        data = {}
    _write_json_or_delete(config_path, data)
    return True


def _strip_mcp_entry(path: Path, container_key: str) -> bool:
    """Remove our memory-seed server from an MCP config's container (mcpServers/servers)."""
    if not path.exists():
        return False
    data = _load_json(path)
    if data is None:
        return False
    container = data.get(container_key)
    if not isinstance(container, dict) or _MCP_SERVER_KEY not in container:
        return False
    existing = container.get(_MCP_SERVER_KEY, {})
    is_ours = existing.get("command") in _OWN_MCP_COMMANDS or "memory-seed-mcp" in existing.get("args", [])
    if not is_ours:
        return False
    del container[_MCP_SERVER_KEY]
    if not container:
        del data[container_key]
    if set(data.keys()) <= {"version"}:
        data = {}
    _write_json_or_delete(path, data)
    return True


def _strip_copilot_startup(target_root: Path) -> bool:
    """Remove our Copilot prompt/command hooks from .github/hooks/memory-seed.json."""
    path = target_root / ".github" / "hooks" / "memory-seed.json"
    if not path.exists():
        return False
    data = _load_json(path)
    if data is None:
        return False
    hooks = data.get("hooks", {})
    changed = False
    for event in ("sessionStart", "agentStop", "postToolUse"):
        entries = hooks.get(event)
        if not isinstance(entries, list):
            continue
        kept = []
        for entry in entries:
            ours = isinstance(entry, dict) and (
                (
                    entry.get("type") == "prompt"
                    and (entry.get("prompt") or "").startswith(_COPILOT_STARTUP_MARKER)
                )
                or _command_is_ours(entry.get("command"))
            )
            if ours:
                changed = True
            else:
                kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if not changed:
        return False
    if not hooks:
        data.pop("hooks", None)
    if set(data.keys()) <= {"version"}:
        data = {}
    _write_json_or_delete(path, data)
    return True


def _strip_codex_mcp(target_root: Path) -> bool:
    """Remove our [mcp_servers.memory-seed] block from .codex/config.toml."""
    path = target_root / ".codex" / "config.toml"
    if not path.exists():
        return False
    try:
        lines = read_text_file(path).splitlines(keepends=True)
    except OSError:
        return False
    idx = _codex_standard_header_index([ln.rstrip("\n") for ln in lines])
    if idx is None:
        return False
    end = idx + 1
    while end < len(lines) and not lines[end].lstrip().startswith("["):
        end += 1
    del lines[idx:end]
    new_text = "".join(lines)
    if new_text.strip():
        write_text_file(path, new_text)
    else:
        try:
            path.unlink()
        except OSError:
            pass
    return True


def _uninstall_claude(root: Path) -> bool:
    a = _strip_grouped_hooks(root / ".claude" / "settings.json")
    b = _strip_mcp_entry(root / ".mcp.json", "mcpServers")
    return a or b


def _uninstall_codex(root: Path) -> bool:
    a = _strip_grouped_hooks(root / ".codex" / "hooks.json")
    b = _strip_codex_mcp(root)
    return a or b


def _uninstall_cursor(root: Path) -> bool:
    a = _strip_cursor_hooks(root / ".cursor" / "hooks.json")
    b = _strip_mcp_entry(root / ".cursor" / "mcp.json", "mcpServers")
    return a or b


def _uninstall_gemini(root: Path) -> bool:
    a = _strip_grouped_hooks(root / ".gemini" / "settings.json")
    b = _strip_mcp_entry(root / ".gemini" / "settings.json", "mcpServers")
    return a or b


def _uninstall_copilot(root: Path) -> bool:
    a = _strip_copilot_startup(root)
    b = _strip_mcp_entry(root / ".github" / "mcp.json", "mcpServers")
    c = _strip_mcp_entry(root / ".vscode" / "mcp.json", "servers")
    return a or b or c


_AGENT_UNINSTALLS = {
    "claude": _uninstall_claude,
    "codex": _uninstall_codex,
    "cursor": _uninstall_cursor,
    "gemini": _uninstall_gemini,
    "copilot": _uninstall_copilot,
}


def _routing_seedfiles(agent: str) -> list[SeedFile]:
    return [sf for sf in SEED_FILES if sf.agent == agent]


def _project_config_path(target_root: Path) -> Path:
    return target_root / MEMORY_DIR_NAME / "project.yaml"


def read_project_agents(target_root: Path) -> set[str] | None:
    """Return the configured agent set from .memory-seed/project.yaml, or None.

    None means "no usable config" (absent / empty / malformed / no `agents:`
    block); callers treat None as ALL agents, so legacy projects and the
    zero-config default are unchanged. Fail-open: never raises, never returns an
    empty set from a parse failure. Unknown keys (e.g. a future `users:` block)
    are ignored.
    """
    path = _project_config_path(target_root)
    if not path.exists():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None

    agents: set[str] = set()
    saw_agents_key = False
    in_block = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if re.match(r"^agents\s*:", line):
            saw_agents_key = True
            inline = line.split(":", 1)[1].strip()
            if inline.startswith("[") and inline.endswith("]"):
                for tok in inline[1:-1].split(","):
                    tok = tok.strip().strip("'\"")
                    if tok in KNOWN_AGENTS:
                        agents.add(tok)
                in_block = False
            else:
                in_block = True
            continue
        if in_block:
            if re.match(r"^\s*[A-Za-z_][A-Za-z0-9_-]*\s*:", line):
                in_block = False
                continue
            m = re.match(r"^\s*-\s*(.+)$", line)
            if m:
                tok = m.group(1).strip().strip("'\"")
                if tok in KNOWN_AGENTS:
                    agents.add(tok)
                continue
            if line and not line[0].isspace():
                in_block = False  # a new top-level key ends the block
    # Present-but-empty `agents:` is a real "zero agents" state, distinct from an
    # absent key (None = unconfigured = all agents).
    return agents if saw_agents_key else None


def selected_agents(target_root: Path) -> set[str]:
    """Active agent set: the configured subset, or ALL known agents if unconfigured."""
    configured = read_project_agents(target_root)
    return configured if configured is not None else set(KNOWN_AGENTS)


def read_project_participants(target_root: Path) -> list[ProjectParticipant]:
    """Return participant registry entries from .memory-seed/project.yaml.

    Fail-open like the agent-selection parser: absent, unreadable, malformed, or
    invalid participant entries return an empty list instead of breaking init,
    update, doctor, or migration dry-runs.
    """
    path = _project_config_path(target_root)
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    participants: list[ProjectParticipant] = []
    in_participants = False
    current: dict[str, str] | None = None

    def flush() -> None:
        nonlocal current
        if not current:
            current = None
            return
        slug = current.get("slug", "").strip()
        initials = current.get("initials", "").strip()
        display_name = current.get("display_name", "").strip() or None
        if SESSION_USER_SLUG_RE.match(slug) and initials:
            participants.append(ProjectParticipant(slug=slug, initials=initials, display_name=display_name))
        current = None

    for raw in lines:
        line = raw.rstrip()
        if re.match(r"^participants\s*:", line):
            in_participants = True
            current = None
            continue
        if not in_participants:
            continue
        if line and not line[0].isspace():
            flush()
            break
        item_match = re.match(r"^\s*-\s*slug\s*:\s*(.+)$", line)
        if item_match:
            flush()
            current = {"slug": item_match.group(1).strip().strip("'\"")}
            continue
        field_match = re.match(r"^\s+([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+)$", line)
        if field_match and current is not None:
            current[field_match.group(1)] = field_match.group(2).strip().strip("'\"")
    else:
        flush()

    return participants


INTEGRATION_MODES = ("local-merge", "pr")
DEFAULT_INTEGRATION_MODE = "local-merge"

MERGE_TRIGGERS = ("manual", "automatic")
DEFAULT_MERGE_TRIGGER = "automatic"


def read_integration_mode(target_root: Path) -> str:
    """Return the project's declared integration mode from .memory-seed/project.yaml.

    ``integration_mode:`` is a single top-level scalar governing how branch work
    lands (configurable-integration-mode-plan.md):

    - ``local-merge`` (default): branch work merges into local ``main`` via
      ``memory-seed session merge-branch``; nothing is pushed.
    - ``pr``: branch work integrates through the hosting provider - the branch is
      prepared, pushed, and a PR is opened; the host performs the merge.

    Fail-open to ``local-merge``: an absent file/key, an unreadable file, or an
    unrecognised value all yield the default, so legacy and unconfigured projects
    behave exactly as before. A declared ``pr`` mode is the durable authorization
    for the normal push->PR flow; force-push and other destructive git operations
    stay gated regardless of mode.
    """
    path = _project_config_path(target_root)
    if not path.exists():
        return DEFAULT_INTEGRATION_MODE
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return DEFAULT_INTEGRATION_MODE
    for raw in lines:
        match = re.match(r"^integration_mode\s*:\s*(.+)$", raw.rstrip())
        if match:
            value = match.group(1).strip().strip("'\"")
            return value if value in INTEGRATION_MODES else DEFAULT_INTEGRATION_MODE
    return DEFAULT_INTEGRATION_MODE


def read_merge_trigger(target_root: Path) -> str:
    """Return the project's declared merge trigger from .memory-seed/project.yaml.

    ``merge_trigger:`` is a single top-level scalar governing whether the agent
    auto-advances a task branch to its integration handoff at a stable stopping
    point, or holds for the user (operating-mode-variables-proposal.md):

    - ``automatic`` (default): the agent may take the handoff step itself — a
      merge into local ``main`` under ``local-merge``, or opening the PR under
      ``pr``. Bounded to local, reversible advancement: it never pushes under
      ``local-merge`` and never merges a PR under ``pr``.
    - ``manual``: the agent holds. The CLI handoff commands refuse to advance
      without explicit user authorization (``--user-approved``), and the
      unattended MCP integration path declines outright.

    Fail-open to ``automatic``: an absent file/key, an unreadable file, or an
    unrecognised value all yield the default, so legacy and unconfigured projects
    behave exactly as before this switch existed.
    """
    path = _project_config_path(target_root)
    if not path.exists():
        return DEFAULT_MERGE_TRIGGER
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return DEFAULT_MERGE_TRIGGER
    for raw in lines:
        match = re.match(r"^merge_trigger\s*:\s*(.+)$", raw.rstrip())
        if match:
            value = match.group(1).strip().strip("'\"")
            return value if value in MERGE_TRIGGERS else DEFAULT_MERGE_TRIGGER
    return DEFAULT_MERGE_TRIGGER


def read_declared_integration_mode(target_root: Path) -> str | None:
    path = _project_config_path(target_root)
    if not path.exists():
        return None
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"cannot read existing {path}; integration mode was not changed") from exc
    for raw in lines:
        match = re.match(r"^integration_mode\s*:\s*(.+)$", raw.rstrip())
        if not match:
            continue
        value = match.group(1).strip().strip("'\"")
        return value if value in INTEGRATION_MODES else None
    return None


def _replace_top_level_scalar(text: str, key: str, value: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    replaced = False
    for line in lines:
        if re.match(rf"^{re.escape(key)}\s*:", line):
            out.append(f"{key}: {value}")
            replaced = True
            continue
        out.append(line)
    if not replaced:
        if out and out[-1].strip():
            out.append("")
        out.append(f"{key}: {value}")
    return "\n".join(out).rstrip() + "\n"


def write_integration_mode(target_root: Path, mode: str) -> None:
    if mode not in INTEGRATION_MODES:
        raise ValueError(f"Unknown integration mode: {mode}. Valid modes: {', '.join(INTEGRATION_MODES)}.")
    path = _project_config_path(target_root)
    text = ""
    if path.exists():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"cannot read existing {path}; integration mode was not changed") from exc
    if not text.strip():
        text = f"schema_version: 1\nproject_id: {target_root.name}\n"
    text = _replace_top_level_scalar(text, "integration_mode", mode)
    write_text_file(path, text)


def suggest_integration_mode(target_root: Path) -> tuple[str, str]:
    """Heuristic init-time suggestion for the first integration_mode value.

    Fail open to ``local-merge`` whenever GitHub/provider signals are absent,
    unreadable, unauthenticated, or not obviously team-oriented. This suggestion
    never mutates an existing project by itself; callers must still confirm.
    """
    if not (target_root / ".git").exists():
        return DEFAULT_INTEGRATION_MODE, "no git repository detected"
    code, remote_url = _git_text(target_root, ("remote", "get-url", "origin"))
    if code != 0 or not remote_url:
        return DEFAULT_INTEGRATION_MODE, "no origin remote detected"
    code, _out, _err = _gh_text(target_root, ("--version",))
    if code != 0:
        return DEFAULT_INTEGRATION_MODE, "gh is unavailable"
    code, _out, _err = _gh_text(target_root, ("auth", "status"))
    if code != 0:
        return DEFAULT_INTEGRATION_MODE, "gh is unauthenticated"
    code, repo_payload = _gh_json(
        target_root,
        ("repo", "view", "--json", "nameWithOwner,defaultBranchRef,branchProtectionRules"),
    )
    repo_name = None
    if isinstance(repo_payload, dict):
        repo_name = repo_payload.get("nameWithOwner")
        if repo_payload.get("branchProtectionRules"):
            default_branch = (
                repo_payload.get("defaultBranchRef", {}).get("name")
                if isinstance(repo_payload.get("defaultBranchRef"), dict) else None
            )
            branch_note = f" on {default_branch}" if default_branch else ""
            return "pr", f"GitHub reports branch protection{branch_note}"
    code, pr_payload = _gh_json(target_root, ("pr", "list", "--limit", "1", "--json", "number"))
    if isinstance(pr_payload, list) and pr_payload:
            return "pr", "existing pull requests were found"
    if isinstance(repo_name, str) and repo_name:
        code, collaborator_payload = _gh_json(
            target_root,
            ("api", f"repos/{repo_name}/collaborators?per_page=2"),
        )
        if isinstance(collaborator_payload, list) and len(collaborator_payload) > 1:
            return "pr", "GitHub reports more than one collaborator"
    return DEFAULT_INTEGRATION_MODE, "no team PR signals were detected"


def write_project_agents(target_root: Path, agents: set[str]) -> None:
    """Persist the agent selection to .memory-seed/project.yaml.

    Replaces only the `agents:` block, preserving any other content (so a future
    `users:` block survives). Creates a minimal file if none exists.
    """
    path = _project_config_path(target_root)
    ordered = [a for a in KNOWN_AGENTS if a in agents]
    new_block = "\n".join(["agents:"] + [f"  - {a}" for a in ordered])

    text = ""
    if path.exists():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""

    if re.search(r"^agents\s*:", text, flags=re.MULTILINE):
        lines = text.splitlines()
        out: list[str] = []
        i = 0
        while i < len(lines):
            if re.match(r"^agents\s*:", lines[i]):
                out.append(new_block)
                i += 1
                while i < len(lines) and re.match(r"^\s*-\s+", lines[i]):
                    i += 1
                continue
            out.append(lines[i])
            i += 1
        text = "\n".join(out)
    elif text.strip():
        text = (text if text.endswith("\n") else text + "\n") + new_block
    else:
        text = f"schema_version: 1\nproject_id: {target_root.name}\n" + new_block

    if not text.endswith("\n"):
        text += "\n"
    write_text_file(path, text)


def _parse_agent_list(value: str) -> set[str]:
    """Parse a comma/space-separated agent list; raise ValueError on unknown slugs."""
    tokens = [t.strip().lower() for t in re.split(r"[,\s]+", value) if t.strip()]
    if not tokens or tokens == ["all"]:
        return set(KNOWN_AGENTS)
    if "none" in tokens:
        if tokens == ["none"]:
            return set()
        raise ValueError("Agent selection 'none' cannot be combined with agent names.")
    unknown = [t for t in tokens if t not in KNOWN_AGENTS]
    if unknown:
        raise ValueError(
            f"Unknown agent(s): {', '.join(unknown)}. "
            f"Valid agents: {', '.join(KNOWN_AGENTS)}."
        )
    return set(tokens)


def resolve_agents(cli_value: str | None, *, isatty: bool, prompt_response: str | None = None) -> set[str]:
    """Resolve the agent set for `init`.

    Precedence: explicit `--agents` value > interactive prompt response (TTY only)
    > all agents (preserves the zero-arg / non-TTY default). `none` is an explicit
    opt-out to the zero-agent state. Pure/testable: the CLI reads the prompt and
    passes the raw string as `prompt_response`.
    """
    if cli_value:
        return _parse_agent_list(cli_value)
    if isatty and prompt_response is not None and prompt_response.strip():
        return _parse_agent_list(prompt_response)
    return set(KNOWN_AGENTS)


def _skill_seed_file_map() -> dict[str, SeedFile]:
    prefix = f"{MEMORY_DIR_NAME}/skills/"
    return {
        Path(seed_file.destination).name: seed_file
        for seed_file in SEED_FILES
        if seed_file.destination.startswith(prefix) and Path(seed_file.destination).name != "index.md"
    }


def _normalise_skill_name(value: str) -> str:
    token = value.strip().replace("\\", "/")
    if not token:
        raise ValueError("Skill name cannot be empty.")
    token = token.rsplit("/", 1)[-1]
    if not token.endswith(".md"):
        token += ".md"
    valid = set(CORE_SKILL_NAMES) | set(OPTIONAL_SKILL_NAMES)
    if token not in valid:
        raise ValueError(
            f"Unknown skill: {value}. Valid skills: {', '.join(sorted(valid))}."
        )
    return token


def _normalise_profile_names(values: set[str] | Sequence[str] | None) -> set[str]:
    if not values:
        return set()
    profiles = {value.strip().lower() for value in values if value.strip()}
    removed = sorted(profiles & set(REMOVED_SKILL_PROFILES))
    if removed:
        raise ValueError(" ".join(REMOVED_SKILL_PROFILES[name] for name in removed))
    unknown = sorted(profiles - set(SKILL_PROFILES))
    if unknown:
        raise ValueError(
            f"Unknown skill profile(s): {', '.join(unknown)}. "
            f"Valid profiles: {', '.join(sorted(SKILL_PROFILES))}."
        )
    return profiles


def _skills_from_profiles(profiles: set[str]) -> set[str]:
    selected: set[str] = set()
    for profile in profiles:
        selected.update(SKILL_PROFILES[profile].skills)
    return selected


def _resolve_requested_optional_skills(
    *,
    skill_profiles: set[str] | Sequence[str] | None = None,
    skills: set[str] | Sequence[str] | None = None,
    exclude_skills: set[str] | Sequence[str] | None = None,
    all_skills: bool = False,
) -> tuple[set[str], set[str], set[str]]:
    profiles = _normalise_profile_names(skill_profiles)
    selected = set(OPTIONAL_SKILL_NAMES) if all_skills else _skills_from_profiles(profiles)
    for skill in skills or ():
        selected.add(_normalise_skill_name(skill))
    for skill in exclude_skills or ():
        selected.discard(_normalise_skill_name(skill))
    selected &= set(OPTIONAL_SKILL_NAMES)
    ignored = set(OPTIONAL_SKILL_NAMES) - selected
    return profiles, selected, ignored


def _read_top_level_list(text: str, key: str, valid: set[str] | None = None) -> tuple[bool, set[str]]:
    values: set[str] = set()
    saw_key = False
    in_block = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if re.match(rf"^\s*{re.escape(key)}\s*:", line):
            saw_key = True
            inline = line.split(":", 1)[1].strip()
            if inline.startswith("[") and inline.endswith("]"):
                for tok in inline[1:-1].split(","):
                    value = tok.strip().strip("'\"")
                    if value and (valid is None or value in valid):
                        values.add(value)
                in_block = False
            else:
                in_block = True
            continue
        if in_block:
            if re.match(r"^\s*[A-Za-z_][A-Za-z0-9_-]*\s*:", line):
                in_block = False
                continue
            m = re.match(r"^\s*-\s*(.+)$", line)
            if m:
                value = m.group(1).strip().strip("'\"")
                if value and (valid is None or value in valid):
                    values.add(value)
                continue
            if line and not line[0].isspace():
                in_block = False
    return saw_key, values


def _extract_yaml_block(text: str, key: str) -> str | None:
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if re.match(rf"^{re.escape(key)}\s*:", line):
            end = idx + 1
            while end < len(lines):
                candidate = lines[end]
                if candidate and not candidate[0].isspace():
                    break
                end += 1
            return "\n".join(lines[idx:end])
    return None


def read_project_skill_selection(target_root: Path) -> SkillSelection:
    path = _project_config_path(target_root)
    text = ""
    if path.exists():
        try:
            text = read_text_file(path)
        except OSError:
            text = ""

    skills_block = _extract_yaml_block(text, "skills") if text else None
    if skills_block is not None:
        _saw_profiles, profiles = _read_top_level_list(skills_block, "profiles", set(SKILL_PROFILES))
        _saw_selected, selected = _read_top_level_list(skills_block, "selected", set(OPTIONAL_SKILL_NAMES))
        _saw_ignored, ignored = _read_top_level_list(skills_block, "ignored", set(OPTIONAL_SKILL_NAMES))
        selected.update(_skills_from_profiles(profiles))
        ignored = (set(OPTIONAL_SKILL_NAMES) - selected) if not ignored else ignored
        ignored -= selected
        return SkillSelection(profiles=profiles, selected=selected, ignored=ignored, explicit=True)

    installed = _installed_optional_skills(target_root)
    return SkillSelection(
        profiles=set(),
        selected=installed,
        ignored=set(OPTIONAL_SKILL_NAMES) - installed,
        explicit=False,
    )


def _legacy_skill_config_notes(target_root: Path) -> list[str]:
    """Explain project.yaml skill entries that ``update`` will drop: removed
    profiles, and core skills still listed as selected or ignored optionals."""
    path = _project_config_path(target_root)
    if not path.exists():
        return []
    try:
        block = _extract_yaml_block(read_text_file(path), "skills")
    except OSError:
        return []
    if block is None:
        return []
    _saw, profiles = _read_top_level_list(block, "profiles")
    _saw, selected = _read_top_level_list(block, "selected")
    _saw, ignored = _read_top_level_list(block, "ignored")
    notes = [
        f"Removed profile '{name}' from skills.profiles. {REMOVED_SKILL_PROFILES[name]}"
        for name in sorted(profiles & set(REMOVED_SKILL_PROFILES))
    ]
    for key, listed in (("selected", selected), ("ignored", ignored)):
        for skill in sorted(listed & set(CORE_SKILL_NAMES)):
            notes.append(
                f"Removed {skill} from skills.{key}: it is now a core skill and is always installed."
            )
    return notes


def _strip_legacy_skill_entries(target_root: Path) -> None:
    """Delete only the list items `_legacy_skill_config_notes` reports, leaving
    every other line of project.yaml, including unknown entries, untouched."""
    path = _project_config_path(target_root)
    text = read_text_file(path)
    drop = {
        "profiles": set(REMOVED_SKILL_PROFILES),
        "selected": set(CORE_SKILL_NAMES),
        "ignored": set(CORE_SKILL_NAMES),
    }
    out: list[str] = []
    in_skills = False
    current: str | None = None
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:", bare):
            in_skills = bare.split(":", 1)[0].strip() == "skills"
            current = None
        elif in_skills:
            key = re.match(r"^(\s+)([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*\[(.*)\]\s*$", bare)
            if key and key.group(2) in drop:
                # Inline list: keep every token except the dropped ones.
                tokens = [tok.strip() for tok in key.group(3).split(",") if tok.strip()]
                kept = [tok for tok in tokens if tok.strip("'\"") not in drop[key.group(2)]]
                line = f"{key.group(1)}{key.group(2)}: [{', '.join(kept)}]" + line[len(bare):]
                current = None
                out.append(line)
                continue
            key = re.match(r"^\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:", bare)
            if key:
                current = key.group(1)
            else:
                item = re.match(r"^\s*-\s*(.+?)\s*$", bare)
                if item and current in drop and item.group(1).strip("'\"") in drop[current]:
                    continue
        out.append(line)
    write_text_file(path, "".join(out))


def _replace_top_level_block(text: str, key: str, block: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    i = 0
    replaced = False
    while i < len(lines):
        if re.match(rf"^{re.escape(key)}\s*:", lines[i]):
            out.extend(block.splitlines())
            replaced = True
            i += 1
            while i < len(lines):
                candidate = lines[i]
                if candidate and not candidate[0].isspace():
                    break
                i += 1
            continue
        out.append(lines[i])
        i += 1
    if not replaced:
        if out and out[-1].strip():
            out.append("")
        out.extend(block.splitlines())
    return "\n".join(out).rstrip() + "\n"


def _ensure_project_docs_config(target_root: Path) -> bool:
    """Add the planning profile's lane defaults without replacing local config."""
    from .docs_config import SEED_DOC_ALLOWLIST, SEED_DOC_LANES

    path = _project_config_path(target_root)
    try:
        text = read_text_file(path) if path.exists() else ""
    except (OSError, UnicodeDecodeError):
        return False
    if re.search(r"^docs\s*:", text, re.MULTILINE):
        return False
    block_lines = ["docs:", "  lanes:"]
    block_lines.extend(f"    - {lane}" for lane in SEED_DOC_LANES)
    block_lines.append("  allowlist:")
    block_lines.extend(f"    - {path}" for path in sorted(SEED_DOC_ALLOWLIST))
    write_text_file(path, _replace_top_level_block(text, "docs", "\n".join(block_lines)))
    return True


def _write_project_skills(
    target_root: Path,
    *,
    profiles: set[str],
    selected: set[str],
    ignored: set[str] | None = None,
) -> None:
    path = _project_config_path(target_root)
    ignored = (set(OPTIONAL_SKILL_NAMES) - selected) if ignored is None else set(ignored)
    ignored -= selected
    block_lines = ["skills:", "  profiles:"]
    block_lines.extend(f"    - {profile}" for profile in sorted(profiles))
    block_lines.append("  selected:")
    block_lines.extend(f"    - {skill}" for skill in sorted(selected))
    block_lines.append("  ignored:")
    block_lines.extend(f"    - {skill}" for skill in sorted(ignored))
    block = "\n".join(block_lines)

    text = ""
    if path.exists():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""
    if not text.strip():
        text = f"schema_version: 1\nproject_id: {target_root.name}\n"
    text = _replace_top_level_block(text, "skills", block)
    write_text_file(path, text)


def _installed_optional_skills(target_root: Path) -> set[str]:
    skills_dir = target_root / MEMORY_DIR_NAME / "skills"
    return {
        skill
        for skill in OPTIONAL_SKILL_NAMES
        if (skills_dir / skill).exists()
    }


def _selected_seed_files(
    target_root: Path,
    selected_agents_set: set[str],
    selected_optional: set[str],
) -> list[SeedFile]:
    wanted_skills = set(CORE_SKILL_NAMES) | set(selected_optional) | {"index.md"}
    selected: list[SeedFile] = []
    for seed_file in SEED_FILES:
        if seed_file.agent is not None and seed_file.agent not in selected_agents_set:
            continue
        if seed_file.destination.startswith(f"{MEMORY_DIR_NAME}/skills/"):
            if Path(seed_file.destination).name not in wanted_skills:
                continue
        selected.append(seed_file)
    return selected


def _registry_blocks_from_seed() -> tuple[list[str], dict[str, list[str]], list[str]]:
    registry_path = SEED_ROOT / MEMORY_DIR_NAME / "skills" / "index.md"
    lines = read_text_file(registry_path).splitlines()
    header: list[str] = []
    footer: list[str] = []
    blocks: dict[str, list[str]] = {}
    i = 0
    while i < len(lines):
        if lines[i].strip() == "skills:":
            header = lines[: i + 1]
            i += 1
            break
        i += 1
    while i < len(lines):
        match = re.match(r"^\s*-\s*skill:\s*(\S+)\s*$", lines[i])
        if not match:
            footer = lines[i:]
            break
        skill = match.group(1)
        block = [lines[i]]
        i += 1
        while i < len(lines) and not re.match(r"^\s*-\s*skill:\s*(\S+)\s*$", lines[i]):
            if lines[i].startswith("```"):
                footer = lines[i:]
                i = len(lines)
                break
            block.append(lines[i])
            i += 1
        blocks[skill] = block
    return header, blocks, footer


def _rewrite_skill_registry(target_root: Path, installed_skills: set[str]) -> None:
    header, blocks, footer = _registry_blocks_from_seed()
    ordered = [
        Path(seed_file.destination).name
        for seed_file in SEED_FILES
        if seed_file.destination.startswith(f"{MEMORY_DIR_NAME}/skills/")
        and Path(seed_file.destination).name in installed_skills
    ]
    lines = list(header)
    for skill in ordered:
        block = blocks.get(skill)
        if block:
            lines.extend(block)
    lines.extend(footer)
    registry = target_root / MEMORY_DIR_NAME / "skills" / "index.md"
    write_text_file(registry, "\n".join(lines).rstrip() + "\n")


def _create_skill_artifacts(target_root: Path, selected_optional: set[str]) -> list[str]:
    created: list[str] = []
    if "proposal_lifecycle.md" not in selected_optional:
        return created
    if _ensure_project_docs_config(target_root):
        created.append(f"{MEMORY_DIR_NAME}/project.yaml")
    for rel in PROPOSAL_LIFECYCLE_ARTIFACTS:
        path = target_root / rel
        if not path.exists():
            write_text_file(path, "")
            created.append(rel)
    return created


def _remove_empty_skill_artifacts(target_root: Path, skill: str) -> list[str]:
    removed: list[str] = []
    if skill != "proposal_lifecycle.md":
        return removed
    for rel in PROPOSAL_LIFECYCLE_ARTIFACTS:
        path = target_root / rel
        if path.exists() and path.is_file() and path.stat().st_size == 0:
            path.unlink()
            removed.append(rel)
    return removed


def init_project(
    cwd: str | Path = ".",
    dry_run: bool = False,
    force: bool = False,
    agents: set[str] | None = None,
    skill_profiles: set[str] | Sequence[str] | None = None,
    skills: set[str] | Sequence[str] | None = None,
    exclude_skills: set[str] | Sequence[str] | None = None,
    all_skills: bool = False,
) -> InitResult:
    target_root = Path(cwd).resolve()
    selected = agents if agents is not None else set(KNOWN_AGENTS)
    profiles, selected_optional, ignored_optional = _resolve_requested_optional_skills(
        skill_profiles=skill_profiles,
        skills=skills,
        exclude_skills=exclude_skills,
        all_skills=all_skills,
    )
    seed_files = _selected_seed_files(target_root, selected, selected_optional)
    planned = [seed_file.destination for seed_file in seed_files]
    if "proposal_lifecycle.md" in selected_optional:
        planned.extend(PROPOSAL_LIFECYCLE_ARTIFACTS)
    # Foreign entry-point routing files (a host's own AGENTS.md/CLAUDE.md, no
    # frontmatter) are merged into, not overwritten, so they don't block init.
    existing = [
        seed_file.destination
        for seed_file in seed_files
        if (target_root / seed_file.destination).exists()
        and seed_file.destination not in CORE_RETRIEVAL_PROFILE_DESTINATIONS
        and seed_file.destination != ".graphifyignore"
        and not _is_foreign_routing_file(target_root, seed_file)
    ]

    if dry_run:
        return InitResult(changed=False, planned=planned)

    if existing and not force:
        raise FileExistsError(
            "Refusing to overwrite existing files: " + ", ".join(existing)
        )

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    created: list[str] = []
    backed_up: list[str] = []

    for seed_file in seed_files:
        destination = target_root / seed_file.destination

        # Core Retrieval Profiles are immutable, version-addressed project
        # inputs. Install a missing exact version, but never replace an
        # existing one (including under init --force). A future profile change
        # publishes a new vN file; custom profile IDs are absent from SEED_FILES
        # and therefore remain wholly project-owned.
        if (
            seed_file.destination in CORE_RETRIEVAL_PROFILE_DESTINATIONS
            and destination.exists()
        ):
            continue
        # The index scope is project-owned after first install, including with
        # --force. Never replace a project's explicit Graphify exclusions.
        if seed_file.destination == ".graphifyignore" and destination.exists():
            continue

        # Foreign routing file: inject/re-sync our managed block, never clobber
        # (holds even under --force — the point is non-destruction).
        merged = _maybe_merge_foreign_routing(target_root, seed_file)
        if merged is not None:
            if merged:
                created.append(seed_file.destination)
            continue

        if destination.exists() and force:
            _ensure_backup_gitignore(target_root)
            backup_relative = Path(MEMORY_DIR_NAME) / "backups" / timestamp / seed_file.destination
            backup_path = target_root / backup_relative
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            _copy_text_file(destination, backup_path)
            backed_up.append(backup_relative.as_posix())

        destination.parent.mkdir(parents=True, exist_ok=True)
        _copy_text_file(seed_file.source, destination)
        created.append(seed_file.destination)

    for merge, destination in _agent_merges(selected):
        if merge(target_root) and destination not in created:
            created.append(destination)

    if selected != set(KNOWN_AGENTS):
        write_project_agents(target_root, selected)
        cfg = MEMORY_DIR_NAME + "/project.yaml"
        if cfg not in created:
            created.append(cfg)
    _write_project_skills(
        target_root,
        profiles=profiles,
        selected=selected_optional,
        ignored=ignored_optional,
    )
    cfg = MEMORY_DIR_NAME + "/project.yaml"
    if cfg not in created:
        created.append(cfg)
    if "superpowers_integration.md" in selected_optional and _ensure_superpowers_sdd_gitignore(target_root):
        created.append(".gitignore")
    if _ensure_telemetry_gitignore(target_root) and ".gitignore" not in created:
        created.append(".gitignore")
    if _ensure_managed_gitattributes(target_root):
        created.append(".gitattributes")

    _rewrite_skill_registry(target_root, set(CORE_SKILL_NAMES) | selected_optional)
    _write_managed_seed_manifest(target_root, _managed_seed_digests(seed_files))
    if MANAGED_SEED_MANIFEST_PATH not in created:
        created.append(MANAGED_SEED_MANIFEST_PATH)
    for artifact in _create_skill_artifacts(target_root, selected_optional):
        if artifact not in created:
            created.append(artifact)

    # Default-on at init (user decision, cheap-tooling P3): a fresh project
    # gets the Memory-Entry trailer stamper immediately; existing checkouts
    # opt in explicitly via `memory-seed hooks install`. No-op without git.
    for action in install_git_hooks(target_root):
        created.append(f"git-hook: {action}")

    # Additive operational migration: Git-common telemetry is outside the
    # tracked tree, legacy files stay in place, and failures never block init.
    try:
        from .attention import migrate_repository_telemetry

        migrate_repository_telemetry(target_root)
    except Exception:
        pass

    return InitResult(
        changed=True,
        planned=planned,
        created=created,
        backed_up=backed_up,
    )


def update_project(cwd: str | Path = ".", dry_run: bool = False) -> InitResult:
    target_root = Path(cwd).resolve()
    # Respect the persisted agent selection (ALL when no project.yaml), so update
    # never re-adds a deselected agent's files.
    selected = selected_agents(target_root)
    skill_selection = read_project_skill_selection(target_root)
    seed_files = _selected_seed_files(target_root, selected, skill_selection.selected)
    planned = [seed_file.destination for seed_file in seed_files]
    if "proposal_lifecycle.md" in skill_selection.selected:
        planned.extend(PROPOSAL_LIFECYCLE_ARTIFACTS)
    skill_config_notes = _legacy_skill_config_notes(target_root)

    if dry_run:
        return InitResult(changed=False, planned=planned, notes=skill_config_notes)

    if skill_config_notes:
        _strip_legacy_skill_entries(target_root)

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    created: list[str] = []
    backed_up: list[str] = []
    archived: list[str] = []
    warnings: list[str] = []
    managed_digests, manifest_warning = _read_managed_seed_manifest(target_root)
    manifest_writable = manifest_warning is None
    manifest_changed = False
    if manifest_warning is not None:
        warnings.append(manifest_warning)

    for seed_file in seed_files:
        destination = target_root / seed_file.destination
        managed_seed = _is_managed_seed_file(seed_file.destination)
        seed_digest = _normalized_digest(seed_file.source) if managed_seed else None
        if managed_seed and destination.exists():
            destination_digest = _normalized_digest(destination)
            if destination_digest == seed_digest:
                # Legacy projects may have the current managed file but no
                # manifest. Adopt it without rewriting or backing up the file.
                if manifest_writable and managed_digests.get(seed_file.destination) != seed_digest:
                    managed_digests[seed_file.destination] = seed_digest
                    manifest_changed = True
                continue

            recorded_digest = managed_digests.get(seed_file.destination)
            known_legacy = destination_digest in KNOWN_LEGACY_MANAGED_SEED_DIGESTS.get(
                seed_file.destination, frozenset()
            )
            if manifest_writable and (recorded_digest == destination_digest or known_legacy):
                backup_relative, archive_relative = _backup_and_archive_managed_seed(
                    target_root,
                    destination,
                    seed_file.destination,
                    timestamp,
                )
                backed_up.append(backup_relative)
                archived.append(archive_relative)
                _copy_text_file(seed_file.source, destination)
                created.append(seed_file.destination)
                managed_digests[seed_file.destination] = seed_digest
                manifest_changed = True
                continue

            if manifest_writable:
                warnings.append(
                    f"Preserved locally modified managed seed file {seed_file.destination}; "
                    "its digest does not match the recorded baseline or a known legacy seed. "
                    "Move project-specific guidance to a project-owned file before replacing it."
                )
            continue

        if _is_runtime_local_file(seed_file.destination) and destination.exists():
            continue

        # Foreign routing file: inject/re-sync our managed block in place instead
        # of archiving + overwriting the host's content (the "second merge" on a
        # version bump replaces just the block when its text changed).
        merged = _maybe_merge_foreign_routing(target_root, seed_file)
        if merged is not None:
            if merged:
                created.append(seed_file.destination)
            continue

        if destination.exists() and _version_at_least(
            _read_memory_system_version(destination), VERSION
        ):
            continue

        replacement_text: str | None = None
        if destination.exists() and seed_file.destination in PROJECT_BLOCK_ROUTING_DESTINATIONS:
            replacement_text, project_block_warning = _seed_text_with_preserved_project_block(
                seed_file,
                destination,
            )
            if project_block_warning is not None:
                warnings.append(project_block_warning)
                continue

        if destination.exists():
            _ensure_backup_gitignore(target_root)
            backup_relative = Path(MEMORY_DIR_NAME) / "backups" / timestamp / seed_file.destination
            backup_path = target_root / backup_relative
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            _copy_text_file(destination, backup_path)
            backed_up.append(backup_relative.as_posix())
            archive_relative = _archive_replaced_control_plane_file(
                target_root,
                destination,
                seed_file.destination,
                timestamp,
            )
            if archive_relative:
                archived.append(archive_relative)

        destination.parent.mkdir(parents=True, exist_ok=True)
        if replacement_text is None:
            _copy_text_file(seed_file.source, destination)
        else:
            write_text_file(destination, replacement_text)
        created.append(seed_file.destination)
        if managed_seed and manifest_writable:
            managed_digests[seed_file.destination] = seed_digest
            manifest_changed = True

    for merge, destination in _agent_merges(selected):
        if merge(target_root) and destination not in created:
            created.append(destination)

    _rewrite_skill_registry(target_root, set(CORE_SKILL_NAMES) | skill_selection.selected)
    if manifest_changed and manifest_writable:
        _write_managed_seed_manifest(target_root, managed_digests)
        if MANAGED_SEED_MANIFEST_PATH not in created:
            created.append(MANAGED_SEED_MANIFEST_PATH)
    if (
        "superpowers_integration.md" in skill_selection.selected
        and _ensure_superpowers_sdd_gitignore(target_root)
    ):
        created.append(".gitignore")
    if _ensure_telemetry_gitignore(target_root) and ".gitignore" not in created:
        created.append(".gitignore")
    if _ensure_managed_gitattributes(target_root):
        created.append(".gitattributes")
    for artifact in _create_skill_artifacts(target_root, skill_selection.selected):
        if artifact not in created:
            created.append(artifact)

    # Commit trailers are core provenance. Refresh only Memory Seed-managed
    # hooks (or install when absent); foreign hooks remain untouched.
    for action in install_git_hooks(target_root):
        if ": installed" in action or ": refreshed" in action:
            created.append(f"git-hook: {action}")

    try:
        from .attention import migrate_repository_telemetry

        migrate_repository_telemetry(target_root)
    except Exception:
        pass

    return InitResult(
        changed=bool(created or backed_up or archived or skill_config_notes),
        planned=planned,
        created=created,
        backed_up=backed_up,
        archived=archived,
        notes=skill_config_notes,
        warnings=warnings,
    )


def add_agent(cwd: str | Path = ".", agent: str = "") -> dict:
    """Add an agent to an existing project: install its files + update project.yaml."""
    if agent not in KNOWN_AGENTS:
        raise ValueError(f"Unknown agent: {agent}. Valid: {', '.join(KNOWN_AGENTS)}.")
    target_root = Path(cwd).resolve()
    selected = selected_agents(target_root)
    if agent in selected:
        return {"changed": False, "message": f"Agent '{agent}' is already installed.", "created": [], "backed_up": []}

    created: list[str] = []
    for sf in _routing_seedfiles(agent):
        dest = target_root / sf.destination
        dest.parent.mkdir(parents=True, exist_ok=True)
        _copy_text_file(sf.source, dest)
        created.append(sf.destination)
    for merge, destination in _AGENT_MERGES[agent]:
        if merge(target_root) and destination not in created:
            created.append(destination)

    write_project_agents(target_root, selected | {agent})
    return {"changed": True, "message": f"Added agent '{agent}'.", "created": created, "backed_up": []}


def remove_agent(cwd: str | Path = ".", agent: str = "") -> dict:
    """Remove an agent: strip our entries from its configs, delete its routing file.

    Strip-in-place — foreign content is preserved; config files are deleted only
    when nothing of value remains. Everything touched is backed up first. Never
    deletes shared directories.
    """
    if agent not in KNOWN_AGENTS:
        raise ValueError(f"Unknown agent: {agent}. Valid: {', '.join(KNOWN_AGENTS)}.")
    target_root = Path(cwd).resolve()
    selected = selected_agents(target_root)
    if agent not in selected:
        return {"changed": False, "message": f"Agent '{agent}' is not installed.", "removed": [], "backed_up": [], "warning": None}

    # Back up every file we may touch (config files + routing file) before changes.
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backed_up: list[str] = []
    rels = list(dict.fromkeys(
        [dest for (_fn, dest) in _AGENT_MERGES[agent]]
        + [sf.destination for sf in _routing_seedfiles(agent)]
    ))
    for rel in rels:
        p = target_root / rel
        if p.exists():
            _ensure_backup_gitignore(target_root)
            backup_rel = Path(MEMORY_DIR_NAME) / "backups" / timestamp / rel
            bp = target_root / backup_rel
            bp.parent.mkdir(parents=True, exist_ok=True)
            _copy_text_file(p, bp)
            backed_up.append(backup_rel.as_posix())

    removed: list[str] = []
    if _AGENT_UNINSTALLS[agent](target_root):
        removed.append(f"{agent} config entries")
    for sf in _routing_seedfiles(agent):
        dest = target_root / sf.destination
        if dest.exists():
            try:
                dest.unlink()
                removed.append(sf.destination)
            except OSError:
                pass

    new_selected = selected - {agent}
    write_project_agents(target_root, new_selected)
    warning = None
    if not new_selected:
        warning = (
            "No agents remain selected. The .memory-seed runtime and AGENTS.md are "
            "still installed; run `memory-seed agents add <agent>` to re-enable one."
        )
    return {"changed": True, "message": f"Removed agent '{agent}'.", "removed": removed, "backed_up": backed_up, "warning": warning}


def skill_status(cwd: str | Path = ".") -> SkillStatus:
    target_root = Path(cwd).resolve()
    selection = read_project_skill_selection(target_root)
    installed = _installed_optional_skills(target_root)
    return SkillStatus(
        core=sorted(CORE_SKILL_NAMES),
        installed_optional=sorted(installed),
        selected_optional=sorted(selection.selected),
        ignored=sorted(set(OPTIONAL_SKILL_NAMES) - installed),
        available_optional=sorted(OPTIONAL_SKILL_NAMES),
        profiles={name: list(profile.skills) for name, profile in sorted(SKILL_PROFILES.items())},
        profile_descriptions={name: profile.description for name, profile in sorted(SKILL_PROFILES.items())},
        descriptions={skill: SKILL_DESCRIPTIONS[skill] for skill in sorted(SKILL_DESCRIPTIONS)},
    )


def add_skill(cwd: str | Path = ".", name: str = "") -> dict:
    target_root = Path(cwd).resolve()
    profile_name = name.strip().lower()
    if profile_name in REMOVED_SKILL_PROFILES:
        return {"changed": False, "message": REMOVED_SKILL_PROFILES[profile_name], "created": []}
    selection = read_project_skill_selection(target_root)
    profiles = set(selection.profiles)
    if profile_name in SKILL_PROFILES:
        profiles.add(profile_name)
        to_add = set(SKILL_PROFILES[profile_name].skills)
    else:
        try:
            skill = _normalise_skill_name(name)
        except ValueError as exc:
            valid = sorted(set(SKILL_PROFILES) | set(OPTIONAL_SKILL_NAMES))
            raise ValueError(
                f"Unknown skill or profile: {name}. Valid options: {', '.join(valid)}."
            ) from exc
        if skill in CORE_SKILL_NAMES:
            return {"changed": False, "message": f"Core skill '{skill}' is always installed.", "created": []}
        to_add = {skill}

    seed_map = _skill_seed_file_map()
    created: list[str] = []
    for skill in sorted(to_add):
        seed_file = seed_map[skill]
        destination = target_root / seed_file.destination
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            _copy_text_file(seed_file.source, destination)
            created.append(seed_file.destination)

    selected_optional = selection.selected | to_add
    ignored = set(OPTIONAL_SKILL_NAMES) - selected_optional
    _write_project_skills(target_root, profiles=profiles, selected=selected_optional, ignored=ignored)
    if (
        "superpowers_integration.md" in selected_optional
        and _ensure_superpowers_sdd_gitignore(target_root)
    ):
        created.append(".gitignore")
    if _ensure_telemetry_gitignore(target_root) and ".gitignore" not in created:
        created.append(".gitignore")
    _rewrite_skill_registry(target_root, set(CORE_SKILL_NAMES) | selected_optional)
    for artifact in _create_skill_artifacts(target_root, selected_optional):
        created.append(artifact)

    changed = bool(created) or bool(to_add - selection.selected) or profiles != selection.profiles
    label = profile_name if profile_name in SKILL_PROFILES else next(iter(to_add))
    return {"changed": changed, "message": f"Added skill/profile '{label}'.", "created": created}


def remove_skill(cwd: str | Path = ".", skill: str = "") -> dict:
    target_root = Path(cwd).resolve()
    skill_name = _normalise_skill_name(skill)
    if skill_name in CORE_SKILL_NAMES:
        raise ValueError(f"Cannot remove core skill: {skill_name}.")
    if skill_name not in OPTIONAL_SKILL_NAMES:
        raise ValueError(f"Unknown optional skill: {skill_name}.")

    selection = read_project_skill_selection(target_root)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backed_up: list[str] = []
    removed: list[str] = []

    paths_to_backup = [
        target_root / MEMORY_DIR_NAME / "skills" / skill_name,
        target_root / MEMORY_DIR_NAME / "skills" / "index.md",
    ]
    for path in paths_to_backup:
        if path.exists():
            _ensure_backup_gitignore(target_root)
            rel = path.relative_to(target_root)
            backup_relative = Path(MEMORY_DIR_NAME) / "backups" / timestamp / rel
            backup_path = target_root / backup_relative
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            _copy_text_file(path, backup_path)
            backed_up.append(backup_relative.as_posix())

    skill_path = target_root / MEMORY_DIR_NAME / "skills" / skill_name
    if skill_path.exists():
        skill_path.unlink()
        removed.append(f"{MEMORY_DIR_NAME}/skills/{skill_name}")

    selected_optional = set(selection.selected)
    selected_optional.discard(skill_name)
    profiles = {
        profile
        for profile in selection.profiles
        if skill_name not in SKILL_PROFILES[profile].skills
    }
    ignored = set(OPTIONAL_SKILL_NAMES) - selected_optional
    _write_project_skills(target_root, profiles=profiles, selected=selected_optional, ignored=ignored)
    _rewrite_skill_registry(target_root, set(CORE_SKILL_NAMES) | selected_optional)
    for artifact in _remove_empty_skill_artifacts(target_root, skill_name):
        removed.append(artifact)

    return {
        "changed": bool(removed) or skill_name in selection.selected,
        "message": f"Removed skill '{skill_name}'.",
        "removed": removed,
        "backed_up": backed_up,
    }


_SKILL_REFERENCE_RE = re.compile(r"[A-Za-z0-9_-]+\.md")
_MARKDOWN_RELATIVE_LINK_RE = re.compile(
    r"!?\[[^\]]*\]\((?P<target>[^)\s]+)(?:\s+['\"][^)]*['\"])?\)"
)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _constitution_task_packet_warning(target_root: Path) -> str | None:
    """Return a non-fatal warning when Task Packets lack ratified authority.

    Mirrors the Task Packet compiler: the same two locations, in the same order,
    and the same ratified-Version pattern, so doctor never disagrees with it.
    """
    from .constitution_projection import CONSTITUTION_VERSION_RE

    version_example = "`**Version:** 1.0 — **RATIFIED YYYY-MM-DD**`"
    constitution_path = next(
        (path for path in (target_root / "docs" / "CONSTITUTION.md", target_root / "CONSTITUTION.md")
         if path.is_file()),
        None,
    )
    if constitution_path is None:
        return (
            "No ratified Constitution was found at docs/CONSTITUTION.md, so Task Packets "
            "cannot be compiled. Create that file and ratify it with a Version line such as "
            f"{version_example}."
        )
    try:
        text = read_text_file(constitution_path)
    except (OSError, UnicodeError):
        text = ""
    if CONSTITUTION_VERSION_RE.search(text):
        return None
    rel = constitution_path.relative_to(target_root).as_posix()
    return (
        f"The Constitution at {rel} is a draft, not yet ratified, so Task Packets cannot be "
        "compiled. After user ratification, add a Version line such as "
        f"{version_example}."
    )


def _unresolved_skill_reference_warnings(target_root: Path) -> list[str]:
    """Warn for each installed control-plane file that names an optional skill
    which is not installed, so dangling routing is visible in doctor output."""
    memory_dir = target_root / MEMORY_DIR_NAME
    skills_dir = memory_dir / "skills"
    selection = read_project_skill_selection(target_root)
    explicitly_ignored = selection.ignored if selection.explicit else set()
    sources = [memory_dir / "agent-rules.md"]
    sources.extend(
        path for path in sorted(skills_dir.glob("*.md")) if path.name != "index.md"
    )
    missing_by_skill: dict[str, list[str]] = {}
    for source in sources:
        if not source.is_file():
            continue
        try:
            text = read_text_file(source)
        except OSError:
            continue
        for skill in sorted(set(_SKILL_REFERENCE_RE.findall(text)) & set(OPTIONAL_SKILL_NAMES)):
            if (skills_dir / skill).exists() or skill in explicitly_ignored:
                continue
            rel = source.relative_to(target_root).as_posix()
            missing_by_skill.setdefault(skill, []).append(rel)
    warnings: list[str] = []
    for skill, referrers in sorted(missing_by_skill.items()):
        profiles = sorted(name for name, profile in SKILL_PROFILES.items() if skill in profile.skills)
        warnings.append(
            f"{', '.join(referrers)} reference{'s' if len(referrers) == 1 else ''} "
            f".memory-seed/skills/{skill}, which is not installed. Agents told to load it "
            f"will find nothing. Install it with `memory-seed skills add "
            f"{profiles[0] if profiles else skill}`, or ignore this if the project "
            "never needs that workflow."
        )
    return warnings


def _relative_path_target(raw_target: str) -> str | None:
    """Return a local path token, or ``None`` for non-path references."""
    target = raw_target.strip().strip("<>")
    if (
        not target
        or target.startswith(("#", "/", "\\"))
        or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target)
        or any(marker in target for marker in ("*", "?", "{", "}", "<", ">"))
    ):
        return None
    target = target.split("#", 1)[0].split("?", 1)[0]
    target = re.sub(r":\d+(?:-\d+)?$", "", target)
    return target.replace("\\", "/") or None


def _target_exists(target_root: Path, source: Path, target: str, *, root_fallback: bool) -> bool:
    authored = Path(target)
    candidates = [source.parent / authored]
    if root_fallback:
        candidates.append(target_root / authored)
    return any(candidate.exists() for candidate in candidates)


def _control_plane_relative_link_warnings(target_root: Path) -> list[str]:
    """Find broken relative Markdown links and stage ``Inputs`` path tokens."""
    memory_dir = target_root / MEMORY_DIR_NAME
    sources = [target_root / path for path in sorted(ROUTING_DESTINATIONS)]
    sources.extend(
        memory_dir / name
        for name in ("agent-rules.md", "project-bootstrap.md", "index.md", "policy.md")
    )
    skills_dir = memory_dir / "skills"
    if skills_dir.is_dir():
        sources.extend(sorted(skills_dir.glob("*.md")))

    warnings: list[str] = []
    seen: set[tuple[str, str]] = set()

    def report(source: Path, raw_target: str, *, root_fallback: bool, label: str) -> None:
        target = _relative_path_target(raw_target)
        if target is None or _target_exists(
            target_root, source, target, root_fallback=root_fallback
        ):
            return
        rel = source.relative_to(target_root).as_posix()
        identity = (rel, target)
        if identity in seen:
            return
        seen.add(identity)
        warnings.append(
            f"{rel} has a broken relative {label} '{target}'. "
            "Update the reference or restore its target."
        )

    for source in sources:
        if not source.is_file():
            continue
        try:
            text = read_text_file(source)
        except (OSError, UnicodeError):
            continue
        for match in _MARKDOWN_RELATIVE_LINK_RE.finditer(text):
            report(source, match.group("target"), root_fallback=False, label="link")

    ignored_context_parts = {".git", MEMORY_DIR_NAME, "_archive", "_tools"}
    for source in sorted(target_root.rglob("CONTEXT.md")):
        try:
            relative = source.relative_to(target_root)
        except ValueError:
            continue
        if any(part in ignored_context_parts or part.startswith(".") for part in relative.parts[:-1]):
            continue
        try:
            lines = read_text_file(source).splitlines()
        except (OSError, UnicodeError):
            continue
        in_inputs = False
        inputs_level = 0
        for line in lines:
            heading = _HEADING_RE.match(line)
            if heading:
                level = len(heading.group(1))
                title = heading.group(2).strip().casefold()
                if title == "inputs":
                    in_inputs = True
                    inputs_level = level
                    continue
                if in_inputs and level <= inputs_level:
                    in_inputs = False
            if not in_inputs:
                continue
            for match in _MARKDOWN_RELATIVE_LINK_RE.finditer(line):
                report(source, match.group("target"), root_fallback=True, label="Inputs link")
            for raw_target in _INLINE_CODE_RE.findall(line):
                if " " in raw_target or not ("/" in raw_target or "." in Path(raw_target).name):
                    continue
                report(source, raw_target, root_fallback=True, label="Inputs path")
    return warnings


def _authority_map_warnings(target_root: Path) -> list[str]:
    """Warn when live ADR files are absent from the index Authority Map."""
    memory_dir = target_root / MEMORY_DIR_NAME
    index_path = memory_dir / "index.md"
    decisions_dir = memory_dir / "decisions"
    if not index_path.is_file() or not decisions_dir.is_dir():
        return []
    adr_paths = sorted(decisions_dir.glob("*.md"))
    if not adr_paths:
        return []
    try:
        lines = read_text_file(index_path).splitlines()
    except (OSError, UnicodeError):
        return []
    authority_lines: list[str] = []
    in_authority = False
    for line in lines:
        heading = _HEADING_RE.match(line)
        if heading and len(heading.group(1)) == 2:
            if heading.group(2).strip().casefold() == "authority map":
                in_authority = True
                continue
            if in_authority:
                break
        if in_authority:
            authority_lines.append(line)
    authority_text = "\n".join(authority_lines)
    # Some projects use Authority Map as a deliberately thin concern router
    # and point to ``adr list`` for the corpus.  Only maps that declare an
    # Accepted ADRs inventory promise exhaustive file coverage.
    if "accepted adrs" not in authority_text.casefold():
        return []
    linked: set[Path] = set()
    for match in _MARKDOWN_RELATIVE_LINK_RE.finditer(authority_text):
        target = _relative_path_target(match.group("target"))
        if target is None:
            continue
        candidate = (index_path.parent / target).resolve()
        try:
            candidate.relative_to(decisions_dir.resolve())
        except ValueError:
            continue
        linked.add(candidate)
    missing = [path.name for path in adr_paths if path.resolve() not in linked]
    if not missing:
        return []
    return [
        ".memory-seed/index.md Authority Map does not cover ADR file(s): "
        + ", ".join(missing)
        + ". Add links for every live .memory-seed/decisions/*.md file."
    ]


def doctor(cwd: str | Path = ".", *, step_budget_tokens: int | None = None) -> DoctorResult:
    target_root = Path(cwd).resolve()
    if step_budget_tokens is not None and step_budget_tokens <= 0:
        raise ValueError("step_budget_tokens must be a positive integer")
    missing: list[str] = []
    version_mismatches: list[dict[str, str]] = []

    # Only check files for the project's selected agents (ALL when unconfigured),
    # so a deselected agent's intentionally-absent files are not flagged missing.
    selected = selected_agents(target_root)
    skill_selection = read_project_skill_selection(target_root)
    seed_files = _selected_seed_files(target_root, selected, skill_selection.selected)

    for seed_file in seed_files:
        candidate = target_root / seed_file.destination
        if not candidate.exists():
            missing.append(seed_file.destination)
            continue

        if not candidate.suffix == ".md":
            continue
        if seed_file.destination.startswith(".agents/"):
            continue  # agent personas are project-local; not version-tracked control plane
        actual = _read_memory_system_version(candidate)
        if actual is None and seed_file.destination in ROUTING_DESTINATIONS:
            # Foreign host-owned routing file (e.g. HyperFrames AGENTS.md). We only
            # manage our injected block, not the file's version; the route-presence
            # check below flags it if our block is missing.
            continue
        if actual != VERSION:
            version_mismatches.append(
                {
                    "file": seed_file.destination,
                    "expected": VERSION,
                    "actual": actual or "missing",
                }
            )

    # Managed profiles are deploy-once rather than byte/version refreshed, so
    # validate their exact identities with the same strict loader used by the
    # compiler. Existing custom IDs are deliberately outside this inventory.
    from .retrieval_profiles import (
        RetrievalProfileValidationError,
        load_retrieval_profile,
    )
    from .retrieval_spec import RetrievalSpecValidationError

    profile_warnings: list[str] = []
    profile_budget_warnings: list[str] = []
    valid_profile_specs: dict[tuple[str, int], dict[str, Any]] = {}
    for profile_id, profile_version in CORE_RETRIEVAL_PROFILES:
        profile_path = target_root / _core_retrieval_profile_destination(
            profile_id, profile_version
        )
        if not profile_path.is_file():
            continue  # already reported through DoctorResult.missing above
        try:
            valid_profile_specs[(profile_id, profile_version)] = load_retrieval_profile(
                profile_id, profile_version, target_root
            )
        except (RetrievalProfileValidationError, RetrievalSpecValidationError) as exc:
            profile_warnings.append(
                f"Managed retrieval profile {profile_id}:v{profile_version} is invalid: "
                f"{exc}. Existing profile versions are immutable; repair this file "
                "explicitly or add a new version rather than relying on update to overwrite it."
            )

    if step_budget_tokens is not None:
        profile_root = target_root / MEMORY_DIR_NAME / "retrieval-profiles"
        for profile_path in sorted(profile_root.glob("*/v*.yaml")):
            version_match = re.fullmatch(r"v([1-9][0-9]*)\.yaml", profile_path.name)
            if version_match is None:
                continue
            identity = (profile_path.parent.name, int(version_match.group(1)))
            spec = valid_profile_specs.get(identity)
            if spec is None:
                try:
                    spec = load_retrieval_profile(*identity, target_root)
                except (RetrievalProfileValidationError, RetrievalSpecValidationError):
                    continue
            max_tokens = spec["limits"]["max_tokens"]
            if max_tokens > step_budget_tokens:
                profile_budget_warnings.append(
                    f"Retrieval profile {identity[0]}:v{identity[1]} allows max_tokens "
                    f"{max_tokens}, above the declared step budget {step_budget_tokens}. "
                    "Lower the profile ceiling, use a bounded dispatch override, or increase "
                    "the measured step budget."
                )

    bootstrap_missing = [
        path
        for path in BOOTSTRAP_GENERATED_FILES
        if not (target_root / path).exists()
    ]

    control_plane_ok = not missing and not version_mismatches and not profile_warnings
    bootstrap_complete = not bootstrap_missing

    warnings: list[str] = list(profile_warnings)
    warnings.extend(profile_budget_warnings)
    warnings.extend(_authority_map_warnings(target_root))
    warnings.extend(_control_plane_relative_link_warnings(target_root))
    constitution_warning = _constitution_task_packet_warning(target_root)
    if constitution_warning is not None:
        warnings.append(constitution_warning)
    codex_status = _codex_mcp_status(target_root) if "codex" in selected else "absent"
    if "codex" in selected and (target_root / ".codex" / "hooks.json").exists() and codex_status == "absent":
        warnings.append(
            "Codex hooks are installed but .codex/config.toml has no memory-seed MCP "
            "entry. Run `memory-seed update`, then trust this directory in Codex so it "
            "loads the project MCP server (memory_search / memory_get_chunk)."
        )
    elif codex_status == "stale-fixable":
        warnings.append(
            "Codex .codex/config.toml has an outdated memory-seed MCP entry. Run "
            "`memory-seed update` to migrate it to `uvx --from memory-seed "
            "memory-seed-mcp --stdio`."
        )
    elif codex_status == "stale-manual":
        warnings.append(
            "Codex .codex/config.toml has an outdated memory-seed MCP entry written in "
            "a non-standard TOML form that `memory-seed update` cannot safely auto-fix. "
            'Set it by hand to: command = "uvx", args = ["--from", "memory-seed", '
            '"memory-seed-mcp", "--stdio"].'
        )

    hook_status = git_hook_status(target_root)
    if hook_status.is_git_repo and hook_status.state != "current":
        warnings.append(f"Git hook status: {hook_status.message}")

    # Orphan-skill check: every skill runbook must be registered in the trigger
    # registry, or agents will never load it. index.md references each skill as
    # `- skill: <filename>`; match that token (not a bare filename) so one skill
    # name being a substring of another (search.md vs code_search.md) can't mask an orphan.
    skills_dir = target_root / ".memory-seed" / "skills"
    registry_paths = [skills_dir / "index.md", skills_dir / "index.local.md"]
    registry_text = "\n".join(
        path.read_text(encoding="utf-8")
        for path in registry_paths
        if path.exists()
    )
    if registry_text:
        for skill_path in sorted(skills_dir.glob("*.md")):
            if skill_path.name in {"index.md", "index.local.md"}:
                continue
            if f"skill: {skill_path.name}" not in registry_text:
                warnings.append(
                    f"Skill file .memory-seed/skills/{skill_path.name} is not registered "
                    "in skills/index.md or skills/index.local.md (orphan skill). "
                    "Add a trigger entry referencing it, "
                    "or remove the file."
                )

    # Reference-closure check: installed rules and skills must not send agents to a
    # skill file that isn't there. A missing core skill already fails through
    # `missing`; a reference to an uninstalled optional skill is a warning naming
    # the profile that provides it.
    if skills_dir.is_dir():
        warnings.extend(_unresolved_skill_reference_warnings(target_root))

    attributes_state = _managed_gitattributes_state(target_root)
    if (target_root / MEMORY_DIR_NAME).is_dir() and attributes_state != "current":
        warnings.append(
            f".gitattributes merge rules for session memory are {attributes_state}: Git can "
            "silently splice concurrent session entries during a line-based merge. Run "
            "`memory-seed update` to add them"
            + (
                " (a later rule or a nested .gitattributes re-enables merging; check "
                "`git check-attr merge -- .memory-seed/sessions/x.md`)"
                if attributes_state == "overridden" else ""
            )
            + ". They make a raw merge conflict instead of corrupting; integrate with "
            "`memory-seed session merge-branch` (local) or `memory-seed session open-pr` (pr mode)."
        )

    # Route-presence check: if a .memory-seed/ runtime exists, the present entry-point
    # files must route into it (be ours, or a foreign file carrying our managed block).
    # A foreign entry-point file without the block leaves the runtime orphaned — no
    # agent is ever pointed at it (the demo HyperFrames AGENTS.md before 2.8).
    if (target_root / MEMORY_DIR_NAME).is_dir():
        for seed_file in SEED_FILES:
            if seed_file.destination not in ROUTING_DESTINATIONS:
                continue
            if seed_file.agent is not None and seed_file.agent not in selected:
                continue
            candidate = target_root / seed_file.destination
            if candidate.exists() and not _file_routes_into_runtime(candidate):
                warnings.append(
                    f"{seed_file.destination} does not route into the .memory-seed/ "
                    "runtime (foreign file, no memory-seed block). Run "
                    "`memory-seed update` to inject the routing block."
                )

    # Local-user / participant-registry consistency (non-fatal). Only checked
    # when a local user is actually configured — an unconfigured user is not a
    # problem doctor should nag about (the SessionStart hook offers identity
    # setup once, separately). A configured user with no matching participants:
    # entry means user_initials can't be resolved for multi-user tooling
    # (migrate sessions-layout, links check) even though session_target()
    # still works.
    local_user = read_local_user(target_root)
    if local_user is not None:
        participant_slugs = {p.slug for p in read_project_participants(target_root)}
        if local_user not in participant_slugs:
            warnings.append(
                f"Local user '{local_user}' (.memory-seed/local.yaml) has no matching "
                "entry in .memory-seed/project.yaml's participants: list. Add one with "
                f"slug: {local_user} so multi-user tooling can resolve initials for it."
            )

    # Session integrity summary (non-fatal). The full report — with each
    # offending file and value, and a CI-usable non-zero exit — is
    # `memory-seed links check`; doctor only surfaces the count.
    links = check_session_links(target_root)
    link_errors = [issue for issue in links.issues if issue.severity == "error"]
    if link_errors:
        warnings.append(
            f"Session memory has {len(link_errors)} integrity issue(s) "
            "(duplicate/dangling IDs or per-user frontmatter problems). Run "
            "`memory-seed links check` for the full report."
        )

    encoding_issues = scan_text_encoding(target_root) + scan_implicit_text_io(target_root)
    if encoding_issues:
        warnings.append(
            f"Project text has {len(encoding_issues)} encoding issue(s) "
            "(UTF-8/LF/NFC drift, likely mojibake, or implicit Python text I/O). Run "
            "`memory-seed encoding check` for the full report."
        )

    from .rules import check_rules, has_register

    if has_register(target_root):
        warnings.extend(f"Business rules: {issue}" for issue in check_rules(target_root).errors)

    return DoctorResult(
        ok=control_plane_ok and bootstrap_complete,
        control_plane_ok=control_plane_ok,
        bootstrap_complete=bootstrap_complete,
        missing=missing,
        version_mismatches=version_mismatches,
        bootstrap_missing=bootstrap_missing,
        warnings=warnings,
    )


def _codex_mcp_status(target_root: Path) -> str:
    """Classify our memory-seed entry in .codex/config.toml.

    Returns one of:
      "absent"        - no entry (or no/unparseable file)
      "current"       - present and matches the expected uvx command + args
      "foreign"       - present but owned by a different server
      "stale-fixable" - ours but outdated, written with a standard header that
                        `memory-seed update` can auto-migrate
      "stale-manual"  - ours but outdated, written in a form with no standard
                        header line, so update no-ops and the user must edit it
    """
    config_path = target_root / ".codex" / "config.toml"
    if not config_path.exists():
        return "absent"
    try:
        text = config_path.read_text(encoding="utf-8")
        parsed = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, OSError):
        return "absent"

    existing = parsed.get("mcp_servers", {}).get(_MCP_SERVER_KEY, {})
    if not existing:
        return "absent"
    if existing == _codex_expected():
        return "current"
    is_ours = (
        existing.get("command") in _OWN_MCP_COMMANDS
        or "memory-seed-mcp" in existing.get("args", [])
    )
    if not is_ours:
        return "foreign"
    if _codex_standard_header_index(text.splitlines()) is not None:
        return "stale-fixable"
    return "stale-manual"


def compact_sessions(
    cwd: str | Path = ".",
    days: int = 7,
    scan_all: bool = False,
) -> CompactResult:
    target_root = Path(cwd).resolve()
    sessions_dir = resolve_runtime(target_root).memory_dir / "sessions"

    if not sessions_dir.is_dir():
        return CompactResult(
            sessions_scanned=[],
            headings={},
            full_text="",
            date_range=None,
        )

    today = datetime.now().date()
    cutoff = None if scan_all else today - timedelta(days=days)

    dated_files: list[tuple[str, str, str, Path]] = []
    for doc in iter_session_documents(sessions_dir):
        date_str = doc.session_date
        if cutoff is not None:
            try:
                file_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            except ValueError:
                continue
            if file_date < cutoff:
                continue
        display_path = doc.path.relative_to(sessions_dir).as_posix()
        heading_key = date_str if doc.layout == "legacy-flat" else display_path
        dated_files.append((date_str, display_path, heading_key, doc.path))

    if not dated_files:
        return CompactResult(
            sessions_scanned=[],
            headings={},
            full_text="",
            date_range=None,
        )

    headings: dict[str, list[str]] = {}
    full_parts: list[str] = []

    for date_str, display_path, heading_key, path in dated_files:
        content = path.read_text(encoding="utf-8")
        headings[heading_key] = HEADING_RE.findall(content)
        full_parts.append(content)

    return CompactResult(
        sessions_scanned=[display_path for _, display_path, _, _ in dated_files],
        headings=headings,
        full_text="\n".join(full_parts),
        date_range=(dated_files[0][0], dated_files[-1][0]),
    )


def _read_memory_system_version(path: Path) -> str | None:
    match = re.search(
        r"^memory-system-version:\s*([^\s]+)\s*$",
        path.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if not match:
        return None
    return match.group(1)


def _version_tuple(version: str | None) -> tuple[int, ...]:
    """Dotted version -> int tuple. Missing/unparseable -> (-1,) so it always
    compares older than any real version and is upgraded forward."""
    if not version:
        return (-1,)
    try:
        return tuple(int(part) for part in version.strip().split("."))
    except ValueError:
        return (-1,)


def _version_at_least(actual: str | None, minimum: str) -> bool:
    return _version_tuple(actual) >= _version_tuple(minimum)


def _normalized_digest(path: Path) -> str:
    """Return a line-ending-insensitive SHA-256 digest for one seed file."""
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _is_managed_seed_file(destination: str) -> bool:
    """Files wholly owned by the reusable seed and safe to refresh by digest.

    The skill registry is generated from the selected skill set and therefore
    follows its existing rewrite path. Retrieval profiles are immutable and
    version-addressed. Project state, topics, sessions, and personas remain
    project-owned/deploy-once.
    """
    skills_prefix = f"{MEMORY_DIR_NAME}/skills/"
    hooks_prefix = f"{MEMORY_DIR_NAME}/hooks/"
    return (
        destination.startswith(skills_prefix)
        and Path(destination).name != "index.md"
    ) or (
        destination.startswith(hooks_prefix)
        and destination.endswith(".py")
    )


def _read_managed_seed_manifest(target_root: Path) -> tuple[dict[str, str], str | None]:
    path = target_root / MANAGED_SEED_MANIFEST_PATH
    if not path.exists():
        return {}, None
    try:
        data = read_json_file(path)
        if not isinstance(data, dict):
            raise ValueError("root must be an object")
        if data.get("schema") != MANAGED_SEED_MANIFEST_SCHEMA:
            raise ValueError("unknown schema")
        if data.get("version") != MANAGED_SEED_MANIFEST_VERSION:
            raise ValueError("unsupported version")
        files = data.get("files")
        if not isinstance(files, dict) or not all(
            isinstance(destination, str) and isinstance(digest, str)
            for destination, digest in files.items()
        ):
            raise ValueError("files must map paths to digests")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return {}, (
            f"Preserved managed seed files because {MANAGED_SEED_MANIFEST_PATH} "
            f"is invalid ({exc}). Repair or remove the manifest, then rerun update."
        )
    return dict(files), None


def _write_managed_seed_manifest(target_root: Path, files: Mapping[str, str]) -> None:
    payload = {
        "schema": MANAGED_SEED_MANIFEST_SCHEMA,
        "version": MANAGED_SEED_MANIFEST_VERSION,
        "files": {destination: files[destination] for destination in sorted(files)},
    }
    write_json_file(target_root / MANAGED_SEED_MANIFEST_PATH, payload)


def _managed_seed_digests(seed_files: Sequence[SeedFile]) -> dict[str, str]:
    return {
        seed_file.destination: _normalized_digest(seed_file.source)
        for seed_file in seed_files
        if _is_managed_seed_file(seed_file.destination)
    }


def _backup_and_archive_managed_seed(
    target_root: Path,
    source: Path,
    destination: str,
    timestamp: str,
) -> tuple[str, str]:
    _ensure_backup_gitignore(target_root)
    backup_relative = Path(MEMORY_DIR_NAME) / "backups" / timestamp / destination
    backup_path = target_root / backup_relative
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    _copy_text_file(source, backup_path)

    archive_relative = Path(MEMORY_DIR_NAME) / "archive" / f"replaced-{timestamp}" / destination
    archive_path = target_root / archive_relative
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    _copy_text_file(source, archive_path)
    return backup_relative.as_posix(), archive_relative.as_posix()


def _is_runtime_local_file(destination: str) -> bool:
    reusable_runtime_files = {
        f"{MEMORY_DIR_NAME}/agent-rules.md",
        f"{MEMORY_DIR_NAME}/project-bootstrap.md",
    }
    return (
        destination == ".graphifyignore"
        or (
            destination.startswith(f"{MEMORY_DIR_NAME}/")
            and destination not in reusable_runtime_files
        )
        or destination.startswith(".agents/")
        # The Gemini command is TOML and cannot carry a memory-system-version
        # marker for update gating, so it is deploy-once (the routine it points
        # to, in agent-rules.md, updates normally). The Claude command is .md
        # with frontmatter, so it stays version-tracked and refreshes on update.
        or destination.startswith(".gemini/commands/")
    )


def _archive_replaced_control_plane_file(
    target_root: Path,
    source: Path,
    destination: str,
    timestamp: str,
) -> str | None:
    if _is_runtime_local_file(destination):
        return None

    old_version = _read_memory_system_version(source)
    archive_folder = old_version or f"unknown-{timestamp}"
    archive_relative = Path(MEMORY_DIR_NAME) / "archive" / archive_folder / destination
    archive_path = target_root / archive_relative
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    _copy_text_file(source, archive_path)
    return archive_relative.as_posix()


def _is_foreign_routing_file(target_root: Path, seed_file: SeedFile) -> bool:
    """True if this is an entry-point routing file that already exists and is
    NOT ours (no memory-system-version frontmatter) — i.e. a host-owned file
    we must merge into rather than overwrite (the demo HyperFrames AGENTS.md)."""
    if seed_file.destination not in ROUTING_DESTINATIONS:
        return False
    destination = target_root / seed_file.destination
    return destination.exists() and _read_memory_system_version(destination) is None


def _file_routes_into_runtime(path: Path) -> bool:
    """True if an entry-point file routes into the .memory-seed/ runtime: it is
    either ours (carries our frontmatter) or a foreign file carrying our managed
    routing block. Used by doctor() to detect an orphaned runtime."""
    text = read_text_file(path)
    if _read_memory_system_version(path) is not None:
        return True
    return _ROUTING_BLOCK_RE.search(text) is not None


def _merge_routing_stanza(path: Path, stanza: str = _ROUTING_STANZA) -> bool:
    """Inject or re-sync the memory-seed managed routing block in a foreign
    entry-point file, never touching the host's own content.

    - No marker present -> append the block at end of file.
    - Marker present -> replace the marked region in place, but only if the
      rendered block differs (content-equality gate, like _merge_grouped_hook),
      so a release bump with unchanged stanza text causes no churn.

    Returns True if the file was written, False if it was already current.
    """
    text = path.read_text(encoding="utf-8")
    match = _ROUTING_BLOCK_RE.search(text)
    if match:
        if match.group(0) == stanza:
            return False
        new_text = text[: match.start()] + stanza + text[match.end() :]
        write_text_file(path, new_text)
        return True
    write_text_file(path, text.rstrip("\n") + "\n\n" + stanza + "\n")
    return True


def _maybe_merge_foreign_routing(target_root: Path, seed_file: SeedFile) -> bool | None:
    """If this is a foreign (host-owned) entry-point routing file, inject/re-sync
    our managed routing block and return whether the file was written. Returns
    None when the file is not a foreign routing file, signalling the caller to
    fall back to normal full-file copy / version-gate handling."""
    if not _is_foreign_routing_file(target_root, seed_file):
        return None
    return _merge_routing_stanza(target_root / seed_file.destination)


def _seed_text_with_preserved_project_block(
    seed_file: SeedFile,
    destination: Path,
) -> tuple[str | None, str | None]:
    """Render an owned routing seed while retaining its project-owned body.

    A legacy owned routing file without markers receives the seed's empty
    project block. Once either marker exists, malformed or duplicate markers
    fail safe: update leaves the whole destination untouched and reports why.
    """
    seed_text = read_text_file(seed_file.source)
    existing_text = read_text_file(destination)
    begin_count = existing_text.count(_PROJECT_BLOCK_BEGIN)
    end_count = existing_text.count(_PROJECT_BLOCK_END)
    if begin_count == 0 and end_count == 0:
        return seed_text, None

    existing_match = _PROJECT_BLOCK_RE.search(existing_text)
    if begin_count != 1 or end_count != 1 or existing_match is None:
        return None, (
            f"Preserved {seed_file.destination} because its malformed project-owned block "
            f"must contain exactly one {_PROJECT_BLOCK_BEGIN!r} marker and one "
            f"{_PROJECT_BLOCK_END!r} marker. Repair the markers, then rerun update."
        )

    seed_match = _PROJECT_BLOCK_RE.search(seed_text)
    if (
        seed_text.count(_PROJECT_BLOCK_BEGIN) != 1
        or seed_text.count(_PROJECT_BLOCK_END) != 1
        or seed_match is None
    ):
        raise RuntimeError(
            f"Seed routing file {seed_file.destination} has an invalid project-owned block"
        )

    rendered = (
        seed_text[: seed_match.start("body")]
        + existing_match.group("body")
        + seed_text[seed_match.end("body") :]
    )
    return rendered, None


def _copy_text_file(source: Path, destination: Path) -> None:
    write_text_file(destination, read_text_file(source))


def _ensure_backup_gitignore(target_root: Path) -> None:
    _ensure_gitignore_entry(target_root, BACKUP_IGNORE_ENTRY)


def _ensure_superpowers_sdd_gitignore(target_root: Path) -> bool:
    """Ignore disposable SDD output when its optional adapter is selected."""
    gitignore = target_root / ".gitignore"
    if gitignore.exists() and SUPERPOWERS_SDD_IGNORE_ENTRY in read_text_file(gitignore).splitlines():
        return False
    _ensure_gitignore_entry(target_root, SUPERPOWERS_SDD_IGNORE_ENTRY)
    return True


def _ensure_telemetry_gitignore(target_root: Path) -> bool:
    """Ignore the local retrieval/Task Packet telemetry files at init/update.

    Registered up front because Task Packet usage events are recorded only when
    the log is already ignored: writing ``.gitignore`` from inside a compile would
    change the working tree the packet measures.
    """
    from .attention import GITIGNORE_ENTRIES

    gitignore = target_root / ".gitignore"
    existing = read_text_file(gitignore).splitlines() if gitignore.exists() else []
    operational_entries = (
        *GITIGNORE_ENTRIES,
        SESSION_CHECKPOINT_IGNORE_ENTRY,
        HOOK_IMPORT_WARNING_IGNORE_ENTRY,
    )
    missing = [entry for entry in operational_entries if entry not in existing]
    for entry in missing:
        _ensure_gitignore_entry(target_root, entry)
    return bool(missing)


# Session memory and active reflection ledgers are append-only records that
# share line-identical scaffolding, so Git's line-based three-way merge can
# splice one entry into another without a conflict. `-merge` makes concurrent
# edits conflict wholesale, leaving the structural fuse (`session merge-branch`,
# `session open-pr`) as the only way through. Projects never received this
# protection before (Gagiste field issue MSI-003), only Memory Seed itself.
MANAGED_GITATTRIBUTES_BEGIN = "# >>> memory-seed managed merge rules (do not edit inside this block) >>>"
MANAGED_GITATTRIBUTES_END = "# <<< memory-seed managed merge rules <<<"
MANAGED_GITATTRIBUTES_RULES = (
    ".memory-seed/sessions/** -merge",
    ".memory-seed/reflections/active/** -merge",
)


def _managed_gitattributes_block(newline: str) -> str:
    lines = [MANAGED_GITATTRIBUTES_BEGIN, *MANAGED_GITATTRIBUTES_RULES, MANAGED_GITATTRIBUTES_END]
    return newline.join(lines) + newline


# One representative path per protected tree, for asking Git which merge
# attribute actually applies after every rule and nested file is weighed.
_MANAGED_GITATTRIBUTES_PROBES = (
    ".memory-seed/sessions/2000-01/2000-01-01.md",
    ".memory-seed/reflections/active/probe.md",
)


def _effective_merge_unset(target_root: Path) -> bool | None:
    """True when Git resolves `merge: unset` for every protected tree, False
    when a later or nested rule overrides it, None outside a Git checkout."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(target_root), "check-attr", "merge", "--", *_MANAGED_GITATTRIBUTES_PROBES],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    values = [line.rsplit(":", 1)[-1].strip() for line in proc.stdout.splitlines() if line.strip()]
    return len(values) == len(_MANAGED_GITATTRIBUTES_PROBES) and all(value == "unset" for value in values)


def _read_gitattributes(path: Path) -> str:
    # surrogateescape round-trips any foreign bytes, valid UTF-8 or not.
    return path.read_bytes().decode("utf-8", errors="surrogateescape") if path.is_file() else ""


def _managed_gitattributes_state(target_root: Path) -> str:
    """Return 'current', 'missing', 'stale' or 'overridden'. The rules count
    wherever they appear, but only if Git still resolves them as effective."""
    path = target_root / ".gitattributes"
    if not path.is_file():
        return "missing"
    lines = [line.strip() for line in _read_gitattributes(path).splitlines()]
    if not all(rule in lines for rule in MANAGED_GITATTRIBUTES_RULES):
        return "stale" if MANAGED_GITATTRIBUTES_BEGIN in lines else "missing"
    if _effective_merge_unset(target_root) is False:
        return "overridden"
    return "current"


def _ensure_managed_gitattributes(target_root: Path) -> bool:
    """Add or refresh the managed merge rules, leaving every byte outside the
    managed block (including its line endings and any non-UTF-8 bytes)
    untouched. An overridden block is moved to the end of the file, where it
    outranks earlier rules in the same file."""
    state = _managed_gitattributes_state(target_root)
    if state == "current":
        return False
    path = target_root / ".gitattributes"
    raw = _read_gitattributes(path)
    newline = "\r\n" if "\r\n" in raw else "\n"
    block = _managed_gitattributes_block(newline)
    original = raw
    start = raw.find(MANAGED_GITATTRIBUTES_BEGIN)
    end = raw.find(MANAGED_GITATTRIBUTES_END, start + 1) if start >= 0 else -1
    if start >= 0 and end >= 0:
        stop = end + len(MANAGED_GITATTRIBUTES_END)
        if raw.startswith(newline, stop):
            stop += len(newline)
        raw = raw[:start] + raw[stop:]
        if state != "overridden":
            # Refresh in place: same position, current rules. If a later rule
            # still wins, the overridden pass below moves the block to the end.
            updated = raw[:start] + block + raw[start:]
            path.write_bytes(updated.encode("utf-8", errors="surrogateescape"))
            if _managed_gitattributes_state(target_root) == "overridden":
                _ensure_managed_gitattributes(target_root)
            return True
    prefix = raw
    if prefix and not prefix.endswith(("\n", "\r\n")):
        prefix += newline
    if prefix and not prefix.endswith(newline * 2):
        prefix += newline
    updated = prefix + block
    if updated == original:
        # Already last in this file, so the override comes from a nested
        # .gitattributes that only the project owner can change; doctor says so.
        return False
    path.write_bytes(updated.encode("utf-8", errors="surrogateescape"))
    return True


def _ensure_gitignore_entry(target_root: Path, entry: str) -> None:
    gitignore = target_root / ".gitignore"
    if gitignore.exists():
        content = read_text_file(gitignore)
    else:
        content = ""

    lines = content.splitlines()
    if entry in lines:
        return

    prefix = content
    if prefix and not prefix.endswith(("\n", "\r\n")):
        prefix += "\n"
    write_text_file(gitignore, prefix + entry + "\n")
