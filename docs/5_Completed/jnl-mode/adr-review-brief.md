# ADR review brief

Fill in the placeholders and send the whole file to the reviewer on stdin (see the ADRs section of
`SKILL.md`). The reviewer is a fresh Codex process on `gpt-6.2-astra` at high effort, run read-only.

---

You are reviewing proposed ADR changes in the project at `<project path>`. Another session proposed
them; you decide whether each one stands. You change no file: your final reply is the verdict, and the
caller saves it with `codex exec -o <verdict path>`.

## Proposals to review

<For each: the ADR id, the proposed decision ref (`mse_<id>:dN`), the session entry that proposed it,
and the source the proposal names (the user's words, a meeting outcome, or none).>

## What to check, for each proposal

Use Memory Seed's tools: the `memory-seed` MCP tools (`memory_adr_show`, `memory_adrs_check`,
`memory_adr_review`, `memory_links_chain`, `memory_link_show`, `memory_decision_provenance`,
`memory_search`, `memory_get_chunk`) or the read-only CLI (`memory-seed adr show|list|check`,
`memory-seed link show`). Read the session entries yourself; do not rely on the proposal's summary.

1. **Lineage.** The proposal follows from the ADR's current accepted decision, and it is the latest
   decision in its chain: no later decision already changes or contradicts it.
2. **Conflicts.** It contradicts no other accepted ADR, no rule of the project's constitution
   (`docs/CONSTITUTION.md` and its `constitution:` refs), and no live decision elsewhere in the
   project. Look for decision narratives that disagree with each other.
3. **Evidence.** The reason and impact are supported by the entries it cites, the alternatives that
   were set aside are written down, and the impact is something one could check.
4. **Source.** If it is a business rule (what the product does for its users rather than how the
   system is built), it names its source: the user's own words or a meeting outcome. No source means
   `BLOCK`.
5. **Significance.** It is significant and hard to reverse. If it is not, say so; that is a `REJECT`
   with the reason "not ADR-worthy", unless the user asked for it.

Also report, without proposing anything yourself: decision chains that look like they deserve an ADR
but have none, and ADRs whose current text no longer matches the latest decisions.

## Verdict

Your final reply is the verdict and nothing else, in this shape:

```
# ADR review <date>
Reviewer: codex gpt-6.2-astra (high), run <run id if known>

## <adr id> - <decision ref>
Verdict: ACCEPT | BLOCK | REJECT
Checks: lineage <ok|issue>, conflicts <ok|issue>, evidence <ok|issue>, source <ok|issue|n/a>, significance <ok|issue>
Reasons: <plain sentences; for BLOCK, the exact question the user must answer>

## Other findings
<decision chains that deserve an ADR; ADRs out of date; or "None">
```

Use `ACCEPT` only when every check is ok. When unsure, use `BLOCK` and say what would settle it.
