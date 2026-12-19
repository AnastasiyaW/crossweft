# Contracts: a weaker claim is a decision, not a fix

A parity test goes red. The quickest way to make it green is to raise its tolerance.
A property check fails at the edge of a knob's range; the quickest way is to draw the
inputs from a narrower range. A promise fails; the quickest way is to drop it. Each of
these makes the check pass by making it prove less, and nobody decided that it should.

`crossweft contracts` keeps the claims as data and compares them with a base commit.
Every claim that got weaker is red in `crossweft check` until the owner approves exactly
that change, the same way an unregistered fallback is red (see [fallbacks.md](fallbacks.md)).

The idea comes from contract-checked languages: an entry point states what it
**requires** of its inputs, what it **ensures** of its result, and what it takes on
trust (**assumptions**). A proof that only passes because the contract was weakened is
not a proof. Here the contracts are checked by tests and runtime checks rather than a
prover, so the same rule guards the data the tests read.

## Turn it on

```json
"contracts": {
  "include": ["contracts/**/*.contract.json"],
  "tolerances": {"include": ["tests/**/*_reference_cases.json"], "keys": ["tolerance", "tol"]},
  "literals": [{"path": "tests/parity_driver.h", "pattern": "kAbsTol = ([0-9.eE+-]+);",
                "looser": "higher", "name": "abs-tol"}],
  "assumption_kinds": ["range", "colour-space", "precision", "memory"],
  "base": "origin/main",
  "registry": "seams/contracts.json",
  "signers": "~/.config/crossweft/allowed_signers"
}
```

| key | what it is |
|---|---|
| `include` | contract documents (below) |
| `tolerances` | JSON files where every number under one of `keys` is a tolerance (generated reference cases, for example) |
| `literals` | a tolerance typed as a constant in code: a regex with exactly one group (the number) and the direction that is `looser` (`higher` or `lower`) |
| `assumption_kinds` | kinds every document must list in `assumptions` |
| `base` | the git ref to compare with; `$CROSSWEFT_CONTRACTS_BASE` or `--base` override it |
| `registry` | the decisions file |
| `signers` | an SSH allowed-signers file: then only a decision signed by the owner's key counts |

## A contract document

```json
{
  "schema": "crossweft.contract.v1",
  "id": "gain",
  "entries": [{"lang": "cpp", "path": "src/gain.cpp", "symbol": "gain::Apply"},
              {"lang": "js", "path": "reference/gain.mjs", "symbol": "apply"}],
  "requires": [{"id": "gain-range", "on": "gain", "range": [-5, 5]},
               {"id": "primaries", "on": "primaries", "one_of": ["rec709", "rec2020"]}],
  "ensures": [{"id": "finite-output", "text": "every output sample is finite",
               "checked_by": ["runtime", "differential"]}],
  "tolerance": {"abs": 2e-6, "rel": 2e-5},
  "assumptions": [{"id": "range", "kind": "range", "text": "samples within ±65504"},
                  {"id": "space", "kind": "colour-space", "text": "linear RGB"}]
}
```

Every item has an `id` and says what it claims: a `range` `[lo, hi]`, a `one_of` list
or a `text`. `checked_by` names what checks it; crossweft does not run those checks, it
guards the claim they read.

## What counts as weaker

| claim | weaker | not weaker |
|---|---|---|
| requires | any change: wider (inputs nobody verified the ensures on), narrower or new (every check drawn from it covers fewer inputs), removed | -- |
| ensures | removed or changed | added |
| assumptions | added or changed (more is taken on trust) | removed |
| tolerance | raised, added, removed | lowered |
| literal | moved in its `looser` direction, or gone | moved the other way |
| document | removed | added |

A narrower requires is weaker on purpose: the cheapest way to pass a check drawn from
the requires is to draw from less.

## Which base

The merge base of HEAD and `base`. When that is HEAD itself -- on the base branch, or a
branch with no commits of its own -- the tree is compared with HEAD when it has
uncommitted changes, else with HEAD's first parent, so a push to the base branch is
checked for the change it brings. A base that is not in the clone is **not** "no
change": `check` reports `contract-config:base` and `contracts` exits 2. In CI with a
shallow checkout, fetch the base branch first:

```yaml
- run: git fetch --no-tags --depth=50 origin "${{ github.base_ref || 'main' }}"
- run: python -m crossweft check
  env:
    CROSSWEFT_CONTRACTS_BASE: origin/${{ github.base_ref || 'main' }}
```

## Deciding

```text
crossweft contracts                                  # every weakening and its decision; exit 1 if any is not approved
crossweft contracts propose 'contracts/gain.contract.json#/tolerance/abs' --reason 'measured 3e-6 on ARM'
crossweft contracts decide CT-0001 approve --reason 'ok' --by owner [--key ~/.ssh/owner]
```

A decision covers one change: the same claim, the same value before and the same value
after. Raising the tolerance again is a new change and red again. A `proposed` or
`rejected` decision is red. With `signers`, an approval whose signature does not verify
is red, so an agent that edits the registry cannot approve its own change.
