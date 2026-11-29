---
title: Guarantees & Capabilities
---

<!-- GENERATED from guarantees.yml by `uv run python tools/checks/guarantees.py render` — do not edit by hand. -->

# Guarantees & capabilities ledger

Every guarantee Sandloom promises and every capability a user can rely on, with the
tests, `sandloom check` rules and import contracts that prove it. The ledger
(`guarantees.yml`) is a CI gate (`tests/architecture/test_guarantee_ledger.py`): an enforcing test that
disappears, an entry deleted without a `removed:` record, or a new ADR section
without an entry fails the build.

**480 guarantees, 179 capabilities, 37 recorded gaps.**

Run exactly the enforcing tests (from the repository root):

```bash
uv run pytest -m guarantees src packages/sandloom-celery/tests packages/sandloom-redis/tests
```

## Ledger sections

| Section | Prefixes | Entries |
| --- | --- | --- |
| [Data, tenancy & units](guarantees/data-and-tenancy.md) | `G-TENANT`, `G-RLS`, `G-UOW`, `G-UNIT`, `G-MSTORE`, `G-MIGRATE`, `C-TENANT`, `C-UNIT`, `C-MIGRATE`, `C-MSTORE` | 78 guarantees, 25 capabilities |
| [Events, effects & sagas](guarantees/events-and-effects.md) | `G-OUTBOX`, `G-EFFECT`, `G-INBOX`, `G-CMD`, `G-IDEM`, `G-TASK`, `G-WINDOW`, `G-EVENT`, `G-SAGA`, `C-EVENT`, `C-EFFECT`, `C-PROJ`, `C-WORKER`, `C-SAGA` | 88 guarantees, 24 capabilities |
| [Security, HTTP & billing](guarantees/security-and-http.md) | `G-AUDIT`, `G-AUTH`, `G-REVOKE`, `G-BLOCK`, `G-OPCLASS`, `G-ROUTE`, `G-SENS`, `G-AUTHZ`, `G-GUARD`, `G-HTTP`, `G-BILLING`, `C-AUTH`, `C-ROUTE` | 125 guarantees, 12 capabilities |
| [Modules, contracts & RPC](guarantees/modules-and-contracts.md) | `G-CONTRACT`, `G-COMPAT`, `G-RPC`, `G-MODULE`, `G-KERNEL`, `G-SDK`, `G-DECL`, `C-SPLIT`, `C-RPC`, `C-MODULE`, `C-DECL`, `C-SDK`, `C-GEN` | 112 guarantees, 52 capabilities |
| [Infrastructure, config & operations](guarantees/infrastructure-and-operations.md) | `G-PROFILE`, `G-INFRA`, `G-CONFIG`, `G-RISK`, `G-OPS`, `C-INFRA`, `C-OPS`, `C-RISK`, `C-DEPLOY`, `C-OBS`, `C-CONSOLE`, `C-TEST` | 77 guarantees, 66 capabilities |
| [Gaps, removed & infrastructure](guarantees/gaps-and-infrastructure.md) | Gaps, removed, `rests_on` | 37 gaps, 11 removed, 75 infra rows |

## Related reading

- [Guarantee boundaries](../advanced/guarantees.md)
- [Error catalogue](error-codes.md)
