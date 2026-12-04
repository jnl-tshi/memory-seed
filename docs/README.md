# Memory Seed docs — lifecycle map

> **Above the lanes:** [`CONSTITUTION.md`](CONSTITUTION.md) is the project's governing document — vision,
> invariants, principles, trust model. Specs and plans conform to it, not the other way round. **Ratified
> **v2.0, ratified 2026-09-19.** The complete local OSS edition remains Markdown-authoritative and
> network-independent. The separate hosted team edition is SQL-authoritative with complete Markdown export;
> there is no repository-settlement, synchronization, or dual-writer mode. The capture-first hosted MVP is
> the current product programme.

This is the front door to `docs/`. **The folder a document lives in *is* its lifecycle state** — you can
see the state of everything by browsing the tree, without opening files. YAML frontmatter only carries
what a folder can't (priority, next action, blocked-by, pointers). Each lane's `README.md` renders its
contents as a table so you never have to scan YAML.

Design + rationale: [`5_Completed/document-lifecycle-system-plan.md`](5_Completed/document-lifecycle-system-plan.md).
This front door and the lane folders are **Phase 1** of that plan. **Phase 2 is complete (2026-07-17)**:
the legacy `2_Todo/completed/` archive is retired into `5_Completed/`, `memory-seed docs check` enforces
links/pointers/bindings (also via `esr` and CI), and `memory-seed docs index` generates each lane's
README table and the front-door counts below — only marker-scoped regions are ever regenerated.

## Lanes

**Flow lanes** — a document moves through these:

| Folder | Holds |
|---|---|
| [`1_Inbox/`](1_Inbox/) | raw, untriaged captures |
| [`2_Todo/`](2_Todo/) | active + approved work (blocked items stay here, flagged in YAML) |
| [`5_Completed/`](5_Completed/) | shipped / applied work |
| [`6_Rejected/`](6_Rejected/) | dead-end proposals, kept for the *why-not* (never deleted) |
| [`7_Replaced/`](7_Replaced/) | replaced documents (each carries a `superseded_by` pointer) |
| [`8_Deferred/`](8_Deferred/) | parked / long-horizon ideas |

**Type lanes** — durable references, entered when relevant (not a later "stage"):

| Folder | Holds |
|---|---|
| [`3_Spec/`](3_Spec/) | **live, normative** contracts. `3_Spec/draft/` = candidates (not yet binding); `3_Spec/deprecated/` = retired, kept |
| [`4_Reference/`](4_Reference/) | source material. `4_Reference/archived/` = sources whose actionable items were extracted |

> The numbers give a stable sort, not a strict order: `3_Spec`/`4_Reference` keep their numbers for path
> stability (many docs, tests, and links reference those paths). Read the lane names, not the digits.

## How a document moves

