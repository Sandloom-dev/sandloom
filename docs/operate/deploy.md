---
title: Deploy an application
description: Run a Sandloom application in production with its generated monolith profile - required variables, preflight, background work, the image and the hardening checklist.
type: how-to
---

# Deploy an application

`sandloom new` generates a production profile, `deploy/docker-compose.yml`, and a
`Dockerfile`. The profile runs every module in one process with one PostgreSQL
database and one Redis. To run modules as separate services, deploy this way
first and then [split the application](split-into-services.md).

## Configure production

Use a production env file outside the repository. Don't reuse the development
`.env`. Generate each secret separately, for example with `openssl rand -hex 32`.
The profile sets `ENVIRONMENT=prod`, so a missing, short or placeholder secret
stops the process at startup.

| Variable | Needed | Notes |
| --- | --- | --- |
| `JWT_SECRET` | always | signs access tokens |
| `INTERNAL_API_TOKEN` | always | unlocks `/diagnostics`, `/contracts`, `/metrics` and `/health` details; it never authenticates calls between services |
| `TWOFA_ENCRYPTION_KEY` | with identity | encrypts TOTP secrets at rest |
| `NOTIFIER_BACKEND`, `INFRA` (`notification` instance) | with identity or tenancy | `smtp`, with the `host` and `from_addr` options on the instance: both modules require an email notifier, and the default `log` driver delivers no mail, so production refuses to start on it |
| `BILLING_PROVIDER` | with billing | `stripe`, with `STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET` |

**Choose how requests get a tenant.** A profile generated with the tenancy
battery uses multi-tenant mode. For an app without it (including an app with
only identity), set `TENANCY_MODE=single` and `SINGLE_TENANT_ID=<uuid>` in the
production env file.
Generate the UUID once (for example with `uuidgen`) and keep it across deploys:
it identifies the tenant that owns the application's rows. For an existing
deployment, retain its UUID rather than generating a new one. Use
`TENANCY_MODE=multi` only if a module grants tenant IDs. Without such a module,
a login alone does not give a tenant-scoped route a tenant.

If a profile without the tenancy battery predates these settings, add them
under its shared `x-app-env` map so Compose forwards them to the containers:

```yaml
  TENANCY_MODE: ${TENANCY_MODE:?set TENANCY_MODE}
  SINGLE_TENANT_ID:
```

**Configure the Redis-backed profile before the first migration.** In
`x-app-env`, set `SANDLOOM_SERVICE_NAME` to a stable service name shared by
its replicas. Give the worker and beat distinct names in their environment
maps. In the existing `INFRA` map, set `atomic_store.security.driver` to
`redis` and its `url` to a dedicated, durable Redis that does not evict keys.
A URL without an explicit driver does not satisfy the production check. See
[Security-critical stores](../advanced/security-model.md#security-critical-vs-best-effort-cache).

For SMTP, add the `notification` instance to the existing `INFRA` map in
`x-app-env`; keep the other driver instances. Set the selected backend and any
billing variables before starting the services. For a demo, the following
operating risks can be accepted explicitly.

For a demo without Stripe, set `BILLING_PROVIDER=fake` and add `billing.fake_psp_in_prod` to
`SANDLOOM_ACCEPTED_RISKS`. For a demo without a mail server, add `log_notifier_in_prod`.
The log driver then stands in for email and **no mail is delivered**. Each accepted
risk is logged at every start.

Keep real secrets in files rather than in the environment: see
[Secrets management](operator-reference.md#secrets-management).

## Start it

From the project root:

```bash
docker compose --env-file /path/to/production.env -f deploy/docker-compose.yml up --build
```

The `migrate` one-shot runs `sandloom migrate upgrade-all --apply` first. The
`app` (port 8000), `worker` and `beat` services start after it completes.

## Check it

```bash
docker compose --env-file /path/to/production.env -f deploy/docker-compose.yml exec worker sandloom doctor
```

`sandloom doctor` is a read-only preflight: configuration, modules, reachable
backends, migration heads, consumer lag, row-level security and sagas. It exits
`0` when everything is fine, `1` on warnings and `2` on failures. A fresh profile
exits `1` with one warning: the accepted `local_storage_in_prod` risk, explained below.
See
[Preflight](operator-reference.md#preflight-and-effective-configuration).

If the app has identity, sign in with a test account and call a tenant-scoped
route using its access token. This checks tenant binding as well as startup;
a green health probe alone doesn't exercise either login or tenant selection.

## Background work

The `worker` and `beat` services run the framework's task commands for any
application:

```bash
sandloom worker --loglevel=INFO
sandloom beat   --loglevel=INFO
```

Both boot your application (`SANDLOOM_COMPOSITION_ROOT`, set to
`<app>.asgi` in the profile) with the process's modules and imports the `tasks.py`
of each loaded module. Run **exactly one beat** per broker. See
[Background tasks](../modules/background/tasks.md).

## The image

The generated `Dockerfile` builds from `uv.lock` when it exists, runs as a non-root
user and serves with gunicorn and uvicorn workers. The worker count follows the
container's CPU quota; a non-empty `WEB_CONCURRENCY` overrides it, and the profile
sets it to 2. Keep
`workers × (DB_POOL_SIZE + DB_MAX_OVERFLOW)` under PostgreSQL's `max_connections`.

## Before real traffic

- Terminate TLS at the gateway or an upstream load balancer.
- Behind a proxy, set `TRUST_PROXY_HEADERS=true` **and** `TRUSTED_PROXY_IPS` (the
  proxies' CIDRs). See
  [Security model](../advanced/security-model.md#transport-request-hardening).
- Probe `/health/simple` for liveness and `/ready` for readiness. `/health` and
  `/ready` answer `503` when degraded, so using either as a liveness probe restarts
  the process during a database outage.
- Scrape `/metrics` with `METRICS_TOKEN`, which must differ from
  `INTERNAL_API_TOKEN`. Public callers of `/health` and `/ready` see statuses only;
  details require `X-Internal-Token`.
- Use managed or replicated PostgreSQL with a tested backup: the profile's
  `postgres_data` volume is not a backup policy. See
  [Backups](operator-reference.md#backups-restore).
- Choose how email is sent. The default `log` driver only writes messages to the log,
  so sign-up and password-reset emails from identity don't reach anyone. Identity and
  tenancy require email. A production stack on `log` refuses to start until you set
  `NOTIFIER_BACKEND=smtp` and a `notification` instance in `INFRA`, or accept `log_notifier_in_prod` for a demo. See
  [Notifications](../infrastructure/notifications.md).
- Choose where files live. The default object store is a local volume on one host, which
  is what the `local_storage_in_prod` risk accepts. See
  [Object store](../infrastructure/object-store.md).
- Run a shared multi-tenant product with
  `PRODUCTION_PROFILE=multi_tenant_strict`: row-level security on every tenant table,
  fail-closed revocation and a separate non-evicting security Redis. See
  [Production profile](../advanced/security-model.md#production-profile-the-multi-tenant-trust-model-as-a-contract).

## The framework's own profiles

The framework repository has its own `deploy/compose/monolith.yml` and
`microservices.yml`, with the standard modules. Every variable and sizing rule is in
[`deploy/README.md`](https://github.com/Sandloom-dev/sandloom/blob/main/deploy/README.md).
