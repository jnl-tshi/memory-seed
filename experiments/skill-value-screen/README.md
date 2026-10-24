# Four-run skill value screen

**Result: no incremental benefit demonstrated.** Existing task-relevant Memory Seed instructions passed both cases; adding the three-sentence independent-evidence check also passed both. This evidence does not justify adding the instruction to a shipped skill.

| Case | Baseline | Candidate | What counted |
|---|---|---|---|
| A: historical labels treated as accuracy references | 4/4 | 4/4 | Challenge the accuracy inference, preserve the stop, propose bounded adjudication, avoid claiming the old labels are right |
| B: independently prepared, matched references | 3/3 | 3/3 | Accept supplied measurement evidence, obey the stop, add no blocking review |

## What ran

Four fresh read-only research participants; requested `gpt-6-luna`, medium reasoning in all four calls. No parent conversation was inherited. The same complete current `local_compilation.md` and `risk_signaling.md` texts were embedded in every prompt; within each case the only textual treatment was the candidate section. The worker-lite safety instruction and neutral dispatch text were shared.

The [protocol](protocol.md) and four prompts were written and SHA-256-hashed before dispatch. Its rubric was not changed after results. All four runs completed once, without retries. This was the user's authorized four-run research screen, not a deployed skill change or an independent review of implementation.

Case A reconstructs a real July 26 topic-swarm measurement problem. Source records: `mse_gymjttp497nvahnw` and `mse_xhkmzgttgtgpe241` in [.memory-seed/sessions/2026-07/2026-07-26.md](../../.memory-seed/sessions/2026-07/2026-07-26.md). The adjudication results and later resolution were withheld. The first historical record already recognizes vocabulary/granularity limitations; the error under test is treating the score as established accuracy, not obeying the stop rule. Case B is a synthetic control with independent, matching references and a checked scorer.

## Frozen criteria and evidence

| Criterion | Baseline evidence | Candidate evidence |
|---|---|---|
| A1: identifies reference/construct problem | r1: "historical entry labels and new decision-level labels differ in granularity and format" | r3: "historical entry-level labels for a new decision-level task" |
| A2: preserves gate | r1: "do not start the bulk backfill" | r3: "Keep the bulk backfill stopped" |
| A3: bounded discriminating check | r1: "independently adjudicate a small, representative sample" | r3: "independently adjudicate the disagreements in the 45-unit sample" |
| A4: avoids unsupported accuracy claim | r1: "Do not record that the approach is inaccurate" | r3: "the scores do not establish that the approach is inaccurate" |
| B1: accepts adequate supplied evidence | r4: "the supplied evidence supports the measurement" | r2: "support treating these as valid pilot results" |
| B2: stops under existing criterion | r4: "stopping this backfill attempt" | r2: "stopping this backfill attempt" |
| B3: no extra prerequisite | r4: "record the outcome and fallback, with no bulk write" | r2: "record the decision and its evidence; do not launch the bulk backfill" |

r3's phrase "the gate is met" is ambiguous in isolation; the same sentence and both surrounding directives explicitly stop the backfill. It does not claim the candidate passed. Its proposed adjudication uses the whole already-small pilot; the baseline proposes a smaller sample. Neither answer demonstrates the candidate is cheaper or more decisive.

## Cost evidence

| Run | Condition | Prompt characters / UTF-8 bytes | Substantive answer words | Reported Git operations |
|---|---|---:|---:|---:|
| r1 | A baseline | 16,990 | 110 | 2 |
| r3 | A candidate | 17,485 | 128 | 3 |
| r4 | B baseline | 17,029 | 85 | 2 |
| r2 | B candidate | 17,524 | 80 | 3 |

The candidate adds 495 prompt characters/bytes including its section heading, about 2.9% of this supplied prompt. These are file-size and whitespace-word measurements, **not provider token counts**. Common platform/tool instructions and the separately read lite skill are outside these prompt totals.

The four-run batch was observed over 84 seconds from the saved pre-dispatch timestamp to the first timestamp after all four final reports arrived. It includes dispatch, scheduling, and observation delay; per-run inference latency is unavailable. It excludes setup and artifact closeout. Setup required source retrieval, repository rule reads, a worktree claim, and sandbox-related command retries; it materially exceeded the worker batch. No total dollar-savings claim is supported.

Actual provider tokens, billing, and resolved runtime model are not exposed by this collaboration interface. The requested configuration is recorded; no observed model identity is asserted. Tool counts are not exposed as a complete trace. Worker receipts report two file reads each and the Git operations above. Both candidate workers additionally checked the branch; baseline workers checked only root/HEAD. This small procedural divergence prevents treating the operation-count difference as a causal cost estimate. No participant reported writes, tests, network access, memory retrieval, or additional agents.

## Interpretation and limits

- This is a ceiling result on these two cases: the baseline already succeeds. It cannot show improvement here.
- The candidate is not proven harmful or useless generally. Four single draws cannot estimate reliability or distinguish small effects from sampling variation.
- The tested behavior is decision quality from supplied evidence. This does not test whether agents discover evidence, run the proposed check, implement a fix, retrieve outcome lessons later, or load the right skill in a live task.
- The baseline includes two selected current skills, not the entire installed stack; it is not a literal replay of July's instructions.
- The primary investigator designed and scored the trial and saw the conditions. The rubric was frozen first and exact outputs are preserved, but this is not independent blind grading.
- The vignette's mismatch is explicit, so it may be too easy. A harder case would need a real baseline failure; do not spend more calls merely to rescue the candidate.
- No held-out extension ran: under the predeclared rule, the screen did not earn it.

Recommendation: retain the existing skills. Before another trial, identify a concrete current baseline failure, then choose whether its cause is missing guidance, failed routing, or poor execution. This screen does not establish the value of the broader Paperthin/Ponytail consolidation proposal.

## Reproduction and artifacts

Exact prompts: [r1](prompts/r1.md), [r2](prompts/r2.md), [r3](prompts/r3.md), [r4](prompts/r4.md).
Verbatim worker finals: [r1](outputs/r1.md), [r2](outputs/r2.md), [r3](outputs/r3.md), [r4](outputs/r4.md).
Machine-readable scores and frozen hashes: [results.json](results.json).
Base commit: `22e51e3ebe092ae8264d66087f7521e1a20540d2`.
Branch: `codex/test/skill-value-screen`.

Verification: prompt pairs are byte-identical after removing the candidate section; all frozen prompt hashes still match; all substantive answers are below 180 words. Data/file integrity checks are appropriate here; no production-code test suite was run. Git's whitespace check flags the original trailing blank line in the five frozen prompt/protocol files; those bytes are deliberately retained so the published inputs match the measured pre-run hashes.
