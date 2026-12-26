# Business rules contract

A project built for a business keeps what its product promises in `.memory-seed/rules/`, separate from
ADRs in `.memory-seed/decisions/`. A rule says what the product does; an ADR says how.
Authority: `constitution:v2#business-rules`.

## Register

One or more Markdown files. `README.md` holds the how-to and a generated index between
`<!-- memory-seed-rules-index:start -->` and `<!-- memory-seed-rules-index:end -->`. The project owns
every file: `init`, `update` and `init --force` never overwrite them.

```markdown
<a id="br-047"></a>

### BR-047 - A stock floor is mandatory {#br-047}

- **Rule:** Contract terms cannot be saved without the floor.
- **Source:** JNL, 2026-11-18
- **Owner:** product team
- **Status:** confirmed
```

`Rule`, `Source`, `Owner` and `Status` are required; any other field is kept. The `<a>` line and the
`{#...}` suffix are optional but must match the ID.

| Status | Meaning |
|---|---|
| `proposed` | Not yet confirmed; not authoritative |
| `confirmed` | Authoritative |
| `replaced by BR-nnn` | Superseded; the entry stays |
| `withdrawn` | Retired with no successor; the entry stays |

## Identity and change

IDs are `BR-nnn`, the next free number, never reused. A change of meaning takes a new ID. `propose`
records the proposer; `confirm`, `replace` and `withdraw` require a session decision that exists
(`mse_<id>:dN`) and the confirmer's name, and the proposer cannot confirm. Confirming needs a named
source. Names are recorded, not authenticated.

## Checks

`rules check` fails on: duplicate or malformed ID, anchor mismatch, missing field, unknown status,
missing or looping replacement, broken relative link, an ADR `replacement_ref` naming an unknown rule
anchor, and (with `--base <ref>`) a removed ID. It warns on: confirmed rules with no named source,
ADRs citing unknown IDs, a stale index, and (with `--base`) changed rule text. It does not detect
contradictions of meaning. `doctor` reports the errors. `session merge-branch` and `session prepare-pr`
refuse a merge that would leave duplicate IDs.

## Briefs and tests

A brief names its rules on a `Rules:` line (IDs or `none`); `rules check --brief` fails when the line is
missing or names an unknown, replaced or withdrawn ID. Nothing forces a hand-written brief through the
command. Where a register exists, a Task Dispatch must carry `business_rules` (possibly `[]`), and the
rendered packet quotes each rule.

`rules trace` lists, per rule, test or scenario titles carrying its ID and, separately, other mentions,
under `project.yaml` `business_rules.tests` (default `tests`). It does not report whether a test passed.

## Setup

`rules init` creates the register and records `business_rules.enabled` in `project.yaml`. `rules adopt
<folder>` moves an existing register, rewrites the relative links inside the moved files and lists files
that still point at the old folder.
