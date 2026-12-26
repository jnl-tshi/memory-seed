"""Select the ADRs, business rules and decisions a Task Packet points a worker to.

The index is pointers only: one line per record with its ``path:line``, so a
worker can open it with a file read when it has a question.  Selection is
read-only and deterministic; nothing here writes memory.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .adr import adr_membership, parse_adr
from .core import MEMORY_DIR_NAME, resolve_runtime
from .retrieval import load_corpus

KINDS = ("adrs", "rules", "decisions")
INDEX_CAP = 5
_RULE_ID_RE = re.compile(r"BR-[0-9]{3,}")
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOPWORDS = frozenset(
    "the and for with from that this into when are was not has have its all any one new per "
    "add use used make should must can will does done each how what why where which file files "
    "src memory_seed test tests py md js ts json yaml".split()
)


@dataclass(frozen=True)
class Reference:
    id: str
    title: str
    status: str
    path: str
    line: int
    why: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _stem(word: str) -> str:
    """Fold plurals and verb endings so "rounded" meets "rounding"."""
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def terms(text: str) -> set[str]:
    return {_stem(word) for word in _WORD_RE.findall(text.lower()) if word not in _STOPWORDS}


def _query(objective: str, files: Sequence[str]) -> set[str]:
    return terms(" ".join([objective, *(Path(item).stem for item in files)]))


def _rank(query: set[str], documents: Mapping[str, set[str]]) -> list[tuple[str, float, list[str]]]:
    """Rarity-weighted term overlap; a single shared word is not a match."""
    total = len(documents) or 1
    frequency = {term: sum(term in doc for doc in documents.values()) for term in query}
    ranked = []
    for key, doc in documents.items():
        shared = sorted(query & doc)
        if len(shared) < 2:
            continue
        score = sum(math.log(1 + total / frequency[term]) for term in shared)
        ranked.append((key, score, sorted(shared, key=lambda term: frequency[term])[:3]))
    return sorted(ranked, key=lambda item: (-item[1], item[0]))


def _relative(path: Path | str, root: Path) -> str:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            candidate = candidate.resolve().relative_to(root.resolve())
        except ValueError:
            pass
    return candidate.as_posix()


def decision_corpus(root: Path) -> list[Any]:
    return [chunk for chunk in load_corpus(root, granularity="decision") if chunk.entry_id]


def _ordinal(chunk: Any) -> str:
    return chunk.chunk_id.partition(":")[2]


def replaced_refs(chunks: Sequence[Any]) -> set[str]:
    """Ids (entry or entry:dN) that a later decision retired."""
    replaced: set[str] = set()
    for chunk in chunks:
        replaced.update(str(ref).split()[0] for ref in chunk.replaces)
        replaced.update(
            f"{target}:{target_ordinal}" if target_ordinal else target
            for kind, _source, target, target_ordinal, *_ in chunk.decision_edges
            if kind == "replaces"
        )
    return replaced


def cited_files(chunk: Any, files: Sequence[str]) -> list[str]:
    return [item for item in files if item in chunk.text]


def _decision_title(chunk: Any) -> str:
    heading = chunk.heading_path[-1] if chunk.heading_path else chunk.title
    return re.sub(r"^(D[0-9]+\s*-\s*)?(Decision|Documentation)\s*(:\s*|$)", "", heading).strip()


def _shown_title(chunk: Any) -> str:
    """The heading, or the decision's own first words when the heading names nothing."""
    title = _decision_title(chunk)
    if title:
        return title
    match = re.search(r"^\s*-\s*D:\s*(.+)$", chunk.text, re.MULTILINE)
    return match.group(1).strip()[:100] if match else str(chunk.chunk_id)


def decision_reference(chunk: Any, root: Path, why: str = "", status: str = "current") -> Reference:
    return Reference(
        chunk.chunk_id, _shown_title(chunk), status,
        _relative(chunk.source_path, root), chunk.start_line, why,
    )


