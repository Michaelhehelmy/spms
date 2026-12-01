# PLAN: Cloud SaaS Foundations (local-safe)
## Objective
Implement most of CLOUD_SAAS_MASTER_PLAN foundations without affecting base local app. Default SPMS_MODE=local.
## Contracts
C1 Mode config/diagnostics (local|demo|cloud) default local
C2 Entitlement/usage scaffold no-op in local
C3 Storage abstraction (LocalFS default)
C4 Demo seed/reset/guardrails
C5 Plan/usage diagnostics endpoint/page data
C6 Additive DB/schema for plans/usage/tenant scaffold
C7 Tests/gates pass
