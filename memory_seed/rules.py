"""Business rules register: ``.memory-seed/rules/``.

A rule says what the product does; an ADR says how the system does it
(docs/3_Spec/business-rules-contract.md). The register is project-owned
Markdown, one ``### BR-nnn`` entry per rule. Nothing here keeps a second
history: a change of meaning is a new ID, and the old entry stays.
"""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .core import (
    LEGACY_MEMORY_DIR_NAME,
    _project_config_path,
    _replace_top_level_block,
    resolve_runtime,
)
from .text_files import normalize_text

RULES_DIR_NAME = "rules"
INDEX_START = "<!-- memory-seed-rules-index:start -->"
INDEX_END = "<!-- memory-seed-rules-index:end -->"
REQUIRED_FIELDS = ("Rule", "Source", "Owner", "Status")
# Written by the commands below, never accepted as free text from a caller.
RULE_ID_RE = re.compile(r"^BR-\d{3,}$")
_HEADING_RE = re.compile(r"^###\s+(BR-\S+)\s*(?:-|—|:)?\s*(.*?)\s*(?:\{#([^}]*)\})?\s*$")
_ANCHOR_LINE_RE = re.compile(r'^<a id="(br-\d+)"></a>\s*$')
_FIELD_RE = re.compile(r"^- \*\*([^*]+?):\*\*\s*(.*)$")
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9])[Bb][Rr][-_]?(\d{3,})(?!\d)")
_STATUS_RE = re.compile(r"^(proposed|confirmed|withdrawn|replaced by (BR-\d{3,}))$")
_UNNAMED_SOURCE_RE = re.compile(r"no recorded (?:decision )?source|^(?:none|unknown|tbd)?\.?$", re.IGNORECASE)
_TARGET = r"(?:<[^<>\n]*>|(?:[^()\s]|\([^()\s]*\))+)"
_TITLE = r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)))?"""
# An inline link or a reference definition; group 2 is the target.
_LINK_RE = re.compile(
    rf"(\]\((?={_TARGET}{_TITLE}[ \t]*\))|^[ \t]{{0,3}}\[(?!\^)[^\]\n]+\]:[ \t]+)({_TARGET})({_TITLE}[ \t]*\)?)",
    re.MULTILINE,
)
_TITLE_LINE_RES = (
    re.compile(r"^\s*(?:Feature|Rule|Scenario|Scenario Outline|Scenario Template|Example):"),
    re.compile(r"^\s*@\S"),
    re.compile(r"^\s*(?:async\s+)?def\s+test\w*"),
    re.compile(r"^\s*class\s+Test\w*"),
    re.compile(r"""^\s*(?:test|it|describe)(?:\.\w+)*\s*\(\s*['"`]"""),
)
# Code up to a trailing comment; a "#" or "//" inside a string stays.
_CODE_RE = re.compile(r"""^(?:[^'"`#/]|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`|/(?![/*]))*""")
_C_STYLE_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".java", ".cs", ".go", ".kt", ".swift", ".rs", ".php", ".c", ".cpp"}
# Strings and line comments are kept (group 1); block comments are blanked.
_BLOCK_COMMENT_RE = re.compile(
    r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`|//[^\n]*)|/\*.*?\*/""", re.DOTALL
)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
_BRIEF_LINE_RE = re.compile(r"^\s*(?:[-*]\s+)?(?:\*\*)?Rules(?::\*\*|\*\*:|:)\s*(.*)$", re.IGNORECASE)
_SKIP_DIRS = {"node_modules", ".git", "__pycache__", "dist", "build", ".venv"}
_MAX_TEST_FILE_BYTES = 1_000_000


README_TEMPLATE = f"""# Business rules

What this product promises the people who use it. Each rule has one ID, `BR-nnn`, never reused.
A rule says **what** the product does; an ADR in `../decisions/` says **how** the system does it and
cites the rule ID instead of restating it.

- A confirmed rule prevails over a task brief.
- A conflict between a rule and an ADR is not resolved by rank: flag it to the user and hold the
  work that depends on it.
- An unwritten rule is logged as `proposed`. Its owner or the user confirms it, never the proposer.
- A change of meaning takes a new ID; the old entry stays, marked `replaced by BR-nnn`.
- A brief names the rules it touches on a `Rules:` line (IDs, or `none`).

Commands: `memory-seed rules propose | confirm | replace | withdraw | check | trace`.

## Index

{INDEX_START}
{INDEX_END}
"""


def _scan_fences(lines: Sequence[str]) -> tuple[list[bool], bool]:
    """Which lines belong to a code fence, and whether one is left open."""
    mask: list[bool] = []
    opener = ""
    for line in lines:
        found = _FENCE_RE.match(line)
        if not opener:
            if found and not (found.group(1)[0] == "`" and "`" in found.group(2)):
                opener = found.group(1)
            mask.append(bool(opener))
            continue
        mask.append(True)
        if found and found.group(1).startswith(opener) and not found.group(2).strip():
            opener = ""
    return mask, bool(opener)


def _fenced_lines(lines: Sequence[str]) -> list[bool]:
    return _scan_fences(lines)[0]


def _mask_code(text: str) -> str:
    """Blank fenced blocks and inline code, keeping every character position."""
    lines = text.splitlines(keepends=True)
    masked = []
    for line, fenced in zip(lines, _fenced_lines(lines)):
        body = line.rstrip("\r\n")
        if fenced:
            body = " " * len(body)
        else:
            body = re.sub(r"`[^`]*`", lambda found: " " * len(found.group()), body)
        masked.append(body + line[len(line.rstrip("\r\n")):])
    return "".join(masked)


def _links(text: str) -> Iterator[re.Match[str]]:
    """Live links and reference definitions; examples in code are not links."""
    masked = _mask_code(text)
    for found in _LINK_RE.finditer(masked):
        match = _LINK_RE.match(text, found.start())
        if match:
            yield match


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    path: Path
    line: int
    fields: Mapping[str, str]
    anchors: tuple[str, ...] = ()
    repeated: tuple[str, ...] = ()

    @property
    def number(self) -> int:
        return int(self.id[3:])

    @property
    def status(self) -> str:
        raw = self.fields.get("Status", "")
        # "replaced by [BR-049](file.md#br-049)" reads as "replaced by BR-049".
        return re.sub(r"\[(BR-\d+)\]\([^)]*\)", r"\1", raw).strip().rstrip(".")

    @property
    def successor(self) -> str | None:
        match = _STATUS_RE.match(self.status)
        return match.group(2) if match else None


@dataclass
class RulesReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def rules_dir(cwd: str | Path = ".") -> Path:
    return resolve_runtime(cwd).memory_dir / RULES_DIR_NAME


def has_register(cwd: str | Path = ".") -> bool:
    directory = rules_dir(cwd)
    return directory.is_dir() and any(directory.glob("*.md"))


def parse_rules_text(text: str, path: Path) -> list[Rule]:
    rules: list[Rule] = []
    current: dict[str, Any] | None = None
    pending_anchor: str | None = None
    last_field: str | None = None
    lines = text.splitlines()
    fenced = _fenced_lines(lines)

    def close() -> None:
        if current is not None:
            rules.append(Rule(current["id"], current["title"], path, current["line"],
                              current["fields"], tuple(current["anchors"]),
                              tuple(current["repeated"])))

    for number, line in enumerate(lines, start=1):
        if fenced[number - 1]:
            last_field = None
            continue
        anchor = _ANCHOR_LINE_RE.match(line)
        if anchor:
            close()
            current, pending_anchor = None, anchor.group(1)
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            close()
            anchors = [value for value in (pending_anchor, heading.group(3)) if value]
            current = {"id": heading.group(1), "title": heading.group(2), "line": number,
                       "fields": {}, "anchors": anchors, "repeated": []}
            pending_anchor, last_field = None, None
            continue
        if line.startswith("#"):
            close()
            current, pending_anchor = None, None
            continue
        if current is None:
            continue
        match = _FIELD_RE.match(line)
        if match:
            last_field = match.group(1).strip()
            if last_field in current["fields"]:
                current["repeated"].append(last_field)
            current["fields"][last_field] = match.group(2).strip()
        elif last_field and line.startswith("  ") and line.strip():
            current["fields"][last_field] += "\n" + line.strip()
        elif not line.strip():
            last_field = None
    close()
    return rules


def _rule_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.md")) if directory.is_dir() else []


def load_rules(cwd: str | Path = ".") -> list[Rule]:
    rules: list[Rule] = []
    for path in _rule_files(rules_dir(cwd)):
        rules.extend(parse_rules_text(path.read_text(encoding="utf-8-sig"), path))
    return sorted(rules, key=lambda rule: (rule.number if RULE_ID_RE.match(rule.id) else 0, rule.path.name))


def find_rule(cwd: str | Path, rule_id: str) -> Rule | None:
    return next((rule for rule in load_rules(cwd) if rule.id == rule_id), None)


def rule_to_dict(rule: Rule, cwd: str | Path = ".") -> dict[str, Any]:
    root = resolve_runtime(cwd).workspace_root
    return {
        "id": rule.id,
        "title": rule.title,
        "status": rule.status,
        "path": _relative(rule.path, root),
        "line": rule.line,
        "fields": dict(rule.fields),
    }


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def duplicate_id_issues(cwd: str | Path = ".") -> list[str]:
    root = resolve_runtime(cwd).workspace_root
    seen: dict[str, str] = {}
    issues: list[str] = []
    for rule in load_rules(cwd):
        where = f"{_relative(rule.path, root)}:{rule.line}"
        if rule.id in seen:
            issues.append(f"{rule.id} is defined twice: {seen[rule.id]} and {where}; renumber the later rule")
        seen.setdefault(rule.id, where)
    return issues


def _local_link_target(source: Path, target: str) -> Path | None:
    target = target.removeprefix("<").removesuffix(">")
    if target.startswith("#") or re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):
        return None
    path_text = target.partition("#")[0]
    return Path(os.path.normpath(source.parent / path_text.replace("%20", " "))) if path_text else None


def check_rules(cwd: str | Path = ".", *, base: str | None = None) -> RulesReport:
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root
    directory = runtime.memory_dir / RULES_DIR_NAME
    report = RulesReport()
    if not directory.is_dir():
        report.errors.append("no business rules register; create one with `memory-seed rules init`")
        return report

    rules = load_rules(cwd)
    by_id = {rule.id: rule for rule in rules}
    report.errors.extend(duplicate_id_issues(cwd))
    _check_entries(rules, by_id, root, report)
    for path in _rule_files(directory):
        if _scan_fences(path.read_text(encoding="utf-8-sig").splitlines())[1]:
            report.errors.append(f"{_relative(path, root)}: a code block is never closed")

    for path in _rule_files(directory):
        for match in _links(path.read_text(encoding="utf-8-sig")):
            target = _local_link_target(path, match.group(2))
            if target is not None and not target.exists():
                report.errors.append(f"{_relative(path, root)}: broken link {match.group(2)}")

    _check_adr_references(runtime.memory_dir, root, by_id, report)
    if index_is_stale(cwd):
        report.warnings.append("rule index is stale; run `memory-seed rules index`")
    if _index_markers_broken(cwd):
        report.warnings.append("README index markers are incomplete or out of order; the index is not written")
    if base is not None:
        _check_against_base(root, directory, base, by_id, report)
    return report


def _check_entries(rules: Sequence[Rule], by_id: Mapping[str, Rule], root: Path, report: RulesReport) -> None:
    for rule in rules:
        where = f"{rule.id} ({_relative(rule.path, root)}:{rule.line})"
        if not RULE_ID_RE.match(rule.id):
            report.errors.append(f"{where}: ID must be BR- followed by at least three digits")
            continue
        for anchor in rule.anchors:
            if anchor != rule.id.lower():
                report.errors.append(f"{where}: anchor '{anchor}' does not match the ID")
        for name in rule.repeated:
            report.errors.append(f"{where}: field {name} appears twice")
        for name in REQUIRED_FIELDS:
            if not rule.fields.get(name):
                report.errors.append(f"{where}: missing field {name}")
        status = rule.fields.get("Status")
        if status and not _STATUS_RE.match(rule.status):
            report.errors.append(
                f"{where}: status '{rule.status}' must be proposed, confirmed, withdrawn or 'replaced by BR-nnn'"
            )
        successor = rule.successor
        if successor:
            chain = {rule.id}
            while successor:
                if successor not in by_id:
                    report.errors.append(f"{where}: replacement {successor} does not exist")
                    break
                if successor in chain:
                    report.errors.append(f"{where}: replacements form a loop")
                    break
                chain.add(successor)
                successor = by_id[successor].successor
        source = rule.fields.get("Source", "")
        if rule.status == "confirmed" and source and _UNNAMED_SOURCE_RE.search(source):
            report.warnings.append(f"{where}: confirmed without a named source")


def _check_adr_references(memory_dir: Path, root: Path, by_id: Mapping[str, Rule], report: RulesReport) -> None:
    prefix = _relative(memory_dir / RULES_DIR_NAME, root) + "/"
    for path in sorted((memory_dir / "decisions").glob("*.md")):
        text = path.read_text(encoding="utf-8-sig")
        for ref in re.findall(r'"replacement_ref"\s*:\s*"([^"]+)"', text):
            file_part, _, anchor = ref.partition("#")
            file_part = posixpath.normpath(file_part.replace("\\", "/"))
            if not (file_part.casefold().startswith(prefix.casefold()) and anchor):
                continue
            rule = by_id.get(anchor.upper())
            if rule is None or os.path.normcase(_relative(rule.path, root)) != os.path.normcase(file_part):
                report.errors.append(f"{_relative(path, root)}: replacement_ref names an unknown rule anchor {file_part}#{anchor}")
        unknown = sorted({f"BR-{number}" for number in re.findall(r"\bBR-(\d{3,})\b", text)} - set(by_id))
        if unknown:
            report.warnings.append(f"{_relative(path, root)}: cites unknown rules {', '.join(unknown)}")


def _git(root: Path, *args: str) -> tuple[int, str]:
    completed = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    return completed.returncode, completed.stdout if completed.returncode == 0 else completed.stderr


def _check_against_base(
    root: Path, directory: Path, base: str, by_id: Mapping[str, Rule], report: RulesReport
) -> None:
    code, top = _git(root, "rev-parse", "--show-toplevel")
    if code != 0:
        report.errors.append("--base requires a Git repository")
        return
    git_root = Path(top.strip())
    if base.startswith("-") or _git(git_root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")[0] != 0:
        report.errors.append(f"--base does not name a commit: {base}")
        return
    prefix = _relative(directory, git_root)
    _, listing = _git(git_root, "ls-tree", "-r", "--name-only", base, "--", prefix)
    for name in listing.splitlines():
        if not name.endswith(".md") or Path(name).parent.as_posix() != prefix:
            continue
        _, text = _git(git_root, "show", f"{base}:{name}")
        for old in parse_rules_text(text.lstrip("﻿"), git_root / name):
            new = by_id.get(old.id)
            if new is None:
                report.errors.append(f"{old.id} existed at {base} and was removed; an ID is never removed or reused")
            elif old.status != "proposed" and new.fields.get("Rule") != old.fields.get("Rule"):
                report.warnings.append(
                    f"{old.id}: rule text changed since {base}; a change of meaning needs a new ID"
                )


# --- index -----------------------------------------------------------------


def render_index(cwd: str | Path = ".") -> str:
    directory = rules_dir(cwd)
    rules = load_rules(cwd)
    counts = {
        label: sum(1 for rule in rules if rule.status.startswith(label))
        for label in ("confirmed", "proposed", "replaced", "withdrawn")
    }
    summary = ", ".join(f"{count} {label}" for label, count in counts.items())
    lines = [f"{len(rules)} rules: {summary}.", "", "| ID | Title | File | Status |", "|---|---|---|---|"]
    for rule in rules:
        name = rule.path.relative_to(directory).as_posix()
        title = rule.title.replace("|", "\\|")
        lines.append(f"| [{rule.id}]({name}#{rule.id.lower()}) | {title} | {name} | {rule.status} |")
    return "\n".join(lines)


def _split_index(text: str) -> tuple[str, str] | None:
    """The text around the generated block, only when exactly one pair marks it."""
    lines = text.splitlines(keepends=True)
    fenced = _fenced_lines(lines)
    starts, ends = (
        [i for i, line in enumerate(lines) if not fenced[i] and line.rstrip() == marker]
        for marker in (INDEX_START, INDEX_END)
    )
    if len(starts) != 1 or len(ends) != 1 or starts[0] > ends[0]:
        return None
    # The newline after the end marker stays with what follows it.
    closing = lines[ends[0]]
    return "".join(lines[: starts[0]]), closing[len(closing.rstrip()):] + "".join(lines[ends[0] + 1:])


def _indexed_readme(cwd: str | Path) -> tuple[Path, str, str] | None:
    readme = rules_dir(cwd) / "README.md"
    if not readme.is_file():
        return None
    text = readme.read_text(encoding="utf-8-sig")
    parts = _split_index(text)
    if parts is None:
        return None
    before, after = parts
    return readme, text, f"{before}{INDEX_START}\n{render_index(cwd)}\n{INDEX_END}{after}"


def _index_markers_broken(cwd: str | Path) -> bool:
    readme = rules_dir(cwd) / "README.md"
    if not readme.is_file():
        return False
    text = readme.read_text(encoding="utf-8-sig")
    return (INDEX_START in text or INDEX_END in text) and _indexed_readme(cwd) is None


def index_is_stale(cwd: str | Path = ".") -> bool:
    found = _indexed_readme(cwd)
    return found is not None and found[1] != found[2]


def write_index(cwd: str | Path = ".") -> bool:
    """Refresh the generated block; returns False when the README has none."""
    directory = rules_dir(cwd)
    if not directory.is_dir():
        return False
    with _write_lock(directory):
        return _refresh_index(cwd)


def _refresh_index(cwd: str | Path) -> bool:
    """``write_index`` for a caller that already holds the lock."""
    found = _indexed_readme(cwd)
    if found is None:
        return False
    if found[1] != found[2]:
        _save(found[0], found[2])
    return True


# --- project setup ---------------------------------------------------------


def _config_block(root: Path) -> str:
    path = _project_config_path(root)
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    match = re.search(r"^business_rules:[ \t]*\n((?:[ \t]+.*\n?|[ \t]*\n)*)", text, re.MULTILINE)
    return match.group(1) if match else ""


def _record_opt_in(root: Path) -> None:
    path = _project_config_path(root)
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    if re.search(r"^business_rules\s*:", text, re.MULTILINE):
        return
    if not text.strip():
        text = f"schema_version: 1\nproject_id: {root.name}\n"
    block = "business_rules:\n  enabled: true\n  tests:\n    - tests"
    _save(path, _replace_top_level_block(text, "business_rules", block))


def test_paths(cwd: str | Path = ".") -> list[str]:
    block = _config_block(resolve_runtime(cwd).workspace_root)
    match = re.search(r"^[ \t]+tests:[ \t]*\n((?:[ \t]+-[ \t]+.*\n?)+)", block, re.MULTILINE)
    if not match:
        return ["tests"]
    return [item.strip().strip("\"'") for item in re.findall(r"-[ \t]+(.*)", match.group(1))]


_LEGACY_MESSAGE = f"this project still uses {LEGACY_MEMORY_DIR_NAME}/; run `memory-seed update` before adding rules"


def init_register(cwd: str | Path = ".") -> list[str]:
    runtime = resolve_runtime(cwd)
    if runtime.memory_dir.name == LEGACY_MEMORY_DIR_NAME:
        raise ValueError(_LEGACY_MESSAGE)
    directory = runtime.memory_dir / RULES_DIR_NAME
    created: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    readme = directory / "README.md"
    with _write_lock(directory):
        if not readme.exists():
            _save(readme, README_TEMPLATE)
            _refresh_index(cwd)
            created.append(_relative(readme, runtime.workspace_root))
    _record_opt_in(runtime.workspace_root)
    return created


@dataclass
class AdoptResult:
    moved: list[str] = field(default_factory=list)
    inbound: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def adopt_register(cwd: str | Path, source: str, *, dry_run: bool = False) -> AdoptResult:
    """Move an existing Markdown register into ``.memory-seed/rules/``.

    Relative links inside the moved files are rewritten. Links elsewhere that
    point at the old folder are listed, not edited.
    """
    preview = _adopt(cwd, source, dry_run=True)
    if dry_run or preview.issues:
        return preview
    directory = rules_dir(cwd)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with _write_lock(directory):
            return _adopt(cwd, source, dry_run=False)
    except TimeoutError as exc:
        return AdoptResult(issues=[str(exc)])


def _adopt(cwd: str | Path, source: str, *, dry_run: bool) -> AdoptResult:
    runtime = resolve_runtime(cwd)
    root = runtime.workspace_root.resolve()
    directory = root / runtime.memory_dir.name / RULES_DIR_NAME
    result = AdoptResult()
    if runtime.memory_dir.name == LEGACY_MEMORY_DIR_NAME:
        result.issues.append(_LEGACY_MESSAGE)
        return result
    origin = (root / source).resolve()
    if not origin.is_relative_to(root) or not origin.is_dir() or origin == directory:
        result.issues.append(f"source must be a folder inside the project: {source}")
        return result
    files = sorted(origin.glob("*.md"))
    if not any(parse_rules_text(path.read_text(encoding="utf-8-sig"), path) for path in files):
        result.issues.append(f"no '### BR-nnn' entries found in {source}")
        return result
    if load_rules(cwd):
        result.issues.append("the register already has rules; adopt only fills an empty register")
        return result
    clashes = [
        path.name for path in files
        if (directory / path.name).exists()
        and not (path.name == "README.md" and _is_template(directory / path.name))
    ]
    if clashes:
        result.issues.append(f"already present in the register: {', '.join(clashes)}")
        return result

    moving = {path: directory / path.name for path in files}
    originals = {path: path.read_bytes() for path in files}
    left_over = [f"{path.name}.adopting" for path in files if path.with_name(f"{path.name}.adopting").exists()]
    if left_over:
        result.issues.append(f"left by an interrupted move, check them first: {', '.join(left_over)}")
        return result

    def rewrite(old: Path, new: Path, text: str) -> str:
        def swap(match: re.Match[str]) -> str:
            raw = match.group(2).removeprefix("<").removesuffix(">")
            target = _local_link_target(old, raw)
            if target is None:
                return match.group(0)
            target = directory if target == origin else moving.get(target, target)
            relative = Path(os.path.relpath(target, new.parent)).as_posix().replace(" ", "%20")
            _, hash_mark, anchor = raw.partition("#")
            link = f"{relative}{hash_mark}{anchor}"
            if match.group(2).startswith("<"):
                link = f"<{link}>"
            return f"{match.group(1)}{link}{match.group(3)}"

        pieces, last = [], 0
        for match in _links(text):
            pieces += [text[last:match.start()], swap(match)]
            last = match.end()
        return "".join([*pieces, text[last:]])

    rewritten = {
        new: rewrite(old, new, originals[old].decode("utf-8-sig").replace("\r\n", "\n"))
        for old, new in moving.items()
    }
    result.issues = _adopt_issues(rewritten, moving, root, runtime.memory_dir)
    if result.issues:
        return result
    result.moved = [f"{_relative(old, root)} -> {_relative(new, root)}" for old, new in moving.items()]
    result.inbound = _inbound_files(root, origin, moving)
    if dry_run:
        return result

    directory.mkdir(parents=True, exist_ok=True)
    result.issues = _move_files(originals, moving, rewritten)
    if result.issues:
        result.moved = []
        return result
    if not any(origin.iterdir()):
        origin.rmdir()
    _record_opt_in(root)
    return result


def _save(path: Path, content: str) -> None:
    _replace_bytes(path, normalize_text(content).encode("utf-8"))


def _replace_bytes(path: Path, data: bytes) -> None:
    """Write beside the file and swap it in, so a failed write leaves the old one."""
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if target.exists():
            os.chmod(temporary, target.stat().st_mode)
        for attempt in range(50):
            try:
                os.replace(temporary, target)
                break
            except PermissionError:
                # Windows refuses the swap while another process is reading the file.
                if attempt == 49:
                    raise
                time.sleep(0.02)
    finally:
        temporary.unlink(missing_ok=True)


def _move_files(
    originals: Mapping[Path, bytes], moving: Mapping[Path, Path], rewritten: Mapping[Path, str]
) -> list[str]:
    claimed: dict[Path, Path] = {}
    previous: dict[Path, bytes | None] = {}
    done = False
    try:
        for old in moving:
            claim = old.with_name(f"{old.name}.adopting")
            os.replace(old, claim)
            claimed[old] = claim
        changed = [old.name for old, claim in claimed.items() if claim.read_bytes() != originals[old]]
        if changed:
            return [f"changed during the move, run it again: {', '.join(changed)}"]
        for new, text in rewritten.items():
            previous[new] = new.read_bytes() if new.is_file() else None
            _save(new, text)
        done = True
    finally:
        if not done:
            for new, content in previous.items():
                if content is None:
                    new.unlink(missing_ok=True)
                else:
                    _replace_bytes(new, content)
        for old, claim in claimed.items():
            if done:
                claim.unlink()
            elif not old.exists():
                os.replace(claim, old)
    return []


def _is_template(readme: Path) -> bool:
    """A README nobody has written in; only the generated index may differ."""
    def bare(text: str) -> str:
        parts = _split_index(text)
        return text if parts is None else "".join(parts).strip()

    return bare(readme.read_text(encoding="utf-8-sig")) == bare(README_TEMPLATE)


def _adopt_issues(
    rewritten: Mapping[Path, str], moving: Mapping[Path, Path], root: Path, memory_dir: Path
) -> list[str]:
    """What the register check would report as an error, found before anything moves."""
    parsed = [rule for new, text in rewritten.items() for rule in parse_rules_text(text, new)]
    by_id: dict[str, Rule] = {}
    report = RulesReport()
    for rule in parsed:
        if rule.id in by_id:
            report.errors.append(f"{rule.id} is defined twice")
        by_id[rule.id] = rule
    _check_entries(parsed, by_id, root, report)
    _check_adr_references(memory_dir, root, by_id, report)
    for new, text in rewritten.items():
        for match in _links(text):
            target = _local_link_target(new, match.group(2))
            if target is None or target in rewritten or target == new.parent:
                continue
            if target in moving or not target.exists():
                report.errors.append(f"{new.name}: broken link {match.group(2)}")
    return report.errors


def _inbound_files(root: Path, origin: Path, moving: Mapping[Path, Path]) -> list[str]:
    """Files that name the old folder, or link into it relatively."""
    found: set[str] = set()
    code, listing = _git(root, "grep", "-I", "-l", "-F", "--", _relative(origin, root))
    if code == 0:
        found.update(listing.splitlines())
    code, listing = _git(root, "ls-files", "-z", "--", "*.md")
    for name in listing.split("\0") if code == 0 else []:
        path = root / name
        if not name or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for match in _links(text):
            target = _local_link_target(path, match.group(2))
            if target == origin or target in moving:
                found.add(name)
    return sorted(name for name in found if (root / name).resolve() not in moving)


# --- writes ----------------------------------------------------------------


@dataclass
class RuleWrite:
    ok: bool
    rule_id: str = ""
    path: str = ""
    issues: list[str] = field(default_factory=list)


def _clean(value: str | None) -> str:
    # One field is one line: a newline could otherwise forge a field or a rule.
    return " ".join((value or "").split())


@contextmanager
def _write_lock(directory: Path) -> Iterator[None]:
    """One writer at a time, so two commands cannot take one ID or drop an entry."""
    lock = directory / ".lock"
    deadline = time.monotonic() + 10
    while True:
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except (FileExistsError, PermissionError):
            if time.monotonic() > deadline:
                raise TimeoutError(f"another rules command holds {lock}; delete it if none is running")
            time.sleep(0.05)
    try:
        yield
    finally:
        os.close(handle)
        lock.unlink(missing_ok=True)


def propose_rule(
    cwd: str | Path,
    *,
    area: str,
    title: str,
    rule: str,
    source: str,
    owner: str,
    by: str,
    stories: str = "",
    scenarios: str = "",
) -> RuleWrite:
    directory = rules_dir(cwd)
    if not has_register(cwd):
        return RuleWrite(False, issues=["no business rules register; create one with `memory-seed rules init`"])
    values = {name: _clean(value) for name, value in
              (("title", title), ("rule", rule), ("source", source), ("owner", owner), ("by", by))}
    missing = [name for name, value in values.items() if not value]
    if missing:
        return RuleWrite(False, issues=[f"{name} is required" for name in missing])
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", area) or area == "readme":
        return RuleWrite(False, issues=["area must be a lowercase file name such as 'visits'"])
    try:
        with _write_lock(directory):
            return _append_proposal(cwd, directory, area, values, stories, scenarios)
    except TimeoutError as exc:
        return RuleWrite(False, issues=[str(exc)])


def _append_proposal(
    cwd: str | Path, directory: Path, area: str, values: Mapping[str, str], stories: str, scenarios: str
) -> RuleWrite:
    number = max((item.number for item in load_rules(cwd) if RULE_ID_RE.match(item.id)), default=0) + 1
    rule_id = f"BR-{number:03d}"
    path = directory / f"{area}.md"
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else f"# {area.replace('-', ' ').capitalize()}\n"
    entry = [
        f'<a id="{rule_id.lower()}"></a>',
        "",
        f"### {rule_id} - {values['title']} {{#{rule_id.lower()}}}",
        "",
        f"- **Rule:** {values['rule']}",
        f"- **Source:** {values['source']}",
        f"- **Owner:** {values['owner']}",
        "- **Status:** proposed",
        f"- **Proposed by:** {values['by']}",
    ]
    for label, value in (("Stories", stories), ("Scenarios", scenarios)):
        if _clean(value):
            entry.append(f"- **{label}:** {_clean(value)}")
    updated = text.rstrip("\n") + "\n\n" + "\n".join(entry) + "\n"
    if not any(item.id == rule_id for item in parse_rules_text(updated, path)):
        return RuleWrite(False, issues=[f"{path.name} has a code block that is never closed; close it first"])
    _save(path, updated)
    _refresh_index(cwd)
    return RuleWrite(True, rule_id, _relative(path, resolve_runtime(cwd).workspace_root))


def _decision_issues(cwd: str | Path, decision: str) -> list[str]:
    from .adr import DECISION_REF_RE, _entry_decisions

    match = DECISION_REF_RE.match(decision)
    if not match:
        return ["decision must be a session decision reference such as mse_<id>:d1"]
    entries, ordinals = _entry_decisions(cwd)
    if match.group(1) not in entries or f"d{match.group(2)}" not in ordinals.get(match.group(1), set()):
        return [f"decision {decision} is not recorded in the session logs"]
    return []


def _set_fields(rule: Rule, updates: Mapping[str, str]) -> bool:
    """Write the fields; False, writing nothing, when they would not be read back."""
    lines = rule.path.read_text(encoding="utf-8-sig").splitlines()
    start = rule.line  # index of the first line after the heading
    end, inside = start, _fenced_lines(lines[start:])
    while end < len(lines):
        if not inside[end - start] and (lines[end].startswith("#") or _ANCHOR_LINE_RE.match(lines[end])):
            break
        end += 1
    block = lines[start:end]
    for name, value in updates.items():
        line = f"- **{name}:** {value}"
        fenced = _fenced_lines(block)
        found = next((i for i, text in enumerate(block)
                      if not fenced[i] and (m := _FIELD_RE.match(text)) and m.group(1).strip() == name), None)
        if found is None:
            last = max((i for i, text in enumerate(block)
                        if not fenced[i] and text.startswith(("- **", "  "))), default=0)
            block.insert(last + 1, line)
            continue
        stop = found + 1
        while stop < len(block) and not fenced[stop] and block[stop].startswith("  ") and block[stop].strip():
            stop += 1
        block[found:stop] = [line]
    updated = "\n".join(lines[:start] + block + lines[end:]) + "\n"
    after = next((item for item in parse_rules_text(updated, rule.path) if item.id == rule.id), None)
    if after is None or any(after.fields.get(name, "").split("\n")[0] != value for name, value in updates.items()):
        return False
    _save(rule.path, updated)
    return True


def change_status(
    cwd: str | Path,
    *,
    action: str,
    rule_id: str,
    decision: str,
    by: str,
    source: str = "",
    successor: str = "",
    reason: str = "",
) -> RuleWrite:
    """``confirm``, ``replace`` or ``withdraw`` one rule, on a recorded decision."""
    directory = rules_dir(cwd)
    if not directory.is_dir():
        return RuleWrite(False, rule_id, issues=["no business rules register"])
    try:
        with _write_lock(directory):
            return _change_status(cwd, action, rule_id, decision, by, source, successor, reason)
    except TimeoutError as exc:
        return RuleWrite(False, rule_id, issues=[str(exc)])


def _change_status(
    cwd: str | Path, action: str, rule_id: str, decision: str, by: str, source: str, successor: str, reason: str
) -> RuleWrite:
    matches = [rule for rule in load_rules(cwd) if rule.id == rule_id]
    if len(matches) != 1:
        return RuleWrite(False, rule_id, issues=[f"{rule_id} must name exactly one rule (found {len(matches)})"])
    rule = matches[0]
    if rule.repeated:
        return RuleWrite(False, rule_id, issues=[f"{rule_id}: field {rule.repeated[0]} appears twice; fix it first"])
    by, source, reason = _clean(by), _clean(source), _clean(reason)
    issues = [] if by else ["by (who confirmed the change) is required"]
    issues.extend(_decision_issues(cwd, decision))
    updates: dict[str, str] = {}
    if action == "confirm":
        if rule.status != "proposed":
            issues.append(f"{rule_id} is '{rule.status}'; only a proposed rule can be confirmed")
        if by and by.casefold() == rule.fields.get("Proposed by", "").casefold():
            issues.append("the proposer cannot confirm the rule; its owner or the user does")
        if _UNNAMED_SOURCE_RE.search(source or rule.fields.get("Source", "")):
            issues.append("confirming needs a named source (person or meeting and date, or a decision)")
        updates = {"Status": "confirmed", "Confirmed": f"by {by}, `{decision}`"}
        if source:
            updates["Source"] = source
    elif action == "replace":
        target = find_rule(cwd, successor)
        if rule.status != "confirmed":
            issues.append(f"{rule_id} is '{rule.status}'; only a confirmed rule can be replaced")
        if target is None or target.id == rule.id or target.status != "confirmed":
            issues.append("the successor must be another confirmed rule")
        updates = {"Status": f"replaced by {successor}", "Changed": f"by {by}, `{decision}`"}
    elif action == "withdraw":
        if rule.status not in {"proposed", "confirmed"}:
            issues.append(f"{rule_id} is '{rule.status}' and cannot be withdrawn")
        if not reason:
            issues.append("a reason is required")
        updates = {"Status": "withdrawn", "Changed": f"by {by}, `{decision}`: {reason}"}
    else:
        issues.append(f"unknown action: {action}")
    if issues:
        return RuleWrite(False, rule_id, issues=issues)
    if not _set_fields(rule, updates):
        return RuleWrite(False, rule_id, issues=[f"{rule_id}: close its code blocks first"])
    _refresh_index(cwd)
    return RuleWrite(True, rule_id, _relative(rule.path, resolve_runtime(cwd).workspace_root))


# --- briefs and tests ------------------------------------------------------


def brief_rule_ids(text: str) -> list[str] | None:
    """IDs on the brief's ``Rules:`` lines; ``[]`` for ``none``; None when absent."""
    lines = text.splitlines()
    found: list[str] | None = None
    for index, line in enumerate(lines):
        match = _BRIEF_LINE_RE.match(line)
        if not match:
            continue
        value = match.group(1).strip()
        if not value:
            following = []
            for extra in lines[index + 1:]:
                if not re.match(r"^\s*[-*]\s+", extra):
                    break
                following.append(extra)
            value = " ".join(following)
        ids = re.findall(r"\bBR-\d{3,}\b", value)
        if ids or re.match(r"^none\b", value, re.IGNORECASE):
            found = list(dict.fromkeys([*(found or []), *ids]))
    return found


def rule_reference_issues(cwd: str | Path, ids: Iterable[str]) -> RulesReport:
    rules = load_rules(cwd)
    by_id = {rule.id: rule for rule in rules}
    report = RulesReport()
    for rule_id in ids:
        rule = by_id.get(rule_id)
        if sum(item.id == rule_id for item in rules) > 1:
            report.errors.append(f"{rule_id} is defined twice in the register")
        elif rule is not None and rule.repeated:
            report.errors.append(f"{rule_id} has field {rule.repeated[0]} twice; fix it first")
        elif rule is None:
            report.errors.append(f"{rule_id} is not in the register")
        elif rule.successor:
            report.errors.append(f"{rule_id} is replaced by {rule.successor}")
        elif rule.status == "withdrawn":
            report.errors.append(f"{rule_id} is withdrawn")
        elif rule.status != "confirmed":
            report.warnings.append(f"{rule_id} is {rule.status}, not confirmed")
    return report


def check_brief(cwd: str | Path, brief: str | Path) -> RulesReport:
    try:
        text = Path(brief).read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return RulesReport(errors=[f"cannot read brief: {exc}"])
    ids = brief_rule_ids(text)
    if ids is None:
        return RulesReport(errors=["brief has no 'Rules:' line naming rule IDs or 'none'"])
    return rule_reference_issues(cwd, ids)


def _walk_files(start: Path) -> Iterable[Path]:
    if start.is_file():
        yield start
        return
    for folder, names, files in os.walk(start):
        names[:] = sorted(name for name in names if name not in _SKIP_DIRS)
        for name in sorted(files):
            yield Path(folder) / name


def trace_rules(cwd: str | Path = ".", *, ids: Sequence[str] | None = None) -> dict[str, Any]:
    """Where each rule ID appears under the test paths.

    ``titles`` are lines that name a test or scenario; ``mentions`` is every
    other line. Neither says that a test passed.
    """
    root = resolve_runtime(cwd).workspace_root.resolve()
    wanted = set(ids) if ids else {rule.id for rule in load_rules(cwd) if rule.status == "confirmed"}
    found: dict[str, dict[str, list[str]]] = {rule_id: {"titles": [], "mentions": []} for rule_id in wanted}
    missing: list[str] = []
    for entry in test_paths(cwd):
        start = (root / entry).resolve()
        if not start.is_relative_to(root) or not start.exists():
            missing.append(entry)
            continue
        for path in _walk_files(start):
            try:
                if path.stat().st_size > _MAX_TEST_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                continue
            code = text
            if path.suffix in _C_STYLE_SUFFIXES:
                code = _BLOCK_COMMENT_RE.sub(
                    lambda found: found.group(1) or re.sub(r"[^\n]", " ", found.group()), text
                )
            for number, (line, live) in enumerate(zip(text.splitlines(), code.splitlines()), start=1):
                hits = {f"BR-{value}" for value in _MENTION_RE.findall(line)} & wanted
                if not hits:
                    continue
                is_title = any(pattern.match(live) for pattern in _TITLE_LINE_RES)
                named = live
                if is_title and path.suffix != ".feature":
                    named = _CODE_RE.match(live).group(0)
                in_title = {f"BR-{value}" for value in _MENTION_RE.findall(named)} if is_title else set()
                for rule_id in hits:
                    kind = "titles" if rule_id in in_title else "mentions"
                    found[rule_id][kind].append(f"{_relative(path, root)}:{number}")
    ordered = {rule_id: found[rule_id] for rule_id in sorted(found, key=lambda value: (len(value), value))}
    return {
        "rules": ordered,
        "without_test_title": [rule_id for rule_id, places in ordered.items() if not places["titles"]],
        "missing_test_paths": missing,
    }