def rank_decisions(chunks: Sequence[Any], objective: str, files: Sequence[str], root: Path) -> list[Reference]:
    """Current decisions, those citing the files first, then by shared wording."""
    replaced = replaced_refs(chunks)
    live = {
        chunk.chunk_id: chunk for chunk in chunks
        if chunk.chunk_id not in replaced and chunk.entry_id not in replaced
    }
    text = {key: score for key, score, _ in _rank(_query(objective, files), {
        key: terms(chunk.text + " " + chunk.title) for key, chunk in live.items()
    })}
    scored = []
    for key, chunk in live.items():
        cited = cited_files(chunk, files)
        if cited or key in text:
            scored.append((len(cited), text.get(key, 0.0), str(chunk.session_date), key, cited))
    scored.sort(reverse=True)
    return [
        decision_reference(
            live[key], root,
            f"cites {', '.join(cited[:2])}" if cited else "wording matches the objective",
        )
        for _count, _score, _date, key, cited in scored
    ]


def _adr_records(root: Path) -> list[Any]:
    records = []
    for path in sorted((root / MEMORY_DIR_NAME / "decisions").glob("adr_*.md")):
        try:
            records.append(parse_adr(path))
        except (OSError, ValueError):
            continue
    return records


def _current_view(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    _, marker, rest = text.partition("## Current view")
    return rest.partition("\n## ")[0] if marker else ""


def _adr_reference(record: Any, root: Path, why: str = "") -> Reference:
    return Reference(
        record.adr_id, record.title, record.current_status,
        _relative(record.path, root), 1, why,
    )


def rank_adrs(root: Path, objective: str, files: Sequence[str], decision_ids: Iterable[str] = ()) -> list[Reference]:
    records = {
        record.adr_id: record for record in _adr_records(root)
        if record.current_status in {"accepted", "proposed"} and record.path is not None
    }
    selected = set(decision_ids)
    members = {key: sorted(adr_membership(record) & selected) for key, record in records.items()}
    result = [
        _adr_reference(records[key], root, f"records decision {found[0]}")
        for key, found in members.items() if found
    ]
    ranked = _rank(_query(objective, files), {
        key: terms(" ".join([record.title, *record.topics, _current_view(Path(record.path))]))
        for key, record in records.items() if not members[key]
    })
    result += [
        _adr_reference(records[key], root, f"matches {', '.join(shared)}")
        for key, _score, shared in ranked
    ]
    return result


def _rule_reference(rule: Any, root: Path, why: str = "") -> Reference:
    return Reference(rule.id, rule.title, rule.status, _relative(rule.path, root), rule.line, why)


def _rules_by_id(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """(every rule, those still in force), the first copy of a duplicated ID winning."""
    from .rules import load_rules

    every: dict[str, Any] = {}
    live: dict[str, Any] = {}
    for rule in load_rules(root):
        every.setdefault(rule.id, rule)
        if not rule.status.lower().startswith(("withdrawn", "replaced")):
            live.setdefault(rule.id, rule)
    return every, live


def rank_rules(root: Path, objective: str, files: Sequence[str]) -> list[Reference]:
    """Rules named inside the files first, then rules worded like the objective."""
    from .rules import has_register

    if not has_register(root):
        return []
    rules = _rules_by_id(root)[1]
    named: dict[str, str] = {}
    for item in files:
        path = root / item
        if path.is_file():
            for rule_id in _RULE_ID_RE.findall(path.read_text(encoding="utf-8", errors="replace")):
                named.setdefault(rule_id, item)
    result = [
        _rule_reference(rules[key], root, f"named in {source}")
        for key, source in sorted(named.items()) if key in rules
    ]
    ranked = _rank(_query(objective, files), {
        key: terms(rule.title + " " + rule.fields.get("Rule", ""))
        for key, rule in rules.items() if key not in named
    })
    return result + [
        _rule_reference(rules[key], root, f"matches {', '.join(shared)}")
        for key, _score, shared in ranked
    ]


def materialize_index(root: Path, ids: Mapping[str, Sequence[str]]) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Turn curated ids into index lines; return them with the ids not found."""
    result: dict[str, list[dict[str, Any]]] = {}
    missing: list[str] = []
    lookup: dict[str, dict[str, Reference]] = {}
    if ids.get("adrs"):
        lookup["adrs"] = {
            record.adr_id: _adr_reference(record, root)
            for record in _adr_records(root) if record.path is not None
        }
    if ids.get("rules"):
        from .rules import has_register

        every, live = _rules_by_id(root) if has_register(root) else ({}, {})
        lookup["rules"] = {key: _rule_reference(rule, root) for key, rule in {**every, **live}.items()}
    if ids.get("decisions"):
        chunks = decision_corpus(root)
        replaced = replaced_refs(chunks)
        wanted = set(ids["decisions"])
        lookup["decisions"] = {
            chunk.chunk_id: decision_reference(
                chunk, root,
                status="replaced" if {chunk.chunk_id, chunk.entry_id} & replaced else "current",
            )
            for chunk in chunks if chunk.chunk_id in wanted
        }
    for kind in KINDS:
        found = []
        for identifier in ids.get(kind) or ():
            reference = lookup.get(kind, {}).get(identifier)
            if reference is None:
                missing.append(identifier)
                continue
            line = reference.to_dict()
            del line["why"]
            found.append(line)
        if found:
            result[kind] = found
    return result, missing


def _linked_entries(chunks: Sequence[Any]) -> set[frozenset[str]]:
    pairs: set[frozenset[str]] = set()
    for chunk in chunks:
        refs = [*chunk.related_entries, *chunk.replaces, *chunk.evolves]
        targets = [str(ref).split("->")[-1].split()[0].split(":")[0] for ref in refs]
        targets += [edge[2] for edge in chunk.decision_edges]
        pairs.update(frozenset({chunk.entry_id, target}) for target in targets)
    return pairs


def suggest_links(chunks: Sequence[Any], decision_ids: Sequence[str], files: Sequence[str], *, cap: int = 5) -> list[dict[str, Any]]:
    """Unlinked pairs among the gathered decisions that share files and wording.

    A suggestion is a question for the orchestrator, not an edge: it names the
    newer decision, the older one and the evidence they share.
    """
    by_id = {chunk.chunk_id: chunk for chunk in chunks}
    selected = [by_id[key] for key in decision_ids if key in by_id]
    linked = _linked_entries(chunks)
    found = []
    for newer in selected:
        for older in selected:
            if newer.entry_id == older.entry_id or _order(newer) <= _order(older):
                continue
            if frozenset({newer.entry_id, older.entry_id}) in linked:
                continue
            shared = sorted(set(cited_files(newer, files)) & set(cited_files(older, files)))
            words = sorted(terms(_shown_title(newer)) & terms(_shown_title(older)))
            if not shared or not words:
                continue
            found.append((len(shared) + len(words), newer, older, shared, words))
    found.sort(key=lambda item: (-item[0], item[1].chunk_id, item[2].chunk_id))
    return [
        {
            "source": newer.chunk_id,
            "source_title": _shown_title(newer),
            "target": older.chunk_id,
            "target_title": _shown_title(older),
            "shared_files": shared,
            "shared_words": words,
            "approve": (
                f"memory-seed link approve {newer.chunk_id} {older.chunk_id} "
                "--as related|evolves|replaces --by <name>"
            ),
        }
        for _score, newer, older, shared, words in found[:cap]
    ]


def _order(chunk: Any) -> tuple[str, str]:
    return (str(chunk.entry_datetime or chunk.session_date), chunk.entry_id)


def project_root(cwd: str | Path) -> Path:
    return resolve_runtime(cwd).workspace_root
