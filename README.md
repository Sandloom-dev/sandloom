# Sandloom

**Python backend framework for AI-driven development.**

[![PyPI alpha](https://img.shields.io/badge/PyPI-0.7.0a19-d7bd91)](https://pypi.org/project/sandloom/0.7.0a19/)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab)](docs/getting-started/installation.md)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue)](LICENSE)
[![Known Vulnerabilities](https://snyk.io/test/github/Sandloom-dev/sandloom/badge.svg)](https://snyk.io/test/github/Sandloom-dev/sandloom)

## Keep shipping features. Keep architecture under control.

AI coding agents make implementing features faster. The harder part comes later:
changing one module without introducing hidden dependencies, breaking contracts
or losing control of data ownership.

Sandloom makes architectural boundaries executable. Developers and coding agents
build through a public Python SDK and generators, while automated checks detect
violations of the rules the framework enforces.

**Infrastructure-agnostic business modules** use capability interfaces instead
of vendor clients. Change infrastructure through configuration and compatible
drivers while keeping business logic. Start as a monolith and split into
services with the same modules. Add identity, organizations or billing as needed.

[Quickstart](#quickstart) · [See architecture checks](#see-architecture-checks-in-action) ·
[Documentation](docs/index.md) · [Examples](examples/README.md)

> **Alpha:** `0.7.0a19`. <!-- sandloom-release -->
> [Release notes](https://sandloom.dev/docs/changelog/) ·
> [Compatibility and stability](docs/contributing/versioning.md).

The standard composition ships in `sandloom-standard`. Install it with
`sandloom[standard]` and see [how to boot it](docs/operate/loader-configuration.md#explicit-list).
For existing deployments, see the [upgrade guide](docs/operate/upgrade.md).

## Why Sandloom

| When you need to… | Sandloom helps by… |
| --- | --- |
| Keep shipping features as the codebase grows | Enforcing module boundaries and detecting forbidden dependencies |
| Check compatibility when changing module interfaces | Checking typed, versioned contracts and event schemas |
| Give coding agents explicit architectural rules | Providing a public SDK, generated context and executable checks |
| Avoid rebuilding critical infrastructure for each feature | Providing transactions, outbox delivery, tenant isolation and deduplication |
| Change infrastructure without rewriting business modules | Separating capabilities from backend drivers and selecting providers through configuration |
| Split deployment as requirements change | Running the same business modules locally or across services through contracts |

### Who is Sandloom for?

Python backends with multiple business domains, evolving requirements and a long
development lifecycle—especially when coding agents regularly change features,
infrastructure may change, or modules may need independent deployment.
For a tiny API or one-off script, a lighter framework may be a better fit.

## Quickstart

You need **Python 3.11+** (3.12 recommended) and
[uv 0.13.4+](https://docs.astral.sh/uv/). To run the API, use **Docker with
Compose** for PostgreSQL and Redis, or [use servers you already run](docs/getting-started/index.md#quickstart).
To see what Sandloom checks without Docker or a database, try the
[architecture check](#see-architecture-checks-in-action) first.

Create a backend with one module from the alpha. This example uses
the framework without the optional identity, tenancy and billing packages:

<!-- readme:quickstart:start -->
```bash
uvx --from "sandloom==0.7.0a19" sandloom new myapp --no-batteries --module notes
cd myapp
uv sync
uv run sandloom generate
uv run sandloom dev up
uv run sandloom migrate upgrade-all --apply
uv run sandloom dev run
```
<!-- readme:quickstart:end -->

`sandloom new` also installs the app's packages and writes the Redis and
compose files of the stack. If it printed "Fix it and continue with:", run the
commands it lists: `uv sync`, then `uv run sandloom add stack`.

At a terminal, `uvx --from "sandloom==0.7.0a19" sandloom new` with no name asks
for the name, the modules and the coding agents, and can run the setup.
Scripts and coding agents pass `--yes`.

`dev up` chooses free ports and writes the PostgreSQL and Redis URLs into `.env`.
`dev run` prints the API address. In a second terminal, from `myapp/`, use that
address to get the list of notes (replace the example address if the port differs):

```bash
API_URL=http://127.0.0.1:8000
TOKEN=$(uv run sandloom dev token)
curl -fsS -H "Authorization: Bearer $TOKEN" "$API_URL/api/v1/notes/items"
```

On a fresh app the response is HTTP 200 with `[]`. The development token
authenticates the call; this app runs in [single-tenant mode](docs/modules/batteries/first-access-token.md#an-application-without-tenancy),
so the token doesn't need to name a tenant. The token is not accepted in production.
For signup, organizations and billing, use the [standard app quickstart](docs/getting-started/index.md).

### Make your first change

In another terminal, from `myapp/`, add a second module and run its tests and
architecture gates:

<!-- readme:workflow:start -->
```bash
uv run sandloom add module reports
uv run sandloom generate
uv run sandloom test reports
uv run sandloom migrate upgrade-all --apply
```
<!-- readme:workflow:end -->

The test command finishes with `sandloom test: OK`. You have added an isolated
module, checked it and applied its migration without editing the first module.
Try the [forbidden-import example](#see-architecture-checks-in-action) below to
see a boundary violation caught before it becomes a dependency in your app.

## Inspect the project before editing

From the generated application root:

```bash
uv run sandloom graph
uv run sandloom context notes
uv run sandloom explore
```

`graph` maps module purposes and declared connections; `context notes` lists
interfaces and owned file locations. Both default to compact text, with explicit
`--format json` for structured data. `explore` (experimental) generates and opens an offline
browser view of the same declared architecture, including processes and impact.
See [module maps](docs/ai/module-context.md) and the
[architecture explorer](docs/ai/architecture-graph.md).

## See architecture checks in action

You don't need a running API, PostgreSQL, Redis or Docker for this check.
If you haven't created the app, run the [quickstart](#quickstart) only through
`uv run sandloom generate`. If you haven't added the `reports` module, run
`uv run sandloom add module reports` from the generated project root.

From the generated project root (`myapp/`, containing `pyproject.toml`), create
`myapp/modules/reports/bad_import.py` with this deliberately invalid import.
The inner `myapp/` is the Python package; `notes` and `reports` were created above:

<!-- readme:boundary-import:start -->
```python
from myapp.modules.notes.services import create_item
```
<!-- readme:boundary-import:end -->

Run `uv run sandloom check`. Representative output:

<!-- readme:boundary-output:start -->
```text
sandloom check: 1 architecture violation(s)

  myapp/modules/reports/bad_import.py:1: error[SANDLOOM-C001 module-boundaries]: from myapp.modules.notes.services import ...
```
<!-- readme:boundary-output:end -->

The command exits with code 1. Cross-module work goes through
[contracts](docs/modules/between/contracts.md) or [events](docs/modules/between/events.md).
Remove the temporary file and check again:

<!-- readme:boundary-cleanup:start -->
```bash
rm myapp/modules/reports/bad_import.py
uv run sandloom check
```
<!-- readme:boundary-cleanup:end -->

```text
sandloom check: OK (2 module(s) under myapp.modules: notes, reports)
```

## What application code looks like

This use case comes from the [tutorial's tasks module](examples/tutorial/tasklist/modules/tasks).
Its model, schemas and event are defined alongside it; the complete application
and tests are in [examples/tutorial](examples/tutorial/README.md).

<!-- readme:example:start -->
```python
from uuid import UUID

from sandloom.sdk import db

from .events import ItemCreated
from .models.item import TasksItem
from .schemas import ItemIn, ItemOut


async def create_item(body: ItemIn, *, owner_id: UUID) -> ItemOut:
    item = TasksItem(title=body.title, owner_id=owner_id)
    db().add(item)
    await db().flush()
    await ItemCreated(item_id=item.id, tenant_id=item.tenant_id).publish()
    return ItemOut.model_validate(item)
```
<!-- readme:example:end -->

An authenticated [route](examples/tutorial/tasklist/modules/tasks/api.py) calls
this function inside a framework-owned unit. The row and event enter the same
database transaction; the outbox makes the event available for delivery after
commit. The model uses `TenantScoped` for the bound tenant. Application code
does not commit the session itself.

See [units of work](docs/modules/database/units.md),
[tenant isolation](docs/modules/database/multi-tenancy.md) and
[guarantees and their conditions](docs/advanced/guarantees.md).

## How Sandloom works

Each module owns its models, routes, migrations and tests. Typed contracts and
events connect modules; generated stubs and schema checks help you evolve their
interfaces. After changing a model, create its migration with
`sandloom migrate new <module> "<message>"`.

Generated apps include agent instructions. `sandloom docs <name>` shows an SDK
signature and example; `sandloom explain <code>` explains a failed check.
See the [SDK reference](docs/reference/sdk/index.md),
[testing guide](docs/reference/testing.md) and [module model](docs/modules/index.md).

## Change infrastructure without rewriting modules

Modules request capabilities such as a database, cache, object store or notifier.
Drivers implement those operations; configuration selects their instances.
Architecture checks reject backend SDKs and raw clients in business modules.

For example, move PostgreSQL and Redis from local containers to managed services
by changing connection settings. Select a notification driver with
`NOTIFIER_BACKEND`. Additional compatible drivers can be installed as plugins
and selected through `INFRA`; startup checks validate module requirements
against the configured capabilities and features.

The standard production stack uses **PostgreSQL + Redis** and SMTP.
For files, choose local storage on a persistent volume or install
`sandloom-s3` for S3-compatible storage with signed download links.
See [object store setup](docs/infrastructure/object-store.md#s3) and the
[infrastructure overview](docs/infrastructure/index.md).

## From one process to services

`SANDLOOM_MODULES` selects the modules a process hosts. `SERVICE_BINDINGS` tells
it where to call contracts hosted elsewhere. Typed contracts and durable events
connect the same module code in either topology.

Moving a module's existing data into its own database is a separate **offline
migration** with `sandloom migrate extract-module`. Deployment still requires
configuration, credentials and operations. See the
[deployment model](docs/operate/topologies.md) and [deployment profiles](deploy/README.md).

## Explore

- [Tutorial](docs/getting-started/tutorial.md): a feature, an event consumer,
  a contract and tests.
- [Linkly](examples/linkly/README.md): a small backend without the standard modules.
- [Academy](examples/academy/README.md): workflows across modules with sagas.
- [Projecthub](examples/projecthub/README.md): projections across module boundaries.
- [Helpdesk](examples/helpdesk/README.md): a multi-tenant SaaS using identity,
  organizations and billing.
- [Module packages](packages/README.md): installable identity, tenancy and billing.
- [Admin console](admin/README.md): the optional owner console.
- [Brand assets](website/assets/brand/README.md): the caracal, wordmark, avatars and icons.

## Project status

Sandloom is in alpha. See [stability](docs/contributing/versioning.md) and the
[changelog](CHANGELOG.md) for compatibility and changes. Events use
**at-least-once delivery**; durable consumers deduplicate by envelope ID within
the documented retention conditions. Review the
[guarantee boundaries](docs/advanced/guarantees.md) and
[security model](docs/advanced/security-model.md) for your application.

For framework development, start with [AGENTS.md](AGENTS.md) and
[CONTRIBUTING.md](CONTRIBUTING.md). Vulnerability reporting and its current
availability are described in [SECURITY.md](SECURITY.md).

Dependencies, container images and code are monitored by Snyk through its
[Secure Developer Program](https://snyk.io/open-source/).

<a href="https://snyk.io/test/github/Sandloom-dev/sandloom"><img src=".github/assets/scanned-by-snyk.webp" alt="Scanned by Snyk" width="200"></a>

## License

Created by **Vasyl Cherniavskyi**. Original Sandloom framework code, documentation
and examples are licensed under [Apache-2.0](LICENSE); see [NOTICE](NOTICE).
Third-party components and assets retain their own licenses and notices.
