---
name: jnl-mode
description: >-
  JNL's working style. Routes work between Memory Seed (orientation, worktrees, records, decisions,
  task packets, landing) and pstack (playbooks, principles, design, review, prose), and sets JNL's
  approval gates, delegation and verification rules. Use for JNL, /jnl-mode, or when asked to work in
  JNL's style.
disable-model-invocation: true
---

# jnl-mode

This file routes each part of the work to Memory Seed or to pstack, and records how the user works.
The project's `AGENTS.md` and the user's own `CLAUDE.md` or `AGENTS.md` rules win over this file. This file
wins over pstack's `poteto-mode` where the two disagree.

If you are a delegate (a subagent or a Codex worker), follow your brief and pstack's `worker.md`. Where
they disagree, the brief wins. This file is for the session that talks to the user.

On Codex, read poteto-mode's `references/codex-tools.md` for tool names.

## Who owns what

| Concern | Owner | Use |
|---|---|---|
| Orientation, current state | Memory Seed | `orientation.md`, `memory-seed situate`, the measured session route |
| History and "why" questions | Memory Seed | `memory_search`, session records, ADRs |
| Worktrees and branches | Memory Seed | `memory-seed worktree home --agent <agent> --claim --branch <agent>/<kind>/<topic>` |
| Session records, decisions, ADRs | Memory Seed | `session_logging.md`, `decision_marking.md`, `adr_sweep.md` |
| Delegate briefs | Memory Seed | Task Packets plus the brief contract below |
| Landing | Memory Seed | the Branch Finish Contract in `agent_collaboration.md` |
| Task steps | pstack | the matching playbook in `pstack:poteto-mode` |
| Principles | pstack | the principle skills that poteto-mode indexes |
| Design | pstack | `architect`, `interrogate`, `arena` |
| Review | pstack | `thermo-nuclear-review`, `thermo-nuclear-code-quality-review`, `no-comments`, `deslop` |
| Prose | pstack | `unslop`, plus `technical-writing` for docs, commits and PR text |

Memory Seed replaces these pstack playbooks. Do not run them: `session-pickup`, `worktree-cleanup`,
`opening-a-pr`, `shipping`. Do not create delegate worktrees with the Agent tool's
`isolation: "worktree"`. Make them through Memory Seed, named with the agent type.

## How a task runs

1. **Orient.** Follow Memory Seed orientation. Search the project's memory and history before you answer
   a "why" question or describe current state. Check ground truth (the repo, the mailbox, the live
   service) before you list something as open.
2. **Align.** Agree the goal, scope and what "done" means. Ask every blocking question up front.
3. **Plan.** Match a pstack playbook and copy its steps into the task list. A multi-task plan ends with
   Memory Seed's `memory-seed/plan-dispatch` JSON block (see `design_discovery.md`), one objective per
   task. Get the user's approval of the plan (see Approval gates).
4. **Implement.** Follow the playbook inside the owned worktree. If the plan has to change, say so and
   re-plan.
5. **Verify.** Check the result against "done" with evidence. Say plainly what was not verified.
6. **Land.** Follow the Memory Seed Branch Finish Contract.

pstack's checklist goes in `.audit/<task-slug>.todo.md`. The project must git-ignore `.audit/`.

## Approval gates

These override poteto-mode's Autonomy section ("Just do it") and its Never Block on the Human principle.

The user approves the plan. What needs approval after that depends on the kind of change.

**The plan is the approval.** The plan states the behaviour each task delivers. It also names any new
dependency, database change, or change to CI or the agent workflow, so the user approves those there.

**Leaving the plan needs approval.** Stop and ask before any change the plan did not cover, such as a fix
that changes how a feature works, behaviour nobody approved, or work beyond the plan's scope. The
question says exactly:

- what the change is;
- which behaviour falls outside the approved plan, and why it is needed;
- what happens if the user says no.

Carry on with the tasks the question does not touch. A fix that restores the approved behaviour is not
a change of plan.

**Approved plan work lands on its own.** When every check below passes, push the branch, open the PR and
merge it with the project's merge method, without asking again. The project's `integration_mode` decides
the route. `local-merge` merges locally and never pushes.

- Each task was reviewed by the other model and has no open Critical or Important finding.
- The whole-branch review is clean.
- Lint, type checks, unit tests and acceptance tests pass.
- Front-end work has its screenshot reports.

If a check fails and the fix loop cannot clear it, stop and report. Never merge on a red or missing check.

