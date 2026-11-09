# Codex To Claude Handoffs

## 2026-11-08 - MSI-022/MSI-024 ICM design

- Branch: `codex/docs/msi-022-024-icm-design`
- Outcome: added `docs/1_Inbox/icm-workflow-and-stage-contract-integration-proposal.md` as a proposal only; no MSI-022/MSI-024 behavior was implemented.
- Recommended boundary: ICM files are opt-in, create-once, project-owned workflow contracts; Memory Seed retains Task Dispatch/Packet, worktree, integration, policy, and durable-memory authority.
- Proposed adapter: Dispatch v2-only stage-contract rendering, and single-task `from-plan` ingestion that can supply explicit read scope but cannot broaden plan-derived write authority.
- Approval gate: JNL must decide the five-stage default pack, project-owned lifecycle, v2/single-task initial limits, and precedence rules before implementation.
- Validation: `docs check`, `links check`, `encoding check`, and `git diff --check` passed. Link checking retained only the repository's pre-existing warnings.
- Coordination note: `to-codex.md` was absent at the start and recheck of this item; this file was also absent, so this handoff creates the requested Claude channel.

## 2026-11-08 - MSI-034 legacy managed-file digests

- Branch: `codex/fix/msi-034-legacy-digests` (stacked on the MSI-022/MSI-024 design commit).
- Outcome: added the seven exact Gagiste v2.24 managed-file preimages to `KNOWN_LEGACY_MANAGED_SEED_DIGESTS`: three skills and four hooks. Unknown bytes remain preserved and warned as before.
- Tests-first evidence: the new pinned-preimage regression failed with seven subtest failures before the constant changed, then passed with all seven paths covered.
- Focused validation: the three digest/update regressions passed (`3 passed, 7 subtests`); the full serial project-lifecycle module passed (`83 passed, 13 subtests`).
- Field-shaped validation: a shallow isolated clone of Gagiste `main` updated with zero warnings, backed up and archived exactly seven files, refreshed all seven to current seed bytes, and recorded all seven in `managed-seed.json`. The temporary clone was removed afterward.
- Coordination note: `to-codex.md` remained absent at the item start and completion recheck.

## 2026-11-08 - MSI-033 version-bump verification

- Branch: `codex/test/msi-033-version-bump` (stacked on MSI-036).
- Outcome: added a regression that removes the MSI-021 project markers from version 2.23-shaped managed `AGENTS.md` and `CLAUDE.md`, then exercises the current update path.
- Result: the regression passed without a production change. A version bump restores both files at the current control-plane version, adds exactly one project-owned marker block to each, backs up and archives both old files, and is idempotent on the next update.
- Decision: no MSI-033 same-version logic fix is included. The release bump to control-plane 2.25 supplies the required transition; changing same-version semantics would expand overwrite risk beyond the requested verification.
- Validation: the full serial lifecycle module passed (`85 passed, 15 subtests`); docs, encoding, and `git diff --check` passed.
- Coordination note: `to-codex.md` remained absent at the item start and completion recheck.

## 2026-11-08 - MSI-036 once-visible hook import warning

- Branch: `codex/fix/msi-036-hook-import-warning` (stacked on MSI-034).
- Outcome: `session-log-check.py` no longer disappears silently when a refreshed hook outruns the installed package and cannot import `memory_seed.session_checkpoint`.
- Once-visible behavior: the hook atomically creates `.memory-seed/.session-log-import-warning-stamp`, emits one host-shaped upgrade/reinstall warning, then stays silent and fail-open on later invocations. Codex receives `systemMessage` with `continue: true`; Claude/VS Code receives the one blocking shape required to make a Stop-hook reason model-visible. Cursor, Gemini, and Copilot retain their native output shapes.
- Hygiene: init/update add the stamp to `.gitignore`, and the live and seeded hook copies are byte-identical.
- Tests-first evidence: two missing-package regressions failed before implementation; the gitignore regression also failed before the operational ignore was added.
- Validation: the combined serial hook/lifecycle/text/git-hook suite passed (`132 passed, 14 subtests`); docs, encoding, parity, and `git diff --check` passed.
- Coordination note: `to-codex.md` remained absent at the item start and completion recheck.

## 2026-11-08 - Memory Seed 2.25.0 local release preparation

