"""Render a compiled Task Packet as a client-neutral spawn prompt.

Every client spawns agents with text, so a packet only seeds a worker once it
becomes the worker's opening prompt.  ``render_task_packet`` turns the
canonical packet into that prompt: orientation first, then the task, scope,
acceptance, the packet's own evidence and governance pins, and the packet
file's path and fingerprint so the worker can verify it and load governance
(task-packet-handoff-integration-plan.md, T3).  Rendering is deterministic and
reads the packet only; it never compiles, dispatches, or modifies it.
"""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from typing import Any

from .task_packet import (
    CONTEXT_LOAD_CLI,
    CONTEXT_LOAD_MCP_TOOL,
    GOVERNANCE_LOAD_CLI,
    GOVERNANCE_LOAD_MCP_TOOL,
    canonical_task_packet_json,
)

# A read-only review with no command to run states its acceptance criterion instead.
REVIEW_CRITERION = "cite a file and line for every finding"

RENDER_SCHEMA = "memory-seed/task-packet-render"
RENDER_VERSION = 1
_LITE_PATH = ".memory-seed/skills/subagent_orientation.md"


def _attr(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _quoted(tag: str, attributes: Mapping[str, Any], content: str) -> list[str]:
    """Quote verbatim content in a tag it cannot close early.

    A literal closing tag inside the content is written as ``<\\/tag>`` so a
    source can never break out of its quote; everything else stays verbatim.
    """
    attrs = "".join(f' {key}="{_attr(value)}"' for key, value in attributes.items())
    body = str(content).rstrip("\n").replace(f"</{tag}>", f"<\\/{tag}>")
    return [f"<{tag}{attrs}>", body, f"</{tag}>"]


def _bullets(items: Sequence[Any], empty: str = "none") -> list[str]:
    values = [str(item) for item in items]
    return [f"- {value}" for value in values] if values else [f"- {empty}"]


def render_task_packet(packet: Mapping[str, Any], packet_path: str, *, handoff: str | None = None) -> str:
    """Return the spawn prompt for one canonical packet saved at ``packet_path``."""
    canonical_task_packet_json(packet)  # identity + fingerprint, or refuse
    dispatch = packet["dispatch"]
    execution = dispatch["execution"]
    binding = packet["runtime_binding"]
    context = dispatch["project_context"]
    lines: list[str] = [f"# Task: {dispatch['objective']}", ""]

    orientation = packet.get("worker_orientation")
    if isinstance(orientation, Mapping):
        lines += [
            "You are a delegated worker. Your orientation skill is embedded below; follow it before anything",
            f"else. It is the file `{orientation['source']}` ({orientation['content_digest']}).",
            "",
            *_quoted("orientation", {"source": orientation["source"]}, orientation["content"]),
        ]
    else:
        # v1 packets carry the full rules instead of the lite skill: render
        # them, so the prompt holds what it claims to hold.
        lines += [
            "You are a delegated worker. This v1 packet embeds the full worker rules below; follow them before",
            "anything else.",
        ]
        for name, source in sorted(((packet.get("worker_baseline") or {}).get("sources") or {}).items()):
            if isinstance(source, Mapping):
                lines += ["", *_quoted("governance", {"name": name, "source": source["source"]}, source["content"])]
    lines += [
        "",
        "## Packet",
        "",
        f"- File: `{packet_path}`",
        f"- Fingerprint: `{packet['fingerprint']}`",
        f"- Version: {packet['packet_version']}",
        f"- Handoff: {handoff or 'unspecified'}",
        f"- Write intent: {execution['write_intent']}",
        f"- Directory: `{binding['worktree'] or binding['expected_directory']}`",
        (
            f"- Branch: `{binding['working_branch']}` (base `{binding['base_branch']}` at `{binding['base_sha']}`)"
            if execution["write_intent"] == "writing"
            else f"- Read-only: do not edit or commit (base `{binding['base_branch']}` at `{binding['base_sha']}`)"
        ),
        "",
        "## Scope",
        "",
        "Allowed files:",
        *_bullets(execution["allowed_files"]),
        "",
        "Forbidden files:",
        *_bullets(execution["forbidden_files"]),
        "",
        *_read_scope_lines(dispatch),
        "Files you are expected to create:",
        *_bullets(execution["expected_absent"]),
        "",
        "Decisions this task implements:",
        *_bullets(execution["implements"]),
        "",
        "## Context",
        "",
        f"- Project: {context['project_type_and_purpose']}",
        f"- Subsystem: {context['relevant_subsystem']}",
        f"- Why this task fits: {context['task_fit']}",
        f"- Who uses the result: {context['downstream_use']}",
        "",
        "Non-goals:",
        *_bullets(context["non_goals"]),
        "",
        "## Acceptance",
        "",
        "Validation:",
        *_bullets(execution["validation"]),
        "",
        "Observables (each must exit with the stated code):",
        *_bullets([
            f"{item['command']} (a criterion, not a command) ({item['name']})"
            if item["command"] == REVIEW_CRITERION else
            f"`{item['command']}` -> exit {item['expected_exit_code']} ({item['name']})"
            for item in execution["acceptance_observables"]
        ]),
        "",
        "Output contract:",
        *_bullets(execution["output_contract"]),
        "",
        *_execution_section(packet["execution_defaults"]),
        *_integration_section(binding),
        "## Evidence",
        "",
        "Supplied evidence is authoritative for this task; do not refetch it. Each item is quoted verbatim",
        "inside its own tag: headings inside a tag belong to the source, not to this prompt.",
    ]
    for item in packet["materialized_evidence"]:
        start, end = item["line_range"]
        lines += [
            "",
            *_quoted("evidence", {"id": item["id"], "kind": item["kind"], "source": item["source"],
                                  "lines": f"{start}-{end}"}, item["content"]),
        ]
    if packet.get("business_rules"):
        lines += [
            "",
            "## Business rules",
            "",
            "These say what the product does. A confirmed business rule wins over this brief; report the conflict.",
            "A rule with another status is not agreed yet: it does not override the brief; report a difference.",
            "If a rule and an ADR conflict, stop the dependent work and report it.",
        ]
        for rule in packet["business_rules"]:
            lines += ["", *_quoted("business-rule", {"id": rule["id"], "title": rule["title"],
                                                     "status": rule["status"]}, rule["rule"])]
    index = packet.get("reference_index")
    if index:
        lines += [
            "",
            "## Where to look first",
            "",
            "When you have a question, check this index before searching. These are pointers, not part of your",
            "brief: open a line's file at that line only when you need it, and count it against your",
            "supplemental reads.",
        ]
        for kind, heading in (("adrs", "Architecture decisions"), ("rules", "Business rules"),
                              ("decisions", "Decisions")):
            if index.get(kind):
                lines += ["", f"{heading}:", *_bullets([
                    f"{item['id']} ({item['status']}): {item['title']} - `{item['path']}:{item['line']}`"
                    for item in index[kind]
                ])]
    projection = packet["constitution_projection"]
    lines += ["", "## Constitution", ""]
    if projection["mode"] == "anchored_clauses":
        for clause in projection["clauses"]:
            lines += [*_quoted("clause", {"ref": clause["ref"], "heading": clause["heading"].lstrip("# ")},
                               clause["content"]), ""]
    else:
        lines += [*_quoted("constitution", {"mode": "full-document"}, projection["full_document"]["content"]), ""]

    references = packet.get("governance_references")
    if isinstance(references, Mapping):
        lines += [
            "## Governance loaded on demand",
            "",
            f"Load a pinned file only when an orientation trigger fires, with the `{GOVERNANCE_LOAD_MCP_TOOL}` MCP",
            f"tool or `{GOVERNANCE_LOAD_CLI}`. Both refuse bytes that changed since compile.",
            "",
            *_bullets([
                f"{name}: `{reference['source']}` ({reference['token_estimate']} tokens, {reference['content_digest']})"
                for name, reference in sorted(references.items())
            ]),
            "",
        ]
    manifest = packet.get("skill_manifest")
    if isinstance(manifest, Mapping):
        persona = manifest.get("persona")
        selected = manifest.get("selected") or []
        late_load = manifest.get("late_load") or []
        lines += [
            "## Persona and skills loaded on demand",
            "",
            f"Load only these digest-pinned records with the `{CONTEXT_LOAD_MCP_TOOL}` MCP tool or",
            f"`{CONTEXT_LOAD_CLI}`. Report prior debits and loaded digests so repeated bytes are not charged twice.",
            "",
            "Persona:",
            *_bullets(
                [
                    f"{persona['slug']} (`{persona['source']}`, {persona['token_estimate']} tokens, "
                    f"{persona['content_digest']})"
                ]
                if isinstance(persona, Mapping)
                else []
            ),
            "",
            "Selected skills:",
            *_bullets(
                [
                    f"{item['skill']} (`{item['source']}`, trigger: {item['trigger']}, "
                    f"{item['token_estimate']} tokens, {item['content_digest']})"
                    for item in selected
                ]
            ),
            "",
            "Eligible late-load skills:",
            *_bullets(
                [
                    f"{item['skill']} (`{item['source']}`, trigger: {item['trigger']}, "
                    f"{item['token_estimate']} tokens, {item['content_digest']})"
                    for item in late_load
                ]
            ),
            "",
            f"Shared skill/persona reserve: {packet['input_ledger']['skill_input_reserve_tokens']} "
            f"deterministically estimated tokens ({packet['input_ledger']['estimator']}).",
            "",
        ]
    handoff_fields = list(packet["execution_defaults"].get("handoff") or [])
    lines += [
        "## Return",
        "",
        "End with the return contract from your orientation skill, extended to report every field below. Where",
        "the two differ, this list wins:",
        *_bullets(handoff_fields),
    ]
    return "\n".join(lines) + "\n"


def _read_scope_lines(dispatch: Mapping[str, Any]) -> list[str]:
    """Render explicit v2 read scope without inventing authority for v1."""
    execution = dispatch["execution"]
    read_inputs = execution.get("read_inputs")
    if not isinstance(read_inputs, Mapping):
        return [
            f"Read inputs: unspecified by legacy dispatch schema v{dispatch['version']}",
            "",
        ]
    return [
        "Working inputs:",
        *_bullets(read_inputs.get("working") or []),
        "",
        "Reference inputs:",
        *_bullets(read_inputs.get("reference") or []),
        "",
        "Do not load:",
        *_bullets(execution.get("do_not_load") or []),
        "",
    ]


def _execution_section(defaults: Mapping[str, Any]) -> list[str]:
    """The packet's own execution rules: preflight, escalation, session writes."""
    session = defaults.get("session_logging") or {}
    delegated = bool(session.get("delegated"))
    lines = [
        "## Execution",
        "",
        "Run this preflight before any other action and stop with `BLOCKED` if it disagrees with this packet:",
        *_bullets([f"`{command}`" for command in defaults.get("preflight") or []]),
        "",
        "Escalate to the orchestrator instead of proceeding on:",
        *_bullets(defaults.get("conflict_escalation") or []),
        "",
        f"Session writes: {'delegated' if delegated else 'not delegated; do not write session entries'}.",
    ]
    if delegated:
        lines += _bullets([
            session.get("append_requirement", ""),
            session.get("clock_ownership", ""),
            *(session.get("prohibitions") or []),
        ])
    return [*lines, ""]


def _integration_section(binding: Mapping[str, Any]) -> list[str]:
    """Name the exact command that lands this work, so the orchestrator never
    reaches for a raw `gh pr merge` that skips the structural session fuse."""
    artifact = binding.get("integration_artifact")
    branch = binding.get("working_branch") or "<task branch>"
    if artifact in {"pr", "merge-request"}:
        command = "`memory-seed session open-pr` from the task branch"
        raw = "Raw `gh pr create` / `gh pr merge` skip the fuse and are not the canonical route."
    else:
        command = f"`memory-seed session merge-branch --branch {branch}` from the base checkout"
        raw = "A plain `git merge` skips the fuse and is not the canonical route."
    return [
        "## Integration",
        "",
        f"Integration artifact: `{artifact}`. You do not integrate; the orchestrator does, with {command}.",
        raw,
        "Before integrating, the orchestrator appends the delivery session entry on the task branch so the "
        "merge carries its Memory-Entry trailer.",
        "",
    ]


def render_payload(packet: Mapping[str, Any], packet_path: str, *, handoff: str | None = None) -> dict[str, Any]:
    """The prompt plus its identity, as returned by the CLI and MCP surfaces."""
    return {
        "schema": RENDER_SCHEMA,
        "version": RENDER_VERSION,
        "packet_path": packet_path,
        "packet_fingerprint": packet["fingerprint"],
        "handoff": handoff,
        "prompt": render_task_packet(packet, packet_path, handoff=handoff),
    }
