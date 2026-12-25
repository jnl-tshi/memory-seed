---
memory-system-version: 2.25
tags:
  - memory-seed
  - skill
  - business-rules
---

# Business Rules Skill

Use this skill when the project has a rules register (`.memory-seed/rules/`) and work touches what
the product does for its users, or when setting one up.

## What belongs where

- **Business rule:** what someone can see or do, what a value must be, what happens when a condition
  is met. It lives in the register under one `BR-nnn` ID.
- **ADR:** how the system delivers that behaviour. It cites the ID and never restates the rule.
- A decision that is both keeps its ADR; its product terms go in the register.

## Authority

A confirmed rule is authoritative for what the product does; an accepted ADR is authoritative for how
the system does it. A rule prevails over a task brief. A conflict between a rule and an ADR is not
resolved by rank: flag it to the user and hold the work that depends on it. `rules check` validates
references only, so spotting a conflict of meaning is the agent's job.

## Working with rules

1. **Briefs.** Every brief, including a short hand-written one, carries a `Rules:` line naming the IDs
   it touches, or `none`. Run `memory-seed rules check --brief <file>` before handing it over. Task
   packets take the same list as `business_rules`.
2. **Tests.** Put the ID in the test or scenario title. `memory-seed rules trace --brief <file>` shows
   where each ID appears. A listed title is not a passing test: run the tests.
3. **Unwritten rule.** Log it with `memory-seed rules propose` (status `proposed`), and tell the user.
4. **Changing a rule.** Record the decision in the session log first, with its named source. Then
   `rules confirm`, `rules replace` or `rules withdraw` with that decision reference and who confirmed
   it. The proposer never confirms their own rule.
5. **Change of meaning.** New ID, then `replace` the old one. Never edit a confirmed rule's meaning in
   place or reuse an ID. `memory-seed rules check --base <branch>` shows what changed.

## Setting up

Only for a product built for a business: `memory-seed rules init`. To carry over an existing Markdown
register, `memory-seed rules adopt <folder> --dry-run`, then without `--dry-run`; fix the references it
lists. MCP twins: `memory_rules_*`.
