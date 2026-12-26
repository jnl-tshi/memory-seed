"""Build a Task Packet from an objective, a file list and a handoff type.

A draft is a small JSON file the orchestrator revises over a few rounds: each
round shows what would go in the packet, every open problem at once, and the
decisions that look connected but are not linked.  Measured binding fields and
defaulted dispatch fields are filled in here; the ordinary compiler stays the
final gate and is not loosened.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .reference_index import (
    INDEX_CAP,
    KINDS,
    decision_corpus,
    materialize_index,
    project_root,
    rank_adrs,
    rank_decisions,
    rank_rules,
    suggest_links,
)
from .packet_render import REVIEW_CRITERION
from .retrieval import RetrievalSpecResolutionError
from .retrieval_profiles import RetrievalProfileValidationError
from .task_packet import (
    TASK_DISPATCH_SCHEMA,
    TaskPacketValidationError,
    compile_task_packet,
    estimate_tokens,
)

DRAFT_SCHEMA = "memory-seed/task-draft"
HANDOFFS = ("implementation", "sdd", "review", "spawned-session", "other")
READ_ONLY_HANDOFFS = frozenset({"review", "other"})
PINNED_EVIDENCE = 3
_LIST_FIELDS = ("files", "checks", "include", "exclude", "forbidden", "non_goals")
_TEXT_FIELDS = ("objective", "handoff", "base_branch", "owner", "agent_type")
_REVIEW_CHECK = REVIEW_CRITERION


def new_draft() -> dict[str, Any]:
    return {
        "schema": DRAFT_SCHEMA,
        "version": 1,
        **{name: "" for name in _TEXT_FIELDS},
        **{name: [] for name in _LIST_FIELDS},
    }


def update_draft(draft: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    """Apply one round: text and file lists replace, choices accumulate."""
    if not isinstance(draft, Mapping):
        raise ValueError("a draft must be an object")
    for name, value in changes.items():
        if name in _LIST_FIELDS and value and not isinstance(value, (list, tuple)):
            raise ValueError(f"draft field {name} must be a list of text")
    unknown = sorted(set(changes) - set(_TEXT_FIELDS) - set(_LIST_FIELDS))
    if unknown:
        raise ValueError(f"unknown draft field(s): {', '.join(unknown)}")
    result = {**new_draft(), **draft}
    if result["schema"] != DRAFT_SCHEMA:
        raise ValueError(f"not a task draft: schema must be {DRAFT_SCHEMA!r}")
    for name in _TEXT_FIELDS:
        if not isinstance(result[name], str):
            raise ValueError(f"draft field {name} must be text")
    for name in _LIST_FIELDS:
        if not isinstance(result[name], list) or not all(isinstance(item, str) for item in result[name]):
            raise ValueError(f"draft field {name} must be a list of text")
    for name, value in changes.items():
        if not value:
            continue
        if name in _TEXT_FIELDS:
            result[name] = str(value)
        elif name in {"files", "non_goals"}:
            result[name] = [str(item).replace("\\", "/") if name == "files" else str(item) for item in value]
        else:
            result[name] = list(dict.fromkeys([*result[name], *(str(item) for item in value)]))
            opposite = {"include": "exclude", "exclude": "include"}.get(name)
            if opposite:
                result[opposite] = [item for item in result[opposite] if item not in value]
    return result


def load_draft(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    if not target.exists():
        return new_draft()
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != DRAFT_SCHEMA:
        raise ValueError(f"not a task draft: {target}")
    return data


def save_draft(path: str | Path, draft: Mapping[str, Any]) -> None:
    Path(path).write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8", newline="\n")


def _git(root: Path, *args: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _problem(field: str, message: str, fix: str = "", code: str = "missing_input") -> dict[str, str]:
    return {"field": field, "code": code, "message": message, "fix": fix}


def _integration_artifact(root: Path) -> str:
    try:
        config = (root / ".memory-seed" / "project.yaml").read_text(encoding="utf-8")
    except OSError:
        return "branch"
    for line in config.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "integration_mode" and value.strip().strip("'\"") == "pr":
            return "pr"
    return "branch"


def _binding(root: Path, draft: Mapping[str, Any], writing: bool,
             problems: list[dict[str, str]]) -> dict[str, Any] | None:
    top = _git(root, "rev-parse", "--show-toplevel")
    if top is None:
        problems.append(_problem("binding", "the project is not a Git checkout", "run `git init` and commit"))
        return None
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    base = draft["base_branch"]
    if not base:
        candidates = ("main", "master", branch) if writing else (branch, "main", "master")
        base = next(
            (name for name in candidates
             if name and name != "HEAD" and _git(root, "show-ref", "--verify", f"refs/heads/{name}")),
            "",
        )
    sha = _git(root, "show-ref", "--verify", "--hash", f"refs/heads/{base}") if base else None
    if not sha:
        problems.append(_problem("base_branch", f"no local branch {base or '(none found)'}", "--base <branch>"))
        return None
    if writing:
        if branch == "HEAD":
            problems.append(_problem("binding", "HEAD is detached; a writing packet needs a branch",
                                     "git switch -c <branch>"))
        elif _git(root, "merge-base", "--is-ancestor", sha, "HEAD") is None:
            problems.append(_problem(
                "base_branch", f"{base} has moved past this checkout",
                f"merge {base} into {branch}, or pass --base <branch>", "binding_mismatch",
            ))
    return {
        "owner": draft["owner"] or "orchestrator",
        "agent_type": draft["agent_type"] or "agent",
        "base_branch": base,
        "base_sha": sha,
        "expected_directory": str(Path(top).resolve()),
        "integration_artifact": _integration_artifact(root) if writing else "handoff",
        **({"working_branch": branch, "worktree": str(Path(top).resolve())} if writing else {}),
    }


def _project_context(root: Path, draft: Mapping[str, Any]) -> dict[str, Any]:
    files = list(draft["files"])
    shown = ", ".join(files[:4]) + (f" and {len(files) - 4} more" if len(files) > 4 else "")
    handoff = draft["handoff"] or "other"
    context = {
        "project_type_and_purpose": (
            f"The '{root.name}' project, which keeps its decisions and working rules in .memory-seed/. "
            "Its purpose and structure are described in .memory-seed/index.md."
        ),
        "relevant_subsystem": f"The work centres on {shown or 'the files named in the objective'}."[:360],
        "task_fit": (
            f"This is a {handoff} handoff: the objective above states the change wanted, "
            "and the file list bounds where it applies."
        ),
        "downstream_use": "The orchestrator checks the result against the acceptance checks before using it.",
        "non_goals": list(draft["non_goals"]) or ["Do not widen the task beyond the objective and listed files."],
    }
    return context


def _output_contract(handoff: str) -> list[str]:
    if handoff == "review":
        return ["Report findings with severity, file and line, and say what was not checked."]
    if handoff == "other":
        return ["Report the answer with its evidence, and say what was not checked."]
    return ["Report what changed, the check results and anything left undone."]


def _split_choices(draft: Mapping[str, Any]) -> dict[str, dict[str, list[str]]]:
    choices: dict[str, dict[str, list[str]]] = {
        name: {kind: [] for kind in (*KINDS, "constitution")} for name in ("include", "exclude")
    }
    for name in ("include", "exclude"):
        for item in draft[name]:
            kind = (
                "constitution" if item.startswith("constitution:")
                else "rules" if item.startswith("BR-")
                else "adrs" if item.startswith("adr_")
                else "decisions"
            )
            choices[name][kind].append(item)
    return choices


def _unknown_constitution(root: Path, refs: Sequence[str]) -> list[str]:
    from .constitution_projection import find_constitution, parse_constitution

    if not refs:
        return []
    path = find_constitution(root)
    if path is None:
        return list(refs)
    document = parse_constitution(path.read_text(encoding="utf-8"), path.name)
    return [ref for ref in refs if document.current_ref(ref) not in document.by_ref()]


def build_draft(cwd: str | Path, draft: Mapping[str, Any]) -> dict[str, Any]:
    """Assemble one round: dispatch, binding, index, every problem and suggestions."""
    root = project_root(cwd)
    problems: list[dict[str, str]] = []
    defaulted: list[str] = []
    handoff = draft["handoff"]
    if not draft["objective"].strip():
        problems.append(_problem("objective", "is required", '--objective "..."'))
    if handoff not in HANDOFFS:
        problems.append(_problem("handoff", f"must be one of {', '.join(HANDOFFS)}", "--handoff <type>"))
    writing = handoff not in READ_ONLY_HANDOFFS
    files = list(draft["files"])
    if not files:
        problems.append(_problem("files", "at least one file is required", "--files <path> ..."))
    for item in [*files, *draft["forbidden"]]:
        if any(mark in item for mark in "*?[]") or item.startswith("/") or ":" in item or ".." in item.split("/"):
            problems.append(_problem("files", f"{item!r} must be an exact project-relative path",
                                     "name each file", "invalid_input"))
    absent = [item for item in files if not (root / item).exists()]
    if absent and not writing:
        problems.append(_problem("files", f"not found: {', '.join(absent)}", "correct the paths", "invalid_input"))
    checks = list(draft["checks"])
    if not checks:
        if writing:
            problems.append(_problem(
                "checks", "a writing handoff needs at least one command that must pass", '--check "<command>"',
            ))
        else:
            checks = [_REVIEW_CHECK]
            defaulted.append(f"checks: {_REVIEW_CHECK}")
    binding = _binding(root, draft, writing, problems)

    chunks = decision_corpus(root)
    choices = _split_choices(draft)
    excluded = set(draft["exclude"])
    known = {chunk.chunk_id for chunk in chunks}
    ranked_decisions = [
        item for item in rank_decisions(chunks, draft["objective"], files, root) if item.id not in excluded
    ]
    pinned = list(dict.fromkeys([
        *(item for item in choices["include"]["decisions"] if item in known),
        *(item.id for item in ranked_decisions),
    ]))[:max(PINNED_EVIDENCE, len(choices["include"]["decisions"]))]
    unknown = [item for item in choices["include"]["decisions"] if item not in known]
    if unknown:
        problems.append(_problem("include", f"unknown decision(s): {', '.join(unknown)}", "", "invalid_input"))
    if not pinned:
        problems.append(_problem(
            "evidence", "no recorded decision matches these files or this objective",
            "--include <entry_id:dN>",
        ))

    from .rules import has_register, rule_reference_issues

    if choices["include"]["rules"] and not has_register(root):
        problems.append(_problem("include", "this project has no business rules register", "", "invalid_input"))

    named, missing = materialize_index(
        root, {"adrs": choices["include"]["adrs"], "rules": choices["include"]["rules"] if has_register(root) else []},
    )
    missing += _unknown_constitution(root, choices["include"]["constitution"])
    if has_register(root):
        # Withdrawn, replaced and duplicated rules would otherwise surface a round
        # later, from the compiler. Unknown IDs are already listed above.
        errors = rule_reference_issues(
            root, [item for item in choices["include"]["rules"] if item not in missing],
        ).errors
        if errors:
            problems.append(_problem("include", "; ".join(errors), "--exclude <rule_id>", "invalid_input"))
    if missing:
        problems.append(_problem("include", f"unknown record(s): {', '.join(missing)}", "", "invalid_input"))
    included_adrs = [{**row, "why": "you included it"} for row in named.get("adrs", [])]
    if len(included_adrs) > INDEX_CAP:
        problems.append(_problem("include", f"the index holds at most {INDEX_CAP} ADRs", "--exclude <adr_id>",
                                 "invalid_input"))
    index: dict[str, list[dict[str, Any]]] = {
        "adrs": included_adrs + [
            item.to_dict() for item in rank_adrs(root, draft["objective"], files, pinned)
            if item.id not in excluded and item.id not in choices["include"]["adrs"]
        ],
        "rules": [item.to_dict() for item in rank_rules(root, draft["objective"], files)
                  if item.id not in excluded and item.id not in choices["include"]["rules"]],
        "decisions": [item.to_dict() for item in ranked_decisions if item.id not in pinned],
    }
    index = {kind: rows[:INDEX_CAP] for kind, rows in index.items()}
    index_ids = {
        "adrs": [row["id"] for row in index["adrs"]],
        "rules": [row["id"] for row in index["rules"]],
        "decisions": [row["id"] for row in index["decisions"]],
    }

    dispatch: dict[str, Any] = {
        "schema": TASK_DISPATCH_SCHEMA,
        "version": 2,
        "packet_version": 2,
        "objective": draft["objective"],
        "constitution_refs": choices["include"]["constitution"],
        "project_context": _project_context(root, draft),
        "execution": {
            "role": "validator" if handoff == "review" else "worker",
            "persona": "none",
            "capability_tier": "balanced",
            "write_intent": "writing" if writing else "read-only",
            "allowed_files": files if writing else [],
            "forbidden_files": list(draft["forbidden"]),
            "read_inputs": {"working": files, "reference": []},
            "do_not_load": [],
            "validation": checks,
            "output_contract": _output_contract(handoff),
            "expected_absent": absent if writing else [],
            "acceptance_observables": [
                {"name": f"check-{number}", "command": command, "expected_exit_code": 0}
                for number, command in enumerate(checks, start=1)
            ],
            "implements": [],
        },
        "retrieval": {
            "profile": "implementation",
            "profile_version": 2,
            "overrides": {
                "selectors": {"pinned": [
                    {"kind": "decision", "id": item, "reason": "Selected for this task draft.", "required": True}
                    for item in pinned
                ]},
                "filters": {"paths": files, "topics": []},
            },
        },
        "budget": {
            "supplemental_input_tokens": 2000,
            "output_tokens": 4000,
            "over_soft_cap": "allow",
            "over_soft_cap_reason": "Drafted packet; the orchestrator reviews its size before spawning.",
        },
        **({"business_rules": choices["include"]["rules"]} if has_register(root) else {}),
    }
    if any(index_ids.values()):
        dispatch["reference_index"] = {kind: ids for kind, ids in index_ids.items() if ids}
    context = dispatch["project_context"]
    tokens = estimate_tokens("\n".join(
        [str(value) for value in context.values() if not isinstance(value, list)] + context["non_goals"]
    ))
    if not 100 <= tokens <= 250:
        problems.append(_problem(
            "non_goals", f"the project context estimates to {tokens} tokens; it must be 100-250",
            "shorten or lengthen --non-goal", "invalid_input",
        ))
    defaulted += [
        "project_context", "execution role, tier, output contract", "budget",
        f"owner: {(binding or {}).get('owner', 'orchestrator')}",
    ]

    packet = None
    if not problems and binding is not None:
        try:
            packet = compile_task_packet(dispatch, binding, cwd, handoff=handoff, usage_kind="task_packet_draft")
        except TaskPacketValidationError as exc:
            detail = exc.to_dict()
            problems.append(_problem(
                str(detail.get("path") or detail.get("stage")), str(detail.get("message")), "", str(detail.get("code")),
            ))
        except (RetrievalSpecResolutionError, RetrievalProfileValidationError) as exc:
            problems.append(_problem("retrieval", str(exc), "run the command again if it timed out",
                                     getattr(exc, "code", "invalid_profile")))

    gathered = list(dict.fromkeys([*pinned, *(item.id for item in ranked_decisions[:20])]))
    return {
        "ready": packet is not None,
        "problems": problems,
        "evidence": [item.to_dict() for item in ranked_decisions if item.id in pinned],
        "index": index,
        "link_suggestions": suggest_links(chunks, gathered, files),
        "defaulted": defaulted,
        "files_to_create": absent if writing else [],
        "dispatch": dispatch,
        "binding": binding,
        "packet": packet,
    }


def format_report(report: Mapping[str, Any]) -> str:
    """The orchestrator's view of one draft round."""
    lines = ["Ready to render." if report["ready"] else f"Not ready: {len(report['problems'])} problem(s)."]
    lines += [
        f"  - {item['field']}: {item['message']}" + (f" [{item['fix']}]" if item["fix"] else "")
        for item in report["problems"]
    ]
    for title, rows in (("Evidence quoted in the packet", report["evidence"]),
                        *((f"Index: {kind}", report["index"][kind]) for kind in KINDS)):
        if rows:
            lines.append(f"{title}:")
            lines += [f"  - {row['id']} {row['title']} ({row['why']}) {row['path']}:{row['line']}" for row in rows]
    if report["link_suggestions"]:
        lines.append("Possible missing links (for you to judge; the worker does not see these):")
        for item in report["link_suggestions"]:
            lines += [
                f"  - {item['source']} {item['source_title']}",
                f"    -> {item['target']} {item['target_title']} (both cite {', '.join(item['shared_files'])})",
                f"    {item['approve']}",
            ]
    if report["files_to_create"]:
        lines.append(
            f"Not found, so the worker is told to create them: {', '.join(report['files_to_create'])}"
        )
    lines.append("Defaulted: " + "; ".join(report["defaulted"]))
    lines.append("Change it with --include/--exclude <id>, --check, --non-goal or --files.")
    return "\n".join(lines) + "\n"


def problems_error(report: Mapping[str, Any]) -> TaskPacketValidationError:
    summary = "; ".join(f"{item['field']}: {item['message']}" for item in report["problems"])
    return TaskPacketValidationError(
        "draft_not_ready", summary, path="draft", stage="draft",
        details={"problems": report["problems"]},
    )


def draft_changes(values: Mapping[str, Sequence[str] | str | None]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value}
