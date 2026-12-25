# Live Specifications

This folder holds **live, normative** Memory Seed specs that current code and future work should obey.
Candidate specs that are **not yet binding** live in [`draft/`](draft/); retired contracts (kept) go in
`deprecated/`. A file's `spec_binding:` (`live`/`draft`/`candidate`/`deprecated`) states which it is.

- `functionality-audit.md` is the live system inventory: what exists, what surfaces expose it, and
  what remains queued or deferred.
- `graph-edge-contract.md` is the live decision-graph contract: edge kinds, derived metrics,
  validation authority, and read surfaces.
- `memory-trace-trail-search-and-graph-ux.md` — **candidate** (`spec_binding: candidate`, not yet
  binding): the proposed UX contract for next-generation Memory Trace Trail/search/graph behaviour.
  Belongs in `draft/`; physically moves there in lifecycle Phase 2 (deferred to batch its ~10 inbound links).
- `memory-trace-derived-artifact-provenance-contract.md` — **candidate** (`spec_binding: candidate`):
  the proposed provenance contract for AI summaries, project updates, reports, presentations, and exports.
  Belongs in `draft/`; moves there in Phase 2.
- The retired React-migration parity gate is retained under
  `deprecated/memory-trace-vanilla-parity-checklist.md`; product-owner cutover sign-off landed
  2026-08-11.
- `lifecycle-edge-linking-sidecars.md` is the live contract for after-the-fact lifecycle-edge
  link sidecars (format, read/validation semantics, MCP scope boundary) plus its design record -
  implemented 2026-07-12; it stays here because the sidecar format is a normative contract, not a
  finished plan.
- `adr-lifecycle-sidecar-contract.md` is the live contract for concern-based living ADRs, append-only
  replay, mandatory MCP review, transactional publication, branch reconciliation, and Trace read surfaces;
  the retired pointer-only candidate remains under `deprecated/` for provenance only.

These files are not completed proposals. Completed proposal and source-plan documents belong in
`docs/5_Completed/`; source-only research belongs in `docs/4_Reference/`.

<!-- docs-index:begin -->
| Document | Priority | Blocked by | Next action / pointer |
|---|---|---|---|
| [adr-graph-community-detection.md](adr-graph-community-detection.md) | — | — | accepted |
| [adr-lifecycle-sidecar-contract.md](adr-lifecycle-sidecar-contract.md) | — | — | live |
| [edition-authority-contract.md](edition-authority-contract.md) | — | — | — |
| [functionality-audit.md](functionality-audit.md) | — | — | — |
| [graph-edge-contract.md](graph-edge-contract.md) | — | — | — |
| [lifecycle-edge-linking-sidecars.md](lifecycle-edge-linking-sidecars.md) | — | — | — |
| [memory-trace-derived-artifact-provenance-contract.md](memory-trace-derived-artifact-provenance-contract.md) | — | — | proposed-specification |
| [memory-trace-renderer-benchmark-evidence.md](memory-trace-renderer-benchmark-evidence.md) | — | — | active-evidence |
| [memory-trace-renderer-neutral-graph-projection.md](memory-trace-renderer-neutral-graph-projection.md) | — | — | active-specification |
| [memory-trace-trail-search-and-graph-ux.md](memory-trace-trail-search-and-graph-ux.md) | — | — | proposed-specification |
| [task-packet-draft-contract.md](task-packet-draft-contract.md) | — | — | — |
<!-- docs-index:end -->
