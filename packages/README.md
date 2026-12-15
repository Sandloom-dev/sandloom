# Sandloom distributions (ADR-0001)

This directory defines the nine publishable distributions Sandloom ships, per
[ADR-0001](../docs/adr/0001-framework-distribution.md): the framework,
`sandloom`, the standard composition root, `sandloom-standard`
([ADR-0012](../docs/adr/0012-kernel-boundary.md) decision 3), and four
ecosystem module packages built the way a third party ships a module. The optional driver distributions are `sandloom-s3` (the S3-compatible object store), `sandloom-redis` (the Redis `atomic_store`, `lease`, `broadcast` and `cache` drivers and the Streams `eventbus` driver) and `sandloom-celery` (the Celery `taskqueue` driver). The source of truth stays in the monorepo tree (`src/sandloom`,
`src/sandloom_identity`, `src/sandloom_tenancy`, `src/sandloom_billing`,
`src/sandloom_admin`); each
package here builds a wheel and a self-contained source archive through the
[shared Hatchling build hook](../tools/packaging/package_build.py), so **no
source file moves** for packaging and the path-coupled tooling (architecture
checks, Alembic `env.py`, docker mounts, documentation imports) is undisturbed.

## Distributions

| distribution | import package | depends on | extras | entry points |
| --- | --- | --- | --- | --- |
| `sandloom` | `sandloom`: the kernel (`sandloom.core`), the public SDK (`sandloom.sdk`), framework DTOs, guards and authz (`sandloom.shared`), the CLI and the lean composition root `sandloom.main` | third-party ranges only | `redis`, `celery`, `standard`, `fast`, `check`, `testing`, `sentry` | console script `sandloom` |
| `sandloom-standard` | `sandloom_standard`: the standard composition root `sandloom_standard.main` (source in `packages/sandloom-standard/src/`) | `sandloom>=0.7.0a19,<0.8` | none | none (composes modules, registers none) |
| `sandloom-identity` | `sandloom_identity` (users, JWT, RBAC, 2FA, SSO) | `sandloom>=0.7.0a19,<0.8`, pyotp, authlib, qrcode, pillow, itsdangerous, email-validator | none | `sandloom.modules`: `identity = "sandloom_identity"` |
| `sandloom-tenancy` | `sandloom_tenancy` (organizations, membership, invitations) | `sandloom>=0.7.0a19,<0.8`, email-validator | none | `sandloom.modules`: `tenancy = "sandloom_tenancy"` |
| `sandloom-billing` | `sandloom_billing` (plans, subscriptions, credits, Stripe) | `sandloom>=0.7.0a19,<0.8` | none | `sandloom.modules`: `billing = "sandloom_billing"` |
| `sandloom-admin` | `sandloom_admin` (the prebuilt owner console, served at `/admin/`) | `sandloom>=0.7.0a19,<0.8` | none | `sandloom.modules`: `admin = "sandloom_admin"` |
| `sandloom-redis` | `sandloom_redis` (Redis `atomic_store`, `lease`, `broadcast` and `cache` drivers, the Streams `eventbus` driver) | `sandloom>=0.7.0a19,<0.8`, redis, pydantic, meteorjson | none | `sandloom.drivers`: `atomic_store.redis`, `lease.redis`, `broadcast.redis`, `cache.redis` (`sandloom_redis.<capability>:<Provider>`), `eventbus.streams` (`sandloom_redis.eventbus.driver:StreamsEventBusProvider`) |
| `sandloom-celery` | `sandloom_celery` (the Celery `taskqueue` driver, its worker and scheduler host and its broker probe) | `sandloom>=0.7.0a19,<0.8`, celery[redis], pydantic, meteorjson | none | `sandloom.drivers`: `taskqueue.celery = "sandloom_celery.taskqueue:CeleryTaskQueueProvider"` |
| `sandloom-s3` | `sandloom_s3` (S3-compatible object storage) | `sandloom>=0.7.0a19,<0.8`, boto3, botocore, anyio, pydantic | none | `sandloom.drivers`: `objectstore.s3 = "sandloom_s3:S3ObjectStore"` |

Extras of `sandloom`:

| extra | adds | for |
| --- | --- | --- |
| `postgres` | `asyncpg` (`>=0.32.0,<0.33`) | a `postgresql+asyncpg://` `DATABASE_URL`; without it the app refuses a PostgreSQL URL (SANDLOOM-B037) and runs on SQLite |
| `redis` | `sandloom-redis[hiredis]` (`>=0.7.0a14,<0.8`; the client and its parser come through it) | the Redis `atomic_store`, `lease`, `broadcast` and `cache` drivers and the Streams event bus |
| `celery` | `sandloom-celery` (`>=0.7.0a14,<0.8`; the Celery client comes through it) | the Celery task queue, its worker host and scheduler |
| `standard` | `sandloom[postgres,redis,celery]`, `sandloom-redis`, `sandloom-celery`, `sandloom-standard`, `sandloom-identity`, `sandloom-tenancy`, `sandloom-billing` (each `>=0.7.0a19,<0.8`) | the batteries-included set and its composition root <!-- sandloom-release --> |
| `admin` | `sandloom[postgres,redis]`, `sandloom-admin`, `sandloom-identity` | the admin console; deliberately not in `standard`, because an installed module joins `sandloom.main` and a console is a decision |
| `fast` | `jsonschema-rs` | an optional accelerator for payload validation; it installs no Redis client |
| `check` | `PyYAML` | `sandloom check` (reads YAML manifests) |
| `testing` | `pytest`, `pytest-asyncio`, `pytest-xdist` | the test kit (`sandloom.sdk.testing`, `sandloom test`) |
| `sentry` | `sentry-sdk` | error reporting; imported only when `SENTRY_DSN` is set |