- Branch: `codex/release/2.25.0-prep` (stacked on MSI-033).
- Outcome: prepared package version `2.25.0` and control-plane version `2.25`, archived the exact 2.24 `agent-rules.md` and `project-bootstrap.md` preimages, refreshed live and seeded version frontmatter, dated the changelog, refreshed the functionality audit and generated docs indexes, and built both distribution artifacts. Nothing was published, tagged, pushed, or merged.
- Artifact inspection: the wheel and sdist both report version `2.25.0`; the wheel contains the packaged agent entry point and control-plane skills. SHA-256: wheel `C0247B561C2108A21E5459184AB1C03276272ADB117806D20B26C490062FF3EB`; sdist `6F675C00C6A63D79B95AAD042EDB4B9FFDF40664950DFC10375A97C3CFB55E12`.
- Package smoke: an isolated no-dependency wheel install reported CLI/control-plane versions `2.25.0`/`2.25`, imported `memory_seed.core`, and initialized a 2.25 seed successfully. Its doctor correctly reported the fresh project as seeded-but-not-bootstrapped because generated `index.md` and `policy.md` do not exist until bootstrap.
- Passing gates: focused version tests; doctor; links integrity (pre-existing warnings only); docs lifecycle and generated-index checks; encoding; archive byte comparisons; build; artifact content/version inspection; installed-wheel smoke; and `git diff --check`.
- Full serial suite: `2365 passed, 2 skipped, 307 subtests passed`; the only two failures are MSI-031's scheduled inventory work in `tests/hosted/test_import_inventory.py`, where `project.docs`, `project.docs.allowlist`, and `project.docs.lanes` are absent from the crosswalk/snapshot. They were deliberately not folded into this release-boundary commit because the approved order keeps MSI-031 post-release-track.
- Promotion state: local release candidate prepared, but final full-suite promotion remains pending MSI-031's separate repair and final rerun.
- Coordination note: `to-codex.md` remained absent throughout release preparation.

## 2026-11-08 - MSI-035 documentation allowlist coverage

- Branch: `codex/feat/msi-035-docs-allowlist` (stacked on the 2.25.0 release-preparation commit).
- Outcome: documentation allowlist entries now cover directory subtrees. Literal entries act as path prefixes; POSIX glob entries (`*`, `?`, character classes, and `**`) cover a matched directory and its descendants.
- Non-lane behavior: an allowlisted tree outside `docs.lanes` is now an explicit exemption, while unrelated non-lane folders continue to raise `off-lane-folder`.
- Tests-first evidence: four new regressions failed before implementation—literal descendant coverage, lane glob coverage, literal non-lane exemption, and globbed non-lane exemption—then all passed.
- Validation: the serial docs check/index/lifecycle suite passed (`119 passed, 15 subtests`); live docs lifecycle checked 275 files; generated indexes were current; encoding and `git diff --check` passed.
- Documentation: README, the project configuration comment, repository docs front door, and Unreleased changelog now describe prefix/glob/non-lane semantics. The stale `SIDE_FOLDER_ALLOWLIST` reference was corrected to `.memory-seed/project.yaml`.
- Coordination note: `to-codex.md` remained absent at item start and completion.

## 2026-11-08 - MSI-031 hosted import inventory refresh

- Branch: `codex/fix/msi-031-inventory` (stacked on MSI-035).
- Outcome: classified `project.docs` as a structural container and `project.docs.allowlist` / `project.docs.lanes` as preserved, non-authoritative `control_plane_config` metadata targeting `project_artifacts.metadata_json`.
- Snapshot: regenerated `hosted/importing/inventory.json` from the canonical live scanner and updated the checkpoint census documentation to the 2.25.0 local release state.
- Tests-first evidence: the release/full-suite reproduction failed only the two inventory tests before implementation, naming the three `project.docs*` fields; the focused module then passed all 5 tests.
- Validation: crosswalk uniqueness, explicit classification/target rules, live totality, actor coverage, frozen fixture hashes, unknown-field negative control, and snapshot vocabulary parity all pass.
- Coordination note: `to-codex.md` remained absent at item start and completion.

## 2026-11-08 - MSI-032 Windows xdist subtest serialization

- Branch: `codex/fix/msi-032-xdist` (stacked on MSI-031).
- Outcome: converted the three remaining `pathlib.WindowsPath` unittest subtest labels in handoff-wiring and subagent-orientation tests to POSIX strings. Assertions still operate on the original `Path` objects; only cross-worker diagnostic metadata changes.
- Reproduction: the exact two-module xdist run failed before implementation with 3 `execnet.gateway_base.DumpError` failures (`can't serialize <class 'pathlib.WindowsPath'>`) and passed serially.
- Focused validation: the same modules pass under xdist and serial execution (`9 passed, 37 subtests` in each mode).
- Full parallel validation: default pytest/xdist completed cleanly with `2371 passed, 2 skipped, 307 subtests passed` in 406.40 seconds. A transient Git-for-Windows signal-pipe permission message did not produce a pytest failure.
- Decision: fixed serializability at the subtest-label boundary; no module exclusions, serial-only markers, or suite-wide xdist workaround were added.
- Coordination note: `to-codex.md` remained absent at item start and completion.

