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
`shipping`. The playbook `~/.agents/playbooks/jnl-feature.md` changes pstack's feature, bug-fix and
opening-a-pr steps to use Memory Seed worktrees, Task Packets, Codex workers and Memory Seed landing.
Run poteto-mode's `scripts/check-playbooks.mjs` after every pstack upgrade. It fails when an upgrade
rewrites a step that playbook changes.

## How a task runs

1. **Orient.** Follow Memory Seed orientation. Search the project's memory and history before you answer
   a "why" question or describe current state. Check ground truth (the repo, the mailbox, the live
   service) before you list something as open.
2. **Align.** Agree the goal, scope and what "done" means. Ask every blocking question up front.
3. **Plan.** Match a pstack playbook and copy its steps into the task list. Write a multi-task plan from
   `plan-template.md` (next to this file). It carries Memory Seed's plan-dispatch block. Get the user's
   approval (see Approval gates). Record the approval in a session entry as a `Decision` record, and
   put its reference in the plan. Packets can also pin `Documentation` records as evidence, from
   Memory Seed 2.25.1 onwards.
4. **Implement.** Follow the playbook inside the owned worktree. If the plan has to change, say so and
   re-plan.
5. **Verify.** Check the result against "done" with evidence. Say plainly what was not verified.
6. **Land.** Follow the Memory Seed Branch Finish Contract.

Each record has one home:

- `.audit/<plan>/` is scratch for one run: pstack's checklist, worker reports, reviews and the decision
  trail. The project must git-ignore `.audit/`.
- Memory Seed session entries are the durable record. Write one when a task finishes and one at landing.
  This also keeps the session-log hook quiet.
- Run `show-me-your-work` only on unattended runs.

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
- A PR title is a plain sentence. The body keeps pstack's headings (Why, What changed, Scope, Tradeoffs,
  Blast Radius, Verification) and says which checks ran locally.
- Open and land PRs through Memory Seed (`session open-pr`, `session integrate`). Memory Seed has no
  command that merges a hosted PR. Use `gh pr merge` only when the project's `AGENTS.md` or
  `.memory-seed/policy.md` names it, with its merge method, and only for a PR that `session open-pr`
  opened. Never squash unless it says to.
- On a fork, pass `--repo <owner>/<repo>` to every `gh` command, and never touch the upstream. Check
  `gh repo set-default --view` names the fork: `session open-pr` uses `gh`'s default repository.

## Delegation

Claude orchestrates. It plans, writes the briefs, runs what the Codex sandbox cannot (databases,
browsers), checks the running app, and commits after review. Codex implements each task of a plan. This
replaces the feature playbook's Claude code-writing subagent. Mechanical work goes to scripts and cheap
tooling. Models are for judgment. Claude model choice per role comes from `~/.claude/pstack-models.md`.

Each task of an approved plan gets a Memory Seed Task Packet. Run `memory-seed task-packet from-plan`
for one dispatch per task, then `memory-seed task-packet render --handoff implementation` with a binding
file for the worker's worktree. The packet is self-contained, so the worker skips Memory Seed
orientation. It is larger than a hand-written kickoff (about 4,500 tokens against about 500 in slice B),
and a Codex task's cost is mostly its turns (slice B runs used 0.5 to 5 million input tokens each). A
packet pays off only if its pinned evidence saves the worker exploratory reads. Measure that per task.

The kickoff has four parts, in this order:

1. `Read <path>/worker.md before anything else.` The path is the installed poteto-mode folder. Find it
   with a glob. Do not hard-code the plugin version.
2. `This kickoff explicitly overrides worker.md where the two differ: the Task Packet below is your
   brief, its preflight runs before any other action, its Return section is your report format, you open
   no PR, and anything outside its scope or acceptance stops with NEEDS_CONTEXT instead of a choice you
   report afterwards.` (worker.md lets a kickoff override it only when it says so in so many words. Its
   "make any choice you can undo" rule would otherwise let a worker build unapproved behaviour.)
