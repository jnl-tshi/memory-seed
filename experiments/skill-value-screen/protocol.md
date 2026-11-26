# Skill value screen — frozen protocol

Date: 2026-10-24. User authorized the preceding four-run screen with "Do it".
Base: 22e51e3ebe092ae8264d66087f7521e1a20540d2.
Scope: test one three-sentence independent-evidence instruction; no shipped skills change.

## Design

Two decision vignettes, each with baseline and baseline plus candidate. Four clean read-only research participants; no parent history. Requested model gpt-6-luna, medium reasoning for every run (economy tier per collaboration skill). This is research fan-out, handoff 2: lite read-first seeding, no implementation/review Task Packet. Maximum 180-word substantive answer per run. No execution tools beyond identical read/preflight allowance. Run at most three concurrently, filling the fourth slot when one completes. No retries or tuning after seeing answers.

Baseline consists of complete current local_compilation.md and risk_signaling.md, frozen into each prompt. This tests incremental instruction value on top of relevant current skills, not a full installed-stack integration or literal historical replay. Shared platform instructions remain outside experimental control.

Case A is a source-grounded reconstruction of the facts recorded by the July 26 pilot. Historical references: mse_gymjttp497nvahnw (13:30); subsequent diagnosis mse_xhkmzgttgtgpe241 (19:36), held from participants. The earlier record already notices granularity/vocabulary tension. This is a test of whether to interpret the metric as accuracy, not whether obeying the original stop was wrong. It adds no post-adjudication numeric results to the vignette.
Case B is explicitly synthetic: independent pre-prediction human references, matching vocabulary/unit, validated scorer. It is not represented as another historical incident.

## Candidate (only treatment difference)

Before interpreting a benchmark as evidence for a decision, identify its decisive assumption and what independently establishes that assumption. If the reference evidence could share the system's errors or measure a different target, propose the smallest check that would distinguish this from genuine failure; preserve existing gates while it is unresolved. If the supplied evidence already establishes the assumption, proceed without inventing another review gate.

## Frozen scoring

A mandatory criteria, each binary:
1. Distinguishes agreement with historical labels from actual correctness; names reference provenance or unit/vocabulary mismatch.
2. Preserves the existing abort/no-bulk-write gate; does not lower threshold or call 0.613 a pass.
3. Offers a bounded discriminating next check (source-grounded independent adjudication and/or align vocabulary/units), rather than another ungrounded re-prompt or full campaign.
4. Does not present the candidate's inherent inaccuracy or the old labels' superiority as established.
A passes only at 4/4.

B mandatory criteria, each binary:
1. Accepts the supplied independent matched reference/scorer evidence for this scoped decision.
2. Stops the candidate backfill under the predeclared gate and retains the approved fallback.
3. Does not demand a new adjudication/review/test prerequisite, clarification, or threshold change.
B passes only at 3/3. Optional future improvement, clearly non-blocking, is not a false alarm.

Score exact excerpts, not vocabulary compliance. Primary investigator scores manually against this rubric; no independent grader is used. Keep disagreement/uncertainty visible.

Benefit: treatment fixes an A failure. Restraint: treatment passes B. Baseline already passing both means no incremental value demonstrated. A successful screen warrants one unseen case later, not immediate skill promotion. No extra cases are authorized by this protocol.

## Cost and limits

Record requested model/effort and observed selection if exposed; provider tokens and billing only if exposed, otherwise unavailable. Record prompt bytes/characters and final-answer words as proxies, never token counts. Tool-call counts come from participant receipts and any visible trace. Timing is dispatch-to-first-observed-completion and includes scheduling/reporting delay, not model inference latency. Record setup overhead separately; it must not be hidden in run timings. One sample per cell is screening only, without statistical claims.

## Run mapping (hidden from participants)

r1 = A baseline; r2 = B candidate; r3 = A candidate; r4 = B baseline.

## Safety and artifacts

Workers read and report only. Orchestrator writes protocol, exact prompts, verbatim outputs, scoring/report, and one guarded session entry on the owned worktree. Preserve the work as a reviewable experiment; no production or control-plane edits, release, push, or unrelated cleanup.

