# <Plan title: what changes, in plain words>

<!--
jnl-mode plan template. The top half is for the user and follows pstack's plan shape. The JSON block
at the bottom is Memory Seed's plan-dispatch block, which `memory-seed task-packet from-plan` turns into
one Task Dispatch per task.

Order of work:
1. Fill in everything except `approval_reference`, and show the plan to the user.
2. When the user approves, append a session entry that records the approval as a record labelled
   `Decision` (`#### D1 - Decision: ...`). An entry on the task branch is fine. Evidence references
   may also name `Documentation` records once the installed Memory Seed includes fba08a79; older
   releases refuse them with `missing_required`.
3. Put that decision's reference (`mse_<id>:dN`) in `approval_reference`.
4. Run `memory-seed task-packet from-plan --plan <this file>`, then `task-packet render` for each task.

A one-task or mechanical change does not need this template or a packet. Use jnl-mode's short brief.
-->

## Goal

<One or two sentences: what the user gets, and what "done" means.>

## Behaviour this plan approves

<!-- Anything a worker does outside this list needs the user's approval first (jnl-mode, Approval gates). -->

- <Observable behaviour 1>
- <Observable behaviour 2>

## Changes that need naming here

<!-- New dependency, database change, change to CI or the agent workflow. Write "None" if none. -->

- <Change, and why>

## Tasks

| Task | Does | Files it owns | Depends on | Checked by | Several valid designs? |
|---|---|---|---|---|---|
| T1 | <behaviour> | `<path>` | none | `<command>` | no |
| T2 | <behaviour> | `<path>` | T1 | `<command>` | no |

## Checks

- Local CI: `<the project's local check command>`
- Front-end: Playwright screenshots, failure report and first-success report, if the plan touches UI.
- Whole branch: `thermo-nuclear-review` before landing.

## Landing

<The route from the project's `integration_mode`: local merge, or push, PR and merge.>

## Plan dispatch

```json
{
  "schema": "memory-seed/plan-dispatch",
  "version": 1,
  "defaults": {
    "project_context": {
      "project_type_and_purpose": "<one sentence: what the project is>",
      "relevant_subsystem": "<one sentence: the part this plan touches>",
      "task_fit": "<one sentence: what this plan delivers>",
      "downstream_use": "<one sentence: who or what relies on the result>",
      "non_goals": [
        "Do not push, merge, open PRs or clean up worktrees; the orchestrator lands the work.",
        "Do not install dependencies or download files the plan does not name."
      ]
    },
    "execution": {
      "role": "worker",
      "persona": "developer",
      "capability_tier": "frontier",
      "forbidden_files": [
        ".memory-seed/policy.md",
        ".memory-seed/index.md"
      ],
      "output_contract": [
        "Treat each task's edit_ownership paths as its complete allowed_files set.",
        "Write the failing test first and keep its output, then make it pass; report both.",
        "Commit only on your own branch. If the sandbox refuses a git write, stop and report the exact error; the orchestrator commits.",
        "Write the full report to .audit/<plan>/<task>-report.md and reply in under 15 lines."
      ]
    },
    "retrieval": {
      "profile": "implementation",
      "profile_version": 1,
      "overrides": {
        "selectors": { "pinned": [] },
        "filters": { "paths": [], "topics": [] },
        "limits": { "max_entries": 40, "max_tokens": 12000 },
        "output": { "include_resolution_trace": true, "include_excerpts": false }
      }
    },
    "budget": {
      "supplemental_input_tokens": 4000,
      "output_tokens": 6000,
      "over_soft_cap": "fail",
      "over_soft_cap_reason": null
    },
    "packet_version": 2,
    "memory_update_policy": "orchestrator"
  },
  "objectives": {
    "T1": "<What T1 delivers, in one or two sentences.>",
    "T2": "<What T2 delivers, in one or two sentences.>"
  },
  "implementation_plan": {
    "approval_reference": "<mse_id:dN of the session decision that records the user's approval>",
    "tasks": [
      {
        "id": "T1",
        "acceptance_observables": ["<what someone can see when T1 is done>"],
        "edit_ownership": [{ "path": "<path>", "line_range": [1, 10000] }],
        "dependencies": [],
        "evidence_references": ["<mse_id:dN this task rests on; the approval reference will do>"],
        "verification": ["<command>"],
        "replan_conditions": ["<a finding that means the plan must change>"]
      },
      {
        "id": "T2",
        "acceptance_observables": ["<what someone can see when T2 is done>"],
        "edit_ownership": [{ "path": "<another path>", "line_range": [1, 10000] }],
        "dependencies": ["T1"],
        "evidence_references": ["<mse_id:dN this task rests on; the approval reference will do>"],
        "verification": ["<command>"],
        "replan_conditions": ["<a finding that means the plan must change>"]
      }
    ],
    "test_strategy": {
      "tests": ["<test file or suite>"],
      "alternative_checks": ["git diff --check"],
      "exceptions": [],
      "tests_before_behavior_change": true,
      "behavior_changes": true
    }
  }
}
```
