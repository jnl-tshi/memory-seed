---
extends: feature, bug-fix, opening-a-pr
when: Any feature, bug fix or PR in a repository that runs Memory Seed, while jnl-mode is active.
---

# jnl-mode changes to the feature, bug-fix and opening-a-pr playbooks

Memory Seed owns worktrees, worker briefs and landing. Codex writes the code and Claude reviews it, or
the other way round. jnl-mode's SKILL.md holds the details each change points to.

- **Replace** "Delegate code-writing to a subagent using your configured feature model" with: dispatch
  each task's rendered Memory Seed Task Packet to a Codex worker, using the kickoff in jnl-mode's
  Delegation section. A one-task or mechanical change gets jnl-mode's short brief instead of a packet.
- **Replace** "When the implementation admits multiple valid shapes" with: use the **arena** skill only
  for a task the approved plan marks as having several valid designs.
- **Replace** "Give every file-writing delegate its own worktree" with: each delegate works in the
  worktree named in its packet binding (the Codex home, or an overflow worktree made with Memory Seed).
  Never use the Agent tool's `isolation: "worktree"` or a plain `git worktree add`.
- **After** "Verify on the matching surface." add: run the task's cross-model review loop from
  jnl-mode's Review section, and write the task's session entry, before the next task starts.
- **Replace** "Delegate implementation to a subagent using your configured bug-fix model" with: dispatch
  the fix as a Codex task, using the same kickoff and worktree rules as a feature task.
- **Replace** "Run **Opening a PR**." with: follow the Memory Seed Branch Finish Contract, as jnl-mode's
  Approval gates and Landing sections set out.
- **Replace** "Work from a git worktree off trunk" with: work from the Memory Seed owned worktree on its
  task branch.
- **Replace** "Title: `type(scope): subject`" with: the title is a plain sentence that says what changed.
  Keep the body headings.
- **Replace** "Open PRs ready, through the run's PR tool" with: open the PR through Memory Seed
  (`session open-pr`), never as a draft, and land it by the project's declared merge route.