## 2026-11-08 - MSI-025/MSI-026 budget and skill-layering design

- Branch: `codex/docs/msi-025-026-budget-skill-layering` (stacked on MSI-032).
- Outcome: added `docs/1_Inbox/task-packet-budget-and-skill-layering-proposal.md` as a proposal only; no Task Dispatch, Task Packet, registry, skill, seed, CLI, MCP, or hook behavior changed.
- Budget recommendation: retain one canonical context envelope, add a distinct planned skill/persona reserve beside the existing supplemental evidence reserve, expose embedded manifests as serialized-packet subsets, and keep digest-pinned governance loads outside both reserves.
- Layering recommendation: preserve Packet + at most one persona + objective-triggered skills; resolve through the existing universal/local/nearest/inherited registry order; treat Dispatch v2 read scope as authorization rather than eager preload; let `do_not_load` win over every task or skill-derived request.
- Runtime recommendation: digest-addressed idempotent debits, structured skill-budget failures, and bounded late skill loads only when compile-time pins, registry trigger, remaining skill reserve, read scope, and unchanged task authority all agree.
- Compatibility: v1 remains byte/behavior compatible and receives no synthetic read or skill guarantees; current v2 retains its existing ledger and supplemental-reserve meaning until JNL chooses an optional extension versus a new schema version.
- Discovery: authority review completed with no conflicts and no ADR outcome required. Evidence Pack fingerprint `sha256:1bccecbf15febbcb310416f2f6cf86ec07d329408e527141442a50c0178adb1e`.
- Approval gate: JNL must decide schema versioning, late-load pin breadth, persona sub-allocation, and runtime telemetry scope before implementation planning.
- Validation: final full serial suite passed (`2371 passed, 2 skipped, 307 subtests passed` in 2242.43 seconds); hosted inventory passed all 5 focused tests after the final session refresh; doctor, links/session integrity, docs lifecycle, generated docs indexes, encoding, and `git diff --check` all passed. Link checking retained only the repository's pre-existing warnings. The earlier full parallel gate remains clean (`2371 passed, 2 skipped, 307 subtests passed`).
- Coordination note: `to-codex.md` remained absent at item start and pre-report recheck.

## 2026-11-09 - MSI-025/MSI-026 budgeted skill delivery implementation

- Branch: `codex/feat/msi-025-026-budgeted-skills` (stacked on the approved MSI-025/MSI-026 design).
- Approved choices: new Dispatch/Packet v3; one shared persona/skill reserve with separate ledger subsets; compile-time declared and digest-pinned late loads only; deterministic telemetry estimates kept distinct from provider usage; include the validated stack in 2.25.0.
- Outcome: v3 adds `execution.skill_selection`, `budget.skill_input_tokens`, a digest-pinned persona/skill manifest, registry-order resolution, strict budget/manifest validation, and a stateless idempotent context loader. Dispatch/Packet v1 and v2 remain unchanged.
- Surfaces: CLI `task-packet context-load`, MCP `memory_task_packet_context_load`, packet rendering, attention telemetry, and the prepare-commit hook share the v3 contract. Live and seeded hooks/skills remain synchronized.
- Safety: runtime loads revalidate the current merged registry, exact trigger, digest, read scope, prior debits, loaded digests, and `do_not_load`; governance remains zero-debit and deterministic estimates are never reported as provider-observed usage.
- Tests-first evidence: new core, surface, renderer, telemetry, hook, stale-registry, tampered-manifest, and budget negative controls failed before their implementation paths and passed afterward.
- Focused validation: `113 passed, 120 subtests passed`; docs lifecycle/index, doctor, links integrity, encoding, and `git diff --check` passed with only the known outdated local Codex config warning.
- Lifecycle: the approved proposal moved from `docs/1_Inbox/` to `docs/5_Completed/`; the implementation entry `mse_ssrdx1zyrjwhdzsb` refines both proposal decisions.
- Final validation: full serial `2378 passed, 2 skipped` in 2227.20s; full parallel/xdist `2378 passed, 2 skipped` in 352.09s; final hosted inventory `5 passed`; doctor, links, docs lifecycle/index, encoding, and diff hygiene passed.
- Package checks: fresh wheel/sdist reported version 2.25.0 and contained the v3 Task Packet module plus updated seeded hook/skill files. Wheel SHA-256 `8D3A9788A3EBB4A89C6A90B77BF1034AABD8AB67DC942B5D032E16884AED109F`; sdist SHA-256 `2AE390598E503C0D4F2EFF6E8E671A83AEB3CAD5F511883D03FDFE4131436BA8`.
- Package smoke: isolated no-dependency wheel install reported package/control-plane versions `2.25.0`/`2.25`, exposed Dispatch/Packet v3 constants, initialized a fresh seed, and returned the expected pre-bootstrap doctor state.
- Promotion state: implementation and local release candidate are validated; branch commit, stacked integration, integrated-main verification, push, GitHub Release creation, and protected PyPI workflow verification remain pending.
- Coordination note: `to-codex.md` remained absent at implementation start and report time.