- **Inbox → Todo:** the user approves a captured idea; add `priority` + `next_action`.
- **Todo → 5/6/7/8:** on completion, move to the lane that states the outcome — `5_Completed` (shipped),
  `6_Rejected` (declined — keep it, don't `git rm`), `7_Replaced` (replaced, set `superseded_by`), or
  `8_Deferred` (parked). Blocked stays in Todo with `blocked_by`.
- **Spec:** a contract starts in `3_Spec/draft/` (candidate) and moves to `3_Spec/` when adopted as
  normative; retired contracts go to `3_Spec/deprecated/` with `deprecated_by`.
- **Reference:** a source becomes `4_Reference/archived/` once its actionable items are pulled into a
  plan/spec (`extracted_into`).

## Naming

`<topic>-<kind>.md` where `<kind>` ∈ `proposal | plan | spec | contract | report | evaluation`. Session
work and agent-namespaced branches/worktrees follow the policy shipped in
[`5_Completed/agent-worktree-and-branch-hygiene-plan.md`](5_Completed/agent-worktree-and-branch-hygiene-plan.md).

## Current product status

The B0a shell, renderer-neutral fixture contract, and complete renderer evidence harness are implemented.
JNL selected Cytoscape 3.34.0 on 2026-07-16, and the React workspace carries the accepted graph, search,
selection, Trail, diagram, and Inspector behaviour over the renderer-neutral projection. Accessibility
and scale closeout landed on 2026-07-29; JNL gave explicit product-owner sign-off on 2026-08-11, so React
now owns `/` and the vanilla frontend and its parity-only harnesses are retired. Evidence-backed
topology/file/evolution modes remain optional local work. Team capture, curation, retrieval, permissions,
retention, and export now follow the [hosted MVP programme](2_Todo/hosted-memory-mvp-programme.md) and
[live edition authority contract](3_Spec/edition-authority-contract.md).

## Side-folder allowlist

Non-lane folders that are legitimate, with a reason:

This table must stay in sync with `docs.allowlist` in `.memory-seed/project.yaml` — that project-local
configuration is what `memory-seed docs check` enforces. A literal entry covers its whole subtree; a
glob entry covers the directory it matches and that directory's descendants. The same mechanism can
exempt an intentional non-lane documentation tree, although this repository currently keeps every
listed exception inside a lane.

| Path | Reason | Action |
|---|---|---|
| `5_Completed/agent-templates/` | persona template sources | keep (nested reference) |
| `5_Completed/jnl-mode/` | JNL's routing skill, its project playbook and plan template (installed copies live in the user skill folders) | keep (nested reference) |
| `4_Reference/memory-trace-phase0-baseline/` | captured baseline artifacts | keep |
| `4_Reference/archived/` | sources whose actionable items were extracted; each carries `extracted_into` | keep |
| `3_Spec/draft/` | candidate contracts, not yet binding (`spec_binding: draft` or `candidate`) | keep |
| `3_Spec/deprecated/` | retired contracts kept for provenance (`spec_binding: deprecated`) | keep |
| `4_Reference/trace-humanised-dashboard-references/` | generated Trace design mockups cited by the Living Archive proposal; raw captures archived 2026-07-20 | keep |
| `4_Reference/brand/` | official Memory Seed logo masters (SVG) and their usage note, adopted 2026-11-15 | keep |

> The two `1_Inbox/memory-seed-*-proposals/` entries were removed 2026-07-20 when both sets were retired
> to `7_Replaced/`. Superseded documents sit flat in their lane, so no replacement entry is needed.
> `1_Inbox/trace-humanised-dashboard-references/` moved to `4_Reference/` the same day, once its
> mockups were confirmed fully triaged (extracted themes recorded, actively cited by a `2_Todo/`
> proposal) rather than awaiting further design decisions — Inbox holds untriaged captures, not
> reference material for already-scoped work.

> `2_Todo/completed/` was retired 2026-07-17: its 43 documents and the nested `agent-templates/` moved to
> `5_Completed/`, so the folder-is-the-state rule now holds with no legacy archive beside it.

> `2_Todo/Claude/` and `2_Todo/codex/` (the per-agent proposal-synergy reviews) were reconciled 2026-07-14:
> both were spent 2.13-era snapshots, moved to `7_Replaced/`, and the empty folders removed.

Anything not on this list should be a lane or listed here; `memory-seed docs check` enforces it.

## Current state (generated by `memory-seed docs index`)

Every terminal document sits in a lane (the Phase 2 bulk migration retired `2_Todo/completed/` on
2026-07-17), so the folder-is-the-state rule holds with no legacy archive beside it. Constitution v2.0
records edition-specific authority while preserving the local Markdown sidecar boundary and its historical
exceptions. The counts below are generated — hand-edits inside the markers are
overwritten on the next `docs index` run.

<!-- docs-index:begin -->
Counts (Markdown files directly in each lane, lane `README.md` excluded): 1_Inbox 17 · 2_Todo 11 · 3_Spec 10 · 4_Reference 30 · 5_Completed 91 · 6_Rejected 3 · 7_Replaced 55 · 8_Deferred 17

Top open items (P0/P1 in `2_Todo/`):
- **P0** [codex-capture-feasibility-plan.md](2_Todo/codex-capture-feasibility-plan.md) — Complete the bounded offline post-write advisory trial, then separately design authenticated submission and approval delivery before any si…
- **P0** [hosted-memory-mvp-programme.md](2_Todo/hosted-memory-mvp-programme.md) — Complete P0.2 design discovery with JNL, then run the approved synthetic-data Codex capture and approval feasibility spike. Each later tran…
- **P0** [hosted-postgresql-data-model-and-authority-transfer-plan.md](2_Todo/hosted-postgresql-data-model-and-authority-transfer-plan.md) — Complete the R0 full-corpus field and actor inventory with zero unknowns, then dispatch R1A through the SDD Task Packet loop.
- **P0** [task-packet-hardening-progressive-provenance-plan.md](2_Todo/task-packet-hardening-progressive-provenance-plan.md) — Harden and independently review Task Packet compilation, then dogfood the improved packets while implementing progressive hunk provenance.
- **P1** [decision-layer-model-tournament-plan.md](2_Todo/decision-layer-model-tournament-plan.md) — After the P0 thin slice, discover and freeze a secondary topic/link/conflict-review evaluation before dataset assembly or benchmarking.
- **P1** [memory-quality-metrics-v0-proposal.md](2_Todo/memory-quality-metrics-v0-proposal.md) — JNL reviews docs/4_Reference/memory-quality-v0-baseline.md. Only then propose targets, ESR surfacing, further metrics, or §8 graduation.
- **P1** [memory-trace-ux-m0-interaction-matrix.md](2_Todo/memory-trace-ux-m0-interaction-matrix.md) — Implement M3 bounded graph perspectives and controlled expansion against the named fixtures.
- **P1** [memory-trace-ux-reference-model-implementation-plan.md](2_Todo/memory-trace-ux-reference-model-implementation-plan.md) — Implement M3 bounded graph perspectives and controlled expansion against memory-trace-ux-m0-interaction-matrix.md.
- **P1** [task-packet-calibration-harness-plan.md](2_Todo/task-packet-calibration-harness-plan.md) — Freeze the representative development population and sealed holdout design now that the Qwen3.5 9B M0 plumbing gate has passed.
- **P1** [task-packet-handoff-integration-plan.md](2_Todo/task-packet-handoff-integration-plan.md) — implemented 2026-09-25 (T1–T6); remaining: dogfood with the first P0.2 workers.
<!-- docs-index:end -->
