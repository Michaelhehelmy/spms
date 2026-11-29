# PLAN: SPMS Basic Assistant / Co-Camp Clean Split

## Request
Replan and implement: move generic SPMS assistant capabilities from Co-Camp into the basic SPMS assistant, keep Co-Camp as overlay bundle only, with no duplication and clean architecture.

## Contract inventory
| ID | Outcome / constraint | Owner | Observation |
|---|---|---|---|
| C1 | Canonical bundle manifest schema/loader used by SPMS default and Co-Camp; legacy Co-Camp manifest still loads | impl | G1,G2 |
| C2 | Neutral SPMS default bundle/brain exists (no Co-Camp branding), with generic knowledge/playbooks baseline | impl | G3,G4 |
| C3 | One training/build/eval implementation; Co-Camp uses thin wrappers/overlay config, no duplicated train/split/dedupe logic | impl | G5,G6 |
| C4 | Canonical eval spec reused; Co-Camp persona eval is overlay-only, no copied generic cases | impl | G7 |
| C5 | Basic SPMS training/build works without Co-Camp persona files; Co-Camp coupling removed from defaults | impl | G8 |
| C6 | Compat shims for old import/path/layout; existing assistant/bundle behavior not broken | impl | G9,G10 |

## Dispatch table
| Leaf | Owns | Needs | Tier | Planned wave | State |
|---|---|---|---|---|---|
| leaf-1 | bundle contract, default bundle, brain/knowledge, training package, eval overlay, Co-Camp wrappers, compat/tests/docs | none | judgment | W1 | IN-FLIGHT |

## Tree
- leaf-1: implement all contract items in one coherent change set.
