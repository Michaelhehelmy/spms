# PLAN: Smarter SPMS Assistant Without GGUF LLM

## Request
Implement all 5 workstreams: baseline/measurement, NLU/slots, knowledge/playbooks, deterministic answer quality, safety/regression/rollout. Use unlazy gates and delegate agents.

## Contract inventory
| ID | Outcome | Owner | Gate |
|---|---|---|---|
| C1 | Baseline/eval harness exists and produces report | B1 | G1 |
| C2 | NLU seeds/slots/clarification improved for key intents | B2 | G2,G6 |
| C3 | Default brain knowledge/playbooks expanded (neutral SPMS) | B3 | G3 |
| C4 | Deterministic formatting/answer quality improved | B4 | G4 |
| C5 | No-GGUF/safety regression tests pass | B5 | G5,G6 |

## Dispatch
- W1: create gates/plan (done)
- W2: parallel agents for B2/B3/B4 analysis+patch proposals
- W3: integrate, add tests/harness, verify
