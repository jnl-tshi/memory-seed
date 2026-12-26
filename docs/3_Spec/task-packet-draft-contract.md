# Task Packet draft, index and link suggestion contract

A packet is built over several calls, not one. The orchestrator drafts, reads the report, adds or
excludes what it needs, and drafts again until the report says it is ready.

## Draft

A draft holds only the orchestrator's choices (`memory-seed/task-draft` v1): objective, handoff,
files, checks, include, exclude, forbidden files, non-goals, base branch, owner and agent type.
Memory Seed fills the dispatch and the runtime binding from them.

- Every problem is reported in one pass, each with a field and a fix.
- `review` and `other` handoffs are read-only. `implementation`, `sdd` and `spawned-session` need
  checks and a base branch; a review without checks gets "cite a file and line for every finding".
- Drafting writes nothing but the draft file.

Surfaces: `task-packet draft`, `task-packet render --draft|--objective`, `memory_task_packet_draft`.

## Index

The packet's "Where to look first" section lists up to 5 ADRs, 5 business rules and 5 decisions, one
line each, as pointers. A line is not part of the brief. A rule found automatically never becomes a
binding `business_rules` entry; only a rule the orchestrator names does. A dispatch without
`reference_index` compiles and renders as before.

Selection is by cited files and shared wording. It can miss relevant records and include weak ones.

## Link suggestions

A suggestion is an unlinked newer-to-older decision pair sharing a file and title words. Nothing is
written by drafting. `link approve <source> <target> --as related|evolves|replaces --by <name>` (or
`memory_link_approve`) writes one into a link sidecar with `approved_by`, and rolls back if
`links check` reports an error. It never moves an ADR's current decision; an approved `replaces` or `evolves` onto it is listed in the ADR
review queue until the ADR is revised or recorded as reviewed with no change. A retracted link cannot be
approved again.
Authority: `docs/CONSTITUTION.md` v2.7, link corrections.

## Limits

A draft reads the whole decision corpus, about 30 seconds on a large repository. Retrieval keeps its
5 second deadline; under heavy machine load a draft reports `timeout` and is run again.
