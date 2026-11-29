---
title: Gaps, removed & infrastructure
---

<!-- GENERATED from guarantees.yml by `uv run python tools/checks/guarantees.py render` — do not edit by hand. -->

# Gaps, removed & infrastructure

Open gaps, removed entries and the infrastructure capability matrix for the [Guarantees & capabilities ledger](../guarantees.md).

**37 recorded gaps, 11 removed entries, 75 infrastructure requirements.**

## Gaps

| Id | Size | Missing |
| --- | --- | --- |
| <span class="sl-id">C-EVENT-01</span> | S | No test proves that publish_event_versions inside a UoW writes all versions as outbox rows atomically (rolled back together). |
| <span class="sl-id">C-INFRA-05</span> | S | no test resolves a Capability(...) dependency in a request and asserts it yields the named provider (or the contract/feature error) |
| <span class="sl-id">C-INFRA-10</span> | S | no test calls the /diagnostics/infra endpoint itself (only registry.describe(); the route appears only in the operation-class map) |
| <span class="sl-id">C-MIGRATE-03</span> | S | Only flag plumbing is tested; no test runs upgrade-core --database <named> against a second database. |
| <span class="sl-id">C-OBS-06</span> | S | No test asserts Sentry init is a no-op without SENTRY_DSN / initialises with it. |
| <span class="sl-id">C-OPS-02</span> | S | The `sandloom outbox purge` CLI entry point itself is not invoked by a test. |
| <span class="sl-id">C-PROJ-03</span> | S | --tenant scoping of a rebuild is not exercised by a test. |
| <span class="sl-id">C-PROJ-04</span> | S | No test (framework or examples) uses insert_only; a unit test proving INSERT seeds and UPDATE preserves the column is missing. |
| <span class="sl-id">C-TENANT-02</span> | S | TenantScope(required=False) yielding None and leaving the context unbound, and custom header/claim_keys, are untested. |
| <span class="sl-id">G-AUDIT-01</span> | S | No generic test that a plain record_audit followed by a UoW rollback leaves no audit_log row; only the block_user path proves it. |
| <span class="sl-id">G-AUDIT-02</span> | S | The 'no audit store' branch of AuditUnavailableError (database driver without the audit feature) has no direct raising test (test_audit_store_skips_unsupported_backend only checks the store is absent). |
| <span class="sl-id">G-AUTH-24</span> | S | A change of the security authority behind the same import path keeps the digest (the documented rule, src/sandloom/core/tests/test_claims_cpv_identity.py::test_the_digest_is_the_assignment_not_the_implementation); an assignment revision that invalidates old tokens without a new import path is not built. |
| <span class="sl-id">G-AUTH-25</span> | S | Mistakes only (threat T4): kernel code can still build a sealed result; any module holding the core runtime can call collect_claims for an arbitrary user_id and mint that user's real rights (impersonation, adversarial C-a6); and code that reaches the issuer's contributor and passes a forged duck-typed session, or that has write access to the issuer's tables, mints what it forged (the bar of reading the JWT key). Hostile in-process code is outside the threat model (goals.md). |
| <span class="sl-id">G-AUTH-26</span> | S | A forged duck-typed issuer_session (or uncommitted rows in the issuer's own tables) passed with the issuer's contributor still yields the claims it forged: deliberate forgery or write access to the issuer's tables, the bar of reading the JWT key (hostile in-process code, C-a6). T-9's previous-release token is simulated (the current merge without cpv), not built from the previous release's wheels. |
| <span class="sl-id">G-COMPAT-03</span> | S | No test drives `sandloom contracts check --against http://<provider>` (live describe document over the internal token) or the `sandloom contracts snapshot --write/--check` CLI exit codes (only the underlying functions are tested). |
| <span class="sl-id">G-CONFIG-05</span> | S | sandloom_config_override_active{setting,kind} metric export (app_factory) is not asserted by any test. |
| <span class="sl-id">G-CONFIG-08</span> | S | AGENTS.md and accepted_risks error messages point at docs/reference/configuration-tiers.md, but that file does not exist in the repo (only tiers.render_markdown() in memory); nothing checks the committed page exists / is current. |
| <span class="sl-id">G-CONTRACT-24</span> | S | Boot-time check only: a contract registered by hostile code that bypasses registration is outside the threat model (mistakes only); the remote half rests on the service_id pin of SERVICE_BINDINGS (G-RPC). |
| <span class="sl-id">G-EFFECT-03</span> | S | No test proves that a before_commit check registered inside a rolled-back savepoint is skipped (ADR §3 stage 1). |
| <span class="sl-id">G-GUARD-01</span> | S | Tests call the order checker directly; no test boots create_app with a misordered route to prove the startup wiring. |
| <span class="sl-id">G-INFRA-06</span> | S | no test asserts the preflight performs no I/O (opens no provider/connection), nor that a failed required preflight aborts create_app for a required module |
| <span class="sl-id">G-MIGRATE-05</span> | S | Doc drift: AGENTS.md lists four core tables (outbox/audit/consumer_inbox/contract_command_log) but the chain (and the test) also own http_idempotency_log. |
| <span class="sl-id">G-MIGRATE-06</span> | S | The prod refusal of ensure-outbox --apply without --force (cli/migrate.py) is untested. |
| <span class="sl-id">G-OPS-12</span> | S | The prod --confirm-production requirement of sandloom security is untested (only sandloom backup's guard rails test it). |
| <span class="sl-id">G-OUTBOX-04</span> | S | No test calls publish_event INSIDE a UoW with an invalid channel / schema-violating / oversized payload and asserts the call raises and no outbox_messages row exists; the in-UoW path (unit_of_work/effects.py preflight) is only covered indirectly. |
| <span class="sl-id">G-PROFILE-05</span> | S | enforce_runtime is tested directly, but no test proves it is wired as a critical startup task of create_app's lifespan or of the Celery worker boot (removing either call site would stay green). |
| <span class="sl-id">G-REVOKE-06</span> | S | No test pins that password change/reset and user deactivation use the immediate (pre-commit) path specifically, rather than only that tokens end up revoked. |
| <span class="sl-id">G-RISK-02</span> | S | Export of sandloom_accepted_risk_active{risk}=1 (app_factory) is never asserted; a test reading the metric after create_app in prod with a risk accepted is missing. |
| <span class="sl-id">G-RISK-11</span> | S | No test exercises the unversioned_ddl_repair gate in sandloom/core/cli/migrate.py (only ensure-outbox dry-run / dev apply are tested). |
| <span class="sl-id">G-RLS-05</span> | S | The BYPASSRLS-attribute branch (and membership in a BYPASSRLS/superuser role) has no direct test; only SUPERUSER, table ownership and system-role membership are exercised. |
| <span class="sl-id">G-RLS-08</span> | S | 'No audit row, no commit' (a failing audit write aborts the system session's commit) and the structured start/end log record (op_id, outcome, duration) are not tested. |
| <span class="sl-id">G-TENANT-17</span> | S | The rule is only tested at the analyzer level (find_unsafe_tenant_sql); no test runs it through run_checks/sandloom check on a module fixture as the tenant-scoped-models rule is. |
| <span class="sl-id">G-UOW-06</span> | S | Only the private resolver is unit-tested; no end-to-end test holds DbSession + Database("x") in one endpoint and asserts the event lands in the chosen database's outbox_messages (and is marked delivered there). |
| <span class="sl-id">G-UOW-07</span> | S | Non-atomicity itself is a documented non-guarantee; no test pins that a failing second-database UoW leaves the first committed (i.e. that nobody quietly introduces a coupled commit). |
| <span class="sl-id">G-BLOCK-04</span> | M | No generic check forces a custom (app-defined) issuer to call ensure_user_not_blocked; the rule is documentation-only for third-party issuers. |
| <span class="sl-id">G-MODULE-17</span> | M | convention only: no sandloom check rule or test rejects a ForeignKey from one module's table to another module's table prefix |
| <span class="sl-id">G-REVOKE-26</span> | M | Two services given the same SANDLOOM_SERVICE_NAME share one applier group and split revocations; only SANDLOOM-T014 refuses that, statically, within one deploy profile. Nothing detects at runtime one group consumed by processes with different module sets (the subscription inventory keeps one entry per stream and group, and the owner fingerprint compares module and database only). |

## Removed

| Id | Statement | Reason | Approved | Date |
| --- | --- | --- | --- | --- |
| C-TEST-04 | sandloom.core.testing.assert_operation_classes(app) fails an app with an unclassified or contradictorily classified route; sandloom new generates the check. | superseded by C-TEST-07 (ADR-0009, accepted by the owner; spec §9.2): ADR-0009 removes assert_operation_classes outright; apps assert deny-by-default with sandloom.sdk.testing.route_policy(route) and pin their routes with assert_route_snapshot (C-TEST-07). | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-GUARD-03 | create_app refuses (FinancialGuardError) an operation_class('F') route with a response-storing cache guard or a fail-open guard. | superseded by G-SENS-05 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-IDEM-13 | create_app refuses an operation_class("F") route whose idempotency guard is the response-storing cache form or fail-open (FinancialGuardError); durable=True or store_response=False + fail_closed=True are accepted. | superseded by G-SENS-05 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-OPCLASS-01 | Every API route of the composed monolith (kernel ops routes + identity + tenancy + billing) declares exactly one ADR-0003 operation class (P/R/RS/W/F/A) on the route or its router; an unclassified route fails CI, and apps run the same gate via sandloom.core.testing.assert_operation_classes(app). | superseded by G-ROUTE-01 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-OPCLASS-02 | create_app refuses (OperationClassError) a route with two different classes, an unknown class, a revocation_freshness budget outside class R, or a class RS/W/F/A route that is not always-strict. | superseded by G-ROUTE-01 / G-ROUTE-04 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-REVOKE-13 | revocation_freshness(max_staleness_s=N) requires 0 < N <= 5 (else ValueError) and may be declared only on GET/HEAD routes: create_app refuses a budget on any other method or on a router with a write route (RevocationPolicyError). | superseded by G-REVOKE-21 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-REVOKE-14 | A budgeted route answers from a per-process mark copy only while it is younger than the budget at DECISION time (re-checked after the live block read); a copy is never extended, and a copy expired or invalidated while a read was in flight is replaced by a live read of the mark. | superseded by G-REVOKE-21 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-REVOKE-15 | revoke_user_tokens drops the local copy and broadcasts on Redis pub/sub (sandloom:auth:revocations); other processes drop theirs, a lost broadcast delays a revocation on budgeted routes by at most the budget, only a drop of the same subject (or a wholesale clear on (re)subscribe) discards an in-flight read. | superseded by G-REVOKE-21 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-REVOKE-16 | A route marked always-strict (Depends(strict_revocation()) on it or its router, or a path under AUTH_REVOCATION_STRICT_PATH_PREFIXES) ignores a revocation_freshness budget (logged at startup) and always reads the mark live. | superseded by G-REVOKE-21 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-REVOKE-20 | Per-request revocation cost: a strict route does one Redis round trip (MGET of revocation + block marks); a budgeted route with a fresh local copy does one GET of the block mark. | superseded by G-REVOKE-21 (ADR-0009, accepted by the owner; spec §9.2) | owner (ADR-0009 / ADR-0010 approval, 2026-10-25) | 2026-10-26 |
| G-RISK-14 | The legacy_tokens compatibility mode of the initial cpv enablement (ADR-0014 decision 4) is an accepted temporary security risk, bounded by a required absolute UTC until and never extended by the framework; a token without cpv is accepted only inside that window, per key from an authority that ran and was kept, and from the window end it accepts nothing. | the mode is removed, not kept (no user holds a token without cpv, so the risk it accepted has no use): a verifier always behaves as ADR-0014 decision 4 stage 3 (enforce), so a token without cpv gives no rights where a policy needs the key, enforced by G-AUTH-23 and G-AUTH-26; the ADR carries a dated amendment (2026-11-21) | owner decision 2026-11-21 (option b, tm task legacy-tokens-remove) | 2026-11-21 |

## Infrastructure

The infra capability each guarantee rests on, grouped by capability
(and instance): the operations it calls and the features the driver must
declare (`without` names a feature that must be absent). An id that is not
in this table rests on no capability or does not state it yet.

| Capability (instance) | Id | Operations | Features | Note |
| --- | --- | --- | --- | --- |
| `*` | <span class="sl-id">G-INFRA-10</span> | `required_imports`, `install_hint` |  | every driver |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-PROFILE-01</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-PROFILE-06</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-PROFILE-07</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-PROFILE-08</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-01</span> | `add_or_get`, `compare_and_set`, `compare_and_delete` | `shared` | compare_and_set renews and finalises, compare_and_delete releases |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-02</span> | `add_or_get`, `compare_and_set`, `compare_and_delete` | `shared` | compare_and_set renews and finalises, compare_and_delete releases |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-03</span> | `add_or_get`, `compare_and_set`, `compare_and_delete` | `shared` | compare_and_set renews and finalises, compare_and_delete releases |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-05</span> | `add_or_get`, `compare_and_set`, `compare_and_delete` | `shared` | compare_and_set renews and finalises, compare_and_delete releases |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-08</span> |  |  | any operation that raises Unavailable or Timeout |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-16</span> |  |  | instance role: idempotency reservations |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-IDEM-18</span> |  |  | any operation that raises Unavailable or Timeout |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-TASK-01</span> | `add`, `get`, `compare_and_set`, `compare_and_delete` | `shared` |  |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-TASK-02</span> | `add`, `get`, `compare_and_set`, `compare_and_delete` | `shared` |  |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-TASK-03</span> | `add`, `get`, `compare_and_set`, `compare_and_delete` | `shared` |  |
| `atomic_store` (`idempotency`) | <span class="sl-id">G-REVOKE-19</span> |  |  | instance role: idempotency reservations |
| `atomic_store` (`security`) | <span class="sl-id">G-PROFILE-01</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`security`) | <span class="sl-id">G-PROFILE-06</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`security`) | <span class="sl-id">G-PROFILE-07</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`security`) | <span class="sl-id">G-PROFILE-08</span> | `isolation_identity` | `shared`, `never_evicts` | instance attestation: lifecycle isolation_identity() |
| `atomic_store` (`security`) | <span class="sl-id">G-IDEM-16</span> |  |  | instance role: revocation and block marks, request nonces |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-01</span> | `get`, `set_subject_state` | `shared`, `never_evicts` | never_evicts matters in production |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-02</span> | `get`, `set_subject_state` | `shared`, `never_evicts` | never_evicts matters in production |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-03</span> | `set_subject_state` | `shared`, `never_evicts` | never_evicts matters in production |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-10</span> | `get` |  | one round trip per request; perf hint get: one_round_trip (measured, not read) |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-12</span> | `get` |  | one round trip per request; perf hint get: one_round_trip (measured, not read) |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-19</span> |  |  | instance role: revocation and block marks, request nonces |
| `atomic_store` (`security`) | <span class="sl-id">G-REVOKE-21</span> | `get` |  | one round trip per request; perf hint get: one_round_trip (measured, not read) |
| `atomic_store` (`security`) | <span class="sl-id">G-BLOCK-01</span> | `set_subject_state`, `compare_and_set` | `shared`, `never_evicts` | compare_and_set unblocks |
| `atomic_store` (`security`) | <span class="sl-id">G-BLOCK-02</span> | `set_subject_state`, `compare_and_set` | `shared`, `never_evicts` | compare_and_set unblocks |
| `atomic_store` (`security`) | <span class="sl-id">G-BLOCK-03</span> | `set_subject_state`, `compare_and_set` | `shared`, `never_evicts` | compare_and_set unblocks |
| `atomic_store` (`security`) | <span class="sl-id">G-BLOCK-06</span> | `set_subject_state`, `compare_and_set` | `shared`, `never_evicts` | compare_and_set unblocks |
| `atomic_store` (`security`) | <span class="sl-id">G-RPC-08</span> | `add` | `shared` | add with a TTL (the nonce) |
| `broadcast` | <span class="sl-id">G-EVENT-14</span> |  |  | the volatile eventbus drivers memory and broadcast sit over broadcast |
| `broadcast` | <span class="sl-id">G-RISK-04</span> |  |  | the volatile eventbus drivers memory and broadcast sit over broadcast |
| `cache` (`default`) | <span class="sl-id">G-PROFILE-01</span> | `isolation_identity` |  | instance attestation: lifecycle isolation_identity() |
| `cache` (`default`) | <span class="sl-id">G-PROFILE-06</span> | `isolation_identity` |  | instance attestation: lifecycle isolation_identity() |
| `cache` (`default`) | <span class="sl-id">G-PROFILE-07</span> | `isolation_identity` |  | instance attestation: lifecycle isolation_identity() |
| `cache` (`default`) | <span class="sl-id">G-PROFILE-08</span> | `isolation_identity` |  | instance attestation: lifecycle isolation_identity() |
| `cache` (`default`) | <span class="sl-id">G-INBOX-03</span> | `get`, `set` |  | fails open |
| `cache` (`default`) | <span class="sl-id">G-HTTP-02</span> | `windowed_counter` |  | fails open on InfraError |
| `database` | <span class="sl-id">G-IDEM-09</span> | `request_log` | `http_idempotency` |  |
| `database` | <span class="sl-id">G-IDEM-10</span> | `request_log` | `http_idempotency` |  |
| `database` | <span class="sl-id">G-IDEM-11</span> | `request_log` | `http_idempotency` |  |
| `database` | <span class="sl-id">G-IDEM-12</span> | `request_log` | `http_idempotency` |  |
| `eventbus` | <span class="sl-id">G-EVENT-01</span> | `ensure_group` |  | group ownership |
| `eventbus` | <span class="sl-id">G-EVENT-02</span> | `ensure_group` |  | group ownership |
| `eventbus` | <span class="sl-id">G-EVENT-03</span> | `aopen`, `health`, `consume`, `ack` |  |  |
| `eventbus` | <span class="sl-id">G-EVENT-05</span> | `aopen`, `health`, `consume`, `ack` |  |  |
| `eventbus` | <span class="sl-id">G-EVENT-06</span> | `never_dead_letter` |  | the delivery budget |
| `eventbus` | <span class="sl-id">G-EVENT-07</span> | `dead_letter` |  |  |
| `eventbus` | <span class="sl-id">G-EVENT-09</span> | `ensure_group` | `group_start_id` | ensure_group takes start_id |
| `eventbus` | <span class="sl-id">G-EVENT-10</span> | `consume`, `ack`, `dead_letter` | `durable` | the streams driver; redelivery, reclaim and the DLQ order are behaviour of consume, ack and dead_letter, on Redis XAUTOCLAIM |
| `eventbus` | <span class="sl-id">G-EVENT-11</span> | `replay_dlq` | `dlq_ops` |  |
| `eventbus` | <span class="sl-id">G-EVENT-12</span> | `retention` |  | driver options |
| `eventbus` | <span class="sl-id">G-EVENT-14</span> |  | without `durable` | the volatile drivers memory and broadcast |
| `eventbus` | <span class="sl-id">G-RISK-04</span> |  | without `durable` | the volatile drivers memory and broadcast |
| `eventbus` | <span class="sl-id">G-MIGRATE-07</span> | `transfer_group_owner`, `release_group_owner` |  |  |
| `eventbus` | <span class="sl-id">G-MIGRATE-08</span> | `transfer_group_owner`, `release_group_owner` |  |  |
| `lease` (`beat`) | <span class="sl-id">G-OPS-01</span> | `acquire`, `renew`, `release` | `shared` |  |
| `lease` (`beat`) | <span class="sl-id">G-SAGA-08</span> | `acquire`, `renew`, `release` | `shared` |  |
| `lease` (`beat`) | <span class="sl-id">C-WORKER-06</span> | `acquire`, `renew`, `release` | `shared` |  |
| `taskqueue` | <span class="sl-id">G-TASK-01</span> | `send` |  | send takes task_id; the error classes of send |
| `taskqueue` | <span class="sl-id">G-TASK-02</span> | `send` |  | send takes task_id; the error classes of send |
| `taskqueue` | <span class="sl-id">G-TASK-03</span> | `send` |  | send takes task_id; the error classes of send |
| `taskqueue` | <span class="sl-id">G-TASK-04</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">G-TASK-05</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">G-INFRA-11</span> | `run_scheduler` | `periodic` |  |
| `taskqueue` | <span class="sl-id">G-OPS-01</span> | `run_scheduler` |  |  |
| `taskqueue` | <span class="sl-id">C-WORKER-01</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">C-WORKER-02</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">C-WORKER-03</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">C-WORKER-04</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">C-WORKER-05</span> | `run_worker` |  | WorkerHost and WorkerBoot |
| `taskqueue` | <span class="sl-id">C-WORKER-06</span> | `run_scheduler` |  |  |

## Related reading

- [Guarantees & capabilities overview](../guarantees.md)
- [Guarantee boundaries](../../advanced/guarantees.md)
- [Error catalogue](../error-codes.md)