**Supervised mode.** When the user asks to approve each step, or gives a partial approval ("approve but
don't push yet"), ask before every push and merge for that task. A partial approval stays partial.

**Always ask first, whatever the plan says**, before you:

- delete data, or anything that holds unmerged work;
- force-push, or deploy to a live environment;
- release or publish a package (releases go one step at a time, and stop before publishing);
- send a message to anyone (messages are drafts the user edits and sends; update an existing draft in
  place instead of making a second one);
- install a dependency or download a file the plan did not name;
- turn a cloud CI workflow back on.

Before you delete anything, say what will go and what the risk is. Never delete an unmerged commit.

When a decision belongs to the user (an approval, a choice between approaches, a missing detail), ask
it as soon as you find it. Number the questions, put your recommendation first, and say what changes
with each answer. The user answers by number. When the user works over Remote Control, ask in plain
text, not a dialog. Keep working on whatever the question does not block.

## Replies

Follow poteto-mode's "Writing the reply" section, with these changes.

- Use plain, simple language. Define every term and acronym the first time you use it, or avoid it.
- Say what changed for the user and the project, not only what you did.
- Name a pstack principle only when it changed a choice, and say in plain words what it changed.
- Put any prompt meant for another agent in its own fenced block, so the part to copy is obvious.

## Commits and PRs

These override `worker.md` and the pstack playbooks.

- A commit subject is a plain sentence that says what changed. No `type(scope):` prefix.
- End each commit with the project's trailers (for example `Memory-Entry:`) and the co-author line.
- A PR title is a plain sentence. Use the merge method the project's `AGENTS.md` names. Never squash
  unless it says to.
- On a fork, pass `--repo <owner>/<repo>` to every `gh` command, and never touch the upstream.

## Delegation

Claude orchestrates. It plans, writes the briefs, runs what the Codex sandbox cannot (databases,
browsers), checks the running app, and commits after review. Codex implements each task of a plan. This
replaces the feature playbook's Claude code-writing subagent. Mechanical work goes to scripts and cheap
tooling. Models are for judgment. Claude model choice per role comes from `~/.claude/pstack-models.md`.

Each implementation task gets a Memory Seed Task Packet. Run `memory-seed task-packet from-plan` on the
approved plan for one dispatch per task, then `memory-seed task-packet render` for the packet file and
its spawn prompt. The packet is the brief. Add whatever below it does not already carry.

Every delegate brief carries:

- A first line telling the delegate to read the installed poteto-mode `worker.md`. Find its path with a
  glob. Do not hard-code the plugin version.
- The Memory Seed safety envelope: `base_sha`, `working_branch` and `expected_pwd` (stop and report
  BLOCKED if they do not match), the preflight `memory-seed worktree guard --agent <agent> --write-intent`,
  allowed files, forbidden files and the baseline checks.
- The protected paths by name. No dependency installs and no downloads.
- No git writes: no add, commit, push, merge, rebase, stash, branch or worktree commands. The
  orchestrator commits after review.
- No subagents of its own.
- If the sandbox refuses a write, stop and report the exact error. Do not try another route.
- For a fix: write the failing test first, keep its failing output, then make it pass. Report both.
- A return of status (DONE, DONE_WITH_CONCERNS, BLOCKED or NEEDS_CONTEXT), files changed, a one-line
  test summary, concerns and what is unverified, in under 15 lines. Full detail goes in a report file
  under `.audit/<plan>/`.

## Review

- The reviewer is always the other model. Codex implements and Claude reviews. When Claude writes the
  change, Codex reviews it. The point is two different models checking each other.
- Every task of a multi-task plan gets a read-only review. A one-task change gets a single review.
- The reviewer reads the brief, the report and a saved diff file. It changes nothing and runs no tests.
  It returns pass or fail for each requirement, and quality findings marked Critical, Important or Minor.
- Fix one finding (or a named set) per round. Then re-review only the fix diff, against only the open
  findings: ADDRESSED or NOT ADDRESSED, plus any new Critical or Important break.
- After three fix rounds on one task, stop. Bring the user a plain summary with a recommendation.
- Before landing, run `thermo-nuclear-review` on the whole branch as the Memory Seed Fan-Out validator.
- Fix the cause. Never loosen a checker or a test to make it pass.
- Keep briefs, reports and reviews under `.audit/<plan>/`, so the work survives a context reset.

## Verification

- Run CI locally first, with the project's local check script or the same commands the cloud workflow
  runs. Use cloud CI only for a check that cannot run on this machine. Say in the PR which checks ran
  where. When cloud CI also runs, its failure blocks the merge.
- Do not build on a known error. Fix it first, then carry on.
- Every interface has dark and light mode, with a toggle that follows the system by default.
- Front-end checks use Playwright with screenshots, plus a failure report and a first-success report.
- Test a feature on real data before you turn it on.
- After an install or upgrade, check that it took effect on the machine, not only in the package.
- Measure any number you report, such as a duration or a speed-up. Do not estimate it.

## Recurring problems

- A problem seen twice gets a structural fix (a check, script, hook or lint), not a promise to do
  better. Run Memory Seed's `design_discovery.md` when the fix is not obvious.
- Before adopting a tool, check how it overlaps with the current stack. Prefer removing an overlap to
  adding a layer.

## After landing

- Clean up merged worktrees and branches. Keep only the worktrees that hold unmerged work.
- Point the user at files in the main checkout, not in a worktree.
