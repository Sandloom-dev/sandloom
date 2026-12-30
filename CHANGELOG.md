# Release Notes

> Entries before Sandloom's first public alpha describe internal development of the
> predecessor project. They are implementation history, not evidence of a
> published Sandloom release. Current installation and license information is
> in README.md and LICENSE.

All notable changes to Sandloom are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
[Semantic Versioning](https://semver.org/). While the major version is `0`, a
**minor** release may contain breaking changes; they are listed first. The
website renders this same changelog.

## [Unreleased]

## [0.7.0b2] — 2026-12-30

### Fixed

- **The pytest plugin registers the `integration` marker** (plugin-marker-and-add-task-import). Applications created before `0.7.0b1` no longer see `PytestUnknownMarkWarning: Unknown pytest.mark.integration` on scaffolded module tests.
- **`sandloom add task` and `sandloom add contract-use` wrap long merged `sandloom.sdk.module` imports at 88 columns** (plugin-marker-and-add-task-import). `_import_requirement` now handles both single-line and multi-line imports, preserving trailing `#` comments and matching `ruff format` / `isort`.

## [0.7.0b1] — 2026-12-29

### Changed

- **First beta release (`0.7.0b1`)**. Development Status classifiers updated from `3 - Alpha` to `4 - Beta` across all published packages.

### Fixed

- **Generated contract DTOs match `ruff format` on short `Literal` defaults** (cli-dx-polish). `dto_copies.fit_lines()` now parenthesises a short bracket-free RHS default after ` = ` before splitting brackets on the LHS, matching `ruff format` at 88 columns.
- **`sandloom add contract` and `sandloom add saga` validate both files before writing and merge imports via AST** (cli-dx-polish). A missing `command` import is merged into an existing `from sandloom.sdk import ...` statement instead of failing on a rigid substring check, and syntax/import errors never leave orphaned DTO classes in `schemas.py`.
- **Scaffolded module DB tests carry `pytestmark = pytest.mark.integration`** (cli-dx-polish). `sandloom add module` now marks both `tests/test_<module>.py` and `tests/test_migrations.py` so `sandloom test --fast` passes out of the box on PostgreSQL applications.
- **`test_gc_tuning.py` ignores parent xdist worker GC threshold mutations**. `mypy.build` sets `gc.set_threshold(200_000, 30, 30)` in-process when run earlier on the same worker; the test now compares the child interpreter's post-startup threshold against its own pre-import default.

## [0.7.0a22] — 2026-12-29

### Security

- **Upgrade FastAPI `0.136.3 → 0.170.1` and adapt internal routing/runtime hooks** (PR #430, closes Snyk PR #408). Resolves the DoS vulnerability via quadratic CPU processing of query/header/form/file parameters affecting FastAPI `>=0.123.2,<0.163.2`. Adds required runtime dependency `opentelemetry-api>=1.44.0` (`1.46.2` locked). Adapted `iter_routes()`, `is_api_route()`, `stamp_routes()`, `route_module()`, `route_snapshots.py`, `guard_order.py`, `generation_input.py`, `app_factory/pages.py`, `cli/admin.py`, `cli/inspection/processes.py`, `testing/observed.py`, `facade/_tenant_witness.py`, `loader/manifest.py`, and `testing/deploy_profile.py` to unwrap FastAPI `>=0.163` `_IncludedRouter` wrappers so no module route bypasses startup checks or runtime wrapping. Adapted `IndexedDispatch` / `install_route_index()` to `APIRouter.app` and `_IncludedRouter`, updated `install_route_runtime()`, `install_durable_capture()`, and `_durable_guard()` for `_EffectiveRouteContext`, guarded slotted `Dependant` in `idempotency/automatic.py`, and synced `_runtime_app()` with FastAPI `0.170.1`'s `HEAD` `StreamingResponse` fallback. Widened `VERIFIED_FASTAPI_RANGE` to `((0, 170), (0, 171))`.
- **Upgrade `starlette`, `gunicorn`, and `joserfc`** (PR #429, closes Snyk PRs #411, #347, #412). Updated `starlette` `1.6.0 → 1.11.2` (`<1.12`), `gunicorn` `26.2.0 → 27.0.1` (`>=27.0.1,<28`), and `joserfc` `1.7.7 → 1.8.0` across locks and benchmark requirements, and updated the precompressed admin console `Vary` check for `Accept-Encoding, Origin`.
- **Retain temporary `pip-audit` ignore for `CVE-2026-137940`** (PR #413). `pillow` `13.0.0` remains the latest release on PyPI with no upstream patch available yet.

### Changed

- **Disable disposable test database/cache disk-sync waits (S3) and update `writing-tests` skill** (PR #428). Configured `fsync=off`, `full_page_writes=off`, `max_wal_size=2GB`, and `checkpoint_timeout=30min` (keeping server default `synchronous_commit=on`) on disposable test PostgreSQL in `deploy/compose/test.yml`, `.github/workflows/ci.yml`, and `.github/workflows/nightly-tests.yml` with read-back checks; disabled Redis persistence (`--save "" --appendonly no`) in `deploy/compose/test.yml` and `backend-tests-isolation`; set `PRAGMA synchronous = OFF` on disposable file-backed SQLite test engines in `sandloom.core.testing.database` with a read-back test (production SQLite driver unchanged); updated `.agents/skills/writing-tests/` and `.claude/skills/writing-tests/`.

## [0.7.0a21] — 2026-12-28

### Added

- **Batched token revocation** (PR #423). Added optional `get_many` and `set_subject_states` methods on `AtomicStoreProvider` (Redis `MGET` + `EVALSHA` pipeline; database sorted-key `FOR UPDATE` + batched upsert) and `revoke_users_tokens_on_commit`, preserving fail-closed `require_immediate=True` (`503` rollback on failure) and durable outbox rows. Adopted in `role_service.revoke_permission_from_role` and `organization_service.soft_delete`.
- **Admin batch user lookup and billing attention summary** (PR #423). Added `GET /api/v1/users?ids=...` (cap 100, strict `Role(Roles.ADMIN)` authz, no `COUNT(*)`) and `GET /api/v1/platform/billing/attention-summary` (`require_platform_admin`, bounded `LIMIT 101` subqueries), with admin console adoption and rolling-deploy fallbacks.
- **Single-serialization event publishing and stream info reuse** (PR #423). Added optional `publish_encoded` and `publish_many_encoded` on `EventTransport` / `EventTransportProvider` (using `meteorjson.Fragment` to eliminate double serialization) and optional `group_info` on `oldest_unacked_age_seconds` to skip duplicate `XINFO GROUPS` calls on non-idle streams.
- **Fast test lane and template DB harness** (PR #419, PR #420, PR #421). Added `sandloom test --fast` with `fast_guard.py` (enforced in CI `backend-static`), `sandloom.core.testing.template_db` (adopted in `test_split_conformance.py` and `test_backup_pg_dump_roundtrip.py`), and `.github/workflows/nightly-tests.yml`.

### Changed

- **Database migrations: saga leases and operational indexes** (PR #423). Added `core` revision `0016_saga_lease_and_indexes` (`saga_instances.claimed_until` and `claim_token` plus three partial deadline indexes, `audit_log (occurred_at, id)` plus a PostgreSQL-only `action varchar_pattern_ops` index via portable `prefix_index`, and `infra_lease (fence)`) and `billing` revision `0013_billing` (`ix_billing_psp_payment_states_updated_intent` on `billing_psp_payment_states (updated_at DESC, psp_payment_intent_id)` and partial `ix_billing_intents_open_compensations` on `billing_operation_intents (followup_at)`, created `CONCURRENTLY` on PostgreSQL and portably on SQLite). No index was added on `outbox_messages`.
- **Lease-based saga execution** (PR #423). `SagaRuntime.advance` releases `FOR UPDATE` and the database connection before `_claim_start` / `_invoke` on non-serial-writer databases, claiming leases through `UnitOfWorkContract` and CAS-updating by `(id, expected_version, claim_token)`.
- **Runtime and admin console performance improvements** (PR #422). Deferred heavy CLI imports and single-pass `archcheck/runner.py` indexing (`import run_tests`: `5469 ms → 170 ms`, `check_architecture.py`: `1813 ms → 997 ms`); added LRU/TTL/singleflight caches across token verification, tenant scope, remote authz facts, client IP parsing, metrics, and fingerprinting; cached probe/system DB engines, bounded `purge_terminal` with portable `skip_locked`, batched relay failure/held updates, and slimmed audit projections; pipelined Redis `XRANGE`/`XCLAIM`, added `EVALSHA` `renew_pending`, cached consumer inventory, and throttled stream lease heartbeats; streamlined logging redaction, tracing lookup, Celery JSON serialization, SMTP `SSLContext`, async filesystem storage ops, S3 zero-copy `bytes`, and atomic store LIFO pooling; moved Argon2id/IdP HTTP calls outside `FOR UPDATE` in SSO/password flows, pooled OAuth `httpx.AsyncClient`, switched token revocation to `UPDATE ... RETURNING`, and cached the admin console manifest/gzip; split admin console routes with `React.lazy` and trailing-slash `manualChunks` (`/login` initial JS `202.60 → 166.77 KiB gz`, −17.7%).
- **Test suite and CI pipeline architecture optimizations** (PR #416, PR #417, PR #418, PR #419, PR #420, PR #421). Expanded reusable CI jobs, introduced 4-way PR shards (`backend-tests`, `kernel-without-batteries`) and `isolation` sharding with LPT duration profiles, decoupled `backend-tests (py3.12, coverage, slow)`, split `admin.yml`, dropped unused Postgres setup in static/packages lanes, cached `RepoScan` AST scans, promoted safe module-scoped DDL fixtures (verified under single-file and randomized order checks), and fixed `writing-tests` audit findings across test suites.

### Security

- **Classify `revoke_users_tokens_on_commit` as a security call** (PR #424). Added `"revoke_users_tokens_on_commit"` to `SECURITY_CALLS` in `src/sandloom/core/archcheck/api10_rules.py`, tagged `PermissionService.revoke_permission_from_role` with `@sensitive_effect("admin")` (removing the stale `SANDLOOM-C022` waiver), and committed the English `writing-tests` skill mirrors (`.agents/skills/writing-tests/`, `.claude/skills/writing-tests/`).
- **Retain temporary `pip-audit` ignore for `CVE-2026-137940`** (PR #413). `pillow` `13.0.0` remains the latest version on PyPI with no upstream patch available yet; the temporary `--ignore-vuln CVE-2026-137940` in `.github/workflows/ci.yml` remains in place for this release.

## [0.7.0a20] — 2026-12-28

### Security

- **Harden HTTP, ingress, and auth boundaries** (PR #414). Idempotency request fingerprinting and reservation fail closed; client IP parsing and rate limiting handle IPv4-mapped IPv6 addresses and `X-Forwarded-For` safely; JWT recovery/verification edge cases are tightened.
- **Harden tenancy, SQL write admission, and projection tokens** (PR #414). Tenant `_verify_column_load` fails closed, `write_admission` closes the balanced-parenthesis `INTO` bypass, read-only policy/RLS/reconnect edge cases are tightened, and projection tokens verify HMAC before decoding JSON.
- **Harden billing, identity, and supply chain** (PR #414). Billing platform audit calls pass `required=True` and Stripe webhook locking is fixed; identity adds 2FA lockout enforcement on backup-code regeneration and disable, `fail_closed=True` on the `regenerate_backup_codes` rate limiter, removes a duplicate `RefreshToken` query on logout, and avoids reporting `has_backup_codes=True` when 2FA is disabled. Release workflow action references are pinned by full commit SHA, and monolith/microservices Compose definitions add Redis healthchecks.
- **Temporary `pip-audit` ignore for `CVE-2026-137940`** (PR #413). `pillow` `13.0.0` remains the latest release on PyPI with no upstream fix available yet; the temporary `--ignore-vuln CVE-2026-137940` in `.github/workflows/ci.yml` is retained for this release.

### Fixed

- **Harden drivers, lifecycle, and driver configuration** (PR #414). Fix lifecycle pool release, S3 object read size enforcement, Redis event bus loop affinity and client teardown, database lease SQLSTATE handling, bootstrap tier checks, and driver configuration parity.
- **Fix streams lease loss, saga rolling deploys, and RPC caching** (PR #414). Handle streams dispatch lease loss and poison messages cleanly, preserve saga compatibility across rolling deploys with improved registry/ops/sweep handling, fix pubsub backpressure/logging, and harden RPC proxy caching and readiness.
- **Fix loader, archcheck, generated writes, and admin client** (PR #414). Fix loader saga requirement merging and module capability derivation, tighten archcheck runner/rules, refuse inconsistent composition writes during `sandloom generate`, tighten critical lifecycle handling, and guard the admin console API client against corrupt tokens.

### Changed

- **Decompose seven largest `sandloom.core` modules into focused submodules** (PR #413). Split `archcheck/analyzers.py`, `cli/add.py`, `cli/consumer_copies.py`, `cli/dev/commands.py`, `infra/registry.py`, `sql_alchemy/portable.py`, and `tenant.py` into cohesive submodules while preserving their public facades and behavior.

## [0.7.0a19] — 2026-12-15

### Security

- **Replace orjson in the framework and its Redis and Celery drivers** (release-a19). The new releases use meteorjson without changing the JSON wire format. Upgrade the framework and its drivers together. Update the developer tool lock to use a patched filelock.

### Fixed

- **Load valid module dependency chains in any discovery order** (release-a19). The loader reports a cycle only when a full pass cannot load another module.
- **Start a new app from the README and pass tenant configuration to generated production services** (release-a19). The README uses the development CLI to prepare the environment and show an authenticated request. Apps without the tenancy module can now forward the selected tenant mode (and stable tenant ID, in single-tenant mode) to the app, worker and scheduler.
- **Keep local and remote calls consistent with their contract** (release-a19). The local adapter supports a contract method named `invoke`; nested read scopes with `memo=False` bypass the cache without changing the outer scope.

## [0.7.0a18] — 2026-12-04

### Breaking changes

- **An app with `ENVIRONMENT` unset and a database that is not on this machine no longer starts** (env-unset-not-dev). `ENVIRONMENT` still defaults to `dev`, but left unset it now refuses startup with SANDLOOM-B043 when `DATABASE_URL` or the `url` of an `INFRA` database instance is not shown to be local. Local means `localhost`, a loopback address, a unix socket or a file database; the check accepts only that. A `dsn` or `service` query parameter (either can name any host) is refused, and so is a non-file url that names no host. `PGHOST`, `PGHOSTADDR` and `PGSERVICE`, now settings of the `ops` tier, count for a PostgreSQL url that leaves the connection to libpq (`sandloom migrate` connects through it): `PGHOST` for a url with no host, `PGHOSTADDR` for a url with no `hostaddr`, a set `PGSERVICE` (a service entry can name any host) for a url with no host. The driver reads them from the process environment only, so one that only `.env` holds can refuse a database that is local. The app, the worker, the scheduler, `sandloom migrate` and the `sandloom` commands that boot the configuration all refuse. Upgrade: set `ENVIRONMENT=prod` in every deployment (the shipped compose profiles already do), or `ENVIRONMENT=dev` to develop against a database on another host. `sandloom doctor` reports the finding. An app whose database is on this machine starts as before and logs the startup warning.
- **A token from `sandloom dev token` is accepted only where `ENVIRONMENT` is set to `dev` or `test`** (env-unset-not-dev). With `ENVIRONMENT` unset the verifier answers `401` for the token and `mint_dev_token` refuses, where both treated the `dev` default as a development machine. Upgrade: write `ENVIRONMENT=dev` into `.env` (the scaffold already does).
- **A provider refuses a call made for a development token's user unless its own `ENVIRONMENT` is `dev` or `test`** (env-unset-not-dev). The caller's facts of an internal RPC call now carry the token's `dev_mint` marker, and the provider answers `401` (`rpc_caller_dev_token`) where it served the call before. Upgrade: none for a deployment; a split development setup runs every service with `ENVIRONMENT=dev`.

### Security

- **The admin console bundles React Router 7.18.7** (release-a18-ci). This updates the packaged console to a version that passes the production dependency audit.
- **A deploy that forgot `ENVIRONMENT` is no longer silently a development machine** (env-unset-not-dev). A production process with the variable missing accepted a token minted with its key on a developer machine, and lost every production validator. `Settings.environment_explicit` says whether any source of settings (the process environment, `.env`, a secrets file) gave `ENVIRONMENT`; the value of `environment` itself is unchanged, so nothing that reads `settings.environment` or `is_prod` changes. The verification cache is keyed on it.
- **The development token no longer crosses an internal RPC call into a production provider** (env-unset-not-dev). The caller facts dropped the `dev_mint` marker, so a provider whose own verifier would have refused the token served the call for its subject, role and tenant. A call that a provider makes on to a third service keeps the marker, so a chain of services is judged at every hop.

### Added

- **The saga testing docs name `tenant_id=`** (dogfood-harness-sagas). The Testing section of the sagas page shows `saga_harness.run(..., tenant_id=...)` and the one-liners' `tenant_id=`.
- `sandloom generate` now writes typed `role="view"` event classes for every producer channel into `<app>/shared/events/<channel_stem>.py` (applications) and `<module>/_generated/events/<channel_stem>.py` (module distributions declaring `define_module(..., consumes_events=[...])`). Imported generated views never register a producer, cannot publish, carry provenance headers, and are verified by `sandloom generate --check` / `sandloom test` (ADR-0013 amendment).
- Documented generated event views and the zero-framework abstract `Event` base alternative in `docs/modules/between/events.md`.
- `sandloom.sdk.events.decode(view, envelope)` to decode a delivered `EventEnvelope` payload into an `Event` view (ignoring unknown keys at every depth).
- Declarative denormalised projections via `Denormalized` and `Projection(..., denormalize=...)` in `sandloom.sdk.projections`: serialises writers on a local, version-guarded snapshot table (lock order: snapshot -> rows), inserts a `NULL`-version placeholder with no RPC when a primary event arrives first, refuses `delta` and `tombstone` mappers, requires tenant-first snapshot keys and nullable version columns (`SANDLOOM-B012`), and rebuilds denormalised sources before primary rows.
- `Projection(..., consumer_names=...)` to preserve existing durable consumer names when migrating hand-written L2 projection consumers to declarative `Projection`.
- **`scoped_text()` for tenant-scoped raw SQL** (raw-sql-scoped). Added `scoped_text(sql, *, param="tenant_id", **params)` to `sandloom.sdk.tenant` and `sandloom.core.tenant`. It fails closed without a bound tenant, requires `:<param>` in the SQL text, binds the current tenant parameter as `Uuid`, rejects overriding that parameter at call or execute time, and is verified at the cursor guard so reporting queries (CTEs, window functions) run without `unscoped()`.

### Changed

- Verified and locked in that generated apps' CI (`.github/workflows/ci.yml` + committed `.env.test`) runs `sandloom test --ci --full` against PostgreSQL (`postgres:16`) by default for both lean and batteries-included apps, with matching service credentials/port and no SQLite override. Documented the default PostgreSQL CI behavior in `docs/infrastructure/database.md`.
- `Base` (`sandloom.core.sql_alchemy.base.Base`) now defaults every `relationship()` (and `backref`) that leaves `lazy` unset (or sets `lazy="select"`) to `lazy="raise_on_sql"`. Accessing an unloaded relationship now raises `sqlalchemy.exc.InvalidRequestError` immediately instead of hitting `MissingGreenlet` under async sessions or triggering N+1 queries. Explicit `lazy=` strategies (`selectin`, `joined`, `write_only`, `raise`, etc.) are preserved, and eager loading with `selectinload()` / `joinedload()` is documented in `docs/modules/database/conventions.md`.
- **`sandloom dev run` starts the worker and the beat when a module needs periodic jobs** (dev-run-background). A new app made `--with billing` answered `503` on checkout and portal in development until its reconciler ran once, and `dev run` started neither a worker nor a beat. Now, when the composition requires a periodic job, `dev run` runs `sandloom worker` and `sandloom beat` beside the app server with its environment, prints their output behind `worker |` and `beat |`, and stops all of them on Ctrl-C, SIGTERM, a closing terminal (SIGHUP) or when the app server exits. A worker or beat that exits early is reported in one line while the app keeps running. On macOS a `prefork` worker refuses to start, so `dev run` runs its worker in the `solo` pool (the option goes into that worker's environment only; a `worker_pool` you set in `INFRA` is kept). A `dev run` that is killed outright (SIGKILL) leaves its processes running: its marker records them, and the next `dev run` of the checkout stops those that still run and says so. `--reload` reloads the app server only. `--no-background` serves the app alone and prints the two commands, as before. A deployment is unchanged: it runs `sandloom worker` and `sandloom beat` as processes of their own.
- **A saga step that raises `MissingTenantError` parks the saga at once** (dogfood-harness-sagas). The error is now classed `misconfigured` with code `tenant_required`, where it used to be `transient`: a saga started with no tenant bound retried until its deadline and then compensated or parked as `deadline_exceeded`. A remote provider's `MissingTenantError` now answers `400 tenant_required` over RPC (it was `500 provider_error`), and a step reads that code as `misconfigured` too. Upgrade: a tenant-less instance cannot be re-driven. It holds no tenant, so `sandloom sagas retry` parks it again, and starting the same business id under a tenant raises `SagaInputConflict`. Steps applied before the park stay applied, because the park does not compensate them: establish each applied step's outcome and reconcile it (compensate it or account for it), then start the work again under a tenant with a new business id, which derives new step keys. The parked row is kept. If you relied on the retries (a tenant bound by something that runs late), bind the tenant before the saga starts; tests pass `tenant_id=` to `saga_harness.run()`.
- **The saga sweep logs a missing lease at INFO outside production** (dogfood-harness-sagas). An unleased sweeper is the normal development shape; it stays a WARNING in production.
- Upgrade: run `uv run sandloom generate` in existing applications to generate `<app>/shared/events/<channel_stem>.py` (and `events/__init__.py`) so `sandloom generate --check` / `sandloom test` stay green. Existing hand-written event views continue to work unchanged.
- Rewrote `examples/projecthub` taskboard on declarative `Projection(denormalize=...)` and S4 generated event views.
- Upgrade note for apps that copied the earlier hand-written `taskboard` locked-snapshot pattern: add a migration making both denormalised version columns nullable with tenant-first unique constraints on `("tenant_id", <aggregate_id>)`, move the declaration to `<module>/projections.py` using `Denormalized(...)` and `consumer_names=` to keep existing durable inbox names, and remove hand-written `consumers.py`, `rebuilder.py`, and `_setup` registration.
- `sandloom new --with identity` (and `--with billing`, `--with admin`, any mix) without `tenancy` now writes `TENANCY_MODE=single` and a generated `SINGLE_TENANT_ID` into `.env` (commented in `.env.example`), as `--no-batteries` does: without the tenancy module no token names a tenant, so under `multi` the generated route answered 400 `tenant_required` for every token, real logins included. With `tenancy` bundled `.env` stays on `multi`. The README of an app without tenancy says it starts in single mode. Existing apps keep their `.env`; add the two lines (or the tenancy module) by hand.
- Startup logs one WARNING when a module is the tenant authority (`tenant_ids`) while `TENANCY_MODE=single`: the configured tenant binds every request, so the tenants that module grants are never selected.
- **Refined `SANDLOOM-C015` (`unsafe-tenant-sql`) for global-table raw SQL** (raw-sql-scoped). Static `text()`, `DDL()`, and `literal_column()` calls (and single-assignment module string constants) that name no `TenantScoped` table now pass `sandloom check` without `unscoped()`. Raw SQL naming a `TenantScoped` table, dynamic SQL, unreadable `U&"..."` identifiers, `exec_driver_sql`, and `Model.__table__` still fail `C015` and direct callers to `scoped_text()` or `unscoped()`.
- **Split the Guarantees & capabilities reference page into domain pages** (reference-guarantees-split). `tools/checks/guarantees.py render` now writes `docs/reference/guarantees.md` as a 37-line index page linking to six domain and status pages under `docs/reference/guarantees/` (`data-and-tenancy`, `events-and-effects`, `security-and-http`, `modules-and-contracts`, `infrastructure-and-operations`, and `gaps-and-infrastructure`), reducing the largest rendered page from 1,806 lines to 420 lines. `tools/checks/guarantees.py check` and `tests/architecture/test_guarantee_ledger.py` verify every split page and require every ledger area to be assigned to a page.

### Fixed

- **Source distributions contain one standalone build manifest** (release-a18-ci). Rebuilding a wheel from an sdist no longer depends on the checkout directory or tar extraction order.
- **Contract conformance recognizes a missing tenant** (release-a18-ci). The test helper compares local `MissingTenantError` with the RPC boundary's `400 tenant_required` without changing either runtime path.
- **Identity's redundant-index ratchet reads mapped models via `base_mappers()` and an architecture ratchet refuses new `Base.registry.mappers` readers** (base-mappers-ratchet). `src/sandloom_identity/tests/test_redundant_index_ratchet.py` now resolves identity's tables through `sandloom.sdk.testing.model_tables()` (which reads `base_mappers()`), avoiding `UnmappedClassError` when a refused declaration is still awaiting GC on the same xdist worker. `tests/architecture/test_base_mappers_ratchet.py` rejects any new `.registry.mappers` read across `src/` and `tests/`. `docs/reference/testing.md` notes that schema DDL on `sandloom_app`'s runtime engine can touch the base test database shared by xdist workers.
- **`sandloom dev run` stops its worker and beat once, and no longer leaves them behind** (dev-run-stop-lows). Follow-up to the background worker and beat of `dev run`. Every stop path except Ctrl-C sent each background process SIGTERM twice: a Celery worker logged its warm shutdown twice, and the beat released its lease twice (an error, and a lease that stayed for about 19 s, so the next beat waited). A process is now asked once. A Ctrl-C between the start of a background process and its registration no longer orphans it (it has a session of its own); an interrupt or an error right after the start kills it. The wait on the app server has an end: past the stop's 20 s deadline a server that never finishes its shutdown is killed, and the background processes are stopped after it. The app server ignores SIGHUP (it shares the terminal's process group, and uvicorn does not handle it), so a closing terminal reaches `dev run` first and everything stops in order.
- **The worker and the beat of `dev run` run the task queue instance the periodic jobs name.** A composition whose only task queue is not `default` failed to start the worker. With one instance named (and `SANDLOOM_WORKER_TASKQUEUE` unset) both get it; with several, `dev run` warns and keeps `default`.
- **`dev run` reads `INFRA` of `.env` as the worker does.** A line such as `INFRA='{...}' # my queue` was not read, so a macOS worker kept the `prefork` pool and refused to start. The `solo` pool also yields to a `worker_pool` or a non-`celery` driver that the composition's `DEFAULT_INFRA` selects.
- **A stale `dev run` marker, and leftovers, are checked tighter.** The marker records when its process started: a pid the system reused (after a reboot, say) is no longer taken for a running `dev run`. A leftover counts as the recorded process only within 2 s of its recorded start (was 10 s), is checked again before SIGKILL, and the wait after the kill is bounded. The "started" line of the worker and the beat is printed after they started and names only those that did.
- **A contract call in a `client` request runs on the test's session even when the route never opened `db()`** (dogfood-harness-sagas). Such a route ran the contract on the provider's own unit and missed the rows the test had flushed, against `docs/reference/testing.md`. The `client` fixture now binds the contract session for every request at the router, inside the app's request boundary; the production request path is untouched. A `client` request that runs in another context (a concurrent actor of the test) now shares the session with the others that overlap it and gives it back to the test's task when the last one ends.
- `sandloom add consumer` now refuses `--field name:type` when `type` differs from the producer's annotation (naming the producer's type) instead of writing a mismatched view field that fails SANDLOOM-C025 on `sandloom generate`.
- `sandloom add consumer` now reads literal defaults from `Field(default=...)` (and positional `Field(...)`) on a producer event class instead of refusing the channel as having a computed default.
- For a hand-written exported event schema, `sandloom add consumer` now writes optional properties without a `default` key as `T | None = None` (importing `T` and generating a valid sample value in the scaffolded test) and accepts JSON integer defaults on `number` properties as `float` literals.

## [0.7.0a17] — 2026-11-24

### Breaking changes

- **The static rules `cursor-listener` (C039) and the kernel-import rules (C002, C040, C042) catch the mistakes of ordinary code, and the docs now say so** (archcheck-356-accident-only). The rules catch what a module author or an AI agent writes in good faith. A deliberate bypass is not caught statically: this change adds no runtime refusal for a cursor listener or a kernel import, the connection a module opens itself never gets the cursor guard, and row-level security, where enabled, is the boundary. The owner chose this scope on 2026-11-24 (option B) over an allowlist of the forms a registration or an import may take, and the choice is open to review (tm archcheck-revisit-allowed-forms). Guarantees G-TENANT-24, G-TENANT-25, G-TENANT-29 and G-MODULE-02, ADR-0018 decision 8, the multi-tenancy page and the explain texts no longer say "by capability, not by spelling".
  - **C039 cannot be waived.** A `# sandloom: allow cursor-listener <reason>` comment no longer admits a listener, and the message says the comment does not apply. Register a listener outside module code (a driver, the startup, a test), or move a query counter into a test of the module.
  - **C039 sees three more events**: `handle_error`, `after_execute` and `engine_connect` are refused in `event.listen` in module code, because their listeners are handed the raw connection, cursor or result. An ORM session as the target (`event.listen(Session, "close", fn)`) stays allowed, as do the module's own `self.do_execute` and a dict key that spells an event name.
  - **C042 refuses every kernel entry in an application's `allowlist`**: `["sandloom.core"]`, `["sandloom.core.database*"]` and globs such as `sandloom.cor?` too. Only the framework's own tree may excuse one named kernel module under one business module's files. Upgrade: move the import to `sandloom.sdk` and delete the entry.
  - **`sandloom test` fails the architecture check of a root that has no manifest**, where it skipped the check.
- **An application manifest that exempts a package from the import check, lists the kernel in `test_api` or `shared_api`, or excuses it in `allowlist` is refused by every command that reads it (SANDLOOM-C040, C041, C042)** (archcheck-kernel-import-holes). After the `public_api` refusal (C038) three other keys of `architecture_rules.yml` still let a business module reach `sandloom.core`. `kernel_package: m` and `framework_packages: [m]` take the package `m` out of the import check and out of the business modules. `test_api: [sandloom]` was never validated, and a module's tests import everything it lists. `allowlist: [{file: "*", imports: ["sandloom.core*"]}]` excused the whole kernel for every file. `load_rules` now raises, so `sandloom check` exits with 2 before it scans a module, and `generate`, `test`, `add` and `add deploy` stop with the same code. There is no warning phase.
  - **C040** `kernel_package` and `framework_packages` are for the framework's own tree only: top-level modules, `kernel_package: sandloom`, and the running kernel as `sandloom` under `modules_path`. An application sets neither. A manifest that only spells `modules_package: ""` and `kernel_package: sandloom`, or that makes a `sandloom/core` directory by hand, is refused too: the check compares resolved paths with the real kernel.
  - **C041** `test_api` and `shared_api` may not list `sandloom`, `sandloom.core`, or a `sandloom.core` module that is not a test surface. `sandloom.core.testing`, `sandloom.core.contract_testing` and `sandloom.sdk.testing` stay valid. `shared_api` gets the same refusal as `test_api`, which goes beyond the task's wording.
  - **C042** an application's `allowlist` excuses no kernel module: every entry whose `imports` admit `sandloom.core` or a private layer of `sandloom.sdk` is refused (`["sandloom.core"]`, `["sandloom.core.database*"]` and a glob such as `sandloom.cor?` included). The framework's own tree keeps the narrow form: specific imports (`sandloom.core.database*`, not `sandloom.core*`, `sandloom*` or `*`) under a `file` of one module. An entry that admits nothing of the kernel (`file: "*"` with `sqlalchemy*`) is not touched.
  - A malformed `allowlist` (not a list, an entry that is not a mapping, an entry without `file` or `imports`, a value that is not a string) now raises a `ManifestError` naming the entry. It used to be ignored without a word, or fail with an `AttributeError` when the first import reached it.
  - `sandloom add` now reports every manifest refusal (C038, C040, C041, C042) as the refusal. It sent a refused manifest to "run from the project root" for all but C038.
  Upgrade: run `uv run sandloom check`. Delete `kernel_package` and `framework_packages` from the manifest of an application, delete the kernel entries from `test_api` and `shared_api`, and delete each `allowlist` entry that names the kernel. Then move each import the check reports to `sandloom.sdk`. The messages and `uv run sandloom explain SANDLOOM-C040` (C041, C042) say what to delete. The repository's `architecture_rules.yml` and the six examples need no change.
  Docs: [upgrade](https://sandloom.dev/docs/operate/upgrade/), [error codes](https://sandloom.dev/docs/reference/error-codes/).
- **The session-parameter forms are removed: `db()` is the one spelling** (dx-module-less-boilerplate). Five forms took the session as a parameter and are gone, with no deprecated second form and no detection by argument count. Each fails with a `TypeError` that names the rewrite: the first three where the function is declared, the last two at the call that passes a session first:
  - `local_step("s", apply=fn)` with `async def fn(session, ctx)` (also `compensate=`): `TypeError: local_step(apply=...) takes async def f(ctx) and writes through db(); ...`, when the saga module is imported. Write `async def fn(ctx)` and read and write through `db()`.
  - `authorize_resource(loader=load, ...)` with `async def load(id, session)`: `TypeError: authorize_resource(loader=...) takes async def load(id) ...`, when the route's dependency is built. Write `async def load(id)` and read through `db()`.
  - A projection consumer handler `async def h(session, envelope)`: `TypeError: consumer '<name>': handler takes async def f(envelope) ...`, when the descriptor is built. Write `async def h(envelope)` and write through `db()`.
  - `monotonic_upsert(session, Row, key=..., ...)`, `monotonic_update` and `monotonic_delete`: `TypeError: monotonic_upsert(session, ...) is gone: it writes through db() ...` when the first argument is a `Session` or `AsyncSession` (any other extra argument keeps Python's own `TypeError`). Write `monotonic_upsert(Row, key=..., ...)`: the keywords are unchanged and a keyword call (`target=Row`) works.
  - `await projection.apply(session, group, event, mapper)`: `TypeError: projection.apply(session, group, event, mapper) is gone: it writes through db() ...` when a `Session` or `AsyncSession` comes right after the projection. Write `await projection.apply(group, event, mapper)` inside a unit.
  The kernel runtimes keep `(session, ...)` internally behind adapters, and a raw L2 consumer registered with `register_event_consumer` keeps `async def handler(session, envelope)`. The [upgrade guide](https://sandloom.dev/docs/operate/upgrade-1.0/#session-parameters-leave-the-author-surface) has the table.
- **`Owner` and `authorize_resource` leave the root `sandloom.sdk`; `Account` joins it** (dx-module-less-boilerplate). `from sandloom.sdk import Owner` is an `ImportError`: write `from sandloom.sdk.authz import Owner, authorize_resource  # sandloom: advanced <reason>`. `from sandloom.sdk import Account` replaces `from sandloom.sdk.authz import Account  # sandloom: advanced ...`. `fake_access_fact` is advanced too: its import needs the marker.
- **`View(name, row)` is removed; `Projection.view(row)` replaces it** (dx-sp-s1-view-status). `from sandloom.sdk.projections import View` is an `ImportError`. `View` resolved the projection by name at the first request, so a typo was a `LookupError` there and any module could read another module's projection by name, with no owner check. `Projection.view(row, *, on_stale="serve", wait_ms=None)` binds the object: a misspelt projection is a `NameError` when the file is imported, and only a module that can import the projection reads it. Upgrade: `Annotated[ProjectionView[Row], View("notes.board", Row)]` becomes `Annotated[ProjectionView[Row], BOARD.view(Row)]`, with `BOARD` imported from the module's `projections.py`; the keywords are unchanged. A module that read another module's projection by name declares a projection of its own, fed by that module's events. `view` refuses an `on_stale` other than `"serve"` or `"source"` and a negative `wait_ms` with `SANDLOOM-B012` when it is called. `ProjectionView` stays in the advanced tier.
- **A read of an operation no module declares is refused** (dx-sp-s2-read-ops). `Reads.one` and `Reads.page` (so `PlannedReads`, `SnapshotReads`, `UowReads`, `read_scope` and a planned `@contract.read`) raise `UndeclaredOperation` (a `PlanningError`, code SANDLOOM-R022, `sandloom explain R022`) at the first read of a `ReadOperation`, `ListOperation` or `JoinRead` that no loaded module declared. The message names the fix: declare the operation at module level in the module that owns its entity, usually in `services/operations.py` imported by the module's `api.py` or services. Before, such an operation (built inside a handler, or in a helper no module imports) compiled lazily and ran with no startup planning and no line in `/diagnostics/core`. The check runs once per operation and adapter, on the plan-cache miss: the cached path of a declared read is unchanged. A handle on a fixed `adapter=` and `session_reads(db())` skip it. Upgrade:
  1. Move an operation built at request time to module level (`item_by_id = ReadOperation(...)` next to the models it reads), and import that file from the module's `api.py` or services. Discovery registers it at boot.
  2. A module that already lists its operations in `setup=` through `core.register_operations(*OPERATIONS)` keeps working: the call is idempotent. Delete it (and the `setup` when nothing else is in it) to get the short form.
  3. An operation over a table no module package holds (a kernel table, an app-level shared model) is never discovered: keep `core.register_operations(op)` in the `setup=` of the module that reads it.
  4. A test that builds an operation in its body and reads it through `Reads(core)` declares it first with `ModuleAPI(core).register_operations(op)`, or reads it with `session_reads(db)`.
- **The `legacy_tokens` compatibility mode is removed** (legacy-tokens-remove). A verifier always behaves as ADR-0014 decision 4 stage 3: a token without `cpv` gives no rights where a policy needs a protected claim (401 `token_policy_outdated`), and one refresh at an issuer returns a token with `cpv`. Removed: `LegacyClaimsTokens` (`sandloom.sdk.app`), the `legacy_tokens` argument of `create_app`, the `claims.legacy_tokens` block of `/diagnostics/core`, the `claims` section of `sandloom doctor` (`--skip claims` is refused as an unknown section), the `claims_policy_legacy_tokens_total` metric, and the deploy-profile check's agreement on `legacy_tokens` with its adoption-release gate (SANDLOOM-T014 keeps every other invariant). The guarantee G-RISK-14 is retired. `previous=` and `cpv` stamping are unchanged. Upgrade: delete `legacy_tokens=LegacyClaimsTokens(...)` from the composition root, remove `claims` from any `sandloom doctor --skip` list, and roll the issuers and verifiers of a deployment out from the same release; a token minted before `cpv` existed gets one 401 and refreshes.
- **A `public_api` that lists the kernel is refused by every command that reads the manifest** (public-api-drop-core). A business module imports `sandloom.sdk` and nothing of `sandloom.core`, and the manifest now says so: `load_rules` raises SANDLOOM-C038 for a `public_api` entry that is `sandloom.core`, a `sandloom.core.*` module or the bare `sandloom` (the import check matches an entry by prefix, so each would still let a module import the kernel). `sandloom check` exits with 2 before it scans any module, and `generate`, `test`, `add` and `add deploy` stop with the same code. There is no warning phase. The private layers of the sdk (`sandloom.sdk._*`, `sandloom.sdk.*._*`) are forbidden imports whatever the manifest says, so the sdk default of `public_api` does not admit them by prefix. The C038 check reads `public_api` only, not `allowlist`, `framework_packages` or `kernel_package`. The message names the entries to delete and points at `docs/operate/upgrade.md`. `DEFAULT_PUBLIC_API`, the list a manifest without `public_api` gets, is the `sandloom.sdk` modules; the repository's `architecture_rules.yml`, the six examples and the `sandloom new` scaffold list no `sandloom.core` module (the scaffold's README no longer calls `sandloom.core.*` the allowed API), and `public_api_baseline.json` no longer records `sandloom.core.di`, `facade`, `module_api`, `descriptors`, `orm` and `projections`. Upgrade: delete every `sandloom.core.*` line from `public_api` in your `architecture_rules.yml` (an application scaffolded before this release lists six), run `uv run sandloom check`, and move each import it then reports to its `sandloom.sdk` home ([Public API 1.0](https://sandloom.dev/docs/operate/upgrade-1.0/)). A module's tests keep `sandloom.core.testing` and `sandloom.core.contract_testing` through `test_api`.
- **A `TenantScoped` model is refused when it is defined if its plain insert would reach another tenant through the database** (tenant-orm-insert-gaps).
  The cursor guard sees the values and the filters of a statement, not what the database does with an insert whose every value is the bound tenant's. Three declarations let it reach another tenant's row, and each raises `UnsafeTenantModelError` (an `UnsafeTenantOperationError`) with its own code before any table or row exists.
  `SANDLOOM-R019`: a `REPLACE` conflict clause (SQLite's `sqlite_on_conflict="REPLACE"` on a primary key, a unique constraint or a column) deletes the row that holds the key, whichever tenant owns it. `SANDLOOM-R020`: a foreign key from a tenant table to another tenant table that does not pair `tenant_id` on both sides lets the insert lock and probe a parent row of another tenant, which PostgreSQL does outside row-level security; the error names the composite key to use. The table of a joined subclass is a tenant table without a tenant column: no key on it or to it can pair one, so only its inherit key (its primary key to the table it inherits from) is exempt, a key of the subclass is declared on the base table, and a key to the subclass targets the base table. `SANDLOOM-R021`: the attribute `tenant_id` must be a mapped column over exactly one plain `Column` of the model's own tables, with the default comparator, and of exactly SQLAlchemy's `Uuid`. A `synonym`, a `hybrid_property`, an expression, a comparator of its own, a subclass that leaves the column out, a second column called `tenant_id` that the attribute does not map, and a `TypeDecorator`, a `UserDefinedType`, a subclass or a `type_coerce` of the column are refused: the guard, R020 and R021 would read a column other than the one a statement binds, and `tenant_upsert` relied on the type.
  The check reads every table the mapper of a `TenantScoped` class maps, however it was declared (`__table_args__` or a column keyword, `mapped_column` or `Column`, a mixin, inheritance, imperative mapping, one `Table` under two models), and refuses a constraint or a column attached to such a table afterwards. It runs once when the model is defined and costs the keys of the new model plus the keys that point at it; no statement pays for it.
  **Upgrade:** a foreign key to another tenant table becomes composite, `ForeignKeyConstraint(["tenant_id", "parent_id"], ["parent.tenant_id", "parent.id"])`, over a `UniqueConstraint("tenant_id", "id")` on the parent, with a migration for an existing table. A joined subclass moves its foreign keys to the base table, and a key to a subclass targets the base table. A model with `sqlite_on_conflict="REPLACE"` drops the conflict clause (R019 refuses it on any key, composite included). A model that maps `tenant_id` through a synonym, a hybrid or an expression maps the column itself. A tenant column of another type becomes `Uuid`, and the conversion moves to a column that is not the tenant. A foreign key to a table without `tenant_id`, and one declared on a table that is not `TenantScoped`, are not read.
  Docs: [Multi-tenancy](https://sandloom.dev/docs/modules/database/multi-tenancy/#what-the-database-does-with-a-plain-insert), [ADR-0018, decision 7](https://sandloom.dev/docs/adr/0018-tenant-guard-at-the-cursor/) (G-TENANT-28).

### Security

- **The static rules close ten holes that ordinary code could reach** (archcheck-356-accident-only). C039: the event module reached through another sqlalchemy module (`from sqlalchemy.orm.events import event`) and a name or a file imported from another file of the same tree that binds one are followed, one hop (`from .helper import ev`, `from . import event`, `from . import helper` then `helper.ev.listen(...)`, `import pkg.helper as h` then `h.ev.listen(...)`), and the three events above are refused. C037: `conn.connection.cursor()`, `conn.connection.execute(...)`, `session.connection().connection` and a name bound to `<x>.connection` in the same function (`raw = conn.connection`, then `raw.cursor()`), the DBAPI connection and cursor under a connection, are reported; `self.connection.execute(...)` is not. A framework checkout checked with another checkout's environment is still refused by C040, and the message now names that cause. C002: after `import sandloom.sdk`, `import sandloom.shared` or `__import__("sandloom.sdk")`, a read of `sandloom.core.x` as an attribute is reported like the import, and so is `from sandloom import *`; the `sandloom` package object is judged like `sys`, so only `.sdk` and `.shared` stay public. C040: a `sandloom/core` directory made by hand under `modules_path` no longer makes an application the framework's tree, because the check compares resolved paths with the real kernel.
  Upgrade: run `uv run sandloom check` and `uv run sandloom test`. `uv run sandloom explain SANDLOOM-C039` (C037, C002, C040, C042) lists what the rules still do not see: `getattr` on `builtins` or `importlib`, a module `collections` re-exports from `sys`, `exec` and `eval`, a computed `setattr` on the dialect, the closure of a function, the internals of `dispatch`, `runpy` and `pkgutil`.
  Docs: [ADR-0018, decision 8](https://sandloom.dev/docs/adr/0018-tenant-guard-at-the-cursor/), [multi-tenancy](https://sandloom.dev/docs/modules/database/multi-tenancy/), [upgrade](https://sandloom.dev/docs/operate/upgrade/), [error codes](https://sandloom.dev/docs/reference/error-codes/).
- **`sandloom check` refuses a listener at the cursor in a business module (new rule `cursor-listener`, SANDLOOM-C039)** (archcheck-cursor-listener). The tenant guard reads the compiled statement inside `dialect.do_execute`. A `before_cursor_execute` listener with `retval=True` sends other SQL text or other parameters than the ones it checked. A dialect listener (`do_execute`, `do_executemany`, `do_execute_no_params`) that returns `True` makes SQLAlchemy skip the whole cursor hook. ADR-0018 decision 8 named both as a seam and added no refusal. Module code is now refused the registration statically.
  The rule catches the mistakes of ordinary code, the ones a module author or an AI agent writes in good faith. A deliberate bypass is not caught statically; row-level security, where enabled, is the boundary. It refuses a string that names a cursor event (`before_cursor_execute`, `after_cursor_execute`, `do_execute`, `do_executemany`, `do_execute_no_params`, `do_setinputsizes`) or a pool or connect event whose listener is handed the raw DBAPI connection (`connect`, `checkout`, `do_connect`, and the rest of the pool events), wherever the string stands: `event.listen`, `@event.listens_for`, an aliased `event`, `listen` or `listens_for`, `from sqlalchemy.event import listen as l`, a name bound to the constant, a `getattr` lookup. It refuses a `listen` call whose event name it cannot read, the registrar used without a call, the `event` module passed around or stored, a star import, a dynamic import of `sqlalchemy.event`, the listener list `engine.dispatch.before_cursor_execute` and a read or assignment of a dialect's `do_execute` family. A listener on any other event (`before_insert`, `load`, `after_flush`, `do_orm_execute`, `before_execute`) stays allowed. Migration files are scanned like any module file. A module's tests are not.
  The rule is wider than the two kinds ADR-0018 named: `after_cursor_execute`, `do_setinputsizes` and the pool and connect events cannot rewrite a statement, but their listeners are handed the raw cursor or connection, which is what `exec_driver_sql` and `.raw_connection()` give and what C015, C031 and C037 already refuse in a module.
  Upgrade: run `uv run sandloom check`. A module that registers a listener on a cursor-level or a pool event is reported. Move a query counter into a test of the module. The rule cannot be waived: a `# sandloom: allow` comment does not admit a listener. Nothing changes at runtime: the seam stays open to code that is not a module (a driver, the application's startup, a test), and G-TENANT-25 still names it. The rule is G-TENANT-29. `uv run sandloom explain SANDLOOM-C039` lists what it does not see.
  Docs: [ADR-0018, decision 8](https://sandloom.dev/docs/adr/0018-tenant-guard-at-the-cursor/), [multi-tenancy](https://sandloom.dev/docs/modules/database/multi-tenancy/), [upgrade](https://sandloom.dev/docs/operate/upgrade/).
- **`framework-imports` (SANDLOOM-C002) reads `sys.modules` as an import** (archcheck-kernel-import-holes). `sys.modules["sandloom.core.database"]` is an import that never says `import`: it hands a module the kernel without any statement the check read. The rule now judges a read of `sys.modules` by the key it can name, with the same branches as `import <key>`, and reports it as `sandloom.core.database via sys.modules`. The key may be a literal, a constant fold (`"sandloom." + "core"`, an f-string over constants), or a name bound once to a constant string.
  The scan follows `sys` under any name: an alias, a chain of aliases in any order, `from sys import modules`, `from sys import *`, `os.sys`, `importlib.sys`, `__import__("sys")`, `importlib.import_module("sys")`, `sys.modules["sys"]`, a walrus. It follows `sys.modules` through an alias, `getattr(sys, "modules")` (and `builtins.getattr`, an alias of it), `vars(sys)["modules"]`, `sys.__dict__`, `attrgetter("modules")(sys)`, and reads by subscript, `get`, `pop`, `setdefault`, `__getitem__`, `in`, assignment and `del`.
  A use it cannot follow is refused under the same rule, as a `sys_modules` violation: a key it cannot read that may name the kernel (a variable, `f"sandloom.{x}"`, `"..." % x`, `.format`, a call), the bare key `"sandloom"` (the package hands out its `core`), the whole mapping (`.items()`, `.keys()`, `.values()`, `.copy()`, `.update()`, a loop, `dict(sys.modules)`, an argument, a stored alias), and `sys` itself handed to other code. Allowed: `sys.modules[__name__]`, a constant key of another package, and a key that starts with a prefix that cannot be the kernel (`"django." + name`), and `sys.argv`, `sys.exit` and the rest of `sys`.
  Upgrade: run `uv run sandloom check`. Import what the module needs from `sandloom.sdk`. A read that is not the kernel but is reported (`sys.modules.items()` in a diagnostic) is waived on its line with `# sandloom: allow framework-imports <reason>`, which is reviewed like raw SQL. Nothing changes at runtime. The kernel's own files, `framework_packages` modules, a module's tests and migrations are not scanned, as for imports. `uv run sandloom explain SANDLOOM-C002` lists what the scan still does not see: `pkgutil.resolve_name`, `importlib.util.find_spec`, `eval` and `exec`, and a module's tests.
  Docs: [upgrade](https://sandloom.dev/docs/operate/upgrade/), [error codes](https://sandloom.dev/docs/reference/error-codes/).
- **A url that `urllib` cannot parse no longer carries its password into more kernel errors** (kernel-safe-urlsplit). A netloc character that Unicode-normalizes to `:` `/` `?` `#` or `@` (U+FF1A, say) makes `urlsplit` raise a `ValueError` whose message holds the whole netloc, `user:password` included. The kernel read `DOCKER_HOST` (`sandloom dev`) and the process urls of `contract_testing.split_env` with a bare `urlsplit`, and `split_env` also echoed a well-formed url that is not http(s) with its password; `DOCKER_HOST` now answers a one-line `DockerUnavailable` that names none of its text, and `split_env` reads its urls through `sandloom.core.url_split.split_url` and prints `redact(url)`. The database url of the backup commands and the "database unreachable" warning at startup read through `split_url` too, which replaces the private copy of the backup module. The fixed message of `split_url` now also says how to write the url (plain ASCII host and credentials, closed IPv6 brackets), so the backup commands' message starts with "the url cannot be parsed" instead of "a database url cannot be parsed". A url that was refused is refused now: only the message changes. `TRACING_URL` and `SERVICE_BINDINGS` urls (`sandloom.core.config`) keep their own guard: the configuration layer cannot import `sandloom.core.url_split` (ADR-0007), and neither echoes the url.
- **A data-modifying CTE could write across tenants** (tenant-guard-cte-dml). Under a bound tenant, `insert(Other).add_cte(update(Item)...cte())` (or any statement with an INSERT/UPDATE/DELETE CTE) rewrote or deleted another tenant's rows, because the tenant criteria only scope SELECTs. The check now reads the compiled SQL at the cursor of every engine the framework builds, so it covers a session, `session.connection().execute` and an engine, and every place the statement tree can hang a CTE (loader options, multi-row `VALUES`, a function statement, a lightweight `table()` or a second `Table` object for the same table). Matching the tables a DML CTE reaches kept missing shapes (`quote=False` names, `schema_translate_map`, tables named only through columns, SQL-expression defaults), so no table is matched: **behaviour change**, any statement with an INSERT/UPDATE/DELETE CTE is refused with `UnsafeTenantOperationError` (`MissingTenantError` with no tenant bound) unless inside `unscoped()`, including a DML CTE on a table that is not `TenantScoped`, which was allowed before. Wrap such a statement in `unscoped()`. SELECT-only CTEs are unchanged. An engine built outside the framework's drivers carries no cursor check.
- **`unscoped()` is bounded by its block** (tenant-guard-cte-dml). A task created inside the block copied the context with the bypass set and ran unguarded for its whole life; the bypass now ends with the block, so a task still running after it is guarded again. Await such a task inside the block, or give it its own `unscoped()`. Nested blocks hold the bypass while any is open, and an event consumer's delivery always runs guarded, even when its bus task was first started inside an open `unscoped()`. A non-scope value in the bypass variable no longer crashes every guarded statement.
- **The tenant guard's limits at the cursor are named: a `before_cursor_execute` listener with `retval=True`, and a dialect listener that runs the cursor itself, act after the guard read the statement or instead of it** (tenant-guard-cursor-listener).
  The cursor rule reads the compiled statement of the execution context, inside `dialect.do_execute`. SQLAlchemy runs the `before_cursor_execute` listeners before that call, on the engine, on a connection and on the `Engine` class alike, so a listener registered with `retval=True` can send other SQL text or other parameters than the ones the guard checked, and reach another tenant's rows. It runs the dialect listeners (`do_execute`, `do_executemany`, `do_execute_no_params`) before that call too, and skips the dialect method when one returns `True`. A listener that runs the cursor itself and returns `True` therefore skips every check of the cursor hook for that statement: the tenant rule, the data-modifying CTE check, write admission (SANDLOOM-R007), the owner check (SANDLOOM-R013), the money rule (SANDLOOM-B014) and the `tenant_rls` setting sync. Row-level security still filters, by the setting an earlier statement of the transaction set. For the tenant rule the reach is that of `Connection.exec_driver_sql`, which the guard has no compiled statement for. G-TENANT-25 now lists both under "Not covered", ADR-0018 records them as decision 8, and the multi-tenancy page names them under "Cases the check does not see". A `before_execute` listener with `retval=True` is not part of it: it replaces the clause before it compiles, and the guard refuses the replacement.
  No refusal is added, and no code changes. A startup scan of the engine's listeners costs nothing per statement but misses a listener registered later, a connection's and the dialect's, and tells a `retval=True` listener apart by a private SQLAlchemy name. A per-statement comparison of the SQL text costs 12.4 ns a statement in a microbenchmark, does not see replaced parameters or a dialect listener, and would refuse every `insertmanyvalues` batch, whose rewritten statement SQLAlchemy sends itself. The numbers are in ADR-0018 decision 8. In module code, the new rule `cursor-listener` (SANDLOOM-C039, above) refuses registering a listener on these events.
  Docs: [ADR-0018, decision 8](https://sandloom.dev/docs/adr/0018-tenant-guard-at-the-cursor/) (G-TENANT-25), [multi-tenancy](https://sandloom.dev/docs/modules/database/multi-tenancy/).
- **The legacy `Session.bulk_*` methods bypassed the tenant guard** (tenant-guard-read-paths). `Session.bulk_update_mappings` rewrote another tenant's row by primary key, and `bulk_insert_mappings` / `bulk_save_objects` planted rows with any `tenant_id`, because they run neither the ORM-execute guard nor the flush ownership check. **Behaviour change:** all three are now refused with `UnsafeTenantOperationError` on a `TenantScoped` model (or any mapper over its table) unless inside `unscoped()`, with or without a bound tenant. Use ORM instances (`session.add`), or wrap a trusted system import in `unscoped()`. The same calls on a model that is not `TenantScoped` are unchanged.
- **Another tenant's rows could be read or copied through SQL a statement hides** (tenant-guard-read-paths). Under a bound tenant, `with_expression(...)`, `with_loader_criteria(...)`, the extra criteria of `selectinload(Parent.children.and_(...))`, `insert(Other).values(...)` (dict, keyword arguments and multi-row), and a bare `func.f(select(...))` executable read other tenants' rows, because the guard looked only at what `get_children()` lists and skipped every statement that is not a select, insert, update or delete. The guard now reads loader-option expressions and `VALUES` rows, and runs for every statement except `text()`. **Behaviour change:** a `with_expression` subquery and a bare function that reach a `TenantScoped` table are refused with `UnsafeTenantOperationError` (`MissingTenantError` with no tenant bound) outside `unscoped()`, and a SQL-expression column `default=` / `onupdate=` that reads a `TenantScoped` table on a table that is not tenant-scoped is refused on an INSERT/UPDATE statement and at flush. Subqueries in loader criteria, relationship `and_(...)` and `values(...)` that go through a `TenantScoped` model are scoped to the bound tenant; a raw `Table` reference there is refused. Set a default value in Python, or wrap the write in `unscoped()`.
- **The tenant guard now sits at the cursor, not only in the statement walk** (tenant-guard-read-paths, ADR-0018). Three red-team rounds kept finding SQL that reaches the cursor without the ORM guard seeing it: `session.connection()` Core calls, a `ctx.connection` call in a column default, a `Table` of another `MetaData`, a `@compiles` element, a flush of a forged instance, an identity-map hit, a `secondary` or `column_property` over a raw tenant table, a caller-supplied value for the tenant criterion parameter. The cursor of every engine the framework builds now refuses, outside `unscoped()`, any compiled statement that names a `TenantScoped` table, matched by name with the schema ignored, unless the ORM guard approved that very statement or it is a flush write of rows the unit of work verified. The refusal is `UnsafeTenantOperationError` under a bound tenant and `MissingTenantError` with none. **Behaviour change:**
  - Core on `session.connection()` or an engine over a tenant table is refused, because no ORM execute guard approved it. Run ORM statements over the entity through `session.execute`, or wrap trusted system access in `unscoped()`. A `text()` passed straight to `session.execute` is unchanged and stays the caller's responsibility.
  - **Upgrade: DDL over a tenant table runs in `unscoped()`.** A `DDL(...)` element, `metadata.create_all` / `drop_all` and index creation name the table, so the cursor refuses them outside `unscoped()`. `ensure_model_schema` and the test harness's schema reset do this already. A test fixture that creates or drops the tables of a tenant model wraps its DDL in `with unscoped():`. The `unsafe-tenant-sql` check (`SANDLOOM-C015`) now flags `DDL(...)` outside `unscoped()` like `text()`.
  - The scan of a raw fragment (`text()`, `literal_column()`, a `DDL()` string) counts every bare word whatever its quoting. A literal or a comment that spells a tenant table's name is refused as reaching it, and a PostgreSQL `U&"..."` identifier counts as every tenant table.
  - A flush write is an allowlist, over the `Table` objects (by identity, not by name) of the mappers the unit of work verified in that flush: an INSERT must carry an explicit `tenant_id` equal to the bound tenant, and an UPDATE or DELETE must name a row, by primary key, that the unit of work verified in that flush. A statement that a column default or a listener wrote on the flush connection is refused unless it passes the same checks: a listener's UPDATE or DELETE that pins, by primary key, a row verified in that flush is admitted without `unscoped()`. An INSERT or UPDATE that sets `tenant_id` through values of its own (`.values(tenant_id=...)`, an expression, a positional row) is refused whatever its parameters say. **Upgrade:** a `before_flush` / `before_insert` listener that writes a `tenant_id` value of its own runs the write in `unscoped()`, or sets the attribute on the instance.
  - The load of a deferred or expired column, and the flush UPDATE or DELETE of an instance, are refused for an instance with no stamp of the bound tenant: one built by `merge(load=False)`, unpickled, or passed through `make_transient_to_detached`, or loaded by a `load_only()` / `defer()` projection that left out `tenant_id`. Load it first (include `tenant_id` in the projection), or wrap the write in `unscoped()`. The stamp of an inserted instance is set when the flush succeeded and kept only once the root transaction committed. The session tracks inserts per transaction: a released savepoint hands its inserts to its parent, and a rollback, a `close()` or any end of a savepoint or root transaction that never committed clears the stamps of the inserts it owned. A flush that fails rolls back the database transaction of its savepoint or root, which stays open: the stamps of the inserts that transaction made go at once, and those of the transactions around a rolled-back savepoint stay.
  - `Session.get`, `get_one` and a many-to-one lazy load return an identity-map instance only when it carries the bound tenant's stamp, and run the scoped query otherwise. With no tenant bound they raise `MissingTenantError`.
  - A statement that carries the tenant criterion parameter itself, in its execution parameters or from a later listener, is refused, and a statement a later `do_orm_execute` listener replaced carries no approval.
  - A mapper whose `column_property` or `secondary` reads a raw tenant table refuses a bound statement over it that also reaches a tenant table; read the table through its mapped entity instead.
  - A same-named table in another schema is refused as a tenant table.
  `Connection.exec_driver_sql` has no compiled statement and is not checked; row-level security stays the strong boundary. Also not checked: a `text()` sent straight to `session.execute`, a raw reference hidden inside a statement the ORM guard approved (a custom `@compiles` element in an ORM select), a column load of a stamped instance with no tenant bound, SQL the database builds on its own (PostgreSQL dynamic SQL such as `query_to_xml` with a concatenated name, `table_to_xml(oid::regclass)` and `DO $$ ... EXECUTE ... $$`, and a view, function or trigger over a tenant table; row-level security holds these only for objects that run under a role its policy applies to, so give a view `security_invoker = true` and write functions as `SECURITY INVOKER`), the stamp of an inserted instance after a rollback of an OUTER connection transaction the session never saw, a primary key that another tenant took while an instance of the old row is still held (the stamp does not re-read the row; use keys that are not reused across tenants), the guard's private state and private SQLAlchemy APIs.
- **The cursor guard admits one conflict insert on a tenant table, the one `tenant_upsert` builds** (tenant-upsert-helper).
  The helper marks the statement it runs, and the cursor admits it only when the statement that ran, read from the statement itself and never from the compiled object of its cache key, is an `INSERT` over the table that is, by identity, the `local_table` of a `TenantScoped` mapper, built of exact SQLAlchemy classes, whose SQL equals text for text the SQL of the statement the kernel's one builder (`canonical_tenant_upsert`) writes from the same parts, with the bound tenant in every parameter set and in the `WHERE` of the update. The mark alone admits nothing, counts only at the cursor, and is removed when the call ends. A statement that is refused does not decide for the next one. Every other conflict insert on a tenant table, `DO NOTHING` included, stays refused outside `unscoped()` exactly as before (G-TENANT-27).
  **Upgrade:** code that ran `conflict_insert` on a tenant model inside `unscoped()` to upsert one tenant's rows moves to `tenant_upsert`. It needs a unique key that includes `tenant_id`; a model whose only unique key leaves the tenant out keeps `unscoped()` or gets such a key in a migration.
- **A tenant is compared by its exact type: a `uuid.UUID` subclass whose `__eq__` says yes no longer counts as the bound tenant** (tenant-upsert-helper).
  The flush guard, the cursor guard and the helper accept the bound tenant only as a plain `uuid.UUID` equal to it. A driver's own honest subclass (asyncpg returns one) whose value, `__eq__`, `.int` and `.bytes` all equal the bound tenant is replaced by the plain value before the flush; a subclass that disagrees with itself raises `TenantMismatchError`, and one set after the flush check is refused at the cursor (G-TENANT-25, G-TENANT-26).
  **Upgrade:** none for code that stores `tenant_id` as a `uuid.UUID`, or that reads it from the database. A model that put a `uuid.UUID` subclass of its own, with a custom `__eq__`, into `tenant_id` assigns the plain `uuid.UUID` instead.

### Added

- **SANDLOOM-B042: a misspelled `INFRA` option is refused with the accepted keys** (dx-config-no-silent). `urll` for `url` raised a bare `extra_forbidden`. The refusal now names the instance and driver, every unknown key with the nearest accepted one, and the accepted keys. `UnknownDriverOptionError` is a `ConfigSchemaError`, so code that catches that keeps working.
- **`sandloom dev token`: an access token for your own routes, in the first hour** (dx-dev-token). `uv run sandloom dev token [--tenant UUID] [--role NAME]... [--user UUID] [--ttl-minutes N] [--quiet]` prints a token on stdout and what it carries on stderr, so `TOKEN=$(uv run sandloom dev token)` works. The app accepts it like one it issued: it is signed with the app's own key and carries the `cpv` digests and `claims_sources` that the composition's `claim_authorities` ask for (ADR-0014), which a hand-signed JWT lacks. A `--role` or `--tenant` the composition assigns to no module is refused with the missing assignment named, never minted and then dropped by the verifier; no permissions are minted. Every token carries a sealed `dev_mint` claim, and `decode_token` refuses a token with it unless the verifier's own `ENVIRONMENT` is `dev` or `test`: a token minted with a production key (a production `.env` copied with `ENVIRONMENT=dev`) is not accepted by production. The command also refuses outside development: `ENVIRONMENT` must be exactly `dev` or `test` (unset, `Dev` and `prod` are refused; the app itself runs as `dev` when it is unset), every host of `DATABASE_URL` must be this machine (read as SQLAlchemy reads it: its address, its `host` and `hostaddr` parameters, and `PGHOST` when the url names none; loopback, `localhost`, a unix socket or a file database; no flag overrides it), and `CI` must not be set to a true value (`1`, `true`, `yes` or `on`). The check runs on the raw environment and `.env`, again on the loaded settings in the child process that composes the app, and a third time in the mint (`sandloom.core.auth.dev_token`). The signing key is never printed; a settings error is replaced by a fixed text, and the child's stderr shows only under `--debug`, without urls. The check covers `DATABASE_URL`, not the urls under `INFRA`. ADR-0014 records the amendment.
- **`sandloom add consumer --no-tenant` for an app without tenants** (dx-dog-consumer-tenant). It matches `add module` and `add event`: a view built from `--field` alone, with no producer schema found, gets no `tenant_id`. Pass it to `add event` and `add consumer` alike. A view of a found producer takes that producer's fields, so the flag changes nothing there.
- **`sandloom add module <m> --entity <name>` and `--empty`** (dx-migrate-scaffold). `--entity order` names the example `ShopOrder`, `shop_orders`, `/orders` and `shop.order.created.v1`. `--empty` writes the package and its migration chain with no table, route or event; the first model you write gets its revision from `sandloom migrate new`. The two exclude each other. An entity whose `<entity>_id` is a column the example already writes (`tenant` and `owner`, since the row has `tenant_id` and `owner_id`) is refused; with `--no-tenant`, `tenant` is allowed.
- **`sandloom migrate new` warns about a `NOT NULL` column with no `server_default`** (dx-migrate-scaffold). A Python `default=` is not a database default, so autogenerate renders `add_column(..., nullable=False)` and the revision fails on a table that has rows. The warning names each column and says to add a `server_default=` or to add it nullable, backfill, then tighten it.
- **`sandloom generate` warns about a consumer view that no longer matches its producer** (dx-migrate-scaffold). It runs the `SANDLOOM-C025` check and prints each finding as a warning that does not fail the command; `sandloom test` still fails on it.
- **`if_configured` on `enable_tenant_rls` and `disable_tenant_rls`** (dx-migrate-scaffold). A keyword-only `bool`, default `False`.
- **`NotFound`, `Conflict` and `Refused(status, detail)` in `sandloom.sdk`** (dx-module-less-boilerplate). A module raises its own refusal without importing FastAPI: `raise NotFound("No profile yet")`. They are `HTTPException` subclasses, so a route, a contract call and a saga step handle them as before: the response body is `{"detail", "code"}` with the code `not_found` or `conflict`, a contract caller gets the same refusal, and a saga step classifies them like the `HTTPException` it raised before. `Refused` takes a status from 400 to 499 and raises `TypeError` or `ValueError` for anything else; without a detail it answers the status phrase (`Client Error` for a status such as 499 that has none). A saga local step refuses for good on 400, 402, 403, 404, 410 and 422, parks the saga as misconfigured on 401, and retries any other status (`Conflict` 409 included). The name `NotFound` also exists in `sandloom.sdk.infra` (an infrastructure error, such as an object store's missing key). It is an unrelated class: `except NotFound` with `sandloom.sdk.NotFound` does not catch a storage miss, which stays a 500 until you catch `sandloom.sdk.infra.NotFound` and raise yours.
- **`Versioned`, a mixin for a model that feeds a projection** (dx-module-less-boilerplate). It adds `version: BigInteger` (default 1) and increments it in the same `UPDATE` statement, so a service stops bumping the version by hand. It also checks the update: the ORM writes `WHERE version = <the version the unit loaded>`, and a row another transaction updated in between makes the flush raise `sqlalchemy.orm.exc.StaleDataError` and write nothing, so no event carries a newer version with columns the unit never read. A joined-table child that changes only its own columns counts up too. Read the row with `select(...).with_for_update()` to wait for the other transaction instead. A `Versioned` model whose own `__mapper_args__` drops the check is refused when it is declared. It is in `sandloom.sdk.data` (advanced tier).
- **`db()` works where a session parameter remained** (dx-module-less-boilerplate). The `authorize_resource` loader (`async def load(resource_id)`), a saga `local_step` apply (`async def apply(ctx)`), a projection handler (`async def apply(envelope)`) and `monotonic_upsert` / `monotonic_update` / `monotonic_delete` (`monotonic_upsert(Row, key=..., ...)`) read the unit's session from `db()`. A function with a defaulted second parameter (`async def load(resource_id, include_archived=False)`) takes the id alone: the second parameter is never handed the session.
- **`sandloom check` reports T009** (dx-module-less-boilerplate). An advanced `sandloom.sdk` import without `# sandloom: advanced <reason>` was a gate of `sandloom test` only; `sandloom check` now lists it with the other rules, on a full run (not with `--only`), and reads the manifest `--rules` names.
- **An agent skill `sandloom-module-rules`: the rules no check enforces, one file per rule** (dx-skills-module-rules). Nine rules (a tenant row reached through a parent, an effect that can run twice, event order and `.v2`, a contract command as a saga step, a capped list `limit`, token revocation on a security change, `on_commit`, the body of a task) each have a file with an Incorrect and a Correct example. The skill is an index that links to the files, and `sandloom new` writes both into each agent's skill folder. In the framework repository `python3 tools/docs/module_rules.py` compiles the index from the files, and a test fails when it is stale. Upgrade: run `uv run sandloom add skills` in an existing app; a file you edited is kept (`--force` replaces it).
- **Two agent skills: `sandloom-cross-module` and `sandloom-background-tasks`** (dx-skills-routers). `sandloom-cross-module` says when to use an event, a consumer, a contract call, a projection or a saga, with the command and recipe of each. `sandloom-background-tasks` covers `sandloom add task`, `@task`, `@periodic`, `at_least_once`, `open_uow` and `unscoped`. `sandloom new` writes both. Upgrade: run `uv run sandloom add skills` in an existing app; a skill you edited is kept (`--force` replaces it).
- **`sandloom test` says when the agent files are older than the package** (dx-skills-sync-checks). It prints one info line, "agent files are from an older sandloom: run `sandloom add skills` (`--force` replaces a file you edited)", when the hashes in `.sandloom/agent-files.json` differ from the installed sandloom's skill and module-author contract templates, or the record lacks a skill the package ships. The agent pointer files (`CLAUDE.md`) are not compared: `add skills` keeps one you wrote, so it could never clear the line. It is no failure and makes no network call; an app without the record gets no line, and a record that does not parse gets one line naming it.
- **The docs checks cover the agent files `sandloom new` ships** (dx-skills-sync-checks). The docs code check (D1-D4) and the stale-symbol lint now also scan `src/sandloom/core/cli/templates/**/*.md`, and the docs code check is a pre-commit hook. Tests check that every recipe, `sandloom` command and error code the skills, the module-author contract and the API cheat-sheet name exists, and that the beginner table in a new app's `AGENTS.md` is exactly the union of the `__beginner__` names.
- **`saga_status(saga, id, with_row=loader)` returns `(handle, row)`** (dx-sp-s1-view-status). It reads the saga instance first and awaits the loader after it in the same unit, so a status route no longer orders the two reads by hand: a saga transition commits the row and the status together, and the row read second is at least as new as the status read first. `handle` is `None` for a saga that never started. It is correct only when the row lives in the saga's database and a local step writes it; the docstring says so, as the call cannot check a loader. The loader must also read the row fresh (a `select`, or `get` with `populate_existing=True`): a row the request's session already holds comes back from its identity map. `with_row` takes the loader (`lambda: Rows.get_or_404(id)`), and a coroutine passed in its place is a `TypeError` that names the fix. Without `with_row` the call and its result are unchanged. The academy example's status route uses it.
- **A contract stub carries one `TypedDict` per command** (dx-sp-s3-typed-args). `sandloom generate` writes it after the `ContractRef` declaration: the command's parameters without the idempotency key, a parameter with a default as `NotRequired[...]`, named from the contract version and the method (`PaymentsChargesV1ChargeArgs` for `charge` of `payments.charges.v1`). A saga `args` / `compensate_args` function annotated with it makes mypy refuse a wrong key, a missing required key, a value of the wrong type and the idempotency key itself, where the startup check was the first to see them. Two commands whose names map to one class name, or a command whose class name is another name of the stub, get no class: the stub keeps a one-line comment in its place, `sandloom generate` prints a warning naming the pair and the fix (a new major), and the rest of the stub is generated, so a published contract is never blocked. The academy example's saga annotates its args functions with them. Runtime is unchanged: the startup check and the key injection stay.
- **`sandloom graph --runtime-risks` and a Coupling tab show synchronous contract coupling** (graph-sync-risks-view). `graph [MODULE] --runtime-risks` appends a table to the text map: each module, the modules it requires a contract from (`(optional)` marked), its depth (the longest chain of contract hops it can start; `cycle` for a module in a contract cycle, `N + cycle` when at least one branch reaches one; with a focus, over the selected neighbourhood only) and its fan-in, riskiest first, then the longest chain and the most depended-on modules. The numbers are the `data.sync_coupling` section `graph --format json` already carried: an upper bound from declared requires, not measured calls. The flag is text only; with JSON, Mermaid or HTML, or with `impact`, `diff`, `sequence` or `state`, it is a usage error (exit 2). The HTML viewer (`sandloom explore`, experimental) gets a Coupling tab with the same rows, and a module's inspector shows its depth, fan-in and longest chain. `docs/ai/architecture-graph.md` explains how to read the table and which chains to replace with an event or a projection. Without the flag, the text output is unchanged.
- **`sandloom check` rules `yield-inside-unscoped` and `engine-in-module`** (tenant-guard-read-paths). `SANDLOOM-C036` keeps the tenant bypass inside its `with` block and `SANDLOOM-C037` keeps a business module on the framework's engine, whose cursor carries write admission and the tenant check. Upgrade: read inside the `with unscoped():` block and yield after it, write `unscoped()` only as a `with` item, and take the database from the module's session, which a driver built from `INFRA`.
- **`tenant_upsert(Model, rows, update=[...])` upserts a tenant model's rows for the bound tenant** (tenant-upsert-helper).
  `conflict_insert` on a `TenantScoped` model is refused outside `unscoped()`, because the cursor guard cannot tell a harmless `ON CONFLICT` from one that rewrites another tenant's row. `sandloom.sdk.data.tenant_upsert` is the way in.
  It takes rows of plain Python values and the names of the columns to refresh, fills `tenant_id` from the bound tenant, conflicts on a unique key that includes the tenant column, and writes `SET column = excluded.column WHERE tenant_id = <bound>` itself.
  A row of another tenant is never the conflicting row, so it is never updated. Every other key and every foreign key acts as on a plain insert: a primary key or another unique key that another tenant holds is the database's integrity error, which shows that the key exists, and a foreign key locks the row it references, which may be another tenant's. Use keys that are not reused across tenants and composite foreign keys `(tenant_id, parent_id)`.
  A SQL expression as a value, a row that names the tenant column, a model in an inheritance hierarchy, a model whose tenant column is not named `tenant_id` in the database, a model without a unique key that includes the tenant column, a model with a column that is not exactly `sqlalchemy.Column`, a model with a `<dialect>_on_conflict*` option on a column, a constraint or an index (SQLite's `sqlite_on_conflict*` is the one that exists, and its `REPLACE` deletes the row that holds the key, whichever tenant owns it) and a call whose statement would read a tenant table (a column default, `onupdate` or type `bind_expression` that selects from one) are refused with `SANDLOOM-R018` before anything is sent or flushed. A deferrable unique key is never picked as the conflict key.
  It runs on PostgreSQL and SQLite and refuses a database without `ON CONFLICT`. It returns nothing, and an instance the session already holds keeps its old values until it is refreshed.
  Docs: [Multi-tenancy](https://sandloom.dev/docs/modules/database/multi-tenancy/#insert-or-update-one-tenants-rows), [ADR-0018, decision 6](https://sandloom.dev/docs/adr/0018-tenant-guard-at-the-cursor/).

### Changed

- **`driverkit.shared_endpoints.redis_endpoint` reads the database as redis-py does** (dev-kv-url-row-recheck). A non-empty `?db=N` now wins over the path (the shared-database startup warning followed the path, so a URL with both named the wrong database), the path loses every `/` and its percent-escapes (`/%33` and `/1/5` are databases 3 and 15), and a path that is no number is database 0, as before. `DEFAULT_REDIS_PORT` (6379) is now a public name of the module, which `sandloom-redis` imports instead of declaring its own. The host keeps a trailing dot: `cache.local.` and `cache.local` are two endpoints, since the connection keeps the dot and the resolver may complete the second differently. `sandloom dev up --services external --kv-url` compares the keyed servers the same way (host and port as the stack's parser fills them, the dot kept): another spelling of one server is not checked again, a trailing dot is, and a row pair that holds keys there is replaced or the `up` is refused before the state is saved. No upgrade step.
- **`sandloom add module` and `add event` take `--no-tenant` for an app without tenants** (dogfood-cli-generators). The scaffold stays tenant-scoped by default: a `TenantScoped` table with row-level security, and a `tenant_id` on every event. Nothing is read from the environment, `.env` or `SECRETS_DIR` to decide it, because a gitignored `.env` differs per machine and would scaffold a table without row-level security into an app that is multi-tenant in production. `--no-tenant` is the explicit choice: `add module` writes a plain `Base` table with no `tenant_id`, no row-level security and tests that call `as_user(tenant=False)`, and `add event` adds no `tenant_id` unless you name it with `--field`. The flag exists on `module` and `event` only; `add projection` is unchanged, and a projection row always carries `tenant_id`. `sandloom new` still writes its sample module tenant-scoped. Upgrade: none; an app without tenants passes `--no-tenant`.
- **`sandloom generate` removes the exported schema of an event its module no longer declares** (dogfood-cli-generators). Deleting or renaming an event class left `<shared>/events/<channel>.json` behind for good. `generate` now removes that file with the same mechanism it uses for stale consumer copies and prints `removed <path>`; `generate --check` lists it as stale (an orphan), so `sandloom test` fails until the file is gone. A released event is not an exception: a name that is gone loses its mark and its file. Only a module the process composed can orphan a schema: the files of a module that is not composed (a `SANDLOOM_MODULES` subset, an optional module that did not load, a module deleted whole) stay, and so do all files when you name modules (`sandloom generate <module>`). Only a file named like a channel (`<module>.<name>.vN.json`) can be an orphan: any other JSON kept in `shared/events` is never removed or reported. The removed file never appears in `.sandloom/inspection.json`. Upgrade: none; commit the removal.
- **Every `sandloom add` generator and argument has help text** (dogfood-cli-generators). `sandloom add --help` lists each generator with a summary, and each `--help` names every argument. `--field` is shown as `NAME:TYPE`, lists the accepted types (`str`, `int`, `float`, `bool`, `UUID`, `datetime`, `date`, `Decimal`) and says it repeats. `sandloom new --help` ends with a line for framework contributors that points to the contributing setup page; the `--framework-*` flags stay hidden.
- **The CLI talks plainly** (dx-cli-help-noise). A command that runs once (`migrate`, `add`, `generate`, `test`, `check`, `doctor`, ...) logs warnings and errors only: the `claim authorities` line and the alembic INFO lines are gone, so `migrate new` ends on `Created <file>`. `sandloom -v <command>` (before the command) brings the INFO lines back; a `LOG_LEVEL` set in the environment or in `.env` wins over that default (the CLI writes no `LOG_LEVEL` itself, so `sandloom config dump` still reports yours), and `dev`, `worker` and `beat` keep the configured level. `sandloom migrate upgrade-all`, `upgrade-core`, `upgrade-module` and `ensure-outbox` print their results themselves (one line per database and module, `would ...` and a closing `dry run:` line without `--apply`), so the deploy one-shots keep their output at any log level. `sandloom --help` groups the commands into `start`, `build` and `operate`, and `admin` says what it does (`create`, `invite`, `list`, `export`). `sandloom new --yes` without `--agents` now writes only the shared `.agents/skills` folder and `AGENTS.md` (it used to write a copy for every installed agent and a pointer file per agent); pass `--agents claude` for `CLAUDE.md` and `.claude/skills`. `new --services none` no longer lists `dev up` in "Next steps". The help of `new` and `dev up` says Redis, not "keyed server". The glossary counts 26 beginner names (20 and six test helpers) and lists `admin` among the standard modules. `sandloom explain` texts no longer cite internal specs or a `tests/fixtures/specs` path, and the texts of `SANDLOOM-C031`, `C033` and `B037` lead with the cause and the fix. This changes what a new project gets, so the DX eval is the owner's to rerun. Upgrade: a script that relied on the INFO lines or on `new --yes` writing `CLAUDE.md` passes `-v` or `--agents claude`.
- **Flat `STORAGE_TYPE` / `NOTIFIER_BACKEND` no longer replace the app's driver** (dx-config-no-silent). Both default to unset: an app whose `default_infra` (or `INFRA`) selects `s3` or `smtp` keeps that driver and its options (`bucket`, `host`) instead of coming out as `local` / `log` with the options dropped. With nothing selected the object store is still `local` and the notifier `log`. A flat setting you set explicitly still wins over the composition, and now logs a warning that the composition's choice and its options are dropped; `INFRA` over an explicit flat setting logs that the flat setting is ignored. An empty `STORAGE_TYPE=` / `NOTIFIER_BACKEND=` counts as unset, and the shipped compose files pass `NOTIFIER_BACKEND: ${NOTIFIER_BACKEND:-}` instead of `:-log`, so a deployed stack keeps the composition's driver and options. Upgrade, one direction: if you set `STORAGE_TYPE=local` or `NOTIFIER_BACKEND=log` only to get the default, delete the line (in a compose file change `:-log` to `:-`). Upgrade, the other direction: an app whose `default_infra` names `s3` or `smtp` and whose dev setup set neither variable ran on `local` / `log` until now; dev now picks up `s3` / `smtp` (boot fails without credentials, or real mail goes through the composition's SMTP host). To keep `local` / `log` in dev, set `STORAGE_TYPE=local` / `NOTIFIER_BACKEND=log` there (it warns that the composition's choice is replaced) or move the selection into a per-environment `INFRA`.
- **A misspelled framework setting warns in dev and test** (dx-config-no-silent). `TENANCY_MOD=single` was ignored without a word outside production, which refuses it. Every environment now logs `Unknown framework setting TENANCY_MOD is ignored; did you mean TENANCY_MODE?`, and `sandloom doctor` and `sandloom config dump` list it.
- **The configuration reference is sorted** (dx-config-no-silent). `docs/reference/configuration.md` files every setting under a section (the ~100 settings under "Other" are placed), writes enum types as their values, drops a migration tier that does not exist, and lists `WORKER_CONCURRENCY` and `SANDLOOM_WORKER_TASKQUEUE`.
- **The first-access-token page opens with the one-command path** (dx-dev-token). Right after "Create the application": `sandloom dev token --tenant <uuid>` and a `curl`, with no registration and no organization. The real flow follows: register, verify with the link `sandloom dev run` prints (`NOTIFIER_LOG_LINKS=true`, already in the generated `.env` of an app with identity), sign in, refresh. The Mailpit container and the hand-edited `INFRA` notification JSON are gone from the page. The page also says that a `--no-batteries` app has no module that vouches for roles or tenants, and that a tenant-scoped route there needs `TENANCY_MODE=single` and `SINGLE_TENANT_ID` in `.env` (and answers `403 tenant_not_authorized` for an `X-Tenant-Id` in multi mode). The README quickstart links the page. No upgrade step.
- **A token marked `dev_mint` is refused outside `dev` and `test`** (dx-dev-token). Only `sandloom dev token` mints one; the verification cache is now keyed on `ENVIRONMENT` as well. A token without the marker verifies as before.
- **The periodic-task recipe and scaffold teach `at_least_once`** (dx-eval-t6-t8). The `periodic-task` recipe and the `sandloom add task --periodic` docstring no longer say a periodic run repeats by default: a task is acknowledged when it starts (at most once), so a worker that dies mid-run loses that slot. Work that must not be lost takes `@periodic(..., at_least_once=True)` with the taskqueue feature `redelivery` declared next to `periodic` (SANDLOOM-C033). The recipe's purge opts in and shows the declaration; `docs/modules/background/tasks.md` says the same. The `periodic()` docstring (and so `docs/reference/sdk/tasks.md`) and the taskqueue port comment say the same two separate facts: a slot goes out twice only when the lease store is down or in the repeated daylight-saving hour, and can be lost (keep the body idempotent, the next run catches up); a dead worker loses the run unless the task is `at_least_once`. The scaffold still writes no `at_least_once`.
- **DX eval check `t6_team_overview` accepts a live billing read** (dx-eval-t6-t8). The billing side of the overview may be a projection over `billing.subscription` events or a live read of `billing.entitlements.v1` at request time, as the `projection-from-platform-events` recipe teaches (the subscription events carry no version). The `tenancy.member` requirement stays.
- The DX eval's tier metrics (`benchmarks/dx/tiermetrics.py`) no longer count a tier 2 name (`__after_first__`) as a tier miss in the file of a module's own directory that the tier names for it (`sagas.py`, `projections.py`, `tasks.py`). The file rule lives in one function, `api10_rules.tier2_names_here`, which SANDLOOM-T009 and the metric both call. `dx-wave1-2026-11-24` is recomputed: its mean tier misses fall from 3.5 to 2.6. Of the 9 fewer misses over 10 runs, 6 are tier 2 names now counted in their own file; 3 are names that PR #364 added to tier 1 (`authz.Account`, `data.UpdatedAt`).
- **The example apps teach the current path** (dx-examples-current-path). helpdesk, projecthub, academy and linkly write through `db()` instead of an injected session, helpdesk gates its routes with `OrgRole` and `Ticket` is `TenantScoped` (migration `0005_tickets`: `organization_id` becomes `tenant_id`; the RLS policy is created only where INFRA declares `tenant_rls`, which helpdesk's does not), helpdesk's hand-added `idempotency_guard` is replaced by the derived guard with `replay_safe(reason=...)` (a keyed retry still replays the ticket body), academy's `enroll` keeps its explicit durable guard (no key refused, a retry replays the stored `EnrollmentAccepted`), and projecthub reads projects through the typed `ProjectState` DTO of `projects.read.v2` (`projects.read.v1` stays, unchanged). Helpdesk's ticket response field `organization_id` is now `tenant_id`, and a malformed organization id in a ticket URL answers 400 (the `OrgRole` gate) instead of 422. `tests/architecture/test_example_stale_markers.py` fails on a "lands with H1" / "until db()" marker or a `get_core().get_service(...)` call in an example.
- **The pytest plugin never reads the developer's `.env`** (dx-fresh-app-tests). A test run is composed of the shell, `.env.test`, `.env.test.local` and `SANDLOOM_TEST_*`, in that precedence (one table in `docs/modules/testing.md`, "What a test run reads"). Before, a key only your dev `.env` set (`TENANCY_MODE=single`, a storage path, a composition root) reached the tests and changed their result. `sandloom migrate`, the authoring commands and the non-pytest steps of `sandloom test` still read `.env`: they run your app. Upgrade: a test that relied on a dev `.env` value puts it in `.env.test`, which `sandloom new` already writes.
- **The `SANDLOOM-R014` line tells you what to start after `dev up --services external`** (dx-fresh-app-tests). It said "Start the dev services: uv run sandloom dev up" even where `dev up` starts nothing. It now adds "with --services external it starts nothing: start <the backend at host:port> yourself". A backend named by URL in a harness message gives its host and port, never a credential.
- **`sandloom migrate new` refuses when the models match the chain** (dx-migrate-scaffold). It wrote an empty revision with a random hash. It now stops with "no changes detected" and writes no file; `migrate revision --autogenerate` refuses the same way. `migrate revision` without `--autogenerate` still writes an empty revision, for a data migration.
- **Revisions are numbered in chain order** (dx-migrate-scaffold). `migrate new`, `migrate revision` and `add projection` write `0002_<module>` in `0002_<module>_<message>.py` after the baseline `0001_<module>`, in place of a random hash. A chain of hash ids is counted by its files; `--rev-id` still sets the id. Existing revisions keep their ids. Two branches that each add the next revision of one chain both write `0002_<module>`, which Alembic cannot merge, so `sandloom migrate` (every command) and the migration step of `sandloom test` now refuse a chain in which two files declare one revision id, and name the file to renumber (`renumber 0002_<module>_<message>.py to 0003_<module>`: rename the file, set its `revision` and `down_revision`).
- **A generated baseline enables row-level security in one call** (dx-migrate-scaffold). `enable_tenant_rls(op, "<table>", if_configured=True)` and `disable_tenant_rls(..., if_configured=True)` replace the three-line `if op.get_context().config.attributes.get("sandloom_tenant_rls", False)` guard, which `migrate new` and `add projection` also wrote. A call with `if_configured=True` acts only where the migration runner knows the database enforces tenant isolation (the `tenant_rls` option of its `INFRA` instance). Without the argument both functions behave as before. On a migration context that has no Alembic config (a bare `MigrationContext.configure`) the call with `if_configured=True` raises instead of doing nothing, since it cannot tell whether row security is on; the three-line guard it replaces raised there too. A revision you already have keeps working.
- **`sandloom add module` writes no `settings.py`** (dx-migrate-scaffold). Most modules need none, and the list route takes a default `limit` of 20. `--settings` writes it with `<MODULE>_DEFAULT_PAGE_SIZE`, as before. Upgrade: a module you generated keeps its `settings.py`.
- **`models/__init__.py` of a generated module imports nothing** (dx-migrate-scaffold). The migration runner imports every submodule of the module's `models` package, as `define_module` does (skipping a `tests` or `migrations` package below it), so a model file you add needs no import line. A model outside the package is still not seen.
- **`sandloom add consumer` writes `name=` and a test** (dx-migrate-scaffold). The handler is `@on(Event, name="<function>")`, so renaming the function keeps the consumer group. The test delivers the event twice with `deliver(..., times=2)` and asserts the consumer is registered; add an assertion on your effect. A rename of `name=` is a new group that replays the stream (`docs/modules/between/events.md`, "Do not rename a consumer").
- **A model gets its server defaults and its id without a flush** (dx-module-less-boilerplate). `Base` sets `eager_defaults=True`, so `created_at`, `updated_at` and `version` are readable after `flush()` without a refresh round trip, and a primary key declared with `default=new_id` is assigned at construction (`Ticket(...).id` is set before the row is added). An explicit `id=` still wins. A model that declares its own `__mapper_args__` (polymorphic inheritance) keeps `eager_defaults`: a listener on `Base` turns SQLAlchemy's unset value into `True`, and a model that names `eager_defaults=False` keeps its choice. Constructing a model configures only the mappers of its own registry.
- **The beginner tier is 29 names, with a second tier of 12** (dx-module-less-boilerplate). Tier 1 is the 24 names of `sandloom.sdk` (the earlier 20 less `Owner` and `authorize_resource`, plus `Account`, `NotFound`, `Conflict`, `Refused`, `UpdatedAt` and `bind_tenant`) and five test helpers (`client`, `as_user`, `published`, `deliver`, `fake_contract`): free in any file. Tier 2 is `Saga`, `SagaContext`, `step`, `local_step`, `start_saga` (`sandloom.sdk.sagas`), `Projection`, `SourceGroup`, `full_state`, `tombstone` (`sandloom.sdk.projections`), `task`, `periodic` (`sandloom.sdk.tasks`) and `open_uow` (`sandloom.sdk.data`): free in the module file `sandloom add` writes them into (`sagas.py`, `projections.py`, `tasks.py`), and a `# sandloom: advanced <reason>` comment in any other file. `View`, `ProjectionView` and `unscoped` stay advanced. A name's place follows a measured criterion, recorded in ADR-0010 (the second amendment). `sandloom check` and `sandloom test` agree on the list.
- **`SANDLOOM-C009`, `SANDLOOM-C010` and `SANDLOOM-T009` say what to do** (dx-module-less-boilerplate). `sandloom explain` names the fix of each in the current form (`db()`, `Versioned`, the two tiers).
- **The examples and the module guide teach the short form** (dx-module-less-boilerplate). The five examples use `NotFound` / `Conflict` / `Refused`, `db()` in a loader, a saga step and a projection handler, and `Versioned`; the module contract (`module-AGENTS.md`), the API cheat sheet and the docs pages say the same.
- **A `sandloom new --no-batteries` app starts in single-tenant mode** (dx-nobatteries-single-tenant). The generated `.env` writes `TENANCY_MODE=single` and a `SINGLE_TENANT_ID` generated for the app, so `sandloom dev token` with no flag reaches the generated module's route (`200`). In the default `TENANCY_MODE=multi` no token can bind a tenant in an app without the tenancy battery, and that route answered `400 tenant_required` (`403 tenant_not_authorized` with an `X-Tenant-Id`). `.env.example` carries the two lines commented out, and the generated README says so.
  Upgrade: an app made earlier adds the two lines to its `.env` by hand, with any UUID ([first access token](https://sandloom.dev/docs/modules/batteries/first-access-token/#an-application-without-batteries)). Apps made with `--with` are unchanged.
  Docs: `sandloom dev token` joins the `sandloom dev` row of [the CLI reference](https://sandloom.dev/docs/reference/cli/).
- **`sandloom new` stops writing the flat defaults** (dx-scaffold-flat-defaults). The generated `.env` and `.env.test` no longer carry `STORAGE_TYPE=local` (`STORAGE_PATH` stays), and the generated compose file passes `NOTIFIER_BACKEND: ${NOTIFIER_BACKEND:-}` instead of `:-log`, as the microservices compose template already did. A flat setting replaces the composition's driver and warns, so a fresh app keeps the driver its `default_infra` or `INFRA` selects; with nothing selected the object store is still local files and the notifier `log`. The helpdesk example's compose file changes the same way. Existing apps are not touched: delete the two lines yourself if you only set them to get the default.
- **The module-author contract lists the rules no check enforces by name and points at the skill** (dx-skills-module-rules). The section keeps its title; each rule is one line with the name of its file. The line on tasks says plainly that a task can run more than once for one enqueue, so a repeated run must do no harm. Upgrade: `uv run sandloom add skills`.
- **The agent skills of a new app are short routers** (dx-skills-routers). Each description starts with "Use when ...", so an agent loads the skill by its task. `sandloom-new-module` opens with a table from a task to its command, recipe or skill, and names the 29 names of tier 1 and the 12 of tier 2. `sandloom-module-context` is rewritten in plain words. A test checks that every recipe, `sandloom` command, error code and sibling skill a skill names exists. Upgrade: `uv run sandloom add skills`.
- **A lambda is allowed as saga `args`, with a rule** (dx-sp-s1-view-status). The guide called a lambda an anti-pattern and ADR-0008 recommended against it. A lambda now suits a one-expression mapping of `c.input`. A mapping that reads `c.result(...)` or `c.key(...)` is a named function, for two reasons: that is where impurity on a retry creeps in (arguments are recomputed on every attempt, and a drift parks the saga), and the startup check names a function by `fn.__name__` in its errors, which a lambda reports as `<lambda>()`. The docstring of `step`, the saga guide and ADR-0008 say the same; the runtime and the startup check are unchanged.
- **`define_module` registers the planner reads a module declares** (dx-sp-s2-read-ops). Discovery finds every `ReadOperation` (`ListOperation`, `JoinRead`) held in a module variable of the package, directly or one level inside a tuple, list or dict (`OPERATIONS = (a, b)`, a dict a factory filled). An operation counts when its entity belongs to the package: an operation another module defines and this one imports is not registered twice. They register in name order, in one `register_operations` call, before `setup` runs. No new public name: `ReadOperation` was already in `sandloom.sdk.data`.
- **`ModuleAPI.register_operations` is idempotent per operation** (dx-sp-s2-read-ops). A second call with an operation already registered through the same `ModuleAPI` adds neither a second startup task nor a second registry entry; a call that mixes known and new operations registers the new ones.
- **The declared operations are recorded when a module registers, not when its startup task runs** (dx-sp-s2-read-ops). The registry behind `/diagnostics/core` (`planner.operations`) is filled by the module's registration commit (rolled back with it if the commit fails) and keyed by operation, not by name: two modules may name operations alike, and both are planned and listed (the later used to replace the earlier). A test app that never runs its startup tasks, as the harness does, now knows its modules' operations, and `/diagnostics/core` lists them before startup; the plans themselves are still built at startup.
- **The seven modules that registered their operations by hand drop the boilerplate** (dx-sp-s2-read-ops). `sandloom_billing`, `sandloom_identity` and `sandloom_tenancy` and the examples' taskboard, notifications, links and tickets modules no longer import `OPERATIONS` into `__init__.py` or call `register_operations`; notifications, links and tickets are a plain `register = define_module(...)`. The `prepare_declared_operations` startup task of `sandloom_identity` now runs before its `warm_dummy_password_hash` task (discovery registers before `setup`).
- **A when-to-use table of the five read paths** (dx-sp-s2-read-ops): `docs/modules/database/units.md` ("Which read path") and `docs/advanced/execution-planner.md` say operations are discovered, an undeclared one is refused, and `register_operations` is idempotent. `docs/operate/upgrade-1.0.md` has the row and the "Planner reads are discovered" section, and the `define_module` docstring no longer lists planner operations under `setup`.
- **The generator format is 3, and the L1 `ArgsFn` is `Callable[[SagaContext[Any]], Mapping[str, Any]]`** (dx-sp-s3-typed-args). Every committed stub, DTO copy and describe file is rewritten by `sandloom generate` (`--check` reports each as a generator change, the fingerprint being unchanged). `ArgsFn` was `Callable[[Any], dict[str, Any]]`: a function whose parameter is not a `SagaContext` is now a type error, and any `Mapping` (not only a `dict`) is accepted as its result. Upgrade: run `uv run sandloom generate` and commit the result; optionally annotate each args function with the `...Args` class of its command ([upgrade note](https://sandloom.dev/docs/operate/upgrade/)).
- **A saga step costs about half the instructions, a token refresh 2 to 3 % less** (infra-perf-followups). The saga store built its `lock`, `update`, `upsert` and `insert` statements per call (one bind per column, then the cache key over all of them); they are now built once and bound per call, so a local step runs 4.6 M instead of 10.9 M instructions on PostgreSQL (`XSgL`), a start 3.7 M instead of 6.6 M, a command step 7.5 M instead of 14.9 M. The SQL sent is unchanged. A refresh reads the token's columns and the user's `is_active` instead of building a `RefreshToken` and a `User` object; it refuses a revoked, rotated, expired or inactive-user token exactly as before. No upgrade steps.
- **Migrations run with a PostgreSQL `lock_timeout`** (migrations-lock-timeout). The connection of each migration chain now sets `lock_timeout` (`MIGRATION_DDL_LOCK_TIMEOUT_MS`, default 5000) and `statement_timeout` (`MIGRATION_STATEMENT_TIMEOUT_MS`, default 0, none) right after the runner takes its advisory lock. An `ALTER TABLE` queued behind a long transaction used to hold its lock request and block every query on the table for as long as it waited; it now fails after the timeout, and the error names the setting to raise. `MIGRATION_LOCK_TIMEOUT_SECONDS` is unchanged: it still bounds the wait for another migrator's advisory lock. **Upgrade:** a revision whose DDL waited more than 5 seconds for a table lock now fails and rolls back; retry it when the long transaction has ended. To keep the old behaviour for a run set `MIGRATION_DDL_LOCK_TIMEOUT_MS=0`, or for one revision write `op.execute("SET LOCAL lock_timeout = 0")` at its start (it lasts to the end of the run's transaction; inside `autocommit_block()` there is no transaction and `SET LOCAL` does nothing, so write `SET lock_timeout = 0` and put the old value back afterwards). A `CREATE INDEX CONCURRENTLY` waits for every older snapshot of the database and the timeout would cut that wait, leaving an `INVALID` index that `IF NOT EXISTS` then skips: a revision that builds one concurrently lifts the timeout for the build and drops an invalid index of that name first, as `sandloom_identity` revisions `0006` (`ix_users_search_trgm`) and `0007` now do (a database that already ran them is unaffected). The error is raised only when the setting is above 0 and PostgreSQL's message is a lock or statement timeout, so a failed `NOWAIT` or a `pg_cancel_backend` reaches you unchanged; it works on `postgresql+psycopg://` too. A `0` value overrides a `lock_timeout` set on the server, database or role. SQLite runs no chain and is unaffected. New page: [Zero-downtime migrations](https://sandloom.dev/docs/modules/database/zero-downtime-migrations/) (expand and contract, concurrent indexes, batched backfills, `NOT VALID` constraints, downgrade policy).
- **Planner refusals print an error code** (planner-errors-codes). Every `PlanningError` the kernel raises is now a subclass with its own catalogue entry, so `sandloom explain` has a why and a fix for it: `InvalidOperation` (SANDLOOM-R023), `OperationSchemaMismatch` (SANDLOOM-R024, also the code of a bare `PlanningError`), `NoExecutionAdapter` (SANDLOOM-R025), `InvalidReadScope` (SANDLOOM-R026) and `UnencodableCursorValue` (SANDLOOM-R027). Each subclasses `PlanningError`, so `except PlanningError` and `pytest.raises(PlanningError)` keep working; only code that compares `type(exc).__name__` to `"PlanningError"` sees the new class name. Messages are unchanged.
- **`sandloom check` rules `yield-inside-unscoped` and `engine-in-module` are stricter** (tenant-guard-read-paths). `SANDLOOM-C036` accepts `unscoped` in a module only as the direct item of a `with` (`unscoped()` is synchronous: no `async with`) and reports a `yield` inside it, in the `as` target of its item or in a later item of the same `with`, with no decorator exemption. `SANDLOOM-C037` follows a name bound to a constant `importlib.import_module("sqlalchemy")` / `__import__("sqlalchemy")`, and a name assigned from such a name. `SANDLOOM-C015` (`unsafe-tenant-sql`) also reports `literal_column(...)` outside `unscoped()`; the portability marker `# sandloom: raw-sql` does not lift it, and `tc.unscoped()` lifts it only when `tc` is a name the file binds by an import of a `sandloom` module. **Behaviour change:** a `@contextmanager` / `@asynccontextmanager` wrapper around `unscoped()` is now reported, as is every alias, variable, argument, decorator, `ExitStack.enter_context`, `functools.partial` and `getattr` use. `SANDLOOM-C037` now lists capabilities, not constructor spellings: an engine or pool factory or class, a star import from `sqlalchemy`, `sqlalchemy.pool`, `sqlalchemy.engine` beyond `CursorResult`, `Result`, `Row`, `RowMapping`, `Connection`, `URL` and `make_url`, a DBAPI driver import (`sqlite3`, `psycopg`, `asyncpg`, `aiosqlite` and kin), `raw_connection()` and an engine's `.pool`. Both rules resolve a name by scope: a `match` capture shadows an import, a comprehension target stays inside the comprehension, a `global` declaration reads the module's binding, and `*args` / `**kwargs` annotations are scanned.
- **`tenant_upsert` reads the options a model declares and says so** (tenant-orm-insert-gaps).
  The helper refuses a model that declares a `<dialect>_on_conflict*` option of any value on a column, a constraint or an index (`SANDLOOM-R018`), as before. The declared options are read, never the live database schema, so a table built by hand or by a migration with a clause the model leaves out is not read; R018, G-TENANT-27 and the docs now say so. The docstring also states that a driver that batches the parameter sets into one statement (psycopg2) hands PostgreSQL a repeated key twice in one `ON CONFLICT DO UPDATE`, which it refuses, and that PostgreSQL runs a uniqueness check outside row-level security, so a policy does not hide it.

### Fixed

- **The `database` atomic_store driver on SQLite no longer times out a healthy write that queued behind other writers** (atomic-store-sqlite-flake). The statement deadline (`statement_timeout_seconds`, 5 s) started before a write had SQLite's single write lock, and the waiting writers of a burst polled that lock through the busy handler in no order, so on a loaded host an unlucky one spent the whole deadline waiting and raised `Timeout` (`set_subject_state` in a burst of 54 writers failed in 249 of 600 rounds under load). The writes of one store instance now take turns on a FIFO `asyncio.Lock` (the running event loop's, dropped in a forked child; a waiter keeps one pending acquire, so the queue stays in arrival order) before the deadline starts, so each write gets its whole deadline. A queue that stands still behind a lock the instance does not hold (an external transaction) fails with `Timeout` near the deadline, not one deadline per writer, and the SQLite busy handler now gives up at `statement_timeout_seconds` (`connect_args` `timeout`; it was a fixed 5 s) and maps to `Timeout`, as it was `Unavailable` before. A second store instance on the same file, the module's own engine and another process still contend through that busy handler. Reads and PostgreSQL take no turn. No setting changes.
- **`open_uow()` without a name opens the calling module's primary database** (open-uow-module-db). It always opened `default`, while `units.md` promised the module's primary database, so a task or service of a module whose migration chain lives on another database wrote to `default`. The module is the one whose package holds the calling code (`ModuleDescriptor.database_instances()`, the resolution a contract's unit uses); code that no loaded module holds, such as a script, still gets `default`, and so does a module whose `define_module(name=)` differs from its package. A module with several required databases, `default` not among them and no `migrations_database`, has no primary one: `open_uow()` now raises `MigrationTargetError` there, on entering the block (as its contracts already do), so it declares `migrations_database` or passes the name; a module that requires `default` and another database gets `default`. The database is resolved when the block is entered, against the core active then, not when `open_uow()` is called. Upgrade: a module on a non-default database that called `open_uow()` and relied on `default` passes `open_uow("default")`; a module on `default`, the standard modules included, is unchanged.
- **A projection rebuild opens its units on the projection owner's database.** `rebuild()` and the tenant listing of a rebuild opened `open_uow()` from the SDK's own module, so they wrote to `default` even when the projection's table lives on the owner's database. They now open the owner module's primary database, whichever module calls the rebuild.
- **`sandloom dev up` on your own servers saves a new checkout's row before it writes the checkout's files** (dev-new-row-before-files). The row, with its keyed-server indexes, was saved only at the end of `up`: one that stopped after the `.env` write left a `.env` naming indexes no state reserved, and a retry from another checkout could hand the same pair out again or drop the rewrite marker without writing the new checkout. The state is now saved after the database ownership check and before the files are written. Nothing to change: run `dev up` again in a checkout whose `up` stopped.
- **The test `sandloom add consumer` writes passes right after `sandloom add event`, in either order** (dx-dog-consumer-tenant). `add event contacts ContactCreated --field name:str` gives the event `tenant_id: UUID`, but `add consumer deals contacts.contact.created.v1 --field name:str` wrote a view of `name` alone. Its generated test built `ContactCreated(name="sample")`, and `deliver` refused it with SANDLOOM-R004, `"tenant_id" is a required property`. With the producer found (its class in the tree, or its exported schema), the view now keeps every required field of the producer, (the schema of a producer class requires all its fields, defaulted ones included). A defaulted field is written with the producer's default, because a view field without one is SANDLOOM-C025; a computed default (a call, a factory) cannot be copied, so the generator refuses and you write the view by hand. A `--field` the producer does not send is refused with the producer's fields named, since it would be required in the view and fail every payload of the channel. Without `--field` the view still takes all the producer's fields. With no producer yet, the view is the `--field`s plus `tenant_id: UUID`, the field `add event` writes by default, so a consumer added before its event passes once the event exists. A `tenant_id` you name yourself is not added twice.
  Upgrade: nothing to change in a consumer already written. Re-running `add consumer` appends a second view, so edit an existing view by hand: add the producer's required fields and give the test event a value for each.
- **A fresh app with billing answered `/health` 503 under `sandloom dev run`** (dx-dog-health-reconciler-dev):
  `sandloom dev run` starts no worker and no beat, so the `billing_reconciler`
  check read `never_ran` and failed. In `ENVIRONMENT=dev` only, a reconciler
  that never ran now reports `ok` with `state: never_ran` and a note naming
  `uv run sandloom worker` and `uv run sandloom beat`. A run that went silent
  and open compensation still fail in every environment; `test` and `prod`
  behave as before. `sandloom dev run` prints one line naming the two
  commands when a composed module requires periodic jobs (read from
  `.sandloom/inspection.json`), and the generated README's quick start says the
  same for an app with billing. Checkout and portal still answer 503 until a
  reconciler run completes, in development too.
- **`sandloom new --yes --setup --admin-email` prints the administrator's set-password link** (dx-dog-setup-invite-link). Without a terminal the setup runs `admin create --invite` as a captured step, and its output went only to `.sandloom/run/new-setup.log`: the terminal showed a tick and "Next steps" and nothing said how to sign in. The step's output (the single-use link, valid 15 minutes, and the `uv run sandloom admin invite --email ...` command for a new one) is now written before "Next steps". The "Next steps" block itself is unchanged.
- **`sandloom test` and `sandloom migrate drift` no longer print three Alembic `UserWarning`s for identity's user-search index** (dx-dog-trgm-warnings). The `ix_users_search_trgm` index is a portable `search_index`, whose operand carries the `gin_trgm_ops` operator class; Alembic cannot compare such an expression and warned once per column, advising `postgresql_ops`, which a module must not use (no dialect keyword in a model). The migration runner now ignores exactly that warning for every chain command (`upgrade`, `check`, autogenerate), as the migrations-match-models test helper already did; the index is still compared by its reflected definition. No schema change, no new revision, nothing to do on upgrade.
- **A plain `uv run pytest` right after `sandloom migrate new` runs instead of refusing the app's own test database** (dx-fresh-app-tests). `migrate new` creates the test database before any run holds a slot and stamps it with the checkout alone (`<machine>:<checkout>`); the first pytest is slot 1 of that checkout (`…#1`) and was refused as another run. A slot run now owns its own checkout's slot-less database, as long as no run has used it yet (`migrate new` stamps it without the `sandloom_test.last_used` setting that every claim writes). A slot-less database a run already claimed, which may be a live run that got no slot, is refused to a slot run; `SANDLOOM_TEST_TAKE_OWNERSHIP=1` takes it once it is gone. A database of another checkout, machine or slot is still refused, and an owner id you set yourself (`ci:shard#2`) is never cut.
- **The false `UserWarning` "settings imported before .env.test was loaded" is gone** (dx-fresh-app-tests). Importing the settings reads nothing since they became lazy, but the warning fired on the module being imported, which the plugin's own imports cause. It fires only when the settings were actually loaded earlier, and names one fix: list `-p sandloom.sdk.testing.plugin` first in `addopts`.
- **`as_user` (and `make_user_headers`) mints into `SINGLE_TENANT_ID` under `TENANCY_MODE=single`** (dx-fresh-app-tests). It picked a random tenant, so every request of a fresh single-tenant app answered `403 tenant_mismatch`. A `tenant_id` the test names is kept, so a test can still assert the refusal. Multi-tenant apps are unchanged.
- **A test run with no Redis exits with one `SANDLOOM-R014` line instead of an INTERNALERROR traceback** (dx-fresh-app-tests). The controller's allocation of the workers' Redis indexes now maps a Redis that does not answer (a refused connection, a timeout, a socket error) onto `Unavailable`, and the session ends with the usual usage-error exit naming the server. A server that answered with an error is not an outage and keeps its traceback.
- **The inspection index names the author's function of a saga step** (dx-module-less-boilerplate). `.sandloom/inspection.json` (written by `sandloom generate`) followed the framework's adapter and recorded no source for a `local_step`; it unwraps to the function the author wrote.
- **The events page matches the code** (events-claims). The production default bus must be durable, and the accepted risk `volatile_event_bus` does not lift that: it admits a volatile driver on a non-default `eventbus` instance only. The startup error says so. The page said the risk admitted it. A payload that fails validation fails before an `@on` handler runs and is retried, never dead-lettered at once; with `dead_letter=False` it retries forever. Only code in the handler raises `PoisonEventError`. Renaming a consumer starts a new, empty group that re-applies the retained stream. The outbox row exists iff the change commits, and the relay then sends it at least once (a row dead-lettered after `OUTBOX_RELAY_MAX_ATTEMPTS` waits for `sandloom outbox requeue`). No behaviour changed except the wording of that startup error.
- **A model refused when it is declared no longer fails the loading of every module that follows** (fix-main-sp-s2-ci). A class whose declaration failed (a `Versioned` model whose own `__mapper_args__` dropped the stale-write check, a table without a primary key) stays registered in `Base.registry`, half built, until the garbage collector frees it, and `Base.registry.mappers` raises `UnmappedClassError` for as long as it does. The manifest, the database-feature preflight, `sandloom migrate new`, `sandloom extract`, the migration chain checks and the tenant key check all read that collection, so a module loaded after the refusal failed with `Class '...' is not mapped`. They read the models through `sandloom.core.sql_alchemy.base.base_mappers()` now, which leaves a class that never got a mapper out. No setting or API of `sandloom.sdk` changes.
- **Branches that each add a module no longer conflict in `.sandloom/inspection.json`** (inspection-merge-conflict). `sandloom generate` wrote the tracked index as one line of JSON, so any two branches that regenerated it conflicted by construction. It is now one record per line, in one order, and the file reads the same in any line order. `sandloom new` writes a `.gitattributes` with `.sandloom/inspection.json merge=union text eol=lf`, which keeps both sides where two branches add a record in the same place and the lines LF in a Windows checkout. A CRLF copy of the file still reads. `sandloom generate --check` passes on a merged file.
  Upgrade: run `sandloom generate` once (the first rewrite is a large diff; an index in the old one-line form is also read as a `graph diff` baseline) and add `.sandloom/inspection.json merge=union text eol=lf` to your `.gitattributes`. Git applies it on a local merge; GitHub's merge button ignores merge drivers, so merge the base branch locally into a pull request that GitHub reports as conflicting. A branch still on the old one-line file and a branch on the new format conflict in this file once: merge, then run `sandloom generate`.
- **The tests of the sample module `sandloom new` writes, and of every `sandloom add module`, pass in an app run with `TENANCY_MODE=single`** (scaffold-example-single-tenancy). Two of them failed with `403 tenant_mismatch`, because they minted a token for a random tenant and `single` binds `SINGLE_TENANT_ID` only. The scaffold still reads no setting: the written tests ask the app's own settings (`sandloom_core.settings`) at run time which tenant to bind, a fresh one under `multi`, `SINGLE_TENANT_ID` under `single`. In `single` the isolation test asserts the `403` `tenant_mismatch` of a token naming another tenant, where `multi` asserts an empty list. A module added with `--no-tenant` is unchanged. Apps made before this fix: copy the new scaffold's `_app_tenant(core)` helper and isolation check into each module's tests (run `sandloom add module <scratch>` and take them from there). By hand: add the `sandloom_core` fixture to both tenant tests, bind the two `headers` tokens to `_app_tenant(sandloom_core)`, keep the foreign token (`other`) on `uuid4()`, and branch the foreign check on `sandloom_core.settings.tenancy_mode`: under `single` assert `403` with code `tenant_mismatch`, under `multi` an empty list. Replacing all three `uuid4()` calls is not enough: the isolation test still fails under `single`.

## [0.7.0a16] — 2026-11-18

### Added

- **`sandloom generate --new-major <name>`** (contract-release-marks). Copies a released contract or event to the next major (`.v1` to `.v2`) beside the old one, renaming the name and the class, then generates. Restore the released declaration first, then run it, then edit the copy; a contract copy reuses the old major's DTO classes. It refuses a draft, an unknown name, a name whose next major exists, and a `--check` run, and finds the module of a tree of top-level packages (`src/sandloom_<name>`).
- **`sandloom generate --draft <name>`** (contract-release-marks). Writes the named contract, event, or all of a module's entries as drafts. It refuses a name that is released, a name that is none of them, and a `--check` run.
- **`sandloom release`** (contract-release-marks). Marks every contract and event the project declares as released and writes the snapshots and exported event files. It is a top-level command because it marks events as well as contracts.
- **`sandloom add contract-use <module> <contract>`** (contract-release-marks). Declares that a module consumes a contract and writes the consumer stub in the same step. In an application the stub is written before the consumer's first use, and `sandloom docs <contract>` prints the application's own `<app>.shared.contracts` import path. When two modules import each other's stubs before either exists, the refusal says that they wait on each other.
- **`links_are_logged()` in `sandloom.sdk.infra`** (tenant-select-and-dev-verify). It answers whether `NOTIFIER_LOG_LINKS` is on and the notifier instance (default `default`) is the `log` driver, the only one that acts on the setting. A module that prints a token for a dev without a frontend asks it, so the token never reaches stderr next to a delivered mail.
- **Identity prints the API form of the e-mailed steps in dev** (tenant-select-and-dev-verify). With `NOTIFIER_LOG_LINKS=true` and the `log` notifier driver, registration and resend print `[dev only] no frontend? POST /auth/verify-email {"token": "..."}` and a password reset request prints the `POST /auth/reset-password` form on stderr after the change commits, so an app without a frontend can finish the step. Nothing is printed without the setting (refused in production without the accepted risk `log_links_in_prod`), with the `smtp` driver or another driver, or with a custom `email_sender`; no setting verifies an account by itself.

### Changed

- **Contracts and events are drafts until `sandloom release`** (contract-release-marks). SANDLOOM-T004 and SANDLOOM-T005 refused an incompatible change from the first snapshot on, so a contract or event you had just written could not be reshaped without a new `.vN`. Now `sandloom release` marks every contract and exported event of the project released (`released` in `contracts.snapshot.json` and `module.snapshot.json`, `x-sandloom-released` in an exported event file); `sandloom generate` rewrites a draft freely and compares only released entries. A draft is explicit, never inferred from absence: it is what `sandloom new` (the sample) and `sandloom add module|contract|event|saga|projection` create, a new entry in a snapshot file that exists, or a name passed to `sandloom generate --draft`. A snapshot file that does not exist is written with every current entry released, so deleting or renaming one never unprotects a release. A change of a released entry moves its revision, which `sandloom docs <name>` prints. Nothing reads git, a tag or a remote ([ADR-0017](https://sandloom.dev/docs/adr/0017-released-marks/)). Upgrade: snapshots written before the marks count as released at revision 1; run `uv run sandloom generate` once to add the marks and commit the result (`sandloom test` reports the files as stale until then). See "Upgrading to 0.7.0a16" in `docs/operate/upgrade.md`.
- **An installed module package's events always count as published** (contract-release-marks). The application compares the exported copy of each of them with the package's schema on every generate (T005) whatever the package marks, and a package mark that is not a revision is reported.
- **SANDLOOM-T002 replays the migration chain and SANDLOOM-T012 names the covering unique key** (contract-release-marks). A table a later revision drops or renames is judged by the chain's end state (a drop or rename that is unconditional in `upgrade()`; revisions run in `down_revision` order, merges in the list form too), while a table created by two chains is reported whichever chain later drops it. The redundant-index message names the unique key that already covers the plain index.
- **The tenant selection errors carry a `code` and say what to do** (tenant-select-and-dev-verify). `TenantScope` answers a request with no tenant `400` with `code` `tenant_required` and a `detail` that names the header the route reads and says its value is an organization id that the access token lists. It answers an organization the token does not list `403` with `code` `tenant_not_authorized` and a `detail` that names the header and says to refresh the access token or log in again when the user joined or created the organization after the token was issued. The `400` for a token that lists several organizations and no header now has `code` `tenant_required`, and the `403` of `TENANCY_MODE=single` for another tenant has `code` `tenant_mismatch`; both keep their `detail`. A `MissingTenantError` at the request boundary answers `400` with `code` `tenant_required`; its text says the route bound no tenant and needs a tenant scope, and offers the client no header. The HTTP statuses are unchanged; the `detail` text is part of the API, so a client that compared it with `tenant context required` or `tenant is not authorized by the access token` compares the `code` now. The kernel text names no module route. See "Upgrading to 0.7.0a16: tenant selection errors carry a code" in `docs/operate/upgrade.md`.
- **`POST /api/v1/orgs` derives `slug` from `name`** (tenant-select-and-dev-verify). `slug` is optional: lowercase, every run of characters outside ASCII `a-z0-9` becomes one `-`, trimmed and cut to 100 characters. A derived slug that is taken answers `409` asking for `slug`. A name that leaves fewer than two characters (`{"name": "A"}`, or a name in another script) answers `422` "the name does not produce a valid slug: pass an explicit slug". An explicit `slug` is validated as before.

## [0.7.0a15] — 2026-11-18

### Breaking changes

- **The volatile event bus driver is `broadcast`, not `redis`** (eventbus-broadcast-driver). The `eventbus` driver that runs over a `broadcast` instance talks to no service of its own, so it is named after the capability it runs on. `INFRA={"eventbus": {"default": {"driver": "broadcast"}}}` replaces `"driver": "redis"`, and `EVENT_BUS_BACKEND=broadcast` replaces `redis`. The driver no longer declares the `redis` package as a requirement and imports nothing of Redis. The old name has no alias: startup refuses an `eventbus` instance that writes `redis`, whether it comes from `INFRA`, a composition's `DEFAULT_INFRA`, a configuration built in code or `EVENT_BUS_BACKEND`. The error names the new spelling and prints no option. The `redis` driver of `cache`, `lease`, `atomic_store` and `broadcast` is unchanged. The kernel classes `RedisEventBus` and `RedisEventBusProvider` are renamed `BroadcastEventBus` and `BroadcastEventBusProvider`; neither is exported from `sandloom.core.eventing`. See [Upgrading to 0.7.0a15](https://sandloom.dev/docs/operate/upgrade/#upgrading-to-070a15-the-volatile-event-bus-driver-is-broadcast).
- **The `celery` taskqueue driver refuses connections it used to accept** (idk-celery-conf-audit). A `rediss://` broker or backend url must state `ssl_cert_reqs` (and `ssl_check_hostname=true` when it verifies the certificate), a `sentinel://` url needs the `master_name` option, an `sqs://` url with a host uses HTTPS, and a padded `;` chunk or a result-backend endpoint set in a config module is refused. Upgrade: see [Upgrading the Celery driver's connection checks](https://sandloom.dev/docs/operate/upgrade/#upgrading-the-celery-drivers-connection-checks).
- **`sandloom.driverkit.testing_isolation.isolated_redis_options`, `WorkerLayout`, `DEFAULT_STRIDE`, `set_worker_layout` and `worker_layout` are removed** (redis-out-harness). A driver package calls `isolated_url_options(options, worker_id, keys)` instead, and a harness family installs its layout with `set_url_mover(family, mover)`; the layout of a Redis index per worker now lives in `sandloom_redis.testing.isolation`. No alias (ADR-0010).
- **`sandloom.core.testing.workers.REDIS_VARS` is now `URL_VARS`, and `Slot.redis_urls` is now `Slot.family_urls`** (redis-out-harness). Upgrade: rename both in a test helper that reads them. `SANDLOOM_TEST_REDIS_DB_STRIDE` keeps its name: it is the Redis family's own variable.
- **`sandloom add deploy` needs `sandloom-redis` in its environment** (redis-out-batch-a2). An app made by `sandloom new` has it (`uv sync`); elsewhere the command stops with one line naming `sandloom[redis]` and writes nothing.
- **`--redis-url` of `sandloom dev up` and `sandloom new` is `--kv-url`; `external.redis_url` of `dev.json` is `external.kv_url`; `redis_indexes` of `sandloom dev status --json` is `kv_indexes`** (redis-out-batch-a2). Development machines only; no alias (ADR-0010). A `dev.json` that names no `kv_url` stops `dev up`, `dev status`, `dev run`, `dev reset` and `dev prune` with one line that says to run `dev up --services external --kv-url URL` again, before any database or key is touched; `dev up` no longer falls back to a server that answers on the default port. `SANDLOOM_DEV_REDIS_PORT`, `SANDLOOM_DEV_TEST_REDIS_PORT` and the compose services `redis` / `redis_test` keep their names: compose files already written read them. See "Upgrading to 0.7.0a15: dev services and the scaffold ask a package" in `docs/operate/upgrade.md`.
- **`sandloom.core.cli.dev.services.RedisServer`, `redis_ready`, `redis_clients`, `empty_indexes` and `flush_indexes` are removed** (redis-out-batch-a2): the CLI's own module, not public API. The Redis server is `sandloom_redis.stack.RedisServer` and `STACK_SERVICE`.
- **The volatile event bus names say `broadcast`, not `redis`** (redis-out-names). `EVENT_BUS_REDIS_SEMAPHORE_LIMIT` is now `EVENT_BUS_BROADCAST_SEMAPHORE_LIMIT` (same meaning, default `100`); startup fails while the old name is set, and the error names the new one. The new setting refuses a value below 1 at startup (`0` used to block every callback). The event bus counter `redis_reconnect_attempts` in `/diagnostics` is `broadcast_reconnect_attempts`, and the Prometheus counter `sandloom_redis_reconnect_attempts_total` is `sandloom_broadcast_reconnect_attempts_total`; the bundled Grafana dashboard queries the new name, and the counter now moves with every lost subscription (the old one was never incremented). The old names have no alias. The text of `SANDLOOM-R014` names a backing service instead of PostgreSQL and Redis; its fix is unchanged. See [Upgrading to 0.7.0a15](https://sandloom.dev/docs/operate/upgrade/#upgrading-to-070a15-the-volatile-event-bus-names-say-broadcast).

### Security

- **`sandloom backup` no longer echoes the password of a database url `urllib` cannot parse** (backup-urlsplit-secret-leak). A netloc character that Unicode-normalizes to `:` `/` `?` `#` or `@` (U+FF1A, say) makes `urlsplit` raise a `ValueError` whose message carries the whole netloc, `user:password` included. `sandloom backup plan` and `sandloom backup verify` parse the configured urls (`_libpq_url`, `_with_database`, the restorer and the scratch database name) and let that error through to the terminal and the logs. They now raise a fixed message that names no part of the url, and the original is not chained. A url with such a character was refused before and is refused now; only the message changes.
- **`sandloom backup plan` and the migration logs mask every secret of a url** (idk-low9). `_mask_url` hid the credentials of a plain `scheme://user:password@host` only: a `?password=` query value, the second password of a `;`-separated kombu broker list and the tail of a password holding a raw `@` were printed in full (the plan's Redis targets, the `pg_dump` line, the migration lock messages and `sandloom extract`). It now splits a broker list only at a `;` that starts another `scheme://` (a `;` inside a password stays in it), masks each url on its own, ends the userinfo at the last `@` of the url and hides the value of every query parameter whose name ends in `password`, `passwd`, `pass`, `pwd`, `secret`, `token`, `key`, `sig`, `signature`, `auth` or `credential(s)` (`sslpassword`, `access_token`, `client_secret`, ...), after a `?`, an `&` or a `;`. The `error` of a database in `sandloom migrate status` is masked with the same masker, the whole userinfo as before (`scheme://***@host`). That masker is `sandloom.core.migrations.url_mask.mask_url_credentials`, the one of `sandloom config` and `sandloom doctor` (`sandloom.core.cli.url_text` re-exports it): it still keeps a user name (`scheme://user:***@host`) but now hides it too when the password is empty or `x-oauth-basic`, where the user slot holds a token or a key, and it masks the secret-named query parameters above. No upgrade step.
- **A `TRACING_URL` or a `SERVICE_BINDINGS` `base_url` that `urllib` cannot parse no longer echoes its password** (idk-low9). A netloc character that Unicode-normalizes to `:` `/` `?` `#` or `@` (U+FF1A, say) makes `urlsplit` raise a `ValueError` whose message carries the whole netloc, `user:password` included, and the settings validation error copied it. The validators now raise a fixed message. A url with such a character was refused before and is refused now; only the message changes.
- **The log and Sentry scrubber hides a url's whole userinfo and its secret query values** (scrub-dsn-credentials-gaps). `scrub_text` (`sandloom.core.observability.guardrails`) matched `scheme://user:password@` with a password that holds no `/`, `@` or space, so a password with a raw `@` (`postgresql://u:p@ss@h/db` printed `***@ss@h/db`), an unencoded `/` or a space was printed in part, and the value of a `?password=ab;cd` or `)`-holding query parameter kept its tail; a `?sig=`, `?key=` or `?auth=` value was not masked at all. The userinfo now runs from `scheme://` to the last `@` of the line, without crossing another `scheme://`, and the value of a query parameter whose name ends in `password`, `passwd`, `pass`, `pwd`, `secret`, `token`, `key`, `sig`, `signature`, `auth` or `credential(s)` is masked up to the next `&`, `#` or space; a `;` in the value is part of it, also one that starts `x://`, so `?password=a;redis://h2/0` prints `?password=***` (the scrubber printed `;redis://h2/0` before). A line that holds a later `@` after a url (a mail address) is masked too far, never too short. `scheme://user@host` without a password now prints `scheme://***@host` too, since the user slot may hold a token. No upgrade step.
- **One masker for the scrubber, `sandloom config`, `sandloom doctor` and the migration logs** (scrub-dsn-credentials-gaps). The url patterns live once, in the new leaf module `sandloom.core.url_mask` (on the bottom layer of the kernel layers contract, so `observability`, `migrations` and `cli` all import it). It was `sandloom.core.migrations.url_mask`, which now only re-exports it, and `sandloom.core.cli.url_text` still re-exports `mask_url_credentials` and `mask_query_secrets`. `scrub_text` and the masker used to carry copies of the same patterns. The secret-named query values, and in `scrub_text` the `key=value` pairs too, are now masked before the credentials, so a raw `@` after the name of a secret no longer lets the userinfo run through it: `redis://h:6379/0?password=p@ss` printed `redis://***@ss` and `connect url=postgresql://db:5432/app password=hunter@2` printed `postgresql://***@2`; both now keep the url and print `password=***`.
- **A url after a secret-named key, and a password with `&` or `;`, print no tail of the password** (scrub-dsn-credentials-gaps). The `key=value` step of `scrub_text` ends a value at `,`, `;`, `&`, a quote or `)` and takes the `scheme://` of the url with it, so `SECRET_DATABASE_URL=postgresql://app:Xy7,kQ@db/app` printed `SECRET_DATABASE_URL=***,kQ@db/app`; the credentials of every url that is one word are now masked before the `key=value` pairs (the line-wide credentials pass still runs last), and the line prints `SECRET_DATABASE_URL=***`. A `&auth=`, `&key=` or `;sig=` inside a url's userinfo (`redis://u:p&auth=1@h`) is part of the password: the query step of the scrubber, `sandloom config`, `sandloom doctor` and the migration logs skips the userinfo (the run from `scheme://` to an `@` that holds no `/`, `?`, `#` or space), and the credentials step prints `redis://***@h`. The query behind the `@` is masked as before.
- **A very long word or a chain of `;x://` pieces in a log line no longer slows the scrubber down** (scrub-dsn-credentials-gaps). The credential pattern rescanned the rest of a letter-and-digit run from every position, so a 32 000 character token in a message with a url in it took seconds per log record; a scheme is now at most 32 characters. The open-password branch chained every `;x://` piece to the end of the line from every start, so 50 000 characters of `y://u:p;` without an `@` took 22 s in the scrubber: the chain is capped at 8 pieces (`sandloom.core.url_mask.MAX_CHAINED_SCHEMES`) and those lines take under 0.1 s. A password that chains more than eight `;x://` pieces has the pieces before its last eight printed. The split of a `;`-separated url list (the operator urls of `sandloom backup plan` and the migration logs) searched a piece that ends in an open `?key=` value from every `?key=` to the end: 3 s on 10 000 of them; only the part after the last `&`, `#` or space is searched now.
- **A password or a query value that holds `;` followed by `x://` is masked whole** (url-mask-semicolon-scheme-password). The masker of the migration logs, `sandloom backup plan`, `sandloom config` and `sandloom doctor` (`sandloom.core.url_mask`, which `sandloom.core.migrations.url_mask` re-exports) read every `;` that starts a `scheme://` as the separator of a kombu broker list, so `postgresql://u:pw1;kw://pw2@h/db` (a valid url, password `pw1;kw://pw2`) printed `postgresql://u:pw1;kw://***@h/db`, and `?password=ab;cd://x` printed `cd://x`. A `;` now does not separate when the piece before it is a password that is still open (`user:` followed by something that is not a port, no `@`) or ends inside the value of a secret-named query parameter (`password`, `token`, `key`, `sig`, ...); the log scrubber (`sandloom.core.observability.guardrails`) runs the same masker. Lists of urls that each hold an `@`, a port (`h1:6379;redis://h2`) or an IPv6 host still split and print as before. Two changes of reading follow: the value of a secret-named query parameter now runs through a `;` that starts a url (`redis://h1/0?password=a;redis://h2/0` prints `redis://h1/0?password=***`, the second url is part of the value), and a password of digits only before the `;` (`u:123;b://c@h`) still reads as a host and a port. No upgrade step.
- **A comma after a port keeps the hosts of a multi-host url in a list** (url-mask-semicolon-scheme-password). `redis://h1:6379,h2:6379;redis://u:pw@h3` printed `redis://***@h3`, so the hosts `h1` and `h2` vanished from the logs and the backup plan; the `,` now ends a port like a `/` does, and the list splits and prints with its hosts (`redis://h1:6379,h2:6379;redis://***@h3`). A password of digits followed by a `,` before a `;` reads as a host list likewise.
- **The url masker no longer slows down on a long chain of `;x://` pieces** (url-mask-semicolon-scheme-password). A line of repeated `y://u:p;` without an `@` took 12 s in `mask_url_credentials` (22 s in the log scrubber) on 50 000 characters, because the open-password branch chained every `;x://` piece to the end of the line from every start: the chain is capped at 8 pieces (`sandloom.core.url_mask.MAX_CHAINED_SCHEMES`) and those lines take well under 0.1 s. `split_url_list` searched its growing open piece again at every `;`, so 50 000 characters of `;sig=a;x://` took 4 s in the migration logs; it now joins at most 8 separators into one piece and keeps the rest of the url as one part, masked whole (hosts of later urls of that list go with it, no secret stays), and it searches only the text after the last `@` of a piece. A password that chains more than eight `;x://` pieces has the pieces before its last eight printed by `mask_url_credentials` and the log scrubber (`_mask_url` masks it whole). No upgrade step.
- **The url masker scans a long word in linear time** (url-mask-semicolon-scheme-password). A scheme is now at most 32 characters; the unbounded form rescanned the rest of a long word from every position, so `mask_url_credentials` took seconds on a 32 000 character token after a `://`.

### Added

- **A driver can declare which capabilities open before it** (idk-low6-kernel). `InfraProvider.opens_after` is a tuple of capability names; startup opens their instances first, whatever order `INFRA` lists them in, and refuses two drivers that wait for each other. A driver whose `opens_after` is not a tuple of capability names, or names its own capability, is refused at load (SANDLOOM-B022). A driver that declares nothing keeps the order of `INFRA`. A driver for a url-less bus that runs on the default cache client declares `("cache",)`.
- **`sandloom.driverkit.url_split.split_url`** (redis-out-harness). `urlsplit` for a url a person typed: the stdlib raises a `ValueError` that quotes the netloc, password included, when it holds a character that NFKC-normalises to `:`, `/`, `?`, `#` or `@` (for example U+FF1A). `split_url` raises one fixed message and drops the chained error. The kernel's production profile, the consumer runtime's database url identity, the `sandloom dev` and wizard url parsing, the test harness, the Redis package's url handling and the Celery task queue's `isolation_identity` use it (the kernel implementation is `sandloom.core.url_split`, a module that imports nothing of the kernel); the redaction helpers answer `<unparseable url>`. A driver package imports it from `sandloom.driverkit`. This covers the kernel harness, `sandloom dev` and the production profile, `sandloom-redis` and the Celery task queue only. Two other places still call `urlsplit` on a url that can hold a password and are not fixed here: the Celery connection policy (`connection_policy.py`, fixed by PR #317) and the `sandloom backup` url handling in `migrations/backup.py` (tm task `backup-urlsplit-secret-leak`).
- **Three hooks on `HarnessFamily`** (redis-out-harness). A harness family now also says which URLs it owns (`owns_url(url)`), whether two of its URLs name the same database (`same_database(stated, base)`) and which environment a parallel run needs (`parallel_env()`). `sandloom.driverkit.testing_isolation` gains `set_url_mover(family, mover)`: each family installs its own function `(url, worker number) -> url` under its name (installing again replaces it, `None` removes it), and `isolated_url_options` applies every installed mover in turn to each URL option of a worker `gw<N>`; a mover returns a URL it does not own unchanged. With no mover installed the options are unchanged. `sandloom.driverkit.testing_family`, `testing_isolation` and `url_split` are now in the public API baseline.
- **`sandloom.stack` entry-point group and `sandloom.driverkit.stack_service`** (redis-out-batch-a2). The backing server of the standard stack is described by the driver package: an object with the members of `StackService` (names and ports of its compose services, `parse`, `problem`, `clients`, `empty_indexes`, `flush`, and the compose text of each generated file). `sandloom-redis` registers it (`sandloom_redis.stack.STACK_SERVICE`); the kernel loads it by driver name and holds no client, image name or URL layout of its own. `sandloom dev` and `sandloom new` / `sandloom add deploy` say which package to install when none registers one.
- **A bare `uvx --from "sandloom==<version>" sandloom new` works, and the wizard asks for the stack** (redis-out-batch-a2). `--stack <name>` (today `standard`: PostgreSQL and Redis) answers it; the kernel's list holds the name, a summary and the extras to install, never compose text or URL forms. When the stack's package is importable `sandloom new` writes its files as before; when it is not, the files carry a marker, `sandloom new` runs `uv sync`, `sandloom add stack` and `sandloom generate` in the new app, and `add stack` fills the markers from the package in the app's environment. The bytes are the same on both paths (`test_scaffold_standard_stack_snapshot.py` checks both). With no `uv`, or when a step fails (no network), `sandloom new` prints the commands to run later, never a traceback; `--services external` needs the package at once. New command: `sandloom add stack`.
- **`sandloom dev prune` and `sandloom dev up --services external` guard the keyed server's indexes** (redis-out-batch-a2). `prune` stops before any pass when the state names no keyed server; `up` checks every checkout's pair of database indexes again when it names another keyed server (also when the state was in Docker mode in between, which hands indexes out unchecked), gives a pair that holds keys a free one, saves the state first and then rewrites the `.env` block and `.env.test.local` of every other checkout; a checkout that cannot be written is named and the next `dev up` writes it again, even on the same server.
- **`sandloom check`, `generate`, `test` and `dev up` stop with one line while the stack's files still carry a marker** (redis-out-batch-a2): run `uv run sandloom add stack`. A stack other than the default is recorded in `[tool.sandloom] stack` of the app's `pyproject.toml` and `sandloom add stack` fills the markers from that stack's package; the default one is not recorded, so a standard app's files stay as they were. An app cannot be named `redis`, `hiredis`, `celery` or `kombu` even where those packages are not installed, and the repeat command of `--services external` installs `sandloom[redis,celery]`.
- **`sandloom_redis.stack`** brackets an IPv6 literal in every URL and address it builds; the refusal of a Redis URL no longer prints a password written in the query string. The test harness's `same_database` reads `/00` and `/0` as the same database index.
- **`InfraProvider.backup_hint` and `InfraProvider.aclose_shared`** (redis-out-runtime). A driver package now says what its server needs to be backed up and restored (`backup_hint`, returning a `BackupHint` of `url`, `kind`, `criticality`, `backup`, `restore` and `tolerable_loss`, exported from `sandloom.driverkit`) and releases the connection pools it shares between instances at shutdown (`aclose_shared`). Both have a neutral default, so a driver that implements neither behaves as before. `InfraRegistry.aclose_shared()` calls every loaded provider's hook on shutdown, logs a failure as a warning and never raises.
- **The relay logs an error it does not recognise.** When a publish fails with an error that no driver mapped to `Unavailable` or `Timeout`, the attempt still counts as a delivery attempt, and the relay logs a warning that names the class, at most once every five minutes per class. The driver guide says what to map.

### Changed

- **The admin console's npm audit gate checks runtime dependencies only** (admin-npm-audit-picomatch). `npm run audit` (and the `admin.yml` CI step that runs it) is now `npm audit --audit-level=moderate --omit=dev`. The advisory GHSA-fc5q-39xc-vjpf lists every released picomatch version, so it failed every pull request with no fixed version to take, though picomatch is only reached through vite, vitest and typescript-eslint and the console ships none of them; the local picomatch guard in `admin/patches` and its regression stay. No upgrade step.
- **The admin console is packaged with one exact Node, so its `.gz` and `.br` files are the same bytes on every machine** (console-build-node-pin). The compressed assets come from the zlib and brotli inside Node, and two Node builds wrote different bytes under the same file names. `admin/.nvmrc` and `engines.node` now name Node 22.21.1 (a test keeps them equal) and the CI `setup-node` steps read `.nvmrc`. `npm run package` and `package-console.mjs` refuse any other Node, `npm run build` only warns, and the `admin.yml` job packages again and fails when the committed console changes. The gzip header's OS byte, the one byte the build OS changed (19 on macOS, 3 on Linux), is now always 255, so the five `.gz` files were repackaged once with that byte changed. No upgrade step.
- **The kernel no longer opens `cache` before every other capability** (idk-low6-kernel). That order was the durable bus's private dependency on `cache.default`; it is now the bus driver's own `opens_after`. A driver of another package that relied on the cache opening first declares `opens_after = ("cache",)`. Upgrade `sandloom-redis` together with the kernel: with `sandloom-redis` 0.7.0a14 on this kernel, a url-less `streams` bus that `INFRA` lists before the cache is refused with a "no url" error that names the bus, although the cache has one. The release raises the package floors (`sync_release`).
- **`sandloom generate` says what to do when the composition cannot be built from `INFRA`** (idk-low6-kernel). An `INFRA` instance that names a url and no driver, run against a composition that selects none (the default `sandloom.main`), ended in a traceback; it now exits 2 with a message that names `SANDLOOM_COMPOSITION_ROOT`, and the refusal of such an instance names it too.
- **`sandloom dev up` says when a shell `INFRA` has no test override written** (idk-low6-product). The harness merges `SANDLOOM_TEST_CACHE_URL` / `SANDLOOM_TEST_BROKER_URL` into the `INFRA` of the test process, where a shell `INFRA` counts only if `.env.test` declares none; `dev up` reads `.env.test` only. With an `INFRA` exported and none in `.env.test` it wrote no override and said nothing, so the tests ran on the Redis that shell `INFRA` names. It now prints one line naming the case. No upgrade step.
- **The `dev up` composition read prints no text of the app's** (idk-low6-product). A failed read of `DEFAULT_INFRA` (the app's import raised) named the last line of the child's stderr, which can carry a url or a secret (a settings error echoes its input). The error now names the exit code and says `sandloom --debug dev up` or `SANDLOOM_DEBUG=1` shows the line; with either on, the line is shown with every url in it replaced by `<url>`. No upgrade step.
- **`sandloom config` and `sandloom doctor` mask more of a url's credentials** (idk-low6-product). A password with a `/`, a space or an `@`, and a `?password=` in the query, were left in the output. The userinfo now runs to the last `@` of the line, and a `password`, `token`, `key` or `secret` query value becomes `***`. No upgrade step.
- **`EVENT_BUS_BACKEND=redis` is refused with one sentence** (idk-low7-kernel). The message names the removed driver, the release that removed it, the new name `broadcast`, and both spellings to write: `EVENT_BUS_BACKEND=broadcast`, or `{"eventbus": {"default": {"driver": "broadcast"}}}` in `INFRA`. It no longer repeats the `INFRA` refusal with its "other capabilities" tail. A configuration that still writes `redis` is refused at startup as before.
- **A project names the composition its authoring commands build** (idk-test-composition-default). `[tool.sandloom] composition-root` in the project's `pyproject.toml` is now a default for `sandloom generate`, `sandloom admin export`, `sandloom check --boot`, the contract and route snapshots and the static steps of `sandloom test`, behind `SANDLOOM_COMPOSITION_ROOT` (process env, then `.env`) and ahead of `sandloom.main`. The framework checkout names `sandloom_standard.main`, so `uv run sandloom generate` and `uv run sandloom test` work from the repository root with no variable exported. The runtime entrypoints (API, worker), `sandloom migrate` and the pytest suites do not read the key; `sandloom test` sets the variable for its own migration drift step. An application from `sandloom new` is unaffected: it names its root in its `.env` and has no such key. A malformed key (not a table, not a dotted module path, an unreadable file) refuses with `CompositionRootError` instead of falling back to the lean root.
- **The test harness names no backend** (redis-out-harness). The worker rewrite, the claim of a slot's resources, the same-database check of an override and the xdist environment of `sandloom test` read the installed harness families, not a Redis url form. A `SANDLOOM_TEST_CACHE_URL` or `SANDLOOM_TEST_BROKER_URL` that no installed family owns is refused with `UnmatchedOverrideError`, as before for a URL that matches no INFRA instance. The message now reads "INFRA declares no URL of an installed backend". The override value is checked as well, not only the URL `INFRA` declares: a value that is no URL of an installed backend (`unix:///tmp/r.sock`, `memcached://h`) is refused with a message that does not quote it. Upgrade steps: none for an app on the standard stack.
- **The `sandloom_cache` and `real_uow_client` fixtures take the cache driver from the app or from `INFRA`** (`cache.default.driver`), not from the name `redis`. A project that configures no cache driver fails with a `RuntimeError` that says so: `fixtures._cache_driver` has no `redis` fallback. The fixture that points the implicit `security` store at the test cache (`_security_store_on_cache`) overrides it only when its driver equals the cache driver.
- **`RedisFamily.parallel_env()` returns `{}` when the `redis` client is not installed** (redis-out-harness): a parallel `sandloom test` of an app with no Redis client sets no `SANDLOOM_TEST_REDIS_DB_STRIDE`.
- **`sandloom test` runs `ruff check --no-fix` in every mode** (redis-out-harness). Developer mode used to run `ruff check` first and let a project's `fix = true` rewrite source, which `sandloom test` otherwise never does (it only checks the generated files). It now reports a violation and fails; run `uv run ruff check --fix` yourself. The step moves from first to the static gates (after the tests), as `--ci` already had it, and `--ci` now differs from the default only in not recording route effects. Every `sandloom new` app sets `fix = true`, so a violation the gate used to fix silently now fails the run once. The quality-gates skill, `docs/reference/cli.md` and `docs/ai/checks.md` say so.
- **`sandloom dev` and the deploy scaffold take the Redis server from `sandloom-redis`** (redis-out-batch-a2). The kernel keeps a generic dev-service engine and PostgreSQL. The Redis pings, `CLIENT LIST`, `FLUSHDB`, the scheme refusals (`rediss://`, an ACL user, URL options) and the compose text (`redis:7-alpine`, the persistence flags, the CI service and the microservices blocks) move to `sandloom_redis.stack`. The wheel of `sandloom` imports no Redis client, guarded or not (`check_package_distributions` no longer exempts `sandloom.core.cli.dev.services`). Every file `sandloom new` writes is byte for byte what it was: `tests/integration/with_batteries/test_scaffold_standard_stack_snapshot.py` pins it. Upgrade steps: the renames below.
- **Neutral wording in the kernel** (redis-out-batch-a2). Docstrings, help texts and messages that said Redis for a stack-wide server say "keyed server", "the durable event bus" or "a backing service" (the CLI still prints the server's own name where it talks to a person: `Redis answers at ...`).
- **The `redis` and `celery` extras of `sandloom` name the driver packages alone** (redis-out-batch-a2): `sandloom-redis[hiredis]` and `sandloom-celery`, which require the client libraries with their bounds (one place each). The installed set is the same.
- **The kernel runtime names no Redis** (redis-out-runtime). `sandloom backup plan`, the production profile, the task relay, the unreachable-service message and the shutdown of the default cache no longer test for `redis`, `kombu` or a `redis://` url: the Redis and Celery packages carry that knowledge. Wording changes: the plan and the unreachable message name the capability ("the cache backend", "the event bus", "the task queue") where they named "Redis", the role lines of the plan read `<capability>:<instance>`, and the refusals of the production profile say "the same server" for "the same Redis server". Upgrade steps: none for an app on the standard stack.
- **`noeviction` is advised for any Redis `atomic_store`, not only `security`.** An `atomic_store.idempotency` instance on its own Redis server now gets the `maxmemory-policy noeviction` step in the plan (it had the AOF step only).
- **A separate `atomic_store.idempotency` server is at least `required` in the plan** (it was `optional`): the kernel keeps idempotency through a restore. A server whose roles may all be lost now lists each distinct tolerable-loss note, not only the first.
- **`sandloom backup plan --json` renames the warning item** `redis endpoints` to `backing servers`. A driver that is not installed, an instance not filled, and a `security` or `idempotency` store whose driver gives no `backup_hint` are one critical warning there, instead of a listing of the url.
- **The same-server check of the production profile reads the ports as the server's identity.** Two urls of one host that both state a port are the same server when the ports are equal, whatever the scheme (`redis` and `rediss`). A url without a port is a wildcard: it is the same server when its scheme, or its `s` variant, matches. The refusal that follows is the one already documented. The check reads each url through the driver's own url option.
- **The relay classifies an outage by the error the driver mapped, not by client class names or reply words.** A driver maps its transient errors to `Unavailable`; a poison error stays a poison error. An unmapped raw Redis or kombu error is no longer recognised as an outage by the kernel.
- **The unreachable-service message now recognises `BrokerUnavailableError`.** The class was listed under a module that does not hold it, so it never matched; the line now reads "cannot reach the event bus ...".
- **`sandloom-redis` releases by tag** (redis-tag-release). Its PyPI Trusted Publisher and the `pypi` environment's tag pattern `sandloom-redis-v*` are set up, so `tag_release` is true in `tools/packaging/packages.json`. A version bump of the kernel and `sandloom-redis` together still goes out through a manual run with `all`: each requires the other, and the plan refuses either tag while PyPI has neither at that version.

### Fixed

- **The `task_done` hook of this repository no longer sets `SANDLOOM_COMPOSITION_ROOT` for `sandloom generate --check`** (backup-urlsplit-secret-leak). Since PR #314 the project names its composition root (`[tool.sandloom] composition-root` in `pyproject.toml`), so the variable only repeated that key. CI dropped it in idk-low9; the hook of the repository now agrees.
- **`sandloom dev up` reads the composition once and finds its answer after a banner without a newline** (idk-low6-product). The child that reads `DEFAULT_INFRA` now starts its answer on a line of its own: an app that printed text without a final newline at import left the sentinel in the middle of a line and the read was refused. `dev up` also asked for the selection twice (writing the files, then its summary), two child processes importing the app; it asks once per checkout and command now. No upgrade step.
- **`MemoryTransport.replay_dlq` refuses an id that is no entry id** (idk-low6-product). Its page cursor already did; a replay id such as `abc` replayed nothing and answered 0, so the admin API answered 200 where the Streams transport made it a 422. It raises `InvalidArgument` before anything is replayed, as the Streams transport does. No upgrade step.
- **A removed setting is matched with the case fold pydantic uses** (idk-low9). The check that refuses a removed setting (`EVENT_BUS_REDIS_SEMAPHORE_LIMIT`, `CACHE_URL`, ...) folded names with `upper()` while pydantic-settings folds with `lower()`, so an environment name holding U+017F (`event_bus_redis_ſemaphore_limit`, which `upper()` turns into `...SEMAPHORE...`) was refused as the removed setting though no setting of that name is read. It compares with `lower()` now; every name that was refused with an ASCII spelling still is.
- **The `generate --check` step of CI no longer sets `SANDLOOM_COMPOSITION_ROOT`** (idk-low9). Since PR #314 the project names the composition root of `sandloom generate` (`[tool.sandloom] composition-root` in `pyproject.toml`), so the variable only repeated that key. `tests/architecture/test_ci_workflow_policy.py` asserts that the step names none.
- **The files a `sandloom docs recipe` tells an app to write pass `sandloom test` as written** (recipes-ruff-clean). Since `sandloom test` runs `ruff check --no-fix` and `ruff format --check` (it never writes), seven recipe files failed the lint step of the `app-recipes` job: the `<app>.shared.contracts…` imports stood below the `sandloom.sdk…` ones although the generated app's ruff configuration sorts both as one first-party block in alphabetical order, and two `# sandloom: advanced <reason>` import lines were wider than 88 columns (`UnitOfWorkRequiredError`, `publish_event_versions`), which isort wraps. The recipe text now orders the imports as ruff does and keeps those lines short. `tests/sdk/test_sdk_recipes_ruff.py` renders every recipe's files into an app skeleton with the ruff tables of `sandloom new` and runs both checks.
- **The same-server check of the production profile sees `host.` as `host` and a unix socket by its path** (redis-out-harness). A store url spelled with the fully-qualified host (`redis://cache.:6379`) was a different server from `redis://cache:6379`, and a unix-socket url (`unix:///run/cache.sock`, `<driver>+unix://...`) was never the same server as anything, so `security` and `idempotency` stores could share the cache server's socket past the refusal. Both now compare equal: the host without its trailing dot, the socket by its normalised, percent-decoded path whatever the driver prefix and whatever host the url states (`unix://localhost/run/r.sock` is `unix:///run/r.sock`). A deployment that relied on the gap is refused at startup with the existing message. No other upgrade step.
- **`sandloom test` fails one step, with its message, when the composition root is malformed or the settings refuse to load** (redis-out-harness). The migration drift step resolves `SANDLOOM_COMPOSITION_ROOT` just before it starts; a `CompositionRootError` or a `SystemExit` from the settings used to end the whole run with a traceback or a bare exit. It is now that step's failure (`sandloom test: <step>: <message>` on stderr, exit 1) and the other steps still run. No upgrade step.
- **A removed setting in a lower-case environment variable is refused too** (redis-out-names). Setting names are case-insensitive, but the removed-setting check read the process environment by exact upper-case name only, so `cache_url=...` or `event_bus_redis_semaphore_limit=5` started the app without the refusal. Every removed setting is now found under either spelling.

## [0.7.0a14] — 2026-11-16

### Breaking changes

- **`SettingsFill.follows` is removed, no alias** (idk-flat-urls-no-follows). No instance takes an option from another instance any more: a driver's `settings_fill` fills an option from the flat setting it names or leaves it out, and an `INFRA` url states its own. `SettingsFill(follows=...)` raises `TypeError`; a driver package that declared it states the url as an option of its own instance, or drops the argument (no setting fills a url any more).
- **`CACHE_URL`, `BROKER_URL` and the six `CACHE_*` bounds are removed, no alias** (idk-flat-urls-z). Startup refuses each with any value, an empty one included, in the environment, in a `.env` file (an empty `BROKER_URL=` included) and as a file of `SECRETS_DIR`, and the message names the `INFRA` spelling (`config_tiers.REMOVED`, `inert=None`: no value is inert). `Settings` has no `cache_url`, `broker_url` or `cache_*` attribute and `CacheConfig` is deleted. Every Redis instance states its own `url` in `INFRA` (`cache.default`, `atomic_store.security`, `lease.beat`, `broadcast.default`, `eventbus.default`); the Celery broker is `taskqueue.default.broker`; the client bounds are options of each Redis instance (`socket_timeout_seconds`, `socket_connect_timeout_seconds`, `health_check_interval_seconds`, `max_connections`, `pool_timeout_seconds`, `retry_attempts`) with the defaults the settings had. Upgrade: [Upgrading to 0.7.0a14](https://sandloom.dev/docs/operate/upgrade/#upgrading-to-070a14-the-flat-redis-settings). Two cases need care. A staging-like environment whose `INFRA` `cache.default` url differs from `CACHE_URL` must state `atomic_store.security.url` (and `lease.beat`) as the old `CACHE_URL` before upgrading, or the store moves and earlier revocations and blocks are not seen. A rolling deploy with a `broadcast` must state `broadcast.<instance>.url` first.
- **`SettingsFill` has `bounds` and `caps` only** (idk-flat-urls-z). `urls` and `urls_for` are removed (`TypeError`), and `FILLABLE_SETTINGS` is `{"health_check_timeout_seconds"}`: a driver takes no url or client bound from a setting. `sandloom.driverkit.testing_family.FLAT_VARS` is removed with them. A driver package that declared `urls` states the url as an option of its instance, and one that listed `FLAT_VARS` drops it.
- **The harness override reaches `INFRA` only** (idk-flat-urls-z). `SANDLOOM_TEST_CACHE_URL` and `SANDLOOM_TEST_BROKER_URL` are merged into the declared default instances, and into instances on the same Redis server and database as the default (the `url` and `broker` options). An override that matches no declared Redis default instance raises `UnmatchedOverrideError` instead of being dropped, so `sandloom dev up` writes `SANDLOOM_TEST_CACHE_URL` / `SANDLOOM_TEST_BROKER_URL` into `.env.test.local` only for a cache or task queue the app's composition selects on a url driver (a trimmed composition no longer fails every test run). `resolved_cache_url()` reads the resolved `INFRA`, never a flat variable. A parallel run overrides every other declared instance it must not share. The root `.env.test` and `.env.example` declare `INFRA`.
- **Every production profile now refuses a `security` or `idempotency` atomic_store whose driver does not declare `shared` and `never_evicts`** (idk-review-a-fixes). Before, only `PRODUCTION_PROFILE=multi_tenant_strict` checked the features, at startup after the instances opened; the default profile refused only an undeclared or `memory` store. Now `create_app` reads the features each driver declares for the instance's options, before anything opens, and refuses to start with `INFRA["atomic_store"]["<role>"]: driver '<name>' does not declare [...]`. The kernel judges the declaration, never the driver name. Upgrade: a `database` store on SQLite is not `shared` (a file belongs to one host), so move `INFRA.atomic_store.security` (and `idempotency`, when declared) to a `redis` store or to a `database` store on PostgreSQL. A third-party driver must declare both features to serve these roles.
- **Breaking for kernel code and drivers: a driver declares which flat settings fill its options, `InfraProvider.settings_fill`; `sandloom.core.infra.config` names no driver** (idk-config-flat-urls, review batch 3 M1, spec 13 item 48). A driver says which flat settings fill its options: `settings_fill = SettingsFill(bounds=..., caps=...)` (new name in `sandloom.driverkit`), and an `INFRA` option still wins over a filled one; the Celery task queue fills its health-probe bound this way, and `sandloom.core.infra.config` names no driver. `build_infra_registry` applies the fills after the entry points load, so a driver whose package is not installed gets no fill and no import error. Upgrade: `load_infra_config` no longer fills, so read a driver instance's options from `build_infra_registry(...).instance_config(capability, instance)`; `fill_driver_defaults(config, settings, fill_for)` takes the lookup `registry.settings_fill`; an explicit `config` passed to `build_infra_registry` is filled only with `fill_from_settings=True`; `configured_stream_retention_seconds` is imported from `sandloom.core.infra.registry`, and `sandloom.core.infra.config` no longer exports it or `DEFAULT_EVENT_STREAM_RETENTION_SECONDS`. A process without `sandloom-redis` installed reads no retention for a `streams` bus (it read seven days). No aliases are kept.
- **Breaking: `EVENT_BUS_BACKEND=auto` is refused; the setting is `memory`, `redis`, `streams` or unset (`None`), and unset means the composition's selection** (idk-eventbus-auto-sentinel, review batch 2). Since the kernel names no driver, `auto` selected nothing itself: it was a literal that meant "unset". `Settings.event_bus_backend` is now `Literal["memory", "redis", "streams"] | None` with default `None`, and `EVENT_BUS_BACKEND=auto` fails startup with a validation error that names the fix. Upgrade: remove `EVENT_BUS_BACKEND=auto` from `.env`, the process environment, compose files and `SECRETS_DIR` files (an unset variable gives the same bus, the composition's `eventbus.default`, `streams` under `sandloom_standard`); code that read `settings.event_bus_backend == "auto"` tests `is None` instead. No alias. `OUTBOX_RELAY_ENABLED=auto` and `JSONSCHEMA_BACKEND=auto` are unchanged.
- **Breaking: `SMTP_*`, `S3_*` and `EVENT_STREAM_*` are removed; each is an option of the driver that read it** (idk-config-options, ADR-0016). The smtp notifier reads `host`, `port`, `username`, `password`, `from_addr` and `use_tls` from the `notification` instance, the s3 object store `bucket`, `region`, `access_key_id` and `secret_access_key` from the `objectstore` instance, and the `streams` event bus `retention_seconds`, `max_length` and `prefix` from the `eventbus` instance. A removed setting that carries a value fails startup (`config/tiers.py` `REMOVED`) and names the option to write; an empty value only warns; there are no aliases. `SMTP_USE_TLS` leaves the semantic tier: the `use_tls` option of an `smtp` instance stays on unless written `false` (the kernel fills it, as the setting defaulted to true), `SMTP_USE_TLS=false` is refused rather than ignored, and production still refuses credentials without TLS. `STORAGE_TYPE=s3` still selects the object store driver. The guarantee-window messages (`inbox_purge_below_redelivery`) name `INFRA.eventbus.default.retention_seconds`. **Upgrade:** delete the settings and write the options into `INFRA`, e.g. `INFRA={"notification": {"default": {"driver": "smtp", "host": "mail", "use_tls": false}}}` (table in `docs/infrastructure/configure.md`).
- **Breaking: `asyncpg` is the optional `postgres` extra of `sandloom`, not a base dependency; psycopg2 is imported when a tool first uses it** (idk-config-deps, ADR-0016, design section 4). `pip install sandloom` boots on a SQLite file (`sandloom[sqlite]`) and imports neither asyncpg nor psycopg2; a `postgresql+asyncpg://` `DATABASE_URL` without asyncpg is refused at startup with SANDLOOM-B037 naming `pip install 'sandloom[postgres]'` (`DbapiAdapter.config_problem`, the hook that already refuses a SQLite URL without aiosqlite). `sandloom[standard]` and `sandloom[admin]` install the extra, and `sandloom[admin]` no longer installs Celery (it names `sandloom[postgres,redis]`; add `sandloom[celery]` where a console process runs a worker). **Upgrade:** an app that depends on `sandloom` or `sandloom[redis,celery]` and serves PostgreSQL adds the extra: `sandloom[postgres,redis,celery]` (the six `examples/*` pyproject files and the `sandloom new` template now say so; regenerate or edit an existing app's `pyproject.toml`). The sync driver stays a base dependency, imported lazily through `sandloom.core.migrations.pg_sync`.
- **Breaking: the kernel names no driver. The composition supplies the default selection, and an app that selects nothing for a capability it needs is refused at startup with SANDLOOM-B037 in every environment** (idk-config-defaults, ADR-0016, spec 1 and 13). `sandloom.core.infra.config` no longer hard-codes `sqlalchemy`, `redis`, `celery` or `streams`; the composition passes them with `create_app(default_infra=...)` (new keyword; `sandloom_standard.DEFAULT_INFRA`, and the `DEFAULT_INFRA` that `sandloom new` writes into `<app>/__init__.py`), and `INFRA` still overrides it per instance. A `default` instance that nothing selects is refused with B037, which names the capability and what to install; the memory drivers are never an automatic fallback. `EVENT_BUS_BACKEND=auto` leaves the bus to the composition, and the revocation applier treats an unresolved `auto` as a shared bus (a service name is required). A named driver whose package is absent is refused with B037 and the install hint. **Upgrade:** an app that built its own `create_app(...)` with no `INFRA` now refuses at startup: pass `create_app(default_infra=...)` (copy `DEFAULT_INFRA` from `sandloom_standard`, or from the `__init__.py` of a freshly generated app) or set `INFRA`; name `EVENT_BUS_BACKEND=memory` in the development `.env` (the `sandloom new` scaffold does) instead of relying on `auto`; install `sandloom-redis` and `sandloom-celery` where the selection names them (`sandloom[standard]` installs both). A production `atomic_store.security` still comes from `INFRA`, never from a default.
- **Breaking: the Redis half of the test harness is `sandloom_redis.testing`; `flush_owned_redis` moves with it** (idk-pkg-redis-harness2, part B, ADR-0016). The `redis` harness family, the Redis URL and index isolation, the Redis ownership claim and the scan, prune and allocation of Redis indexes leave `sandloom.core.testing` (`redis_family`, `redis_isolation`, `redis_urls` and the Redis half of `ownership` and `resources` are gone) and `sandloom-redis` registers the family in `sandloom.testing` (the `sandloom` package no longer does; a stale install with both fails with "registered twice"). The family reaches the kernel through the new `sandloom.driverkit.testing_family` (the ownership check, the claim memory, the `Resource` verdict, the composition's default driver). Upgrade steps: `from sandloom.sdk.testing import flush_owned_redis` and `sandloom.core.testing.flush_owned_redis` become `from sandloom_redis.testing import flush_owned_redis` (no alias; `sandloom-redis` is installed with the Redis drivers); code that called `sandloom.core.testing.resources.scan_redis`, `prune_redis` or `allocate_worker_redis` imports them from `sandloom_redis.testing.resources`; `tools/checks/test_resources.py` lists Redis indexes only where `sandloom-redis` is installed and says so otherwise. The Redis tests moved to `packages/sandloom-redis/tests`, which the `redis-drivers` CI job runs.
- **Breaking: the `fast` extra of `sandloom` no longer installs `redis`; the hiredis parser is in the `redis` extra** (idk-pkg-redis-harness3, part C, ADR-0016). `fast` is `jsonschema-rs` only, so `pip install sandloom[fast]` brings no Redis client; `sandloom[redis]` (and so `standard` and `admin`) now installs `redis[hiredis]`. Upgrade steps: an install that relied on `sandloom[fast]` for the Redis client and hiredis adds `sandloom[redis]` (which also brings `sandloom-redis`).
- **Breaking for kernel code and tests: the `streams` event-bus driver and its Redis Streams transport moved into the `sandloom-redis` package; it answers `isolation_identity()`** (idk-pkg-redis-eventbus, ADR-0016, spec 7). The wheel `sandloom` no longer ships `sandloom.core.drivers.event_bus_driver` or `sandloom.core.drivers.redis_eventbus`; `sandloom-redis` ships them as `sandloom_redis.eventbus.driver` (entry point `eventbus.streams`, with `StreamsEventBusProvider`, `EventBusOptions` and `make_streams_driver`) and `sandloom_redis.eventbus.streams_transport`, `streams_transport_base`, `streams_consume` and `streams_groups`. The bus logic above the transport (`streams_bus`, `streams_dispatch`, `streams_inventory`, `streams_lease`, `pubsub_bus`) stays in `sandloom.core.eventing`. **Upgrade:** `pip install 'sandloom[redis]'` (or add `sandloom-redis`) where an app selects the `streams` event bus, which includes the default instance when `EVENT_BUS_BACKEND=streams`; change `from sandloom.core.drivers.event_bus_driver import X` to `from sandloom_redis.eventbus.driver import X` and `from sandloom.core.drivers.redis_eventbus.streams_transport import RedisStreamsTransport` to `from sandloom_redis.eventbus.streams_transport import RedisStreamsTransport`. Without the package an instance that selects `streams` is refused with SANDLOOM-B037 naming `sandloom_redis` and the install hint, never an `ImportError`. `StreamsEventBusProvider.isolation_identity()` returns `streams:<run_id>` (`INFO server` of the reached Redis, mapped like every transport call; the driver name leads, as the kit requires) where it returned `None`, which failed production attestation closed. The kernel imports `sandloom_redis` nowhere, and an architecture test refuses any kernel import of a driver package.
- **Breaking for kernel code and tests: the Redis `cache` driver moved into the `sandloom-redis` package; its `health()` probes scripting; `health_failure_details` is exported from `sandloom.driverkit`** (idk-pkg-redis-streams, ADR-0016, spec 3). The wheel `sandloom` no longer ships `sandloom.core.drivers.redis_cache`; `sandloom-redis` ships it as `sandloom_redis.cache` (entry point `cache.redis`, tier `beta`, with `RedisCacheProvider`, `RedisCacheOptions`, `configure_default_client`, `get_default_client`, `build_transport_client`, `get_default_transport_client` and `close_default_client`). **Upgrade:** `pip install 'sandloom[redis]'` (or add `sandloom-redis`) where an app selects a `redis` cache instance, which includes the `default` instance under the standard profiles; change `from sandloom.core.drivers.redis_cache import X` to `from sandloom_redis.cache import X`. Without the package a build that selects the `redis` cache is refused with SANDLOOM-B037 naming `sandloom_redis` and the install hint; the `streams` event bus driver imports the package too, so its row requires it. `health()` of the Redis cache now also runs a no-op script (`EVALSHA`, `NOSCRIPT` then loads it): a server that answers `PING` but refuses scripting (an ACL without `@scripting`, a proxy that blocks `EVALSHA`) reports `fail` with the error type, where it reported `ok` while `incr`, `windowed_counter` and the compare operations failed and rate limits failed open. `sandloom.driverkit.health_failure_details` is now a top-level name and left `sandloom.driverkit.eventbus_support` (change the import).
- **Breaking for kernel code and tests: the Celery task queue driver, its worker host and its broker probe moved into the new `sandloom-celery` package** (idk-pkg-celery-move, ADR-0016, spec 11). The wheel `sandloom` no longer ships `sandloom.core.drivers.celery_taskqueue`, `celery_worker` and `celery_broker_probe`; `sandloom-celery` (import package `sandloom_celery`, entry point `taskqueue.celery`, tier `beta`) ships them as `sandloom_celery.taskqueue`, `sandloom_celery.worker` and `sandloom_celery.broker_probe`, and `sandloom[celery]` and `sandloom[standard]` install it. **Upgrade:** `pip install 'sandloom[celery]'` (or add `sandloom-celery` beside `sandloom`) where an app selects the `celery` taskqueue driver, which includes the default taskqueue instance; change an import `from sandloom.core.drivers.celery_taskqueue import CeleryTaskQueueProvider` to `from sandloom_celery.taskqueue import CeleryTaskQueueProvider`, likewise `celery_worker` to `sandloom_celery.worker` and `celery_broker_probe` to `sandloom_celery.broker_probe`; point `celery -A sandloom.core.worker inspect|call|status` and Flower at `celery -A sandloom_celery.worker` (the importable app keeps its attributes `app`, `celery` and `celery_app`, and `celery -A sandloom_celery.worker worker|beat` still refuses to start). Without the package a kernel still boots on its default instances; an instance `INFRA` names with the `celery` driver is refused with SANDLOOM-B037 naming `sandloom_celery` and the install hint. An app from `sandloom new` lists `sandloom-celery` as a direct dependency only with a local checkout (`[tool.uv.sources]`); a published app gets it through `sandloom[celery]`. macOS: the host still refuses the `prefork` pool where billiard spawns; set the `celery` option `worker_pool` to `solo` or `threads` (package README).
- **Breaking for kernel code and tests: the Redis `atomic_store`, `lease` and `broadcast` drivers moved into the new `sandloom-redis` package** (idk-pkg-redis, ADR-0016, spec 11). The wheel `sandloom` no longer ships `sandloom.core.drivers.redis_atomic_store`, `redis_lease` and `redis_broadcast`; `sandloom-redis` (import package `sandloom_redis`, entry points `atomic_store.redis`, `lease.redis` and `broadcast.redis`, tier `beta`) ships them as `sandloom_redis.atomic_store`, `sandloom_redis.lease` and `sandloom_redis.broadcast`, and `sandloom[redis]` and `sandloom[standard]` install it. **Upgrade:** `pip install 'sandloom[redis]'` (or add `sandloom-redis` beside `sandloom`) where an app selects a `redis` atomic_store, lease or broadcast instance, which includes the defaults `INFRA.lease.beat` and the security store; change an import `from sandloom.core.drivers.redis_lease import RedisLeaseProvider` to `from sandloom_redis.lease import RedisLeaseProvider`, likewise for `redis_atomic_store` and `redis_broadcast`. `make_redis_lease_factory` and `make_redis_atomic_store_factory` are gone: the providers take the kernel's policy on `never_evicts_check=assume` as the constructor argument `assume_allowed`, and the registry's `build` passes it (`unverified_noeviction_allowed`, unchanged). Without the package a kernel still boots on its default instances; an instance `INFRA` names with a `redis` driver is refused with SANDLOOM-B037 naming `sandloom_redis` and the install hint. An app from `sandloom new` lists `sandloom-redis` as a direct dependency only with a local checkout (`[tool.uv.sources]`); a published app gets it through `sandloom[redis]`. The release plan refuses to publish a distribution that requires a `packages.json` sibling which is neither in the same release nor already on PyPI at its version.
- **Breaking for modules, driver packages and kernel code: the `cache` contract is major 2 and holds the operations of a module** (idk-cache-contract, spec 3). `sandloom.sdk.infra.Cache` drops `incr_window` (now `windowed_counter(key, previous_key, *, ttl_seconds)`, required, one round trip on Redis), `incr_many`, `set_nx_get` and `set_max`. `CacheProvider` also drops `set_subject_state` and `raw_client` and the helpers `portable_set_max`, `portable_set_subject_state`, `parse_plain_decimal`, `CacheContentionError` and `SET_MAX_MAX_ROUNDS`; revocation and blocks are on `atomic_store` since idk-atomic-adopt. `compare_and_set` and `compare_and_delete` raise `Unsupported("cas")` without the feature `cas` (they raised `NotImplementedError`). The Redis cache driver is `contract_version = 2`, maps its failures to `Unavailable`, `Timeout` and `PermissionDenied` (an `incr` of a stored non-integer to `InvalidArgument`), and has the non-portable `redis_client()` for its own tests in place of `raw_client()`. `CacheConformance` (`sandloom.driverkit.testing`) is delivered; the rate limiter no longer probes the cache with `getattr`, and identity's lockout bumps its two counters with two concurrent `incr` calls. Upgrade steps: [Upgrading a cache driver or a cache caller](https://sandloom.dev/docs/operate/upgrade/#upgrading-a-cache-driver-or-a-cache-caller-to-contract-major-2).
- **Breaking for driver packages and kernel code: the worker and the scheduler are the `taskqueue` driver's host, and `TaskQueueProvider.raw_backend()` is gone** (idk-worker-port, spec 8.2). `TaskQueueProvider` has the abstract `worker_host()`, which answers a `WorkerHost` (`run_worker`, `run_scheduler`, `check`) over a `WorkerBoot` the kernel implements (`boot`, `run`, `before_fork`, `on_process_start`, `on_process_stop`, `run_coroutine`); both are exported from `sandloom.driverkit` with `FencedLease` and `LeaseStore`. A host is not a capability: no `INFRA` entry, no major of its own. Celery's bootsteps, signals and scheduler (the former `sandloom.core.beat_lease`, `sandloom.core.worker` bootsteps, and the Celery hooks of `async_runner` and `gc_tuning`) moved into the Celery driver (`sandloom_celery.worker`, see the `sandloom-celery` entry above); the kernel imports no Celery (import-linter contract `kernel-never-imports-celery`) and `sandloom worker`, `sandloom beat` and `sandloom worker check` call the port. The scheduler runs only while it holds the lease the kernel resolved and passed in. Upgrade: `raw_backend()` has no replacement and no `native()` (a driver implements `worker_host()`), `celery -A sandloom.core.worker inspect|call` becomes `celery -A sandloom_celery.worker inspect|call` (the app is built from `INFRA`, boots no application), and the removed names are listed in [Upgrading a task queue driver or a Celery command](https://sandloom.dev/docs/operate/upgrade/#upgrading-a-task-queue-driver-or-a-celery-command-to-the-worker-host). Security: the Celery broker probe (`health()`) no longer names the broker in its details or errors (no host, no URL, no credential), and its error carries no chained cause that could print the URL (security review S7 of PR #200). Review of PR #211: the Celery CLI a worker or a beat runs no longer reads `APP`, `BROKER_URL`, `RESULT_BACKEND`, `LOADER`, `CONFIG_MODULE` or the `CELERY_*` broker, backend, loader and config names from the environment, and gets the host app's own broker explicitly (an instance with its own `broker` keeps it, and its beat lease scope matches); a beat on another app exits 1 instead of scheduling without the lease; `celery -A sandloom_celery.worker worker|beat` exits 1 and names `sandloom worker` / `sandloom beat` (the importable app registers no task).
- **Breaking for driver packages and kernel code: the `eventbus` contract is major 2, with a typed durable transport and a new feature vocabulary** (idk-eventbus-contract, spec 7). `streams` and every external driver is an `EventTransportProvider` (`sandloom.driverkit`: publish and `publish_many`, groups, `ack`/`ack_many`, `dead_letter`, `never_dead_letter`, group ownership, `retention()`, DLQ, inspection and inventory operations with the value types `Delivery`, `GroupOwner`, `Retention`, `DeadLetter`, `GroupInfo`, `StreamInfo`, `ConsumerInfo`); `memory` and `redis` are the kernel's own `VolatileBusProvider`, not exported. The features `publish`, `subscribe`, `volatile`, `at_least_once` and `consumer_groups` are removed with no alias (loading one is refused and names `durable` or the dropped feature); `shared`, `blocking_consume`, `group_start_id`, `lease_renewal`, `dlq_ops`, `inspection` and `inventory` are new. `GroupOwnershipError` is now `GroupOwnedElsewhere`, `TransportBatchError` is `PartialPublish`, and `MessageTransport`, `TransportCapability` and `probe_transport_capabilities` are gone. `EventTransportProvider` is an abstract base class: every required operation (publish, `publish_many`, groups, `ack`/`ack_many`, `dead_letter`, `never_dead_letter`, group ownership, `retention()`) is abstract, so a driver missing one fails at instantiation instead of inheriting a body that returns `None`; the operations behind a feature (`lease_renewal`, `dlq_ops`, `inspection`, `inventory`) raise `Unsupported(feature)` until the driver overrides them. See [Upgrading an event bus driver](https://sandloom.dev/docs/operate/upgrade/#upgrading-an-event-bus-driver-to-contract-major-2).
- **Breaking: revocation marks, user blocks, RPC nonces, the idempotency guard and enqueue dedupe moved from the cache onto the `atomic_store` instances `INFRA.atomic_store.security` and `INFRA.atomic_store.idempotency`; `SECURITY_CACHE_INSTANCE` and `IDEMPOTENCY_CACHE_INSTANCE` are removed** (idk-atomic-adopt, spec 4 and 12). The kernel resolves `access.atomic_store("security" | "idempotency")` (an absent `idempotency` instance is the `security` one), every write is the port's own atomic operation (`set_subject_state`, `add_or_get` in one round trip for the guard reservation, `compare_and_set`, `compare_and_delete`), and `access.security_cache()` / `idempotency_cache()` (and their `_name` helpers) are gone. A leftover `SECURITY_CACHE_INSTANCE` or `IDEMPOTENCY_CACHE_INSTANCE` fails startup (`config/tiers.py` `REMOVED`). **Upgrade:** delete both settings and move the `INFRA["cache"]` entry each named to `INFRA["atomic_store"]["security"]` / `["idempotency"]` (same URL, on a Redis that never evicts). In production an absent `INFRA.atomic_store.security` is refused by `multi_tenant_strict` and the instance is never built from the cache's options or from `memory`; development and tests build `security` on the cache's Redis. The strict profile attests each instance through `isolation_identity()` (a `None` or raising identity fails) and requires `never_evicts` and `shared`, no longer `INFO server` through the cache. The page-level alert `SandloomSecurityCacheErrors` is now `SandloomSecurityStoreErrors`, on the new `sandloom_atomic_store_operation_errors_total{instance,operation}`. Test seams: `use_security_cache` is now `use_security_store` and takes the new `InMemoryAtomicStore` (`sandloom.sdk.testing`).
- **Breaking for driver packages and kernel code: the `database` contract is major 2, its stores take a `UnitSession`, and `execution_adapter()` became `planner_adapter()`** (idk-db-provider, spec 11). `OutboxStore`, `AuditStore`, `CommandLogStore` and `RequestLogStore` take `session: UnitSession` (a kernel Protocol of a unit's session, `sandloom.core.infra.ports.database.UnitSession`, exported by `sandloom.driverkit`) where they took `Any`; `DatabaseProvider.has_pending_changes(session: UnitSession)`, `ensure_model_schema(metadata: MetaData | None, *, recreate)` and `OutboxHandle.raw: object | None` are typed. `DatabaseProvider.execution_adapter()` is replaced, with no alias, by the declared `planner_adapter(*, contract=False) -> ExecutionAdapter | None` (default `None`: no declared operations; `contract=True`: the adapter on the contract pool), and `DatabaseProvider.session_factory` (default `None`) is a declared member, the raw-session factory `get_db` uses. `CapabilitySpec` for `database` has `major=2`. **Upgrade a database driver:** set `contract_version = 2`, annotate the session parameters of your stores and `has_pending_changes` with `UnitSession` (your store may still narrow it), and rename `execution_adapter` to `planner_adapter(self, *, contract=False)` when the planner should run declared operations on your database, and expose `session_factory` if raw sessions make sense for it. `DatabaseProviderConformance` (`sandloom.driverkit.testing`) checks a database driver; run it with your driver on SQLite and PostgreSQL as `sandloom/core/tests/test_database_provider_kit.py` does.
- **Breaking: drivers have a tier, and an experimental driver needs the accepted risk `experimental_driver` in production** (idk-tiers, spec 2.5, SANDLOOM-B023). `DriverRegistration` carries `tier` (`experimental`, `beta`, `stable`); `register_driver(..., tier=)` sets it (default `experimental`), and an entry-point driver states it with the class attribute `InfraProvider.tier` (default `experimental`), which the registry copies at load (another value: SANDLOOM-B022). `sandloom doctor` (`driver=<name> tier=<tier>`) and `/diagnostics/infra` (`infra.instances.<capability>.<name>.tier`, `infra.driver_tiers`) show it. In production an experimental driver is refused, at boot and again when a provider is built (a driver registered or an instance configured after startup), unless `SANDLOOM_ACCEPTED_RISKS` lists `experimental_driver` (the id joins the registered risks, so the pinned list grows to thirteen); a beta one logs one startup warning, a stable one is silent. The built-in drivers are `beta`, `smtp` included, so `NOTIFIER_BACKEND=smtp` starts in production without the risk. The risk covers every experimental driver, an entry-point driver that declares no `tier` included: accept it only while no other experimental driver is selected, and prefer picking a beta driver. A `development_only` driver is refused in production (SANDLOOM-B022) whatever its tier or accepted risks, a `default` instance synthesized from the flat settings (for example a stable development-only driver chosen by them) included, which now stops the boot with B022 where it used to start. The `sandloom-s3` driver declares `tier = "beta"`, so `STORAGE_TYPE=s3` starts in production without the risk.
- **Breaking: `sandloom worker`, `sandloom beat` and `sandloom worker check` replace `celery -A sandloom.core.worker worker|beat` and `python -m sandloom.core.worker healthcheck`** (idk-worker-cli). The old commands are gone, with no alias: `sandloom.core.worker.main` no longer exists, and `python -m sandloom.core.worker` (the old probe included) now exits non-zero with a message naming `sandloom worker`, `sandloom beat` and `sandloom worker check`, so an old healthcheck fails instead of passing. `sandloom worker [--queues Q,Q] [--concurrency N] [--loglevel L]` runs the worker, `sandloom beat [--loglevel L] [--schedule PATH]` the scheduler (one per broker and module set, behind the fenced lease as before), and `sandloom worker check [--timeout SECONDS]` exits 0 while the worker heartbeat is younger than `--timeout` (default 60) and 1 otherwise; it boots nothing. **Upgrade:** in your compose files, Kubernetes manifests and process managers, replace `["celery", "-A", "sandloom.core.worker", "worker", ...]` with `["sandloom", "worker", ...]`, the `beat` command with `["sandloom", "beat", ...]` (keep `--loglevel` and `--schedule`), and the healthcheck `["CMD", "python", "-m", "sandloom.core.worker", "healthcheck"]` with `["CMD", "sandloom", "worker", "check"]`. Other Celery flags (`-P`, `-n`, `-B`) are no longer passed through; use `celery -A sandloom_celery.worker call|inspect|status` for operator commands. `sandloom worker` and `sandloom beat` exit with the exit code of the process, non-zero when the worker dies, and `--timeout` takes a finite number of at most 86400 seconds. A profile still holding the old argv (`celery -A sandloom.core.worker ...`, `python -m sandloom.core.worker`) fails T010 and T014 with the replacement named, whether or not its modules have periodic tasks; `sandloom worker check` does not count as a worker.
- **Breaking: one error hierarchy for capability operations, and the `objectstore` errors replaced** (idk-foundation, ADR-0016). `sandloom.sdk.infra` and `sandloom.driverkit` export `InfraError` and its subclasses `NotFound`, `AlreadyExists`, `InvalidArgument`, `TooLarge`, `PermissionDenied`, `Unavailable`, `Timeout` (both `retryable`) and `Unsupported(feature)`. None of them is also a built-in exception. `objectstore.get` of a missing key raises `NotFound`, no longer `FileNotFoundError`; a bad key raises `InvalidArgument` and a size over a limit `TooLarge`. `InvalidObjectKeyError`, `UploadTooLargeError` and `ObjectTooLargeError` are removed from `sandloom.driverkit` with no alias, and `url()` on a store without `presigned_get` raises `Unsupported("presigned_get")` (the local store raised `FeatureUnsupportedError`). The `smtp` notifier raises `Unsupported` for a channel other than email (was `ValueError`) and maps SMTP failures to `PermissionDenied`, `InvalidArgument`, `Timeout` or `Unavailable`. Upgrade: catch `NotFound` where you caught `FileNotFoundError` from `objectstore().get(...)`, `InvalidArgument` / `TooLarge` where you caught the removed classes or `ValueError`, and import them from `sandloom.sdk.infra`. `FeatureUnsupportedError` stays the load-time refusal of a module that requires a feature (SANDLOOM-B033, B037).
- **Breaking for driver packages: `contract_version` is the integer major of the capability, and built-in drivers are checked like external ones** (idk-foundation). The `objectstore` and `notification` driver contracts are major 2 (their error obligations changed; the module-facing version stays `v1`). A driver whose `contract_version` is a string (`"v1"`) or another major is refused at load (SANDLOOM-B022). Upgrade a driver: set `contract_version = 2` for `objectstore` / `notification` (1 for the others), raise only the errors above, and install `sandloom-s3` from this release (it maps S3 errors to them; an older one is refused instead of raising `FileNotFoundError`).
- **Breaking for driver code: features are declared once, on the provider class.** `InfraRegistry.register_driver` takes the provider class (or a lazy `"module:Class"` target) and reads `supported_features` / `features_for(options)`, `options_schema` and `contract_version` from it; its `instance_features=` argument and `DriverRegistration.instance_features` are removed (a plain factory still passes `features=`). A built-in driver no longer overrides `features()`. `CapabilitySpec` gains `feature_kinds` (each feature is a `behaviour` or a `guarantee`) and `major`; `InfraProvider` gains `performance_hints`, `development_only` (refused in production with no accepted risk, SANDLOOM-B022), `test_isolation(options, worker_id)` and `isolation_identity()`. The `cache` features `get_many`, `set_many`, `incr_window`, `incr_many`, `set_nx_get`, `set_max` and `subject_state` were required operations or speed claims: they are no longer features (a requirement naming one is refused as unknown) and the Redis driver states them in `performance_hints`. The registry's own `InfraError` (configuration problems) is renamed `InfraRegistryError`.
- **Breaking: modules cannot reach the kernel-facing capabilities** (idk-foundation review, SANDLOOM-B041). `CapabilitySpec` gains `kernel_only`, set for `atomic_store`, `lease` and `broadcast`; a `CapabilityRef`, `Capability(...)` dependency, `get_core().capability(...)` or module `CapabilityRequirement` naming one is refused (`KernelOnlyCapabilityRefused`), the requirement when the module loads. Upgrade: use the module-facing API built on them (`cache`, `idempotency_guard`, events through the outbox).
- **Breaking for driver packages: a driver's features are capped by its declaration.** The registry and `InfraProvider.features()` read `features_for(options)` within `supported_features`, so a driver whose `features_for` answers more no longer claims it. Upgrade: list every feature `features_for` can answer in `supported_features`.
- **Breaking for driver packages: `ObjectContent` no longer accepts a reader whose `read()` takes no size.** `put` reads `read(size)` until `b""`, and `ObjectStoreConformance` drops its legacy-reader check. Upgrade: give the reader's `read` a `size` parameter (`async def read(self, size: int = -1) -> bytes`); Starlette's `UploadFile` already has one.
- **Breaking for driver packages: every conformance kit runs one harness, and `ObjectStoreConformance` takes `make_provider`** (idk-kit-harness, ADR-0016 rule 6). A kit is a pytest class whose `make_provider` fixture returns an unopened provider; before the capability's own tests it checks the lifecycle (open, close twice), the integer `contract_version`, the declared features, `performance_hints`, `development_only`, a bounded and redacted `health()`, `isolation_identity()` (equal for two providers from the same options, `<driver>:`-prefixed, never `None`), that a declared behaviour feature works and an undeclared one raises `Unsupported(feature)`, and, with the optional `make_failing_provider`, that a failing backend raises only `InfraError` subclasses and leaks no secret through `health()`. `NotifierConformance` adds a `dedupe_key` check, and its contract checks moved to the harness (`test_harness_*`). `sandloom.driverkit.testing` stays the only import path and resolves each kit lazily from its file in `sandloom.driverkit.kits`. The `log` notifier, the `local` object store and `sandloom-s3` implement `isolation_identity()`, and the `local` store's failed health no longer carries its path. Upgrade: rename the `store` fixture of an `ObjectStoreConformance` subclass to `make_provider` returning a builder of an unopened provider (`lambda: MyStore(name=..., driver=..., options=...)`); implement `isolation_identity()` on your provider; raise `Unsupported(channel)` from `send` for a channel you do not declare; set `upload_limit_bytes` / `read_limit_bytes` and override `read_metadata` where they apply.
- **Breaking: enqueue dedupe moved from the Celery driver into the kernel's taskqueue layer** (idk-driver-deps, spec 8.2, G-TASK-03 unchanged). `sandloom.sdk.infra.taskqueue()`, `sandloom.core.di.taskqueue()` and `CoreRuntime.taskqueue()` return the kernel layer, which reserves the job id and has the driver publish under it; the driver only publishes. A driver error that means nothing was published (`InvalidArgument`, `TooLarge`) releases the reservation, anything else keeps the key pending (503 `task_enqueue_uncertain`). Upgrade: an enqueue whose payload cannot be encoded, or whose task the broker does not know, now raises `sandloom.sdk.infra.InvalidArgument` (it was kombu's `EncodeError` / Celery's `NotRegistered`; the original is its `__cause__`), and a keyed payload without a canonical form is refused with `InvalidArgument` before anything is reserved. An `idempotency_key` passed to the driver itself (`CoreFacade.taskqueue()`, `capability("taskqueue")`) is refused with `InvalidArgument` instead of being deduplicated: enqueue through `taskqueue()`. A keyed enqueue on an instance without the `idempotency_key` feature is refused with `Unsupported` before anything is reserved. Every enqueue checks before reserving or publishing: a task name that is not a non-empty string and a `delay_seconds` that is not an `int` from 0 to 2592000 (30 days) raise `InvalidArgument`, and a delay on an instance without the `delay` feature raises `Unsupported` (before, a bad delay surfaced as Celery's `TypeError` / `OverflowError` and left the key pending). A broker failure of the `celery` driver raises `Unavailable` (`Timeout` for a timeout) instead of kombu's or the client's error (the original is its `__cause__`); the key stays pending either way.
- **Breaking for kernel-internal callers: the built-in `redis` cache, `redis` / `streams` event bus and `celery` task-queue drivers read their instance options, not the settings** (idk-driver-deps, ADR-0016). `INFRA` sets the client bounds per instance: `socket_timeout_seconds`, `socket_connect_timeout_seconds`, `health_check_interval_seconds`, `max_connections`, `pool_timeout_seconds`, `retry_attempts` on a `redis` cache, the connect timeout and health-check interval on a `redis` / `streams` bus (the flat settings are gone). Behaviour change: the `default` cache instance always uses the process-wide default client, built from its options (before, only when its URL equalled `CACHE_URL`; a `default` instance with another URL built a client of its own). Upgrade for code calling the driver modules directly: `make_event_bus_drivers(registry, volatile_allowed=...)` takes the kernel's policy (`sandloom.core.drivers.bootstrap.volatile_event_bus_allowed`, which reads the settings `build_infra_registry` was given), `redis_cache.build_transport_client` takes the bounds as keywords, `celery_taskqueue.get_default_app(broker, backend)` takes the URLs, and a provider built by hand passes `url` / `broker` in its options.
- **Breaking for kernel-internal callers: contract-cache invalidation and the volatile `redis` event bus run on the `broadcast` capability, not on `cache.raw_client()` and a Redis client** (idk-broadcast, spec section 6). Drivers `redis` (`pattern_subscribe`, `shared`; options `url`, `prefix`, `max_payload_bytes`, client bounds) and `memory` (`pattern_subscribe`, development only; options `namespace`, `buffer_messages`) ship, and `BroadcastConformance` is exported from `sandloom.driverkit.testing`. A live subscription delivers every message published to its channels or its iterator raises `Unavailable` (a lost connection, a full buffer); it never skips one or reconnects behind an open iterator. The kernel adds a synthesized `broadcast` `default` instance (driver `redis`, with the `url` `INFRA` states), opened only when the shadow or the volatile bus uses it. `RedisEventBus` takes a `broadcast` instance and serves each bus channel with its own subscription, so a channel added later opens no gap on the others; it no longer takes a Redis client. Upgrade: construct `RedisEventBus(schema_registry, broadcast=...)`, or leave it to the eventbus driver.
- **Breaking: the volatile `redis` eventbus takes its Redis from a `broadcast` instance, and broadcast channels are namespaced by database index** (idk-broadcastb, review of idk-broadcast). The `redis` eventbus option `broadcast` names the instance (default `default`); the bus publishes, subscribes and probes health through it, so its Redis, TLS, credentials and network are that instance's, and `aopen` refuses an instance without `pattern_subscribe`. A `url` on a `redis` eventbus is now refused at startup (it used to be dropped, and the events went to the cache Redis). The `broadcast` `default` instance states its own `url` like every Redis instance. The `redis` broadcast driver puts every channel under `db<N>:` of its URL's database index when no `prefix` is given, so apps that share one Redis server by database index no longer see each other's bus events and shadow invalidations (an explicit `prefix`, `""` included, overrides), a subscription pings its connection every `health_check_interval_seconds` and raises `Unavailable` when no pong comes within `socket_timeout_seconds` (a half-open socket no longer hangs silently), and `max_payload_bytes` defaults to 1 MiB (raise it together with Redis `client-output-buffer-limit pubsub`, 32mb by default). `RedisEventBus` no longer accepts `client_factory`. Upgrade: replace `{"eventbus": {"x": {"driver": "redis", "url": U}}}` with `{"broadcast": {"x": {"driver": "redis", "url": U}}, "eventbus": {"x": {"driver": "redis", "broadcast": "x"}}}`; drop `client_factory=` from `RedisEventBus(...)`; a deployment that already published on a fixed channel namespace over one shared Redis database index sets `prefix` to keep it.
- **Breaking: the beat lease and the saga sweep are held in the `lease` instance `INFRA.lease.beat`, and `BEAT_LEASE_CACHE_INSTANCE` is removed** (idk-lease, spec 5). **Upgrade:** delete `BEAT_LEASE_CACHE_INSTANCE` from the environment (a leftover one fails startup). **Stop every old beat before you start a new one:** the lease key changed (`sandloom:beat:lease:<scope>` became `sandloom:lease:{<name>}:lease`) and its fence restarts at 1, so an old and a new beat on one broker do not see each other's lease and both schedule during a rolling upgrade. The default instance is a `redis` lease on the url `INFRA` states, and that Redis must run `maxmemory-policy noeviction` (the fence counter must not be evicted; the driver refuses another policy). `INFRA={"lease": {"beat": {"driver": "database", "url": "postgresql+asyncpg://..."}}}` keeps the lease in the table `infra_lease` of a database that carries the core chain (migration `0014_infra_lease`; run `sandloom migrate upgrade-all --apply`); the options sit next to `driver`, not under an `options` key. A server that refuses `CONFIG GET maxmemory-policy` needs `"never_evicts_check": "assume"` next to `driver` (the same option as the `atomic_store` driver), and production accepts that only with the accepted risk `unverified_noeviction` (one risk for both drivers); without it the lease driver refuses to open with `PermissionDenied`, and a readable policy that evicts is `InvalidArgument` in either mode. In production the lease driver must be shared between processes (`memory` is refused, and so is a SQLite `database` lease: only PostgreSQL declares `shared`; beat refuses to start on a lease that is not shared). A process that hosts sagas opens and probes `lease.beat` like a kernel instance: a refusing backend fails startup in production with its own message (and `/ready` elsewhere) instead of leaving the saga sweep on standby; beat exits on a refusal the same way.
- **Breaking for kernel-internal callers: `sandloom.core.beat_lease` is split.** `FencedLease`, `periodic_needs`, `read_beat_lease`, `beat_lease_holder`, `beat_scope` and `lease_scope` moved to `sandloom.core.infra.fenced_lease`, and `FencedLease` takes a lease store and a lease name instead of a cache and a key. `BeatLease` (now a facade that holds a `FencedLease`, no longer a subclass of it), `LeasedScheduler` and `install_beat_lease` stay in `sandloom.core.beat_lease` for the Celery package; the store resolution, the production `shared` check and the lease name moved to `fenced_lease.resolve_beat_lease`, and `BeatLeaseUnavailableError` is now `fenced_lease.LeaseNotSharedError`. `sandloom doctor` and `/diagnostics/core` show the beat as `<fence>:<host>:<pid>`.
- **Breaking for driver packages: the private `lock` capability (`LockProvider`, `LOCK_CAPABILITY`) is removed.** It had no driver and no user; the kernel-facing `lease` replaces it.
- **Breaking: Sandloom's own task API replaces Celery's in `sandloom.sdk.tasks`** (idk-task-api, spec 8.1). `@task` (a sync or `async def` module-level function taking one pydantic model or nothing; the name stays `<module>.<function>`, a duplicate is refused at load; `at_least_once=True` replaces `acks_late=True, reject_on_worker_lost=True` and needs the driver feature `redelivery`) and `@periodic(cron=, id=)` (five fields, UTC; `PeriodicTask.max_interval`) replace `shared_task`, the `cron` helper, `TaskQueueNotInstalled` and the beat hook `setup_periodic_tasks(sender)`. A task is called inline as written, or `await task.enqueue(payload, delay=timedelta, idempotency_key=)`; `delay`, `s`, `si` and `apply_async` are gone. `task` of a function without a parameter is typed `PayloadlessTask`. Upgrade: replace `@shared_task(name=..., acks_late=True, reject_on_worker_lost=True)` with `@task(at_least_once=True)` (drop `name=`: it must equal `<module>.<function>`), a `setup_periodic_tasks` schedule with `@periodic(cron="...", id="<module>.<job>")` on a function without arguments (300 s is `*/5 * * * *`, 3600 s `0 * * * *`, 86400 s `0 3 * * *`: a fixed slot, not "24 h after the scheduler started"), a Celery `crontab` with its five-field string, and `task.delay(...)` with `await task.enqueue(Model(...))`. Billing's reconciler and identity's token cleanups moved to `@periodic`; `RECONCILE_INTERVAL_SECONDS` is gone (the `billing_reconciler` health check derives its tolerance from `reconcile_operation_intents.max_interval`), billing now needs the taskqueue features `periodic` and `redelivery`, and identity's cleanup tasks no longer return a result dict.
- **Breaking for driver packages and kernel callers: `taskqueue` is major 2** (idk-task-api, spec 8.2). `TaskQueueProvider.send(task, payload: bytes, *, task_id, delay=None, at_least_once=False, queue="default")` replaces `enqueue` (`queue` is the queue the task declares: the kernel passes it on every enqueue, so an enqueue from a process that never booted the worker table, such as the API process, lands in `@task(queue="slow")`'s queue and no longer in the default one; the `celery` driver routes by it, and a driver must send to it); the provider no longer subclasses the module `TaskQueue`, whose `enqueue` takes `delay: timedelta` instead of `delay_seconds`. The features are `delay`, `periodic` and `redelivery`: `idempotency_key` stops being a feature (the kernel layer serves it on every driver through the `idempotency` `atomic_store`, failing closed without one), so a module requirement or a driver declaring it is refused (drop it). `TaskSpec`, `PeriodicSpec` and `TaskTable` describe the declarations the driver's host runs. A driver states `contract_version = 2`. `enqueue_task` now validates and serialises the payload, checks the task name against the declarations and the `delay` feature before it reserves a dedupe key, and always chooses the task id; its dedupe namespace follows the driver's `isolation_identity()` (the `celery` driver names its broker without credentials). The `celery` driver implements `send`; `TaskQueueConformance` (`sandloom.driverkit.testing`) checks the send groups.

### Security

- **A synthesized instance on the cache's Redis database is a WARNING in production** (idk-flat-urls-z). `InfraProvider.implicit` is `True` only in development: the registry reports no instance as kernel-synthesized in production, so a `lease` or `atomic_store` that shares the cache's database logs the WARNING, not the INFO of a development start.
- **`redis_endpoint` never echoes a password split by `?` or `#`** (idk-flat-urls-z). A url whose path, query or fragment holds an `@` (an unencoded `?` or `#` in the password) gives `None`, so no part of the credential reaches a log line, and a database path of thousands of digits gives `None` instead of raising at startup.

### Added

- **`LeaseConformance.pass_time`** (ci-dedup-2b). The lease conformance kit takes its TTL waits from an overridable `async def pass_time(self, seconds)`. The default is `asyncio.sleep`, so every existing driver suite behaves as before (Redis and the database drivers keep their backend's real clock); a driver with a clock of its own overrides it to advance that clock instead of waiting.
- **`sandloom.driverkit.process_config.process_instance(capability, name="default")`** (idk-flat-urls-c). A driver package imports only `sandloom.driverkit` and so cannot read `Settings`; a process that boots no application (the Celery driver's importable app) reads an instance's options through this function. It returns the instance as the application resolves it (`Settings`, the composition's selection, `INFRA` over it, the options each installed driver still takes from a flat setting) as an `InstanceConfig` copy, or `None` when the configuration declares none. It answers for the `taskqueue` capability only (the one a process that boots no application configures, as `sandloom worker check` does); any other capability raises `ValueError`, and no other capability's driver is imported, so a broken database or event bus driver cannot break `celery inspect`.
- **`sandloom.driverkit.shared_endpoints` and `InfraProvider.implicit`** (idk-flat-urls-no-follows). A driver package imports no other driver package, so the startup warning for a persistent instance on the cache's Redis database meets in driverkit: `register`, `unregister`, `reset`, `redis_endpoint` and `Role`. `InfraProvider.implicit` is `True` on a provider built for a `default` instance the kernel synthesized (the registry sets it after the build), so a driver words its message by whether anybody chose the instance. Both are additive.
- **`InfraProvider.url_option` names the option holding a driver's server url** (idk-flat-urls-z). `sandloom dev up` reads it from the installed drivers (`declared_url_options`) to write a url into the checkout's `INFRA` for each instance on a driver that connects by url, so the kernel keeps no table of driver names: its `_URL_OPTION` table and the ratchet test that guarded it are deleted. The Redis cache, broadcast, lease, atomic store and streams drivers set `"url"`, the Celery driver `"broker"`. A driver package that connects by url sets it on its provider class.

### Changed

- **Review round of the flat-url move: the plan says when a driver failed to load, an override names where it was written** (idk-config-flat-urls, review round 2). `sandloom backup plan` no longer stops with a traceback when an installed driver package fails to import or publishes a driver twice: `filled_infra_config` now answers `FilledInfraConfig(config, unfilled)` (the configuration unfilled, plus the reason), and the plan adds a `warning` item saying the Redis endpoints may be missing and why; any other error still raises. A configuration override whose value came from the composition's `DEFAULT_INFRA` (not from `INFRA`) is labelled `notification.<instance>.use_tls (composition DEFAULT_INFRA)` in the startup log, `/diagnostics/core`, `sandloom doctor` and the `sandloom_config_override_active` metric, not `INFRA.notification.<instance>.use_tls`; an `INFRA`-stated one keeps its label. Upgrade: a dashboard or alert that matched the `INFRA.notification.<instance>.use_tls` label of a composition-supplied value matches the new label; nothing else.
- **Review fixes of the flat-url move: the backup plan lists the flat Redis targets, a strict profile refuses SMTP without TLS, a missing driver package is named** (idk-config-flat-urls, review batch 4). `sandloom backup plan` reads the configuration with each driver's fill applied (`sandloom.core.infra.tool_infra.filled_infra_config`), so the Redis instances and the broker of `INFRA` are listed (a plan since the move had silently lost them). An explicit `config` is filled for every driver alike only with `fill_from_settings=True`, and `build_infra_registry(config={})` builds an empty configuration as given. `SettingsFill` refuses a setting name it does not accept when built. `sandloom outbox purge` and the inbox-window check say why a stream retention cannot be read (`configured_stream_retention` answers `seconds` and a `reason`): a `streams` bus whose `sandloom-redis` is not installed in that process names the package and `pip install sandloom-redis`, and a driver package that fails to import is a reason, not a traceback out of `check`, `doctor` or purge. `notification.use_tls` is read from the resolved selection (the composition's `DEFAULT_INFRA` and `INFRA`), and under `PRODUCTION_PROFILE=multi_tenant_strict` in production `use_tls: false` refuses the start (no accepted risk admits it). Upgrade: a strict production deployment that sets `use_tls: false` removes it or sets it true; a caller of `configured_stream_retention_seconds` keeps it (it answers the `seconds`), and one that wants the cause calls `configured_stream_retention`.
- **The kernel ratchets are exact: a stale allowlist entry fails, and the package check proves the kernel wheel backend-free** (idk-ratchets-close, ADR-0016). The allowlists of the kernel-backend-import, driver-import, raw-provider-probe, backend-construction and dialect tests list only sites that stay, each with its reason (`reason`, not `removed_by`); a listed site that is gone fails the test. `psycopg2` is named through `sandloom.core.migrations.pg_sync` everywhere, and the backend-construction test resolves that name to the SDK. `tools/packaging/check_package_distributions.py` fails a kernel wheel that imports `redis`, `aioredis`, `celery` or `kombu` (the one guarded import of `sandloom dev` apart), carries a Redis wire command or Lua call, or requires `asyncpg`, a Redis client or a driver package as a base dependency (`asyncpg` is the `postgres` extra). No user-visible change.
- **Review fixes of the driver-options move: no secret in the refusal, SMTP TLS off is reported again, the TLS default is the driver's, one precedence for the composition selection** (idk-config-options, review batch 3). A removed setting that fails startup names the setting and echoes its value only when it is a boolean spelling (`SMTP_USE_TLS=false`); a credential (`SMTP_PASSWORD`, `S3_SECRET_ACCESS_KEY`, ...) no longer lands in startup logs, crash output or Sentry. `notification.use_tls` is a semantic setting again, an `INFRA` instance option like `database.tenant_rls`: `use_tls: false` on an smtp instance is a WARNING at every production start and is listed by `/diagnostics/core`, `sandloom doctor` and `sandloom_config_override_active` (an instance that omits it runs with TLS on and reports nothing). The smtp driver defaults `use_tls` to true itself (`NotifierOptions.use_tls: bool = True`; null is not off), so a provider built from its own options (`from_config`, `override_instance`) never sends in clear by omission, and `load_infra_config` no longer fills the option into an smtp instance. The composition selection has one documented precedence, the first set wins: the `default_infra` of the latest `create_app`, then a pin set with `use_default_infra`, then the root's `DEFAULT_INFRA`. Upgrade: code that read `options["use_tls"]` of a loaded smtp instance reads `options.get("use_tls") is not False`; nothing else.
- **Low review findings, batch 1** (low-batch-1). `from_config` of the `sqlalchemy` database, `local` object store, `log` and `smtp` notifier, Redis `cache` and Celery task queue drivers builds `cls` (a subclass gets itself back, as `StreamsEventBusProvider` does) instead of a `cast` of the base class; the driver factories keep their signatures. The outbox relay reads `MISCONF`, `NOREPLICAS`, `MOVED`, `ASK` and `UNBLOCKED` Redis replies as a broker outage (they no longer burn an event's attempts), as the Redis drivers already map them to `Unavailable`. The broadcast event bus logs a failed publish, delivery or callback by the error type and the channel, with no traceback: a driver's error text names the host, the port and can carry the payload.
- **Low review findings, batch 3** (idk-low-batch-3). A blank `EVENT_BUS_BACKEND` (compose `${EVENT_BUS_BACKEND:-}`) is unset, not a literal error; the deploy profile check accepts an unset or `streams` bus and no longer names `auto`.
- **Low review findings, batch 2** (low-batch-2). The broadcast event bus logs a lost subscription by the error type (it logged the traceback, with the driver's error text), and a failed subscriber callback with its full traceback again: a callback is application code, and the traceback is what finds its bug (batch 1 had cut it). The outbox relay's "broker unavailable" warning names a cluster redirect: when the reply is `MOVED` or `ASK` it says "cluster redirect: is the client cluster-aware?" after the error class (never the `host:port`), so a plain client pointed at a Redis Cluster is visible. `benchmarks` pins `dnspython` 2.9.2 (DoS fix). No upgrade steps.
- **The harness refuses a Redis client without a harness family in every suite, and a family registered twice** (idk-pkg-redis-harness review fixes). The `sandloom.core.testing.plugin` pytest plugin now runs `require_for_installed` in `pytest_configure`, so a downstream project with the `redis` client and no `redis` family in `sandloom.testing` stops with `HarnessFamilyError` instead of letting xdist workers share one Redis (the framework's own `conftest.py` keeps its call). Two registrations of one family name in the group raise `HarnessFamilyError` naming both distributions, before either loads.
- **`create_app` sets the driver selection of its own app on every call, and the packages' entry points are tested in their own lanes** (idk-config-defaults review fixes M1 to M4). The selection of the composition lives on the process, and `create_app` set it only when `default_infra` was given, so a second `create_app()` in one process silently inherited the first one's drivers. A `create_app` that passes none now drops the selection an earlier `create_app` set (`sandloom.core.infra.config.forget_app_default_infra`; `use_default_infra(..., from_app=True)` marks it), and the app adopts the selection its composition root's package exports (`DEFAULT_INFRA`), or none, which startup refuses with SANDLOOM-B037. A process that builds one app is unchanged. Each package's entry-point test loads every `sandloom.drivers` entry point of its wheel and builds a production registry on each driver without the `experimental_driver` risk, in the `redis-drivers` and `celery-drivers` jobs. No upgrade steps.
- The `eventbus.streams` driver declares `tier = "beta"` (an entry-point driver states its tier on the class; undeclared it read as `experimental`, which production refused with SANDLOOM-B023 on the standard composition). The test harness takes `EVENT_BUS_BACKEND=auto` as the standard composition's `streams` in every environment, not `memory` outside production, when it moves the url of a default bus that `INFRA` names without a driver.
- **The test harness reaches Redis through harness families loaded from the entry-point group `sandloom.testing`** (idk-pkg-redis-harness, part A, ADR-0016). `sandloom.core.testing.families` defines the `HarnessFamily` hooks (`rewrite_worker`, `claim`, `slot_bases`, `release_slot_bases`, `allocate_workers`, `cap_workers`, `flush_owned`) that the xdist worker rewrite, the ownership claim, the test-run slots, the controller's session checks and the `sandloom_cache` fixture call; a process with no family is the DB-only harness. The Redis family is `sandloom_redis.testing` (next entry). There is no `pytest11` entry point. The framework's own `conftest.py` and `tools/ci/no_batteries.py` refuse a process that has the `redis` client but no `redis` family (`require_for_installed`), so parallel workers never share one Redis silently. Upgrade steps for code that read the old names: `Slot.claimed_redis` is `Slot.claimed_urls`, `session_checks.allocate_worker_redis` is `session_checks.allocate_worker_resources`, and `slots.STRIDE_ENV` is gone (the Redis family defaults `SANDLOOM_TEST_REDIS_DB_STRIDE=auto` into a slot's environment).
- **The kernel suites run with no Redis installed, and `sandloom.driverkit` loads its exports lazily** (idk-pkg-redis-harness3, part C). A `kernel-without-redis` step of the `kernel-without-batteries` CI job uninstalls `redis`, `sandloom-redis` and `sandloom-celery` and runs the kernel, SDK, architecture and replaceability suites on the memory drivers (`conftest.py` selects them when `sandloom_redis` is missing). Importing `sandloom.driverkit` (or `sandloom.driverkit.testing_family`) no longer imports the settings, SQLAlchemy, the infra and eventing layers: the Redis harness family loaded them (about 250 ms, 273 ms to 26 ms measured) before the settings snapshot, ahead of `apply_test_pool_profile`. Names are resolved on first use (PEP 562); `__all__` and the public names are unchanged. Docs: the `sandloom.testing` entry-point group and `HarnessFamily` are now documented for a driver author (`docs/modules/testing.md`, `docs/infrastructure/driverkit.md`, `docs/infrastructure/write-a-driver.md`).
- **The Redis drivers map an unknown Redis reply to `InvalidArgument`, not `Unavailable`** (redis-errors-helper, PR #231 review S1 and S3). One classifier, `sandloom_redis._errors`, serves the cache, atomic store, lease, broadcast and Streams drivers: a connection fault and the replies `LOADING`, `READONLY`, `MASTERDOWN`, `TRYAGAIN`, `CLUSTERDOWN`, `BUSY`, `OOM`, `MISCONF`, `NOREPLICAS`, `MOVED`, `ASK` and `UNBLOCKED` are `Unavailable` (an outage), an exception that is not a Redis failure is re-raised unmapped, timeouts are `Timeout`, authentication and `NOPERM` are `PermissionDenied`, every other `ResponseError` (an unknown `ERR ...`) is the not retryable `InvalidArgument`. Since the relay trusts the mapped class, an unknown `ERR` reply used to park the outbox row as an outage for ever (no attempt counted, circuit open, never dead-lettered); it now spends an attempt and reaches the dead letters after `OUTBOX_RELAY_MAX_ATTEMPTS`. No upgrade step: a caller that branched on `retryable` or on the class gets the right answer for these replies.
- **The Redis Streams tests that exercised the driver moved into `packages/sandloom-redis/tests`; the kernel tests of the bus run on the memory transport** (idk-pkg-redis-eventbus-tests2, ADR-0016). No kernel code changes. The Redis wire behaviour tests run in the `redis-drivers` lane, where a missing Redis fails the job. `src/sandloom/core/tests` keeps the kernel half (inbox fail-open, dispatch, the bus per shape) on `MemoryTransport` and an in-memory cache, so it passes without `sandloom-redis`. The guarantee ledger rows follow the moved tests.
- **`sandloom.driverkit.testing` carries one required-backend guard for a driver package's test lane: `required_or_skip(env_var, reason)` and `lane_required(env_var, environ=None)`** (idk-driverkit-required-guard, spec 2.7). Where a package's probe finds no backend, the test calls `required_or_skip("SANDLOOM_<PACKAGE>_REQUIRED", reason)` instead of `pytest.skip`: it fails when the variable is exactly `1` and skips otherwise; the message names the variable and the reason (no URL or credential: pass the error type). A malformed variable name or an empty reason raises `ValueError`. `sandloom-redis` (`SANDLOOM_REDIS_REQUIRED`) and `sandloom-celery` (`SANDLOOM_CELERY_REQUIRED`, which also refuses a non-network broker scheme and a source-tree run through `lane_required`) use it, and `sandloom-s3` gains `SANDLOOM_S3_REQUIRED` (set in the `objectstore-s3` workflow): a missing `SANDLOOM_S3_TEST_BUCKET` fails that lane instead of skipping the endpoint suite. A failed required Celery probe no longer chains the connection error, whose text names the host. Additive; no upgrade steps.
- **The outbox relay reads a publish error through `InfraError`: a `PermissionDenied` is an outage and no longer burns event attempts** (relay-infra-error, spec 2.1). `sandloom.core.tasks.relay.is_broker_unavailable` finds the first capability error in the `__cause__` chain, and in the `__context__` chain only where `raise ... from` did not suppress it (at most 16 links, a cycle ends the walk), and decides on it; a `TypeError` or `ValueError` (a bad row, an oversize payload, a failed schema check) at the top is never an outage, whatever its chain holds: `Unavailable` and `Timeout` are outages, `PermissionDenied` is one too although it is not retryable (a refused credential is the broker's configuration, not the event's fault: the batch stops, the circuit opens, no attempt is counted, where the event used to be retried per row and dead-lettered after `OUTBOX_RELAY_MAX_ATTEMPTS`), and any other `InfraError` follows its `retryable`. A mapped error wins over the raw error it wraps. `PartialPublish`, the batch wrapper whose `retryable` is true for any cause, is judged by its cause. The relay's "broker unavailable" warning now names the class of the error that decided the outage (never its message). A `NotFound`, `InvalidArgument` or other non-retryable `InfraError` is not an outage.
- **The `streams` event-bus driver raises `Unavailable`, `Timeout` or `PermissionDenied` for a backend failure, never the Redis client's own exception** (idk-streams-errors, spec 7). Every public operation of the transport (publish, consume, ack, groups, DLQ and inspection) maps a `redis.exceptions.RedisError`, an `OSError` or a timeout at the driver boundary (authentication and permission refusals are `PermissionDenied`, timeouts `Timeout`, a value the client cannot encode or a key of another type `InvalidArgument`, which is not retryable, and everything else `Unavailable`); the message carries the error's type, never its text, and the redis error stays as `__cause__`, so the outbox relay still reads an outage as an outage. **Upgrade:** code that caught `redis.exceptions.ConnectionError` or `TimeoutError` around a `streams` transport call catches `Unavailable` / `Timeout` (`sandloom.sdk.infra`, `sandloom.driverkit`). A consume cut by an outage raises `Unavailable` and the next call resumes where it left off. The diagnostic reads (`group_info`, `stream_info`, `stats`, the pending scan, the inventory position) no longer turn a lost connection, a permission refusal or a read-only replica into an empty answer: only the replies a read can answer as absent are empty (`NOGROUP`, `WRONGTYPE`, `no such key`, `unknown command`, each only where that read can truly say it: a `BUSY`, `MASTERDOWN`, `CLUSTERDOWN` or `MOVED` reply surfaces mapped, and no longer recreates a lost group at `$`); a lost entry fetch no longer reads as a trimmed source, and an entry that used its whole delivery budget is dead-lettered with the payload of the read that checked it. `publish_many`'s `PartialPublish` message carries the error's type only, and its `retryable` follows the mapped cause. The CLI prints one SANDLOOM-R014 line for an `Unavailable`, `Timeout` or `PermissionDenied` raised from a lost Redis connection, instead of a traceback.
- **The Redis cache driver's `incr`, `windowed_counter`, `compare_and_set` and `compare_and_delete` have no non-atomic fallback, and it imports `HealthResult`, `CacheProvider` and `health_failure_details` through `sandloom.driverkit`** (idk-redis-cache-driverkit, ADR-0016). They ran the Lua script and, on a client without scripting (`AttributeError` / `NotImplementedError`), served the call with plain commands. The fallback is gone: a client without `evalsha` fails the call. Only a test double could reach it (a real Redis client always has scripting): a double of the cache client implements `evalsha` and `script_load` (the `NOSCRIPT` reply, then the script's effect).
- **The `celery` option `worker_pool` (`prefork`, `solo`, `threads`), and the three Celery driver files import only `sandloom.driverkit`** (idk-pkg-celery, spec 8.2). The process model is the driver's own option, set in `INFRA` (`{"taskqueue": {"default": {"driver": "celery", "worker_pool": "solo"}}}`), not an argument of `WorkerHost.run_worker` and not a `sandloom worker` flag. The host refuses before booting anything (`InvalidArgument`): `prefork` where billiard does not fork its children (macOS, where the children never see the task table: set `solo` or `threads`), `WORKER_MAX_MEMORY_PER_CHILD` or `WORKER_MAX_TASKS_PER_CHILD` with `solo` or `threads`, and `WORKER_CONCURRENCY` above 1 with `solo`. In `solo` and `threads` the host starts and stops the process through `WorkerBoot` itself (no pool child announces itself) and never calls `before_fork`; the heartbeat file is touched from a thread, so a task longer than the `sandloom worker check` window no longer fails it. New names in `sandloom.driverkit`: `InstanceConfig` and `DEFAULT_INSTANCE` (re-exported from the kernel). The broker probe reads no kernel setting: its bound is the new `celery` option `health_timeout_seconds` (default 5, at most 300), which the kernel fills from `HEALTH_CHECK_TIMEOUT_SECONDS` and never lets exceed it, and `probe_broker` takes `limit_seconds` as a required argument. `HEALTH_CHECK_TIMEOUT_SECONDS` must now be above 0 and at most 300.
- **`TaskQueueConformance` has the host groups, and a driver with no host or no lease store fails them** (idk-worker-port-kit, spec 8.2). Besides the send groups the kit runs `worker_host()` for real: a worker (a sync and an async task once, a delay, an unknown task, one loop per process, `check`) and two schedulers on one lease (a slot is sent once; a scheduler that takes over inside the slot the first one sent does not send it again), each host in a forked process on a backend the processes share. Fixtures: `make_host_provider` (default `make_provider`), `make_lease_store` and `scheduler_clock` (optional). `worker_host` is abstract, so a driver whose `worker_host()` answers `None` or raises `NotImplementedError` fails the host groups (they used to skip), and a driver that declares `periodic` without `make_lease_store` fails the scheduler groups; a platform without `fork` still skips. Upgrade: a driver package that skipped the host groups returns its `WorkerHost` and overrides `make_lease_store` when it declares `periodic`. `sandloom.driverkit.eventbus_support` and the kits are described in the [driver kit reference](https://sandloom.dev/docs/infrastructure/driverkit/). Docs: `sandloom worker` on macOS needs Linux (the prefork pool spawns processes that never see the task table).
- **The Celery scheduler sends each cron slot of a periodic task once, and the Celery task queue has its own parallel-test isolation hook** (idk-worker-port-kit, spec 8.2). A run is deduplicated by `(periodic id, slot)`, the slot being the latest cron slot at or before the send, an aware UTC instant (the repeated hour of a daylight saving change runs twice, the gap once). The scheduler claims it as ONE lease name per periodic id, acquired with a TTL that ends 2 s before the next slot; the owner label carries the slot and the fence. A slot sent within 5 s of the next one is sent without a claim. A scheduler that takes over (after a clean release or after the holder died) no longer sends again the slot the last one sent, and neither does one whose lease ran out while a send was blocked. A lease store that does not answer the claim (`Unavailable`, `Timeout`) lets the run through (`periodic` still promises at least one run, a run may repeat); any other refusal sends nothing and logs an error; a send refused before the broker (`InvalidArgument`, `TooLarge`) gives the slot back, any other failed send keeps the claim (it may have been published); a scheduler killed between the claim and the send loses that slot; `sandloom beat` refuses to start when `BEAT_LEASE_NAME` plus 22 characters exceeds the 255 of a lease name. The broker probe's timeout detail is the single token `{"error": "timeout"}`. `CeleryTaskQueueProvider.health()` returns a failed `HealthResult` carrying the error's type name for a refused broker instead of raising `BrokerUnreachableError` (the kit's health groups run against it). `CeleryTaskQueueProvider.test_isolation` moves the database index of the `broker` and `backend` URLs, and the test harness asks it for the broker url instead of rewriting the URL itself.
- **The `streams` event-bus driver and its transport import only `sandloom.driverkit`** (idk-streams-driverkit). New driver-kit module: `sandloom.driverkit.eventbus_support` (public and on the public API gate: the transport defaults, DLQ reason markers, group-ownership rules, `retry_delay_ms`, `partial_publish`, `health_failure_details`); the constants only the built-in driver reads (`BUS_BLOCK_MS` and four more) are in the private `sandloom.driverkit._builtin_streams`. `safe_inc` is new in `sandloom.driverkit.metrics` (a counter the kernel also records, looked up by name). The driver kit imports no driver (a new import-linter contract `driverkit-no-driver`), so the `streams` driver imports the cache driver's shared Redis client helpers directly and the import allowlist keeps that one pair; the test seam `override_instance` fills the `prefix` of a `streams` override from `EVENT_STREAM_PREFIX`. The `streams` driver has a new option `prefix` (the namespace of every Streams key); the kernel fills it from `EVENT_STREAM_PREFIX`, so a configuration that sets nothing behaves as before, and `RedisStreamsTransport` without a `prefix` is no longer namespaced by the setting.
- **The guarantee ledger records the infrastructure each guarantee rests on** (idk-ledger-capabilities, spec 12). An entry of `guarantees.yml` may carry `rests_on`: the capability, its instance, the operations and the features it needs (or needs absent); the ledger gate refuses a capability or feature the kernel registry does not declare, and `docs/reference/guarantees.md` renders an "Infrastructure" table. The revocation, block, idempotency, task, worker, lease, rate-limit, inbox, RPC nonce, profile, event bus, migration and driver-import entries carry it; texts are unchanged.
- **`sandloom streams` and the owner console's streams endpoints call the typed eventbus transport and refuse with "not supported by this driver: <feature>" when it does not declare the feature** (idk-event-ops). `dlq-list` and `dlq-replay` need `dlq_ops`, `groups` needs `inspection`, `consumers` needs `inventory`; `release-group` is a required operation of every transport and checks no feature. The refusal is `Unsupported(feature)` (a driver that raises it from the call is mapped the same way), and a durable bus that exposes no transport exits with a fixed misconfiguration text. A bus with no durable transport exits with "the configured event bus has no durable transport". The console answers `501` with the same text, and a console replay accepts only `<ms>-<seq>` entry ids (at most 80 characters).
- **The purge guards read the retention the deployment's event bus is configured with, never the live bus of the CLI process** (idk-eventbus-readersb, review of PR #210). `sandloom outbox purge --inbox-days` and `sandloom projection purge` (its tombstone purge floor) take the `retention_seconds` option of `eventbus.default` from the resolved `INFRA`; before, a CLI process whose own bus was the volatile `memory` one (`EVENT_BUS_BACKEND=auto` outside production) read "no replay window" and let a purge through. A retention that cannot be determined (a `memory` or `redis` bus, a driver without `retention_seconds`) now refuses the purge and names `EVENT_BUS_BACKEND` and `INFRA.eventbus.default.retention_seconds`; `--force` passes it (`sandloom projection purge` gains `--force`; it never lowers a floor that is known). `guarantee_window_problems(inbox_days=...)` requires `retention=`. Kernel buses state their transport as `transport` (`None` on a volatile bus); a bus that declares `durable` without one is refused at startup instead of skipping the group-owner claim, and `sandloom doctor` reports a transport without `inspection` as a warning ("consumer lag not checked").
- **Add the `database` atomic_store driver (PostgreSQL, SQLite), an option for an application that runs on PostgreSQL alone** (idk-atomic-store-db, spec 4). It keeps keys in the logged table `infra_atomic_store` (core chain revision `0015_infra_atomic_store`: run `sandloom migrate upgrade-all --apply`), reads expiry from the database's clock, ranks `set_subject_state` as an exact decimal in one transaction, takes no advisory lock and purges its expired rows itself (a periodic task of the driver on its own engine, the cutoff computed by the database, options `purge_interval_seconds`, `purge_grace_seconds`, `purge_batch_size`). Its `url` must reach a database that has the core chain applied (`sandloom migrate upgrade-core --database <name> --apply` for a database of its own). It declares `shared` (PostgreSQL only) and `never_evicts` (it refuses an unlogged table). Price against `redis`: about +0.2 ms on `get`, +1.3 ms on a revocation write, measured in [Atomic store](https://sandloom.dev/docs/infrastructure/atomic-store/). `sandloom backup` lists `infra_atomic_store` among the core tables, and `sandloom backup plan` flags a database that holds the `security` store (a stale dump lifts revocation marks: run `reconcile-security`).
- **Cache contract major 2, review fixes** (idk-cache-contractb). **Behaviour change:** the Redis cache driver refuses a TTL of 0 or less (it stored the key with no expiry) and a key over 1024 bytes with `InvalidArgument`, as the memory driver does; `None` is still "no expiry". A Redis `WRONGTYPE` reply is `InvalidArgument`, not a retryable `Unavailable`. `redis_client` joins the escape hatches `sandloom check` refuses in modules (`raw_client`, `raw_backend`, `raw`), and the kernel ratchet counts a direct `.redis_client(` call. `CacheConformance` gains `test_a_ttl_below_one_is_invalid` and `test_a_key_over_1024_bytes_is_invalid`: a driver that accepted either now fails the kit. `sandloom.sdk.testing.InMemoryCache` now declares only the feature `cas`, raises `Unavailable` (not `ConnectionError`) when `broken=True`, and raises `InvalidArgument` on `incr` of a stored non-integer.
- **`sandloom check` refuses a module that enqueues another module's task by name** ([SANDLOOM-C035](https://sandloom.dev/docs/reference/error-codes/#sandloom-c035), rule `task-enqueue-ownership`): `taskqueue().enqueue(name, ...)` must name a task with a string literal under the calling module's own package; the kernel only checked that the name was declared somewhere. Upgrade: enqueue your own task with `await my_task.enqueue(payload)`, and reach another module through an event or a contract. `from sandloom.sdk.tasks import task as x` (an alias of `task` / `periodic`) is refused too (C033), since the capability derivation reads the decorators by name; and `declare_task` can no longer be imported from `sandloom.core.di` by a module.
- **The test harness asks the drivers for their parallel-test isolation and needs no Redis client** (idk-test-harness). The Redis cache and the `redis` / `streams` event buses implement `InfraProvider.test_isolation(options, worker_id)`: the options of one xdist worker's instance with the database index of their URL moved. The harness calls that hook for every instance `INFRA` declares with its own `url` (the Celery `broker` included) and claims each URL it returns, so a named instance is isolated and owned like the default one. One layout per run, computed by the harness (`SANDLOOM_TEST_REDIS_DB_STRIDE`, number or `auto`) and handed to the drivers through `sandloom.driverkit.testing_isolation.set_worker_layout` before a hook runs, so a hook and the harness agree and a driver reads no environment; `sandloom.driverkit.testing_isolation.isolated_redis_options` is the helper for a driver package. The pytest plugin imports no Redis client and loads its Redis half (`sandloom.core.testing.redis_isolation`) only in a process that has the client and a Redis setting: a run whose process cannot import `redis` rewrites, claims, allocates and resets no Redis index (nothing in it can reach one, and `SANDLOOM_TEST_REDIS_DB_STRIDE=auto` no longer fails there for lack of an allocation), so an application on memory drivers runs its tests, `-n N` included, with no client installed. A run with the client keeps every ownership check.
- Add the kernel ports `sandloom.core.infra.ports` (one file per capability, a lazy kernel door) with the final contracts of the new capabilities `atomic_store`, `lease` and `broadcast`, their accessors in `sandloom.core.infra.access`, and the registry imports no driver module until an instance selects it.
- The registry opens the event bus in `aopen_all` like every other instance, and an instance whose health probe raises is recorded with the error type only, never the exception text (it can carry a URL with credentials).
- A capability's contract major is read from every version form (`v2`, `V2`, `2`, `2.0`, `v2.1.0`), so a driver for another major is refused whatever form the spec uses, and a spec with no readable major loads no driver (SANDLOOM-B022). `CapabilitySpec` gains `removed_features` (a previous major's feature names, each mapped to its replacement, which every unknown-feature refusal names), the `database` spec moves to `sandloom.core.infra.ports.database`, and `sandloom.driverkit` exports `AtomicStoreProvider`, `LeaseProvider`, `Lease`, `LeaseHolder`, `BroadcastProvider`, `BroadcastMessage` and `Subscription` (their conformance kits are in `sandloom.driverkit.testing`).
- Health details carry no free text: the Redis cache, the database, module health checks and the `/health` and `/ready` capability probes record a failure's type name, and `InfraRegistry.health_all` replaces any driver-returned detail that is not a number, a bool or one token with `"<redacted>"`.
- The `smtp` notifier maps a permanent (5xx) refusal of the sender, the data or every recipient to `InvalidArgument` and a permanent authentication failure to `PermissionDenied`; transient (4xx) replies stay `Unavailable`. `sandloom-s3` maps a client it cannot create and a URL it cannot presign to the contract's errors (missing credentials: `PermissionDenied`).
- **The kit harness reads health `details` keys, checks error messages for the secret, and names the store across instance names; the `local` object store maps filesystem errors** (idk-kit-harnessb, PR #193 review). A health `details` key must be one token like a value: the kit fails a URL key, and the registry turns such an entry into `"<redacted>": "<redacted>"` before `/health`. With `make_failing_provider`, an `InfraError` whose message shows the kit's `leak_marker` fails. The identity check also builds a provider under another instance name (`make_renamed_provider`, default `from_config`) and requires the same identity. `ObjectStoreConformance.test_object_metadata_round_trip` is now `test_object_metadata`: a driver without `metadata` must accept and drop it (spec 13.42); `place_oversized_object` lets the read-limit check place its object out of band. The `local` store raises `PermissionDenied` / `Unavailable` naming only the `OSError` type (was a raw `PermissionError` with the host path), and its `isolation_identity()` is `local:<sha256 of the resolved root, 16 hex>` (was the absolute path). Upgrade: rename an override of `test_object_metadata_round_trip`; a driver whose `from_config` cannot rebuild it from its options overrides `make_renamed_provider`.
- The database driver's `features()` is memoised again per URL and `tenant_rls` option, keyed on the SQL dialect renderer it was computed with (a replaced renderer recomputes it): a request's feature check costs 0.5 us instead of 8.9 us.
- Add the `memory` cache driver (idk-cache-memory, spec 3): an in-process cache with TTL, `windowed_counter` and `cas`, `development_only` (refused in production, SANDLOOM-B022), selected only by an `INFRA` that names it and never a fallback; per process, lost on restart. `sandloom.driverkit` exports `CacheProvider`, and `docs/infrastructure/cache.md` describes contract major 2.
- Add `sandloom.driverkit.observe`, the metrics hook of driver packages (idk-driver-deps, spec 2.6): `observe.counter(name, documentation, labelnames)` and `observe.histogram(name, documentation, labelnames, buckets=)` register the metric in the registry the kernel exports at `/metrics`, so a driver imports no `prometheus_client` registry and no kernel setting; the types `Observe`, `DriverCounter` and `DriverHistogram` are exported with it. Declaring does no I/O; a name that clashes with a kernel metric raises at the declaration, with the name in the message (the kernel's metrics register before any driver). Recording never raises: a wrong label count or name, a negative increment or a labelled metric recorded without labels records nothing and is logged once per metric. The Redis cache driver's `sandloom_cache_operation_errors_total` is declared through it (same name, labels and help text).
- The lean-install packaging check also refuses the OpenTelemetry packages of the `otel` extra.
- Add the `lease` capability's drivers `redis`, `memory` (development only) and `database` (`infra_lease`, one statement per operation on the database's own clock, no advisory locks) and the conformance kit `sandloom.driverkit.testing.LeaseConformance`. Every grant of a name carries a fence strictly greater than the grants before it, across release and expiry; a lease name is 1 to 255 characters.
- An architecture test holds driver packages (`packages/*/src`, but the `sandloom-standard` composition package) to importing nothing of Sandloom's but `sandloom.driverkit`, and the built-in drivers to the kernel imports they make today (a shrink-only allowlist, `tests/architecture/drivers_core_import_allowlist.json`, each entry naming the slice that removes it, pinned by a seed in the test). An attribute of a bare `import sandloom` and an `import_module` / `__import__` by keyword or of a non-literal name count.
- **Upgrade steps of the task API** (idk-task-api review). (1) `taskqueue().enqueue(task, payload, delay_seconds=60)` becomes `taskqueue().enqueue(task, payload, delay=timedelta(seconds=60))`. (2) An enqueue by name (`taskqueue().enqueue("<pkg>.tasks.<name>", ...)`) is checked against the task declarations of the enqueuing process, so `<pkg>.tasks` must be imported there, or the call raises `InvalidArgument`: in a split deployment the web service imports the tasks module of every task it enqueues by name (a module enqueues its own tasks; work in another module goes through events or contracts). (3) The dedupe namespace of an enqueue changed (it follows the driver's `isolation_identity()`): a key that was in flight at the upgrade is not recognised afterwards, so drain the queue or accept one repeat of a keyed enqueue sent just before it. (4) The duplicate check of a `@periodic` `id` is per process, not per deployment: keep ids unique across your modules (`<module>.<job>`).
- **`sandloom add task` writes `@task` / `@periodic`, and the recipes, templates and docs follow the new task API** (idk-task-adopt). `sandloom add task <module> <name>` writes `@task` on an `async def` taking no payload (no `acks_late`, no `run_async`: pass `at_least_once=True` yourself for an idempotent task, which also needs the `redelivery` feature declared); `--periodic "<cron>"` writes `@periodic(cron="<cron>", id="<module>.<name-with-dashes>")` instead of a `setup_periodic_tasks` hook, merges the decorator into an existing `sandloom.sdk.tasks` import and still declares the `periodic` feature and wires the beat. `--periodic` refuses a value holding a double quote or a backslash. The `sandloom docs recipe` pages `test-service-or-task` and `periodic-task`, `module-AGENTS.md`, `.claude/rules/tasks.md` and `docs/modules/background/tasks.md` describe `@task`, `@periodic` and `Task.enqueue`. **Upgrade:** a `tasks.py` written by an earlier `sandloom add task` moves as the task API note above says; a project template or script that greps for `setup_periodic_tasks` to find schedules greps for `@periodic`.
- Fix the contract cache shadow listener: it now starts only for a cache driver that offers pub/sub, so a driver without a raw client no longer flushes the shadow cache every few seconds.
- A missing `boto3` for the `sandloom-s3` driver now fails preflight with SANDLOOM-B037 and the install hint, not SANDLOOM-B022.
- The pytest plugin and `sandloom.core.testing` no longer import `redis` at load time: an app without the `redis` extra can run its tests.
- Add the `sandloom[otel]` extra with the OpenTelemetry SDK and the OTLP gRPC and HTTP exporters that tracing uses.
- Correct the driver docs: the `objectstore` contract and `ObjectStoreConformance` are public in `sandloom.driverkit`.
- Add the `atomic_store` drivers and kit (idk-atomic-store, ADR-0016). `sandloom.driverkit.testing.AtomicStoreConformance` checks atomicity under 50 concurrent callers, exact decimal ranking in `set_subject_state` and expired keys as absent. The `redis` driver runs the existing Lua scripts one round trip each, adds `add_or_get`, and refuses a server whose `maxmemory-policy` is not `noeviction` on `aopen` and in `health`; the option `never_evicts_check=assume` skips only a refused `CONFIG GET` and in production needs the new accepted risk `unverified_noeviction`. The `memory` driver is `development_only` and declares `never_evicts` only. No kernel caller uses them yet (idk-atomic-adopt).
- **Changelog entries are per-branch fragments, `changelog.d/<alias>.md`, folded into `CHANGELOG.md` at release** (changelog-fragments). A branch now adds one file of its own, with its bullets under `### Breaking changes`, `### Security`, `### Deprecated`, `### Added`, `### Changed` or `### Fixed`, and leaves `CHANGELOG.md` alone. A change to one package's own `packages/<package>/CHANGELOG.md` goes into `changelog.d/<package>/<alias>.md`. `python3 tools/packaging/changelog_fragments.py --check` validates them. `--fold <version>` is the release step, run in the release preparation PR after `sync_release.py --version`: it writes `## [<version>] — <date>` from the fragments grouped by kind, empties `## [Unreleased]` and deletes the fragments; `--package <package>` does the same for a package's changelog, and a version that differs from the package's `pyproject.toml` is refused. The loose bullets still under `## [Unreleased]` are folded once, under `### Changed`. `pypi_release.py plan` (and `select`) refuse a release whose scope still has fragments, a dry run included, so a release that skipped the fold fails before any package builds. Unreleased fragments are not rendered on the docs site (it includes `CHANGELOG.md` only); they appear with the release. No upgrade steps.
- **CI runs less of what another job already ran** (ci-dedup-2a). A `kernel` change area (the backend paths less the bundled modules `src/sandloom_*`) selects the kernel lanes and both driver lanes, so a module-only PR skips them. The admin filter is a positive path list of the `src/sandloom` files the OpenAPI export loads. The batteries run deselects tests that `backend-tests` or `workflow-policy` run whole; `workflow-policy` gains the agent-context, guarantee-ledger, Pages-workflow and generated-docs tests. `docs.yml` skips the second run of the prose lint and code check, `admin.yml` drops `contracts:check` (the `admin-contracts` job runs it), and the celery lane no longer reruns the celery-free `test_beat_lease.py`.
- **A faster test suite** (ci-dedup-2b). The in-memory lease runs the kit on a fake clock (about 8 s less per run). The four failure lanes of the infrastructure module-subset matrix boot five subsets that stand for every class (none, identity, billing, identity with billing, tenancy with admin) instead of all sixteen. A pull request and a local run use a `ci` Hypothesis profile with a quarter of each property's examples (the authz laws keep 400); `HYPOTHESIS_PROFILE=full` (set by the full validation, and by `ci_local` through the workflow-level env) runs them all.
- **The kernel CI lane is two parallel jobs, and the PR gates run less that cannot change** (ci-speedup). `kernel-without-batteries` keeps the kernel, SDK, architecture and replaceability suites with `sandloom-redis` installed (and deselects the 82 s `test_nested_units_match_the_oracle_at_length`); the new `kernel-without-redis` runs the same suites without the Redis client and drivers (with `tests/architecture/test_no_redis.py` only, plus the oracle test) and the asyncpg SQLite boot, in parallel. `backend-static` runs the architecture tests on 4 xdist workers, with the PostgreSQL service their workers need. No test or check was dropped: each still runs in at least one job of a PR's CI.
- **`sandloom dev` writes one `INFRA` line, not `CACHE_URL` and `BROKER_URL`** (idk-flat-urls-e). The managed block of `.env` is now `DATABASE_URL` plus an `INFRA` JSON line that gives every Redis instance of your composition root's `DEFAULT_INFRA` its own url on the checkout's Redis: `cache` and `broadcast` on the cache database, every instance that holds state (`atomic_store`, `lease`, `eventbus`, the Celery broker) on the broker database, never the cache's. An `INFRA` of your own in `.env` is merged into the block's: per instance and per option your value wins, an instance only you name is kept, and the commented-out original line stays in the file. A broken `INFRA` of yours (not a JSON object) stops `sandloom dev up` and leaves `.env` untouched. **Upgrade:** run `sandloom dev up` once to rewrite the block; delete `CACHE_URL` / `BROKER_URL` from your own `.env` lines.
- **`sandloom new` projects and the `microservices` deploy profile use `INFRA`** (idk-flat-urls-e). `.env.example`, `.env.test`, the monolith compose file and the generated `deploy/compose/microservices.yml` carry one `INFRA` with an explicit url per Redis instance, the persistent instances on their own database index. In the microservices profile every service gets the shared `INFRA` plus its own `taskqueue.default.broker` (one database per service); the profile check treats that broker as the one allowed difference. **Upgrade:** a profile generated before keeps its brokers when you run `sandloom add deploy --refresh`, which re-derives each service's `INFRA`; move the shared `CACHE_URL` line of `x-common-env` into the shared `INFRA` by hand.
- **The profile check compares the url `cache.default` and `broadcast.default` resolve to** (idk-flat-urls-e). A service whose `cache.default` or `broadcast.default` url differs from the others splits the rate-limit and idempotency state; SANDLOOM-T014 now resolves each process's `INFRA` url and refuses a difference. `sandloom add deploy --refresh` also gives a service that names no broker the next free database instead of the cache's `/0`.
- **No Redis or Celery url is needed to start** (idk-flat-urls-s0a). An app that selects no Redis or Celery driver (the `memory` and `database` stacks) starts with no Redis url anywhere, and `sandloom` no longer lists `CACHE_URL` / `BROKER_URL` among the missing service URLs of a new app (`DATABASE_URL` is the one left). A Redis instance or a Celery broker that an app selects states its url in `INFRA` (`cache.default.url`, `taskqueue.default.broker`) and is refused at startup without one; `CACHE_URL` and `BROKER_URL` are removed (see above).
- **A failure that carries `fatal_at_startup` now aborts a development startup** (idk-flat-urls-s0a). The infra warm-up startup task was critical only in production, so in development the `InfraStartupError` it raised for such a failure (a Redis instance with no url, an application role that could escape tenant RLS) was logged and the app went on; it is critical in every environment now (`aopen_all` raises in a non-strict startup only for those failures, so an unreachable backend still only warns in development). The backup plan places an event bus with no url at the url of `cache.default` (INFRA).
- **The test harness needs no `CACHE_URL` / `BROKER_URL`** (idk-flat-urls-s0b). `SANDLOOM_TEST_CACHE_URL` and `SANDLOOM_TEST_BROKER_URL` keep their names and are merged into `INFRA`: the `default` cache (`url`) and task queue (`broker`), and every other declared instance on the same Redis server and database as that default; an instance on another database or server keeps its url, and a declared celery `backend` follows a replaced `broker`. `sandloom_cache` and `real_uow_client` read the cache url of `INFRA`'s `cache.default`, and the self-connection check and the beat check read the urls of `INFRA` instances. Additions only: `sandloom.sdk.testing.resolved_cache_url` (the cache url a run uses, for `override_instance`), and in `sandloom.core.testing` `workers.infra_with_overrides` and `families.INSTANCE_URL_OPTIONS`.
- **Forty-nine more kernel tests run without Redis** (idk-gated-tests-3a). The replaceability and trust-row topologies run on the kernel's `memory` cache and the `database` security store (shared through PostgreSQL, so a revocation reaches every process of a split topology) where `sandloom-redis` is not installed, and on the Redis drivers where it is. The `sandloom generate` boot of the generated-app tests (`test_sdk_generators.py`, the docs generator check) selects the `memory` drivers through `INFRA` (`redis_free_infra_env` in `sandloom.core.tests._root_support`); the tasks of the generated "everything" app need a task queue and join it only where `sandloom-celery` is installed. Test-only: no behaviour changes.
- **The kernel suite runs without Redis and Celery, to the last test** (idk-gated-tests-3b). The no-Redis pending list of kernel tests is empty and its ceiling is 0. Tests that checked a Redis or Celery driver moved to `packages/sandloom-redis/tests` and `packages/sandloom-celery/tests`; the kernel's own rules run on the `memory` drivers. A child process of a test selects the `memory` drivers where `sandloom-redis` is not installed. No upgrade steps: only tests changed.
- **The Celery-driver tests leave the kernel suite** (idk-gated-tests-celery). The eleven kernel test files that imported `sandloom_celery`, `celery` or `redis` at module level, and so were skipped by the kernel-without-Redis step, are split. What exercised the `celery` driver now lives in `packages/sandloom-celery/tests`, and the `redis` / `streams` option-fill tests in `packages/sandloom-redis/tests`. The kernel keeps its own rules on the in-memory drivers or a recording stub driver, and the Redis-free SettingsFill engine tests in `test_driver_options_fill.py`. Test-only: no behaviour changes.
- **`InfraError` takes an optional `hint`** (idk-low-batch-4). `InfraError(message, *, capability, instance=None, hint=None)`: a new optional keyword, stored as `.hint`, a fixed sentence a driver writes for the log line of whoever reads the error chain. It never decides anything: the outbox relay still classifies an outage by the error's class and `retryable`, so an outage parks the row and never dead-letters it. This changes the recorded signature of `InfraError` and its subclasses in the public API baseline; no upgrade step, a driver that sets no hint behaves as before.
  The relay prints a hint only when it is printable (no newline or control character) and cuts it to 120 characters.
  The relay no longer knows Redis cluster replies: the `MOVED` / `ASK` label of its outage warning moved to the Redis drivers, which set the hint "cluster redirect: is the client cluster-aware?" when they map those replies (the sentence only, never the address or slot). The warning now reads `Unavailable (cluster redirect: is the client cluster-aware?)` and no longer names the reply word; a raw client error that reaches the relay unmapped is still an outage by its reply prefix, with no label.
- **`sandloom.driverkit.process_config` reads the kernel's set of tool capabilities instead of keeping a copy** (idk-low5-after-z). The set, `TOOL_CAPABILITIES` in `sandloom.core.infra.tool_infra`, lost its underscore for that: it is kernel-internal, not public API. No upgrade step.
- **The DLQ replay ids and the DLQ listing cursor of the admin API are opaque tokens** (idk-low5-product). `POST /api/v1/platform/<module>/streams/replay` (`ids`) and `GET .../streams/dlq` (`cursor`) took only a Redis stream id (`^[0-9]+-[0-9]+$`), so an event transport with UUID ids answered 422 on replay and from the second page on. They now take `^[A-Za-z0-9_.:-]{1,80}$`; a Redis stream id still matches. The admin console's exported contract (`admin/contracts/openapi.json`) carries the new pattern. No upgrade step.
- **`sandloom worker check` on an install that cannot answer exits 1 with the refusal, not a traceback** (idk-low5-product). A lean install without the taskqueue driver (SANDLOOM-B037) or an `INFRA` with no taskqueue instance prints the code and the fix on stderr. Any other failure still raises.
- **`sandloom dev up` reads the composition in a child that finds the checkout's package under `PYTHONSAFEPATH=1` and ignores what the app prints** (idk-low5-product). The answer is the line that carries a sentinel prefix, so a banner printed at import or at exit no longer breaks the read.
- **`sandloom dev up` writes `SANDLOOM_TEST_CACHE_URL` / `SANDLOOM_TEST_BROKER_URL` only where the harness can apply them** (idk-low5-product). The decision reads the `INFRA` of the checkout's `.env.test` (the one the harness merges them into) next to the composition's selection: a name is written only for a capability whose `default` instance declares a Redis url there, so an app whose `.env.test` has no task queue url no longer gets an override that stops every test run with `UnmatchedOverrideError`. A `.env.test` with no `INFRA` gets none, as the harness raises on an override it has no instance for. The capability map is the harness's own, `sandloom.core.testing.workers.INFRA_URL_CAPABILITIES` (was the private `_INFRA_URLS`).
- **A DLQ id or cursor the event transport does not mint is a 422, not a 500** (idk-low5-product). The streams driver (and the memory transport) check an id against their own shape (`<ms>-<seq>`) and raise `InvalidArgument` before Redis sees it; the admin API answers `POST .../streams/replay` and `GET .../streams/dlq` with 422 and a fixed text. The API still checks only the opaque token shape.
- **The event bus page says the kernel's `redis` (Pub/Sub) bus takes `broadcast`, not `url`** (idk-low5-product), and that startup refuses a volatile default bus in production even with `volatile_event_bus` accepted.
- **`sandloom dev up` reads the `INFRA` of `.env.test` the way the harness does** (idk-low5-product): with python-dotenv, so a trailing comment, a `${VAR}` and a multi-line value are read.
- **The README's SQLite `INFRA` line and the tutorial's `INFRA` example name every Redis instance** (idk-low5-product), and a test holds the README line to `DEFAULT_INFRA`.
- **The production benchmark stand states its security store as `atomic_store.security`** (idk-low5-product), where it had `cache.security`: the stand now has a security store and the tail probe labels its Redis.

### Fixed

- **`test_hook_creates_no_reference_cycles` no longer flakes under xdist** (flaky-rls-hook-gc). It compared `gc.collect()` counts of the hooked and plain engine, so cyclic garbage that other tests left on the session-wide event loop counted against the tenant RLS hook (`(271, 0)` in CI). It now follows the Connection, its RootTransaction and every ExecutionContext of 20 hooked transactions with weak references while the collector is off: an object in no cycle is freed by refcounting, so a survivor is a cycle this transaction made. Test-only change; no upgrade steps.
- **A url-less `streams` event bus no longer fails startup when `INFRA` lists it before the cache** (idk-low5-after-z). The bus runs on the default cache client, which `cache.default` configures when it is built, and `InfraRegistry.aopen_all` opened the capabilities in the order `INFRA` lists them. It now opens `cache` first. No upgrade step.
- **Revocation marks, user blocks and idempotency reservations are no longer written to an evicting Redis by a worker or a CLI process** (idk-review-a-fixes). Only the API lifespan runs `aopen`; a process that never did served the `redis` atomic_store without reading `maxmemory-policy`. The first operation now does it, as the lease already did, with the same `never_evicts_check` semantics.
- **A `noeviction` lost at runtime now refuses operations** (idk-review-a-fixes). A failed `health` probe (the lease and the `redis` atomic_store) and a lost connection (the atomic_store) open the eviction check again, so the next operation re-reads the policy and refuses until it is `noeviction` again. Before, `health` reported `fail` while leases were still granted and marks still written.
- **The Celery driver registers a task whose name does not end in an identifier** (celery-task-name-identifier). `register_task_table` named the Celery task body after the last dot segment of the declared name, and Celery builds the task signature with `exec()` from that name, so `billing.tasks.9lives`, `...do-it` or `...class` raised `SyntaxError` at registration and the worker did not start. The body keeps a fixed identifier now; the Celery task's `name=` is still the full declared name, so routing, beat entries and message names are unchanged. No upgrade steps.

## [0.7.0a13]

- Add the optional `sandloom-s3` distribution and align the local and S3 object store contracts.

## [0.7.0a12]

This alpha separates the lean kernel from the standard composition and its
optional Identity, Tenancy and Billing packages. Install `sandloom[standard]`
and use `sandloom_standard.main:app` to boot the standard root from your own
manifest. Set `SANDLOOM_COMPOSITION_ROOT=sandloom_standard.main` for every
process in that deployment. See the
[upgrade guide](https://sandloom.dev/docs/operate/upgrade/) for the rollout.

- External drivers declare optional Python dependencies and installation hints.
  Driver selection stays in `INFRA`, and startup validates the selected driver.
- Billing reports background reconciliation health separately from HTTP readiness.
  Operations that require compensation fail closed when reconciliation is unavailable.
- Legacy access-token compatibility is disabled by default. When explicitly
  enabled, the compatibility window only applies to tokens without `cpv`.

### Breaking changes

- **`Authority(name, module=path)` must name the module's real name**
  (kb-proto-operator-a, moved here by kb-w7-rev-b). The claim map keeps
  `name` as the module's public name, so an `Authority(name, module=path)`
  whose `name` is not the installed entry-point name (or, for a module loaded
  by path, its last import segment) is now refused at startup
  (SANDLOOM-B035). Upgrade: write the module's real name, e.g.
  `Authority("identity", module="sandloom_identity")`.

- **`identity.security.v1` drops `account_standing`, `list_platform_admins`
  and `revoke_sessions`; `end_sessions` ends only identity's own sessions**
  (kb-w7-rev-b, W7 reviews: owner decision 1 of 2026-11-09, no deprecated API).
  The three methods and their DTOs (`AccountStanding`, `PlatformAdmin`) are
  removed. `end_sessions` and `require_password_reset` now end identity's
  refresh sessions and write its audit rows only: they no longer write a
  revocation mark (the kernel's `sandloom security` unit revokes the access
  tokens, once, after them), and `end_sessions` reports
  `ended=["refresh_sessions"]`. Upgrade: call `end_sessions` (answer
  `SessionsEnded{affected, ended}`) for `revoke_sessions`;
  `account_by_email` plus the `roles` owner's `is_platform_admin` for
  `account_standing`; `platform_admin_ids` joined with `accounts_by_id` for
  `list_platform_admins`; drop the three names from `RPC_ALLOWED_CALLS`; run
  `sandloom generate` (copies of `identity.security.v1` lose them). A caller
  of `end_sessions` outside `sandloom security` that needs the access tokens
  revoked calls `revoke_user_tokens_on_commit` itself
  (`docs/operate/upgrade-1.0.md`).

- **An operator owner's methods must have the shape the kernel calls**
  (kb-w7-rev-b, owner decision 3 of 2026-11-09). `sandloom security` and
  `sandloom admin` compare each `<owner>.security.v1` method's schema (local,
  or the bound provider's live describe) with the shape they call it with
  (`sandloom.core.cli.operator_owner.OPERATOR_METHOD_SHAPES`) before the first
  side effect, a dry run included; an incompatible one is refused like a
  missing one (SANDLOOM-B039, exit 1), expected against got. Upgrade: type an
  owner's operator methods as the table says, e.g. `end_sessions(user_ids:
  list[UUID], reason: str, operator: str, operation_key: str) ->
  SessionsEnded` with a DTO `affected: int`, `ended: list[Literal[...]]`, not
  `dict[str, Any]`; `require_password_reset(...) -> int`.

- **An access fact is identified by its owner and its name** (KB-34k, owner
  decision 2026-11-09, W5+W6 security review M2). `owner=` is a required
  keyword of `Entitled`, `fake_access_fact` and `lookup_access_fact`: write
  `Entitled("subscription.active", owner="billing")`,
  `fake_access_fact(name, value, owner="billing")`. A missing owner is a
  `TypeError` when the policy is built; `None`, an empty string or a
  non-identifier raises `SANDLOOM-B038` (`InvalidFactOwner`, both a
  `TypeError` and a `ValueError`). The lookup accepts only that module's fact
  (its local registration, or its bound `<owner>.facts.v1`) and asks no other
  module's facts contract: another module's fact of the same name never
  satisfies the policy, an owner neither loaded nor bound is 501
  `fact_unregistered`, an unreachable one 503 with no fallback, both
  indeterminate under `Not` / `Or`. `Entitled.contracts()` names
  `<owner>.facts.v1`, never one derived from the fact's first segment. The
  request-local fact cache and the remote descriptor cache are keyed by owner
  too. Upgrade: `docs/operate/upgrade-1.0.md`.
- **Fail-safe claim keys are declared** (kb-rev56-keys, ADR-0014 decision 7,
  edge B-N12). The kernel's `FAIL_SAFE_KEYS` (billing's four keys) is gone:
  a key may come from a non-critical authority only when its local authority
  declares it (`add_claims_contributor(fn, fail_safe=[...])`, billing does)
  or the composition root does (`Authority(name, fail_safe=True)`, the only
  declaration of an authority bound remotely `"critical": false`; the
  standard root and `examples/oidc-identity` write it for billing). A
  declared key, and every key an imported generated claim atom reads, is
  protected even when the map does not name it; a claim atom imported after
  `create_app` reading an unprotected key refuses the start (B035). A
  contract whose implementation carries `@access_check` methods is
  access-bearing in every process, a provider-only one included (B034).
  Upgrade: `docs/operate/upgrade-1.0.md`.
- **The kernel ships no domain atoms** (KB-34g, ADR-0014 decisions 8, 14,
  15). `OrgRole`, `SubscriptionActive`, `Credits`, `Subscribed`, `Feature`,
  `WithinLimit`, `ACTIVE_SUBSCRIPTION_STATUSES`, `register_live_adapter`,
  `EntitlementsAdapter`, `MembershipAdapter`, `ENTITLEMENTS`, `MEMBERSHIP`,
  `Roles` and `Permissions` leave `sandloom.sdk`, `sandloom.sdk.authz` and
  `sandloom.shared.authz` with no alias; the atoms come from the consumer's
  generated stub (`<app>.shared.contracts.billing_entitlements_v1`,
  `..._tenancy_membership_v1`). The `sandloom.sdk` beginner tier is 20 names
  (26 with the testing helpers and `client`). `WELL_KNOWN_FACT_OWNERS` is
  gone: `Entitled(name, owner="billing")` names a fact whose name does not
  start with its owner (only that module's fact is accepted), and
  `fake_access_fact(..., owner=)` fakes it; `fake_access_fact` no longer
  stands in for the entitlements contract (`fake_contract`). The archcheck
  atom table is gone too: a class is an atom only by its generated literal,
  and C034 follows a re-exported `ContractRef`. Upgrade:
  `docs/operate/upgrade-1.0.md`.
- **Tenant kind from the assigned tenant authority** (KB-31, KB-37, ADR-0014
  decision 13, owner #7). `tenant_kind` (and so `Account.bound_tenant()`)
  calls a tenant `organization` only when the membership witness of the
  module the root assigned `tenant_ids` (`claim_authorities`) confirms the
  caller's membership; the token's `tenant_ids` alone never does. The
  witness is declared by the provider:
  `@access_check(..., witnesses_membership={"minimum": "member"})` on a
  boolean check binding one `From.org()` and one `From.subject_id()`
  (tenancy's `has_role_at_least` declares it), read once at boot from the
  composition's contract expectations. The membership live-adapter slot no
  longer decides tenant kind. Without an assigned authority or a witness
  the kind is `unknown`, `bound_tenant()` is indeterminate (403
  `tenant_kind_unresolved`) and startup logs a WARNING naming each route
  policy that uses it. **Upgrade:** a root that loads tenancy keeps working
  (the standard map assigns it); a root without `claim_authorities`, or
  with a replacement tenant authority, assigns `tenant_ids` and declares
  the witness on the authority's contract, or states
  `of=Account.org(...)` / `Account.user()`. An allowing witness check
  (`OrgRole`) now records the membership for the request, so
  `OrgRole("admin") & SubscriptionActive(of=Account.bound_tenant())` asks
  2 calls instead of 3 (answer #23).
- **The membership witness is part of the contract** (KB-31b, ADR-0014
  decision 13). A route policy stating `Account.bound_tenant()` now adds the
  assigned tenant authority's witness contract to its module's `consumes`
  (optional, the witness method only; derived at boot, so
  `module.snapshot.json`, the consumer copy and `sandloom add deploy` see it).
  The generated atom literal carries `witnesses_membership`; the contract
  schema refuses an unusable witness at registration (not first at boot); and
  removing a witness or changing its values is an incompatible change
  (SANDLOOM-T004). **Upgrade:** run `sandloom generate`; a provider that drops
  or changes its witness ships a new contract version.
- **A token issuer needs a critical claims contributor** (kb-proto-b035,
  ADR-0014 decision 7). The issuer fields (`email`, `email_verified`) have no
  other writer and no fallback, so the issuing process now refuses the boot
  (SANDLOOM-B035) when the map's issuer registers no claims contributor or
  registers it `critical=False`; before, it booted and minted tokens without
  them (every invitation accept then failed closed). The B035 refusals of a
  root with no map now name the booted root and lead with the map the
  issuer's root must pass; one under a default map whose issuer is not
  composed names that issuer instead of "issuer is None". An installed root
  is suggested only when it registered its map under the new
  `sandloom.composition_roots` entry point group (`sandloom-standard` does,
  for `sandloom_identity`); `STANDARD_CLAIM_AUTHORITIES` now lives in
  `sandloom_standard` and `sandloom_standard.main` still re-exports it. The
  log redactor keeps `issues_tokens=True` / `False` readable. **Upgrade:**
  register your issuer's contributor with
  `add_claims_contributor(..., critical=True)`.

- **`collect_claims` takes no claim value** (kb-sec2-issuer, ADR-0014
  amendment "no claim value from the caller"). `precomputed=` and
  `issuer_claims=` are removed from `CoreRuntime.collect_claims` and
  `CoreFacade.collect_claims`, with no alias: passing either is a `TypeError`.
  The signature is `collect_claims(user_id, issuer_session=None, *, issuer=None)`,
  and every claim of the sealed result is what a registered contributor
  returned in that pass. An `issuer_session` is now accepted only from the
  token issuer `claim_authorities` names (SANDLOOM-R017 otherwise). Identity's
  contributor returns `email` and `email_verified` itself, in its one
  statement (a refresh still runs six), and
  `TokenService.create_tokens(identity_claims=...)` is removed. `sandloom
  check` (`kernel-handles`) now flags a module reaching `._facade` or
  `.claims_contributors`. **Upgrade:** a token issuer of your own returns its
  issuer fields (`email`, `email_verified`) from its own claims contributor
  instead of passing `issuer_claims=`, and drops `precomputed=` (its
  contributor runs in its session); a non-issuer module passes no
  `issuer_session`. Nothing changes for a module that only contributes claims.
- **The kernel ships no generated stub, DTO copy or event schema of a module**
  (KB-22, ADR-0013 decisions 9 and 10; edges C1 to C5 fixed).
  `sandloom.shared.contracts` (the stubs of `billing.credits.v1`,
  `billing.entitlements.v1`, `identity.contact.v1`, `identity.security.v1`,
  `tenancy.membership.v1` and the DTO copies `identity_dto`, `tenancy_dto`),
  `sandloom/shared/events/*.json` and `sandloom.shared.membership` are deleted,
  and `architecture_rules.yml` of a tree of top-level module packages names no
  `shared_package`. A module keeps the stubs and DTO copies of the contracts it
  `consumes` in its own `_generated/contracts/` package, and each producer's
  event schema is in its `module.snapshot.json`; the `sandloom` wheel is the
  same whatever a module changes. `sandloom.shared` keeps `authz`, `guards` and
  `subject`. **Upgrade:** import a contract stub from your own generated home
  (`<module>._generated.contracts.<x_y_v1>`; an application:
  `<app>.shared.contracts.<x_y_v1>`), after listing the contract in
  `define_module(consumes=[...])` and running `sandloom generate`. The member
  event ordering rule (`member_event_action`, `refreshed_state_wins`) is stated
  in the descriptions of the `tenancy.member_*.v1` events
  (`sandloom docs tenancy.member_added.v1`): inline its 15 lines. A view of a
  foreign channel is checked (SANDLOOM-C025) against the producer's
  `module.snapshot.json` when no producer class or exported file is found, and
  `sandloom docs <contract>` reads the installed provider. A stub and a DTO copy
  import `ContractRef` / `dto_copy` from the public `sandloom.sdk.contracts`
  wherever they are written (the kernel home clause of C-GEN-03 is gone).

### Security

- **Operator commands check every answer, hold a split's issuer to its
  `refresh_sessions` declaration, and revoke access tokens once**
  (kb-w7-rev-b, W7 security review M1, M3, M4, L7). `sandloom security
  revoke-sessions` / `force-password-reset` check each owner answer where
  they read it (`operator_owner.answer_problem`), before the next side
  effect: a `require_password_reset` answering a DTO, an `end_sessions`
  answering a count (no longer read as "refresh sessions not applicable") or
  a malformed page of targets stops with SANDLOOM-B039, the batch and the
  `--operation-id` named, never a traceback; a resume replaying the stored
  answer stops the same way and says how to go on (fix the owner, a new
  operation id). The RPC describe answer states the registering module's
  `refresh_sessions` declaration (additive, MAC-bound like the rest, read
  from the loaded descriptors: no I/O), so a CLI process without the issuer
  enforces it too: an issuer that declares refresh sessions and does not
  report them ended fails the command after the kernel revoked the batch's
  access tokens, and one whose `end_sessions` cannot report them is refused
  before anything. Identity's `end_sessions` no longer writes a second
  revocation mark (doubled marks and `core.auth.tokens_revoked.v1` records;
  an issuer cache outage failed the batch before the kernel's unit).
  `grant-admin` without an answer from the `roles` owner (a timeout, an
  unreadable reply) or with an answer that is not a boolean says the outcome
  is unknown and to check with `sandloom admin list`, never a traceback.

- **`sandloom security grant-admin` and `sandloom admin create` / `invite` /
  `list` ask the issuer and the `roles` owner, never half done**
  (kb-proto-operator-b, owner decisions 3, 4, 7 of 2026-11-09, edge B-R4
  fixed). The commands no longer call `identity.security.v1` by name: the
  claim map's `issuer` answers the account side (`account_by_email`,
  `accounts_by_id`, `password_problem`, `set_password_token`,
  `set_password_with_token`, `reissue_set_password`) and the authority of
  `roles` the role side (`is_platform_admin`, `platform_admin_ids`,
  `appoint_platform_admin`, `record_admin_listing`), each confirmed by
  describe before the first side effect, a dry run of `grant-admin` included
  (SANDLOOM-B039 / B040, exit 1; `sandloom admin` now exits 1 for these
  refusals). `grant-admin` (one write, on the `roles` owner) and `admin list`
  (holders joined with the issuer's addresses; "at the provider" for an
  issuer without passwords) work with two different owners; `admin create` and
  `invite`, which make the account and its role in one unit, need one module
  that is both and are refused before anything is read or written otherwise.
  Identity gains `account_by_email`, `accounts_by_id` (DTO `OperatorAccount`),
  `is_platform_admin` and `platform_admin_ids`; `account_standing` and
  `list_platform_admins` stay one release. `SECURITY_CONTRACT` is gone from
  `sandloom.core.cli.admin` and `sandloom.core.cli.security`. Upgrade: where
  the commands run without identity, grant the new method names in
  `RPC_ALLOWED_CALLS` for `identity.security.v1` (`account_by_email`,
  `is_platform_admin`, `platform_admin_ids`, `accounts_by_id` besides the
  ones already granted). examples/oidc-identity: acme_idp gains the lookup and
  role methods (`grant-admin` works there; `admin create` is refused, no
  password methods).

- **`sandloom security revoke-sessions` / `force-password-reset` work with any
  token issuer; access-token revocation is a platform guarantee**
  (kb-proto-operator-a2, owner decision 1 of 2026-11-09, edge B-R5 fixed). The
  commands ask the claim map's `issuer` (`<issuer>.security.v1`:
  `end_sessions`, `require_password_reset`, `list_user_ids` for `--all`) and,
  for `--tenant`, the owner of `tenant_ids` (`<owner>.security.v1`:
  `list_member_user_ids`; tenancy registers `tenancy.security.v1`), each method
  confirmed by describe before any side effect, a dry run with `--user`
  included (SANDLOOM-B039 / B040, exit 1). The kernel then revokes every
  access token of each batch itself, in one unit of the command's own process:
  a durable claim of the batch, an audit row per user
  (`core.security.tokens_revoked`), the mark written before commit and the
  `core.auth.tokens_revoked.v1` record in the same outbox, which every
  service's revocation applier applies to its own cache. No success is
  printed before that unit commits; a cache or database failure stops with
  the batch named and the `--operation-id` to resume. The issuer ends its own
  refresh sessions first (identity: new `end_sessions` returning
  `SessionsEnded{affected, ended}`; `revoke_sessions` stays one release); an
  issuer loaded here that declares `refresh_sessions=True` and does not report
  them fails the command. The report prints one line per kind (access tokens
  revoked; refresh sessions ended or not applicable; external IdP sessions not
  controlled; a new sign-in still possible: a revocation is not a block), and
  `--json` gains `issuer`, `sessions` and `password_reset`.
  `force-password-reset` with an issuer that has no passwords is refused with
  no audit row and no mark. Upgrade: where the command runs in a process
  without the issuer, bind `<issuer>.security.v1` in `SERVICE_BINDINGS`
  (pinned to the issuer's service) and grant `end_sessions` (plus
  `require_password_reset`, `list_user_ids`) in `RPC_ALLOWED_CALLS`; for
  `--tenant`, bind and grant `tenancy.security.v1.list_member_user_ids` instead
  of `tenancy.membership.v1`. The command's process needs its database (core
  chain) for the kernel's unit. examples/oidc-identity names its issuer
  `Authority("acme_idp", module=...)` and gives acme_idp `acme_idp.security.v1`
  (`list_user_ids`, `end_sessions`; no password methods).

- **`<m>.security.v1` is reserved to module `m`; operator owners are resolved
  and confirmed** (kb-proto-operator-a, ADR-0012 decision 1, ADR-0013
  decision 4 amended). Only module `m` registers `m.security.v1`
  (SANDLOOM-B034); the kernel defines no shape for it and every contract rule
  applies. The new resolver `sandloom.core.cli.operator_owner` reads the
  candidate owner of an operator capability from the composition root's whole
  claim-authority map (issuer: sessions, accounts, credentials, email lookup;
  `roles` authority: platform-admin roles; `tenant_ids` authority: member
  enumeration) and confirms each method by describe before the first side
  effect, dry runs included: a missing owner, name, binding, method or
  `RPC_ALLOWED_CALLS` grant refuses with SANDLOOM-B039, a binding to another
  service than the owner's other bindings or a provider of another import path
  with SANDLOOM-B040 (exit 1). The RPC describe answer states the registering
  module's import path (`provider`). `ClaimAuthorities` keeps the declared
  issuer (`declared_issuer`) and the authorities' public names (`names`) in a
  process that does not load them. `Authority(name, module=path)` now keeps
  `name` as the module's public name (the verifier's owner, the
  `<m>.claims.v1` binding a split looks for); the standard map declares
  `identity`, `tenancy` and `billing` this way (its stricter refusal is under
  Breaking changes).

- **SANDLOOM-C034 sees every spelling of a hand-written contract client**
  (kb-rev56-c034, W5+W6 review M1). A ContractRef reached through a module
  alias, a lowercase or star re-export, a local alias or a hand-written
  `ContractRef(...)`, and a client built inline, under an annotation, in a
  function or a class, through an aliased `Contract`, `OptionalContract.client()`,
  a bound method, a constant `getattr` or a helper function (of the file or
  imported from the package) are now compared with the declaration. The
  `__sandloom_atom__` literal exempts a class only in a `_generated/` package.
  A class defined after an import of the same name now shadows it, so a
  hand-written `OrgRole` no longer counts as the generated admin gate
  (SANDLOOM-C022). Upgrade: a hand-written Requirement that `sandloom check` now
  reports states the declared `tier`, `category` and `risks()`, or uses the
  generated atom.

- **An unknown feature or limit is never a deny that `Not` turns into an
  allow** (KB-33c, C-B5, G-AUTHZ-12). Billing has no per-plan features or
  limits catalogue yet, and its `billing.entitlements.v1.has_feature` /
  `is_within_limit` answered `False` for every organization. So
  `Not(Feature(...))` and `~WithinLimit(...)` allowed. Both now raise the new
  `AccessUnknown` (`sandloom.sdk.authz`, advanced), a 501 contract error
  that reaches local and RPC callers as the same class. The generated atom
  maps it to an indeterminate 501 `access_unknown` inside the algebra, so
  `Not` never allows and `Or` allows only on another branch. With
  `Account.user()` the atoms still read the claims with zero I/O. The
  catalogue is a later task, and `Feature` / `WithinLimit` stay supported.
  A provider with its own catalogue returns `True` / `False` and raises
  `AccessUnknown` when it has no answer. Upgrade: an organization gate on
  billing's `Feature` / `WithinLimit` that denied with 403 / 402 now answers
  501. Gate it with a provider that has a catalogue.
- **`Account.user()`: an absent features or limits claim is unknown, not a
  deny** (KB-33d, an amendment of G-AUTHZ-12, ADR-0014 decision 15). This is
  a behaviour change. Billing writes no `features` / `limits` claim (it has no
  catalogue yet). The generated `Feature` / `WithinLimit` read the absent
  claim as a deny, so `~Feature("x", of=Account.user())` allowed. They now
  decide from the token in three ways, still with zero I/O:
  - A present mapping is the complete entitlements snapshot. An entry it
    lists decides, and an entry it does not list denies.
  - The whole claim absent is an indeterminate 501 `access_unknown`. When
    its authority failed at the mint it is 503 `claim_authority_failed`.
  - A claim that is not a mapping, or an entry of the wrong type (a flag
    that is not a boolean, a limit that is not an integer), is 501
    `access_unknown`.

  `Not` never allows on an unknown, and `Or` allows only on another branch.
  A claim authority of `features` / `limits` writes the whole mapping or
  none. The kernel atoms keep the old reading until KB-34 removes them.
  Upgrade: a personal-account gate on billing's `Feature` / `WithinLimit`
  that denied with 403 / 402 now answers 501 until a catalogue writes the
  claims, and its `Not` no longer allows.
- **`Subscribed(statuses=...)`: an absent subscription status is never a
  deny that `Not` turns into an allow** (KB-33e, an amendment of
  G-AUTHZ-12). Billing's generated `Subscribed` with explicit `statuses=`
  (or another declared `claim_key=`) read the token's `subscription_status`
  verbatim and denied when it was absent, without asking why. So
  `~Subscribed(statuses=..., of=Account.user())` allowed when billing failed
  at the mint. The verbatim read now follows the KB-33d rows, still with
  zero I/O:
  - A status present decides: among `statuses` allows, any other denies 402.
  - Removed by the trusted view for a reason a refresh or a retry may change:
    401 `token_policy_outdated` / 503 `claims_policy_mismatch`, as before.
  - Absent because its authority failed at the mint: 503
    `claim_authority_failed`.
  - Absent otherwise (billing ran and wrote none, the view removed it as
    unassigned or unvouched, a token without provenance), or a value that is
    not a string: 501 `access_unknown`.

  `Not` never allows on these, and `Or` allows only on another branch. The
  default path (no `statuses=`) is unchanged: a status billing did not
  vouch for is asked live, 503 without a live check. Upgrade: a
  `Subscribed(statuses=..., of=Account.user())` gate on a token without the
  claim answers 501 or 503 instead of 402.
- **`Subscribed()`: a status the trusted view removed is never a deny that
  `Not` turns into an allow** (KB-33f, G-AUTH-26, an amendment of
  G-AUTHZ-12). On its default path (no `statuses=`), billing's generated
  `Subscribed` read a `subscription_status` the view removed as outdated or
  mismatch as an absent status and denied 402, so
  `~Subscribed(of=Account.user())` allowed on an untrusted claim. The kernel
  atom it replaces answered 401 / 503. Both paths now share one check, with
  zero I/O and before the fact is looked up:
  - Removed as outdated: 401 `token_policy_outdated`. Removed as mismatch:
    503 `claims_policy_mismatch`.
  - Removed for another reason (unassigned, another authority's digest)
    while billing vouched for the token: 501 `access_unknown`.

  Billing failed at the mint is still asked live (503 without a live check).
  Otherwise billing's rule reads the claim, so an absent status from a
  billing that ran (no customer) still denies 402. Upgrade: nothing; a
  token minted before the claim policy now gets the 401 that one refresh
  fixes, instead of a 402.
- **`Subscribed()` and `Subscribed(statuses=...)` agree** (KB-33g, G-AUTH-12,
  an amendment of G-AUTHZ-12). The owner's decision: `statuses=` changes
  the accepted statuses, not the trust rules. Before, a user with no billing
  customer (billing's `subscription_claims()` returns `{}`) was denied 402
  by `Subscribed()` but got 501 from `Subscribed(statuses=...)`. Both reads
  of billing's generated `Subscribed` for `Account.user()` now share one
  trust rule, with zero I/O beyond billing's declarative rule for a present
  status:
  - Billing's own claim proven absent is billing's 402 on both. Proven means
    the key is the fact's claim, the verifier's map assigns it to billing,
    billing is in `claims_sources` and not in `claims_sources_failed`, the
    token's `cpv` entry for the key is the digest the verifier accepts for
    billing, and the view removed nothing. An absent key never matches a
    status, so `statuses={"none"}` does not match it.
  - A status present that billing vouched for decides: outside the accepted
    statuses it denies 402.
  - Billing failed at the mint: 503 `claim_authority_failed` on both. The
    default read no longer asks billing live.
  - No authority assigned for the key, another authority, billing not run,
    no `cpv` or another policy's digest, a token without provenance, removed
    by the view as unassigned or unvouched, another declared `claim_key=`,
    or a value that is not a string: 501 `access_unknown` on both.
  - The view's 401 `token_policy_outdated` / 503 `claims_policy_mismatch`
    stay as they were.

  `~Subscribed` allows only on a proven deny. `Not`, `Or` and `And` never
  allow on an indeterminate. Features, limits and application claims are
  unchanged. Upgrade: with billing failed at the mint, `Subscribed()`
  answers 503 until the user signs in again instead of asking billing live.
  An absent status on a token without provenance or `cpv` answers 501
  instead of 402. A user with no billing customer gets 402 from
  `Subscribed(statuses=...)` instead of 501.
- **An absent claim is a deny only where its fact owner declares it**
  (KB-33h, G-AUTH-12, G-AUTHZ-12). Provenance proves which authority ran at
  the mint, not that a claim it did not write means "no". KB-33g read the
  primary claim of any owner's `AccessFact(atom=...)`, proven absent, as that
  owner's deny, so a third-party contributor that had not yet computed a
  claim let `~Atom(of=Account.user())` allow. `AccessFact` gains
  `absent_claim="unknown" | "deny"`, default `"unknown"`: a proven absence
  is 501 `access_unknown`, and `Not` over it never allows. With `"deny"` it
  is the fact's definite deny with the fact's own `deny_category`, only for
  its primary claim, and only when every KB-33g provenance condition holds.
  The field travels in the generated atom's literal, the contract's describe
  document and the `<owner>.facts.v1` descriptor. A literal or descriptor
  without it means `"unknown"`. A provider that withdraws `"deny"` fails the
  contract compatibility check. Billing's `subscription.active` declares
  `"deny"`, so `Subscribed` is unchanged. Upgrade: a module whose
  `AccessFact(atom=...)` relied on the 402 / 403 for a user its contributor
  wrote no claim for sets `absent_claim="deny"` if absence really means "no",
  then runs `sandloom generate`. Consumers run `sandloom generate` to pick up
  billing's declaration; until then a stub without the field answers 501
  for a user with no billing customer.
- **The mint issuer binding; claim atoms honour the trusted view** (kb-rf-trust,
  ADR-0014 amendment "W2+W3 review fixes"). `collect_claims(precomputed=...)`
  and `collect_claims(issuer_claims=...)` are accepted only when the `issuer=`
  contributor's module is the `claim_authorities` issuer (short name and import
  path); another authority, a same-named module or a process whose map names
  no issuer gets SANDLOOM-R017 (it was a 503 or, for an authority's own keys,
  accepted). `Subscribed`, `Feature` and `WithinLimit` answer the view's 401
  `token_policy_outdated` / 503 `claims_policy_mismatch` instead of a definite
  deny; a split verifier reads "authority failed at the mint" from the
  verifier's map (503, not a deny `~` inverts). An installed `previous=`
  module must carry its own name (SANDLOOM-B035); the verified-token cache
  marker covers the owner names. `TenantScope` no longer answers a
  `tenant_ids` grant the view dropped from a token it had parsed before.
  Upgrade: nothing for an issuer that is the map's; a module that passed
  `precomputed` / `issuer_claims` without being the issuer stops doing so.

- **Sealed mint, service tokens, test tokens** (KB-12, ADR-0014 decision 5,
  owner answer #13; SANDLOOM-R017). `collect_claims` returns a sealed,
  read-only result, the only carrier of a token's protected claims (`roles`,
  `permissions`, `tenant_ids`, `email`, `email_verified`, the billing claims
  and every key of `claim_authorities`), tenant selectors (`tenant_id`,
  `org_id`), provenance (`claims_sources`, `claims_sources_failed`) and
  `cpv`. `create_access_token(data, claims=sealed)` refuses any of them in
  `data`, an unsealed or spread result, and a `data` key overriding a sealed
  claim. `collect_claims(issuer=...)` takes one of the issuer's own
  registered claims contributors (the issuer is the module that registered
  it, never a name); `precomputed` is accepted only with the issuer's
  session, for its own contributors and keys the map assigns to it. New:
  `create_service_token` (`sandloom.sdk.security`), a token that
  authenticates and that every `Role`, `Perm`, platform and `TenantScope`
  gate denies; `mint_test_token` and `sealed_claims` (`sandloom.sdk.testing`)
  mint through the kernel test authority, which, like `as_user`, exists only
  while the testing plugin or harness is active and refuses anywhere else.
  **Upgrade:** (1) an issuer mints `create_access_token(data={"sub": ...,
  "token_type": "access", "auth_time": ...}, claims=await
  core.collect_claims(user_id, session, issuer=<its contributor function>,
  ...))` instead of spreading the result into `data`, and passes
  `issuer=<contributor>` where it passed `issuer="<module name>"`; (2) a
  service or machine token that put no protected claim in `data` keeps
  `create_access_token`, one that needs none of the user's rights uses
  `create_service_token`; (3) a test that hand-assembled protected claims,
  provenance or `cpv` for `create_access_token` uses
  `mint_test_token({...})` (or `as_user(...)`), and a test faking
  `collect_claims` returns `sealed_claims({...})`; a stated `claims_sources`
  is checked against the composition's map, `cpv=None` mints a token
  without `cpv`; (4) a script that ran `as_user` outside pytest mints
  with `create_service_token`.
- **Access-bearing contracts have one provider** (KB-13, ADR-0014
  decision 6; edge A19 started; SANDLOOM-B034 widened). A contract the
  authorization layer asks to decide access is registered in-process only
  by the module its first segment names, or by the one the composition
  root assigns with the new `create_app(access_providers={contract:
  module})`, checked by import path (a namesake module from another path
  is refused). Access-bearing means a key of `access_providers` or the
  `service` of any adapter in the live-adapter table, a custom one
  included; every other contract name keeps the first-registrant rule.
  Remotely, `SERVICE_BINDINGS` pinned to the provider's `service_id` is
  the assignment. Checked at boot only (before and after the module load,
  and once more before the app serves), never on a request. **Upgrade:** a
  module that serves another module's access-bearing contract in-process
  (for example a replacement for `tenancy.membership.v1`, or the contract
  of a custom live adapter) now refuses the boot with SANDLOOM-B034;
  assign it in the composition root:
  `create_app(..., access_providers={"tenancy.membership.v1": "acme_orgs"})`.
- **One trusted view per verified token; one platform admission; per-key
  `cpv`** (KB-11, ADR-0014 decisions 3 and 4, amended 2026-11-09; edges
  B-S1, B-S2 fixed). `decode_token` reduces every verified access token
  once, cached with it, to the claims the composition's map trusts: a
  protected key counts only when its authority (current, or the one
  `previous=` the map declares) is named by the token's per-key `cpv`
  digest of `(key, assigned import path)` and ran at the mint
  (`claims_sources`, not failed). `UserContext`, `Role`, `Perm`,
  `TenantScope` and both platform gates read only the view.
  `require_platform_admin` and the platform console's operator gate share
  one admission: `roles: admin` from the authority the map assigns, never
  from a source named `identity`. An untrusted key answers 401
  `token_policy_outdated` where one refresh fixes it, 503
  `claims_policy_mismatch` where issuer and verifier run different maps
  (`Or` picks 401 > 503 > 501). A remote `<m>.claims.v1` answer now names
  the module serving it; the issuer refuses one naming another module, or
  none, for an authority of its map, so the pinned `service_id` proves the
  service and the answer proves the module. New: `Authority(name,
  module=, previous=)` and `LegacyClaimsTokens(until=)` in
  `sandloom.sdk.app`, `create_app(legacy_tokens=...)`,
  `UserContext.untrusted_claims`. **Upgrade:** (1) upgrade every service
  providing a `<m>.claims.v1` before the token issuer; (2) tokens minted
  before this release carry no `cpv`: without a compatibility window every
  client refreshes once (401 `token_policy_outdated`); to roll out without
  that, pass `legacy_tokens=LegacyClaimsTokens(until="<UTC time the last
  old issuer stops>")` to `create_app` in every service of the profile,
  then remove it once `until + ACCESS_TOKEN_EXPIRE_MINUTES +
  JWT_LEEWAY_SECONDS` has passed (accepted risk G-RISK-14; it ends by
  itself, is never extended, and is counted in
  `claims_policy_legacy_tokens_total`); (3) a test minting a raw token with
  `create_access_token` stamps the kernel test authority (`cpv` and
  `claims_sources` of `sandloom.core.auth.claims_view.TEST_CPV` /
  `TEST_AUTHORITY`) or uses `as_user` / `make_user_headers`, which do;
  (4) to move a key to another authority, deploy
  `Authority("<path>", previous=Authority("<name>", module="<old path>"))`
  first (ADR-0014 decision 4).
- **A consumer-only install is checked from its own expectations; no
  expectation is never a warning** (KB-21, ADR-0013 decisions 3 and 4,
  closes D4). The startup compatibility check now reads what a caller
  expects of each remote contract from the `<stem>.describe.json` its
  module ships beside the generated stub (`_generated/contracts/`, narrowed
  to the methods its composed `consumes` lists), then
  `CONTRACT_SNAPSHOT_PATHS`, then the provider's package; `<m>.claims.v1`
  and `<m>.facts.v1` are held to the kernel's own schema. A required remote
  contract with no expectation (or with a hand-edited one) used to be
  logged as a WARNING and skipped, also under `CONTRACT_COMPAT_CHECK=strict`;
  now `strict` refuses startup before any probe
  (`ContractUnverifiedError`) and `ready` fails `/ready` with
  `contract_unverified`. The expectations are resolved once at startup:
  `/ready` reads no file, and a contract call sends the same requests as
  before. **Upgrade:** a service whose `SERVICE_BINDINGS` names a contract
  it has no expectation for (no consumer copy, no snapshot in its image,
  no `CONTRACT_SNAPSHOT_PATHS` entry) now fails `/ready`: run
  `sandloom generate` in the consuming module, ship the provider's
  snapshot, or declare the client `optional=True`.
- **A token issuer without claim authorities refuses the boot; the issuer's
  fields pass the mint check; plan atoms answer 503 while billing is down**
  (W1 review of KB-10). A composition that loads an `issues_tokens=True`
  module with no `claim_authorities` map (the lean `sandloom.main` with
  identity installed) now refuses at startup (`SANDLOOM-B035`) instead of
  running an app whose every login is refused (503); a process with no
  issuer still boots. `email` and `email_verified` are the map's issuer's:
  a map that assigns them to another module (or names them without an
  issuer) refuses the boot, a map with an issuer that names neither assigns
  them to it, and identity writes them through the mint check
  (`collect_claims(issuer_claims=...)`, new on `CoreFacade` and
  `CoreRuntime`), never after it. `Feature` and `WithinLimit` on the user's
  token answer indeterminate 503 when the claim's authority failed at the
  mint (`claims_sources_failed`), so `Not` cannot invert it; a billing that
  ran and granted nothing still denies. The resolved
  `ClaimAuthorities` mappings are read-only.
  **Upgrade:** run every process from a root with a map. In a framework
  checkout or worktree without a `.env`, export
  `SANDLOOM_COMPOSITION_ROOT=sandloom_standard.main` (`.env.example` sets
  it), or `sandloom generate`, `sandloom migrate`, the gates of
  `sandloom test` and the other commands that build the app refuse with
  `SANDLOOM-B035` (the pytest suites pick the standard root in the root
  `conftest.py`); run the API
  as `uvicorn sandloom_standard.main:app`. An application root composing an
  issuer passes `create_app(claim_authorities={...})` (`sandloom new` writes
  it). A map entry giving `email`/`email_verified` to a module other than the
  issuer is removed or given to the issuer.
- **Claim authorities: the composition root says who may write each
  protected token claim** (ADR-0014 decisions 1, 2, 7; KB-10). New
  `create_app(claim_authorities={key: module, ..., "issuer": module},
  default_claim_authorities=...)`: each protected claim (`roles`,
  `permissions`, `tenant_ids`, `email`, `email_verified`,
  `subscription_status`, `plan_code`, `features`, `limits` and every key the
  map names) is kept at the mint only from its authority, the module loaded
  from the assigned import path or its `<m>.claims.v1` binding; a module
  merely named like it is not it. A contributor writing a protected claim it
  is not assigned, or a reserved key (now also `cpv`), is a violator: an
  optional one loses its whole result (`claims_sources_failed`, an ERROR log,
  the counter `claims_contributor_violations_total`) and the login succeeds
  with the authorities' values; a critical one refuses the mint (503) naming
  itself. This replaces the "any foreign key refuses every mint with 503"
  rule, so one buggy optional module no longer denies every login. Startup
  refuses an assignment the composition cannot honour (`SANDLOOM-B035`, which
  now covers both of the issuer's startup checks): in the issuing process an
  authority neither loaded nor bound (a typo is named as one), loaded from
  another path, loaded without a contributor, or non-critical for a claim
  other than the four billing claims; an `issues_tokens=True` module that is
  not the map's `issuer`, or the reverse. Billing stays non-critical, so a
  billing outage still mints a login (its claims absent, the subscription
  check escalating to the live fact). The kernel holds no default map:
  `sandloom_standard.main` passes the standard one as
  `default_claim_authorities`, kept only for the batteries in the
  composition (loaded, or bound through `<m>.claims.v1`); `sandloom new`
  writes the app's map (`CLAIM_AUTHORITIES`) into `<app>/asgi.py`.
  `CoreFacade.claim_authorities` (new, read-only) is the resolved assignment;
  it is made once, by `create_app`.
  **Upgrade:** a root that composes identity (or any issuer whose critical
  contributor writes `roles`) must assign the claims, or every mint refuses
  with 503 and startup logs that no map is set: run `sandloom_standard.main`
  (`SANDLOOM_COMPOSITION_ROOT=sandloom_standard.main`, the shipped profiles
  already do), or add to your own `asgi.py`
  `create_app(..., claim_authorities={"issuer": "sandloom_identity", "roles":
  "sandloom_identity", "permissions": "sandloom_identity", "email":
  "sandloom_identity", "email_verified": "sandloom_identity", "tenant_ids":
  "sandloom_tenancy", "subscription_status": "sandloom_billing", "plan_code":
  "sandloom_billing", "features": "sandloom_billing", "limits":
  "sandloom_billing"})`, keeping only the modules you compose. A custom
  module that writes one of these claims is assigned it, or stops writing it;
  a binding of a rights authority must not set `"critical": false`.
- **The kernel applies durable token revocations in every service; the token
  issuer must end its sessions on a block** (ADR-0012 decision 5). The durable
  consumer of `core.auth.tokens_revoked.v1` moved from identity into the
  kernel: every composition registers it as `auth@tokens_revoked` in its own
  group, `sandloom:auth@tokens_revoked@<SANDLOOM_SERVICE_NAME>`, so a mark
  that failed after commit is re-applied in every service whether identity
  is loaded there or not (identity's `sessions@tokens_revoked` is gone).
  There is no fallback to the database identity: on a shared event bus
  (`EVENT_BUS_BACKEND=streams|redis`, or `auto` in prod) a process without
  `SANDLOOM_SERVICE_NAME` refuses to start in every entry point (app, worker,
  `sandloom migrate`, the configured CLI commands) with
  `INVALID_CONFIGURATION`, in every environment. The in-process memory bus
  needs no name (group `…@local`). `/ready` now also fails, naming the
  consumer, when the applier is needed and missing or not running, when the
  oldest pending `core.auth.tokens_revoked.v1` / `core.auth.user_blocked.v1`
  event is older than `ACCESS_TOKEN_EXPIRE_MINUTES`, or when one is
  dead-lettered; a younger backlog stays ready, exported as
  `sandloom_consumer_lag_seconds` and logged at WARNING above half the bound.
  A module declared `issues_tokens=True` must register a durable consumer of
  `core.auth.user_blocked.v1`, or declare
  `define_module(..., refresh_sessions=False)` (new, recorded in
  `module.snapshot.json`, shown by `sandloom doctor` and
  `/diagnostics/core`); startup refuses an issuer with neither, and a
  declaration contradicted by a refresh route, a session table or such a
  consumer (`SANDLOOM-B035`). **Upgrade:** set `SANDLOOM_SERVICE_NAME` in
  every process on a shared bus — the same value for all replicas of one
  service, a different one for every other service (the shipped compose
  profiles and `sandloom add deploy` already do; T014 refuses two services
  of one profile with one name). A custom token issuer without a block
  consumer adds one or declares `refresh_sessions=False`. Drop any operator
  pin of the old `identity:sessions@tokens_revoked` group; its pending
  entries are re-applied by the new group from the stream (idempotent).
  Once every service runs this version, delete that group, which nothing
  reads any more:
  `redis-cli XGROUP DESTROY <EVENT_STREAM_PREFIX>core.auth.tokens_revoked.v1 identity:sessions@tokens_revoked`,
  then `sandloom streams release-group core.auth.tokens_revoked.v1
  identity:sessions@tokens_revoked` (operator reference, *The retired
  identity group*).
- **`SANDLOOM_SERVICE_NAME` now names a consumer group.** It used to be a
  label only (consumer ids, the subscription inventory, diagnostics). It now
  also names the kernel's revocation applier group,
  `sandloom:auth@tokens_revoked@<SANDLOOM_SERVICE_NAME>`. **Upgrade:** two
  services that shared one label now share one applier group, and each
  misses part of the other's revocations. Give every service its own name,
  the same for all its replicas. Within one profile SANDLOOM-T014 refuses a
  shared name; across profiles nothing detects it at runtime (a recorded
  gap of G-REVOKE-26).
- **A shared event bus selected through `INFRA` now needs
  `SANDLOOM_SERVICE_NAME` too.** The applier decided "shared bus" from
  `EVENT_BUS_BACKEND` alone. With `INFRA={"eventbus": {"default": {"driver":
  "streams"}}}` and `EVENT_BUS_BACKEND=auto` outside production, unnamed
  services shared the group `…@local`, split revocations, and `/ready` stayed
  green. The decision now follows the resolved driver of the `default`
  eventbus instance (`INFRA` applied); every driver but `memory` is shared,
  and an `INFRA` eventbus that cannot be merged counts as shared.
  **Upgrade:** a process that selects Streams or Pub/Sub through `INFRA`
  sets `SANDLOOM_SERVICE_NAME`, or it refuses to start.
- **`/ready` counts revocation dead letters fail-closed.** A failed
  dead-letter read made `/ready` report zero, and only the oldest 100 DLQ
  entries of all groups were counted. Now the whole DLQ is counted for this
  service's groups, paged, up to 10,000 entries. A failed read, or a longer
  queue, is an unknown count, and an unknown count is not ready. The read
  runs at most once per `HEALTH_CACHE_TTL_SECONDS` however many probes
  arrive, and `sandloom_consumer_lag_seconds` returns to 0 once the backlog
  clears.
- **Identity's and billing's production refusals stop every process, not only
  the API.** identity without `TWOFA_ENCRYPTION_KEY` in prod, identity without
  `JWT_SECRET` (any environment; issuer-only with an asymmetric `JWT_ALGORITHM`),
  and billing on the implicit fake PSP in prod were refused only by critical startup tasks in the
  ASGI lifespan: the Celery worker, beat, `sandloom migrate` and the operator
  commands (`outbox`, `streams`, `projection`, `sagas`, `backup`, …) built and
  ran. The modules now refuse while they register, and the loader turns a
  module's `SystemExit(reason)` from `register` / `setup` into the kernel's
  `[core.config] Invalid configuration: module <name>: <reason>` (exit status
  1), in every entry point that builds the composition; an optional or
  aggregated module load cannot carry on past it. `sandloom config dump` still
  builds no composition. **Upgrade:** a deployment that ran its worker, beat or
  migrate one-shot without these settings must give them the same module
  environment as the app (the shipped compose profiles already do).
  `ConfigurationError` now lives in `sandloom.core.config.common` (still
  importable from `sandloom.core.app_factory`).
- **A module registers claims, facts and their contracts only under its own
  name** (`SANDLOOM-B034`). An access fact whose `owner_module` is another
  module, a claims contributor given `owner=` naming another module, and
  another module's `<m>.claims.v1` or `<m>.facts.v1` contract now refuse the
  module's load and the boot. So does any of them registered outside a
  module's registration (a direct call on the core from a startup task or the
  composition root). Before, the kernel took the name as given: a module could
  answer another module's facts, become the owner of `identity.claims.v1`, or
  be stamped `identity` in `claims_sources`. Over RPC, a consumer drops a fact
  that `<m>.facts.v1` describes under another `owner_module` and logs
  `SANDLOOM-B034`. **Upgrade:** give each `AccessFact` the registering
  module's short name as `owner_module`; drop `owner=` from
  `add_claims_contributor`; register facts, contributors and these contracts
  from the module's `register()` or `setup=`, never on the core directly.
  Tests that register on a bare `CoreFacade` wrap the calls in
  `with core.module_registration("<module>") as api:` and call `api`.

- **A token claim has one owner, and no claims contributor writes another's
  claim or a reserved key.** A second module writing a key an earlier module
  wrote (identity's `roles`, say), or any module writing a key the kernel
  stamps or reads as the subject's structure (`claims_sources`,
  `claims_sources_failed`, `sub`, `user_id`, `provenance_authoritative`,
  `claims`, `tenant_id`, `org_id`, `iss`, `aud`, `exp`, `nbf`, `iat`, `jti`,
  `iat_us`, `auth_time`, `token_type`), aborts minting with `503`, local or remote. Before, the last
  writer won: a module could put `roles: ["admin"]` in a token stamped with
  identity and pass the platform administrator gate, override `user_id` and
  revocation fields, or write `tenant_id` and bind a foreign tenant. **Upgrade:** a contributor that returned one of these keys
  must drop it; return values as top-level claims your module owns instead of a
  nested `claims` mapping. A nested `sub`, `roles` or `permissions` cannot move
  up unchanged (reserved, or identity's): rename it and update its readers.
- **The log redactor masks every setting `sandloom config dump` masks.**
  `TWOFA_ENCRYPTION_KEY`, `SENTRY_DSN` and `S3_ACCESS_KEY_ID` passed the log
  redactor (a log extra or a logged mapping key) in clear while `config dump`
  redacted them. Both now judge a name by one rule
  (`guardrails.is_secret_name`), and the log redactor keeps its broader
  substring markers on top. Lookup keys such as `operation_key`,
  `idempotency_key` and `dedupe_key` stay readable in logs and audit data.
- **The admin console serves in front of the composition's assigned issuer,
  not a module named `identity`** (KB-41, ADR-0012 decision 4, owner's X4).
  `/admin/config.json` answered 503 unless the manifest listed a module
  `identity`. It now reads the claim-authorities map's `issuer` and the login
  entry that issuer declared on its registration, both written into
  `admin-manifest.json` by `sandloom generate` (new `issuer` field:
  `{"module", "login_entry"}`, `null` without an assigned issuer), and
  serves `issuer` and `login_entry` in `config.json`. No issuer, or an issuer
  that declares no login entry, is a 503 naming the fix (the console never
  signs in through a guess); a login entry that is not a route path of the
  application (a URL, `//host`, `..`, a query) is refused at registration,
  at `sandloom generate` (the issuer's own package must serve it with `POST`)
  and again by the console. The issuer is never taken from the `iss` of a
  token, which is unverified input. Upgrade: declare
  `define_module(..., issues_tokens=True, login_entry="/auth/login")` on your
  token issuer (the bundled identity module does), then run
  `sandloom generate` (or `sandloom admin export`) and restart. New public
  API: `define_module(login_entry=)`, `ModuleDescriptor.login_entry` and
  `sandloom.sdk.module.GenerationIssuer` (`GenerationInput.issuer`).
  The console UI still requires the manifest to list `identity`
  (a follow-up).

### Added

- **`ModuleAPI.claim_owner(key)`** (KB-proto-operator-b2). The public name of the
  module the composition's `claim_authorities` assigns a protected claim key, or
  `None`. Call it when a startup task runs, not from `setup` (the map is installed
  after the modules register). The admin console's first-administrator check asks
  `claim_owner("roles")`'s `<owner>.security.v1` (`platform_admin_exists`) and is
  skipped, with a debug line, when there is no owner or it lacks the method.
  `sandloom admin create --invite` and `admin invite` build the set-password link
  on the composed application's served `set_password_page` route (the console names
  it only while it serves it), else on `FRONTEND_URL`'s reset page, else refuse; no
  setting name is read. The development start page names no module command.
  `claim_owner` answers only a name the process can vouch for (declared in the map,
  an installed distribution's, or a module loaded here from that path), never an
  import path's last segment. The link page counts only when the module that serves
  the console (`/admin`) mounted it; two routes of that name are refused before
  anything is done. The console's first-administrator check holds the owner to
  the shape it expects (no argument, a yes/no answer) and skips quietly, with the
  debug line, when the provider is unreachable, withholds the grant or lacks the
  method over RPC. `ADMIN_CONSOLE_ENABLED` is the console's declared deploy line:
  `sandloom add deploy` writes it for the service that loads the console only, and
  `sandloom new` only with `--with admin`; the starter environment of identity and
  billing now equals their declared deploy lines (adds `REFRESH_TOKEN_EXPIRE_DAYS`
  and `BILLING_DENY_ON_PAST_DUE`).

- **`sandloom check` reads atom metadata** (ADR-0014, KB-32, H-20). The gate-order,
  sensitive-route (C022) and account-route (C027) rules resolve an imported atom
  name to the file that defines it and read its `__sandloom_atom__` literal, so a
  third-party atom with an organization bind, an account bind or an admin risk is
  recognised with no name in a list (`ORG_ATOMS`, `BILLING_ATOMS` and the
  `require_org_role` pattern are gone; the kernel's own atoms are read through a
  transitional table KB-34 deletes with them). The gate-order rule also reads
  `module_router()` routes. New rule `handwritten-access-check`
  ([SANDLOOM-C034](https://sandloom.dev/docs/reference/error-codes/#sandloom-c034)): a hand-written
  class calling a declared access check with another tier, category or risk than its
  declaration is an error. A hand-written `require_org_role`-style dependency is no
  longer tagged by name: state `sensitive("admin")` on its routes.
- **A provider down is an indeterminate 503 inside the algebra** (ADR-0014
  K5, KB-35). A generated access check whose bound provider is unreachable,
  fails or times out (`remote_service_unavailable`, `rpc_timeout`) is
  indeterminate 503 `owner_unavailable`: `OrgRole("admin") |
  SubscriptionActive(of=...)` with tenancy down allows only on a subscription
  that allowed, `~OrgRole(...)` never allows. Each such branch logs a warning
  on `sandloom.access` and counts `access_indeterminate_branch_total`, even
  when a sibling allows. An RPC authentication or allowlist refusal
  (`rpc_caller_forbidden`, `rpc_auth_*`, ...) stays an error. Before, the
  outage escaped the algebra as an HTTP 503 even where another branch allowed.
- **Per-atom request session; describe at boot** (ADR-0014 K6, KB-36).
  `Requirement.needs_request_session()` (default: any tier above claims, as
  before) decides whether `require()` opens a database session; a generated
  contract check answers False (its provider runs in its own unit), so a
  policy made of claims and contract checks opens none. The boot probe now
  describes every remote binding, not only those with a known snapshot, and
  seeds the RPC proxy's describe cache: one `GET` per binding at start, no
  describe `GET` on a first request (also with `CONTRACT_COMPAT_CHECK=off`,
  through `sandloom.core.rpc.describe_remote_bindings`). Nothing to change in
  callers: a custom `Requirement` keeps the tier rule unless it overrides the
  method.
- **Contract-anchored access checks** (ADR-0014 decisions 8 to 12, KB-30).
  A provider marks a boolean contract read with
  `@access_check("OrgRole", bind={"organization_id": From.org(param="org_id"),
  "user_id": From.subject_id()}, values=..., risk=..., category=...)`
  (`sandloom.sdk.authz`, advanced); `sandloom generate` writes the typed atom
  beside each consumer's stub (a `ContractCheck` subclass carrying the
  declaration as a literal, and a `ClaimFactCheck` subclass for an owner's
  `AccessFact(atom=...)` named with `claim=`), evaluated by one generic
  kernel evaluator: the same provider method, arguments and unit as the
  kernel atom, equal decisions and I/O mono and split (the authorization
  stand is a CI count test). A literal the provider no longer matches is
  indeterminate 501 `contract_mismatch` inside the algebra. The declaration
  is part of the describe document and snapshot: removing, re-binding or
  lowering the risk of one is incompatible (SANDLOOM-T004). Tenancy declares
  `OrgRole` on `has_role_at_least`; billing declares `SubscriptionActive`,
  `Credits` (the new read `has_credits_at_least`, the query of
  `get_credit_balance`) and the claim atom `Subscribed`, whose `statuses=` and
  `claim_key=` are bound to billing's declaration and which is 501 when
  billing is neither loaded nor bound. The kernel atoms stay; nothing to
  change in callers.
- **`Feature` and `WithinLimit` as billing's generated atoms** (ADR-0014
  decision 15, KB-33). A provider declares the claim atom of an access check
  with `@claim_atom("Feature", claim_key="features", entry="key")` (and
  `below="used"` for a limit) placed above `@access_check`
  (`sandloom.sdk.authz`, advanced; evaluated by `ClaimReadCheck`). Billing
  declares `Feature` and `WithinLimit` on the new reads
  `billing.entitlements.v1.has_feature(tenant_type, tenant_id, key)` and
  `is_within_limit(tenant_type, tenant_id, key, used)`. For `Account.user()`
  the generated atom reads the claim with zero I/O and gives the kernel
  atom's decisions where the token carries a well-formed claim (an absent or
  malformed one is 501 since KB-33d, under Security). For an organization account it
  asks billing live with its parameters, which now reach the owner over
  internal RPC too. Billing's plans declare no features or limits yet, so
  both reads answer `False`. The kernel atoms stay; nothing to change in
  callers.
- **Modules declare their own settings** (ADR-0015, KB-50).
  `define_module(..., settings=InventorySettings)` (or
  `api.declare_settings(InventorySettings)` in a hand-written `register`)
  takes a plain pydantic `BaseModel` whose fields are aliased to their
  environment names (`Field(alias="INVENTORY_RESERVE_TTL_SECONDS")`, secrets
  as `SecretStr`); metadata are `ClassVar` class attributes holding
  `SemanticSetting`, `Risk` and `RemovedSetting`, and production checks are
  `model_validator`s reading `info.context` (`environment`, `accepts_risk`,
  a read-only `kernel`, `module`). The model is validated from the process's
  one read of the environment before anything else of the module registers
  and before `setup`; an invalid value stops every entry point that builds
  the composition with `INVALID_CONFIGURATION` and exit 1, an optional
  module included (`ModuleSettingsError`, a `ConfigurationError`). After the
  load pass one check refuses an environment name declared twice by the
  kernel and a loaded module or by two loaded modules (`SANDLOOM-B036`), a
  loaded module's removed setting at a live value, and in prod a near-miss of
  any declared name; it logs a module's semantic setting weaker than its
  profile value (`CONFIG OVERRIDE`, `sandloom_config_override_active`). Read
  the values with `settings_of(InventorySettings)` inside a request, a task
  or `setup`: a read at import raises, and the import audit fails it. New
  advanced names: `settings_of`, `SemanticSetting`, `RemovedSetting`, `Risk`
  (`sandloom.sdk.module`); `override_settings`, `validate_settings`,
  `ModuleSettingsError` (`sandloom.sdk.testing`). The bundled modules keep
  their settings in the kernel until their own ports (KB-52..KB-54), and a
  module's risk id `<module>.<name>` is accepted by `SANDLOOM_ACCEPTED_RISKS`
  once namespaced risks land (KB-51). **Upgrade:** nothing to change for an
  existing module. A module that read the environment itself
  (`os.environ`, its own `BaseSettings`) moves the fields onto a declared
  model and reads them with `settings_of`; tests replace `setattr` on the
  kernel settings with `with override_settings(Model, field=value):`.
- **One source read per process.** The kernel `Settings` load now reads the
  environment, `.env` (parsed once) and `SECRETS_DIR` through the same
  snapshot the modules validate from, with the same precedence (environment >
  `.env` > `SECRETS_DIR`) and decoding. `SECRETS_DIR` is no longer listed: a
  file is looked up by the declared name in lower or upper case (`jwt_secret`
  or `JWT_SECRET`), once per name. **Upgrade:** on a case-sensitive file
  system, rename a secret file whose name mixes cases (`Jwt_Secret`) to the
  lower- or upper-case name; nothing else changes.
- **Accepted risks of a module are namespaced** (ADR-0015 decision 4, KB-51).
  Kernel ids stay flat (`relay_disabled`); a module's id is
  `<module>.<name>`, declared in its settings model (`Risk`) and accepted in
  `SANDLOOM_ACCEPTED_RISKS` by that name (`kb_inventory.oversell_in_prod`).
  After the modules load: the id of a loaded module is checked against what
  it declares, and one it does not declare refuses the boot; the id of a
  module installed, loaded or listed in `SANDLOOM_MODULES` but not loaded in
  this process is inert and listed as "not applicable here" (so one
  `SANDLOOM_ACCEPTED_RISKS` serves every service of a split with one image);
  any other module name refuses, so a typo in a module or risk name never
  passes silently. A flat id that is no kernel id is refused as before, and
  names the namespaced replacement when the module that declares it is
  installed. The accepted module risks are logged, counted in
  `sandloom_accepted_risk_active{risk}` and reported by `tiers.diagnostics`.
  There is no alias. **Upgrade:** none yet for the bundled modules: billing's
  `fake_psp_in_prod` becomes `billing.fake_psp_in_prod` in one step with the
  port of billing's settings (KB-52), whose notes carry the rename; a module
  of your own that declares risks is accepted by `<module>.<name>`.
- **`sandloom check` and `sandloom test` check the declared settings**
  (ADR-0015 decision 7, KB-56; `SANDLOOM-B036`, new `SANDLOOM-T019`).
  They import every module of the application and flag a name declared by
  two modules (or a module and the kernel) whether or not they load
  together, a new setting without the module's prefix (`INVENTORY_` for
  `inventory`), a tier that `module.snapshot.json` does not record, and, per
  service of the deploy profiles, a wrong module name in `SANDLOOM_MODULES`,
  a variable set for a module the service does not load and a literal value
  the declaration refuses. `sandloom generate` writes the new `settings`
  record of `module.snapshot.json` (each name and its tier); names an existing
  module already had when it first declared settings are recorded as
  `legacy` and keep passing, a new module's unprefixed names are not
  grandfathered. `sandloom.core.testing.settings_gate.semantic_ratchet_problems`
  is a module's own semantic ratchet for its tests. **Upgrade:** a module
  that declares settings runs `sandloom generate` once and commits the
  snapshot; a new setting is named `<MODULE>_...`.

### Changed

- **Starter, deploy, keys and skill text name no module** (KB-61, ADR-0012
  decision 1). The deploy init script, the microservices profile template,
  the `sandloom keys generate` hint, the `sandloom-split-deploy` skill and the
  `split` recipe say "the module that issues tokens" or `<module>` where they
  named `identity`. What `sandloom new --with` and the wizard offer (the
  bundled packages, their env text, the recipes' contract examples) stays
  the standard distribution's starter text, retained under ADR-0012. The CI
  an app generated by `sandloom new` (and `examples/oidc-identity`) runs is
  `sandloom test --ci --full`: a suite whose tests are all slow collected
  nothing under `--ci` and pytest exited 5. **Upgrade:** none for existing
  apps; change the step in your own `.github/workflows/ci.yml` the same way
  when all your tests are marked slow.

- **G-AUTHZ-05 restated over access checks** (KB-34a, ADR-0014 decision 14,
  step 1). Who answers a live entitlement or membership check is the
  consumer's configuration: a third-party provider's declared access checks
  (the `SubscriptionActive`, `Credits` and `OrgRole` shapes) decide what the
  kernel atoms decide on the same inputs (allow, deny, indeterminate 400 /
  403 / 501, a provider down 503), in-process under `access_providers` and
  over internal RPC through `SERVICE_BINDINGS`, and the root's assignment
  chooses among candidate providers. The scenarios replace the
  `register_live_adapter` tests; no API changes yet (the adapters go in a
  later step).
- **The kernel's tools read the modules' settings declarations; `config dump`
  lists module settings** (KB-55; ADR-0015 decisions 8 and 11; edges B-C7, B-C8,
  B-C9 and B-N8 fixed). A settings model may carry plain class attributes the
  tools read: `console` (field names the admin console's settings view lists),
  `shared` (env names identical in every process that loads the module: the
  deploy-profile check SANDLOOM-T014 holds only those processes to them),
  `backup` (secrets and what losing one costs, for `sandloom backup plan`),
  `deploy` (the compose environment `sandloom add deploy` writes for a service
  that loads the module), `dev_env` and `dev_risks` (what `sandloom keys
  dev-env` sets). Billing and identity declare theirs; the kernel's deploy
  scaffold, dev env, backup plan, platform settings view and docs generator no
  longer name a module's setting. `/diagnostics/core` and `sandloom doctor` show
  the loaded modules' accepted risks (a module's risk id that does not apply
  in this process is listed as such), semantic overrides and tier counts
  beside the kernel's, and doctor lists every module's refusal as one failed
  check. `sandloom config dump` now also lists, per loaded module, the settings
  it declares, each with its source and redaction, and shows a module's invalid
  value as a diagnosed entry with exit 0 instead of exiting. It builds the
  composition without serving it (no lifespan, no connection; measured:
  about 2.5 s against 1.65 s with the three batteries). **Upgrade:**
  `sandloom config dump --kernel-only` prints exactly what the command printed
  before (the kernel's settings, no composition); the default `--json` output
  gains module entries (with a `module` key) after the kernel's, and a
  diagnosed one (`"source": "invalid"`). A module's own `deploy` lines replace
  the kernel's former per-module env table: declare `deploy` on its settings model.

- **Billing declares its own settings** (KB-52; ADR-0015). `BILLING_PROVIDER`,
  `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `BILLING_DENY_ON_PAST_DUE`,
  `BILLING_GRANT_INTENTLESS_SUBSCRIPTIONS`, `BILLING_INTENT_RECONCILE_AFTER_MINUTES`,
  `BILLING_INTENT_RECONCILE_MAX_ATTEMPTS` and
  `BILLING_PORTAL_ATTRIBUTION_WINDOW_MINUTES` belong to `sandloom_billing`
  (`BillingSettings`). Environment names, defaults and bounds are unchanged;
  the Stripe keys are `SecretStr`. The kernel `Settings` no longer has them,
  so `settings.billing_provider` and the others are gone (no alias): billing
  reads its own with `settings_of(BillingSettings)`, and `ModulesConfig` is
  deleted. Billing's two PSP checks are one production check of its settings,
  run before its `setup` in every entry point: Stripe without both keys, and
  the fake PSP in prod (the implicit default included) unless the risk is
  accepted. A process that does not load billing no longer parses either: an
  explicit `BILLING_PROVIDER=fake` in prod is no longer refused there. The
  semantic setting `BILLING_GRANT_INTENTLESS_SUBSCRIPTIONS` is billing's own
  ratchet (the kernel's falls from 13 to 12, its ceiling from 15 to 14), the
  removed settings `BILLING_FAKE_ALLOW_UNSIGNED_WEBHOOKS` and
  `BILLING_ALLOW_FAKE_PSP_IN_PROD` are billing's, and the console settings view
  lists `billing_provider` only where billing is loaded.
  **Upgrade:** rename the accepted risk once, in `SANDLOOM_ACCEPTED_RISKS`
  (`.env`, compose, CI): `fake_psp_in_prod` becomes `billing.fake_psp_in_prod`.
  There is no alias: the flat id is refused at startup, naming the new one
  where billing is installed. In a `compose/microservices.yml` run
  `sandloom add deploy --refresh`: `BILLING_DENY_ON_PAST_DUE` moves from the
  shared env to the billing service's (only billing reads it; other processes
  read the rule through the access fact billing describes), and a service that
  loads no billing must not set it (`SANDLOOM-T019`); delete the line from
  `x-common-env` of a hand-kept profile. A module of your own that read a
  `billing_*` or `stripe_*` kernel attribute reads it through billing's settings
  model or its own environment. The generated tiers page no longer lists the
  intentless-subscriptions setting or the risk (KB-55 reads declarations).

- **Identity, tenancy and the admin console declare their own settings**
  (KB-53, KB-54; ADR-0015). `TWOFA_ENCRYPTION_KEY`, the SSO client ids and
  secrets, `TELEGRAM_BOT_TOKEN`, `SSO_ALLOWED_REDIRECT_URIS`,
  `REFRESH_TOKEN_EXPIRE_DAYS` and `MAX_SESSION_DAYS` belong to
  `sandloom_identity` (`IdentitySettings`); `TENANT_CLAIMS_MAX_ORGANIZATIONS`
  to `sandloom_tenancy` (`TenancySettings`); `ADMIN_CONSOLE_ENABLED` and
  `ADMIN_CONSOLE_DIST` to `sandloom_admin` (`AdminSettings`). Environment names,
  defaults and bounds are unchanged. The kernel `Settings` no longer has these
  fields, so `settings.twofa_encryption_key` and the others are gone (no alias):
  a module reads its own with `settings_of(Model)`. A weak or missing
  `TWOFA_ENCRYPTION_KEY` in production is now identity's own settings check, run
  before its `setup` in every entry point: the message is unchanged apart from
  the `module sandloom_identity:` prefix. The secrets are `SecretStr`. A process
  that does not load identity (or tenancy, or the console) no longer parses or
  validates its variables. New advanced name `sandloom.sdk.security.secret_problem`
  (the strength rule `JWT_SECRET` uses) for a module's production check.
  **Upgrade:** a module of your own that read one of these kernel attributes
  reads it through the owning module's settings model or its own environment;
  in a `compose/microservices.yml` run `sandloom add deploy --refresh`:
  `REFRESH_TOKEN_EXPIRE_DAYS` moves from the shared env to the identity
  service's, and a service that loads no identity must not set it
  (`SANDLOOM-T019`). `sandloom admin create` / `invite` still choose the console
  or the frontend link from `ADMIN_CONSOLE_ENABLED`, read from the process's
  environment. The generated configuration reference lists the module settings;
  the ops tier count falls by the 16 names that moved.
  The production typo check of module settings also counts every loaded module,
  one that declares no settings included, as the owner of its variable prefix.

- **Deploy profiles and `sandloom new` / `sandloom add deploy` templates say how
  required mail is sent** (kb-ic-6). Identity and tenancy require an email
  notifier, so a prod stack on the default `log` driver already refuses to
  start. `deploy/compose/monolith.yml`, `deploy/compose/microservices.yml`, the
  microservices template and the compose file of an app with identity or
  tenancy now document `NOTIFIER_BACKEND=smtp` with `SMTP_HOST` / `SMTP_FROM`
  (an app's compose passes the `SMTP_*` settings through) and name the demo
  choice: a stack without a mail server adds `log_notifier_in_prod` to
  `SANDLOOM_ACCEPTED_RISKS`; no mail is delivered. Upgrade: a production stack
  sets `NOTIFIER_BACKEND=smtp` and `SMTP_HOST`; a demo stack adds
  `log_notifier_in_prod` (CI's microservices smoke does).
- **Readiness and the taskqueue: transient trouble only, keyed on the
  requirement** (owner decision on module infrastructure dependencies,
  answers 3 and 4; KB-IC-3). `/ready`'s taskqueue term now follows each
  loaded module's REQUIRED taskqueue requirement (declared or derived), not
  the presence of a `tasks.py`. A module that uses the queue while serving
  (no feature named, or `delay` / `idempotency_key`) makes `/ready` 503 when
  its broker cannot be reached, naming the instance. A module that needs only
  `periodic` keeps the web process ready during a broker outage: the worker
  and beat run that work. The internal block lists such modules under
  `background_modules`. An optional requirement is never probed. The internal
  `taskqueue` block now holds per-instance results under `instances`, and
  `instance` / `details` are gone from its top level. The `celery` driver's
  `health()` now connects to the broker once per probe, bounded by
  `HEALTH_CHECK_TIMEOUT_SECONDS` and with no retry; before, it always answered
  `ok`. `/ready` caches it with the other probes, so the broker gets one
  connection per TTL however many hits arrive. **Upgrade:** a deployment whose
  `/ready` was 503 only because Celery was missing is now refused at startup
  (kb-ic-1). A monitor reading `taskqueue.status` or `taskqueue.details` reads
  `taskqueue.instances.<name>` instead.
- **Billing watches that its intent reconciler runs** (KB-IC-3). A reachable
  broker is not enough. Every completed run of `reconcile_operation_intents`
  records its end in the new table `billing_reconciler_runs` (migration
  `0012_billing`). The `billing_reconciler` health check fails when no run
  completed within 15 minutes (three periods): `never_ran` means no worker or
  no beat, and `overdue` means one of them, or the broker, stopped, or every
  run fails. The check is part of `/health` and `/ready` in every process that
  loads billing, after a 15-minute grace from process start in which it reads
  nothing. **Upgrade:** run `sandloom migrate upgrade-all --apply`, and run a
  worker and one beat wherever billing runs; in development without them,
  `/ready` turns 503 on this check after 15 minutes.
- **`sandloom doctor` has a `periodic` section, and `/diagnostics/core` a
  `periodic` block** (KB-IC-3). For each loaded module whose taskqueue
  requirement asks for `periodic`, they show whether a beat holds the lease
  for this module set. If none does, a required need fails and an optional
  one warns: identity's token cleanup is optional, and without it
  `refresh_tokens` grows without bound (documented on the identity page).
- **Modules declare the infrastructure their code needs; startup checks it,
  also where it is only derived** (owner decision on module infrastructure
  dependencies, item 2; kb-ic-2). The `taskqueue` capability has a new
  feature `periodic`: the driver runs a module's periodic jobs at their
  interval while the deployment runs (only `celery` advertises it; a driver
  never gets it for supporting enqueue). `ModuleDescriptor.effective_capabilities()`
  now adds what a module's code shows it needs, read without importing it: a
  `tasks.py` needs `taskqueue`, its `setup_periodic_tasks` the feature
  `periodic`. A declaration keeps its `required` and `instance` and only
  gains the derived feature; a capability nothing declares is derived as
  required. New `sandloom check` rule `undeclared-capability`
  (SANDLOOM-C033) asks for the declaration, `sandloom add task` writes it,
  and `module.snapshot.json` records the effective requirements
  (`capabilities`). Billing declares `taskqueue` with `periodic` (its intent
  reconciler must run); identity declares it optional (its token cleanup is
  storage hygiene). Identity and tenancy now require `notification` with
  `email`, so **a production deployment on the default `log` notifier refuses
  them at startup** instead of logging verification, reset and invitation
  mail nobody receives. Upgrade: configure a delivering notifier
  (`NOTIFIER_BACKEND=smtp` and `SMTP_*`, or a driver package), or accept the
  risk for a demo stack with `SANDLOOM_ACCEPTED_RISKS=log_notifier_in_prod`;
  run `uv run sandloom generate`; declare `taskqueue` in each module with a
  `tasks.py` (`sandloom check` names them). A module selected in
  `SANDLOOM_MODULES` whose required capability is unmet now refuses startup
  even when it is optional; one only discovered or defaulted is still skipped.

- **The admin console's manifest is a file the console declares** (ADR-0012
  decision 4). A module can declare files `sandloom generate` writes into the
  app's shared package, `define_module(..., generates={"name": render})`:
  `render(source) -> str` receives the composed app as data
  (`sandloom.sdk.module.GenerationInput`: OpenAPI, routes, each loaded
  module's `admin.py` resources), never a module, and `sandloom test` fails on
  a stale file (SANDLOOM-T016, also for a name two modules declare). The
  console declares `admin-manifest.json` this way: the kernel no longer gates
  generation on the name `sandloom_admin` and no longer names the file, and
  the manifest compiler and the resource schema moved from
  `sandloom.core.admin` to `sandloom_admin.compiler` / `sandloom_admin.models`
  (`sandloom.core.admin` keeps the platform operations API). The manifest's
  bytes are unchanged. `sandloom admin export` renders the file the composed
  console declares: its build-time composition must include `sandloom_admin`
  (it fails, saying so, otherwise). New advanced names:
  `GenerationInput`, `GenerationModule`, `ModuleDescriptor.generated_files`.
  **Upgrade:** a build that runs `sandloom admin export` with a composition
  that leaves the console out (an explicit `SANDLOOM_MODULES` subset, or a
  composition root that does not compose `sandloom_admin`) adds
  `sandloom_admin` to the composition of that build step; the running app's
  composition does not change. SANDLOOM-T016's slug is now
  `declared-generated-file` (it was `admin-manifest`): `sandloom explain
  SANDLOOM-T016` and the code's docs anchor are unchanged.
- **A module distribution holds copies of the contracts it consumes**
  (ADR-0013, KB-20). In a tree of top-level module packages (the framework,
  an ecosystem module repository), `sandloom generate` writes
  `<module>/_generated/contracts/`: the stub, the DTO copies and
  `<stem>.describe.json`, the provider's describe restricted to the methods
  the module's `consumes` lists. The set is planned from the declarations
  (module-level `Contract(REF)`, `define_module(consumes=[...])`) before the
  app is composed, so a module may import a copy it has not generated yet;
  `generate --check` fails when it differs from the composed `consumes`, and
  an entry with no method list (a call through `core.get_service`,
  `getattr` or a helper) is refused with SANDLOOM-T018 until
  `ContractRequirement(name, methods=(...))` states it. `c = ref.client()`
  in a function, tested against `None` and called, now resolves its methods.
  Every generated stub and DTO copy starts with a provenance header
  (`contract`, `fingerprint`, `provider`, `generator: format 2  digest …`);
  DTO copies are laid out by the generator at 88 columns and never piped
  through the project's ruff, so ruff's presence or `line-length` no longer
  changes them. A provider not importable where `generate` runs keeps a
  committed copy whose digest verifies and refuses an edited or missing one
  (SANDLOOM-T018). Two contracts with one stub stem are refused in every
  path. An application's shared package keeps copies only for the union of
  its modules' `consumes` when every entry lists its methods (no example
  changes). A field added to a closed (`extra="forbid"`) result DTO is
  breaking against an expectation. Bundled stubs stay in `sandloom.shared`
  until KB-22. Upgrade: run `uv run sandloom generate` (headers change; no
  body changes).
- **A module's `_generated/` is the generator's, end to end** (ADR-0013
  decisions 1, 2, 5, 6; W1 review of KB-20). `sandloom check` refuses a file in
  `<module>/_generated/` that `sandloom generate` did not write or that was
  edited since, and an import of another module's `_generated` package
  (static, relative or a constant dynamic import; new rule
  `generated-reserved`, SANDLOOM-C032). Each `<stem>.describe.json` carries
  the `digest` of its content (expectation `format` 2), so with the provider
  not importable an edited expectation is refused like an edited stub
  (SANDLOOM-T018). `sandloom generate` removes the copies of a contract the
  module no longer consumes (`--check` reports them; an edited orphan is
  refused). A module-level `x = Contract(REF)` that no file of the module
  names again is refused naming the client (it consumed the contract for
  nothing), and methods stated in `define_module(consumes=[...])` now cover
  a call the derivation cannot resolve instead of being dropped. The
  framework's `pyproject.toml` and the one `sandloom new` writes exclude
  `_generated` from ruff. **Upgrade:** run `uv run sandloom generate` (each
  committed `.describe.json` gains its `digest`); in an existing app, add
  `"**/_generated"` to `[tool.ruff] extend-exclude`.
- **`sandloom admin create` leaves the password rules to the provider.** The
  kernel CLI no longer imports `sandloom_identity.password_policy` and has no
  fallback 8–100 length rule of its own: identity's `password_problem` answer
  over `identity.security.v1`, already asked at every attempt, is the only
  check. The prompt no longer states a minimum length; a refused password
  still gets identity's one-line reason. Command names are unchanged.
- **The redundant-index check (SANDLOOM-T012) names no module's index.** The
  kernel's list of known redundant indexes is gone (with
  `sandloom.core.testing.static_checks.KNOWN_REDUNDANT`): a module keeps such an
  index on purpose with `info={"sandloom_known_redundant": "<reason>"}` on the
  `Index`, and holds the remove-only ratchet over it in its own tests. Identity
  marks `ix_external_identities_provider` this way. The schema is unchanged.
- **The standard composition root moved into a new distribution,
  `sandloom-standard`** (ADR-0012 decision 3). `sandloom_standard.main` exposes
  `app` and `core`: the kernel factory with every installed module, the same
  composition `sandloom.main` built so far. `sandloom[standard]` installs it.
  The Sandloom image (`deploy/docker/Dockerfile`: `ENV
  SANDLOOM_COMPOSITION_ROOT=sandloom_standard.main`, `CMD ...
  sandloom_standard.main:app`), both shipped compose profiles and the
  framework's `sandloom add deploy` name it, so the API, the Celery worker and
  beat, `sandloom migrate` and the operator commands build one composition.
  `sandloom.main` stays in `sandloom` as the lean kernel root and the default
  when no root is configured; its behaviour is unchanged. Both roots take
  their default module set from `sandloom.local_modules.default_modules()`, so
  a framework checkout's `LOCAL_MODULES` (moved from `src/sandloom/main.py` to
  `src/sandloom/local_modules.py`, where `sandloom add module` now writes) is
  composed under either root. SANDLOOM-T014 now
  refuses a microservices profile whose processes name different
  `SANDLOOM_COMPOSITION_ROOT` values. The publishing tools release six
  distributions. **Upgrade:** `pip install "sandloom[standard]"` keeps working
  and pulls `sandloom-standard`. A deployment built on the Sandloom image or on
  the shipped profiles gets the root with the new image; a deployment with its
  own compose files, manifests or process commands sets
  `SANDLOOM_COMPOSITION_ROOT=sandloom_standard.main` on every process (API,
  worker, beat, migrate, operator commands) and serves
  `sandloom_standard.main:app`, or keeps `sandloom.main` everywhere. Do not mix
  roots in one deployment. Applications made with `sandloom new` keep their
  `<app>.asgi` root and need no change.
- **`unscoped()` takes an optional `reason=` and is never silent.** Every
  scope that disables tenant enforcement is counted in
  `sandloom_tenant_unscoped_total{caller}` by the module that entered it; the
  reason goes to the `sandloom.tenant.unscoped` log at DEBUG.
- **`set_active_core` binds the whole runtime.** The core, its infrastructure
  registry and its event bus become the process defaults in one call, so the
  three accessors never point at different applications.
- **`undigested` and `dto_copy` are public in `sandloom.sdk.contracts`**
  (advanced; `dto_copy` is written by `sandloom generate` into the DTO
  copies), and the
  bundled billing, identity and tenancy modules import nothing from
  `sandloom.core`: their contract methods and claims contributors read the
  provider's session through `db()`, which inside a contract call is the
  contract's own unit.
- **`sandloom check: OK` says what it covers:** static rules only; `sandloom
  test` also boots the app and runs the tests.
- **The kernel's module edges are one checked register (SANDLOOM-T017).**
  Every place where shipped kernel code or the `sandloom` wheel names a module
  (a module name, package, non-`core` channel, module setting or claim key, a
  computed dynamic import outside the listed loader call sites, a generated
  module file) is a row of `tests/architecture/kernel_edges.yml` with a current
  status and a target (ADR-0012). `sandloom test` fails on an unrecorded edge,
  on a `fixed` row whose edge is back, and on an `open` row whose edge is gone;
  `uv run python tests/architecture/kernel_edges.py --report` prints the
  counts. The scan also reads static imports (`from sandloom_billing import
  x`), and a `fixed` row's anchor literal fails as that row's regression in
  any kernel file, not only the one it was removed from. The register
  replaces `kernel_module_imports_allowlist.json` and the literal scan of
  `test_module_names.py`. Framework contributors only: nothing changes for
  applications.

### Fixed

- **The docs describe the final KB-34 behaviour** (kb-34-p8b). The ADR-0014,
  authorization, security-model, billing, tenancy, testing and upgrade pages
  state the absent-claim rows of KB-33g / KB-33h (`absent_claim="deny"` is a
  `402`, the default `"unknown"` a `501`, billing failed at the mint a `503`)
  and the declared fail-safe keys. The kernel text no longer names billing:
  the `tenant_kind_unresolved` message says "no account to check" instead of
  "no billing account to check", and the B034 explanation names generated
  access atoms instead of live adapters. The beginner-tier test is named
  `test_the_beginner_tier_is_the_26_names`.
- **A module named by its import path is known by its module name, and the
  platform bindings view says "unverified"** (KB-55). The risk-namespace rule
  (ADR-0015 decision 4) read a `SANDLOOM_MODULES` entry such as `sandloom_billing`
  by its last path segment, so an image naming the path knew a module
  `sandloom_billing` and not `billing`; it now uses the module's name (the
  entry point's, else the last segment). The admin platform view showed a
  required contract with no expectation (`contract_unverified`) as an
  unreachable peer; it shows `unverified` with the reason.

- **Review fixes of waves 2 and 3** (KB-RF-ledger). The SANDLOOM-R017 fix text
  and `docs/advanced/security-model.md` show the keyword-only mint,
  `create_access_token(data=..., claims=...)`. `is_kernel_family` (the
  generator's rule for contracts that get no consumer copy) matches only
  `<m>.claims.v1` and `<m>.facts.v1`, the names the runtime reserves: a
  `<m>.claims.v2` is an ordinary contract and gets its copy. Identity's tests
  register the `sandloom_db_feature` marker, so `sandloom test identity` runs
  alone. The ledger gains the entries of KB-13, KB-22, KB-41, KB-51, KB-53 and
  KB-56 and maps the ADR-0013, ADR-0014 and ADR-0015 sections they built.
  Edge B-C10 is open again with KB-60: `sandloom admin create` still reads the
  declared `ADMIN_CONSOLE_ENABLED` by name, and the owner moved the composed
  console-route test to the CLI phase.
- **A replacement provider's DTOs decode into the consumer's generated copy on
  the untyped path** (KB-23, I-06; contracts PoC section 3.3). A remote
  `core.get_service(name)` call resolved a model or Enum result to the
  consumer's copy only by the provider class's own `module:qualname`, so a
  module that replaces a provider under the same contract name (`acme_orgs`
  serving `tenancy.membership.v1` with its own `MemberState`) returned a plain
  `dict`. A result that matches no copy by origin now resolves to the copy,
  among those the consumer's stubs of that contract name in their signatures,
  with the same wire shape (fields, types, constraints; not class names or
  docstrings); two copies of one shape from different origins are told by class
  name, else the result stays plain data. Decided once when the provider's
  contract is described: no extra I/O, nothing on the call path; the typed path
  (`Contract(REF)`) is unchanged.
- **A registered driver whose package is missing no longer passes the
  preflight; SANDLOOM-B037 names what is missing** (KB-IC-1). The built-in
  `celery` taskqueue and `redis` cache drivers are registered whether or not
  Celery or redis-py is installed, and `validate_requirement` read only their
  metadata, so a module requiring `taskqueue` or `cache` loaded on plain
  `sandloom` and failed later. A driver registration now lists the packages it
  needs (`register_driver(..., requires=("celery",), install="pip install
  'sandloom[celery]'")`; `redis` and `streams` event buses need `redis`), and
  the preflight checks them with `importlib.util.find_spec`: nothing imported,
  no connection. A module whose required capabilities cannot be met is refused
  with one new boot code, SANDLOOM-B037 (`capability-unavailable`), listing
  every unmet requirement with the module, capability, instance, driver,
  features, the missing feature or package, and the fix (the install hint, or
  another driver in `INFRA`). An instance `INFRA` selects on an uninstalled
  driver refuses startup with the same code, and so does a dependency that
  fails to import while a driver is built (strict, production startup).
  A synthesized `default` instance nothing requires is no longer built,
  opened or probed: an app without task modules starts in production without
  Celery, `/diagnostics/infra` lists it with `status: "unused"`, and `/health`
  skips an unused object store. The instances the kernel itself uses
  (database, the revocation/security cache, the event bus) stay required.
- **`sandloom-billing` and `sandloom-identity` boot on plain `sandloom`, without
  Celery.** `sandloom.sdk.tasks` imported Celery at import, so a module whose
  `tasks.py` uses the typed `shared_task` failed to load (`ModuleLoadError ...
  No module named 'celery'`) unless the optional `sandloom[celery]` extra was
  installed. Celery is now imported only where it is used: with Celery
  installed the decorator is Celery's `shared_task` as before (worker and beat
  unchanged); without it the task still runs inline and `delay` /
  `apply_async` / `s` / `si`, and `cron(...)`, raise `TaskQueueNotInstalled`
  naming the extra. `TaskQueueNotInstalled` is public (advanced): `from
  sandloom.sdk.tasks import TaskQueueNotInstalled` to catch it, recorded in
  `public_api_baseline.json` with the rest of `sandloom.sdk.tasks`. The package check boots each module wheel on plain
  `sandloom` and probes `/health` and `/ready` (KB-01).
- **`/ready` is no longer 200 when a module's tasks cannot be enqueued.** A
  loaded module with a `tasks.py` (tasks or periodic tasks) on a process whose
  default taskqueue cannot open (for the `celery` driver: Celery not
  installed) used to look ready. `/ready` now opens the taskqueue while such a
  module is loaded and answers 503 with `taskqueue_status: fail`; the internal
  token also shows a `taskqueue` block naming the capability, the instance and
  the modules with tasks. The probe shares the health cache
  (`HEALTH_CACHE_TTL_SECONDS`). With no such module the taskqueue is not
  probed (`taskqueue_status: unused`), and `/health` is unchanged.
  **Upgrade:** a deployment that loads billing or identity without the
  `celery` extra now reports not ready: install the extra, or leave the
  module out of `SANDLOOM_MODULES`.
- **`sandloom-identity` declares `argon2-cffi`, which its login service
  imports.** It installed only because the `sandloom` kernel requires it for
  its own password hashing. The packaging import check now refuses a module
  wheel importing a kernel requirement that is not part of the stack the
  kernel provides modules (FastAPI, Starlette, SQLAlchemy, Alembic, Pydantic,
  HTTPX): such a requirement is declared by the module itself.
- **A failure to list the installed module entry points stops startup.** The
  loader logged it and started without those modules; it is now a required
  module failure (`ModuleLoadError`).
- **One app's shutdown no longer closes the RPC client another app is
  using.** Two applications in one process share the pooled outbound RPC
  client; when the stopping app is no longer the process default, its
  shutdown retires the client (in-flight calls finish, the next call builds a
  fresh one) instead of closing it under the other app's calls.

## [0.7.0a11] — 2026-11-07

### Breaking changes

- **`UtcDateTime` refuses a naive `datetime`** (`NaiveDateTimeError`), in a
  value and in a comparison: its instant is not known (asyncpg reads it in the
  process's local time zone, SQLite as UTC). `CreatedAt`, `UpdatedAt` and every
  `UtcDateTime()` column are affected. `column - timedelta(...)` still binds an
  interval. The planner's raw executor takes no caller's key or filter of this
  type (it runs on the general executor, whose bind processing refuses a naive
  time); keyset columns, read back aware, stay on the raw executor.

  **Upgrade:** bind aware times to `CreatedAt`, `UpdatedAt` and `UtcDateTime`
  columns (`datetime.now(UTC)`, `value.replace(tzinfo=UTC)`); replace a module's
  `DateTime(timezone=True)` with `UtcDateTime()` (no migration on PostgreSQL).
- **Autogenerate and the migration drift step compare server defaults**
  (SANDLOOM-T006). `sandloom migrate new`, `sandloom migrate drift` (the drift
  step of `sandloom test`) and the migrations-match-models test share one set
  of options, `COMPARE_OPTIONS` in the migration environment: types and, now,
  column server defaults. A chain whose default differs from its model's fails
  the step, and `migrate new` writes the change. A JSON column's default is
  compared as the value it writes (PostgreSQL's `json` has no `=`). The
  standard modules and the examples had no such difference.

  **Upgrade:** run `uv run sandloom migrate drift` on PostgreSQL. For each
  `server default differs` it reports, add a revision with
  `uv run sandloom migrate new <module> "<message>"` and review it, or correct
  the model's `server_default`.
- **SQLite 3.38 or newer** (was 3.35): `json_path` uses its built-in JSON
  functions (SANDLOOM-B030 refuses an older one).

  **Upgrade:** check `python -c "import sqlite3; print(sqlite3.sqlite_version)"`
  where the application runs on SQLite.
- **`sandloom check` refuses SQL that not every database runs alike, in a
  module and in its tests** (SANDLOOM-C031 `portable-sql`, new, an error). A
  `func.<name>` (`sa.func`, an alias, `sqlalchemy.sql.functions`) outside the
  portable list (`abs`, `char_length`, `coalesce`, `count`, `length`, `max`,
  `min`, `nullif`, `sum`, each run on PostgreSQL and SQLite by a test, value
  and type) is a finding. That includes `func.now()` (the transaction's start
  on PostgreSQL, whole seconds on SQLite, outside the stored `UtcDateTime`
  format), `lower` / `upper` (ASCII only on SQLite) and `avg` (a `Decimal` on
  PostgreSQL, a `float` on SQLite). Raw SQL (`text()`, `literal_column()`,
  `DDL()`, `exec_driver_sql()`, `.op()`, `.bool_op()`, a string given to
  `.prefix_with()`, `.suffix_with()` or `.with_hint()`) needs `# sandloom:
  raw-sql <reason>` on the call or alone on the line above, except a plain
  literal (`server_default=text("0")`); a test decorated with
  `skip_unless_db_feature(...)` is not reported. Reading the database's name
  (`x.dialect.name`, `dialect_name()`, `get_backend_name()`) is a finding too,
  and so is a database URL literal naming a backend (`"postgresql://"`,
  `"postgresql+asyncpg://"`, `"sqlite+aiosqlite://"`, a
  `create_mock_engine` of one), each admitted only by the marker. Migrations are exempt; `CheckConstraint` and
  `Computed` strings are not read. The PostgreSQL cast (`::`) in `text()` moved here from
  SANDLOOM-C028, and the marker does not admit it.

  **Upgrade:** run `uv run sandloom check --only portable-sql`. Replace
  `func.now()` with `WallClock()` from `sandloom.sdk.data` (the database's
  clock at the statement, read back as an aware UTC time) or a bound
  `datetime.now(UTC)`; write raw SQL as SQLAlchemy expressions (a module test
  reads a kernel table through `sqlalchemy.table("audit_log", column(...))`),
  or mark a reviewed line. A test that asked `dialect.name` asks what it needs:
  `skip_unless_db_feature(...)` (a race test whose writers must overlap:
  `skip_unless_db_feature("concurrent_writers")`) or `has_optimized_reads(engine)`
  from `sandloom.sdk.testing`. A test that named a database URL takes the
  configured one (`settings.database_url`) or compiles against its session's
  dialect (`db.bind.dialect`).

- **Modules write no SQL dialect** (SANDLOOM-C028, an error). `sandloom check`
  fails on a `sqlalchemy.dialects` import in module code (also
  `sa.dialects...`) and on dialect options such as `postgresql_where=`;
  migrations are exempt. `sandloom.sdk.data` has the portable forms modules
  used dialects for: `CaseInsensitiveText`, `partial_index`, `search_index`,
  `conflict_insert(Model)` (`ConflictInsert` for annotations) and
  `await transaction_lock(key)`; ids use `sqlalchemy.Uuid`. Each database's
  SQL dialect renderer writes the forms, found in the `sandloom.sql_dialects`
  entry-point group (shipped: PostgreSQL and SQLite). A form the database
  cannot write refuses (SANDLOOM-R015), and a database without a renderer
  stops startup (SANDLOOM-B024). On PostgreSQL every form renders the SQL the
  modules wrote before: the schema and the migrations do not change.
  Identity, tenancy, billing and every example use them. The kernel follows
  the same rule: its outbox, inbox, command and HTTP idempotency stores, saga
  store, projection upserts and watermarks, locks, row security, read-only
  units and identity's claims all go through the renderer, and SQL functions
  only one database has are SANDLOOM-C031's. An architecture test counts
  every place outside the database driver that names a database (a dialect
  import, a `dialect.name` comparison, PostgreSQL-only SQL or functions, a
  dialect option or `dialect_options["postgresql"]`, a URL prefix test, an
  error-code check); the count may only shrink. The final allowlist has 21
  sites in 10 files, each with its reason, none in the driver's dialect-neutral
  code: the migration environment and provisioning, `sandloom dev`,
  `sandloom migrate extract-module` and the test harness's per-database
  provisioning.

  **Upgrade:** run `uv run sandloom check --only dialect-imports`. In your
  modules, replace `from sqlalchemy.dialects.postgresql import UUID` with
  `from sqlalchemy import Uuid`, `CITEXT` with `CaseInsensitiveText`,
  `postgresql_where=` indexes with `partial_index(...)`, `pg_insert(Model)`
  with `conflict_insert(Model)`, and `func.pg_advisory_xact_lock(key)` with
  `await transaction_lock(key)` (a 64-bit integer key, and the
  `transaction_locks` feature declared: SANDLOOM-C030). Then
  `uv run sandloom migrate drift` reports no difference.
- **A bare `DateTime(timezone=True)` in module code is an error**
  (SANDLOOM-C029, new). `sandloom check` flags it (also `DateTime(True)` and
  `TIMESTAMP(timezone=True)`) outside migrations: SQLite returns its values
  naive. `UtcDateTime()` from `sandloom.sdk.data` reads them back aware in UTC
  on every database and is the same `timestamptz` on PostgreSQL. Identity's
  token expiries, tenancy's invitation times, billing's `*_at` columns, the
  projection generator's `deleted_at` and the members recipe use it.

  **Upgrade:** run `uv run sandloom check --only utc-datetime-columns` and
  declare each finding `UtcDateTime()`; no migration follows on PostgreSQL.
- **`sandloom_identity.claims.identity_claims_select` and
  `identity_claims_lateral` are removed.** Identity's claims are two
  correlated scalar subqueries of `aggregate_list`,
  `identity_claims_columns(user_id)`, which run on SQLite as on PostgreSQL
  (no `LATERAL`, no `array_agg`).

  **Upgrade:** replace a join of `identity_claims_lateral(...)` or a select
  from `identity_claims_select(...)` with
  `roles, permissions = identity_claims_columns(<user id column>)` in your
  `select(...)`; the two columns read the same lists.
- **`sandloom dev up` refuses a checkout whose `.env` names a SQLite
  database.** A SQLite `DATABASE_URL` that is the last one in `.env` and
  stands outside the `sandloom dev` block is the checkout's own database:
  `dev up` refuses and leaves `.env` as it is (before, it commented the line
  out), and `dev run` serves the file and starts no dev services (before, it
  started PostgreSQL and Redis in Docker). A PostgreSQL `DATABASE_URL` is
  handled as before.

  **Upgrade:** a checkout whose `.env` ends with a SQLite `DATABASE_URL` and
  that uses the dev services removes or comments out that line.

### Deprecated

- **`transaction_lock` without a declared `transaction_locks` feature.**
  `sandloom check` warns (SANDLOOM-C030, new) and the warning says it becomes
  an error in the next minor release. Startup does not refuse such a module
  for it (SANDLOOM-B033 counts only declared features and tables built with a
  feature form). Identity now declares it.

  **Upgrade:** in the module's `define_module`, replace `"database"` in
  `capabilities=` with `CapabilityRequirement("database",
  features=frozenset({"transaction_locks"}))` (`sandloom.sdk.module`).

### Added

- **A caller that rolls back a unit joined to it on SQLite warns, and tests fail
  on it** (`JoinedUnitRolledBack`, G-UOW-09). On SQLite a contract command, a
  saga step's unit or a child `open_uow()` joins its caller's transaction; on
  PostgreSQL it commits on its own and stays committed. Code that relies on
  the caller's rollback undoing it passed on SQLite and failed in production.
  The `sandloom.sdk.testing` plugin turns the warning into an error. A test's
  own `db` session and saga transitions are not reported.

  **Upgrade:** a test that rolls back such a unit on purpose adds
  `@pytest.mark.filterwarnings("ignore::sandloom.core.unit_of_work.JoinedUnitRolledBack")`.
  Elsewhere, make the call a saga step or undo it explicitly.

- **CI runs the module suites on SQLite too: the `second-db-test-lane` job, and
  a skip ledger.** PostgreSQL (`backend-tests`) stays the mandatory lane. The
  new lane runs the standard modules' suites, every example's tests and an
  application from `sandloom new` with the standard modules (served on a
  SQLite file, signed up to an organization through the API, then its own
  `sandloom test`) on SQLite files. Each lane writes the tests it ran and
  skipped (`-p sandloom.core.testing.skip_ledger
  --sandloom-skip-ledger=<file>`, or `SANDLOOM_SKIP_LEDGER`), and the
  `skip-ledger` job (`tools/ci/skip_ledger.py`) fails on a test skipped on
  every lane, unless `tools/ci/skip_ledger_allowlist.json` names it with a
  reason. `tools/smoke/quickstart_check.py --database sqlite` runs the
  quickstart on SQLite. A new `database` feature, `concurrent_writers`
  (write transactions overlap, each holding its row locks), is derived from
  a renderer's `serial_writers` fact: PostgreSQL has it, SQLite does not, and
  a renderer that declares it itself is refused (SANDLOOM-B025). Race tests
  carry `skip_unless_db_feature("concurrent_writers")` and run on PostgreSQL
  only.
  `faulthandler_timeout` in the framework's (600 s) and the generated
  application's (300 s) pytest configuration: a hung test prints every
  thread's stack.

- **Migrations match models: `migration_drift(module)` and
  `assert_migrations_match_models(module)` in `sandloom.sdk.testing`**
  (advanced). On a scratch PostgreSQL database the helper applies the core
  chain, the chains the module depends on and its own chain to head, then
  compares the result with the module's models through Alembic's
  `compare_metadata`, with the options `sandloom migrate new` uses. It also
  compares each index as the database reflects it (access method, operator
  classes, sort order, included columns, `NULLS NOT DISTINCT`, a partial
  index's condition) with the same index created from the models in a second
  scratch database. Not compared: RLS policies, extensions, triggers, CHECK
  constraints and an index's collation. It returns one line per difference;
  the assertion fails naming each and the fix. A loaded module with no
  `migrations/` directory skips. On SQLite it skips: SQLite builds its schema from
  the models and never runs a chain (SANDLOOM-B028), and this test is what
  keeps the PostgreSQL schema the chains build equal to those models. Each
  standard module with a chain (identity, tenancy, billing) and the core chain
  has the test; `sandloom add module` writes `tests/test_migrations.py` with
  it. **Upgrade:** add the same one-line test to each of your modules that has
  a chain: `assert_migrations_match_models("<module>")`.
- **`has_optimized_reads(bind)` in `sandloom.sdk.testing`** (advanced):
  whether the planner's optimized executor can run on the test database (the
  DBAPI adapter's `raw_executor`), for declared-read tests that used to read
  `dialect.name`. A module's race test asks for overlapping writers with
  `skip_unless_db_feature("concurrent_writers")`; whether writers take turns
  (`has_serial_writers`) is a question of the kernel's own tests only, in
  `sandloom.core.testing.infra`.
- **`aggregate_list` in `sandloom.sdk.data`** (slice 10 of the database
  capability): the values of a group as one Python list, an aggregate like
  `count`. PostgreSQL writes `array_agg`; SQLite writes `json_group_array`,
  read back through the item type (a `Uuid` as a `UUID`, a `Boolean` as a
  `bool`, a `UtcDateTime` aware). A group without rows reads `[]` on both.
  JSON, array and binary values are refused. It is a feature form: it needs
  the new renderer feature `list_aggregates`, which both built-in renderers
  declare (members `aggregate_list`, `aggregate_list_type`). A module using
  it declares the feature (SANDLOOM-C030), and startup refuses it on a
  database whose renderer lacks it (SANDLOOM-B033). `SqlDialectConformance`
  checks the two members.
- **Identity's claims and refresh rotation run on SQLite.** The claims
  contributor and the refresh rotation built roles and permissions with
  `func.array_agg`, joined `LATERAL` into a data-modifying CTE; none of the
  three exists in SQLite. The claims are now two correlated scalar
  subqueries of `aggregate_list`
  (`sandloom_identity.claims.identity_claims_columns`; see Breaking changes). A refresh loads the
  token, its user and the claims in one `SELECT`, then consumes the token
  with a plain `UPDATE ... RETURNING` compare-and-set: still five statements
  on PostgreSQL, the same on SQLite, and no claims query. Identity now
  declares `list_aggregates` beside `transaction_locks`.
- **Test runs: an explicit `SANDLOOM_TEST_DATABASE_URL` beats an exported
  `DATABASE_URL`** (also the cache and broker URLs). The framework's root
  conftest seeded the overrides with `setdefault`, so a shell that still
  exported `DATABASE_URL` snapshotted settings on that database while the
  fixtures used the override: `skip_unless_db_feature` read the wrong
  database.

- **Nested write units commit with their caller on SQLite** (slice 8c). On a
  database whose renderer says `serial_writers` (SQLite), a local contract
  call, a saga step's unit or a child `open_uow()` inside a writing unit of
  the same task and database instance runs as a SAVEPOINT on the caller's
  connection instead of being refused (SANDLOOM-R016). Its rollback undoes
  only itself; the caller's rollback undoes its rows, outbox events and
  command record; its outbox dispatch, `on_commit` callbacks and amended
  command record wait for the caller's COMMIT. Units of other tasks nest one
  task at a time. The guarantee lattice computes the label "commits with the
  caller" (`nested_unit_label`; `effect_label("command", ...)` carries it when
  its `Mechanism` states `serial_writers`) and startup warns once per such
  database. R016 now refuses only a writer whose lock holder is not one of
  the task's open units. Read contracts, and a request's contract read scope,
  read through a read-only unit on SQLite, as on PostgreSQL never seeing the
  caller's uncommitted writes. PostgreSQL is unchanged: no savepoint, a fresh
  unit.
- **Module test suites run on SQLite** (slice 8c):
  `SANDLOOM_TEST_DATABASE_URL=sqlite+aiosqlite:///<dir>/<name>_test.db`. Each
  xdist worker gets `<name>_test_gw<N>.db`, the file's owner is
  `<file>.owner`, the schema is built from the models and emptied between
  tests, the `db` fixture and a test's own sessions begin their transaction
  at their first write (each read sees the last commit until then), the
  application's units nest in the `db` session, and `scratch_database`
  skips. The per-database reset moved to `sandloom.core.drivers.schema_reset`.
  `skip_unless_db_feature(*features, database=)` (`sandloom.sdk.testing`,
  advanced) skips a test whose database instance lacks a feature.

- **Database features as `sandloom.sdk.data` forms** (slice 9 of the database
  capability). `Array(item_type)` (feature `arrays`), `fulltext_index(name,
  *columns, language=)` with `matches(columns, query)` (`fulltext_search`),
  `json_path(column, *path)` (`json_path`) and `json_contains(column, value)`
  (`json_contains`). Each database's renderer writes them; PostgreSQL declares
  all four (`item_type[]`, a GIN index over `to_tsvector` and
  `websearch_to_tsquery`, `#>>`, `jsonb @>`), SQLite `json_path`
  (`json_extract`, numbers through `->`). `json_path` reads the scalar's JSON
  text as stored, the same on both: a string unquoted, `true` / `false`, a
  number as written (`1.50`, `1e2`, `-0.0`, every digit of a large integer).
  It is compared with a `str`; a number on either side (`== 1.5`, `> 2`,
  `Model.id == json_path(...)`, an integer subquery, `coalesce(..., 0)`, a
  number bound to its parameter) raises `TypeError`, since PostgreSQL refuses
  text against a number and SQLite answers differently. Ordering uses each
  database's collation (`.collate("C")` for byte order on PostgreSQL). An index step reads arrays
  only (`NULL` on an object) and a negative one is refused. A module that uses a new form
  declares the feature (SANDLOOM-C030, an error; a `*` import from
  `sandloom.sdk.data` and a declaration it cannot read are findings too),
  and a module whose tables are built
  with `Array` or `fulltext_index`, or that declares a feature, is refused at
  load on an instance without it, naming the module, the form, the feature
  and the instance (SANDLOOM-B033, new). A statement compiled for a database
  without the feature refuses (SANDLOOM-R015, which now names the feature).
  Renderers write the forms through optional contract-2 members; one that
  declares such a feature without them is refused (SANDLOOM-B025), and
  `SqlDialectConformance` compiles each declared form, and runs
  `JSON_PATH_READS` (numbers as written) on the database through
  `read_json_paths`, which a renderer declaring `json_path` must override. Migrations render an
  `Array` as the database's type (`postgresql.ARRAY(sa.String(length=40))`).

- **An application starts on a SQLite file** (slice 8b of the database
  capability). `DATABASE_URL` and `DATABASE_SYSTEM_URL` accept any
  `<dialect>+<dbapi>://` URL, such as `sqlite+aiosqlite:///var/app.db`; startup
  refuses a dialect without a renderer, a DBAPI SQLAlchemy does not know and a
  synchronous DBAPI (SANDLOOM-B024). A database whose renderer says
  `schema_from_models` (SQLite) takes its schema from the models: the app runs
  `metadata.create_all` over every mapped table at startup, and a worker does
  too (`DatabaseProvider.ensure_model_schema`, default no-op). `create_all`
  never alters a table: a file whose columns, nullability, indexes or unique
  constraints differ from the models stops startup naming each difference
  (SANDLOOM-B028, new). Only the new ops setting
  `DB_RECREATE_ON_MODEL_CHANGE=true`, which `sandloom dev run` sets for the app
  it serves, sets such a file aside instead (renamed
  `<file>.stale-<UTC time>` with its WAL; nothing dropped) and builds a fresh
  one; a worker never does, production ignores it.
  `sandloom migrate` refuses such a database (B028; `migrate databases` still
  lists). A renderer that says `development_only` (SQLite) stops a production
  process unless it accepts the new risk `development_database_in_prod`, and
  the strict profile refuses it always (SANDLOOM-B029, new).
  `DATABASE_SYSTEM_URL` on a database without row security is refused instead
  of ignored (SANDLOOM-B026), and every system URL (`DATABASE_SYSTEM_URL`, an
  instance's `system_url`) gets B024's checks too. The platform's modules (identity, tenancy,
  billing, admin) start on SQLite and serve requests; the test harness on
  SQLite is next (slice 8c).
- **SQL dialect renderers, contract version 2.** A renderer states its
  `contract_version`, `name`, `minimum_server_version`, the database features it
  can give (`features()`) and what an error means (`classify_error`). The loader
  refuses another version or an unknown feature (SANDLOOM-B025). A database
  instance now advertises the renderer's features (`skip_locked`,
  `transaction_locks`, `snapshot_reads`, `readonly_transactions` on PostgreSQL),
  and the first connection refuses a server older than the renderer supports
  (SANDLOOM-B030: PostgreSQL 14, SQLite 3.35). An architecture test counts every
  place outside the driver that names a database, and the count may only shrink
  (design/infra-agnostic/spec.md).

- **The kernel's claims and upserts go through the SQL dialect renderer.** A
  renderer gains `greatest(*exprs)` (PostgreSQL `greatest`, SQLite `max`),
  `id_in(column, ids, key=)` (PostgreSQL one array bind, `= ANY(:key)`; others
  `IN`) and `array_insert_sql` (the outbox and audit bulk insert's SQL,
  PostgreSQL `unnest`; `None` elsewhere). The loader refuses a renderer missing
  any member of the contract (SANDLOOM-B025); `SqlDialectConformance` checks
  the new forms.
  The command, HTTP and inbox claims, the outbox writes and `id` matches, the
  saga store, the projection upserts and watermarks build their `INSERT ... ON
  CONFLICT` and `greatest` from it instead of naming PostgreSQL. A completed
  command or HTTP record restarts its expiry on every database (computed in
  Python from the claim, or read back from the row with a warning when the
  completing session did not claim it; it was PostgreSQL-only), and a lock timeout of the
  claim is recognised through `classify_error` (still `Busy`, the unit rolls
  back). The kernel's outbox, inbox, audit and saga tables declare `Uuid` and
  `partial_index`: the PostgreSQL DDL is unchanged, no migration follows. The
  claim and the outbox statements render the same SQL on PostgreSQL.

- **The kernel's locks go through the SQL dialect renderer.** A renderer's
  `transaction_lock` form becomes `lock_statement(key, *, scope=, wait=)` and
  `unlock_statement(key)`: a `LockStatement(statement, parameters)` (from
  `sandloom.driverkit`) that takes (or releases) a named lock, or `None` when
  the database has none. The statement is built once per key shape and the key
  travels in `parameters`; the kernel runs `execute(lock.statement,
  lock.parameters)`, so a lock taken per request builds no SQL. A key is a 64-bit `int`, a
  `(namespace, int | str)` pair or a `str`; PostgreSQL hashes a string on the
  server (`hashtextextended`, or `hashtext` in a pair), so two releases still
  exclude each other during a rolling deploy. The HTTP idempotency try-lock
  (still "busy, never wait"), the projection purge and rebuild lock, the
  migration run-wide and provisioning locks and the chain lock of a direct
  `alembic upgrade` ask it instead of naming PostgreSQL; on PostgreSQL the SQL
  is the same (the migration locks bind the key instead of inlining it).
  `transaction_lock` keeps its signature and SQL and still refuses on SQLite
  (SANDLOOM-R015). `SqlDialectConformance` checks that each lock is a
  `LockStatement` whose parameters bind its statement, or absent, that a
  never-waiting lock selects a boolean, that a session lock has its unlock,
  and that two keys of one shape share the statement and differ in their
  parameters (`test_a_lock_binds_its_key_at_execution`). A renderer may state
  the optional fact `aware_times` (PostgreSQL does): `DateTime(timezone=True)`
  keeps the instant and its DBAPI reads values back aware, so `UtcDateTime`
  converts nothing there and only refuses a naive time; a renderer stating it
  overrides the kit's `read_aware_time` to show it on the database.

- **Locks through the renderer.** The kernel's advisory locks (the HTTP
  idempotency try-lock, the projection purge lock, the migration and
  provisioning locks) come from the SQL dialect renderer's `lock_statement`;
  PostgreSQL takes the same locks with the same keys. `transaction_lock(key)` now
  refuses a key that is not a 64-bit integer (a `bool` included) with
  `TypeError` before it reaches the database.

- **Queue claims without `SKIP LOCKED`.** On a database whose renderer lacks
  `skip_locked`, the outbox relay claims each due row by compare-and-set on its
  lease (`locked_until`/`locked_by`, taken when one row changed, re-checking
  that the row is still due) and the saga sweep claims each due instance by
  compare-and-set on `swept_at`, one short transaction per instance, skipping
  an instance a transition moved since the sweep read it. On this path relays
  and sweeps run safely in parallel but do not split the work: a claim waits
  for a row another worker holds instead of skipping it, and a saga transition
  waits for the instance row lock. Delivery stays at-least-once. The batched
  relay claim needs `skip_locked` and `UPDATE ... RETURNING`; other databases
  use the per-row relay. On PostgreSQL nothing changes; no migration.
- **Timestamps on any database.** `CreatedAt` / `UpdatedAt` are stamped by
  the database's clock at the call through the new renderer member
  `wall_clock()` (PostgreSQL: `clock_timestamp()`, as before; SQLite: the UTC
  time to the millisecond, ties ordered by the UUIDv7 id), and read back as
  timezone-aware UTC times through `UtcDateTime`, new in `sandloom.sdk.data`
  (advanced): a `DateTime(timezone=True)` that writes aware times in UTC and
  attaches UTC to the naive values SQLite returns (the planner's raw executor
  still serves these columns). Use it for your own time columns. On
  PostgreSQL the DDL, the update SQL and the migrations `sandloom migrate new`
  writes do not change; no migration. `wall_clock()` is a required member of
  renderer contract version 2 and checked by `SqlDialectConformance`.
- **Two more renderer forms.** `for_update(stmt, *, skip_locked, read=False)`
  locks the rows a query reads (PostgreSQL: `FOR UPDATE [SKIP LOCKED]` /
  `FOR SHARE`, as before; SQLite: unchanged, its writers are serial) and
  `relaxed_commit_clause()` lets the outbox's mark-delivered commit without a
  durable-flush wait (PostgreSQL: today's `synchronous_commit` term; SQLite:
  none). Both are required members of renderer contract version 2 and checked
  by `SqlDialectConformance`; the PostgreSQL SQL is byte-identical (pinned by
  tests). The kernel's row locks and the mark-delivered statement use them, and
  the kernel names a database at 33 sites, down from 40.
- **Row security through the renderer; application-enforced isolation said
  aloud.** The renderer member `row_security()` returns a `RowSecurity`
  (`sandloom.driverkit`, with `TENANT_SETTING`): the tenant policy DDL of
  `enable_tenant_rls` / `disable_tenant_rls`, the per-transaction binding of
  the tenant (the merged `BEGIN` text included) and the startup role and
  coverage queries. PostgreSQL returns them byte-identical to before (pinned
  by tests); SQLite returns `None`. The binding text is built once per engine.
  `tenant_rls`, `system_url` or `require_system_channel` on a database without
  row security stops startup (SANDLOOM-B026, new). Without them, its
  `TenantScoped` isolation is the ORM guard only: startup warns
  "application-enforced tenant isolation" for the instance, the guarantee
  lattice computes that label from the instance's features
  (`Mechanism.from_features`, `tenant_isolation_label`), and
  `multi_tenant_strict` still refuses it. `enable_tenant_rls_statements` (an
  internal helper) now takes `dialect=`. The kernel names a database at 23
  sites, down from 30.
- **Read-only and snapshot units through the renderer; no silent snapshot
  downgrade.** Renderer members `begin_statement(write=, read_only=, snapshot=)`
  (the `BEGIN` text, `None` for the plain one) and `transaction_options(read_only=,
  snapshot=)` (the SQLAlchemy execution options to the same effect) shape the
  planner's read units and `ReadOnlyDbSession`. PostgreSQL returns today's
  texts and options (pinned against the pre-slice code by tests), computed once;
  SQLite the plain `BEGIN` and no options. A `SnapshotReads` route or a
  `read_scope(..., isolation="repeatable_read")` on a database without
  `snapshot_reads` is refused (SANDLOOM-B027, new): at startup when the default
  database lacks it, else when the scope's read unit opens, before any I/O.
  Before, the planner silently read without a snapshot there. A read-only unit
  on a database without `readonly_transactions` relies on the read-only scope
  and the ORM read guard. The planner adapter's `read_unit` takes
  `snapshot=` instead of an isolation name (`ISOLATION_LEVELS` is now
  `SNAPSHOT_ISOLATION`). The kernel names a database at 15 sites, down from 23.
- **The DBAPI adapter; `DB_READ_ONLY_SESSIONS` needs a guard.** What the
  `sqlalchemy` driver knows about one DBAPI moved behind a `DbapiAdapter`
  (`sandloom.driverkit`: `DbapiAdapter`, `DBAPI_CAPABILITIES`,
  `register_dbapi_adapter`), chosen by the URL's DBAPI: how a lost connection
  looks, the connect arguments carrying the server timeouts, and the fast paths
  (the merged row-security `BEGIN`, the planner's raw executor, the client
  read-only policy, the dead-connection recovery, the reconnect backoff). The
  asyncpg code lives in `sandloom.core.drivers.dbapi_asyncpg`; any other DBAPI
  takes the plain path. An adapter states `contract_version` (1); a driver
  package's adapter may claim only `read_only_policy` and `reconnect_backoff`
  and is never replaced by the shipped one (SANDLOOM-B025). The plain path
  classifies a lost connection through the renderer, so `postgresql+psycopg`
  answers 503 too. The merged `BEGIN` takes its text from the renderer's
  `begin_statement`, the planner's source. On PostgreSQL with asyncpg every SQL
  text, connect argument and error classification is unchanged (pinned against
  the pre-slice code by tests). A new error kind, `transaction_aborted`
  (PostgreSQL's 25P02), replaces the kernel's own SQLSTATE checks.
  `DB_READ_ONLY_SESSIONS=true` on a default database with neither
  `readonly_transactions` nor a client read-only policy stops startup
  (SANDLOOM-B031, new). The kernel names a database at 6 sites, down from 15.
- **SQLite in the `sqlalchemy` driver, for development and tests.** The driver
  serves `sqlite+aiosqlite://` (the new `sqlite` extra:
  `pip install 'sandloom[sqlite]'`). The aiosqlite adapter
  (`sandloom.core.drivers.dbapi_aiosqlite`) turns pysqlite's implicit
  transactions off and emits each unit's `BEGIN` itself, so savepoints work.
  Every unit not declared read-only begins `BEGIN IMMEDIATE`, reads before its
  first write included, so writers are serial; a read-only unit begins deferred
  with `PRAGMA query_only` on. Each connection opens with WAL, `foreign_keys`
  and `busy_timeout` (`DB_STATEMENT_TIMEOUT_MS`: 30 s by default, 5 s when it
  is 0). SQLite now
  declares `transaction_locks` (`transaction_lock` and the projection purge
  lock succeed inside a unit that may write, R015 in a read-only one; new
  `WRITE_LOCK_HELD` in `sandloom.driverkit`), `snapshot_reads` and
  `readonly_transactions`. `SQLITE_BUSY`/`LOCKED` classify as
  `lock_not_available`, `SQLITE_BUSY_SNAPSHOT` as `serialization_failure`. An
  in-memory database, a SQLite URL without `+aiosqlite` and a missing aiosqlite
  stop startup (SANDLOOM-B032, new); only a test engine on one shared
  connection may be in memory, and it advertises neither `snapshot_reads` nor
  `transaction_locks` (its `transaction_lock` refuses, R015). A second unit of
  the same task that begins a write while the task's first unit holds the
  write lock (a local contract call, a saga step, a child `open_uow()`) is
  refused at its BEGIN (SANDLOOM-R016, new) instead of waiting for itself until
  `busy_timeout`. Startup asks each database's DBAPI adapter for a
  build-free `config_problem(url)`. The outbox's AUTOCOMMIT mark-delivered runs on any
  database. `DbapiAdapter` gains `config_problem`, `ping`, `connection_closed`
  and `prepare_engine`: the pool's idle probe and closed-connection check are the
  adapter's (asyncpg's unchanged). The conformance kit requires non-empty
  `transaction_options` for a snapshot unit when `snapshot_reads` is declared;
  a per-statement read unit may begin like the snapshot one only when the
  test sets `read_units_share_one_snapshot` (SQLite). The
  kernel names a database at 5 sites, down from 6.

- **A process refuses a SQLite file replaced under it** (SANDLOOM-B028). A
  recreate (`sandloom dev run` after a model change) renames the file while
  workers, beat or the admin may still hold it open, and they would go on
  writing to the renamed file. Each process now remembers the file it opened
  (device and inode) and checks the path at each connection checkout, one
  `stat`; once the path names another file, or none, the checkout fails with
  `DatabaseFileReplaced`, which names the file and says to restart the
  process. The process that sets the file aside opens the new one. Only a
  development-only database (SQLite) is checked; PostgreSQL pays nothing.
  Restart the workers, beat and admin after a recreate.

### Changed

- **A full-text `language` is the text's language by its English name**
  (`fulltext_index`, `matches`): one of `FULLTEXT_LANGUAGES`, or `"simple"` for
  no stemming. Each SQL renderer maps it to its own configuration; PostgreSQL
  uses its text search configuration of the same name, so existing values and
  indexes are unchanged. A name outside the list is refused.
- **`conflict_insert`'s shape is documented as database-neutral**: the key a row
  conflicts on, and skip or update. A renderer for a database without
  `ON CONFLICT` returns its own insert with the same methods.

- **The inspection index records no line numbers** (`.sandloom/inspection.json`,
  schema 2). A route's or saga step's source is its file and qualified function
  name; `sandloom context` and `sandloom graph` look the line up when they
  print. An edit or a reformat above a route no longer makes the tracked index
  stale, and two branches no longer conflict on it for that reason. Its
  `distributions` record the public version, without a local `+g<sha>` build
  tag, so a framework rebuild leaves it current. Readers still accept a
  schema 1 index, and `sandloom graph diff` compares across both. It
  compares a route's or step's source by file only: moving a handler within
  its file is not a reported change (a rename still shows in the route's
  `name`).

  **Upgrade:** run `uv run sandloom generate` and commit
  `.sandloom/inspection.json`.

- **Docs: the organization billing gate on a route without `org_id`.** The
  `org-gate` recipe (`sandloom docs recipe org-gate`) and
  `docs/modules/http/authorization.md` say to use
  `of=Account.org(param=None)`, the organization the request is bound to, on a
  tenant-bound route with no `org_id` in its path or query
  (`Account.org(param="org_id")` fails SANDLOOM-C027 there), and that
  `Account.bound_tenant()` also accepts a personal tenant.

- **`UtcDateTime` is a beginner name**: `from sandloom.sdk import UtcDateTime`,
  like `CreatedAt`, with no `# sandloom: advanced` marker; the beginner tier
  is 30 names. SANDLOOM-C029 requires `UtcDateTime()` for every time column
  in module code, so its fix used to fail SANDLOOM-T009 unless the import
  carried a marker. `sandloom.sdk.data` still exports it.

- **Command dedupe and saga crash recovery are stated for both databases**
  (G-CMD-01, G-SAGA-07, G-UOW-09). A command's dedupe record commits in the
  same transaction as its effect: the provider's own unit, or on SQLite the
  caller's transaction a local command joins. A saga step that crashed after
  its effect committed is replayed from the command log where the provider
  commits on its own (PostgreSQL); on SQLite the effect, its record and the
  step's state commit together, so a crash loses all three and the redrive
  runs the step once. G-UOW-09 now says a unit nests only inside a caller
  that has already run a statement. The saga crash tests are laws that hold
  on PostgreSQL and SQLite. One behaviour changed, on SQLite only: a forward
  command step whose provider commits on its own (over RPC, or on another
  database instance) first commits its "started" marker in a transition of
  its own (`marked`), then calls in the next one. Before, the marker joined
  the calling transition and a crash after the provider committed lost it,
  so the deadline compensated without resolving the step and the post-TTL
  guard could re-issue it. PostgreSQL is unchanged.

- **An application from `sandloom new` runs on SQLite out of the box.** Its
  `dev` dependencies bring the framework's `sqlite` extra (aiosqlite), and its
  README says how: `DATABASE_URL=sqlite+aiosqlite:///./data/app.db` with
  `CACHE_URL` / `BROKER_URL` in `.env`, outside the `sandloom dev` block.
  A `DATABASE_URL` whose database takes its schema from the models (SQLite)
  is the checkout's own database when it is the assignment that wins in
  `.env` (the last one) and stands outside the block. `sandloom dev run` then
  serves it and starts no dev services; before, it started PostgreSQL and
  Redis in Docker and served the app on them. `sandloom dev up` refuses and
  leaves `.env` as it is; before, it commented the line out. A PostgreSQL
  `DATABASE_URL` outside the block is handled as before. `sandloom migrate
  drift`, the "migration drift" step of `sandloom test`, says it skips on a
  database without migration chains instead of failing with SANDLOOM-B028,
  so `sandloom test` passes on SQLite.

  **Upgrade:** an existing app adds `sqlite` to its `sandloom[check,testing]`
  dev requirement to run on SQLite. The `.env` change of `sandloom dev up`
  and `dev run`: see Breaking changes.

- **The API docs look like sandloom.dev outside production.** `/docs` (Swagger UI) and
  `/redoc` get the site's header with the app's name and links (console, Swagger UI,
  ReDoc, Sandloom docs), the caracal in the tab, Manrope and Hack, the
  site's surfaces and accent, operation cards with method colours that fit them, and
  a theme switch in the header (system, light or dark, kept in the browser; ReDoc is
  redrawn in a dark theme of its own). The fonts ship in the wheel with their licenses and are
  served by the app (no font service). Swagger UI keeps the authorization across
  reloads and shows request durations. Production keeps FastAPI's own pages: a
  deployed app's API docs are the app's.
- **Seeded test runs hand the slow files to the workers first.** With a seed
  (every `sandloom test`, `--sandloom-shuffle`), the shuffle plugin turns off
  pytest-xdist's `--loadscope-reorder`, which handed the files of `--dist loadfile`
  out largest first, and puts the files that hold a test marked `slow` first. A long
  one-test file used to start after every other file; it now starts at once. In the
  framework's full suite this alone took ~150 s off the wall time. (tm: test-speed)
- **`sandloom test` runs the architecture rules once.** The `sandloom check` step
  records what it found, and the framework's architecture tests read it back instead
  of running every rule again; run alone, they still run the rules. (tm: test-speed-2)
- **The framework's own checks are faster.** The package check builds, installs and
  smoke-tests the distributions side by side (131 s to 29 s alone), the docs
  generator check builds its scratch apps side by side (15 s to 7 s), and the
  pre-push hook runs the suite in a printed random order, like CI. Fixed waits in the
  tests became waits for the event itself (a lock waited on, a key expired, a
  statement running). (tm: test-speed, test-speed-2)

### Fixed

- **Two applications in one process no longer share a runtime.**
  `create_app` moves the process default core to the app it builds last, and
  kernel paths outside a request handler (event publishing, units, services)
  read the active core. A request of the first app could then publish to the
  second app's event bus. Every request and the app's lifespan now run with
  their own core bound to the context (`use_active_core`), and the
  background tasks they start inherit it. The binding carries the app's
  infrastructure registry too, so `cache()`, `notifier()`, the object store
  and the task queue a module resolves are its own app's.
- **The service registry's strict name check cannot be skipped.** It was
  imported under `except Exception`, so a failed import registered services
  under the weaker check; the import is now required.
- **A refresh no longer mints a role removed while it ran** (CWE-362). The
  refresh read the user's roles before its issuance check and minted the
  access token later; a role change committed in between revoked it only if
  the token was minted within the revocation's clock skew. The refresh now
  collects the claims after the issuance check and the token's consume, and
  stamps the token at that read (`create_access_token(..., claims_read_at=)`).
  A revocation mark the check saw lifts the token past it; a mark noted after
  the read never does, whatever the issuer and revoker clocks say. A refresh
  takes one more statement (the claims are no longer read with the token).
  A later change revokes a token stamped past a mark set into the future,
  too: a refresh that saw a mark within the last clock skew stamps its token
  past it, and a second change committed before that mark passed, from a
  clock whose `now + skew` was lower, kept the stored maximum and left the
  token valid. A revocation that finds the stored mark at or past its own
  instant now writes it one microsecond further, above every token stamped
  past it. The tokens the revoking request mints after the call stay valid:
  they are stamped past that value, and the writes of one revocation (the
  `require_immediate` early mark, the post-commit write, the durable
  applier's replay) recognise each other through an identity in the value's
  digits past the microsecond, so a repeated write does not move the mark
  again. `core.auth.tokens_revoked.v1` gains the optional `revocation_id`
  field. The durable applier also lifts past a `require_immediate` early
  mark whose post-commit write was lost. Concurrent revocations of one
  subject still all succeed; the stored mark ends at their maximum or a few
  microseconds past it.
- **Billing named PostgreSQL in its code.** Its intent insert read the partial
  index's predicate back as `dialect_options["postgresql"]`; the predicate is
  now the model's own constant. SANDLOOM-C028 now reports a module that reads
  one database's option of a schema construct.
- **A system channel on another database than its instance is refused at
  startup** (SANDLOOM-B026). `DATABASE_SYSTEM_URL` naming a SQLite file next to
  a PostgreSQL database passed when no row-security option was set.

- **A green `sandloom test` no longer leaves a generated file stale.** With a
  project's `fix = true`, `ruff check` could rewrite source (an import sorted
  onto several lines) after the generated-files check had passed, moving the
  routes the inspection index pointed at: `sandloom test` was green and
  `sandloom test --ci` on the same tree failed with SANDLOOM-T015. Developer
  mode now runs `ruff check` first; `--ci` is unchanged (it fixes nothing).

- **The read planner's prefix filter is literal, and keeps its case, on
  SQLite.** The general form bound `_` and `%` escaped with backslashes,
  PostgreSQL's default `LIKE` escape, without naming the escape; SQLite has
  none, so `D_v` found nothing (`examples/projecthub`'s filter test on
  SQLite). And SQLite's `LIKE` folds ASCII case, so a case-sensitive `prefix=`
  matched case-insensitively. The filter is now the renderer's: two optional
  members of renderer contract 2, `prefix_pattern` and `prefix_match` (both or
  neither, SANDLOOM-B025; checked by `SqlDialectConformance`). PostgreSQL
  keeps `LIKE` / `ILIKE` with a backslash `ESCAPE`; SQLite writes a
  case-sensitive prefix as a `GLOB` (`*`, `?`, `[` as one-character classes)
  and a case-insensitive one as `lower(...) LIKE lower(...) ESCAPE`.
- **Framework tests that failed on a busy machine.** Waits sized for an idle
  machine (a 100 ms projection read, a 30 ms reconnect budget, 0.1 s RPC attempts
  in a 0.4 s call, a 60 ms stream lease, a wall-clock micro-benchmark, a 2 s RPC
  timeout) failed under load; each now has room, or waits for the event, and
  still asserts the same thing. `test_dev_external` used Redis index 860 while the
  test Redis has 256 databases. (tm: test-speed, test-speed-2)
- **A failed `sandloom dev up` names the cause.** Docker wraps long errors, and the
  message showed only the last wrapped line (`(exit status 4))`); it now starts at the
  line that names the error and joins the lines it wraps onto. Images the dev and test
  services share are listed and pulled once, without `docker pull` output.
- **A cancelled post-commit dispatcher no longer outlives its event loop.**
  On SQLite a cancel landing in a statement came back as
  `PendingRollbackError`: the SQLite adapter's rollback hook read the state of
  the connection the cancel had invalidated. The dispatcher logged it and waited
  on its queue forever, and the loop's close (a test's teardown, a worker's
  shutdown) never returned: a third to half of the runs of a test file hung. The
  hook now skips an invalidated connection, so the cancel comes out, and the
  write-lock mark of an invalidated connection is released when the pool
  invalidates it: the same task's retry on another connection is no longer
  refused as a nested writer (SANDLOOM-R016). The dispatcher, its marks, and the
  in-line publish and mark of a `db_session()` unit (workers, scripts) end on a
  cancellation whatever error a driver turns it into. The unmarked rows stay
  the relay's, as before.
- **Identity, tenancy and billing stamp and compare times with the database's
  clock in the stored format** (`WallClock()`, was `func.now()`): enabling 2FA,
  issuing an operation intent, and superseding, revoking and accepting an
  invitation. On SQLite `func.now()` wrote whole seconds, which compared with
  the microsecond text of the `expires_at` column within a second off. On
  PostgreSQL the time is the statement's (`clock_timestamp()`) rather than the
  transaction's start; no schema change.
- **Billing's reconciler could not escalate an intent on SQLite.** Closing an
  owed compensation whose checkout session was paid meanwhile wrote
  `greatest(...)`, which SQLite does not have; it is a `CASE` now.
- **The test harness never waits without bound.** The PostgreSQL schema reset
  sets `lock_timeout` (30 s), so a database shared by mistake with another
  run's open transaction fails at once instead of hanging (no fallback reset
  waits again); creating a worker's database connects with a 5 s timeout. The
  SQLite and PostgreSQL fixtures of the nested-units tests, and
  `open_test_engine`, finish the post-commit dispatch before closing their
  engine (bounded; a slow drain never fails the teardown).

## [0.7.0a10] — 2026-11-03

### Added

<!-- lookup -->
- **`sandloom admin list`** names the platform administrators, whether each has a
  password and the last sign-in. In production it needs `--confirm-production
  --reason`, is audited (`identity.admin.listed`) and masks addresses unless
  `--show-emails`. (tm: first-run-polish)
- **A start page at `/` outside production**: the address `dev run` prints links
  to the console, the API docs and `/health` instead of answering 404.
- **The console keeps its session across a reload outside production**
  (sessionStorage, never localStorage); production keeps it in memory only.
- **An initial commit** after the wizard's own `git init`, when git has a user name
  and email (`.env` stays out).
- **PostgreSQL and Redis without Docker**: `sandloom dev up --services external
  [--database-url URL] [--redis-url URL]` uses servers you already run (Homebrew,
  Postgres.app). It creates the app's database and writes the same `.env` block and
  `.env.test.local`; the choice is kept, and no `dev` command calls Docker after it.
  `sandloom new` asks how to run them (Docker, your own servers, or later) and takes
  `--services docker|external|none`, `--database-url`, `--redis-url`. (tm: wizard-ux-2)
- **`sandloom dev run` says what runs** once the app answers: the app, the admin
  console, the API docs and `/health`, in one block after uvicorn's own lines.
- **A favicon outside production**: `/favicon.ico` is the caracal in the brand
  colours; the start page links it.
- **`sandloom admin create --quiet`** prints no success line (the wizard's summary says
  it). `--if-missing` no longer needs `--invite` or `--password-stdin` when the address
  is already an administrator.

### Changed

<!-- lookup -->
- **`sandloom explore` is marked experimental** in `sandloom --help` and the docs;
  `graph` and `context` stay stable. The wizard's summary also lists the API docs.
  (tm: wizard-docs-line)
- **The `sandloom new` wizard, round two** (tm: wizard-ux-2). It welcomes with the
  site link and asks in plain words. The setup question says what it does and how
  long it takes. After the setup comes the console administrator: `admin create`
  asks the password on the terminal, so the wizard never handles it. A closing
  summary says how to start the app and what to open; help and the repeat command
  come after.
- **`sandloom new` makes a git repository with a first commit by default**, as
  `cargo new` does; `--no-git` skips it, also with `--yes`. Inside an existing
  repository it creates none and commits nothing. The first commit runs no hook and is
  not signed.
- **identity's password policy checks the length** (8 to 100 characters) wherever it
  applies. `admin create`'s prompt names the address, the app and the minimum length.
- **Two apps in one repository** share the dev containers but never a database, a
  test database, a port or a `.env` block.
- **The Architecture explorer's header** shows the caracal instead of a letter.

- **Each checkout has its own app port.** The first `dev up` picks 8000, else the
  next free port, and keeps it; `dev run`, `admin create` / `invite` links and the
  wizard's summary use it.
- **`dev run` starts stopped dev services** first, the way `dev up` does, and exits
  0 when stopped with Ctrl-C.
- **Quieter boot.** Module loading, built drivers, the planner, a first boot's
  schema file, the pool's dispose and the generated dev override log at DEBUG;
  `--debug`, `SANDLOOM_DEBUG=1` or `LOG_LEVEL=DEBUG` show them. The wizard's
  spinner shows no log line. `dev down` prints one line (`--verbose` for
  Compose's output); `dev up` suggests the migrations only for a new or empty
  database.
- **App names that shadow an import are refused**: `test`, `tests`, any stdlib
  module, and the import names of installed packages (`redis`, `sandloom`).
- **A failed wizard step** shows its reason first, no traceback that repeats it,
  and the remaining commands one per line.
- **The administrator's email** from `git config` needs a confirmation; the summary
  says "Sign in as …" and how to get a new password. The console's failed sign-in
  names `admin list` and `admin invite` outside production.
- **The console names users by email** in "Recent activity" and the audit pages.
- **A first password set through a set-password link** is audited as
  `identity.user.password_set`, not `identity.password.reset`.
- **A faster owner console.** `/admin/` serves its hashed assets precompressed
  (brotli, gzip; built by `admin/scripts/compress.mjs`, also used by the standalone
  nginx through `gzip_static`), gzips the admin manifest, and lets the browser
  keep its fonts and icons with `no-cache` and an ETag (a 304) instead of
  `no-store`; the entry page stays `no-store`. A list no longer shows its pagination under the loading
  rows, where it jumped down once rows arrived. Lighthouse, median of 3, cold
  cache: transfer 783 → 223 KiB (sign-in) and 839 → 278 KiB (Users); mobile
  Users performance 72 → 95, LCP 5.9 → 2.8 s, CLS 0.146 → 0.009. (tm: console-perf)
- `sandloom new --help` hides the contributors' `--framework-*` flags.
- The generated README no longer hard-codes `:8000` and drops the outdated
  verification-mail paragraph.

### Fixed

- **A fresh app with a short name passes its own format gate.** `asgi.py` lays out
  its `create_app(...)` call as `ruff format` does for that name; `demo` failed
  before. The docs snippet generator creates its apps with `--no-git`.
  (tm: wizard-ux-2)
- `dev down` then `dev up` no longer moves a port Docker Desktop releases late.
- A startup task that cannot reach PostgreSQL or Redis logs one line with the
  fix instead of a traceback; in development the app reports an unreachable
  database once.
- **`dev up --services external` never adopts a database it did not create.**
  An existing database with the app's name on your server (another project's) is
  refused instead of migrated into; the databases it creates carry a comment
  (`sandloom dev: <checkout>`), and `dev reset` and `dev prune` drop only those.
  A database an earlier build created and `dev.json` records is marked on the next
  `dev up`.
- **`--services external` takes only empty Redis indexes** on your own server, below
  its `databases` setting: `dev reset` and `dev prune` flush them. `dev.json` is
  owner-only (0600) once it holds the servers' URLs.
- **`sandloom new` with your own servers on the usual ports** no longer fails after a
  successful setup; a failed setup with `--yes` exits 1. Its git calls ignore a hook's
  `GIT_DIR`.
- **`/admin/index.html` carries the console's CSP**, `Accept-Encoding` q-values are read
  as numbers, and a browser that blocks `sessionStorage` still gets a working console.
- **`sandloom admin list`** shows sign-in times in UTC whatever zone the driver returns.
- **`--services external` refuses URLs whose security it would drop:** `rediss://`,
  a Redis ACL user, Redis URL options and PostgreSQL `?sslmode=…` (or any query
  option) were silently lost, sending passwords in cleartext.

## [0.7.0a9] — 2026-11-03

### Added

- **`sandloom new` asks at a terminal.** Without a name it asks what the flags
  leave open, from the app's name to its first administrator. The setup runs
  the quickstart up to the migrations, then `admin create`, one line per step.
  A failed step shows its last lines and the commands left. The summary ends with a pinned `uvx`
  command that makes the same app with no question. `git init` runs first
  unless the app is inside a repository.
- **Scripts and agents get no question.** `--yes` (alias `--no-input`), CI,
  a pipe or a coding agent's shell (`CLAUDECODE`, `CODEX_SANDBOX`,
  `GEMINI_CLI`, `CURSOR_AGENT` and others) mean no question. Then the output
  ends with the "Next steps" block, as before. `--setup` and
  `--admin-email` run the setup without questions; `--plain` turns off
  colour and redrawn lines.
- **The Sandloom look in the terminal.** `new`, `dev up`, `dev status`,
  `dev run`, `admin create`, `admin invite` and the one-line connection
  errors use one accent colour, symbols with an ASCII fallback, and colour
  only at a terminal. `NO_COLOR` turns it off and `FORCE_COLOR` turns it on.
  Without colour the text is unchanged.

### Changed

- **An app name may not shadow a standard library module** (`json`,
  `email`): `sandloom new` refuses it, with or without the wizard.

## [0.7.0a8] — 2026-11-03

### Added

- **`sandloom dev`: local services without collisions.** `uv run sandloom dev up`
  starts Postgres and Redis once per repository, on free ports it keeps. Each
  checkout or git worktree gets its own database and Redis indexes, written into a
  marked `.env` block and `.env.test.local`. Several agents can run it at once:
  commands wait for each other, and `reset` and `down` refuse while others use the
  services. Also `dev status [--json]`, `run [--port N|auto]`, `reset`,
  `down [--all] [--volumes]`, `prune` and `logs`.
- **Separate test databases for parallel runs.** Two `sandloom test` runs in one
  checkout get separate test databases and Redis indexes (test-run slots).
- **One-line connection errors.** A command that cannot reach PostgreSQL or Redis
  prints one line with the fix (SANDLOOM-R014); `--debug` shows the traceback.
- **`sandloom admin create --email ADDRESS`** creates the first console
  administrator. At a terminal it asks for the password twice; `--invite` prints a
  one-time set-password link (15 minutes) for agents and CI; `--password-stdin`
  reads one line from a pipe. No password is ever written to a file.
  `sandloom admin invite` issues a new link.
- The console has a set-password page. While no administrator exists, its sign-in
  page and the app's startup log name the command.
- **Two-step console sign-in.** The sign-in page asks for the email and password
  first, and for the two-factor code on a second screen only when the account has
  two-factor sign-in turned on.
- `NOTIFIER_LOG_LINKS=true` (local development) prints the links an email carries.
  Production refuses it unless the risk `log_links_in_prod` is accepted.

### Changed

- The quick start of a new app is `uv sync`, `uv run sandloom dev up`,
  `uv run sandloom migrate upgrade-all --apply`, `uv run sandloom dev run`. The dev
  compose file has no fixed `name:` and needs its port variables.
- Test-resource owners include a machine id; markers written before stay valid.
- `sandloom security grant-admin` no longer marks an unverified address verified.
  It refuses it; `sandloom admin create --take-over` makes the account an
  administrator and ends its old password.
- **Choosing coding agents is a checklist.** `sandloom new` and `sandloom add skills
  --choose` show the agents with the installed ones checked: arrows move, space
  checks, Enter confirms. Where single keys cannot be read, the typed answer stays.

## [0.7.0a7] — 2026-11-03

### Added

- **Skills for your coding agents.** `sandloom new` asks which coding agents the
  project uses, with the installed ones marked, and writes the skills where each
  reads them: `.claude/skills` (Claude Code), `.agents/skills` (Codex, Gemini CLI,
  Cursor, Copilot, OpenCode, Amp, Devin Desktop), `.kiro/skills` (Kiro), plus
  `CLAUDE.md` / `GEMINI.md` pointers. `--agents claude,codex` chooses without a
  prompt. The choice is kept in `.sandloom/agent-files.json`.
- An `sandloom new` app gets the module-author contract in `<app>/modules/AGENTS.md`.
- The `schema & deploy` step of `sandloom test` reports an advanced `sandloom.sdk`
  import without a marker in an application's modules (SANDLOOM-T009).

### Changed

- Applications from `sandloom new` and the examples limit function complexity
  (ruff `C901`, threshold 10, outside tests), as the framework does.
- `sandloom add skills` replaces the agent files it wrote earlier with the
  installed version's, and keeps only the files you edited (`--force` replaces
  those too). `--agents` and `--choose` change which agents it writes for. Run it
  once after upgrading: files written before this version are treated as edited.
- `sandloom check` prints the error catalogue's text for each rule, naming the
  1.0 API (`Event.publish()`, `@on`, `Contract(REF)`), the same text as
  `sandloom explain`.

### Fixed

- `sandloom add --help` lists `deploy`, and `sandloom add --root . deploy --help`
  reaches the deploy options.
- The `sandloom[admin]` extra requires the current `sandloom-admin` version; it
  pointed at `0.7.0a5`, which was never published.

### Security

- The admin console's runtime image upgrades expat to 2.10.0 (four advisories,
  one high).
- The 13 Debian advisories new since the runtime baseline (sqlite3, gcc-14) are
  reviewed and recorded; Debian ships no fix for any of them.

### Documentation

- The docs sections follow one path: Getting Started, Develop with AI, Modules
  (with the batteries), Infrastructure, Admin Console, Deploy and operate,
  Advanced, Reference, Contribute. Old URLs forward to the new pages.
- New pages: the toolchain, generators, agent tooling and checks.

## [0.7.0a6] — 2026-11-01

### Added

- **The admin console is a package.** `sandloom-admin` carries the prebuilt console and
  serves it at `/admin/`, with no Node or separate image. Add it with `sandloom new
  --with admin` or `sandloom[admin]`. It is off in production until
  `ADMIN_CONSOLE_ENABLED=true`, and `ADMIN_CONSOLE_DIST` serves your own build.
- `sandloom generate` writes `<app>/shared/admin-manifest.json`, and `sandloom test`
  fails when it is stale (SANDLOOM-T016).
- `sandloom security grant-admin` creates an application's first platform
  administrator, with a dry run and an audit record.

### Fixed

- The console no longer calls billing's API in an application without billing.

### CI

- Wait for a newly created GitHub draft release to become visible in REST reads.
  Retry only reads, with a fixed limit; preserve single create/upload operations
  and fail-closed checks for conflicting source tags and asset hashes.

## [0.7.0a5] — 2026-10-31

### Breaking changes

This alpha changes infrastructure extension APIs. Review the
[0.7.0a4 → 0.7.0a5 upgrade steps](https://sandloom.dev/docs/operate/upgrade/#upgrading-from-070a4-to-070a5)
before upgrading an application or a driver package.

- Replace string-based `capability()` / `Capability()` declarations with typed
  `CapabilityRef[P]` references. The built-in accessors retain their names and
  now expose typed operation Protocols.
- Replace `sandloom.infra` registration callbacks with named driver classes in
  `sandloom.drivers`; custom capability specs use `sandloom.capabilities`.
  Drivers declare a contract version and their supported features.
- Remove required operations from feature requirements; explicitly accept the
  `experimental_capability` risk when using experimental capabilities in production.
- Install a real driver package before selecting the removed S3/GCS/YC placeholders.

### Developer experience

- Document the framework's vocabulary in a glossary and use one name per concept:
  "standard module" for identity, tenancy and billing, "driver" for a backend
  implementation. Add guides to write a driver and to customize a standard module.
  Reorganize the navigation into Learn, Concepts, Build, Operate, Reference and
  Project. Remove the compatibility page `docs/CONTRACTS.md`.
- Add `sandloom.driverkit`, the API for driver packages, with the `notification`
  contract and the kit `sandloom.driverkit.testing.NotifierConformance`. Modules may not
  import it, or an installed driver (SANDLOOM-C004). See ADR-0011.
- Drivers are found by name: an entry point `"<capability>.<driver>"` in
  `sandloom.drivers`, imported only when `INFRA` selects it. This replaces the
  `sandloom.infra` group and `register(registry)`. A selected name with two providers,
  or a driver that cannot be used, stops startup (SANDLOOM-B021, B022), and a built-in
  driver can no longer be replaced silently.
- `cache()`, `notifier()`, `objectstore()` and `taskqueue()` return Protocols of what a
  module may call. `capability(ref, name)` and `Capability(ref, ...)` take a typed
  `CapabilityRef[P]`.
- A driver declares features once, on its class. An instance reporting others is refused.
  Required methods are no longer features: `CapabilityRequirement("cache",
  features={"incr"})` becomes unnecessary and is refused as unknown.
- An experimental capability in production needs the accepted risk
  `experimental_capability` (SANDLOOM-B023).
- Remove the `s3`, `gcs` and `yc` placeholder drivers. Selecting one without a driver
  package is the ordinary "no registered driver" error.
- The architecture explorer now answers who is linked and why. The module layer
  draws one labelled line per direction of a module pair and no longer collapses
  mutually linked modules into one column. Selecting a block or line highlights its
  links. The inspector lists what a module provides, calls, publishes and listens
  to, and who publishes and receives an event. A module filter in the contracts
  layer shows the modules on the far side of each interface. A contracts layer too
  large to read opens with a module chooser. Declarations without a provider appear
  at the top of the page. Search also finds routes and tables. `sandloom graph`
  prints unresolved declarations as a sentence rather than a raw dictionary.

### Fixed

- `sandloom generate` no longer opens a database when `SANDLOOM_TEST_DATABASE_URL`
  is set. Following the quickstart's port note failed with `Connection refused`
  before the services were started.
- The test harness refuses a URL with `localhost` and a port from 32768 up. Such a
  connection can reach itself, and the client reads its own request as the reply, which
  shows up as random test failures.
- `INFRA` no longer passes a default instance's options to a different driver.
  Selecting a plugin driver handed it the `SMTP_*` values, including the password.

### Added

- `Notification.body_fields`: the values a notification's body was built from, as
  sensitive as the body. Identity's mail fills them, so a notification driver can
  render its own templates by `data["kind"]` without parsing the text.

### Security

- Restrict shipped and generated application containers to a read-only root,
  no capabilities and no privilege gain, with a bounded private `/tmp` and
  persistent `/app/data`. Apply the same boundary to migrations, workers and beat.
- Remove nonessential runtime administration packages and SUID/SGID bits without
  forcing Debian dependency or protected-package removal. Keep package metadata
  for full vulnerability scans; add a real kernel/filesystem check to Docker CI.
- Review all 68 Debian findings individually, with repeatable component and
  authenticated zlib source/binary evidence. Keep unresolved CVEs visible;
  the evidence checker rejects new findings and invalidates stale conclusions.

- Quote restored PostgreSQL catalog identifiers, including foreign-key columns,
  before checking backups; handle quoted names without changing query semantics.
- Restrict architecture-viewer documentation links to HTTP/HTTPS and retain
  text-only rendering of imported model labels.
- Extract local CI source archives with Python's `data` filter, rejecting
  escaping links and special files. Keep profiler output private and run its
  container as the operator; quote benchmark catalog identifiers.
- Remove vulnerable admin build dependencies `uri-js` and `braces`. Replace
  Ajv's URI parser with `fast-uri` and guard picomatch's repeated-wildcard
  extglobs with a version/hash-pinned install patch and timeout regressions.
  Snyk still reports picomatch's version advisory; the mitigation is documented
  without a scanner ignore. Record the complete Snyk finding review.
- Apply pinned Alpine security backports for brotli, curl, musl and zlib in
  the admin runtime image, retaining its unprivileged user. Record unresolved
  Debian runtime advisories separately from fixed application dependencies.

## [0.7.0a4] — 2026-10-31

### Developer experience

- Add `sandloom graph` for a compact project map and `sandloom context MODULE`
  for module purposes, public signatures, money risk, dependencies and owned
  file navigation. Text is the default; JSON exposes stable IDs and evidence.
- Add `sandloom explore` to generate and open a standalone architecture viewer.
  Show module/interface/infrastructure layers with obstacle-aware arrows,
  separate disconnected modules, readable scale and scoped filters.
- Inspect declared saga sequences, compensation and states, framework route
  lifecycles, interface impact and architecture differences against saved
  indexes or local Git revisions. Explain concrete changed declarations.
- Ship the module-context agent skill and current inspection instructions in
  generated applications. Cold graph/context reads need no app imports,
  environment configuration or backend connections.
- Align all four package versions, generated application dependency floors,
  README and documentation with `0.7.0a4` through the release synchronizer.

### Reliability

- Give the RPC compatibility self-test one overall startup deadline so a slow
  first loopback connection does not spuriously reject a working transport.
  Preserve bounded probing, guard checks and the httpx fallback.

- Classify installed modules inside a project-local environment as external
  providers so cold inspection preserves source ownership.

### Security

- Update admin build tools to fixed glob 14.0.2 and minimatch 11.0.1. Preserve
  legacy consumers with a version-specific export compatibility patch and
  install-time regression tests; keep the complete npm audit gate enabled.

## [0.7.0a3]

### Security

- Require Authlib 1.9.1 or newer in identity, update the dev virtualenv to
  21.14.13, and refresh the benchmark lock and Cachegrind export with patched
  Authlib, Pillow, certifi and joserfc. Check the export against the benchmark
  lock in CI and include all maintained dependency manifests in PR review.

### Developer experience

- Synchronize current package pins, scaffold requirements, README and documentation
  from the framework package version; fail CI, package checks and site builds
  when release references drift. Preserve historical releases and audit evidence.

- Make tenancy's initial migration install its own `citext` prerequisite on a
  fresh database, including deployments without identity.
- Fix the standalone CLI handoff for all standard batteries: defer generation
  when app dependencies are missing, print a clear installation note, and run
  generation immediately after `uv sync` in every quickstart. Validate bare,
  identity, tenancy, billing and combined applications in parallel CI jobs.

- Link framework error diagnostics, warnings and offline explanations to their
  exact sections at `sandloom.dev/docs/reference/error-codes/`.
- Update installation instructions, README badges and examples to the current
  release baseline, `0.7.0a3`.

### CI and publishing

- Make the load-client precision check independent of response-time variance;
  keep coarse-clock negative controls and verify the client with a controlled
  high-resolution clock.

- Start full serial isolation without a change-classification barrier, and
  avoid repeating additional audited child-only probes in that pass. Keep
  every in-process isolation case and all full-matrix tests. Record fixture
  measurements and primary-source comparisons of mature projects' CI.

- Use reviewed Node.js 24 Actions, with a single uv cache writer per Python key.
- Speed up child-server readiness probes and close the conformance matrix at
  the end of its test module. Avoid repeating child-process-only probes in the
  serial isolation pass; the full compatibility matrix still runs them.
- Create GitHub Releases after successful PyPI verification, using the exact
  reviewed archives, changelog notes, source commit and SHA-256 manifest.

## [0.7.0a2]

### Publishing

- Prepare all four `0.7.0a2` packages and update the generated-application baseline.
- Publish through GitHub OIDC after full validation and explicit owner approval.
  Reuse the exact validated archives, retain their hashes, resume matching partial
  uploads and verify the final PyPI files. Manual runs default to dry-run mode.

### Package metadata

- Refresh PyPI descriptions for the framework and its identity, tenancy and billing
  modules, including the AI-driven positioning, pluggable infrastructure and
  deployment model. Description changes take effect with a new PyPI release.

### CI

- Add one required merge check covering the suites selected for each PR. Run
  documentation, packages, architecture, admin and dependency review through
  the main workflow without duplicate PR triggers. Failed, cancelled or
  unexpectedly skipped checks block merging; manual full validation stays opt-in.

### Documentation

- Update contributor instructions, installation, package descriptions and
  generated application READMEs to reflect the published alpha. Clarify the
  build-only release workflow and branch-protection verification procedure.

## [0.7.0a1] — 2026-10-28

Initial public alpha release of `sandloom`, `sandloom-identity`,
`sandloom-tenancy` and `sandloom-billing`. Dependencies and generated apps
explicitly admit the alpha release. Earlier headings describe internal versions.

### Fixed

- Remove compromised emSign CA trust: require `certifi>=2026.10.19`, use
  `uv>=0.13.4` in tooling/builds and Python 3.12.16 in the production image.
- Contract DTO copies preserve matching validation/serialization aliases and
  distinguish models and enums with the same name across provider submodules.
- Automatic module discovery refuses ambiguous providers before registration.
- A fresh reviewed source export passes its own selection check without a commit.

### Breaking — `sandloom generate`; contract DTOs authored in the provider (2026-10-28)

- `sandloom generate [module ...]` writes every generated file: module, route
  and contract snapshots, contract stubs, DTO copies and exported event
  schemas, after the compatibility checks (an incompatible change, SANDLOOM-T001
  / T004 / T005 / T007 / C012, writes nothing; a weaker route policy is still
  approved only by `sandloom routes snapshot --write`). `sandloom test` never
  writes, in dev or with `--ci`: a stale file fails with "generated files are
  stale: run `sandloom generate`". Every `sandloom add` generator and
  `sandloom new` run `sandloom generate` last.
- A provider authors its contract DTOs (pydantic models, Enums) in its own
  `schemas` module. `sandloom generate` writes a wire-shape copy of each one a
  signature names into the shared DTO package (`<shared>/contracts/<module>_dto.py`,
  marked `@dto_copy`); the stub names the copy and carries its Protocol
  (`ContractRef("x.y.v1", Protocol)`). A `Contract(REF)` caller receives the
  copy, locally and over RPC; the provider receives its own class. A copy
  carries fields, types, constraints, defaults, aliases, Literal / Enum values,
  nested models and `model_config`; not methods or validators.
- SANDLOOM-C012 is restated: refused are a DTO outside the closed set of wire
  shapes or one a copy cannot carry (at `@contract`), another module's or a
  function-local DTO (at registration), a missing copy (`sandloom check`) and a
  stale or hand-edited copy (`sandloom test`). `sandloom add contract` scaffolds
  the DTO in the module's `schemas.py`.
- Contract DTO dumps on the wire use each field's alias (`by_alias=True`), so
  an aliased DTO round-trips.
- `sandloom.shared.schemas` is removed (no shims): `UserContact` moved to
  `sandloom_identity.schemas.contact` (callers: `sandloom.shared.contracts.identity_dto`),
  `MemberState` to `sandloom_tenancy.schemas.membership` (callers:
  `sandloom.shared.contracts.tenancy_dto`), the member-event ordering rule to
  `sandloom.shared.membership` and `UserContext` to `sandloom.shared.subject`.

### Breaking — module ecosystem distributions (2026-10-28)

- Eight distributions became four. `sandloom` is the framework: the kernel,
  `sandloom.sdk`, `sandloom.shared` (framework DTOs, guards, authz), the CLI
  and the composition root `sandloom.main`. `sandloom-identity`,
  `sandloom-tenancy` and `sandloom-billing` are ecosystem module packages.
  `sandloom-framework`, `sandloom-shared`, `sandloom-platform`,
  `sandloom-infra-redis` and `sandloom-infra-celery` are removed (no shims):
  depend on `sandloom[redis,celery]` or `sandloom[standard]` instead.
- Extras of `sandloom`: `redis`, `celery`, `standard` (Redis + Celery + the
  three modules, the former platform), `fast`, `check`, `testing` (pytest,
  pytest-asyncio, pytest-xdist for the test kit) and `sentry` (imported only
  when `SENTRY_DSN` is set). Third-party dependencies are ranges
  (`>=tested,<next breaking release`); exact versions live only in `uv.lock`.
  `requests` and `python-multipart` are dropped; `itsdangerous` and
  `email-validator` moved to the module packages that use them.
- The bundled modules moved to top-level import packages: `sandloom.identity`
  is `sandloom_identity` (source `src/sandloom_identity/`), likewise
  `sandloom_tenancy` and `sandloom_billing`.
- Modules register in the `sandloom.modules` entry-point group (formerly
  `sandloom.plugins`), e.g. `identity = "sandloom_identity"`. The entry-point
  name is the module name (tables `identity_*`, migration chain
  `alembic_version_identity`, channels and contracts `identity.*`); any other
  module's name is the last segment of its import path. `SANDLOOM_MODULES`,
  `MODULE_REQUIRED` and deploy profiles accept either the name or the import
  path. `MODULE_LOAD_ENTRYPOINTS=true` loads every installed module package.
- `sandloom.main:app` composes every installed `sandloom.modules` entry point
  when `SANDLOOM_MODULES` is unset; `DEFAULT_MODULES` is removed and the kernel
  names no module. `MODULE_FS_SCAN` is removed; setting it to true fails
  startup.
- A requested module name with two providers (two installed packages, or an
  installed package and an app-local module) fails startup with
  SANDLOOM-B020, naming both.
- `sandloom.shared` is unchanged and ships whole inside the `sandloom`
  distribution: the hand-written contract DTOs (`schemas/`), the generated
  stubs and event schemas of the standard modules (`contracts/`, `events/`),
  `authz/` and `guards/`. Every process installs `sandloom`, so every caller
  imports the DTOs (SANDLOOM-C012). An app's `<app>.shared` and
  `CONTRACT_DTO_PACKAGES` are unaffected.
- `sandloom new <app> [--with identity,tenancy,billing]`: the app depends on
  `sandloom[redis,celery]>=0.7,<0.8` plus `sandloom-<module>>=0.7,<0.8` per
  module; `--framework-source <path>` adds editable sources for exactly those
  distributions.
- `sandloom check`: an app module importing an installed module package, in
  any spelling, is SANDLOOM-C001. The framework tree's manifest uses
  top-level module packages (`modules_path: src`, `modules_package: ""`), the
  layout of a third-party module repository.
- `tools/packaging/check_package_distributions.py` (CI: `packages.yml`) builds
  the four wheels, checks import layering across distributions, installs
  `sandloom` alone to run every CLI subcommand, and composes the modules from
  `sandloom[standard]`. The default Docker image tag is `sandloom:local`.
- Module distributions version independently, starting at 0.7.0, and depend
  on `sandloom>=0.7,<0.8`. Release tags: `sandloom-vX.Y.Z` and
  `sandloom-<module>-vX.Y.Z`.

### Breaking — Sandloom rename

- The framework is now **Sandloom**. Python imports use `sandloom`, the CLI is
  `sandloom`, and distributions use the `sandloom-*` prefix (including
  `sandloom-framework` and `sandloom-platform`). Replace the former `aja` names
  in applications and reinstall their environment from the updated dependencies.
- Environment variables, diagnostic codes, metrics, RPC headers, Redis keys,
  PostgreSQL tenant settings and internal endpoints use the new Sandloom prefix.
  The rename includes RPC wire tags and cryptographic domain labels;
  rebuild all services together and recreate development databases/caches. Do not
  mix builds from before and after the rename. No compatibility aliases ship.
- The deployment model, module boundaries, transaction ownership, tenancy and
  public API behavior are unchanged.
- Documentation uses **Zensical** with `zensical.toml`, native search and native
  `llms.txt` / Markdown exports. Build or preview with `tools/docs/docs_site.py`.
  CI builds a documentation artifact; deployment is a separate operator action.
- The owner console uses the Sandloom mark, Manrope / IBM Plex Mono typography
  and a sand, forest and clay palette in both light and dark themes.


### Added — Public API 1.0, hand-off H0 (ADR-0010)

- `sandloom.sdk`: the public namespace skeleton (spec §2.2). Every existing name
  of the capability table is re-exported from its kernel home; the names new
  in 1.0 are typed stubs frozen to the §2.3 signatures that raise
  `NotImplementedError` naming their hand-off. Layers `_decl` (L1) and
  `_prim` (L2) with import-linter contracts (`sdk-kernel-surface`,
  `kernel-never-imports-sdk`, `sdk-decl-l1`, `sdk-layers`). The `sandloom.sdk`
  modules are public alongside today's (`architecture_rules.yml`,
  `public_api_baseline.json`).
- Lazy settings: importing the framework, `sandloom.sdk` or a bundled module reads
  no environment and builds no `Settings`; entry points force them
  (`load_settings()`, `enforce_configuration()`). `SANDLOOM_JSONSCHEMA_BACKEND` is
  now the ops field `Settings.jsonschema_backend` (read at schema compile).
  `tools/checks/import_audit.py` and `test_sdk_import_is_side_effect_free`.
- `sandloom.core.loader.manifest.AppManifest` (spec §5.7): the loader records one
  `ModuleManifest` per loaded module (`ModuleLoadSummary.manifests`);
  `create_app` publishes `app.state.app_manifest`.
- Error catalogue: every code of spec Appendix A, reserved with
  `ErrorCode.planned` naming the hand-off that implements its check
  (`sandloom explain` says so).
- `tools/packaging/public_api_migration.py`: the Appendix C scanner (no unmapped
  name), run by the architecture suite.

### Added — sagas (ADR-0008, phase 0 + phase 1)

- `sandloom.core.sagas`: a small orchestrator over the existing effect
  primitives. Definitions in `sandloom.core.descriptors` (re-exported by
  `module_api`): `Saga[InputT]`, `SagaContext[InputT]`, `step`,
  `local_step`, `StepKind`; `core.register_saga(DEF)` (adds the called
  contracts to the module's consumes; checked against the providers'
  describe documents at startup); `start_saga` / `saga_status` /
  `SagaHandle` / `SagaInputConflict` / `operation_key` in `sandloom.core.di`.
- Core migration `0010_saga_state`: `saga_instances` + `saga_steps` (tenant
  RLS with system access under `tenant_rls`). `sandloom-migrate extract-module`
  copies a module's instances.
- One advance consumer per saga module (`<module>:sagas@advance`), a
  lease-guarded timer sweep per database (`sandloom.core.beat_lease.FencedLease`,
  extracted from the beat lease), the closed outcome table
  (`sandloom.core.sagas.outcomes`), resolve-before-compensate, parking (metric +
  `core.saga.parked` audit row). Ops settings: `SAGA_SWEEP_INTERVAL_SECONDS`,
  `SAGA_SWEEP_BATCH`, `SAGA_COMPENSATION_DEADLINE_SECONDS`,
  `SAGA_RETRY_BASE_SECONDS`, `SAGA_RETRY_MAX_SECONDS`, `SAGA_RETENTION_DAYS`.
- Guarantee window / accepted risk `saga_horizon_beyond_command_dedupe`.
- `sandloom sagas list|show|retry|park|resolve`, an `sandloom doctor` `sagas` section,
  `/diagnostics/core` lists the definitions, metrics `sandloom_saga_*` and the
  `SandloomSagaParked` alert.
- `saga_harness` pytest fixture (`sandloom.core.testing.sagas`) and
  `sandloom-scaffold saga <module> <name>`.
- `examples/academy`: the worked course-enrollment saga with a
  split-conformance case. `benchmarks/ladder/saga_rung.py`.
- `sandloom.core.descriptors` is a package now (`descriptors/__init__.py` +
  `descriptors/sagas.py`); its public names are unchanged.

### Breaking (kernel internals only) — kernel layers and import contracts (ADR-0007)

- The kernel is layered and acyclic, checked by import-linter
  (`.importlinter`, `lint-imports`, pinned in the dev extras; run by
  `tests/architecture/test_kernel_import_contracts.py` and pre-commit).
  The documented public API (`sandloom.core.di`, `facade`, `module_api`,
  `descriptors`, `orm`, `projections`, `testing`, `contract_testing`,
  `sandloom.shared.*`) is unchanged; `public_api_baseline.json` and the contract
  snapshots are unchanged.
- Internal modules moved WITHOUT re-exports at the old paths (code importing
  kernel internals must follow): `sandloom.core.infra.drivers.*` /
  `infra.bootstrap` → `sandloom.core.drivers.*` / `drivers.bootstrap`;
  `eventing.consumers` / `eventing.runtime` → `consumers.callbacks` /
  `consumers.runtime`; `eventing.versioning` → `unit_of_work.versioning`;
  `eventing.transport` removed (`PoisonEventError` etc. in
  `eventing.delivery`); `migrations.migrations_cli` / `migrations.extract`
  → `cli.migrate` / `cli.extract` (`sandloom-migrate` entry point updated);
  `migrations.rls` → `sql_alchemy.rls`; `sandloom.core.database` removed (`Base`
  via `sandloom.core.orm`); `sql_alchemy.testing` → `testing.database`;
  `http.client_ip` / `http.rate_limit` → `ingress.*`;
  `loader.service_registry` → `module_api._service_registry`.
- `unit_of_work`, `idempotency`, `facade`, `sql_alchemy.planner_adapter`
  and `sql_alchemy.outbox_store` are packages split by responsibility; their
  package modules no longer re-export submodule names. Patch a kernel global
  in the module that defines it.
- Removed aliases: `idempotency._ArmedKey`, `ingress.rate_limit._client_ip`,
  `migrations.migrations.ensure_outbox_table`, `infra.config.CAPABILITIES`,
  `consumers.callbacks.ALLOW_VOLATILE_CONSUMERS_ENV`.
- The non-production default-registry fallback is gone (`sandloom.core.infra.defaults`
  removed): `di.cache()` / `di.notifier()` and every capability accessor with
  no bound registry raise in every environment, with a hint (bind one via
  `create_app()`, `sandloom.core.composition.load_composition_core()` or the
  `sandloom.core.testing` harness). `.importlinter` has no `ignore_imports`; the
  kernel has no import cycle.
- Logger names follow the new module paths for modules that log under
  `__name__` (`sandloom.core.drivers.redis_cache`,
  `sandloom.core.drivers.sqlalchemy_database`, `sandloom.core.consumers.runtime`).

### Breaking — every compatibility path removed (no deprecation period)

During this internal development milestone, old behaviour was removed instead
of kept behind modes,
aliases or warnings. Replacements: `docs/guides/upgrading-0.8.md`, section
"Removed without a deprecation period (0.8)".

- The accepted-risk boolean aliases listed in the ADR-0006 entry below
  (`BILLING_ALLOW_FAKE_PSP_IN_PROD`, `NOTIFIER_ALLOW_LOG_IN_PROD`,
  `STORAGE_ALLOW_LOCAL_IN_PROD`, `SANDLOOM_ALLOW_VOLATILE_CONSUMERS`,
  `SANDLOOM_ALLOW_UNVERSIONED_DDL_REPAIR`, `PASSWORD_HASH_ALLOW_WEAK`,
  `JWT_ALLOW_SHARED_SECRET_SPLIT`) are removed settings, refused unless set
  to their inert value: `SANDLOOM_ACCEPTED_RISKS` is the only way to accept a
  production risk. The *migration* tier is gone (tiers are semantic + ops);
  semantic 16, ratchet ceiling 16.
- Internal RPC has one authentication, the ADR-0004 pair MAC (+ the
  caller's Ed25519 signature on commands, `RPC_ALLOWED_CALLS`):
  `RPC_AUTH_MODE` and `RPC_RESPONSE_BINDING` are removed settings (inert
  values `service_mac` / `strict`). Every `SERVICE_BINDINGS` entry pins
  `"service_id"`; a process with bindings must hold `RPC_DH_PRIVATE_KEY`;
  responses are always keyed (an unkeyed error answer is `503
  RemoteServiceUnavailable` with the provider's code). `INTERNAL_API_TOKEN`
  and `INTERNAL_ENDPOINTS_OPEN_IN_DEV` never open `/_sandloom/rpc`.
- Contracts: undecorated session-taking providers and session arguments
  are refused (`@contract_method` + `contract_session()` only);
  `rpc_idempotency_key` is removed from `sandloom.core.di`.
- `AccessFact` `claim_interpret` / `ClaimInterpreter` removed — use
  `claim_rule=ClaimRule...`.
- An access token without `iat_us` is revoked by any revocation mark of its
  subject (no whole-second comparison).
- Event consumers no longer adopt pre-namespacing group names (groups are
  `<module>:<name>` or an explicit `group=`).
- RLS: `upgrade_tenant_rls` and the legacy bypass-policy detection removed.
- `ensure_outbox_table` alias removed (`ensure_core_infra_tables`).
- Identity: no legacy SHA-256 Fernet key fallback for TOTP secrets, no 8-hex
  backup codes. Tenancy list endpoints: the `after` query parameter is
  removed (`cursor` + `X-Next-Cursor`).
- The `sandloom.core` package re-exports (`from sandloom.core import settings`, ...)
  are removed.

### Changed — kernel package splits (no behaviour change)

- `sandloom.core.security`, `sandloom.core.auth_freshness`, `sandloom.core.security_recovery`
  → package `sandloom.core.auth` (`hashing`, `tokens`, `bearer`, `marks`,
  `revocation`, `local_marks`, `verification`, `freshness`, `blocks`,
  `recovery`).
- `sandloom.core.settings` → package `sandloom.core.config` (`config.settings` with
  per-domain sections, `config.tiers` (was `config_tiers`),
  `config.accepted_risks`). The config layer imports nothing above it; the
  checks that need kernel code (asymmetric JWT key material, internal-RPC
  keys / bindings / allowlist, `multi_tenant_strict` refusals) run at boot in
  `sandloom.core.app_factory.enforce_configuration`, called first by
  `create_app` and reported by `sandloom doctor` as `config/boot`.

### Breaking — accepted risks replace prod opt-outs; single-valued flags removed (ADR-0006)

- New `SANDLOOM_ACCEPTED_RISKS` (JSON or comma list of stable risk ids,
  `sandloom.core.accepted_risks`): the one place a deployment accepts a weaker
  guarantee. Ids: `fake_psp_in_prod`, `log_notifier_in_prod`,
  `local_storage_in_prod`, `volatile_event_bus`, `unversioned_ddl_repair`,
  `weak_password_hash`, `shared_hs_secret_split`, `relay_disabled`. An
  unknown id fails startup; every accepted risk in effect is logged at every
  start, exported as `sandloom_accepted_risk_active{risk}` (and
  `sandloom_config_override_active{kind="accepted_risk"}`), listed by
  `/diagnostics/core` (`configuration.accepted_risks`) and `sandloom doctor`.
- Deprecated (removed in 0.9), still honoured as aliases of their risk id:
  `BILLING_ALLOW_FAKE_PSP_IN_PROD`, `NOTIFIER_ALLOW_LOG_IN_PROD`,
  `STORAGE_ALLOW_LOCAL_IN_PROD`, `INFRA.eventbus.<name>.allow_volatile`,
  `SANDLOOM_ALLOW_VOLATILE_CONSUMERS` (outside prod), `SANDLOOM_ALLOW_UNVERSIONED_DDL_REPAIR`,
  `PASSWORD_HASH_ALLOW_WEAK`, `JWT_ALLOW_SHARED_SECRET_SPLIT`.
- `OUTBOX_RELAY_ENABLED` is semantic: `off` in a prod app process is refused
  at startup unless `relay_disabled` is accepted. Gunicorn non-leader
  workers now run with the new value `delegated` (was `off`).
- Removed, with their code paths: `LEGACY_UNSCOPED_EFFECTS`, `DB_LAZY_BEGIN`
  (`sandloom.core.sql_alchemy.lazy_begin` is now `read_only_policy`), the
  `INFRA.database.<name>.verify_roles` option, `SCHEMA_VALIDATION_SOFT`
  (off-schema events are refused in every environment), `MODULE_REQUIRE_LISTED`,
  `BEAT_LEASE_ENABLED`, `CONTRACT_READ_SCOPE_MEMO`,
  `BILLING_FAKE_ALLOW_UNSIGNED_WEBHOOKS` (and `FakeStripeClient`'s
  `allow_unsigned_webhooks`). A removed setting still set to its inert value
  logs a warning; any other value fails startup.
- `BILLING_DENY_ON_PAST_DUE` moved to the ops tier (product policy).
- Tiers: semantic 30 → 18 (ratchet ceiling 18), migration 3 → 8 (the
  aliases), ops 179 → 179. Upgrade steps: `docs/guides/upgrading-0.8.md`.

### Added — durable HTTP idempotency and guarantee windows (ADR-0005 amendment)

- `idempotency_guard(..., durable=True)`: the record is claimed in the
  request's own `DbSession` Unit of Work (new core table
  `http_idempotency_log`, migration `0009_http_idempotency_log`, additive)
  and completed with the response right before `COMMIT`, so it commits iff
  the endpoint's effect commits: replay of the stored response, `422` on a
  reused key, `409` at once while in flight, no record after a rollback, a
  returned `5xx` never replayed, an ambiguous COMMIT never double-applies.
  Third adapter of the shared dedupe log; expired records are purged by the
  relay housekeeping / `sandloom outbox purge` and copied by `extract-module`.
- **Breaking (startup check)**: `create_app` refuses an
  `operation_class("F")` route whose idempotency guard is the
  response-storing cache form or fail-open (`FinancialGuardError`). Use
  `durable=True`, or `store_response=False` + `fail_closed=True` when the
  endpoint owns its durable dedupe record. The bundled F routes already
  comply (no change).
- `sandloom.core.guarantee_windows`: production refuses (other environments
  warn) `CONTRACT_COMMAND_DEDUPE_TTL_SECONDS` below the relay's redelivery
  horizon; `sandloom outbox purge --inbox-days` refuses a cutoff inside
  `EVENT_STREAM_RETENTION_SECONDS` + 1 day unless `--force`. Each problem has
  a stable risk id (`command_dedupe_below_retry_horizon`,
  `inbox_purge_below_redelivery`).
- ADR-0005 wording: at-most-once (was best-effort) for `on_commit` /
  unscoped publish / `required=False` audit; exactly-once-effect scoped to the
  recording database; replay-only = response dedupe; ordering, the
  ambiguous-COMMIT table and the stage-3 hand-off documented.
  `effects.Guarantee.AT_MOST_ONCE` (`BEST_EFFORT` is now its alias).

### Changed — one effect model (ADR-0005)

- `docs/adr/0005-effect-model.md` defines effects, boundaries, guarantee
  levels, the dedupe record and the commit pipeline, and maps every
  mechanism (outbox + relay, durable / cache consumer inbox, command dedupe,
  `idempotency_guard`, enqueue dedupe, `on_commit`, `before_commit`,
  `revocation_at_commit`, `record_audit`) to boundary x guarantee.
- New `sandloom.core.effects` (guarantee levels, record statuses, bounds, key /
  args digests, replay encoding) and `sandloom.core.sql_alchemy.dedupe_log`: the
  one relational claim / complete / replay / purge implementation.
  `durable_inbox` (`consumer_inbox`) and the contract command log
  (`contract_command_log`) are now adapters over it — same tables, same SQL,
  same public surface. The cache dedupe forms take their bounds, tags and
  digests from `sandloom.core.effects`.
- `unit_of_work.COMMIT_PIPELINE` documents the stages every UoW ends through
  (before_commit -> COMMIT -> outbox dispatch -> on_commit); the test seams
  (`get_db` override, `sandloom.core.testing.run_on_commit`) now run the same
  stage function instead of re-assembling it.
- The ADR-0005 rule for new effect mechanisms is enforced in review; a
  heuristic `sandloom check` rule (`effect-primitives`) was tried and removed —
  `sandloom check` keeps only deterministic rules.

### Added — configuration tiers and profile-driven semantic settings

- Every setting is classified in `sandloom.core.config_tiers` as **semantic**
  (changes a guarantee: 30, incl. two `INFRA` driver options), **ops**
  (capacity / operations: 179) or **migration** (transitional, with a removal
  version: 3). A new `Settings` field fails `test_config_tiers.py` until it is
  classified; the semantic count is ratcheted (it may only go down, a new one
  needs an `adr=` reference).
- The semantic settings' effective values are defined per profile (`dev`,
  `test`, `prod`, `prod` + `PRODUCTION_PROFILE=multi_tenant_strict`) in one
  table, generated as `docs/reference/configuration-tiers.md`. The table is
  today's behaviour — no default, refusal or runtime decision changes.
- An *override* (a semantic setting moved towards its weaker end, a
  deprecated value, an active migration flag) is now visible: a WARNING at
  every production start (INFO for a deliberate dev opt-in), the gauge
  `sandloom_config_override_active{setting,kind}`, `configuration.overrides` in
  `/diagnostics/core`, and one `config/override:<setting>` check in
  `sandloom doctor` (WARN in prod: exit code 1).
- Migration flags carry `removed_in` and a test fails once the package
  version reaches it: `LEGACY_UNSCOPED_EFFECTS`, `DB_LAZY_BEGIN` and the
  `INFRA.database.<name>.verify_roles` option are due in 0.8.

### Deprecated — RPC auth modes `shared_token` / `dual`, `RPC_RESPONSE_BINDING=permissive`

- Review-map D-14: `RPC_AUTH_MODE=shared_token` and `dual`, and
  `RPC_RESPONSE_BINDING=permissive`, are removed in 0.9 (target:
  `service_mac` + `strict`). A process that calls internal RPC
  (`SERVICE_BINDINGS`) — or, in prod, serves it with `INTERNAL_API_TOKEN` —
  logs `DEPRECATED: … is removed in 0.9` at startup, in every environment
  (previously only `shared_token`, only in prod). It is a logged warning plus
  the gauge above, deliberately NOT a Python `DeprecationWarning`: those are
  errors in the framework and app test suites (`filterwarnings`), so a
  default-config app would fail its tests on an operator decision.
- `sandloom.core.app_factory.warn_shared_token_rpc` is replaced by
  `warn_configuration_overrides` (returns the overrides it logged).

### Changed — `sandloom.core.rpc` is a package (internal, behaviour-neutral)

- The 3,200-line `sandloom/core/rpc.py` is split into `sandloom/core/rpc/`: `proxy`,
  `client`, `outbound` (caller), `server`, `inbound_auth`, `dispatch`
  (provider), `context`, `binding`, `envelope`, `wire`, `errors` (both
  sides) and `readiness`. Nothing changes on the wire; every
  `from sandloom.core.rpc import X` keeps working.
- Tests that monkeypatch an RPC internal patch it where it is looked up
  (`sandloom.core.rpc.proxy._rpc_client`, `sandloom.core.rpc.server._unpack`, …):
  setting such a name on the `sandloom.core.rpc` package itself raises
  `AttributeError` naming the right target, instead of silently patching
  nothing.

### Fixed — read scope recovers from an aborted shared transaction

- A local read contract that swallowed a database error left the request's
  shared read connection (`ContractReadScope`) in an aborted transaction, so
  every later local read contract on that database in the same request
  failed with "current transaction is aborted" (SQLSTATE `25P02`). The scope
  now drops that connection when a call on it hits `25P02` and reruns the
  call in its own Unit of Work (what it would have done without the scope);
  later calls share a fresh connection. Counted as `stats["replaced"]`.

### Changed — `sandloom.core.module_api` is a package

- `module_api.py` is split into internal submodules (`sandloom.core.module_api._*`:
  registration, `define_module`, contract method / runtime / dedupe, read
  scope, schema, provider). The public surface is unchanged —
  `from sandloom.core.module_api import X` works for every previous `X`. Business
  modules must not import the `_` submodules (`architecture_rules.yml`
  `forbidden_patterns`).

### Added — opt-in idempotency cache instance (write-path p99)

- `IDEMPOTENCY_CACHE_INSTANCE` (default empty = unchanged: records stay in
  `SECURITY_CACHE_INSTANCE`) moves idempotency records — `idempotency_guard`
  reservations / replays / releases, task-enqueue dedupe
  (`taskqueue().enqueue(..., idempotency_key=...)`) and the cache fallback of
  contract-command dedupe — to their own named cache instance. Revocation
  marks, emergency blocks and the RPC replay guard stay in the security
  cache. Rationale: on a security Redis with `appendfsync always` the
  idempotency writes' fsyncs queue the hot revocation-mark reads
  (`docs/design/write-login-profile-2026-10-22.md`). Run the instance with
  the security Redis's durability (`appendfsync always`, `noeviction`);
  `fail_closed=True` guards still answer `503` when it is down. New
  accessors `sandloom.core.infra.access.idempotency_cache()` /
  `idempotency_cache_name()`.
- `PRODUCTION_PROFILE=multi_tenant_strict`: a set idempotency instance must
  be declared in `INFRA["cache"]` on a Redis server other than the default
  cache's (`Settings` validator; `default` is refused, sharing the security
  Redis's server warns) and is attested as a separate Redis process at
  startup, like the security cache.
- Both compose profiles carry a commented-out `idempotency-redis` service and
  env block; `deploy/README.md` → "Separate idempotency Redis (opt-in)".
  `sandloom backup plan` labels the idempotency Redis's role.

### Added — operator tooling (review map H-10, C-05, H-22, H-08)

- **Beat singleton lease** (`sandloom.core.beat_lease`): the framework beat
  (`celery -A sandloom.core.worker beat`, and `worker -B`) schedules only while it
  holds a fenced lease `sandloom:beat:lease:<scope>` in the cache (`SET NX` + TTL,
  renewed by compare-and-set on its own token every TTL/3). A second beat on
  the same broker and module set stands by and takes over when the holder
  releases or dies; a holder that lost its token stops at once. New settings
  `BEAT_LEASE_ENABLED` (default `true`), `BEAT_LEASE_TTL_SECONDS` (30),
  `BEAT_LEASE_NAME`, `BEAT_LEASE_CACHE_INSTANCE`. **Behaviour change:** beat
  refuses to start (exit 1) when that cache lacks the `cas` feature; set
  `BEAT_LEASE_ENABLED=false` to opt out.
- `sandloom-migrate upgrade-all|upgrade-core|upgrade-module --lock-timeout SECONDS`
  bounds the wait for a concurrent run's advisory lock (default
  `MIGRATION_LOCK_TIMEOUT_SECONDS`). While waiting the runner logs the holder
  (pid, `application_name`, user, client, query start — `pg_locks` +
  `pg_stat_activity`) every 5 s, and the timeout error names it. Runners now
  connect with `application_name='sandloom-migrate'`. `migration_lock()` takes
  `timeout=`.
- `sandloom config dump [--json] [--only PREFIXES] [--non-default]`: the effective
  settings with the source of each value (env / dotenv / secrets_dir /
  default); credentials redacted by name and type, URL passwords masked,
  recursively inside `INFRA` / `SERVICE_BINDINGS`. `--show-secrets` is
  refused with `ENVIRONMENT=prod`.
- `sandloom doctor [--json] [--skip SECTIONS] [--timeout S] [--lag-warn N]`:
  read-only preflight — config sanity (incl. `multi_tenant_strict`), the
  composition root and consumed-contract bindings, health of every
  configured infra instance, applied vs code migration heads per database
  (`sandloom.core.migrations.migrations.migration_status`, read-only
  connections), Streams consumer groups (pending / lag) and RLS role /
  coverage checks. Exit `0` ok, `1` warnings, `2` failures; never prints a
  secret. Runbook: `docs/operate/operator-reference.md` → Preflight and effective
  configuration.

### Added — supply-chain gates (review map A-30)

- CI job `supply-chain` (`tools/checks/supply_chain.sh`, also runnable via
  `tools/ci/ci_local.sh --jobs supply-chain`): CycloneDX SBOM from `uv.lock` as
  the `backend-sbom` artifact, plus a PR dependency-review workflow. SAST is
  covered by ruff `S`. See `docs/contributing/supply-chain.md`.
- Redis script SHA-1 marked `usedforsecurity=False` (bandit B324; no behaviour change).

### Changed — static analysis ratchet (ruff)

- ruff now also enforces `PLC0415`, `BLE`, `S` (bandit), `ASYNC`, `SIM`,
  `PERF`, `C901` (max-complexity 10), `RUF` (incl. RUF100: dead `# noqa`
  fails) and `PGH004` (no blanket `# noqa`). Existing violations are
  baselined as per-line markers; behaviour is unchanged.
- The 395 `# noqa: WPS433` markers (wemake-python-styleguide never ran) are
  now `# noqa: PLC0415`; 167 dead markers of tools that never run (ANN, SLF,
  A, N, D, PT, WPS…) or that suppressed nothing are gone, their reasons kept
  as plain comments. Every `BLE001` and bandit marker carries a one-line
  reason.
- New architecture test `tests/architecture/test_lint_suppression_ratchet.py`:
  the number of markers per ratcheted code may only go down, and the
  config-level ignores of those rules are pinned.
- The kernel package `sandloom/core/migrations` (migration runner, `sandloom-migrate`,
  `sandloom backup`, `extract-module`) is linted and formatted for the first time —
  the `src/sandloom/*/migrations` exclude meant for generated revisions also
  matched it; only `*/migrations/versions` is excluded now.
- Safe simplifications applied (collapsed ifs, a ternary, explicit and/or
  parentheses, literal unpacking, `_`-prefixed unused unpacked names).
- Policy and how to pay suppressions down: `docs/contributing/lint-policy.md`.

### Changed — pool checkout fairness (Oracle 2026-10-23 read tail)

- `LingeringQueuePool` fair checkout now uses **bounded barging**
  (`DB_POOL_FAIR_BARGE_MS`, default 25): while the oldest waiting checkout
  has waited less than the bound, a returned connection goes back to the
  idle queue and wakes that waiter, and a caller already running may take it
  first. Past the bound the connection is handed straight to the waiter and
  newcomers queue, so starvation stays bounded. `0` restores the strict FIFO
  handoff of 2026-10-22, whose reserved connections idled until their
  waiter's task resumed (mean 6.7 ms on Oracle). Timeout, cancellation,
  room-wake-up and `sandloom_db_pool_checkout_waiters` semantics are unchanged.
  `tools/checks/bench_pool_checkout.py --e2e` adds an end-to-end stand (real CPU,
  `--cpu-clock`, `--stall-ms`). Re-measure on Oracle before relying on it:
  `docs/design/pool-checkout-fairness-2026-10-22.md`.

### Garbage collector tuning for server processes

- **Behaviour change (default on):** gunicorn workers (`sandloom.core.cli.gunicorn_conf`)
  and the Celery worker (`sandloom.core.worker`) now configure CPython's cyclic GC
  once per process (new module `sandloom.core.gc_tuning`):
  - gunicorn workers: when the app reports `lifespan.startup.complete`, before
    the worker accepts traffic.
  - Celery: in the parent before the pool forks.
  - The configuration: `gc.collect(); gc.freeze()` (`GC_FREEZE_AFTER_STARTUP`,
    default `true`), then `gc.set_threshold(2000, 10, 10)` (`GC_THRESHOLDS`,
    default `2000,10,10`, CPython 3.13+'s own default; empty = interpreter
    default; skipped on CPython 3.14.0–3.14.4).
  - Local stand (identity + bench, 2 workers, Python 3.12): a full collection
    drops from ~35 ms to ~2 ms of CPU, GC from 4–6% to ~0.2% of worker CPU,
    and the median calm-host client p99 from 48 ms to 12–14 ms.
  - `create_app` itself never touches the collector.
  - Restore the old behaviour with `GC_FREEZE_AFTER_STARTUP=false GC_THRESHOLDS=`.
  - Details: `docs/design/gc-tuning-2026-10-23.md`, `docs/operate/operator-reference.md`
    → *Garbage collector tuning*.
- **New metrics** (`GC_METRICS_ENABLED`, default `true`, gunicorn workers):
  - `sandloom_gc_pause_seconds{generation}` (histogram)
  - `sandloom_gc_collected_objects_total{generation}`
  - `sandloom_gc_frozen_objects`
  - The `gc.callbacks` hook never calls prometheus_client inside a collection
    (its value lock is not reentrant). It fills a preallocated ring that the
    event loop flushes once per second.
- **New benchmark stand** `benchmarks/ladder/gc_stand.py` (+ `gc_stand_conf.py`,
  `gc_stand_report.py`): the shipped gunicorn config with a per-worker GC pause /
  thread-CPU probe under open-loop load.

### Enforced promises (review map A-03, A-23, I-19)

- **Breaking (startup):** `create_app` refuses (`GuardOrderError`) a route
  whose `idempotency_guard` FastAPI solves before its authenticating
  dependency — the guard would reserve / replay for a caller the route has not
  authenticated. Declare the guard after the auth (an endpoint parameter after
  `Depends(get_current_user_id)`). Authenticating dependencies are
  `sandloom.shared.authz.current_context` (so `get_current_user_id`, `require(...)`,
  `authorize_resource`) and the platform console's operator guard; mark a
  custom one with `@authenticates` (`sandloom.core.di`). Fixed in the `helpdesk`
  example (ticket create) and the benchmark `/dw/7` route.
- **New `sandloom check` rule `tenant-scoped-models`:** an ORM model or Core
  `Table` declaring `tenant_id` must inherit `TenantScoped`, or be listed under
  the new manifest key `tenant_scope_exempt` (`table` + required `reason`;
  stale entries fail). `billing_operation_intents` is exempt (its `tenant_id`
  is the billing subject, C-13 policy). The `projecthub` taskboard projection
  and project snapshot are now `TenantScoped` with RLS (migration
  `0004_taskboard`); under `tenant_rls` an unscoped `rebuild_all` / cold
  `rebuild_entity` sees no rows — rebuild with `--tenant`.
- **New gate:** every bundled module boots alone through `create_app` +
  lifespan (`src/sandloom/core/tests/test_module_boots_alone.py`), refusing only
  with the documented `ContractBindingError`; new test seam
  `sandloom.core.testing.boot_module_alone` / `BootOutcome` / `ModuleBootError`,
  used by each example app.
### Recovery — backups, security-state reconciliation, incident commands

- `sandloom backup plan` lists what to back up per database instance (with the
  chains it hosts) and per Redis endpoint (security cache, event-bus streams,
  task broker), plus object store and secrets, with backup and restore steps.
- `sandloom backup verify <dump>` restores a `pg_dump` into a throw-away database,
  checks every hosted migration chain is at its head, core tables, index /
  constraint validity and foreign keys, reports the newest audit row, drops it.
- `sandloom backup reconcile-security`: after restoring the security Redis from an
  older snapshot, re-derives emergency blocks (newest `auth.user.blocked` /
  `.unblocked` audit row per user, or an off-site `--audit-export` file) and
  revocation marks (`core.auth.tokens_revoked.v1` outbox rows inside the mark
  lifetime). A stale snapshot no longer silently unblocks a user. Exit code is
  the traffic gate of the restore runbook.
- `sandloom security revoke-sessions | force-password-reset (--all | --tenant |
  --user)` and `sandloom security audit-export`: dry-run by default, `--apply`
  needs `--reason`, production also `--confirm-production`; batched, durably
  deduplicated (`--operation-id` resumes), audited per user
  (`actor_type="operator"`).
- identity: new `identity.security.v1` contract (`list_user_ids`,
  `revoke_sessions`, `require_password_reset`); `users.password_reset_required`
  (migration `0008_identity`, additive) — a password sign-in of such a user
  answers `403` with `X-Password-Reset-Required: true` until the reset flow or
  a password change clears it.
- identity: `POST /api/v1/users/{user_id}/reset-2fa` — class `A` operator
  reset of a lost second factor (platform admin, not on oneself,
  `Idempotency-Key` required, audited `identity.twofa.reset`, ends every
  session).
- tenancy: `tenancy.membership.v1.list_member_user_ids` (additive read).
- `OutboxStore.list_channel_since` (non-abstract; SQLAlchemy implements it).
- docs/operate/operator-reference.md: "Backups & restore" rewritten with the restore order and
  traffic gate; new "Security incident runbook" (database leak, credential
  leak, key compromise).

### Added — operational metrics (review map B-07, H-09, C-07, H-14)

- Delivery lag: `sandloom_outbox_oldest_pending_age_seconds{database}` (relay, one
  indexed `min(emitted_at)` every 10 s, also while the broker circuit is
  open), `sandloom_streams_group_oldest_unacked_age_seconds{stream,group}` (group
  heartbeat), `sandloom_event_end_to_end_latency_seconds{consumer}` (`emitted_at` →
  handler success) and `sandloom_event_consumer_handler_duration_seconds{consumer}`.
- Database pools: `sandloom_db_pool_connections{database,pool,state}`,
  `sandloom_db_pool_max_connections`, `sandloom_db_pool_overflow` and
  `sandloom_db_pool_checkout_waiters` (the fair-gate queue), sampled every 5 s off
  the request path; `DatabaseProvider.pool_stats()` on the SQLAlchemy driver.
- `sandloom_cache_operation_errors_total{instance,operation}` (Redis cache driver),
  `sandloom_auth_revocation_check_duration_seconds{mode}`,
  `sandloom_rate_limit_rejected_total{route}` /
  `sandloom_rate_limit_unavailable_total{outcome}`,
  `sandloom_rpc_client_request_duration_seconds{peer,outcome}` and
  `sandloom_http_untrusted_forwarded_headers_total` (`X-Forwarded-For` while
  `TRUST_PROXY_HEADERS` is off).
- New optional store / transport hooks with `None` defaults:
  `OutboxStore.oldest_pending_age_seconds()` and
  `MessageTransport.oldest_unacked_age_seconds()`.
- `docs/operate/operator-reference.md`: metric reference and a suggested alert table. All new
  gauges are Gunicorn-multiprocess safe (`livesum` / `livemostrecent`); a test
  now requires a `live*` mode on every registered gauge.

### Security and correctness — 22 October review remediation

- Harden tenant ORM/Core boundaries, SSO step-up and concurrent unlink/reset,
  revocation-aware idempotency replay, strict RPC response binding, transport
  limits/deadlines and HTTP authority isolation. Preserve DB-atomic financial
  dedupe and live fail-closed revocation checks.
- Isolate malformed Streams entries, targeted replay and pending ownership;
  renew handler leases, bound reconnect/drain behavior and preserve outbox
  provenance. Add versioned projection tombstones and repair task shutdown.
- Aggregate Gunicorn metrics correctly; align shutdown grace, independent
  health probes, broker/relay readiness, persistent deployment storage and
  safe operational logs. Retire unsafe prototype lazy autocommit reads.
- Repair package sources, generated typing/Compose, key generation, test
  resource admission, secret detection and API-baseline coverage.
- Licensing: no open-source license is granted. The MIT statement in
  `backend/README.md` was removed; the distributions carry no `LICENSE` file
  or `license` metadata (all rights reserved).
- Apply additive core migration `0008` before deployment. Review
  the archived hardening upgrade notes for
  intentional security compatibility changes; current requirements are in the
  [security model](https://sandloom.dev/docs/advanced/security-model/). Historical benchmarks do not
  qualify this new artifact; external credential rotation remains separate.
- Outbox relay: a failed / broker-parked row holds the rows behind it on its
  channel (no attempt counted) so a later event never overtakes an earlier one
  parked in backoff.
- Task enqueue: a send that provably never reached the broker (payload not
  serializable, unknown task) releases the idempotency reservation instead of
  leaving it pending forever.
- Redis cache: tests pin that non-idempotent commands (INCR, Lua scripts,
  `SET NX`) are sent once on a lost reply (the stock redis-py client); they
  fail if an upgrade starts re-sending commands.

### Changed — billing reads never write (behaviour change)

- `GET /api/v1/billing/subscription` and `GET /api/v1/billing/credits` are
  pure declared reads (execution planner, a `READ ONLY` transaction). They no
  longer create the tenant's billing customer (and its zero balance row) on
  first use: a tenant without a customer answers exactly what a freshly
  created one did — `{"status": "none", "current_period_end": null,
  "trial_end": null, "cancel_at_period_end": false, "plan": null}` /
  `{"balance": 0, "debt": 0, "in_debt": false}` — and nothing is written.
  The customer is created by `POST /checkout-session` / `POST
  /customer-portal` (the operation intent), which every purchase, grant and
  webhook goes through. Observable elsewhere: a tenant that never started a
  checkout has no row in `/api/v1/platform/billing/customers` (nothing to
  adjust), and a token minted for a user without a customer carries no
  `subscription_status` claim (it carried `"none"` once a `GET` had run);
  every claim rule (`Subscribed`, `subscription.active`) denies both alike.
  The `billing.entitlements.v1` / `billing.credits.v1` contracts already
  answered "no customer" as false / 0 / `{}` / 402 and are unchanged.

### Added — execution planner

- `JoinRead` may be keyed on the joined row only (`by=()`) when `join_by` /
  `join_where` pin it to one row (a unique key of `join`) and `via` is unique
  on the entity; anything that could return several rows is refused.
- `ListOperation(optional={arg: column}, prefix={arg: column},
  prefix_ignore_case=...)`: equality / literal-prefix (`LIKE` / `ILIKE`)
  filters applied only when the argument is not `None`, on both executors;
  one statement per combination of present filters (at most four filters),
  residual to the covering-index rule. The cursor is bound to every argument.
- projecthub's `GET /api/v1/taskboard/tasks` runs on the planner
  (`taskboard.rows.recent`, migration `0003_taskboard` adds
  `ix_taskboard_ptqi_tenant_updated`); a prefix's `%` / `_` are now matched
  literally, and equal `updated_at` values are ordered by `task_id` DESC.

### Added — test API

- `sandloom.core.testing` seams for module tests that previously reached kernel
  internals: `use_security_cache`, `revocation_mark_key`, `block_mark_key`,
  `record_revocation_checks`, `stop_revocation_listener`, `set_environment`,
  `operation_classes` / `route_policy` (`RoutePolicy`), and migration-test
  helpers `temporary_database` (fixture `scratch_database`),
  `upgrade_core_chain`, `migrate_module`, `run_sql`. `revoked_tokens.available
  = False` simulates an unreachable revocation store.

### Changed — tests

- The bundled identity / tenancy / billing tests (and the helpdesk example)
  pass the `test-imports` whitelist with no allowlist entries: billing seeds
  organizations through tenancy's HTTP API, conformance tests take the
  `sandloom_core` / `sandloom_app` fixtures, and the error-handler / rate-limit unit
  tests moved to the kernel suite. The `sandloom check` help lists every rule.

### Added — pair-MAC internal RPC authentication (ADR-0004)

- `RPC_AUTH_MODE=service_mac` (target for split deployments) and
  `service_mac_dual` (migration from `service_identity`): every RPC request
  carries `X-SANDLOOM-RPC-Auth`, an HMAC-SHA256 under a per-pair, directional key
  HKDF-derived from the two services' X25519 keys (`sandloom.core.rpc_pair_mac`).
  Audience-bound (a captured request cannot be replayed to another service),
  per-attempt nonce with a replay guard (per process, plus a `SET NX` in the
  security cache for commands: `RPC_REPLAY_GUARD`), freshness window
  `RPC_AUTH_MAX_SKEW_SECONDS` (default 60 s). Per read call ≈ 31 µs → 3 µs on the
  caller and ≈ 95 µs → 8 µs on the provider (measurements in the ADR).
  Rotation via `RPC_DH_EXTRA_PRIVATE_KEYS`; `sandloom keys generate --purpose
  rpc-dh`. The microservices profile and the split conformance matrix run
  `service_mac`. Metric `sandloom_rpc_auth_rejected_total{reason}`.
- Key-compromise impersonation mitigation: in `service_mac` COMMAND calls
  also carry the caller's Ed25519 signature
  (`RPC_COMMANDS_REQUIRE_SIGNATURE`: `auto` = on in prod, `on`, `all`,
  `off` — refused under `multi_tenant_strict`), so a leaked provider X25519
  key can forge reads at most, never effects. Stale
  `RPC_DH_EXTRA_PRIVATE_KEYS` are warned about (refused under the strict
  profile); the signed context carries the attempt's nonce; per-caller
  replay quota (`RPC_REPLAY_CACHE_PER_CALLER_MAX_ENTRIES`, default half the
  table); metric `sandloom_rpc_auth_clock_skew_total{caller}`; `RPC_REPLAY_GUARD=local` is
  refused in prod; `HEAD` on the RPC status route is `405`.
- Ed25519 identity contexts carry `aud` when the binding pins its provider;
  a provider refuses a context addressed to another service.

### Changed — internal RPC error mapping

- A provider's identity / authorization rejection (`rpc_identity_*`,
  `rpc_caller_forbidden`, `rpc_auth_*`, `rpc_replay_unavailable`) now reaches
  the caller as `503 RemoteServiceUnavailable` with that code, never as the
  provider's 401 / 403 (a deployment problem is not the end user's).

### Changed — dependencies

- pydantic 2.14.1 / pydantic-core 2.50.1, pydantic-settings 2.16.1,
  SQLAlchemy 2.1.5, authlib 1.9.1 / joserfc 1.7.7, hiredis 3.5.0, httptools
  0.9.0, websockets 17.3, sentry-sdk 2.72.0, jsonschema-rs 0.59.0 (`fast`
  extra); dev tools ruff 0.17.1, pytest-mock 3.17.0, pre-commit 4.7.0 (also
  the `sandloom new` dev pins); docs mkdocstrings 1.0.8 / mkdocstrings-python
  2.0.10, pymdown-extensions 12.3. SQLAlchemy 2.1.5's stock async queue now
  takes an idle connection without `wait_for` too; the linger-pool tests
  accept both behaviours.

- Preserve Boolean parameter coercion, deferred raiseload and root discriminator
  handling through conservative planner fallback to the ORM.

### Changed — production execution planner

- Eligible declared reads use the optimized PostgreSQL/asyncpg executor by
  default. `PLANNER_OPTIMIZED_EXECUTOR=false` restores the general executor.
- Automatic ORM fallback preserves custom column processors, application
  listeners, eager loading and nonunique single-row cardinality checks. Cached
  plans also respect policies installed after preparation.
- All optimized reads use READ ONLY transactions, including databases without
  tenant RLS. Nullable keyset ordering is refused and partial indexes no longer
  prove unconditional uniqueness or covering order.

### Fixed — release qualification

- PostgreSQL connection establishment uses a finite timeout and capped
  exponential backoff with equal jitter after transport failures. One recovery
  probe per process/pool prevents queued requests from reconnecting together;
  connection failure returns 503 and never replays SQL or a transaction.
- FIFO admission for contended database checkouts prevents new arrivals from
  starving existing waiters; one timeout covers admission and queue waiting.
- Identity propagates infrastructure outages instead of reporting bad tokens
  or silently treating authenticated callers as anonymous.
- Planner cleanup invalidates cancelled connection returns and releases a lease
  when read-unit setup fails.

### Fixed — framework review hardening

- Self-contained source distributions for all eight packages, with source-to-wheel
  roundtrip validation and clean-environment installs.
- Atomic enqueue deduplication using the security cache: replay successful task
  IDs, reject conflicting parameters, and preserve ambiguous reservations for
  reconciliation. Task effects still require DB-atomic idempotency.
- Matching local/RPC read memo policy, isolated mutable results, and invalidation
  that cannot be undone by an in-flight read.
- Fail closed on missing architecture module directories; export the documented
  `db_uow` fixture; reject keyword/invalid scaffold names; generate RLS policies
  only when the target database enables the matching runtime hook.
- Release publishing waits for complete CI and package checks, verifies tag
  versions, and blocks on dependency audit failures. Coverage includes the kernel.


## [0.7.0] — 2026-10-13

Security, billing-correctness and split-deployment release with **breaking
changes** (pre-1.0: a minor may break; `docs/contributing/versioning.md`). It
contains everything merged after 0.6.0 (internal change #39 and internal change #41–internal change #87; #80 is an open issue, #82 is this release). Every
distribution (`sandloom-framework`, `sandloom-shared`, `sandloom-identity`, `sandloom-tenancy`,
`sandloom-billing`, `sandloom-infra-redis`, `sandloom-infra-celery`, `sandloom-platform`) is
versioned at 0.7.0 as an internal baseline (not published to PyPI), and `sandloom new` now pins
`>=0.7.0`.

### Upgrade notes (0.6.0 → 0.7.0)

The historical 0.7 step-by-step guide is archived.
For the current source API, use [Upgrading to Public API 1.0](https://sandloom.dev/docs/operate/upgrade-1.0/).
In short:

1. Run `sandloom-migrate upgrade-all --apply` — new core-chain revision
   `0006_contract_command_log` (every hosting database), tenancy `0004`–`0005`,
   billing `0004`–`0009`. Billing `0005` changes who is entitled (see
   "Billing"): list legacy subscriptions with no catalog price BEFORE
   deploying.
2. Fix every `publish_event` / `record_audit` call that ran outside a Unit of
   Work (they now raise), or mark the deliberate best-effort ones;
   `LEGACY_UNSCOPED_EFFECTS=true` is a 0.7-only escape hatch (removed in 0.8).
3. Split production deployments: asymmetric JWT (`JWT_PRIVATE_KEY` on the
   issuer only, `JWT_PUBLIC_KEYS` everywhere) or the explicit
   `JWT_ALLOW_SHARED_SECRET_SPLIT=true`; plan the move to
   `RPC_AUTH_MODE=service_identity` + X25519 response-binding keys.
4. Move contract DTOs out of module packages (`sandloom.shared.*` or
   `CONTRACT_DTO_PACKAGES`); commit `contracts.snapshot.json` per module.
5. Billing: a Celery worker + exactly one beat must run wherever billing is
   loaded (intent reconciler); the microservices profile now ships
   `billing-worker` / `billing-beat` (internal change #83). Custom PSP adapters implement
   the extended `StripeClientPort`; custom cache drivers backing the security
   cache need `set_max` or `cas` (internal change #85).
6. Apps: add `operation_class(...)` to every route and the
   `assert_operation_classes(app)` test.

### Breaking changes

- **`publish_event` / `record_audit` are guaranteed by default** (internal change #52).
  `publish_event` (and `publish_event_versions`) outside a Unit of Work raises
  `UnitOfWorkRequiredError` (new, `sandloom.core.di`) instead of publishing straight
  to the bus; `record_audit` defaults to `required=True` and raises
  `AuditUnavailableError` outside a UoW, without an audit store or with a
  non-UUID `actor_id`. Best-effort is explicit (`required=False`) and, in
  business-module code, needs a `# sandloom: best-effort <reason>` marker — new
  `sandloom check` rule `best-effort-effects`. Transitional
  `LEGACY_UNSCOPED_EFFECTS` (default `false`; 0.7 only, **removed in 0.8**)
  restores the 0.6 defaults for calls without an explicit `required=`, with a
  logged warning and a `DeprecationWarning` per call. New test fixture
  `db_uow`.
- **Production split processes refuse a shared HS secret** (internal change #51). A prod
  process that loads no token issuer (no module declared
  `issues_tokens=True`) or binds remote services (`SERVICE_BINDINGS`) does
  not start with an HS* `JWT_ALGORITHM` unless
  `JWT_ALLOW_SHARED_SECRET_SPLIT=true`; under
  `PRODUCTION_PROFILE=multi_tenant_strict` asymmetric JWT is required. A
  monolith (issuer loaded, no bindings) is unaffected.
- **Contract DTOs must be importable by every caller** (internal change #54). A contract
  registered by a module may not name a pydantic model / Enum defined inside
  a (loaded) module package or a function: `ContractTypeError` at
  registration, `sandloom check` rule `contract-dtos`. Allowed: `sandloom.shared.*` and
  the packages in the new `CONTRACT_DTO_PACKAGES`.
- **Billing grants fail closed** (internal change #73, internal change #77). A subscription whose price is
  not in the catalog grants nothing (`price_id` NULL; a change to an unknown
  price withdraws the previous entitlements); a subscription created without
  an operation intent (`origin='psp'`) grants only with
  `BILLING_GRANT_INTENTLESS_SUBSCRIPTIONS=true` (default `false`); existing
  rows are backfilled `origin='legacy'` and keep granting **only if their
  price is known**. A credit-pack completion without a `payment_intent`
  grants nothing (audited `billing.credits.grant_refused`). Credit balances
  may become negative after a refund / dispute (the `amount >= 0` CHECK is
  dropped). Details under "Billing".
- **PSP port (`sandloom.billing.psp.StripeClientPort`)** (internal change #69, internal change #76):
  `create_checkout_session` returns `PspSession(id, url, expires_at)` (was the
  URL string) and takes `subscription_metadata`; new required methods
  `expire_checkout_session(session_id)` and
  `list_checkout_sessions(customer_id=, created_gte=)`. Custom PSP adapters
  must implement them.
- **Tenancy revokes on every role change, fail closed** (internal change #47). `change_role`
  and `transfer_ownership` revoke the affected members' access tokens (the
  client gets `401 "Token has been revoked"` and refreshes); every tenancy
  revocation (removal, leave, role change, transfer, org deletion) is
  `require_immediate=True` — with the revocation store down the change is
  refused with `503` instead of committing without its mark.
- **`RPC_RESPONSE_BINDING=strict` means keyed** (internal change #67): v1 (unkeyed) replies
  are rejected, an `x25519` reply must come from the binding's
  `"service_id"`, and strict with a service identity refuses to start with an
  unpinned binding or without the service's X25519 key.
- **Route markers are pruned from the executed dependencies** (internal change #74).
  `operation_class(...)`, `strict_revocation()` and `revocation_freshness(...)`
  stay in `route.dependencies` but no longer appear in `route.dependant`;
  read them with `sandloom.core.route_markers.route_marker_calls(route)`. Only
  factory-registered markers are pruned (a `functools.wraps` copy of a
  marker around a real guard is kept and runs).
- **Dependencies** (internal change #48, internal change #62, internal change #64): `sandloom-framework` now requires
  `aiohttp>=3.14.5,<3.15` (default internal-RPC transport) and pins
  `asyncpg>=0.32.0,<0.33` and `sqlalchemy[asyncio]>=2.1.4,<2.2` to the ranges
  whose driver internals the fast paths are verified against.

- **Revocation marks need `set_max` or `cas` on the security cache** (internal change #85).
  `CacheProvider` gains `set_max(key, value, *, ttl_seconds=None) -> str`
  (feature `set_max`; the base class supplies a portable read / `add` /
  `compare_and_set` default). A custom cache driver serving
  `SECURITY_CACHE_INSTANCE` with neither `set_max` nor `cas` now REFUSES
  revocation-mark writes (retried, then the durable applier; `503` for a
  `require_immediate=True` change) instead of risking a lowered mark. The
  bundled Redis driver and `sandloom.core.testing.InMemoryCache` implement
  `set_max` atomically.

### Security

- **Asymmetric access tokens** (internal change #51). `JWT_ALGORITHM=EdDSA|RS256|ES256`:
  the issuer (identity) holds `JWT_PRIVATE_KEY` + `JWT_KID`, every service
  verifies with `JWT_PUBLIC_KEYS` (`{"<kid>": "<PEM>"}`, several during a
  rotation) and cannot mint (`TokenIssuanceUnavailable`). Each algorithm is
  bound to one key type (no algorithm confusion; no kid / unknown kid / HS
  token / `none` rejected). Critical startup role check
  (`sandloom.core.security.token_signing_problem`); `JWT_SECRET` is optional in
  asymmetric mode and refused on verify-only processes. `sandloom keys generate
  [--alg] [--kid] [--out-dir]`; rotation runbook in
  `docs/advanced/security-model.md`. `PLANNER_CURSOR_SECRET` keys planner
  cursors where neither `INTERNAL_API_TOKEN` nor `JWT_SECRET` exists. The
  microservices profile signs with EdDSA.
- **Service identity for internal RPC** (internal change #57). `RPC_AUTH_MODE=service_identity`:
  each service signs as `RPC_SERVICE_ID` with its own Ed25519
  `RPC_PRIVATE_KEY` + `RPC_KEY_ID`; providers verify with `RPC_SERVICE_KEYS`
  and authorize per contract / method against `RPC_ALLOWED_CALLS` (deny by
  default; 401 unverifiable, 403 `rpc_caller_forbidden`). A caller whose
  allowlist entry misses one of its own `SERVICE_BINDINGS` refuses to start;
  `sandloom keys allowlist` derives the map, `sandloom keys generate --purpose rpc
  --service <id>` makes a key. `dual` = migration mode; `shared_token` stays
  the default and logs a DEPRECATED line on every production start. The
  microservices profile uses `service_identity`.
- **RPC responses bound to their request** (internal change #64, internal change #67). Every RPC request
  carries a nonce (`X-SANDLOOM-RPC-Nonce`); the provider answers with
  `X-SANDLOOM-RPC-Response-MAC`; a response bound to another call is never
  returned (retryable transport error, pool discarded). v2 binds with a
  SECRET key: per-pair X25519 ECDH + HKDF over each service's DEDICATED X25519
  key (`RPC_DH_PRIVATE_KEY`, `RPC_DH_KEY_ID`, shared `RPC_SERVICE_DH_KEYS`;
  never the Ed25519 signing key), else a key derived from the internal token;
  the MAC also covers the request's signatures. `RPC_RESPONSE_BINDING`
  (`permissive` default — v1 / unbound replies counted in
  `sandloom_rpc_response_unkeyed_total` / `sandloom_rpc_response_unbound_total`;
  `strict`, the microservices profile's default). `SERVICE_BINDINGS[...]
  ["service_id"]` pins the provider. Rejections:
  `sandloom_rpc_response_binding_rejected_total{reason}`. Not a substitute for
  TLS / mTLS.
- **Configurable argon2id work factor + rehash on login** (internal change #61).
  `PASSWORD_HASH_PROFILE` (`strong` default = unchanged m=65536/t=3/p=4;
  `owasp_min` = m=19456/t=2/p=1; `custom`) with `PASSWORD_HASH_TIME_COST` /
  `_MEMORY_KIB` / `_PARALLELISM` overrides. Production refuses parameters
  below the OWASP minimum unless `PASSWORD_HASH_ALLOW_WEAK=true` (logged as a
  SECURITY warning on every start). Identity re-hashes a stored hash with
  other parameters after a successful login, in the same UoW (failures never
  block the login; `sandloom_password_rehash_total{outcome}`).
  `sandloom.core.di.password_hasher()` / `rehash_password_if_needed(...)`.
- **Revocation windows closed** (internal change #45, internal change #47). Tokens carry `iat_us`
  (microseconds); a token is revoked iff its issue instant is `<=` the mark
  (legacy whole-second tokens in the mark's second are revoked too). The mark
  is written at `now + AUTH_REVOCATION_CLOCK_SKEW_SECONDS` (default 2 s) and
  never moves backwards (compare-and-set). `revoke_user_tokens_on_commit`
  also writes `core.auth.tokens_revoked.v1` to the outbox, retries the
  post-commit write (`AUTH_REVOCATION_WRITE_ATTEMPTS`,
  `AUTH_REVOCATION_RETRY_BASE_SECONDS`; `auth_revocation_deferred_total`), and
  identity's durable consumer `sessions@tokens_revoked` applies a lost write.
  `require_immediate=True` writes the mark before commit or refuses the change
  (`503`); identity (password change / reset, role revocation, deactivation)
  and `block_user` use it. A corrupt (unparsable) mark rejects every token of
  the subject (`auth_revocation_corrupt_mark_total`) until the issuance check
  repairs it. Revocation consumers are `dead_letter=False` (retried forever
  with capped backoff); while one is stuck `/ready` answers 503
  `revocations_pending` (`auth_revocation_pending_seconds`), `/health` is
  unaffected.
- **Authority at commit — ADR-0003 TOCTOU gaps G1–G3** (internal change #69). Tenancy's
  class-A writes lock the acting member's row `FOR SHARE` (target + actor in
  user-id order, no deadlock between admins acting on each other); identity's
  admin mutations re-check the admin role inside the write transaction under
  an RBAC advisory lock; new `before_commit(callback)`,
  `revocation_at_commit()` and `subject_commit_check(request)`
  (`sandloom.core.di`) re-read the caller's revocation / block marks right before
  COMMIT (tenancy `POST /invitations/accept` uses it); billing's class-F
  routes run operation intents (see "Billing"). Guarantees stated precisely
  in ADR-0003 ("Guarantees, precisely").
- **Route operation classes, machine-checked** (internal change #68).
  `operation_class("P"|"R"|"RS"|"W"|"F"|"A")` (`sandloom.core.di`, a marker on a
  route or router). `create_app` refuses a declared class that contradicts
  its route (two classes, a staleness budget outside class R, an RS/W/F/A
  route that is not always-strict — `OperationClassError`); the CI gate
  `sandloom.core.testing.assert_operation_classes(app)` fails on an unclassified
  route (generated by `sandloom new`, used by `examples/` and the platform's
  `tests/architecture/test_operation_classes.py`, which pins ADR-0003's
  route map). Billing routes split into `billing_read_router` (GET `/plans`,
  `/subscription`, `/credits`) and the always-strict `billing_router`
  (checkout, portal) — same paths, responses and OpenAPI.
- **`idempotency_guard(store_response=False)`** (internal change #69): in-flight dedupe only
  (409 / 422), nothing stored or replayed. Billing's checkout / portal routes
  use it with renamed scopes (`billing.checkout_intent`,
  `billing.customer_portal_intent`): a checkout / portal URL is never replayed
  from the cache.
- **`PRODUCTION_PROFILE=multi_tenant_strict`** (internal change #54): in prod refuses to
  start unless `TENANCY_MODE=multi`, `tenant_rls` + role verification on every
  database, fail-closed revocation, `SECURITY_CACHE_INSTANCE` on a different
  Redis server than the default cache, contract compat check on when split and
  (since internal change #51) asymmetric JWT when split. A critical startup task checks that
  every `TenantScoped` table has RLS enabled + FORCEd with its policy.
  `SECURITY_CACHE_INSTANCE` (default `default`) carries revocation marks,
  blocks and idempotency records.

### Billing

- **Operation intents for checkout / customer portal** (internal change #69; ADR-0003 G1).
  Authorize (live role + membership version) → a billing-owned intent
  (`billing_operation_intents`, migration `0004_billing`) committed before the
  PSP call → PSP call keyed by the intent (a timeout leaves it pending, `503`;
  the retry re-sends the same key; a PSP 4xx fails it, `502`) → re-check
  authority and session marks right before issuing (`403` lost / `409`
  changed; the intent is revoked and the checkout session expired). An issued
  checkout intent is final: a retry returns its stored URL after the re-check
  (an issued portal intent answers `409`). The routes no longer use the
  request `DbSession` (each step is its own short UoW). Intent paths are
  owner-scoped. Webhook gate: a credit grant or a NEW subscription applies only
  for an issued checkout intent of the event's customer (and session);
  otherwise journaled failed, audited `billing.intent.unauthorized_completion`,
  intent flagged `followup_at`. `invoice.paid` must come from the
  subscription's customer; unknown Stripe statuses are not applied;
  `incomplete_expired` is terminal.
- **Fail-closed entitlements** (internal change #73; ADR-0003 items 9, 11).
  `billing_subscriptions.origin` (`0005_billing`: `intent` | `psp` | `legacy`;
  existing rows backfilled `legacy`, later inserts default to `psp`). A
  subscription event with items sets the price from them (unknown → NULL,
  audited `billing.subscription.unknown_price`). `grants_access`: no catalog
  price → no access; `psp` rows only with
  `BILLING_GRANT_INTENTLESS_SUBSCRIPTIONS=true`. A downgrade past `0005`
  refuses while `psp` rows exist unless `SANDLOOM_BILLING_DROP_ORIGIN=1`.
  `billing.subscription.created/updated/canceled.v1` carry
  `data.grants_access` (additive).
- **One subscription per checkout intent, at its price** (internal change #76; item 16):
  exactly one item at the intent's catalog price, quantity 1
  (`billing_subscriptions.intent_id`, partial UNIQUE, `0006_billing`); a
  credit-pack completion must name the intent's price.
- **Intent reconciliation** (internal change #76; items 7, 13, 15). Beat task
  `sandloom.billing.tasks.reconcile_operation_intents` (every 5 min, `acks_late`)
  closes `pending` intents older than `BILLING_INTENT_RECONCILE_AFTER_MINUTES`
  (default 30) by finding their PSP session through the intent marker
  (expire → `revoked`; none → `failed`; paid → `followup_at`) and retries
  failed expire compensations, bounded by
  `BILLING_INTENT_RECONCILE_MAX_ATTEMPTS` (default 5). An issued intent is
  never touched. A retry of an issued checkout whose session expired answers
  `410` (`psp_session_expires_at`; legacy rows: created + 24 h). Migration
  `0007_billing`.
- **Refunds and disputes reverse credits** (internal change #77; item 12).
  `charge.refunded`, `charge.dispute.created` / `.updated` / `.closed` reverse
  (a won dispute restores) a credit-pack purchase's credits through the
  append-only ledger, deduped per PSP event; partial refunds / disputes
  proportional, inquiries audit-only; events arriving before the purchase are
  recorded (`billing_psp_payment_states`) and applied at grant time; orphan
  payment states are purged after 90 days. New tables `billing_credit_grants`,
  `billing_psp_payment_states` (`0008_billing`); events
  `billing.credits.reversed.v1`, `billing.credits.restored.v1`; audits
  `billing.credits.reversed` / `.restored` / `.reversal_refused`,
  `billing.charge.disputed`. A balance may be negative (spends are refused
  while short); `GET /credits` adds `debt` and `in_debt`. Subscription access
  is not changed by a dispute (temporary policy, ADR-0003 item 17).
- **Portal change attribution** (internal change #77; item 10): a plan /
  `cancel_at_period_end` change with no portal intent of the customer issued
  within `BILLING_PORTAL_ATTRIBUTION_WINDOW_MINUTES` (default 60) is audited
  `billing.subscription.unattributed_change` — never blocked
  (`billing_operation_intents.issued_at`, `0009_billing`).

### Contracts, events and data

- **Durable command idempotency** (internal change #50). The dedupe record of a command
  contract lives in the PROVIDER's database (`contract_command_log`, core
  chain `0006`), claimed in the command's own UoW and committed iff the effect
  commits: a crash after the commit replays, never re-runs; same key + other
  arguments → `409`; a concurrent duplicate waits up to
  `CONTRACT_DB_LOCK_TIMEOUT_MS` (`503 ContractCallInProgress`); results
  > 256 KiB are non-replayable markers. Records expire after
  `CONTRACT_COMMAND_DEDUPE_TTL_SECONDS` and are purged by the relay
  housekeeping / `sandloom outbox purge`. The cache is no longer involved (a driver
  without `command_idempotency` falls back to the fail-closed cache dedupe).
- **Rolling-upgrade contract compatibility** (internal change #54). Per-module
  `contracts.snapshot.json` (`sandloom contracts snapshot [--write|--check]`; a
  stale snapshot fails the suite), `sandloom contracts check --against
  <snapshot|dir|url> [--as provider|consumer]`, runtime comparison of every
  bound provider's live describe document (`CONTRACT_COMPAT_CHECK=ready`
  default → `/ready` fails with `contract_incompatible`; `strict` also aborts
  startup; `off`; `CONTRACT_SNAPSHOT_PATHS`); a startup warning for remote
  bindings without a snapshot. `ContractRequirement(methods=...)` narrows the
  check.
- **`sandloom-migrate extract-module`** (internal change #53): moves a module's existing data out
  of a shared database (offline: fence, copy with manifest + checksums,
  sequences, outbox / inbox / audit / command-log hand-off, Streams
  group-owner transfer; `--verify`, `--drop-source`, `--unfence`; dry-run by
  default). Runbook: `deploy/README.md`.
- **`ListOperation` and planned read contracts** (internal change #39). Declared
  tenant-scoped keyset list reads with an opaque HMAC cursor
  (`PLANNER_LIST_MAX_LIMIT`, default 500; `InvalidCursor` / `PageLimitError`
  → 400); `@contract_method(planned=True)` + `contract_reads()` (no UoW,
  read-only lease on the contract pool). `tenancy.membership.v1` is planned;
  `GET /orgs`, `/orgs/{id}`, `/orgs/{id}/members` are planned routes (API
  unchanged, plus `cursor` / `X-Next-Cursor`); tenancy migration `0004`
  adds the keyset indexes.
- **Versioned member events** (internal change #45, internal change #47). `tenancy.member_*.v1` carry an
  optional per-(org, user) `version` (`tenancy_member_versions`, `0005_tenancy`);
  accepting an invitation / creating an org publishes
  `tenancy.member_added.v1`. Rolling-upgrade rule
  `sandloom.shared.schemas.membership.member_event_action`: a version-less event
  refreshes from the new `tenancy.membership.v1.get_member_state`.
- **Event consumers** (internal change #47): `register_event_consumer(...,
  dead_letter=False)` retries a failing delivery forever with capped backoff
  instead of dead-lettering it; a handler raises `PoisonEventError`
  (`sandloom.core.di`) for an event that can never apply (dead-lettered at once,
  CRITICAL).
- **Contract-read cache shadow** (internal change #68; off by default): `CONTRACT_CACHE_SHADOW`
  measures what a caller-side TTL cache of a read contract would have done
  (`sandloom_contract_cache_shadow_total`, per-request share, time avoided, stale
  hits by kind) without serving from it; `CONTRACT_CACHE_SHADOW_REPORT_DIR`
  + `benchmarks/ladder/agg_shadow.py`.

### Performance

- **Internal RPC client is aiohttp** (internal change #62, internal change #64): `RPC_TRANSPORT=aiohttp`
  (default) or `httpx` (keep it behind an egress proxy — aiohttp ignores
  `HTTP(S)_PROXY`). One RPC ~1.25 → ~0.36 ms CPU at concurrency 64; the
  mixed-profile split premium +21.6 % → +16.9 % at saturation. Bounded
  per-peer pool (`RPC_POOL_MAX_CONNECTIONS`, `RPC_POOL_IDLE_SECONDS`,
  `RPC_MAX_RESPONSE_BYTES` → 502), `sandloom_rpc_client_*` metrics. aiohttp
  internals are probed (`sandloom.core.rpc_transport_compat`,
  `VERIFIED_AIOHTTP_RANGE`); a failed probe falls back to httpx
  (`sandloom_rpc_transport_fallback_total`).
- **Fewer PostgreSQL round trips on the write path** (internal change #46): outbox
  mark-delivered is ONE autocommit statement (4 → 1 RT per flush; an
  event-publishing RLS request 9 → 6 RT); `non_tenant_statements()` skips the
  tenant setting for allowlisted system statements (relay tick 12 → 9 RT);
  **`DB_RLS_MERGED_BEGIN` is on by default** (`BEGIN …; set_config` in one
  message on `tenant_rls` + asyncpg; kill switch `false`).
- **Zero per-request cost of route markers** (internal change #74): ~35–40k instructions per
  marker per request removed (strict + class route 314k → 241k instr/request).
- **Non-blocking pool checkout at max overflow** (internal change #66): −47 % instructions
  per checkout+return cycle at max overflow (guarded by the
  `pool_fast_checkout` driver probe).

### Fixes

- **Never a 500 from a pooled connection that died while idle** (internal change #55): a
  closed / broken asyncpg connection is replaced at checkout or, when provably
  nothing was sent, reconnected in place for the transaction's first message
  (kill switch `DB_DEAD_CONNECTION_RETRY=false`); otherwise
  `DatabaseUnavailable` (503, `Retry-After`) instead of a masked 500. The idle
  ping is really one round trip.
- **Driver-internals guard for the DB fast paths** (internal change #48):
  `sandloom.core.sql_alchemy.driver_compat` probes asyncpg / SQLAlchemy private
  state once per process; on a mismatch the plain path is used
  (`sandloom_db_driver_fast_path_disabled_total{probe}`). `non_tenant_statements()`
  checks every statement it covers (`NonTenantStatementError` outside prod).
- **Revocation marks no longer fail under contention** (internal change #85). The mark was
  written with a read / `add` / `compare_and_set` loop bounded at 8 attempts;
  a writer that lost 8 races in a row gave up (`revoke_user_tokens` returned
  `False`, the mark could stay below its value until the durable applier ran,
  a `require_immediate` change got a spurious `503`). It is now one
  `set_max` (Redis: one atomic Lua round trip; values compared exactly as
  plain decimals; TTL only when written). Mark readers share that value
  domain (`parse_plain_decimal`): a mark that is not a plain non-negative
  decimal (e.g. `1e9`, a sign) reads as corrupt — fail closed, repaired at
  issuance; framework writers never wrote such values. Portable default
  `sandloom.core.infra.contracts.portable_set_max` (read / `add` /
  `compare_and_set`, retrying while the stored value is lower;
  `CacheContentionError` only after `SET_MAX_MAX_ROUNDS` = 1000 lost races,
  i.e. a livelock against a non-monotonic writer); without `cas` it degrades
  to a plain `set` (NOT monotonic) unless called with
  `overwrite_without_cas=False`, which the revocation mark does. The Redis
  driver falls back to that loop only for a client without Lua scripting
  (logged once); errors inside the script path propagate.
- **Gateway's static IP kept out of the dynamic address pool** (internal change #87): the
  microservices network gets `ip_range: ${SANDLOOM_IP_RANGE:-172.28.0.128/25}`, so
  no container started before the gateway can take its static
  `SANDLOOM_GATEWAY_IP` (.10) — with #83's two extra containers one did, and the
  gateway failed with "Address already in use". `SANDLOOM_SUBNET`,
  `SANDLOOM_GATEWAY_IP` and `SANDLOOM_IP_RANGE` must change together (the gateway IP
  inside the subnet, outside the range); `test_deploy_profiles` pins it and
  `tools/ci/ci_local.sh` exports a matching range.
- **Microservices profile runs billing's worker + beat** (internal change #83): billing's
  periodic tasks (intent reconciler, orphan payment-state purge) never ran in
  `deploy/compose/microservices.yml`. New `billing-worker`
  (`BILLING_WORKER_CONCURRENCY`, default 1) and `billing-beat`, each on
  billing's own broker; connection budget 109 (+10 reserve) of
  `max_connections` 150. `test_deploy_profiles` now asserts that every module
  with `setup_periodic_tasks` has exactly one beat (and a worker on its
  broker) in every profile that serves it.
- **Revocation copies** (internal change #79, internal change #81): on a `revocation_freshness` route the
  staleness budget now holds at decision time (a copy that expired or was
  invalidated during the live block-mark read is replaced by a live read);
  only a drop of the SAME subject (or a wholesale clear) discards an in-flight
  read, so foreign broadcasts on the server-wide channel no longer stop
  caching. Strict routes were never affected.

### Testing & tooling

- **Test resource ownership** (internal change #75): a test database (comment) and Redis
  index (`sandloom:test:owner`) carry an owner (`SANDLOOM_TEST_OWNER`, else the
  checkout root); another owner's resource aborts the session before anything
  is reset (exit 4) unless `SANDLOOM_TEST_TAKE_OWNERSHIP=1`.
- **Connection budget** (internal change #75): small test pools by default (explicit
  environment wins), a fail-fast headroom check
  (`SANDLOOM_TEST_SKIP_CONNECTION_CHECK=1` disables it), `-n auto` capped to what
  fits, the split conformance matrix boots in waves of <= 40 connections.
- **Process-global state restored after every test** (internal change #75)
  (`sandloom.core.testing.isolation`); `run_on_commit` runs `before_commit` checks
  first (internal change #69).
- **`SANDLOOM_TEST_DATABASE_URL` / `_CACHE_URL` / `_BROKER_URL` win over
  `.env.test`** and the reset guard refuses any other database (internal change #43); the
  repository's pre-push full run requires an explicit `SANDLOOM_TEST_DATABASE_URL`
  (`tools/checks/prepush_full_tests.sh`, internal change #75).
- **Race-free subprocess servers** (internal change #78): `sandloom.core.testing.served`
  (`ReservedPort`, `spawn_served`, a per-spawn identity probe) for split
  conformance and the extraction / split e2e suites.
- **`sandloom.core.testing.wait_revocation_listener_subscribed()`** (internal change #79)
  replaces `PUBSUB NUMSUB` waits (flaky under xdist).
- `assert_contract_conformance(..., transport=)` runs the RPC side over a
  real socket (`aiohttp` / `httpx`); `served_rpc(core)` (internal change #62).
- `tools/ci/ci_local.sh`: race-free microservices gateway port (Docker
  allocates it) and opt-in `SANDLOOM_CI_LOCAL_TIMEOUT_SCALE` for overloaded hosts
  (internal change #84).
- Release measurement (internal change #86): cachegrind, login-free SaaS mixes, this
  release vs 276fe84 — no regression in instructions per request (monolith
  −0.5..−0.7 %, split ±0.2 %; split premium +5.3..+6.0 % in instructions);
  wall-clock (CPU µs, rps, latency percentiles) deferred to a dedicated Linux
  machine.
- Local Docker CI runner `tools/ci/ci_local.sh` (act + fallback) while GitHub
  Actions is unavailable (internal change #58, internal change #59); installed-wheel RPC transport smoke
  `tools/packaging/check_wheel_rpc_transport.py` (internal change #67).
- Benchmarks: ladder harness fixes (internal change #41), RPC / write-path diagnostic stands
  (internal change #42, internal change #60), merged-BEGIN soak (internal change #49), integration run (internal change #40), argon2
  presets and split premium (internal change #65), full SaaS-mix stand (internal change #39).

### Migrations in this release

| chain | revision | what |
|---|---|---|
| core (every hosting database) | `0006_contract_command_log` | durable command dedupe table |
| tenancy | `0004_tenancy_keyset_order_indexes` | keyset-order indexes (plain `CREATE INDEX`) |
| tenancy | `0005_tenancy_member_versions` | per-(org, user) member version |
| billing | `0004_billing_operation_intents` | operation intents |
| billing | `0005_billing_subscription_origin` | `origin` (backfill `legacy`, default `psp`) |
| billing | `0006_billing_subscription_intent` | `intent_id` + partial UNIQUE |
| billing | `0007_billing_intent_reconcile` | reconciliation columns |
| billing | `0008_billing_credit_grants` | credit grants, payment states, CHECK `amount >= 0` dropped |
| billing | `0009_billing_intent_issued_at` | `issued_at` |

## [0.6.0] — 2026-10-10

0.5.0 was never tagged: everything listed for it below ships in 0.6.0, and
the deprecations announced "for removal in 0.6.0" move to 0.7.0 (a
deprecation lasts at least one released minor). Breaking changes first.

### Upgrade notes (0.4.0 → 0.6.0)

1. **`get_core` is async.** `Depends(get_core)` is unchanged; replace every
   direct call `core = get_core(request)` with `core = await get_core(request)`,
   or — where the caller cannot await — with the new SYNC accessor
   `sandloom.core.di.core_from_request(request)` (same value). The same applies to
   a hand-called `Capability(...)` dependency and billing's `get_psp`.
   `sandloom check` flags every un-awaited direct call (rule `get-core-await`).
   Why no compatibility shim: FastAPI runs a SYNC dependency in the thread
   pool, so a `get_core` that is both a sync function (for direct calls) and
   a no-hop dependency cannot exist; a sync `get_core` returning an awaitable
   proxy would keep the per-request thread hop the change removes. The old
   form fails loudly (a coroutine, "never awaited" warning), never silently.
2. **`tenant_rls` deployments**: follow "Security — breaking (tenant RLS)"
   below (`upgrade_tenant_rls` revision per RLS table, table ownership off the
   app role, optional system channel).
3. **Execution planner (new, opt-in)**: nothing changes for code that does not
   use it. To adopt: declare `ReadOperation` / `JoinRead` next to the model,
   switch a read-only route from `db: DbSession` to `reads: PlannedReads` and
   call `await reads.one(op, **key)`; a route that writes keeps `DbSession`
   and adds `reads: UowReads`; code holding a session uses
   `sandloom.core.orm.session_reads(session)`. Enable the driver-level executor
   per deployment with `PLANNER_OPTIMIZED_EXECUTOR=true` (PostgreSQL +
   asyncpg). See `docs/design/execution-planner.md`.

### Added — execution planner (declared operations)

Public surface (additive; `public_api_baseline.json` updated):

- **`sandloom.core.orm.ReadOperation(entity, result, by=("id",), database=, name=)`**
  — a declared single-row read by an equality key; the result is ALWAYS the
  declared pydantic DTO (never an ORM entity), whichever executor runs it.
  Tenant scoping is inferred from `TenantScoped` and cannot be opted out of.
- **`sandloom.core.orm.JoinRead(..., join=, via=, join_by=, join_where=,
  joined_fields=)`** — a single-row read of `entity` joined to `join` on a
  DECLARED foreign key to its primary key; `by` must cover a primary / unique
  key (at most one row on every executor); the tenant predicate is applied to
  every `TenantScoped` side. Tenancy's membership guard
  (`MembershipService.get_role`) now runs the declared
  `member_role_in_active_org` (same SQL, same semantics).
- **`sandloom.core.orm.Reads`** (the handle) and **`sandloom.core.orm.session_reads(session)`**
  — declared reads ON an open Unit of Work (request `DbSession`,
  `db_session()`, `contract_session()`): the unit's transaction, connection
  and tenant; read-your-own-writes.
- **`sandloom.core.di.PlannedReads`** (`get_planned_reads`) — a route DECLARED
  read-only: `publish_event` / `record_audit` / `on_commit` raise
  `ReadOnlyScopeError`, the database transactions are `READ ONLY`, and the
  route may not also open a Unit of Work (`PlanningError`). General-executor
  reads of one route share ONE read-only transaction (the scope's read unit),
  so N declared reads cost what the same reads on a `DbSession` cost.
- **`sandloom.core.di.UowReads`** (`get_uow_reads`) — declared reads inside the
  route's read-write Unit of Work (mixed routes); always the general executor.
- **`ModuleAPI.register_operations(*ops)`** — a module declares its
  operations in `register(core)` / `setup`: each is planned by a CRITICAL
  startup task (a declaration that does not match the schema fails the boot),
  the executor the kernel picked and the reason are logged
  (`sandloom.core.planner`, e.g. `general executor — 'label' is not a plain
  column attribute`), and `/diagnostics/core` lists every registered
  operation with its current plan under `planner`. Tenancy registers
  `member_role_in_active_org`.
- **Isolation is part of the read contract.** A read-only scope is READ
  COMMITTED, explicitly (`BEGIN ISOLATION LEVEL READ COMMITTED READ ONLY` /
  the read unit's `isolation_level`): two reads of one scope MAY see
  different snapshots. **`sandloom.core.di.SnapshotReads`** (and
  `read_scope(..., isolation="repeatable_read")`) gives the whole scope ONE
  `REPEATABLE READ READ ONLY` snapshot (every read runs in the scope's read
  unit, on either executor); any other isolation is refused at planning.
- **Locking reads are never planned**: `ReadOperation(..., lock=...)` is
  refused at declaration (`PlanningError`); locks stay on `DbSession` +
  `select(...).with_for_update(...)`, whose behaviour is unchanged (tested);
  a planner transaction (READ ONLY) refuses `FOR UPDATE` outright.
- `sandloom.core.di.core_from_request(request)` — sync accessor of the runtime;
  `sandloom check` rule `get-core-await`.
- `sandloom.core.planner.read_scope(core, owner)` — the read-only scope outside
  HTTP (workers, scripts). `DatabaseProvider.execution_adapter()` — optional
  capability-contract method (default `None`: declared operations cannot run
  on that database, planning says so).
- Setting **`PLANNER_OPTIMIZED_EXECUTOR`** (default `false`): run eligible
  operations (single table / FK join, every DTO field a plain column,
  PostgreSQL + asyncpg, read-only scope) on the driver-level executor —
  `BEGIN READ ONLY; set_config(tenant)` in one message, the generated
  statement with an explicit tenant predicate, `COMMIT` (one autocommit round
  trip without `tenant_rls`). Every other operation runs on the general (ORM)
  executor; `Plan.reason` says why.

Guarantees (both executors, one shared layer; tests in `benchmarks/tests/
test_planner_*.py` and the S5 suite; `test_planner_equivalence.py` runs every
declared operation on both executors and both entry points and requires equal
results, equal errors and no side effects): the tenant is bound per execution and
never stored in a plan (fail closed before any I/O), explicit tenant predicate
+ RLS, read-only enforced twice (scope + database), one connection lease that
terminates and invalidates on any error or cancellation.

Measured (`benchmarks/ladder/RESULTS.md`, S5 secure read): general executor =
request UoW (842 vs 842 µs CPU/request), optimized executor 478 µs (−43 %).
Two declared reads on the general executor now share one transaction
(ladder rungs `L6S5two` / `L6S5p2` / `L6S5po2`; see the design doc §16).

### Changed — breaking (request-path dependencies are async)

- **`sandloom.core.di.get_core` is now `async def`.** FastAPI runs a sync `def`
  dependency in the anyio thread pool on every request; `get_core` (an
  attribute read) cost a thread hop per request. `Depends(get_core)` is
  unchanged; a direct call becomes `core = await get_core(request)`. The
  `Capability(...)` dependency and billing's `get_psp` are async for the same
  reason. A test (`core/tests/test_async_dependencies.py`) enumerates every
  framework dependency of the composition root's routes and of the public
  dependency factories and fails on a sync one.

### Security — breaking (tenant RLS)

Breaking for deployments that enabled `tenant_rls` (opt-in; no bundled module
or example does). Per this project's 0.x policy (a **minor** release may
contain breaking changes, listed first) this ships in the next minor (planned
as 0.5.0, released as 0.6.0).
No transitional flag restores the old bypass — keeping it would keep the
vulnerability. The one transitional knob is `verify_roles: false`, which skips
the new startup role checks with a loud warning while roles are being fixed;
it is deprecated on arrival and will be removed in 0.7.0.

- **The tenant RLS policy no longer has a bypass.** The previous predicate
  accepted `current_setting('sandloom.tenant_bypass') = 'on'`, a custom setting any
  role may set, so any SQL-capable path running as the application role
  (`text()`, `exec_driver_sql`, the raw driver connection, injected SQL) could
  read and write every tenant on `tenant_rls` databases. The policy is now
  `tenant_id = <canonical sandloom.tenant_id or NULL>`: no "all tenants" value; an
  unset/empty/malformed setting yields zero rows and refused writes instead of
  a cast error.
- **`unscoped()` lifts only the ORM guard** on a `tenant_rls` database (a
  warning is logged when it runs with no tenant bound). Behaviour without
  `tenant_rls` is unchanged.
- **System channel** for cross-tenant work:
  `sandloom.core.infra.drivers.system_db.system_session(actor=, reason=,
  database=, tenant_id=)` — a separate engine logged in as a separate
  least-privilege role (`DATABASE_SYSTEM_URL` / INFRA `system_url`), reaching
  only tables migrated with `enable_tenant_rls(..., system_access=True)`;
  every session is logged and audited (`sandloom.system_db.session`). Kernel-only:
  the `infra-imports` rule now also rejects dynamic imports of driver
  modules and `sandloom.core.sql_alchemy.tenant_rls`.
- **Startup role verification** (`verify_roles`, default on): a `tenant_rls`
  database refuses to start — in every environment — when the application
  role is superuser / `BYPASSRLS` / owner of an RLS table / member of a
  privileged or the system role, or when a legacy bypassable policy is left.
  Runs in the API lifespan and at Celery worker boot (`verify_worker_infra`).
  New options `require_system_channel`, `verify_roles`, `system_url`.
- **Migration:** add a revision calling `sandloom.core.orm.upgrade_tenant_rls(op,
  "<table>")` for every RLS table and move table ownership off the app role
  (docs/modules/database/multi-tenancy.md). Residual risk (documented, not fixed):
  SQL running as the app role can still set `sandloom.tenant_id` to another
  tenant — see the RLS threat model in docs/advanced/security-model.md.

The framework absorbs per-module boilerplate
([ADR-0002](https://sandloom.dev/docs/adr/0002-framework-absorbs-module-boilerplate/)): a
business module now carries only its domain. Nothing here is breaking —
existing conftests, env.py files and hand-written `register(core)` keep
working.

### Performance — secure tenant reads (S5)

Measured on the benchmark stand in `benchmarks/` (`benchmarks/ladder/RESULTS.md`:
uvicorn uvloop + httptools, 1 worker, conc 64, interleaved A/B rounds, server
CPU per request; Apple M-series laptop, PostgreSQL in Docker — absolute
numbers are host-specific, the deltas are the point). S5 = JWT +
`TenantScope` + `require(Subscribed())` + a `TenantScoped` PK read under
FORCEd RLS as a NOBYPASSRLS role. Default ON (no configuration):

- **`tenant_rls` hook without engine events.** The tenant GUC is now set by
  wrapping the dialect's `do_execute` / `do_executemany` /
  `do_execute_no_params` (+ `do_begin` / `do_commit` / `do_rollback` for the
  per-transaction state) instead of `before_cursor_execute` and transaction
  listeners — any engine event moved every statement onto SQLAlchemy's
  instrumented path. Same semantics (transaction-local `set_config`, lazy
  re-sync, first statement of every transaction syncs, ROLLBACK TO SAVEPOINT
  re-syncs, fail-closed) and the same round trips; S5 −19…−33 µs/request,
  −196k instructions. Covered paths: ORM, Core, `text()`, `exec_driver_sql`,
  executemany / insertmanyvalues, streaming, savepoints,
  `session.connection()`, `run_sync`; the raw driver connection is not
  covered and fails closed in PostgreSQL (tests:
  `src/sandloom/core/tests/test_tenant_rls_paths.py`, incl. a reference-cycle guard
  that caught a first version's p99 regression).
- **`ProcessTimeMiddleware` caches its labelled Prometheus children** per
  (method, route template, status), reads method/route off the ASGI scope (no
  `Request`), bounded cache; identical `/metrics` output and `X-Process-Time`
  (tested against the previous implementation). −4…−17 µs/request.
- **The ORM tenant guard's criterion is built once**; the tenant value is a
  bound parameter read from the context at execution time (never cached in the
  statement or the compiled cache). −20…−32 µs/request, −174k instructions,
  cyclic garbage per request 5 → 0 (tests:
  `src/sandloom/core/tests/test_tenant_criteria_prebuilt.py`).

Experimental, default OFF:

- **`DB_RLS_MERGED_BEGIN`** (prototype, `tenant_rls` + asyncpg): `BEGIN …;
  SELECT set_config(tenant)` as ONE simple-query message, the adapter handed
  a started asyncpg transaction; any failure or cancellation in flight
  terminates and invalidates the connection. RLS read UoW 4 → 3 round trips,
  S5 −41 µs/request (tests: `tests/perf_budgets/test_rls_merged_begin.py`
  incl. cancellation at every await point).
- `DB_LAZY_BEGIN` and `DB_READ_ONLY_SESSIONS` (below) remain prototypes.

### Added

- **Declared read-only sessions prototype** (`DB_READ_ONLY_SESSIONS`,
  default **off**; `ReadOnlyDbSession` / `get_read_only_db` in `sandloom.core.di`).
  A route that DECLARES `db: ReadOnlyDbSession` gets an autocommit read
  executor (one round trip per SELECT, no BEGIN/COMMIT) that REFUSES any
  write, flush, `publish_event`/`record_audit`, locking read or raw statement
  with `ReadOnlySessionError` before it is sent. No guessing: undeclared
  routes are unchanged. With `tenant_rls` the reads keep their transaction so
  `SET LOCAL` covers them. Off: `ReadOnlyDbSession` is exactly `DbSession`.
  Tests: `tests/perf_budgets/test_read_executor_{semantics,requests}.py`.
- **Lazy BEGIN prototype** (`DB_LAZY_BEGIN`, default **off**,
  `sandloom.core.sql_alchemy.lazy_begin`). Defers a Unit of Work's `BEGIN` until
  its first non-read statement: plain compiled `SELECT`s before it run in
  autocommit and a read-only UoW sends neither `BEGIN` nor `COMMIT` (S3:
  3 → 1 PostgreSQL round trips, unchanged module code). Applied only where it
  is equivalent — server default isolation `READ COMMITTED`, no explicit
  isolation/readonly/deferrable, no `tenant_rls` on the engine, no locking
  `SELECT`, no `execution_options(sandloom_lazy_begin=False)` opt-out (required for
  a `SELECT` calling a side-effecting function). Measured in
  `benchmarks/ladder/RESULTS.md`; budget/semantics tests in
  `tests/perf_budgets/test_budget_lazy_begin.py`.
- **Overflow-linger connection pool** (`LingeringQueuePool`, the driver's pool
  for every server database; `DB_POOL_OVERFLOW_LINGER_SECONDS`, default 30,
  `0` = stock QueuePool). Stock QueuePool closes a returned overflow
  connection as soon as `pool_size` others are idle and reconnects on the next
  shortage, so load hovering above `DB_POOL_SIZE` churned connect/close
  continuously (TCP + TLS + SCRAM + session setup on the event loop: ~15.8 ms
  CPU per connect with asyncpg 0.30, 3.7 ms with 0.32). This was the root
  cause of the CI uvicorn `--loop uvloop` vs `asyncio` S3/S4 anomaly (a
  positive feedback loop sensitive to loop scheduling). Linux docker, S3, 64
  connections, old stack: uvloop 3200 -> 1310 us/req CPU, asyncio 1830 ->
  1400, ~350 -> 30 connections per run; current stack: 1540-1850 ->
  920-1140 us/req, p99 2-3x lower. The total bound
  (`DB_POOL_SIZE + DB_MAX_OVERFLOW`) is unchanged; after a quiet window the
  pool shrinks back to `DB_POOL_SIZE` on checkin (an idle process keeps its
  surplus until the next checkins or `pool_recycle`). Budget:
  `perf_budgets/test_budget_pool_churn.py`.
- **Route dispatch index** (`sandloom.core.http.route_index`, installed by
  `create_app` once every module is loaded): requests scan only the routes
  whose leading literal path segments (up to 3, e.g. `/api/v1/orgs`) can
  match, plus every parameterised-prefix / `Mount` / custom route, in the
  original registration order — matching semantics identical to Starlette's
  linear scan (FULL precedence, first PARTIAL -> 405, `redirect_slashes`,
  404, websockets). Rebuilt automatically when routes are added later.
  cachegrind, full ASGI stack, platform app (79 routes): `/health/simple`
  1.07M -> 0.60M instr/request, 404 1.44M -> 0.48M, `/api/v1/orgs` -2.8e5.
- **pytest-xdist support** (`sandloom.core.testing.workers`): under
  `pytest -n auto --dist loadfile` each worker gets database `<db>_gw<N>`
  (created with citext/uuid-ossp) and Redis DB index `+ 16 * (N + 1)`
  (`SANDLOOM_TEST_REDIS_DB_STRIDE`; the Redis needs `--databases 256`). The
  harness re-applies it after every `.env.test` load; tests reload with
  `sandloom.core.testing.reload_test_env` / read the file for subprocesses with
  `worker_env_values` instead of bare `load_dotenv` / `dotenv_values`.
- `GUNICORN_KEEPALIVE` (default 75 s) — the workers' idle keep-alive
  (uvicorn `timeout_keep_alive`), above common LB idle timeouts. Each worker
  logs its loop / HTTP implementation at boot.
- **PostgreSQL round-trip budget tests** (`tests/perf_budgets`): a wire
  counting proxy pins the steady-state round trips of `GET /auth/me` (4),
  `GET /api/v1/orgs` (3), `POST /api/v1/orgs` (9), members (4), credits (7),
  the Stripe credit-pack webhook (12), a relay batch of 50 (6), billing spend
  and the claims contributor.
- `OutboxStore.deliver_batch(...)` / `purge_delivered(...)` and
  `RelayBatchResult` (additive contract; the defaults keep the per-row path,
  the SQLAlchemy store claims and settles a batch in a constant number of
  round trips).
- `OUTBOX_RETENTION_HOURS` (default 168, 0 = keep) and
  `sandloom outbox purge [--hours] [--batch] [--inbox-days]`.
- `DB_POOL_PING_IDLE_SECONDS`, `DB_STATEMENT_TIMEOUT_MS` (30000),
  `DB_IDLE_IN_TX_TIMEOUT_MS` (60000).
- `sandloom.core.unit_of_work.drain_post_commit()` / `PostCommitDispatcher`.
- Tenancy: optional keyset pagination (`limit` <= 500, `after`) on
  `GET /api/v1/orgs` and `GET /api/v1/orgs/{id}/members`.
- **`sandloom.core.testing` pytest plugin.** `sandloom.core.testing` is now a package
  (every existing name — `bind_test_uow`, `recording_uow`, `run_on_commit`,
  `InMemoryCache`, `RecordingSession` — stays importable). An application
  activates the harness once with `addopts = ["-p", "sandloom.core.testing.plugin"]`
  (no `pytest11` entry point, so no other suite changes): it loads the nearest
  `.env.test` before any framework import and provides `sandloom_app`, `db_engine`
  (disposable-test-database guard, schema reset incl. core infra tables),
  `db`, `client` (requests share `db` as the UoW), `make_headers`,
  `user_headers` and the aliases `test_db` / `async_client` / `test_engine`;
  pools are released per test. Ini option `sandloom_composition_root`.
  Framework-tree modules import the fixtures from a one-line conftest
  (`from sandloom.core.testing.fixtures import *`).
- `sandloom.core.testing.make_user_headers(user_id=None, tenant_id=None, **claims)`
  — access token with `token_type`, `iat`, `tenant_id` + `tenant_ids`,
  `email` / `email_verified` defaults.
- `sandloom.core.migrations.run_module_migrations(__file__)` — a module chain's
  env.py in two lines (package, `<pkg>.models` and `<module>_` derived from
  the env.py location; keywords override).
- `sandloom.core.module_api.define_module(__name__, version=..., consumes=...,
  capabilities=..., setup=...)` — declarative `register`: mounts `<pkg>.api`'s
  router, registers `<pkg>.events.EVENT_SCHEMAS`, calls `setup(core)`,
  returns the `ModuleDescriptor`.
- `sandloom check` rule **`test-imports`**: module tests must not import
  `sandloom.core._internal`, `sandloom.core.sql_alchemy`, `sandloom.core.database` or
  `sandloom.core.infra.drivers` (use `sandloom.core.testing`). Manifest allowlists are
  honoured; the bundled identity suite is allowlisted legacy debt.
- `sandloom-scaffold --conftest/--no-conftest`.
- More harness fixtures: `real_uow_client` (requests through the REAL request
  UoW on the test database/cache, no `db` override), `sandloom_cache` (the
  `default` cache on `.env.test`'s `CACHE_URL`, FLUSHDB'd per test; yields the
  provider), `ambient_uow` (recording UoW for the whole test),
  `revoked_tokens`, `sandloom_core`; helpers `committing_uow(session_factory)`,
  `capture_effects(monkeypatch, *modules)`,
  `override_instance(core, capability, ..., driver=..., **options)` and
  `registration_surface(register)` (pin what `register(core)` registers).
- `InfraRegistry.instance_config(capability, name)`,
  `snapshot_instance(...)` / `restore_instance(snapshot)` — reconfigure an
  instance temporarily without touching registry internals.

### Dependencies (measured upgrade — see `docs/contributing/dependencies.md`)

Locked → new: FastAPI 0.116.1 → **0.136.3** (capped `<0.137`), Starlette
0.47.2 → **1.6.0** (floor `>=1.3.1`; lock-only cap `<1.7`), pydantic 2.11.7 →
**2.14.0** (core 2.33.2 → 2.50.0), pydantic-settings 2.10.1 → 2.15.0,
SQLAlchemy 2.0.42 → **2.1.4** (`sqlalchemy[asyncio]`), asyncpg 0.30.0 → 0.32.0,
alembic 1.16.4 → 1.20.0, celery 5.5.3 → 5.6.3 / kombu 5.5.4 → 5.6.2, uvicorn
0.35.0 → 0.54.0, uvicorn-worker 0.3.0 → 0.4.0, orjson 3.11.9 → 3.13.0, msgpack
1.1.0 → 1.2.3, cryptography 45.0.6 → 50.0.2, python-multipart 0.0.20 → 0.0.32,
prometheus-client 0.22.1 → 0.26.0, PyJWT 2.13.0 → 2.15.1, psycopg2-binary
2.9.10 → 2.9.13, authlib 1.6.1 → 1.8.0, pillow 11.3.0 → 12.3.0, requests
2.32.4 → 2.34.2, python-dotenv 1.1.1 → 1.2.4 (plus transitive: anyio 4.15.1,
urllib3 2.8.0, idna 3.20, …). **redis-py stays 5.2.1** (hiredis 3.4.2): 7.4
costs +11..35 % instructions per command, 8.x +29..92 %, and no advisory
affects 5.2.1. argon2-cffi 25.1.0 and httpx 0.28.1 were already current.
Most of the bumps carry security fixes (python-multipart, cryptography,
PyJWT, msgpack, starlette, authlib, pillow, urllib3, anyio, requests).

cachegrind, full ASGI stack of the platform app, instructions per request
(N = 1000; before → after): claims-only authz route 1.26 M → 1.14 M (−9 %),
50-item `list[Item]` response 3.38 M → 2.27 M (−33 %), `/health/simple`
0.72 M → 0.77 M and 404 0.59 M → 0.65 M (+8 / +10 %; with the GC frozen
+1 / +3 % (0.715 M → 0.725 M, 0.586 M → 0.602 M) — the rest is SQLAlchemy 2.1's larger import graph making
gen-2 collections dearer). ORM operations on SQLAlchemy 2.1.4 are within ±4 %
of 2.0 (reads −2..−4 %, insert / `text()` +2..+4 %).

- **The request UoW now commits BEFORE the response is sent.** FastAPI ≥ 0.118
  exits a yield dependency after the response unless it is declared with
  `scope="function"`; every framework UoW dependency (`DbSession`,
  `Database(name)`, the authz / identity / tenancy guards) now is, so a client
  never observes a `200` before the write and its on-commit hooks (token
  revocation) committed. A hand-written `Depends(get_db)` must pass
  `scope="function"` too (FastAPI caches per scope; mixing them opens a
  second UoW). Pinned by `test_uow_commits_before_response.py`.
- **PostgreSQL URLs always name the driver.** SQLAlchemy 2.1 maps a bare
  `postgresql://` to psycopg 3: migrations now use `postgresql+psycopg2://`
  (`to_sync_url` also accepts a bare `postgresql://` and rewrites asyncpg's
  `ssl=` to libpq `sslmode=`); `alembic.ini`'s placeholder is explicit.
- The `sqlalchemy.ext.mypy` plugin (removed in 2.1) is dropped from the mypy
  config; DML `rowcount` is read through a `CursorResult` cast.
- `gunicorn_conf.server_implementation()` reads the running loop (uvicorn
  ≥ 0.36 passes a loop factory instead of installing a policy); the boot log
  line resolves the worker's configured `loop` setting.
- `sandloom new` apps get an optional `fast` extra (`sandloom-framework[fast]`:
  hiredis, jsonschema-rs) that their `dev` extra includes and the generated
  Dockerfile installs (`--extra fast`); `packages/sandloom-framework` gains the
  same `fast` extra and the packages' dependency floors follow the backend.
- `benchmarks/` pins follow `uv.lock` (`check_versions` passes).
- Python 3.14: the locked set installs from wheels (`uv sync --frozen --python
  3.14`, no source builds) and the full suite passes on 3.14.8.

### Changed

- **Python floor 3.11** (framework, `packages/*`, examples, `sandloom new`
  template); `.python-version` and the images use **3.12**. ruff targets
  py311 (`datetime.UTC` etc. applied; `UP042` StrEnum rewrite deliberately
  ignored).
- Runtime deps: `uvicorn[standard]` (uvloop + httptools) and
  `uvicorn-worker`; gunicorn's worker class is
  `uvicorn_worker.UvicornWorker` (`uvicorn.workers` is deprecated upstream).
- **Production image** rebuilt around a uv-built `/opt/venv`: dependency
  layer cached on `uv.lock` (bind + cache mounts), dependencies
  byte-compiled at install, the sandloom package compiled separately, no uv / pip
  / setuptools / tests / `.env` in the runtime (new `.dockerignore`).
  `import sandloom.main` in the container: 2190 -> 940 ms CPU; rebuild after a
  code change 5.0 -> 2.7 s; image 441 -> 452 MB. Same layout for the
  `sandloom new` Dockerfile.
- `qrcode` / Pillow are imported only when a 2FA QR code is generated and
  `jsonschema` on the first payload validation (not at app import).
- CI: lint / format / mypy (cached) / architecture in a separate job parallel
  to a test matrix (3.11, 3.13; coverage on 3.12 with
  `COVERAGE_CORE=sysmon`) that runs `-n auto --dist loadfile`;
  `setup-uv@v10` (uv 0.12.24), `setup-python@v5`, `paths-filter@v3`.
- **Post-commit dispatch is off the request path.** `DbSession` /
  `Database(name)` / contract calls enqueue committed events to a per-process
  coalescer (publish in commit order, ONE batched mark-delivered UPDATE per
  database every <= 50 ms) instead of publishing and opening a second Unit of
  Work before the response. An in-process (memory) bus still receives events
  in line; `db_session()` still publishes and marks in line. At-least-once is
  unchanged (the relay delivers whatever the coalescer does not). Tests that
  assert `delivered_at` after a request `await drain_post_commit()`.
- **Pools**: `pool_pre_ping` (3 round trips per checkout) replaced by an
  idle-aware 1-round-trip ping; LIFO pools; `statement_timeout` /
  `idle_in_transaction_session_timeout` sent in the startup packet.
  `CONTRACT_DB_POOL_SIZE` / `_MAX_OVERFLOW` defaults 2 / 3 -> 5 / 5 (monolith
  compose app: 3 / 3).
- **Relay**: batched claim (`FOR UPDATE SKIP LOCKED`, per-batch token) and
  settle — 712 -> 6 round trips per batch of 50; no sleep after a full batch;
  the dead-letter sweep runs every 30 ticks.
- **Outbox indexes** (core migration `0005_outbox_partial_indexes`): full
  `ix_outbox_messages_pending` / `ix_outbox_messages_channel` replaced by
  partial `ix_outbox_messages_dead` / `ix_outbox_messages_delivered` (-33% WAL
  per insert + deliver).
- Module migrations drop duplicate indexes: tenancy `0003_tenancy`
  (`ix_tenancy_members_organization_id`), billing `0003_billing`
  (`ix_billing_credit_ledger_customer_id`).
- Tenant guard: no work on the ORM hot path when no `TenantScoped` model is
  mapped, and no loader criteria on statements that reach no tenant table.
- Billing: claims contributor 5 -> 2 statements, spend 5 -> 4, webhook mark 2
  -> 1, `BillingProduct.prices` no longer eager (`raise_on_sql`; the catalog
  loads it), an org billing context with a minimum role makes ONE membership
  contract call (was two).

- `sandloom-scaffold` / `sandloom new` generate the new forms: `define_module`
  `__init__.py`, 2-line `migrations/env.py`, tests on `client` /
  `user_headers` / `make_headers` / `db`; `sandloom new` projects load the plugin
  from pytest addopts and no longer get a root `conftest.py`; app modules get
  no `tests/conftest.py` (framework-tree modules get a one-line one).
- The example apps (linkly, helpdesk, projecthub) use the new forms; their
  bespoke conftests are gone (helpdesk keeps only its seed fixtures).
- The bundled tenancy and billing modules use the new forms: `register =
  define_module(__name__, ..., setup=_setup)` (registration surface pinned by
  a test) and conftests reduced to their domain fixtures on top of the
  harness; their `test-imports` allowlist entries are removed.
- The bundled `identity` module is declared with `define_module` (same
  routers in the same order, event schemas, critical claims contributor and
  2FA-key startup guard — pinned by `test_module_registration.py`). Its test
  suite runs on the shared harness (conftest 481 → 286 lines) and imports no
  kernel internals, so its `test-imports` allowlist entry is gone.
- `sandloom new` projects and the example apps set
  `filterwarnings = ["error::DeprecationWarning"]`; the framework's own suite
  errors on DeprecationWarnings attributed to `sandloom.*` code.

### Performance (contract runtime, internal RPC, event consumers, Celery)

Measured with deterministic counters (cachegrind instructions, Postgres /
Redis round trips); budgets pinned in `tests/perf_budgets/`.

- **Request-scoped read scope for local read contracts.** Every HTTP request
  opens a lazy `ContractReadScope` (`ContractReadScopeMiddleware`, wired by
  `install_service_rpc_routes`; `contract_read_scope()` for workers/scripts):
  local read-contract calls on one database share ONE contract-pool
  connection/transaction (READ COMMITTED, always rolled back, never the
  caller's transaction — a provider still never sees the caller's uncommitted
  writes, as over RPC), and identical read calls (contract, method, bound
  tenant, arguments) are memoised for the request; any command / legacy call
  (local or remote) clears the memo. The connection returns to the pool as soon
  as the request awaits anything else (`CONTRACT_READ_SCOPE_IDLE_MS=0`).
  A policy check (`get_role` + `has_role_at_least` + a repeat): contract-pool
  work 3 checkouts / 3 BEGIN / 3 statements / 3 ROLLBACK → 1 / 1 / 2 / 1;
  CPU per request −49%. Opt out: `CONTRACT_READ_SCOPE_ENABLED=false`
  (`CONTRACT_READ_SCOPE_MEMO=false` keeps sharing without the memo).
  Behaviour note: within one request an identical read returns the memoised
  value even if another transaction committed a change in between (a command
  made by this request always invalidates it).
- **Wire codec v2 + RPC codec negotiation.** Fully typed contract parameters /
  results (no `Any`, no ambiguous unions) cross the boundary as
  annotation-driven JSON-native values in pydantic-core
  (`sandloom.core.contract_wire.WirePlan`); immutable exact-type values skip the
  local round trip. Local `list[Item]`×100 call: 31.2M → 8.3M instructions
  (−73%); local UUID-pair call 315k → 182k. The describe document carries
  `contract.codecs`; a proxy sends typed arguments (`"codec": 2`) and accepts
  a typed result (`X-SANDLOOM-RPC-Accept-Codec: 2;<hash>`, answered with
  `X-SANDLOOM-RPC-Codec: 2`) only with a provider that advertises codec 2 — old
  and new peers interoperate both ways (codec 1 stays supported).
- **Thin internal RPC route.** `/_sandloom/rpc/*` are plain Starlette routes and an
  outermost `RpcFastPathMiddleware` serves them before the HTTP middleware
  stack and FastAPI dependency resolution (internal token, signed context,
  body cap, error envelope, request id and HTTP RED metrics are handled by the
  handler). RPC UUID-pair call through the full app: 2.53M → 0.91M
  instructions (−64%).
- **Streams consumer batching.** Consumers read `EVENT_STREAM_READ_COUNT`
  (default 64, was 16) entries per `XREADGROUP`; a batch's inbox dedupe is one
  `MGET`, its marks one pipeline and its acks one multi-id `XACK`: Redis round
  trips per 64-event batch 194 → 5 (3.0 → 0.08 per event). Failure handling is
  per message as before (a failed delivery is neither marked nor acked); marks
  / acks of a batch's successes are written after the batch, so a crash
  mid-batch redelivers them (at-least-once, as documented).
- **Event schema validation** goes through `sandloom.core.contracts.payload_validation`
  — jsonschema-rs when installed (pure-Python `jsonschema` fallback; same draft
  detection and format policy), compiled once per schema. The payload-size
  guard measures compact `orjson` bytes (the transport's encoding) instead of
  `json.dumps` with spaces / ASCII escapes, so the cap is slightly more
  permissive. Error messages of the Rust engine differ in wording. Preflight
  per event (5-field schema): 292k → 34k instructions.
- **Claims collection** runs independent contributors concurrently (issuer
  contributors first, in the issuer's session; same merge order and "first
  critical failure in registration order aborts" result; sequential when a
  test session is bound).
- Contract runtime: signatures / return hints cached; bound contract methods
  and proxy methods built once per instance.
- **Celery:** apps built by the driver and the worker default to
  `task_ignore_result=True` (opt out per task with `ignore_result=False`) and
  `worker_prefetch_multiplier=1`; `enqueue` sends with `ignore_result=True`
  (no per-task result subscription) on a small dedicated executor instead of
  `asyncio.to_thread`. Idempotent tasks should opt in to
  `acks_late=True, reject_on_worker_lost=True`.

### Added (performance)

- `sandloom-framework[fast]` extra: `redis[hiredis]` (C reply parser; consumer CPU
  per 64-event batch −15–20%) and `jsonschema-rs`. The production image
  installs it; the `dev` extra includes it.
- `CacheProvider.get_many` / `set_many` (features `get_many`, `set_many`;
  default fallbacks loop over `get` / `set`; Redis: `MGET` / one pipeline).
- `MessageTransport.ack_many` (Redis: one multi-id `XACK`),
  `ConsumerInbox.processed_many` / `mark_processed_many`.
- `BaseEventBus.publish_event(..., prevalidated=True)` is documented for the
  post-commit dispatch of already-preflighted UoW events too.

### Fixed (examples)

- helpdesk's ticket service no longer passes its session to
  `tenancy.membership.v1` contract methods (deprecated and ignored; a
  `TypeError` once the shim is removed).

### Fixed

- `test_uow_outbox` (and one `test_kernel_hardening` case) patched a dead
  module-global event bus and failed whenever an app had been built earlier
  in the same process (any API test first, or an xdist worker); they now bind
  the bus through the session / active-runtime seam like production.

- The Redis cache driver's default (and named-instance) client is now
  event-loop-aware: it is rebuilt when the running loop differs from the one
  it was created on (the stale client is closed best-effort), so a second
  loop in one process no longer fails with "Event loop is closed". Module
  conftests' `_reset_cache_client` workaround is obsolete.

### Reliability & performance — cache and auth hot paths

- **Bounded Redis cache client.** The `redis` cache driver's clients had no
  socket / connect timeout and an unbounded pool: a blackholed or hung Redis
  made every cache call await forever, so the fail-open / fail-closed
  branches of the rate limiter, token revocation, idempotency guard and login
  lockout never ran. Clients now carry `CACHE_SOCKET_TIMEOUT_SECONDS` (0.5),
  `CACHE_SOCKET_CONNECT_TIMEOUT_SECONDS` (0.5), TCP keepalive,
  `CACHE_HEALTH_CHECK_INTERVAL_SECONDS` (30), a BLOCKING pool capped at
  `CACHE_MAX_CONNECTIONS` (64, waiting `CACHE_POOL_TIMEOUT_SECONDS` = 1.0) and
  a connection-error-only retry (`CACHE_RETRY_ATTEMPTS` = 1; timeouts are
  never retried). The default event-bus transport gets a sibling client
  without the read timeout (`get_default_transport_client`) — blocking
  `XREADGROUP` / pub-sub reads legitimately wait longer.
- **argon2 on a bounded pool.** Password hash/verify ran on the loop's
  default executor (`min(32, cpus + 4)` threads, ~64 MiB each): 32 concurrent
  logins peaked at 958 MiB RSS on a 10-CPU host. They now run on a dedicated
  pool of `PASSWORD_HASH_CONCURRENCY` threads (default `min(4, CPUs)`, cgroup
  aware) — 317 MiB for the same burst. `sandloom.core.di.run_password_hashing`.
- **passlib removed** (unmaintained; `crypt` DeprecationWarning on 3.11+).
  `sandloom.core.security` and identity's `AuthService` use argon2-cffi's
  `PasswordHasher` with the exact parameters passlib produced
  (`$argon2id$v=19$m=65536,t=3,p=4`, 16-byte salt, 32-byte digest): every
  stored hash verifies unchanged and does not need a rehash
  (`password_needs_rehash` / `AuthService.needs_rehash`). `passlib` /
  `types-passlib` are gone from the dependencies and the `sandloom new` wheel.
  `AuthService.pwd_context` is replaced by `AuthService.password_hasher`.
- **Fused cache operations** on `CacheProvider`, each with a portable default
  composed from the core ops (so every driver supports them) and a
  one-round-trip Redis implementation (features `incr_window`, `incr_many`,
  `set_nx_get`): the rate limiter's INCR+EXPIRE+GET-previous-window is one
  `EVALSHA` (2 → 1 round trips per limited request); the idempotency reserve
  is one `SET … NX GET` (Redis ≥ 7; degrades to SET NX + GET) — an idempotent
  first request costs 2 Redis commands instead of 3; a failed login bumps both
  lockout counters in one script. All Lua scripts now run via `EVALSHA`
  (script body sent once; `NOSCRIPT` reloads).
- **JWT verify** skips parsing the unverified header when no
  `JWT_PREVIOUS_SECRETS` are configured (the key is the current secret
  whatever the `kid`).
- **`scrub_text`** no longer rescans every position of long identifiers
  (lookbehind-anchored key + substring prefilters; output proven identical on
  a generated corpus): −58% instructions on a clean 80-char message,
  9.65 M → 79 k (~120x) on a 2 KB traceback.
- **identity migration `0003_identity`** drops the unselective boolean index
  `ix_refresh_tokens_is_revoked`: no query uses it (every `is_revoked`
  predicate is paired with an indexed `id` / `token` / `family_id` /
  `user_id`; the cleanup filters on `revoked_at`), it only cost an index
  write on every token mint and revocation. Run `sandloom-migrate upgrade-all`.
- **Login does 2 fewer Postgres statements** (9 → 7): the unused
  `selectinload(User.user_roles)` is gone and identity's claims contributor
  resolves roles + permissions in one LEFT JOIN.
- **Revocation freshness policy** (`sandloom.core.auth_freshness`, re-exported by
  `sandloom.core.di`). Revocation stays strict by default (every request reads the
  mark). A GET/HEAD route may declare
  `Depends(revocation_freshness(max_staleness_s=N))`, `0 < N <= 5`: a
  per-process copy of the mark (or its absence) at most N s old answers;
  `revoke_user_tokens` clears the revoking process at once and broadcasts on
  the Redis pub/sub channel `sandloom:auth:revocations`, other processes drop their
  copy on receipt, and a lost broadcast delays a revocation by at most N s.
  `create_app` refuses a budget on any other method (`RevocationPolicyError`);
  `strict_revocation()` (used by identity, tenancy and billing routers) and
  `AUTH_REVOCATION_STRICT_PATH_PREFIXES` make routes always strict (a budget
  there is ignored, logged). This replaces the global
  `AUTH_REVOCATION_LOCAL_TTL_SECONDS` knob of this release cycle (up to 300 s,
  every route), which is gone — the variable is now ignored (strict).
- **Emergency user block**: `block_user(user_id, reason=, actor_id=)` /
  `unblock_user(...)` (`sandloom.core.di`) write / remove
  `sandloom:auth:blocked:{user_id}` (no TTL), audited `auth.user.blocked` /
  `auth.user.unblocked` (`record_audit(required=True)`, so they must run in a
  UoW; a cache outage raises `BlockUnavailableError`, 503). The block mark is
  read live on EVERY authenticated request, whatever the route's budget
  (`401 "Account blocked"`); on a strict route it shares the revocation
  mark's round trip (`MGET`). Its cache outage follows
  `AUTH_REVOCATION_FAIL_CLOSED`. Issuers refuse a blocked user with a live
  check before any side effect — identity's password / 2FA login, SSO and
  SSO-2FA completion and the refresh exchange (`ensure_user_not_blocked`,
  `sandloom.core.di`). On commit the block also revokes the user's access tokens
  and publishes `core.auth.user_blocked.v1`; identity's new durable consumer
  `sessions@user_blocked` revokes every refresh token (works across the
  split: block from any service).
- Performance-budget tests (`tests/perf_budgets/`) pin the round trips:
  authenticated request = 1 Redis command (an `MGET` of the revocation and
  block marks; a single `GET` of the block mark on a budgeted route whose
  local copy is fresh), + 1 for a rate-limited route, idempotent first request ≤ 2 (+ auth), password login
  ≤ 3 Redis commands (+ 1 rate-limited) and ≤ 7 SQL statements.

## [0.4.0] — 2026-10-08

The split-deployment release: "one codebase, monolith or microservices by
configuration" is now verified for every module subset (the split conformance
matrix) and the review findings of that promise are fixed. Upgrade notes are
given with each breaking change.

### Breaking changes

**Contracts: identical semantics locally and over RPC**

- **A contract call is observably identical locally and over RPC.**
  Upgrade notes:
  - `register_service` now validates the provider: every PUBLIC member must be
    a `@contract_method` (or a deprecated legacy session-taking coroutine) —
    make helpers/state private (`_name`) — and every parameter and the return
    must be annotated with a contract wire type (`sandloom.core.contract_wire`:
    JSON scalars, `None`, `UUID`, `datetime`/`date`, `Decimal`, `Enum`,
    `Literal`, pydantic models, containers/unions of those, `Any`); `*args` /
    `**kwargs` are rejected. Violations raise `ContractTypeError` at
    registration (module load fails) instead of a remote `404`.
  - Local calls go through the same codec as RPC: arguments are bound with
    Python's rules and validated/coerced against the annotations, results are
    decoded against the return annotation (local callers now get exactly the
    types a remote caller gets; tuples/sets/Decimal/Enum/models survive RPC).
    A binding/validation failure is `ContractArgumentError` (422, a
    `TypeError`) on both paths, including unknown kwargs remotely.
  - `ContractProvider` (what `core.get_service` returns locally) exposes ONLY
    the contract's methods; private / non-contract attributes raise
    `AttributeError`.
  - A provider `HTTPException` / `http_status` exception now reaches a LOCAL
    caller as `ContractCallError` (an `HTTPException` subclass with the same
    status, JSON-encoded detail, headers and `code`) — exactly what the RPC
    client raises. `ContractIdempotencyKeyMissing` / `…Conflict` /
    `ContractCallInProgress` / `ContractIdempotencyUnavailable` are
    `ContractCallError` subclasses (still `ValueError` / `RuntimeError`).
  - Over RPC a domain `401`/`403` keeps its status (it was turned into a `503`
    "not authorized"); headers such as `Retry-After` are preserved; an unknown
    service/method at the provider is `501 ServiceUnavailableInDeployment`
    (it was a plain `404`); only transport/trust failures and provider crashes
    are `503 RemoteServiceUnavailable` (now with a `code`).
  - RPC keeps no idempotency record for reads, and none of its own for
    decorated commands (the contract runtime's dedupe, identical locally and
    remotely, covers them; TTL `CONTRACT_COMMAND_DEDUPE_TTL_SECONDS`, ≤ 7 days;
    results over 256 KiB are stored as a non-replayable marker →
    `ContractResultNotReplayable` 409 on a repeat). The proxy no longer invents
    a per-call idempotency key: legacy session-taking methods now really
    require an explicit `rpc_idempotency_key(...)` over RPC, and calls in one
    such block are keyed per (key, method, arguments) instead of colliding.
  - The proxy sends no signed context when there is neither a tenant nor a
    caller key, and a provider without `INTERNAL_API_TOKEN` in open-dev mode
    accepts an unsigned tenant-less context (every dev-mode RPC used to 503).

- **Adding an enum value is a breaking schema change.**
  `classify_schema_change` (schema registry, module-load preflight, contract
  diff) now reports added enum values as breaking, like removed ones: a
  consumer deployed in another service with the old schema rejects or
  mishandles the new value. *Upgrade:* publish the new shape as `.vN+1` and
  dual-publish (`publish_event_versions`) until every consumer moved.

**Eventing (split deployments)**

- **Consumer groups are namespaced by module: `<module>:<name>`.** Equally
  named consumers of two modules — or one module deployed in two services —
  used to share ONE Streams group and split each other's events (and, with
  their inboxes in different databases, double-apply after `XAUTOCLAIM`). The
  exactly-once inbox key follows the group. *Upgrade:* the new group is created
  at the old bare-name group's last-delivered position (no history replay);
  drain entries still pending in the old group (pin `group="<name>"`), then
  `XGROUP DESTROY` it. Consumers on a bare facade (tests/scripts) keep `name`.
- **Startup fails** on two consumers of one process resolving to the same
  group, and on a group already owned by another module / physical database
  (`sandloom:group-owner:<stream>:<group>`). After deliberately moving a module to
  another database: drain, then `sandloom streams release-group`.
- **Streams are trimmed**: `EVENT_STREAM_RETENTION_SECONDS` (default 7 days,
  `XTRIM MINID ~`) and optional `EVENT_STREAM_MAXLEN` (`MAXLEN ~`).
- **DLQ replay targets the dead-lettering group only** (other groups ack-skip
  the replayed entry); `sandloom streams dlq-replay --group`.
- **`sandloom projection rebuild` no longer enters the ASGI lifespan** (it joined
  live consumer groups and, in prod, started the relay); it runs the startup
  tasks only. Run it as a job after the source services are up.
- Post-commit dispatch publishes one unit of work's events sequentially in
  emission order (stops at the first failure; the relay delivers the rest).

**Access facts, billing tenant resolution, token revocation**

- **Access facts are split-safe.** Registering a fact exposes the owner's
  `<owner>.facts.v1` contract (`describe()` with a declarative `ClaimRule`,
  `evaluate()` for live answers). `Entitled(...)` / `Subscribed()` in a process
  without the owner resolve the fact through the bound contract (cached 300 s)
  and decide exactly like the monolith — previously `500 fact_unregistered`.
  An unregistered/unbound fact is now indeterminate `501` (was `500`); a bound
  but unreachable owner is `503`. `AccessFact(claim_rule=...)` is the new
  declarative interpretation (`claim_interpret` still works locally, but such
  a fact is offered to other processes without claim mode); billing's
  `subscription.active` uses it, so `shared` no longer duplicates billing's
  `past_due` grace rule (with no subscription owner deployed, `Subscribed()`
  accepts only `active`/`trialing`).
- `Subscribed()` honours provenance: when the token's authoritative
  provenance shows billing did not contribute (e.g. `claims_sources_failed`),
  it escalates to billing's live answer instead of denying 402 for the token's
  lifetime (indeterminate 503 without a live path).
- Billing's tenant resolution no longer falls back SILENTLY to the personal
  tenant when `tenancy.membership.v1` is neither local nor bound but the token
  shows tenancy is deployed (`tenant_ids`/`tenant_id`/`org_id` claim or
  `tenancy` provenance): it answers `501`. An explicit `org_id` without the
  contract is now `501` (was `404`). Personal-only deployments (no tenant
  claims, no tenancy provenance) keep resolving the personal tenant.
- Token-revocation marks no longer expire with the WRITER's
  `ACCESS_TOKEN_EXPIRE_MINUTES`: they live `AUTH_REVOCATION_MARK_TTL_SECONDS`
  (new; default `max(access TTL + 120s, 24h)`), so in a split deployment a
  mark written by tenancy cannot expire before tokens minted by identity.

**Split deployment (probes, modules, bindings)**

- **Remote peers no longer affect `/health`, and affect `/ready` only when
  opted in.** `SERVICE_BINDINGS` entries are probed for readiness only with
  `"required": true` (previously every binding was "required" unless
  `"required": false`, and the probe ran in `/health` too — one stopped
  service made all its consumers unhealthy and not-ready). Upgrade: add
  `"required": true` to the bindings a service truly cannot serve without.
  Probes are concurrent, capped by `SERVICE_PROBE_TIMEOUT_SECONDS` (default
  1 s) and use the binding's own `internal_token`; `/diagnostics/services`
  reports every binding's reachability.
- **Modules listed explicitly in `SANDLOOM_MODULES` are required by default**
  (when `MODULE_REQUIRED` is empty): an import failure aborts startup.
  Upgrade: set `MODULE_REQUIRED` to the subset you need, or
  `MODULE_REQUIRE_LISTED=false` for the old behaviour. `/ready` is 503
  whenever modules were requested but none loaded.
- **`SERVICE_BINDINGS` is validated at startup**: unknown keys, non-`http(s)`
  URLs, bad `timeout_seconds` / `required` / `critical` values, and bindings
  with no internal token (global or per binding, outside the dev open-endpoint
  opt-in) are configuration errors.
- **`ModuleDescriptor.consumes`** (`ContractRequirement(name, required=,
  reason=)`): the loader checks at startup that every consumed contract is
  provided locally or bound in `SERVICE_BINDINGS` — a missing required one
  aborts startup (`ContractBindingError`), a missing optional one warns; the
  result is in `/diagnostics/core` (`modules.consumes`). Billing declares
  `tenancy.membership.v1` (optional).

**Deploy profiles**

- The microservices compose binds exactly each service's consumed contracts
  (identity binds only the claims contracts it collects, tenancy binds
  nothing, billing binds `tenancy.membership.v1`); a module added to a service
  must declare and bind what it calls.
- Postgres `max_connections` is set explicitly to 150 in both profiles; the
  contract pool is `CONTRACT_DB_POOL_SIZE=1` / `CONTRACT_DB_MAX_OVERFLOW=2`
  and beat runs with 1 + 0 pools (the stock defaults exhausted
  `max_connections` 100 at peak). Raising concurrency or pools means raising
  `max_connections` too (deploy/README "Sizing", pinned by
  `test_deploy_profiles`).
- The gateway 404s every unrouted path and no longer 301-redirects
  `/api/v1/billing`.

### Added

- **Split conformance matrix** (`tests/split_conformance`, marker
  `split_conformance`, part of the default suite and required in CI): boots
  every non-empty subset of identity/tenancy/billing as real processes —
  bound to a peer via `SERVICE_BINDINGS` and alone — and requires the bound
  variant to answer a request script (auth, orgs, members, invitations,
  billing, revocation, and `OrgRole` / `SubscriptionActive` / `Credits` /
  `Entitled` / `Subscribed` gates) identically to the monolith, the unbound
  one identically or with an explicit 404/501/503.
- `SANDLOOM_SERVICE_NAME` is set for every long-running process of both compose
  profiles.
- Eventing: consumer `start_from` (`earliest` | `latest` | timestamp) and
  `group=` pin on `register_event_consumer` / `ProjectionConsumerDescriptor`;
  opt-in `bind_tenant_from="tenant_id"` binds the payload tenant for the
  handler; `SANDLOOM_SERVICE_NAME` labels consumer ids / diagnostics;
  `EVENT_STREAM_PREFIX` namespaces every Streams key; per-group lag / pending
  (`sandloom_streams_group_lag`, `sandloom_streams_group_pending`, `/diagnostics/consumers`
  fields `group`, `module`, `service`, `lag`, `pending`); a Redis subscription
  inventory with `sandloom streams consumers` / `sandloom streams groups`; a publish-side
  warning + counters when no live consumer reads a channel or a sibling
  version starves; `publish_event_versions` (from `sandloom.core.di`) for v1 → v2
  dual-publishing.
- Framework worker sizing: `worker_concurrency` from `WORKER_CONCURRENCY` or
  the container CPU quota (capped at 2) instead of Celery's host-core default;
  `WORKER_MAX_MEMORY_PER_CHILD` / `WORKER_MAX_TASKS_PER_CHILD`; a heartbeat
  file + `python -m sandloom.core.worker healthcheck` liveness check.
- Deploy profiles: one named image (`SANDLOOM_IMAGE`), worker healthchecks and
  512 MiB limits, persistent `noeviction` Redis in the monolith too, shared
  auth/notifier/past-due settings in the common env anchor, parametrized
  gateway port / subnet / IP; the nginx gateway re-resolves services via
  Docker DNS, fails fast (2 s connect timeout), caps bodies at 50 MiB like the
  app, no longer 301-redirects `/api/v1/billing` and 404s every unrouted path.
  The smoke test adds a worker-task check and a peer-down scenario.
- Contract wire codec `sandloom.core.contract_wire` and the RPC describe document
  (`GET /_sandloom/rpc/{service}` → `contract: {hash, methods}`; responses carry
  `X-SANDLOOM-Contract-Hash`, the proxy re-describes on change).
- Contract conformance harness `sandloom.core.contract_testing`
  (`assert_contract_conformance`: local vs in-process RPC); applied to every
  shipped contract.
- Dedicated contract DB pool per database instance (`CONTRACT_DB_POOL_SIZE`,
  `CONTRACT_DB_MAX_OVERFLOW`) with `lock_timeout`
  (`CONTRACT_DB_LOCK_TIMEOUT_MS`): an in-process contract call / claims
  contributor no longer starves the request pool (a request pool of 1 used to
  deadlock until the pool timeout).

### Fixed

- Projecthub taskboard: a project update racing a task insert no longer
  strands stale project fields (local `taskboard_project_snapshot` serialises
  both writers; rebuild re-fans project fields). Docs: CONTRACTS.md no longer
  calls new enum values non-breaking for cross-service consumers; event
  ordering (none, even within a channel) is documented.
- `register_live_adapter` is documented as consumer-side configuration and
  warns when a provider module registers an adapter for its own contract.

## [0.3.0] — 2026-10-08

The security / correctness hardening release (review findings). Upgrade notes
are given with each breaking change.

### Breaking changes

**Kernel and contracts**

- **`create_app` moved into the kernel** (`sandloom.core.app_factory`, shipped in
  `sandloom-framework`). `sandloom/main.py` is only the batteries composition root; an
  `sandloom new` app builds on the kernel factory. Workers, migrations and the ops
  CLIs boot the composition root named by `SANDLOOM_COMPOSITION_ROOT` (default
  `sandloom.main`; `sandloom new` apps use `<app>.asgi`).
- **Contract methods no longer take the caller's session.** Every
  service-contract call (local or RPC) runs in the PROVIDER's own Unit of Work
  on its own database (`@contract_method` + `contract_session()`); a caller
  that still passes a session gets a `DeprecationWarning` and it is ignored.
  Commands (`@contract_method(command=True, idempotency_key=...)`) are not
  atomic with the caller's transaction (saga).
- **Command contracts are deduplicated by the framework, fail-closed.** The
  runtime records `(contract, method, tenant, idempotency key) -> (args
  digest, result)`: a repeat replays the stored result, the same key with
  other arguments raises `ContractIdempotencyConflict` (409), a concurrent
  repeat `ContractCallInProgress` (503) and an unavailable idempotency store
  `ContractIdempotencyUnavailable` (503) — a command never runs without the
  store. RPC-level dedupe of commands is fail-closed too (it failed open).
- **Legacy undecorated session-taking contract methods** are treated as
  commands (with a `DeprecationWarning`) and now REQUIRE an idempotency key
  when invoked over internal RPC (`422` without one). **They will be removed in
  the next minor release** — decorate them with `@contract_method`.
- **Internal RPC error mapping.** Only a failed method lookup is `404` and only
  argument binding/validation is `422`; an `AttributeError` / `ValueError`
  raised inside a provider is now a provider error (`500`), and exceptions with
  the `http_status` protocol keep their status.
- **Tokens require `iat`** (and `exp`); access tokens must carry
  `token_type: "access"` everywhere — including the idempotency principal and
  tenant identity (one bearer parser: `sandloom.core.security.bearer_claims`).
- **Token revocation after commit**: use
  `sandloom.core.di.revoke_user_tokens_on_commit(user_id, reason=...)`; the
  revocation mark is written atomically (CAS) and never moves backwards.
- **`sandloom check` gained the `kernel-handles` rule** (`core.event_bus`,
  `core.infra`, `core.service_registry`, `app.state.core` from module code).
  Applications that reached kernel handles now fail the gate.
- **`sandloom.core.module_api._contract_target`** carries the contract name (only
  relevant to code that set this private context variable).

**Production configuration** (startup fails otherwise)

- `TWOFA_ENCRYPTION_KEY` is required wherever identity is loaded (no
  `JWT_SECRET` fallback in prod).
- `BILLING_PROVIDER` must be chosen explicitly; the fake PSP is refused in
  prod unless `BILLING_ALLOW_FAKE_PSP_IN_PROD=true` (demos only); `stripe`
  requires `STRIPE_SECRET_KEY` + `STRIPE_WEBHOOK_SECRET`.
- `INTERNAL_API_TOKEN` is required for split deployments: it authenticates
  internal RPC (signed caller context) and unlocks the internal endpoints.

**Identity**

- `POST /auth/register` always answers **`202`** with the same body (no
  account enumeration); password accounts sign in only after email
  verification (`403` before).
- 2FA management endpoints (`/auth/2fa/init`, `/enable`, `/disable`,
  `/backup-codes/regenerate`) require **`current_password`** (password-less
  accounts: an access token issued in the last 300 s).
- **SSO flow**: `/redirect` returns `{auth_url, state, binding}` and sets the
  `sandloom_sso_binding` cookie; the callback must present the binding (cookie or
  `X-SSO-Binding`), uses PKCE / OIDC nonce, and a 2FA account receives an MFA
  challenge to finish with `POST /auth/sso/mfa`. An email auto-link to a 2FA
  account is written only after the second factor; a mis-bound callback no
  longer consumes the state.
- **Refresh rotation grace window**: replaying a token rotated at most 10 s ago
  (or losing a concurrent refresh) while the family has a live successor
  answers **`409`** ("retry with the new token") instead of revoking the
  family; beyond the window reuse still revokes the family (`401`).
- **Lockout keyed per (account, client IP)** with a soft per-account delay
  across IPs (from 20 failures, up to 5 s per attempt) — a third party can no
  longer lock an account out. `lockout.ensure_not_locked` /
  `register_failure` / `reset_failures` take an optional `client_ip`.

**Tenancy**

- `PATCH /api/v1/orgs/{id}` no longer accepts `is_active` (`422`);
  deactivation is the owner-only delete.
- Accepting an invitation requires the token's `email` to match **and**
  `email_verified: true`.
- Only the **owner** may invite with `role: "admin"` (`403` for admins).

**Billing**

- The PSP client is no longer a service contract: **`billing.psp.v1` was
  removed** (use billing's own endpoints; tests use `install_psp_client`).
- Subscription / credits gates deny with **`402`** (payment required).
- `billing.credits.v1.spend`: an `"organization"` spend must match the bound
  tenant (`403`); personal (`"user"`) spends are not checked against it.
- Billing services raise domain errors (`sandloom.billing.exceptions`:
  `InsufficientCreditsError` 402, `CreditOperationConflictError` 409,
  `BillingTenantMismatchError` 403) instead of `HTTPException`; the HTTP
  statuses are unchanged and the contract still raises `HTTPException`.
  `CreditsService.get_balance` was removed (use the contract's `get_balance` /
  `EntitlementsService.get_credit_balance`).
- Credit-pack checkout webhooks require `metadata.customer_id` and an
  `amount_total` + `currency` equal to the catalog price; otherwise the event
  is journaled `failed` and nothing is granted.

### Added

- `sandloom check` — the framework's architecture analyzers as a CLI for apps.
- `sandloom new` emits per-module migration chains, worker/beat, CI and `sandloom check`;
  `sandloom-migrate revision <module>` for per-module chains.
- Framework Celery worker entrypoint (`sandloom.core.worker`, `run_async`).
- Signed RPC caller context (tenant + idempotency key) and idempotent RPC.
- Opt-in PostgreSQL row-level security (`tenant_rls` database feature).
- JWT key rotation (`JWT_KID`, `JWT_PREVIOUS_SECRETS`) and framework-wide token
  revocation (`revoke_user_tokens`, `revoke_user_tokens_on_commit`).
- `sandloom.core.testing.InMemoryCache` — a full `CacheProvider` (incl. `cas`) for
  unit tests.
- Optional PSP capability `retrieve_subscription` (Stripe + fake): webhook
  same-second ties apply the PSP's current subscription state.
- Two-process split-deployment e2e (`tests/e2e`); with
  `SANDLOOM_E2E_REQUIRED=1` (CI) missing infrastructure fails instead of skipping.
  CI also smoke-tests the microservices compose profile through the gateway
  (`deploy/smoke/microservices-smoke.sh`).

### Fixed

- Many security fixes across identity (SSO takeover/login CSRF/2FA bypass,
  TOTP replay, refresh reuse detection, single-use reset links), tenancy
  (org lifecycle, invitations) and billing (fail-closed webhooks, monotonic
  subscription events, catalog-based credit grants); fail-closed tenant
  isolation and internal endpoints; CAS-guarded idempotency transitions;
  durable event consumers with supervision and DLQ tooling.