What the layout means:

- **Modules register by entry point.** A module distribution declares one
  entry point in the `sandloom.modules` group. Its name is the module name
  (tables `identity_*`, migration chain `alembic_version_identity`, channels
  and contracts `identity.*`); its value is the import path.
  `sandloom_standard.main:app` (the standard root) and the lean
  `sandloom.main:app` compose every installed entry point when
  `SANDLOOM_MODULES` is unset, so `pip install "sandloom[standard]"` serves
  identity, tenancy and billing. The kernel names no module.
- **One composition root per deployment.** The image and the shipped compose
  profiles set `SANDLOOM_COMPOSITION_ROOT=sandloom_standard.main`, so the API,
  the worker, beat, `sandloom migrate` and the operator commands build the
  same composition (SANDLOOM-T014 checks a profile). `sandloom.main` stays the
  kernel's lean default: installed modules, nothing else. See
  [Modules](../docs/modules/index.md#module-packages).
- **Modules do not depend on each other.** Contract calls are bound at
  runtime. `sandloom.shared` ships whole inside `sandloom`: `UserContext` in
  `subject.py`, the generated contract DTOs (including `UserContact` and
  `MemberState`), stubs and event schemas of the standard modules (`contracts/`,
  `events/`), `authz/` and `guards/` — every process installs `sandloom`, so
  every caller imports them (SANDLOOM-C012). An app's own stubs and DTOs stay
  in `<app>.shared` (`CONTRACT_DTO_PACKAGES`).
- **Dependencies are ranges.** Every distribution states
  `>=tested,<next breaking release` (for a `0.x` project, the next minor);
  a narrower range (pydantic, FastAPI, Starlette, SQLAlchemy, aiohttp,
  asyncpg) carries its reason in a comment. Exact versions live only in
  `uv.lock`.
- **Versions are independent.** Each distribution versions on its own; the current
  published alpha is 0.7.0a19 and the module packages depend on `sandloom>=0.7.0a19,<0.8` <!-- sandloom-release -->
  ([versioning](../docs/contributing/versioning.md)).

## Editable development installs

The root contributor environment installs every distribution in editable
mode, except `sandloom-admin`: the framework's own composition stays the three
standard modules, and pytest finds the package through `pythonpath`. Each
distribution's `dev-mode-dirs` points at
`packages/editable/<distribution>/`, which holds one symlink to its import
package in `src/` (`packages/editable/sandloom-identity/sandloom_identity ->
src/sandloom_identity`), so an editable install exposes exactly that
distribution's package. `sandloom-standard` keeps its source in its own
`src/` (`packages/sandloom-standard/src/sandloom_standard`), outside the
repository's `src/` tree whose top-level packages are the kernel and the
business modules; its `dev-mode-dirs` is that directory.

## License files

All six projects declare `license = "Apache-2.0"` and
`license-files = ["LICENSE", "NOTICE"]` using PEP 639 metadata. Hatchling 1.27
or newer includes the local files in source archives and in each wheel's
`.dist-info/licenses/` directory.

The root `LICENSE` and `NOTICE` are canonical. Every package keeps regular
local copies so its source archive remains self-contained. The shared build
hook rejects copies that differ from the root; when changing notices, update
all six copies together. A wheel rebuilt from a standalone source archive
uses its included files and does not need the original repository. Public
source selection is documented in the
[source snapshot policy](../docs/contributing/source-export.md).

## Build & validate locally

Run from the repository root. Nothing here publishes packages:

```bash
# One distribution: sdist plus a wheel rebuilt from that sdist.
uv build packages/sandloom

# All six, the same script CI runs (.github/workflows/packages.yml).
uv run --locked --group packaging python tools/packaging/check_package_distributions.py

# Build and layering only (no network, no install).
uv run --locked --group packaging python tools/packaging/check_package_distributions.py --skip-install
```

The script:

1. builds each sdist and wheel (direct and rebuilt from the sdist: same
   runtime files) and checks the license metadata;
2. checks import layering across distributions
   ([`distribution_imports.py`](../tools/packaging/distribution_imports.py)):
   every import of a shipped module, function-local and lazy ones included,
   resolves to a module shipped by the same wheel or a dependency; no shipped
   module imports an unshipped first-party module; every third-party import is
   declared (any extra) or standard library;
3. installs `sandloom` alone in a clean environment and runs every CLI
   subcommand's `--help`, `sandloom docs <name>`, `sandloom new` and the RPC
   transport smoke from the installed wheel;
4. installs `sandloom[standard]` and composes `sandloom_standard.main:app` from the
   module entry points.

`tests/integration/test_package_distributions.py` wraps it as a slow test.

The canonical source is [Sandloom-dev/sandloom](https://github.com/Sandloom-dev/sandloom).
Install published packages from PyPI as shown in the
[quickstart](../docs/getting-started/index.md), or use a source checkout for
editable development installs.

## History

Until 2026-10-28 the framework shipped as eight distributions
(`sandloom-framework`, `sandloom-shared`, three module packages,
`sandloom-infra-redis`, `sandloom-infra-celery` and the `sandloom-platform`
composition root). They became the distributions listed above; see
[ADR-0001](../docs/adr/0001-framework-distribution.md) for the original design.