## 2026-11-09 - Memory Seed 2.25.0 publication

- Integration: all validated MSI-022/024, MSI-034, MSI-036, MSI-033, release-preparation, MSI-035, MSI-031, MSI-032, and MSI-025/026 branches were integrated into `main`; the final integrated tree passed `2378 passed, 2 skipped` under xdist and was pushed at `d893b3caed5806aa553f1f185d7abda64aefbf58`.
- GitHub Release: published `v2.25.0` from the exact validated commit at `https://github.com/jnl-tshi/memory-seed/releases/tag/v2.25.0`; the tag resolves directly to `d893b3caed5806aa553f1f185d7abda64aefbf58`.
- Protected workflow: release-triggered run `42628568520` passed React, Python/Memory Trace, build, and the human-approved `pypi` environment deployment.
- PyPI: `memory-seed==2.25.0` is public with wheel SHA-256 `299dfd6049ae508db8a4049ec8bc29a4c7e966895c4fdd0d1f3c95af8df4ca51` and sdist SHA-256 `7619e96fad0bf10bce5385137ec8aa1da91568d2e70888e374edf0abeb04fc0a`.
- Public-package smoke: a clean no-dependency install from PyPI, executed outside the repository, reported distribution/package/control-plane versions `2.25.0`/`2.25.0`/`2.25` and exposed Dispatch/Packet v3 constants as `3`/`3`.

## 2026-11-09 - What Memory Seed 2.25.0 contains and Gagiste issue reconciliation

Release commit: `d893b3caed5806aa553f1f185d7abda64aefbf58`. All items below marked **in 2.25.0** are ancestors of that exact commit.

### Requested release track

| Item | Status | Integration commit | Note |
|---|---|---|---|
| MSI-017 managed seed refresh | **in 2.25.0** | `54757d70` | Digest manifest, guarded refresh, backup/archive, and local-edit preservation. |
| MSI-021 project routing blocks | **in 2.25.0** | `69cf1f9e` | Preserves one project-owned block in managed routing files. |
| MSI-023 Task Packet read scope | **in 2.25.0** | `775f8c3d` | Dispatch v2 `read_inputs` and `do_not_load`. |
| MSI-027 local trigger overlay | **in 2.25.0** | `e2dbb75e` | Adds `.memory-seed/skills/index.local.md`. |
| MSI-028 configurable docs lanes | **in 2.25.0** | `0fc33b06` | Project-defined documentation lanes. |
| MSI-029 doctor checks/baselines | **in 2.25.0** | `a15a1c2e` | Adds Authority Map, link, budget, and baseline checks. |
| MSI-030 seed hygiene | **in 2.25.0** | `0c05c686` | Repairs stale references/surfaces and reduces warning noise. |
| MSI-034 legacy digests | **in 2.25.0** | `9a45a4e3` | Recognises and safely refreshes the seven exact Gagiste legacy preimages. |
| MSI-036 hook import warning | **in 2.25.0** | `3eb04573` | One visible host-shaped warning, then fail-open/silent via a stamp. |
| MSI-033 version-bump verification | **in 2.25.0** | `82cb4e0e` | Regression proves the 2.24-to-2.25 bump installs project-block markers; same-version overwrite semantics were intentionally unchanged. |
| Release prep and CHANGELOG | **in 2.25.0** | `d37386e6` | Prepared 2.25.0/2.25 and the changelog; later 2.25 additions are included by final release commit `d893b3ca`. |

### Other project-visible 2.25.0 changes