3. The rendered packet prompt.
4. What the packet lacks: the protected paths, no dependency installs or downloads, no subagents of its
   own, the failing test first with its output kept, the report file under `.audit/<plan>/`, and a reply
   under 15 lines.

Git writes follow the packet. The worker commits only on its own branch and never merges, pushes or
cleans up. If its sandbox cannot write git objects, it stops and reports the exact error, and the
orchestrator commits. A worker never tries another route around a refused write.

Dispatch Codex with `codex exec -C <worktree> -s workspace-write -m <model>`, and set its effort for
each task. The orchestrator runs the checks the Codex sandbox cannot, such as the database and the
browser.

A one-task or mechanical change gets no packet. Its brief starts `Read
.memory-seed/skills/subagent_orientation.md first and follow it.`, then gives the goal, the files, the
check and parts 1, 2 and 4 of the kickoff above.

## Review

- The reviewer is always the other model. Codex implements and Claude reviews. When Claude writes the
  change, Codex reviews it. The point is two different models checking each other.
- Every task of a multi-task plan gets a read-only review. A one-task change gets a single review.
- The reviewer reads the brief, the report and a saved diff file. It changes nothing and runs no tests.
  It returns pass or fail for each requirement, and quality findings marked Critical, Important or Minor.
- Fix one finding (or a named set) per round. Then re-review only the fix diff, against only the open
  findings: ADDRESSED or NOT ADDRESSED, plus any new Critical or Important break.
- After three fix rounds on one task, stop. Bring the user a plain summary with a recommendation.
- This per-task loop is the external review loop Memory Seed allows (as with superpowers). Do not add the
  packet's own two-round reviewer on top of it.
- Before landing, run `thermo-nuclear-review` on the whole branch as the Memory Seed Fan-Out validator,
  with Memory Seed's two rounds. This replaces pstack's per-PR verifier.
- Use `arena` only for a task the plan marks as having several valid designs, and `interrogate` only
  when the user or a reviewer contests the design.
- Fix the cause. Never loosen a checker or a test to make it pass.
- Keep briefs, reports and reviews under `.audit/<plan>/`, so the work survives a context reset.

## ADRs

An ADR records a significant decision that is hard to reverse. The session that proposes an ADR change
never accepts it. Another model reviews it, and the user sees every outcome but acts only on a block.

1. **Check the idea with the user.** If the decision comes from the user's own words (a direct
   instruction, or an answer to a question), go on. Otherwise ask one plain question about the idea
   behind it, for example "Should a client be able to have several banks, as long as their shares total
   100% or less?", before proposing anything.
2. **Propose only.** Write the session entry and let Memory Seed append the proposed promotion or
   revision. Never accept an ADR change you proposed, and never use the Memory Seed ADR skill's question
   about accepting now; this step replaces it.
3. **Independent review.** Start a fresh Codex process with `adr-review-brief.md` (next to this file):
   `codex exec -C <project> -s read-only -m gpt-6.2-astra -c model_reasoning_effort="high"
   -o .audit/adr-review/<date>-<topic>.md -` with the filled brief on stdin. Codex is the other model and
   starts with none of this session's reasoning. If Codex cannot run, use a fresh Claude Opus session at
   high effort and say so.
4. **Act on the verdict exactly as written.** The reviewer changes no file; its final reply, saved by
   `-o`, is the verdict. The proposing session then only does the clerical work: on `ACCEPT`, it records the acceptance in
   a session entry that quotes the verdict file and the reviewer's run, then appends the transition; on
   `BLOCK` or `REJECT`, it changes nothing and brings the user the reviewer's reasons in plain words, with
   a recommendation. Never rewrite a proposal to get it past the reviewer.
5. **Tell the user.** After an acceptance, send a short note: which ADR, what it now says, why, and who
   reviewed it. Every fifth acceptance by a reviewer, show the user the full text of the latest one as a
   spot check.

A business rule (what the product does for its users, such as who confirms a visit or who is alerted)
needs a named source: the user's own words or a meeting outcome. A business-rule ADR without one is a
block, and the question goes to the user, or to the stakeholders where it is theirs to answer.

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