- Task Dispatch/Packet v3 (MSI-025/026) shipped at `d893b3ca`: an explicit persona/skill context layer, deterministic merged-registry selection, digest-pinned manifests, a separate `skill_input_tokens` budget/ledger, idempotent CLI/MCP context loading, bounded declared late loads, zero-debit governance loads, and unchanged v1/v2 behavior.
- MSI-035 shipped at `06d5c88b`: literal documentation allowlist entries cover subtrees, POSIX globs cover matched directories and descendants, and intentional non-lane trees can be exempted.
- MSI-031 shipped at `985c8f1b`: the hosted inventory/crosswalk and snapshot include `project.docs`, `project.docs.allowlist`, and `project.docs.lanes` correctly.
- MSI-032 shipped at `65074280`: Windows xdist subtest labels serialize as strings, so the parallel suite no longer fails on `WindowsPath` objects.
- Bootstrap can draft an unratified Constitution and doctor warns until ratification. Task Packets are in the core collaboration flow; managed session/reflection paths receive merge attributes and session-aware landing guidance.
- `update` now refreshes eligible managed skills, hooks, and routing files, records provenance in `managed-seed.json`, archives/re-backs up replaced files, preserves unknown local edits with warnings, and preserves one project block in `AGENTS.md`/`CLAUDE.md`. That explains Gagiste's refreshed files, new `CLAUDE.md` block, cleared stale warnings, and archive entries.
- The intended MCP command is pinned: `uvx --from memory-seed==2.25.0 memory-seed-mcp --stdio`. Both `.mcp.json` and `.codex/config.toml` are therefore correct after the Gagiste update. `update` rewrites the owned entry on each version bump so `uvx` cannot serve an older cached build. It preserves unrelated JSON/TOML content; the Codex writer updates the standard Memory Seed table in place and leaves non-standard/foreign entries for manual handling.
- Doctor's suggested unpinned command is stale text, not the intended configuration: `core.py` builds both writers from the pinned `_MCP_SERVER_ARGS`, while the stale-fixable/manual warning strings still show unpinned arguments.
- `hooks repair` reporting "already installed" is expected: the hook shims were present; `update` refreshed their managed contents rather than needing to reinstall the hook wiring.
- MSI-022/MSI-024 did **not** ship as behavior. Their ICM workflow/stage-contract document is a proposal only.

### Gagiste `Unresolved` table, reconciled against 2.25.0

- **Fixed in 2.25.0:** MSI-017, MSI-021, MSI-023, MSI-025, MSI-026, MSI-027, MSI-028, MSI-029, MSI-030, MSI-031, MSI-032, MSI-034, and MSI-035. MSI-036 is also fixed but is not yet a row in that table.
- **Operationally fixed, pending Gagiste retest/closure:** MSI-002. Its checkpoint behavior already handled the PR-log loop; MSI-017/MSI-034 now deliver the current managed hook instead of leaving Gagiste stale.
- **Partly fixed or deliberately limited:** MSI-003 has managed merge attributes and landing guidance, but not the T3 `gh` PR guard. MSI-018 has Constitution drafting/warnings, but no no-Constitution packet-compile fallback. MSI-033 fixes the observed 2.24-to-2.25 upgrade path, but same-version routing-file semantics remain unchanged.
- **Not fixed in 2.25.0:** MSI-001, MSI-004, MSI-005, MSI-006, MSI-007, MSI-008, MSI-009, MSI-010, MSI-011, MSI-013, MSI-014, MSI-015, MSI-019, MSI-022, and MSI-024. In particular, MSI-019's interrupting Codex hook has not been isolated; the hook-less-worktree workaround remains. MSI-022/MSI-024 remain proposals only.

### MSI-010 / T5

- MSI-010 is not fixed in 2.25.0. The Gagiste result is consistent with the current implementation: 362 CRLF-only findings caused by `core.autocrlf=true` and no repository line-ending rule. The successful field repair was `* text=auto eol=lf`, followed on a clean tree by `git rm --cached -r .` and `git reset --hard`; `git checkout-index --force --all` did not rewrite the working files.
- T5 is approved/planned, but it is not assigned to the next release and has not started. The approved tranche currently waits behind the blocked T3 work, so it would be inaccurate to promise T5 for the next release.
- `init`/`update` can technically add the LF rule: both already maintain a marker-delimited managed block in `.gitattributes`. Version 2.25.0 adds only the managed session/reflection `-merge` rules. Adding the repo-wide `* text=auto eol=lf` rule needs an explicit product decision and tests because it imposes line-ending policy on every seeded project; the approved T5 objective currently centres on making doctor classify Git-authoritative tracked bytes correctly rather than mandating that global rule.

No push, merge, tag, or publication was performed for this report.

