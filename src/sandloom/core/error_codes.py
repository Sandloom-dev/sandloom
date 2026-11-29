"""Stable error codes: one catalogue for checks, boot refusals and runtime errors.

Every framework diagnostic an author can hit carries a stable code, so a
message, a test failure and ``sandloom explain <code>`` all point at the same
entry. The entry holds the long form (what happened, why it matters, how to
fix it); the message at the failure site stays short::

    error[SANDLOOM-B002]: route POST /api/v1/notes resolves the guard before auth
      --> src/sandloom/notes/api/notes.py:42 (create_note)
      fix: move Depends(get_current_user_id) before the guard
      docs: https://sandloom.dev/docs/reference/error-codes/#sandloom-b002
      help: sandloom explain SANDLOOM-B002

Code families: ``SANDLOOM-C`` static ``sandloom check`` rules (also addressable by the
rule id, e.g. ``sandloom explain tenant-scoped-models``), ``SANDLOOM-B`` startup
refusals (``create_app``, ``sandloom check --boot``), ``SANDLOOM-R`` runtime errors,
``SANDLOOM-T`` test-harness and snapshot gates. Codes are never reused or
renumbered; a retired code stays listed with ``retired=True``.

Pure data + formatting: imports nothing from the kernel, so every layer
(configuration excepted) may use it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Kind = Literal["check", "boot", "runtime", "test"]

_CODE_RE = re.compile(r"^SANDLOOM-[CBRT]\d{3}$")


@dataclass(frozen=True)
class ErrorCode:
    """One catalogue entry (see the module docstring)."""

    code: str
    slug: str
    kind: Kind
    title: str
    fix: str
    explain: str
    docs: str | None = None
    retired: bool = False
    #: Set while nothing raises the code yet: the hand-off, owner and spec
    #: section of the check that will (``"H1 (WS-A): spec §4.4"``). The code
    #: is reserved and documented now (Public API 1.0, spec Appendix A); the
    #: field is cleared in the change that implements the check.
    planned: str | None = None


def _entry(
    code: str,
    slug: str,
    kind: Kind,
    title: str,
    fix: str,
    explain: str,
    docs: str | None = None,
) -> ErrorCode:
    return ErrorCode(code, slug, kind, title, fix, explain.strip(), docs)


def _planned(
    code: str,
    slug: str,
    kind: Kind,
    title: str,
    fix: str,
    explain: str,
    *,
    lands: str,
    docs: str | None = None,
) -> ErrorCode:
    """A reserved code whose check lands later (``lands``: hand-off, owner,
    spec section)."""
    return ErrorCode(code, slug, kind, title, fix, explain.strip(), docs, planned=lands)


def _landed(
    code: str,
    slug: str,
    kind: Kind,
    title: str,
    fix: str,
    explain: str,
    *,
    docs: str | None = None,
) -> ErrorCode:
    """A Public API 1.0 code whose check raises it (the ``planned`` field of
    :func:`_planned` cleared when the check landed)."""
    return ErrorCode(code, slug, kind, title, fix, explain.strip(), docs)


CATALOGUE: tuple[ErrorCode, ...] = (
    _entry(
        "SANDLOOM-T018",
        "consumer-copy",
        "test",
        "a module's copy of a contract it consumes cannot be generated or verified",
        "install the provider as a development dependency (or commit the copy "
        "generated where it is installed), and state the methods of a consumed "
        "contract in define_module(consumes=[ContractRequirement(name, "
        "methods=(...))]) where a call cannot be resolved",
        """
A module distribution (a top-level module package) holds the stub, the DTO copies
and the expectation (`<stem>.describe.json`) of every contract it consumes in
`<module>/_generated/contracts/` (ADR-0013). `sandloom generate` plans the set from
the module's declarations before composing the app, then checks it against the
composed `consumes`. It refuses, writing nothing:
- the provider is not importable where `generate` runs and no copy is committed,
  or the committed copy was edited by hand (its provenance header's digest no
  longer matches its body);
- a `consumes` entry has no method list: a call the generator cannot follow
  (`getattr`, a client passed to a helper, `core.get_service`) must be stated in
  `define_module(consumes=[ContractRequirement(name, methods=(...))])`;
- the planned set and the composed `consumes` differ (a contract named only by a
  route policy or a computed name: state it in `consumes=`);
- the module imports `<module>._generated.contracts.<stem>` that no `consumes`
  entry stands for, or the consumed contract cannot be read from the declaration;
- a module-level `x = Contract(REF)` is never named again in the module (a
  `consumes` entry for nothing: call it or drop it);
- a copy of a contract the module no longer consumes was edited (an unedited one
  is removed; `--check` reports it).
Each expectation carries the digest of its content, so with the provider not
importable an edited `.describe.json` is refused like an edited stub. Methods
stated in `consumes=` cover a call the derivation cannot resolve.
""",
        docs="docs/adr/0013-contract-ownership.md",
    ),
    _entry(
        "SANDLOOM-T017",
        "kernel-edge",
        "test",
        "the kernel names a module its edge register does not record, "
        "or the register is out of date",
        "remove the name from kernel code, or record it in "
        "tests/architecture/kernel_edges.yml; a row whose edge is gone sets "
        "current_status: fixed",
        """
Shipped kernel code (`sandloom.core`, `sandloom.sdk`, `sandloom.shared`,
`sandloom.main`) and the `sandloom` wheel name no module (ADR-0012). Every place
where they still do is one row of `tests/architecture/kernel_edges.yml`, with a
current status (`open`, `fixed`, `retained`) and a target. The check scans string
literals outside docstrings for module names, module packages, non-`core` channels
and the declared module settings and claim keys; static imports of a module
package (`from sandloom_billing import x`); dynamic imports with a computed
argument outside the listed loader call sites; the anchor literal of every
`fixed` row, in any kernel file; and generated module files in the wheel. It
fails when a finding matches no runtime row, when a `fixed` row has a finding
again (its literal anywhere in the kernel included), when a `fixed` row has no
literal anchor the scan could find, when an `open` or `retained` row has none
left, when a `retained` row has no ADR id and reason, and when a documentation
row's anchor no longer holds its text.
`uv run python tests/architecture/kernel_edges.py --report` prints the counts
and the rows a change moves, for the PR description.
""",
        docs="docs/adr/0012-kernel-boundary.md",
    ),
    _entry(
        "SANDLOOM-T016",
        "declared-generated-file",
        "test",
        "a module-declared generated file (the console's manifest) is stale or "
        "cannot be rendered",
        "run sandloom generate; if it reports a declaration, fix the module it names",
        """
A module can declare a file `sandloom generate` writes into `<app>/shared/`
(`define_module(generates=...)`), rendered from the composed app's data: its
OpenAPI, its routes and every loaded module's `admin.py` declarations. The
admin console declares its manifest this way and checks each screen against
the application's OpenAPI. `sandloom test` fails when the file differs from
what the current declarations and routes render to; a renderer that refuses,
a name two modules declare and a partially failed composition are reported
with the module to fix.
""",
        docs="docs/admin-console/add-your-module.md",
    ),
    _entry(
        "SANDLOOM-T015",
        "inspection-inputs",
        "test",
        "module context or declared architecture inspection cannot use its inputs",
        "read the diagnostic kind; select valid inputs, adjust the budget "
        "or explicitly run sandloom generate",
        "Context and graph read a generated index without booting the app. "
        "Missing/changed layouts, unsupported schemas, unsafe files, "
        "incomplete wire definitions or mandatory content over budget fail "
        "without partial output. JSON clients use typed diagnostic kinds. "
        "Exit 3 means strict source verification is unavailable. "
        "Generation explicitly writes files; review its diff. "
        "A verified source basis is not live topology.",
        docs="docs/ai/module-context.md",
    ),
    # ------------------------------------------------------------------ checks
    _entry(
        "SANDLOOM-C001",
        "module-boundaries",
        "check",
        "a business module imports a sibling business module",
        "publish an Event subclass (`await NoteCreated(...).publish()`) and "
        "react to it with @on(NoteCreated) in the other module, or call its "
        "contract through Contract(X_Y_V1) from the generated stub "
        "(`sandloom generate`); never import the other module",
        """
Modules are atomic and isolated: each one can be deployed as its own service.
An import of another business module (any spelling: absolute, relative,
importlib) couples the two at the code level, so the second module would have
to ship in every process that loads the first. A module-level Contract(...)
reference declares the dependency (consumes= is derived).
""",
        "AGENTS.md#the-one-rule-that-matters",
    ),
    _entry(
        "SANDLOOM-C002",
        "framework-imports",
        "check",
        "import outside the framework public API",
        (
            "import only sandloom.sdk.* (the public API), "
            "sandloom.shared.* and your own package"
        ),
        """
A business module may import only the public API (sandloom.sdk.*: web, data,
events, contracts, authz, testing, ...), sandloom.shared.* and its own package.
Importing a kernel module (sandloom.core.*) couples the module to code that
changes without notice; every name a module needs is re-exported by sandloom.sdk.

A read of `sys.modules` is an import that never says import, and the check
judges it the same way. `sys.modules["sandloom.core.x"]` is reported like
`import sandloom.core.x`, in the spellings ordinary code uses: `sys` under an
alias, `from sys import modules`, `vars(sys)["modules"]`, `getattr(sys, "modules")`,
`__import__("sys")`, a key folded from constants.

A read the check cannot follow is refused:

- a key that is not a constant, or may name the kernel (`sys.modules[name]`,
  `f"sandloom.{x}"`);
- the whole mapping: `.items()`, a loop, `dict(sys.modules)`, a copy;
- `sys` or `sys.modules` handed to other code, or stored in a field;
- the bare key `sys.modules["sandloom"]`, which hands out the package.

The `sandloom` package object is judged like `sys`: after `import sandloom.sdk`
or `__import__("sandloom.sdk")`, only the attributes `sdk` and `shared` are
public. `sandloom.core.x` read as attributes is reported like
`import sandloom.core.x`, and so is `from sandloom import *`, which hands out
whatever the package has bound. A bare `import sandloom` (or a constant dynamic
import of `sandloom`) is not followed here: SANDLOOM-C004 refuses it.

`sys.modules[__name__]` and the keys of other packages pass. A deliberate read
is waived on its line with `# sandloom: allow framework-imports <reason>`.

The rule catches the mistakes of ordinary code, the ones a module author or an
AI agent writes in good faith. A deliberate bypass is not caught statically, and
nothing at runtime stops a module from importing the kernel. Not seen:
`pkgutil.resolve_name("sandloom.core.x")`, `runpy`, `importlib.util.find_spec`,
`getattr` on `builtins` or `importlib`, a module that `collections` or another
standard module re-exports from `sys`, `eval` and `exec`, and a module's tests
(the test-imports rule reads imports only).
""",
    ),
    _entry(
        "SANDLOOM-C003",
        "raw-provider",
        "check",
        "provider escape hatch (raw_client / raw_backend / raw) in module code",
        "use the portable capability surface (cache.get/set, taskqueue.enqueue, ...)",
        """
raw_client() / raw_backend() hand out the backend SDK object. Module code that
uses it only runs on that backend, which defeats the pluggable infrastructure
layer. Use the operations of the capability contract instead.
""",
    ),
    _entry(
        "SANDLOOM-C004",
        "infra-imports",
        "check",
        "infra-internal module, legacy global or backend SDK imported",
        "use db() or Database(name) for tables, cache() / notifier() / capability() "
        "from sandloom.sdk.infra for infrastructure, and Event.publish() for events",
        """
Modules know infrastructure only by logical name. Backend SDKs (boto3, motor,
neo4j, ...), the legacy globals and the infra-internal packages are blocked;
the drivers construct every backend. `sandloom.driverkit` and a driver package's
own module are blocked too: a module asks for a capability, and a package's
`contracts` module is what it may import.
""",
    ),
    _entry(
        "SANDLOOM-C005",
        "kernel-handles",
        "check",
        "kernel handle reached by attribute in module code",
        "use the public verbs of sandloom.sdk: Event.publish() / @on(E) for events, "
        "cache() / objectstore() / capability() from sandloom.sdk.infra, and "
        "Contract(REF) for contracts",
        """
core.event_bus, core.infra, core.service_registry and request.app.state.core
are kernel internals. A module reaches kernel services only through their
public verbs.
""",
    ),
    _entry(
        "SANDLOOM-C006",
        "uow-boundary",
        "check",
        "db.commit() / db.rollback() in module code",
        "remove the call: the Unit of Work commits on success and rolls back on "
        "any exception; use flush() and begin_nested()",
        """
DbSession is one transaction per request (or consumer delivery / task). The
outbox, the audit row and the on-commit hooks commit with it. A manual commit
splits that transaction: an event could be published for a change that is
later rolled back.
""",
    ),
    _entry(
        "SANDLOOM-C007",
        "best-effort-effects",
        "check",
        "an event publish or record_audit downgraded to best-effort without a marker",
        "drop required=False and run inside a Unit of Work, or justify it with "
        "`# sandloom: best-effort <reason>` on the call",
        """
required=False publishes straight to the bus (no outbox, no retry) or skips
the audit row when no UoW is active. That is a deliberate weakening, so it
must be visible in review.
""",
    ),
    _entry(
        "SANDLOOM-C008",
        "get-core-await",
        "check",
        "get_core(request) called without await",
        "`await get_core(request)` or the sync core_from_request(request)",
        "get_core is async since 0.6.0; a missing await yields a coroutine.",
    ),
    _entry(
        "SANDLOOM-C009",
        "endpoints-outside-api",
        "check",
        "HTTP endpoint outside the module's api/ layer",
        "move the route into the module's api.py (or an api/ package)",
        "define_module mounts the router of api.py or of the api/ package; "
        "endpoints elsewhere are not mounted by convention and escape the "
        "api-layer rules.",
    ),
    _entry(
        "SANDLOOM-C010",
        "orm-leakage",
        "check",
        "ORM model / SQLAlchemy in an endpoint file",
        "move the query into services.py and return pydantic DTOs from the route",
        "The api layer (api.py or the api/ package) stays persistence-free: an "
        "endpoint takes the request and `user: CurrentUser`, calls a service "
        "function (which reaches the session with `db()`) and returns a schemas "
        "DTO. It imports no model and no SQLAlchemy name.",
    ),
    _entry(
        "SANDLOOM-C011",
        "schema-orm-imports",
        "check",
        "schemas/ imports ORM models or SQLAlchemy",
        "keep DTOs persistence-free",
        "schemas/ are the module's wire contracts; they must not depend on "
        "the persistence layer.",
    ),
    _entry(
        "SANDLOOM-C012",
        "contract-dtos",
        "check",
        "a contract DTO the generator cannot copy, or a hand-edited / stale "
        "generated copy",
        "declare the DTO at module level in the provider's own package (its "
        "schemas module) inside the closed set of wire shapes, then run "
        "`sandloom generate`",
        """
A provider authors its contract DTOs (pydantic models, Enums) in its own
module, by convention its schemas module. `sandloom generate` writes a
wire-shape copy of every DTO a provided contract signature names (nested ones
included) into each consumer's generated package (the consuming module's
`_generated/contracts/`, an application's shared package), next to the stub,
which names the copy: a caller process imports its own generated class (a
consumer's copy decodes the provider's result on the typed path), locally
and over RPC alike. The kernel ships no copy. A copy carries the fields, their types
and constraints, defaults, aliases, Literal / Enum values, nested models and
the model_config options; not methods, properties or validators (a validator
is the provider's: it runs where the provider binds an argument or builds
its result).

Refused, with the field path and the fix: a DTO outside the closed set of
wire shapes (the event set: see events.md, What an event field may be) or
one the copy cannot carry (a parametrised generic, a default or
default_factory it cannot write, a custom constraint, a callable
discriminator) when @contract decorates the provider; a DTO of ANOTHER
module's package or a function-local one when the module registers the
contract (use the other module's generated copy from your own generated
package); in an application, a provider DTO missing from its shared package
(`sandloom check`, contract-dtos); a hand-edited or stale copy (`sandloom
test`: run `sandloom generate`).

Also refused by `sandloom generate`: two command methods of one contract whose
names map to the same `...Args` TypedDict class name (`a_b` and `aB`), or to
the name of the Protocol or of a DTO copy. Rename one of the methods.
""",
    ),
    _entry(
        "SANDLOOM-C013",
        "test-imports",
        "check",
        "module test imports outside its whitelist",
        "use sandloom.sdk.testing (the client fixture, as_user, deliver, published, "
        "fake_contract, fake_access_fact, ...) and other modules' HTTP API / "
        "contracts / events",
        """
Module tests import only the public API (sandloom.sdk.*, the test kit
sandloom.sdk.testing included), sandloom.shared and their own package. Seed another
module's state through its HTTP API, contracts or events.
""",
    ),
    _entry(
        "SANDLOOM-C014",
        "tenant-scoped-models",
        "check",
        "a per-tenant table is not TenantScoped",
        "declare `class X(TenantScoped, Base)` (drop the own tenant column) and "
        "ship enable_tenant_rls(op, <table>), or list a deliberate global table "
        "under tenant_scope_exempt in architecture_rules.yml with a reason",
        """
A model or Core Table with a tenant-like column (tenant_id, organization_id,
org_id, workspace_id, account_id) holds per-tenant rows. Without TenantScoped
the ORM tenant guard never filters it, so one forgotten
where(organization_id == ...) leaks another tenant's rows, and RLS is never
enabled for it.

Tables that are deliberately keyed by organisation but global to the system
(the tenancy module's own organisations/memberships, billing's customer
records) are listed under tenant_scope_exempt with a written reason. A stale
exemption (no matching table any more) also fails.
""",
        "docs/advanced/security-model.md",
    ),
    _entry(
        "SANDLOOM-C015",
        "unsafe-tenant-sql",
        "check",
        "runtime raw SQL / Core table access can bypass the tenant guard",
        (
            "use ORM entities, scoped_text() for tenant-scoped raw SQL, or an "
            "explicit unscoped() block for cross-tenant system work"
        ),
        "text(), DDL() and literal_column() statements that name a TenantScoped "
        'table (or whose SQL is dynamic / uses an unreadable U&"..." identifier), '
        "as well as exec_driver_sql and Model.__table__, are not tenant-filtered "
        "by the ORM guard. Static text()/DDL()/literal_column() that names no "
        "TenantScoped table passes without unscoped(). For tenant-scoped raw SQL "
        "(CTEs, window functions), use scoped_text() from sandloom.sdk.tenant, "
        "which binds the current tenant parameter and stays guarded at the cursor. "
        "The portability marker `# sandloom: raw-sql` reviews dialect text only "
        "and does not lift this check; an unscoped() block does (the "
        "module-qualified spelling `tc.unscoped()` counts only when `tc` is an "
        "import of a sandloom module).",
    ),
    ErrorCode(
        "SANDLOOM-C016",
        "route-operation-class",
        "check",
        "a route declares no ADR-0003 operation class (retired)",
        "none: the rule was dropped before release",
        "Retired. A static rule for ADR-0003 operation classes was planned and "
        "dropped: the route-policy model that replaces operation classes "
        "(deny-by-default auth, explicit public(reason=...), risk tags on the "
        "owning effect) gets its own checks. The code is never reused.",
        retired=True,
    ),
    _entry(
        "SANDLOOM-C017",
        "event-schema-channels",
        "check",
        "an event is published on a channel the module registers no schema for",
        "declare the event as an Event subclass in the module's events.py "
        "(its channel and schema are derived), or fix the channel name",
        """
Every versioned channel needs a registered schema in every profile: the event
is refused before it reaches the outbox otherwise. An sandloom.sdk.events Event
subclass carries both; the static rule flags a channel spelled as a string
(or module-level constant) that no Event class or schema of the module
declares. Channels owned by another module are published by that module
only.
""",
        "docs/reference/event-contracts.md",
    ),
    _entry(
        "SANDLOOM-C018",
        "guard-order",
        "check",
        "a guard or tenant-dependent gate is declared before what it needs",
        "list the authentication (and TenantScope()) before idempotency_guard / "
        "require(...) gates, or put auth in the router dependencies",
        """
FastAPI solves a route's dependencies in declaration order: route-decorator
dependencies=[...] first, then the endpoint parameters. An idempotency_guard
that runs before authentication keys anonymous retries; an authz gate that
needs an organisation (SubscriptionActive, Credits, OrgRole, ...) fails with
"organization context required" when it runs before TenantScope(). This rule
flags the statically visible cases; create_app refuses the rest at startup
(SANDLOOM-B002, SANDLOOM-B007).
""",
    ),
    _entry(
        "SANDLOOM-C019",
        "consumed-contracts",
        "check",
        "get_service names a contract the module does not declare in consumes=",
        "call the contract through Contract(REF) (its requirement is derived), "
        'or add ContractRequirement("<name>", required=...) to '
        "define_module(..., consumes=[...])",
        """
consumes= is the module's dependency manifest. The loader checks each entry
at startup (provided locally or bound in SERVICE_BINDINGS); an undeclared
service(...) / get_service call is only discovered as a 501 at request time in
the deployment that lacks the provider.
""",
    ),
    _entry(
        "SANDLOOM-C020",
        "db-dependency-scope",
        "check",
        'Depends(get_db) without scope="function"',
        "use db() from sandloom.sdk.data (the lazy request unit) or DbSession from "
        'sandloom.sdk.web; a raw Depends(get_db) needs scope="function"',
        """
Without scope="function" FastAPI keeps the dependency alive until the response
is sent: it opens a second Unit of Work and commits it after the response, so
a client can act on a 200 before the write is visible.
""",
    ),
    # Public API 1.0 checks (spec Appendix A): reserved, implemented at H2.
    _landed(
        "SANDLOOM-C021",
        "module-local-imports",
        "check",
        "a function-local import in a business module, example or template",
        "import at module level; a genuinely optional dependency keeps its "
        "local import with `# sandloom: optional-import <reason>`; typing-only "
        "imports go under `if TYPE_CHECKING:`",
        """
Function-local imports in modules hide dependencies and get copied by agents.
Their causes are gone in 1.0: import-time settings are lazy and
discovery replaces lazy setup imports. What remains is a marked optional
dependency (for example qrcode).
""",
    ),
    _landed(
        "SANDLOOM-C022",
        "untagged-sensitive",
        "check",
        "an effect that looks sensitive carries no risk tag (warning)",
        "tag the owning effect with its risk (money / admin / security) at "
        "the source, or declare sensitive(risk) on the route",
        """
ADR-0009 derives a route's sensitivity from the risk of the effects it
reaches. An effect that moves money, changes roles or touches credentials
without a risk tag makes its routes look ordinary; the check warns.

The route form is a heuristic: a write route that raises 403 in its body looks
like a hand-written authority decision. If the refusal is one, declare the
risk, or better, move it to a `require(...)` policy. If it is a business rule,
such as a used-up quota, it is not an authority decision: answer with a status
that says so (409 or 422), and the warning goes away.
""",
    ),
    _landed(
        "SANDLOOM-C023",
        "multi-store-waivers",
        "check",
        "lists every allow_multi_db_write opt-out for review",
        "keep each waiver's reason current; remove a waiver whose route no "
        "longer writes to a second store",
        """
allow_multi_db_write(secondaries=, reason=) is the reviewed best-effort 1PC
opt-out of the one-writer rule. The check lists every
waiver with its reason so a review sees all of them in one place.
""",
    ),
    _landed(
        "SANDLOOM-C024",
        "unsafe-tenant-query",
        "check",
        "a raw query on a non-relational store outside unscoped()",
        "use the store's tenant-scoped operations, or run deliberate "
        "cross-tenant work inside `with unscoped():`",
        """
Non-relational stores have no row-level security: a raw query there reads
every tenant's data. The check flags raw queries outside an explicit
unscoped() block (the relational counterpart is SANDLOOM-C015).
""",
    ),
    _landed(
        "SANDLOOM-C025",
        "event-view-compat",
        "check",
        "an event view is incompatible with (or unverified against) its "
        "producer, or a view calls .publish()",
        "make the view's fields a compatible subset of the producer schema; "
        "only the producing module publishes a channel",
        """
A view (an Event class for a foreign channel) is checked against the producer
schema found in the tree, in an application's exported schema file, or in the
`module.snapshot.json` of the installed producer; with none of them it is
reported as unverified (warning). .publish() on a view is refused: only the
producer owns a channel.
""",
    ),
    _landed(
        "SANDLOOM-C026",
        "contract-union-hint",
        "check",
        "a contract signature uses an ambiguous union (information)",
        "optional: use a discriminated type so the fully typed codec 2 applies; "
        "the union keeps working through codec 1",
        """
Ambiguous unions such as UUID | str stay supported (codec 1, tagged); this
hint only points at the faster fully typed codec (owner decision Q3).
""",
    ),
    _landed(
        "SANDLOOM-C027",
        "account-route-mismatch",
        "check",
        "a route with an organization parameter gates an account atom with "
        "of=Account.user()",
        "use of=Account.org(param=...) for an organization route, or state "
        'Account.user(reason="...") when the personal account is intended',
        """
A route under /orgs/{org_id} that checks the caller's personal account (a
subscription, credits, a quota) almost always meant the organization's account.
The check refuses the combination unless the atom states why. An
atom is an account atom when its generated __sandloom_atom__ literal binds an
account (sandloom check reads the literal of the file the name is imported
from, not the name).
""",
    ),
    _entry(
        "SANDLOOM-C028",
        "dialect-imports",
        "check",
        "a database dialect (sqlalchemy.dialects) imported in module code",
        "use the portable form: sqlalchemy.Uuid for ids, and from "
        "sandloom.sdk.data CaseInsensitiveText, partial_index, search_index, "
        "conflict_insert, transaction_lock",
        """
Business logic is isolated from the infrastructure: the driver chosen in
configuration decides which database runs a module, not the module. A dialect
import (PostgreSQL's UUID, CITEXT or insert, for example) ties the module to
one database, and so does reading a construct's per-database options back
(index.dialect_options["postgresql"]): keep a value both places need, such as
a partial index's predicate, in the module's own constant. sandloom.sdk.data
offers what modules used dialects for, and on
PostgreSQL it renders the same SQL, so switching needs no migration.
Migrations are exempt: a migration is one database's DDL history. This check
reads imports and dialect options only; SQL functions and raw SQL text,
a PostgreSQL cast (::) in text() included, are SANDLOOM-C031's.
""",
        docs="docs/modules/database/conventions.md",
    ),
    _entry(
        "SANDLOOM-C029",
        "utc-datetime-columns",
        "check",
        "a time column declared DateTime(timezone=True) in module code",
        "declare it UtcDateTime() (`from sandloom.sdk import UtcDateTime`, a "
        "beginner name), and bind aware times (datetime.now(UTC))",
        """
SQLite keeps no time zone offset: a DateTime(timezone=True) column reads back
naive there, and a naive time compares with nothing a module writes.
UtcDateTime() is the same timestamptz on PostgreSQL, so moving a column onto it
needs no migration; it writes an aware time in UTC and attaches UTC on load on
every database, and it refuses a naive time, whose instant is not known.
Migrations are exempt: a migration keeps the DDL type it was generated with.
""",
        docs="docs/modules/database/conventions.md",
    ),
    _entry(
        "SANDLOOM-C030",
        "database-feature-forms",
        "check",
        "a module uses a sandloom.sdk.data form that needs a database feature "
        "it does not declare",
        'declare it in define_module: capabilities=[CapabilityRequirement("database", '
        'features=frozenset({"arrays"}))] (the feature the message names), with '
        "CapabilityRequirement from sandloom.sdk.module",
        """
Some forms of sandloom.sdk.data need a feature of the database capability that
not every database has: Array (arrays), fulltext_index and matches
(fulltext_search), json_path (json_path), json_contains (json_contains),
aggregate_list (list_aggregates) and transaction_lock (transaction_locks).
PostgreSQL has every one; SQLite has json_path, list_aggregates and
transaction_locks. Declaring the feature makes the module's need
explicit, so startup refuses it on an instance without the feature
(SANDLOOM-B033) instead of a statement failing when it first runs
(SANDLOOM-R015). The check reads the module's code: every reference to a
form imported from sandloom.sdk.data, called or not, needs its feature in a
CapabilityRequirement("database", features=...) inside the capabilities= of
the module's define_module, with the features written as a set, list, tuple
or frozenset of strings. A declaration it cannot read statically, and a
"from sandloom.sdk.data import *" (which hides the forms used), are findings
too. An undeclared transaction_lock is a warning for one minor release, then
an error. Tests and migrations are exempt.
""",
        docs="docs/modules/database/conventions.md",
    ),
    _entry(
        "SANDLOOM-C031",
        "portable-sql",
        "check",
        "a module or its tests call a SQL function not every database has, "
        "write unmarked raw SQL, or ask which database runs them",
        "use a portable form from sandloom.sdk.data (WallClock() for func.now(), "
        "aggregate_list(), json_path()), or declare a database feature form; "
        "mark reviewed raw SQL `# sandloom: raw-sql <reason>`; gate a test "
        "with skip_unless_db_feature(...) (a race test: "
        'skip_unless_db_feature("concurrent_writers")) or ask '
        "has_optimized_reads()",
        """
The database a module runs on is chosen by configuration, so a module cannot
rely on what only one database does. Use the forms of sandloom.sdk.data
instead of a function such as func.now() or array_agg, mark reviewed raw SQL
`# sandloom: raw-sql <reason>`, never read the database's name or write a
backend URL, and gate a test that needs one database with
skip_unless_db_feature(...).
The portable functions are abs, char_length, coalesce, count, length, max, min,
nullif and sum. Raw SQL inside a function also needs unscoped() (SANDLOOM-C015).
The portable forms, the marker rules and what the check exempts (migrations,
CheckConstraint and Computed strings) are in the docs link below.
""",
        docs="docs/modules/database/conventions.md",
    ),
    _entry(
        "SANDLOOM-C032",
        "generated-reserved",
        "check",
        "a hand-written file in a module's _generated/ package, or an import of "
        "another module's _generated package",
        "move your own code out of <module>/_generated/ and regenerate an edited "
        "copy (sandloom generate); to use another module's contract, declare it "
        "in this module's consumes (Contract(REF) at module level) and import "
        "this module's own copy",
        """
`<module>/_generated/` holds the copies `sandloom generate` writes for the
contracts the module consumes: each stub and DTO copy starts with a provenance
header whose digest covers its body, each `<stem>.describe.json` carries the
digest of its content, and each package `__init__.py` is the generator's
one-liner (ADR-0013). The next `sandloom generate` rewrites or removes what is
there, so a hand-written file in it is lost, and an edited copy no longer says
what the provider declares. Another module's `_generated` package is that
module's view of its providers, narrowed to the methods it calls; importing it
couples the two modules and bypasses your own `consumes`, so the provider is
never checked against what you call.
""",
        docs="docs/adr/0013-contract-ownership.md",
    ),
    _entry(
        "SANDLOOM-C033",
        "undeclared-capability",
        "check",
        "a module's code needs an infrastructure capability its define_module "
        "does not declare",
        'declare it in define_module: capabilities=["taskqueue"] for a '
        'tasks.py, CapabilityRequirement("taskqueue", '
        'features=frozenset({"periodic"})) for a @periodic task and the feature '
        '"redelivery" for an at_least_once one (required=False '
        "when the module works without its schedule), with CapabilityRequirement "
        "from sandloom.sdk.module",
        """
The module's code needs an infrastructure capability that define_module(
capabilities=[...]) does not declare. Declare it, for example
capabilities=["taskqueue"] for a tasks.py, plus the feature "periodic" for a
@periodic task and "redelivery" for an at_least_once one.
Startup matches the declared capabilities with the deployment's drivers, and
the check asks for the declaration so a reader, an agent and the module
snapshot see the need. It reads tasks.py and the capabilities= of
define_module; a module that reaches a capability another way declares it
itself. Which features a driver offers is in the docs link below.
""",
        docs="docs/modules/background/tasks.md",
    ),
    _entry(
        "SANDLOOM-C034",
        "handwritten-access-check",
        "check",
        "a hand-written Requirement calls a declared access check with other "
        "tier, category or risk than its declaration",
        "use the generated atom (sandloom generate writes it beside your stub), "
        "or state the declared tier, category and risks() on your class",
        """
A provider declares an access check once (access_check): its tier, its category
(the status a denial carries) and the risks of its arguments. sandloom generate
writes the atom with that declaration in its __sandloom_atom__ literal; the
route policy, the startup classification and sandloom check all read it. A
hand-written Requirement whose body calls the same method through
Contract(REF) is a second declaration the others do not see: a lower tier
skips the live check where a claim decides, another category answers with
another status, a missing risks() hides an administrative gate from the route
policy. sandloom check compares the class with the literal and refuses a
difference, however the client is spelled: Contract or OptionalContract
(aliased or not), built anywhere in the file or imported from the package,
its ContractRef reached through a module alias, a re-export, a star import, a
local alias or written by hand; a call through a bound method, a constant
getattr or a helper function counts as the class's own. Only a class that
sandloom generate wrote into a _generated/ package is exempt. Not seen: a name
computed at run time (getattr with a variable, importlib), an authority
decided outside the package. Those are not proven statically; every route is
classified independently at startup and the runtime checks apply.
""",
        docs="docs/adr/0014-claims-trust-and-authorization-portability.md",
    ),
    _entry(
        "SANDLOOM-C035",
        "task-enqueue-ownership",
        "check",
        "a module enqueues a task by name that is not a string literal naming "
        "one of its own tasks",
        "enqueue your own task through the task object (`await my_task.enqueue("
        "payload)`), or name it with a string literal under your package "
        '(`taskqueue().enqueue("<package>.tasks.my_task", ...)`); for work in '
        "another module, publish an event or call its contract",
        """
The kernel checks that the task name given to taskqueue().enqueue(name, ...)
is declared somewhere in the process, never that the caller owns it. A module
that enqueues another module's task by name runs that module's code with a
payload of its choosing, around the module's own checks: the isolation every
other crossing keeps (events, contracts, sagas) does not hold for it. sandloom
check refuses a taskqueue().enqueue(...) call (on taskqueue(...) directly, on
a name bound to it in the file, or under an aliased import) whose first
argument is not a string literal starting with the calling module's own
package. The task object of the module's own tasks.py (`await task.enqueue(
payload)`) is the usual spelling and needs no name. Not seen: a queue handed
over as an argument, or a name computed at run time; the kernel's enqueue
still refuses a name no loaded module declares.
""",
        docs="docs/modules/background/tasks.md",
    ),
    _entry(
        "SANDLOOM-C036",
        "yield-inside-unscoped",
        "check",
        "a module uses `unscoped` other than as the context expression of a "
        "`with` block, or yields inside that block, letting the tenant bypass "
        "outlive it",
        "write `with unscoped():` directly, in an `async def` too (it is a "
        "synchronous context manager), and keep the block free of `yield`: "
        "collect what it reads, leave the block, then yield; never rebind, "
        "store, pass or wrap `unscoped` (an imported alias used directly as the "
        "`with` item is fine)",
        """
unscoped() lifts the tenant guard for the code inside its `with` block, and
only a `with` block ends it. Anything that lets the bypass outlive its block
keeps the guard off for a caller that never asked for it: a generator that
yields inside the block suspends there with the guard still off, and so does
a `@contextmanager` wrapper whose body yields inside it, a manager entered
through `ExitStack.enter_context`, a call to `__enter__`, or a variable that
holds the manager. A route that iterates such a generator, or enters such a
wrapper, and queries on its own reads every tenant's rows.

sandloom check, over every file of a business module, accepts `unscoped` only
as the direct context expression of a `with` item (`with unscoped():`,
`with lock, tc.unscoped():`; `unscoped()` is a synchronous context manager,
so an `async def` writes `with` too) and reports:

- a `yield` / `yield from` anywhere inside such a block, or in the context
  expression of a later item of the same `with`, in a plain generator and in a
  `@contextmanager` / `@asynccontextmanager` function alike, there is no
  decorator exemption;
- every other use of the name, of an attribute named `unscoped`, or of the
  string "unscoped": an alias, a variable, an argument, a return value, a
  decorator, `getattr(sdk, "unscoped")`, `functools.partial(unscoped)`, a
  `__dict__["unscoped"]` lookup.

An aliased import used directly as the `with` item is followed. The default
expressions and decorators of a nested function run in the enclosing block and
are checked there; its body does not inherit the block. The kernel's own files
are not scanned: the
rule is for modules. Not seen: a name built at run time (`getattr(sdk, name)`
with a variable).
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-C037",
        "engine-in-module",
        "check",
        "a business module reaches a database around the framework's engine "
        "(builds an engine or a pool, or opens a raw driver connection)",
        "use the module's session (`get_db`, the unit of work); a database is "
        "declared in INFRA and built by a driver, never built, wrapped or "
        "opened with sqlalchemy engine / pool code or a DBAPI driver in module "
        "code",
        """
Every engine the framework builds gets install_write_admission (write
admission and the cursor check that refuses a statement reaching a tenant
table without the ORM guard, outside unscoped()) and, on a tenant_rls
database, the per-transaction tenant setting that row-level security reads.
A connection a module opens itself gets none of them: its statements skip the
cursor check and write admission, and the tenant setting is never set for it.

sandloom check refuses, in any file of a business module, the ways that open
such a connection which ordinary code reaches for. It catches the mistakes a
module author or an AI agent writes in good faith. A deliberate bypass is not
caught statically, and the connection a module opens itself never gets the cursor
guard; row-level security, where enabled, is the boundary. It reports:

- a star import from sqlalchemy or one of its submodules;
- `create_engine`, `create_async_engine`, `engine_from_config`,
  `async_engine_from_config`, `create_mock_engine`, `create_pool_from_url`
  and the `Engine` classes, by name, by attribute, through an aliased import,
  through `getattr(sqlalchemy, "create_engine")` or a `vars()` / `__dict__`
  lookup, also on a name bound to a constant
  `importlib.import_module("sqlalchemy")` or `__import__("sqlalchemy")`;
- `sqlalchemy.pool` and everything from it, and `sqlalchemy.engine` beyond its
  result and URL types (`CursorResult`, `Result`, `Row`, `RowMapping`,
  `Connection`, `URL`, `make_url`, which stay allowed);
- a DBAPI driver import, `sqlite3`, `psycopg`, `psycopg2`, `asyncpg` or
  `aiosqlite`, including `importlib.import_module("psycopg")` with a constant
  name;
- `.raw_connection()`, `.get_raw_connection()`, `.driver_connection`, and
  `.pool` on an engine, a bind or a connection's engine;
- the DBAPI connection and cursor under a SQLAlchemy connection:
  `.connection.cursor()` and `.connection.execute()` (`conn.connection.cursor()`),
  `session.connection().connection`, and a name bound to `<x>.connection` in the
  same function (`raw = conn.connection`, then `raw.cursor()` or `raw.execute()`).
  `self.connection.execute()` is the module's own object and is not reported.

A method that only happens to be named `create_engine` on an object that is
not sqlalchemy is not reported. A database a module needs is declared in INFRA
and built by a driver (a driver package is not a module); module code reaches
it through its session. Not seen: a module name or an attribute built at run
time from a non-constant.
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-C038",
        "core-in-public-api",
        "check",
        "architecture_rules.yml public_api lists an entry that covers the kernel "
        "(sandloom, sandloom.core, sandloom.core.*)",
        "delete every entry that covers the kernel from public_api (a module "
        "imports sandloom.sdk only); see docs/operate/upgrade.md",
        """
`public_api` in architecture_rules.yml names the framework modules a business
module may import, and it holds `sandloom.sdk` modules only. An entry that
covers the kernel is refused: any `sandloom.core.*` module (a glob too),
`sandloom.core` itself, or `sandloom` (the import check matches an entry by
prefix, so each would let a module import the kernel). Every command that reads
the manifest stops with this code: `sandloom check` before it scans any module
(exit code 2), and `generate`, `test`, `add` and `add deploy`. The message names
the entries to delete. A module's tests keep `sandloom.core.testing` and
`sandloom.core.contract_testing` through `test_api`. The other keys that could
admit the kernel are refused by SANDLOOM-C040 (`kernel_package`,
`framework_packages`), SANDLOOM-C041 (`test_api`, `shared_api`) and
SANDLOOM-C042 (`allowlist`).
""",
        docs="docs/operate/upgrade.md",
    ),
    _entry(
        "SANDLOOM-C039",
        "cursor-listener",
        "check",
        "a business module registers a listener at the cursor or on the pool "
        "(before_cursor_execute, do_execute, connect, ...), or under an event name "
        "the check cannot read",
        "remove the listener: a module never rewrites or runs a statement at the "
        "cursor, and a database is set up by its driver; a listener on another "
        "event (`load`, `before_insert`, ...) stays allowed, written with a "
        "string literal event name",
        """
The tenant check at the cursor runs inside the dialect's do_execute,
do_executemany and do_execute_no_params, after every before_cursor_execute
listener. A listener at the cursor gets around it in module code: a
before_cursor_execute listener registered with retval=True hands the driver
another SQL text or other parameters than the ones the check read, and a dialect
listener (do_execute, do_executemany, do_execute_no_params) that runs the cursor
itself and returns True makes SQLAlchemy skip the dialect method, so the tenant
check, write admission, the owner check and the tenant_rls setting sync never
run for that statement. after_cursor_execute and do_setinputsizes hand the
listener the raw DBAPI cursor, and a pool or connect listener (connect,
checkout, do_connect, ...) the raw DBAPI connection or its parameters; either
runs a statement the check never reads. Row-level security still filters, by the
setting an earlier statement of the transaction made. The reach is that of
Connection.exec_driver_sql and .raw_connection(), which SANDLOOM-C015,
SANDLOOM-C031 and SANDLOOM-C037 refuse in a module; ADR-0018 decision 8 has the
seam this rule closes for module code.

This rule catches the mistakes of ordinary code, the ones a module author or an
AI agent writes in good faith. A deliberate bypass is not caught statically;
row-level security, where enabled, is the boundary (ADR-0018 decision 8). No
`# sandloom: allow` comment admits a hit:
the rule cannot be waived, and the message says so when the comment is there.

sandloom check refuses, in any file of a business module (migrations included;
tests are not scanned):

- a string that is, whole, the name of a cursor-level event
  (before_cursor_execute, after_cursor_execute, do_execute, do_executemany,
  do_execute_no_params, do_setinputsizes): `event.listen(engine,
  "before_cursor_execute", fn)` and `@event.listens_for(...)` on an engine, a
  connection, the Engine class or a dialect, with retval or not, under an
  aliased import of event or of listen (`from sqlalchemy.event import listen
  as l`), through the event module reached by another sqlalchemy module
  (`from sqlalchemy.orm.events import event`), through a name or a file
  imported from another file of the importing file's own tree, one hop (the
  other file's own imports and plain re-bindings): `from .helper import ev`,
  `from . import event` (bound in the package's `__init__.py`), `from . import
  helper` then `helper.ev.listen(...)`, `import pkg.helper as h` then
  `h.ev.listen(...)`; through `getattr(event, "listen")`, or a name bound to the
  constant. A dict key and the module's own `self.do_execute` are not a
  registration;
- `listen` / `listens_for` called with a pool, connect or error event (connect,
  first_connect, checkout, checkin, close, close_detached, detach, reset,
  invalidate, soft_invalidate, do_connect, handle_error, after_execute,
  engine_connect), unless the target is an ORM session (`event.listen(Session,
  "close", fn)` stays allowed): those events hand out the raw DBAPI connection,
  cursor or result;
- `listen` / `listens_for` used other than as a direct call, or called with an
  event name that is not a string literal (a variable, a call, a star
  argument): an unreadable name could be any event, so it is refused;
- the sqlalchemy event module passed to a function or stored in a field, a star
  import from `sqlalchemy.event`, and a constant `import_module` of it;
- `<x>.dispatch.before_cursor_execute`, and an attribute that replaces or calls
  a dialect's do_execute family (`dialect.do_execute = fn`).

A listener on another event (the ORM and mapper events, `before_insert`,
`load`, `after_flush`) written with a literal event name stays allowed. Not
seen, because they are deliberate and not a mistake: the event module reached
through a container, a getattr on builtins or importlib, a name made by
`str.join` or `getattr` on a computed string, a computed setattr on the
dialect, `exec` / `eval`, the closure of a function, the internals of
`dispatch`, and a listener attached outside module code (a driver, a test).
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-C040",
        "kernel-exempt-package",
        "check",
        "architecture_rules.yml sets kernel_package or framework_packages outside "
        "the framework's own tree",
        "delete kernel_package and framework_packages from the manifest of an "
        "application; see docs/operate/upgrade.md",
        """
`kernel_package` and `framework_packages` name packages under `modules_path`
that are not business modules. The import check skips each one completely, and
only the layer rules read the kernel package. In an application that is an
exemption for any package of its own: with `kernel_package: orders`, the
package `orders` imports `sandloom.core` freely.

Only the framework's own tree may set them: top-level modules (`modules_package`
empty), `kernel_package: sandloom` and the kernel itself (`sandloom/core`) under
`modules_path`. The check compares the resolved paths with the kernel's real
location (the directory of the `sandloom` package this process runs), so a
directory `<modules_path>/sandloom/core` that an application makes by hand does
not pass for it. A manifest that spells the first two without the kernel is an
application dressed as the framework. The same refusal reaches the framework's
own checkout when another checkout's environment runs the check (the kernel that
process runs is not the `sandloom` under that tree's `modules_path`): the message
says so, and the fix is to run the check with that checkout's own environment
(`uv run sandloom check` from its root). Every other manifest that names either key
is refused before any module is scanned, with the exit code and commands of
SANDLOOM-C038. The message names the key.

Not covered: `exclude_modules` drops a package from the per-module rules (not
from this import check) and is not validated.
""",
        docs="docs/operate/upgrade.md",
    ),
    _entry(
        "SANDLOOM-C041",
        "core-in-api-list",
        "check",
        "architecture_rules.yml test_api or shared_api lists an entry that "
        "covers the kernel (sandloom, sandloom.core, sandloom.core.*)",
        "delete the entry from test_api / shared_api (tests import sandloom.sdk."
        "testing, and the default test_api keeps sandloom.core.testing and "
        "sandloom.core.contract_testing); see docs/operate/upgrade.md",
        """
`test_api` names the framework modules a module's tests may import on top of the
public API, and `shared_api` names the framework prefixes they may import beyond
it. The import checks match an entry by prefix. An entry `sandloom`,
`sandloom.core` or `sandloom.core.<module>` would let a module's tests import
the kernel, so `load_rules` refuses it.

The test harness stays valid: entries under `sandloom.core.testing` and
`sandloom.core.contract_testing`, the surfaces the default `test_api` lists.
The refusal comes before any module is scanned, with the exit code and
commands of SANDLOOM-C038. The message names the key and the entries to delete.
""",
        docs="docs/operate/upgrade.md",
    ),
    _entry(
        "SANDLOOM-C042",
        "core-in-allowlist",
        "check",
        "architecture_rules.yml allowlist of an application excuses the kernel "
        "(any sandloom.core module, or a private sandloom.sdk layer)",
        "delete the entry and import sandloom.sdk instead; an application's "
        "allowlist excuses no kernel module; see docs/operate/upgrade.md",
        """
An `allowlist` entry, `{file: <glob>, imports: [<glob>, ...]}`, keeps an import
the check would report in the files `file` matches. In an application, an entry
whose `imports` admit any `sandloom.core` module, or the private layers
`sandloom.sdk._*`, is refused: `["sandloom.core"]`, `["sandloom.core.database"]`,
a glob such as `sandloom.cor?` or `sandloom.core*`, `*`, `sandloom*`. No kernel
module is excused for an application, whatever the glob: a module imports
`sandloom.sdk`.

The framework's own tree (see SANDLOOM-C040) may excuse one named kernel module
under the files of one business module: `file` starts with
`<modules_path>/<module>/` with no glob in the module name, and no pattern
matches a whole family (`*`, `sandloom*`, `sandloom.core*`, `sandloom.core.*`,
`sandloom.sdk._*`). The check decides what is the framework's tree by the
resolved path of the kernel, not by the manifest's spelling.

An entry without a `file` glob and a list of `imports` is refused too, without a
code. The refusal comes before any module is scanned, with the exit code and
commands of SANDLOOM-C038. Entries for imports of other packages are unchanged.
""",
        docs="docs/operate/upgrade.md",
    ),
    # ------------------------------------------------------------- boot time
    _entry(
        "SANDLOOM-B001",
        "module-load-failed",
        "boot",
        "a module failed to load",
        "fix the error shown for the module; a module that may legitimately "
        "be absent declares define_module(..., optional=True)",
        """
Modules are required by default: a module that fails to import or to
register aborts startup, so its routes can never silently disappear (a test
would otherwise see 404 on its own endpoints). Optionality is explicit:
define_module(__name__, ..., optional=True), or a composition root's
default_optional_modules.
""",
    ),
    _entry(
        "SANDLOOM-B002",
        "guard-order-startup",
        "boot",
        "idempotency_guard resolves before the route's authentication",
        "declare the authenticator (CurrentUser / current_user_id from "
        "sandloom.sdk.web) before the guard, or authenticate the whole router "
        "(module_router)",
        "See SANDLOOM-C018. create_app checks the solved dependency order "
        "(GuardOrderError).",
    ),
    ErrorCode(
        "SANDLOOM-B003",
        "financial-guard",
        "boot",
        "a class F route used a response-storing or fail-open guard (retired)",
        "none: operation classes were removed (ADR-0009)",
        'Retired with the operation classes. A money route (sensitive("money")) '
        "with a response-storing or fail-open guard is refused as SANDLOOM-B019, and "
        "every money effect needs a dedupe record (SANDLOOM-R009) or the client's "
        "Idempotency-Key (SANDLOOM-R010). The code is never reused.",
        retired=True,
    ),
    ErrorCode(
        "SANDLOOM-B004",
        "operation-class-contradiction",
        "boot",
        "a route's operation-class declarations contradicted each other (retired)",
        "none: operation classes were removed (ADR-0009)",
        "Retired with the operation classes: the route policy is derived "
        "(deny-by-default auth, SANDLOOM-B008; risk at its source) and pinned by the "
        "route snapshot (SANDLOOM-T001). The code is never reused.",
        retired=True,
    ),
    _entry(
        "SANDLOOM-B005",
        "contract-binding",
        "boot",
        "a required consumed contract is neither provided nor bound",
        "load the providing module in this process, bind the contract in "
        "SERVICE_BINDINGS, or reference it as Contract(X_Y_V1, optional=True) "
        "and degrade",
        "The loader checks every contract a module references (its derived "
        "consumes=) at startup (ContractBindingError).",
    ),
    _entry(
        "SANDLOOM-B006",
        "module-registration",
        "boot",
        "a module's registration is invalid",
        "fix the reported registration (contract members must be "
        "@contract_method with wire-typed signatures and no session parameter; "
        "service / channel names versioned .vN; no duplicate registrations)",
        """
Module registration is transactional: the whole draft is validated before
anything is applied (ModuleRegistrationConflict, ContractTypeError,
ServiceRegistryError). The module then fails to load (SANDLOOM-B001).
""",
    ),
    _entry(
        "SANDLOOM-B007",
        "gate-order-startup",
        "boot",
        "an authz gate that needs an organisation runs before TenantScope()",
        "declare TenantScope() before the gate: move require(...) from the "
        "decorator dependencies into the endpoint signature after the "
        "TenantScope() parameter, or put TenantScope() in the router dependencies",
        """
Gates such as SubscriptionActive, Credits, Entitled and OrgRole resolve the
organisation from the bound tenant. FastAPI solves decorator dependencies
before endpoint parameters, so `dependencies=[Depends(require(...))]` next to
a TenantScope() parameter runs the gate with no tenant bound and every call
fails with "organization context required".
""",
    ),
    # Public API 1.0 boot refusals (spec Appendix A): reserved.
    _landed(
        "SANDLOOM-B008",
        "route-policy",
        "boot",
        "a route is neither authenticated nor public(), is both, or gives no reason",
        "authenticate the route (module_router() does it, or CurrentUser / "
        'CurrentService), or declare public(reason="..."); never both',
        """
Model E (ADR-0009) denies by default: every route is authenticated unless it
says public(reason=...). A route with both an authenticator and public(), or
public() without a reason, is ambiguous and refused at startup.
""",
    ),
    _landed(
        "SANDLOOM-B009",
        "write-store-ambiguous",
        "boot",
        "a route injects several writable sessions without writes() or an opt-out",
        'declare writes("<database>") on the route, or '
        "allow_multi_db_write(secondaries=..., reason=...)",
        """
The write store is inferred statically: DbSession / db() means the module's
primary database, one Database("x") means x. With several writable sessions
the route must name its write store, which also holds its idempotency,
audit and outbox records.
""",
    ),
    _entry(
        "SANDLOOM-B010",
        "guarantee-unsupported",
        "boot",
        "the write store lacks a feature the route defaults need",
        "configure a write store whose driver provides the feature, or opt the "
        "route out of the default that needs it",
        """
The default route guarantees (durable idempotency, audit, outbox) need
features of the write store; a store without them cannot hold the records in
the same transaction, so startup refuses instead of a request failing later.
""",
    ),
    _entry(
        "SANDLOOM-B011",
        "underived-store-write",
        "boot",
        "a non-transactional store is injected into a route with defaults",
        "write through the route's write store and project into the other "
        "store, or declare the reviewed opt-out",
        """
A store without transactions cannot commit with the request unit, so its
writes would carry none of the route's derived guarantees.
""",
    ),
    _landed(
        "SANDLOOM-B012",
        "projection-contract",
        "boot",
        "a projection breaks its convergence contract",
        "give the target the conditional_write feature, start every key and "
        "snapshot_key with tenant_id, let one source own each column, use "
        "full_state mappers with nullable versions on Denormalized sources, "
        "and use delta mappers only for an in-database projection under the "
        "durable inbox",
        """
Projections converge only under one model: per-aggregate
versions, one owning source per column, full-state events, delta
events only where the durable inbox makes them exactly once, and
denormalised fields serialised through a local locked snapshot with
nullable versions and tenant-first keys (C-PROJ-06).
""",
    ),
    _landed(
        "SANDLOOM-B013",
        "multi-store-waiver",
        "boot",
        "an invalid allow_multi_db_write declaration",
        "list only secondary databases the route actually writes, never the "
        "write store itself, and give a reason",
        """
allow_multi_db_write is the reviewed best-effort 1PC opt-out:
secondaries commit first and the write store last.
""",
    ),
    _landed(
        "SANDLOOM-B014",
        "money-effect-outside-write-store",
        "boot",
        "a money effect sits in an opted-out secondary store",
        "move the money effect into the route's write store",
        """
An opted-out secondary has no atomicity and no loss guarantee; a money effect
there could commit without its dedupe record or be lost.
""",
    ),
    _landed(
        "SANDLOOM-B015",
        "event-definition",
        "boot",
        "an invalid Event class",
        "use a versioned channel (<module>.<event>.vN), fields from the closed "
        "set of wire shapes (the error names the field path and the allowed "
        "alternative), one producer class per channel, defined in the "
        "producing module; rename a field called channel, meta, publish or "
        "wire_schema, or keep the wire key with an alias: via: str = "
        'Field(alias="channel")',
        """
Event classes are checked when they are defined and registered at startup:
the channel must be versioned, a channel has one producer and the producer
lives in the module that owns the channel.
An event payload is plain data from a closed set of wire shapes, checked at
every depth when the class is defined: str, int, finite float, bool, None,
UUID, datetime, date, time, timedelta, Decimal, an Enum, a Literal, Any (an
opaque JSON value); X | None; unions of Literal / Enum members none of which
reads another's published value; list, tuple, set / frozenset of scalars and
dict[str, ...]; pydantic BaseModel DTOs; unions of DTOs only discriminated by
a Literal tag field (Field(discriminator="kind")). Refused, with the field
path and the fix: a union of scalars whose members read the same value
(int | str, UUID | str, float | int: use one type, or a discriminated DTO),
an undiscriminated union holding a DTO or a container (add a discriminator),
a callable discriminator, a DTO overriding __init__ or __new__ (use
@model_validator(mode="after")), mode="before" / "wrap" validators over a DTO
and mode="plain" validators (use mode="after"), custom serializers
(SerializeAsAny included) and computed fields, a wire name that does not
round-trip (serialization_alias or validation_alias alone, AliasChoices,
AliasPath, an empty one: use Field(alias=...)), two fields with one wire name
(or a field named like another's wire name where the model reads by name), a
model_config option that changes the published JSON or its reading
(ser_json_*, val_json_bytes, val_temporal_unit, coerce_numbers_to_str,
regex_engine, use_enum_values, polymorphic_serialization, json_encoders,
json_schema_mode_override, allow_inf_nan=True, or any option the closed set
does not list: drop it), a float that may be NaN or infinite (a DTO's needs
allow_inf_nan=False), an excluded field without a default, dataclasses,
TypedDicts, NamedTuples, RootModels, unparametrised generics, and non-JSON
scalars (bytes, URLs, paths: use str). Each refused shape breaks the reader:
it ignores a newer producer's key at every depth (the same .vN may gain an
optional field) and must return what a constructed event holds, with the
same value and type.
The names channel, meta, publish and wire_schema are the Event API and are
refused as field names at class definition. A field may carry a wire name
(Field(alias=...)): publish() emits the alias, the exported schema names it,
and every consumer, view or projection reads it back by the alias.
The wire-schema annotation "x-sandloom-default" is the framework's mark of a
field with a default (the compatibility check trusts it): a json_schema_extra
that sets it, on a field or a nested model, is refused.
""",
    ),
    _landed(
        "SANDLOOM-B016",
        "consumer-definition",
        "boot",
        "an invalid @on consumer",
        "take exactly the event as the only parameter, use a unique name per "
        "module, and bind the tenant from a UUID tenant field",
        """
@on(E) registers through register_event_consumer with all its options; a
handler whose parameter is not E, a duplicate consumer name or a tenant field
that does not exist on E is refused.
""",
    ),
    _landed(
        "SANDLOOM-B017",
        "authz-subject-missing",
        "boot",
        "an access check that binds an account has no of= subject",
        "state the account: of=Account.user(), of=Account.org(param=...) "
        "(a route under /orgs/{...}) or of=Account.bound_tenant()",
        """
An access check whose declaration binds an account (its generated class takes a
required of=, and the atom's __sandloom_atom__ literal binds account_type /
account_id or names a claim fact) cannot guess the account: a default could
check another account than the one the route means. Billing's generated
Subscribed, SubscriptionActive, Credits, Feature and WithinLimit are such
checks today. The generated signature makes of= keyword-only and required:
leaving it out is Python's TypeError naming of= (a type checker flags it
first); a value that is not an Account raises this code.
""",
    ),
    _landed(
        "SANDLOOM-B018",
        "contract-definition",
        "boot",
        "an invalid @contract class",
        "keep the provider stateless (no __init__, no instance attributes), "
        "make members async, give every @command an idempotency_key, and "
        "inherit only from bases inside the module package",
        """
Contract providers are stateless classes registered with register_service;
the same class serves local and remote calls.
""",
    ),
    _landed(
        "SANDLOOM-B019",
        "capability-replay",
        "boot",
        "a token issuer, intent or money route has the wrong idempotency guard "
        "or an intent route a request session",
        "give token-issuer and operation-intent routes an explicit "
        "idempotency_guard(scope=..., fail_closed=True, store_response=False) "
        "(mode X); an intent route takes no request-session dependency; a "
        'money route (sensitive("money")) uses durable=True or that mode X guard',
        """
A token or a bearer URL must never be replayed from storage: those routes
re-run authorization on every retry (mode X) and the effect's own record
keeps the effect single. A money route never relies on a
replay-only or fail-open guard: an ambiguous COMMIT would re-run the effect
(the check that replaced the class-F one, ADR-0009).
""",
    ),
    _landed(
        "SANDLOOM-B021",
        "driver-conflict",
        "boot",
        "a selected driver or capability name has two providers",
        "uninstall all but one package; to change a built-in's behaviour, publish "
        "another driver name and select it in INFRA",
        """
Drivers are found by name: `<capability>.<driver>` in the `sandloom.drivers`
entry-point group. Python gives installed packages no order, so a name with two
providers has no defined winner. Startup refuses a name INFRA selects when two
packages publish it, or when a package publishes the name of a built-in driver.
A built-in cannot be replaced silently: another behaviour is another name.
""",
        docs="docs/infrastructure/write-a-driver.md",
    ),
    _landed(
        "SANDLOOM-B022",
        "driver-load-failed",
        "boot",
        "a selected driver or capability cannot be used",
        "fix or reinstall the package named in the message, or select another driver",
        """
INFRA selected a driver or capability whose package failed to import, whose entry
point is not a subclass of the capability's contract (or not a `CapabilitySpec`),
which declares no `contract_version` or declares one that is not the integer major
of the capability (a string such as "v1" is a driver written before majors were
integers; another integer is a driver for another major), or whose capability states
no readable major. A driver marked `development_only` (the `memory` drivers) is
refused in production, with no accepted risk to lift it. A driver that cannot load
cannot serve, so startup stops with the cause. An unselected package is never
imported.
""",
        docs="docs/infrastructure/write-a-driver.md",
    ),
    _landed(
        "SANDLOOM-B023",
        "experimental-capability-refused",
        "boot",
        "an experimental capability or an experimental driver is configured in "
        "production",
        "remove it from INFRA, or accept the risk with "
        'SANDLOOM_ACCEPTED_RISKS=["experimental_capability"] (a capability) or '
        '["experimental_driver"] (a driver)',
        """
An experimental capability's contract may change in any release. Running one in
production is a weakening, so the deployment accepts it by name and every start
reports it.

A driver has a tier (`sandloom doctor` and /diagnostics/infra show it):
`experimental` implements the contract, `beta` passes its conformance kit in CI
against the real service, `stable` adds reconnect after an outage and the auth
options. An experimental driver in production is refused with this code unless
SANDLOOM_ACCEPTED_RISKS has `experimental_driver`; a beta driver logs one
startup warning; a stable one is silent. A `development_only` driver (`memory`)
is refused in production whatever its tier, with no risk to accept
(SANDLOOM-B022). A driver package states its tier with the class attribute
`tier` (default `experimental`).
""",
        docs="docs/reference/configuration.md",
    ),
    _entry(
        "SANDLOOM-B024",
        "sql-dialect-missing",
        "boot",
        "a configured SQL database has no SQL dialect renderer, or its URL "
        "names a DBAPI SQLAlchemy does not know or a synchronous one",
        "install the driver package that provides the renderer for that "
        "database, or point the database at one Sandloom renders (PostgreSQL, "
        "SQLite) through an async DBAPI (postgresql+asyncpg, sqlite+aiosqlite)",
        """
Modules write the portable forms of sandloom.sdk.data (CaseInsensitiveText,
partial_index, search_index, conflict_insert, transaction_lock), and each
database's SQL dialect renderer turns them into that database's SQL. Renderers
are found by the SQLAlchemy dialect name in the sandloom.sql_dialects
entry-point group; the sandloom package ships PostgreSQL and SQLite. Without
one, the first table or statement that uses a form would fail, so the process
does not start. The settings check only the URL's shape
(<dialect>+<dbapi>://); this check, at boot, also refuses a DBAPI SQLAlchemy
has no dialect class for and a synchronous one, since the driver builds async
engines only.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B025",
        "sql-dialect-incompatible",
        "boot",
        "a SQL dialect renderer or DBAPI adapter of another contract version, "
        "or one that declares a feature or capability the kernel does not "
        "define or keeps to itself",
        "upgrade the driver package that ships the renderer or adapter, or "
        "remove the unknown feature or capability",
        """
A SQL dialect renderer (the sandloom.sql_dialects entry-point group) states
the contract version it implements; a renderer without one is version 1. The
kernel loads only renderers of its own version, so a renderer never answers a
question it does not know. A renderer may declare only the database
capability's renderer features (skip_locked, transaction_locks, snapshot_reads,
readonly_transactions, arrays, fulltext_search, json_path, json_contains,
list_aggregates):
anything else would be advertised to modules without a meaning. It never
declares concurrent_writers, which the kernel derives from its serial_writers
fact. A renderer
that declares a feature form's feature (arrays, fulltext_search, json_path,
json_contains, list_aggregates) must also write the form: array_type,
fulltext_index_options, fulltext_document, fulltext_match, json_path,
json_contains, aggregate_list and aggregate_list_type. A DBAPI
adapter (sandloom.driverkit.DbapiAdapter) states its contract_version the same
way. Outside the kernel it may claim only read_only_policy and
reconnect_backoff: merged_begin, raw_executor and connection_recovery drive
asyncpg's API and SQLAlchemy's private state, so only the kernel's adapters
claim them.
""",
        docs="docs/infrastructure/write-a-driver.md",
    ),
    _entry(
        "SANDLOOM-B026",
        "row-security-missing",
        "boot",
        "tenant_rls, system_url, require_system_channel or "
        "DATABASE_SYSTEM_URL on a database instance whose database has no row "
        "security, or a system channel on another database than its instance",
        "remove those options from the instance (its tenant isolation is then "
        "the ORM guard only, application-enforced), or run it on a database "
        "with row security (PostgreSQL)",
        """
With tenant_rls the database itself confines every statement to the bound
tenant: the SQL dialect renderer writes the policy DDL, the per-transaction
binding and the startup role checks (its row_security()). The system channel
is the privileged path around those policies, so it needs them too. A
database whose renderer has no row security (SQLite) cannot enforce any of
it, and running on would promise isolation nothing provides. Without these
options TenantScoped isolation there is the ORM guard alone; startup says so
with a warning, and the strict production profile refuses such an instance.
The system channel is the instance's own database reached as a privileged
role, so a channel URL naming another database (a SQLite file next to
PostgreSQL) is refused whatever the options say.
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-B027",
        "snapshot-reads-missing",
        "boot",
        "a read scope needs one snapshot (SnapshotReads, "
        'isolation="repeatable_read") on a database instance without the '
        "snapshot_reads feature",
        "use PlannedReads (a fresh snapshot per statement) for the route or "
        "read_scope, or run its database on one with snapshot reads "
        "(PostgreSQL)",
        """
SnapshotReads and read_scope(..., isolation="repeatable_read") promise that
every read of the scope sees one snapshot, so the reads agree with each other.
The database gives that promise only where its SQL dialect renderer declares
the snapshot_reads feature: PostgreSQL and a SQLite file do, an in-memory SQLite
test engine does not. Reading without the
snapshot would return data that may never have existed together, so the scope
is refused instead: at startup for a route declaring SnapshotReads when the
default database lacks the feature, and before any I/O when a scope's read unit
opens on another database without it. A read-only unit on a database without
readonly_transactions is not refused: the read-only scope and the ORM read
guard are its only guard there.
""",
        docs="docs/modules/database/units.md",
    ),
    _entry(
        "SANDLOOM-B028",
        "schema-from-models",
        "boot",
        "sandloom migrate on a database that takes its schema from the models "
        "(SQLite), or such a database whose tables differ from the models",
        "after a model change, move the SQLite file away or start the app with "
        "sandloom dev run, which sets the file aside and builds a fresh one; "
        "write and apply migrations against a PostgreSQL DATABASE_URL",
        """
The migration chains are PostgreSQL's DDL history (row-security policies,
clock_timestamp() defaults, trigram indexes), so a database whose SQL dialect
renderer says schema_from_models (SQLite) runs none of them: sandloom migrate
refuses it, except `sandloom migrate databases`, which only lists. The app and
the worker build that database's schema at startup with metadata.create_all
over every mapped table, the kernel's included. create_all creates a missing
table and never alters an existing one, so a file whose tables differ from the
models (a column, its nullability, an index or a unique constraint) is refused
at startup with each difference named, instead of failing on the first
statement that touches it. Only DB_RECREATE_ON_MODEL_CHANGE=true, which
sandloom dev run sets for the app it serves, changes that: the file and its
WAL are renamed to <file>.stale-<UTC time> and a fresh file is built. No
table is dropped, the environment alone never triggers it, a worker never
does it, and production ignores the setting. The data is not migrated.

Restart the workers, beat and any other process on the file after a recreate.
A process that held the old file open would go on writing to it under its new
name, so each process remembers the file it opened and refuses a connection
once the path names another file (or none): DatabaseFileReplaced, naming the
file and telling you to restart that process.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B029",
        "development-database-in-prod",
        "boot",
        "ENVIRONMENT=prod on a database that serves development and tests only "
        "(SQLite), without the accepted risk development_database_in_prod, or "
        "under PRODUCTION_PROFILE=multi_tenant_strict",
        "point DATABASE_URL at a production database (PostgreSQL); a deployment "
        "that knowingly runs on SQLite sets SANDLOOM_ACCEPTED_RISKS="
        '["development_database_in_prod"] (refused under the strict profile)',
        """
A SQLite database is one file on one host: no replication, no row security
(tenant isolation is the ORM guard only), its schema built from the models with
no migration path, and writers serialised on one lock. Its SQL dialect renderer
says development_only, so a production process refuses it at startup,
build-free, before any connection. A deployment that accepts these limits names
the accepted risk; it is logged at every start like every accepted risk. The
strict production profile refuses it even when accepted, as it refuses any
database without row security.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B030",
        "database-server-too-old",
        "boot",
        "the database server is older than its SQL dialect renderer supports",
        "upgrade the database server (PostgreSQL 14 or newer, SQLite 3.38 or newer)",
        """
Each SQL dialect renderer states the oldest server version it supports; the
SQL it writes (ON CONFLICT, RETURNING, advisory locks, SQLite's built-in JSON
functions) needs it. The check
runs on the engine's first connection, before any statement.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B031",
        "read-only-sessions-unguarded",
        "boot",
        "DB_READ_ONLY_SESSIONS=true on a default database that has neither "
        "read-only transactions nor a client read-only policy for its DBAPI",
        "set DB_READ_ONLY_SESSIONS=false (read-only routes then use DbSession), "
        "or run the database on one with read-only transactions (PostgreSQL, "
        "SQLite)",
        """
ReadOnlyDbSession promises that a route declared read-only cannot write. Two
things keep that promise: the database's read-only transaction, where its SQL
dialect renderer declares the readonly_transactions feature, and a client
policy that refuses writes, locking reads and raw statements before they are
sent, where the DBAPI adapter has one (asyncpg). PostgreSQL and SQLite
(PRAGMA query_only) have the first. A database with neither would run the
session's writes, so the
setting is refused: at startup, build-free, and when the first read-only
session factory is built.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B032",
        "sqlite-unavailable",
        "boot",
        "a SQLite database the driver cannot open: in memory, without an async "
        "DBAPI in its URL, or without aiosqlite installed",
        "point the database at a file, sqlite+aiosqlite:///<path>.db, and "
        "install the sqlite extra: pip install 'sandloom[sqlite]'",
        """
The sqlalchemy driver serves SQLite through aiosqlite, for development and
tests. An in-memory database (sqlite://, :memory:, mode=memory) has no WAL and
exists once per connection, so a second unit, the outbox relay or a worker
would each see another, empty database: it is refused, except the engine a
test builds on one shared connection, and it never advertises snapshot_reads
or transaction_locks. A URL without +aiosqlite names a blocking DBAPI, and
aiosqlite is an optional dependency (the sqlite extra), so both are refused
before the first connection with what to change.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B033",
        "database-feature-missing",
        "boot",
        "a module needs a database feature the instance it runs on lacks",
        "run the module on a database whose SQL dialect renderer declares the "
        "feature (PostgreSQL declares arrays, fulltext_search, json_path, "
        "json_contains, list_aggregates and transaction_locks), or move the "
        "module off the form",
        """
A database feature belongs to the instance: its SQL dialect renderer declares
what its database can do. A module that needs one, because its tables are built
with an Array column or a fulltext_index, or because it declares
CapabilityRequirement("database", features=...), is refused when it loads on an
instance that lacks it, naming the module, the form (and table), the feature and
the instance. Without the refusal the module would load and fail at its first
statement, or its table would not be created (SQLite builds its schema from the
models). The forms used inside statements (matches, json_path, json_contains,
transaction_lock) are covered by the declaration, which sandloom check
requires (SANDLOOM-C030); without it they refuse when compiled (SANDLOOM-R015).
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-B034",
        "foreign-owner-registration",
        "boot",
        "a module registers an access fact, a claims contributor or a "
        "<m>.claims.v1 / <m>.facts.v1 contract under another module's name, "
        "or an access-bearing contract it is not the provider of, or one of "
        "them is registered outside a module's registration",
        "register the fact, contributor or contract from the module whose "
        "short name it carries (its register() or setup=); give an access "
        "fact the registering module as owner_module and drop owner= that "
        "names another module; to serve another module's access-bearing "
        "contract, assign it in the composition root: "
        "create_app(access_providers={contract: module})",
        """
The kernel stamps a fact's owner_module and a claims contributor's owner
into provenance (claims_sources), resolves claim-mode facts by them, and
serves <owner>.facts.v1 and <owner>.claims.v1 under them. A module that could
register under another module's name would answer that module's facts and
write claims in its name. So the owner of each of these registrations must
be the short name of the module being registered (the entry-point name,
else the last segment of its import path): a different name, and a
registration made when no module is registering (a direct call on the core
from a startup task or the composition root), refuse the module's load and
the boot. Over RPC a consumer reads facts from the <m>.facts.v1 binding and
drops, with a logged SANDLOOM-B034 warning, any fact described under
another owner_module.

A contract that decides access is access-bearing: a key of
create_app(access_providers=...), a contract whose implementation carries
@access_check methods (in every process, a provider-only one included), or
the contract a generated access atom asks (tenancy's OrgRole asks
tenancy.membership.v1; billing's SubscriptionActive and Credits ask
billing.entitlements.v1; a third-party atom its own). It is registered
in-process only by the module its first segment names (from its installed
distribution when one provides a module of that name) or by the module the
composition root assigns, both checked by import path: an app module named
like the assigned or the first-segment module is not it. Anyone else refuses
that module's load; a registration classified later refuses the
boot. In a split deployment the SERVICE_BINDINGS entry, pinned to the
provider's service_id, is the assignment. Every other contract name keeps the
first-registrant rule.
""",
        "docs/advanced/security-model.md",
    ),
    _entry(
        "SANDLOOM-B035",
        "token-issuer-obligation",
        "boot",
        "the token issuer's startup contract is broken: an issues_tokens "
        "module cannot end its sessions on an emergency block (no durable "
        "consumer of core.auth.user_blocked.v1, or refresh_sessions=False "
        "contradicted), or the composition cannot honour its "
        "claim_authorities (no map with an issuer loaded, an authority neither "
        "loaded nor bound, a non-critical authority of a claim with no "
        "fallback, an issuer field given to another module, an issuer with no "
        "or an optional claims contributor, an issuer mismatch)",
        "give the issuer a durable consumer of core.auth.user_blocked.v1 that "
        "ends the user's refresh sessions, or declare "
        "define_module(..., refresh_sessions=False) and remove what the "
        "refusal names; in the root that composes the issuer pass "
        "create_app(claim_authorities={...}) and point "
        "SANDLOOM_COMPOSITION_ROOT at that root (the refusal names the booted "
        "root, and an installed root whose map names the issuer); fix the "
        "entry the refusal names (the path, the composition, critical=True, or "
        "the issuer entry)",
        """
block_user (any service) revokes the user's access tokens and publishes
core.auth.user_blocked.v1. Access tokens expire, but refresh sessions live on:
the module that mints tokens (issues_tokens=True) must end them when the
event arrives, in a durable consumer, or lifting the block would revive
them. An issuer that holds no refresh sessions says so explicitly with
refresh_sessions=False (recorded in module.snapshot.json, never inferred from
an absent consumer); startup verifies the declaration against what the module
registers: a route whose path names "refresh", a table whose name contains
"refresh" or "session", or its own consumer of core.auth.user_blocked.v1
contradicts it and refuses the boot (ADR-0012 decision 5).

The issuer mints only the claims the composition root assigned
(create_app(claim_authorities={key: module, ..., "issuer": module}),
ADR-0014): a protected claim (roles, permissions, tenant_ids, email,
email_verified, the billing claims and every key the map names) is kept only
from its authority, the module loaded from the assigned import path or its
<m>.claims.v1 binding. Startup refuses, naming the key and the module:

- a composition that loads a token issuer (issues_tokens=True) with no map at
  all (the lean root sandloom.main assigns nothing), so every login would be
  refused (503). The root that composes the issuer must pass
  create_app(claim_authorities={"issuer": ..., ...}); point
  SANDLOOM_COMPOSITION_ROOT at it (an app's own <app>.asgi). The refusal
  names the booted root, and suggests an installed root only when that
  root registered a map naming this issuer (entry point group
  sandloom.composition_roots: sandloom_standard.main registers the
  standard map, as the shipped image and profiles set it);
- in the issuing process, an authority neither loaded nor bound (an assigned
  path that names no module, a typo, is reported this way, with "a typo of
  '<loaded path>'?" when it is close to a loaded one), loaded under its name
  from another path, or loaded without a claims contributor;
- a non-critical authority (contributor critical=False, or binding
  "critical": false) of a claim not declared fail-safe (decision 7: only a
  key whose every reader escalates or answers indeterminate when it is
  absent; its local authority declares it with
  add_claims_contributor(..., fail_safe=[...]), the root with
  Authority(..., fail_safe=True), the only declaration of a remote
  authority; roles, permissions, tenant_ids and the issuer's fields never
  are);
- an issuer field (email, email_verified) assigned to a module other than the
  map's issuer, or in a map without an issuer: the issuer writes them itself,
  through the same mint check (a map with an issuer that names none assigns
  them to it);
- in the issuing process, an issuer that registers no claims contributor or
  registers it critical=False: the issuer fields have no other writer and no
  fallback (decision 7);
- an issues_tokens module that is not the map's issuer, or the map's issuer
  loaded without issues_tokens=True;
- an Authority(name, module=path) whose name is not the module's public
  name: the map keeps name as the name the authority is verified, bound and
  asked under, so it must be the entry-point name path is installed under
  (Authority('acme', module='sandloom_identity') when it is installed as
  identity is refused: write Authority('identity', module='sandloom_identity')),
  a name that is not an identifier, or two entries naming one module
  differently. A path that is not installed keeps the declared name: its last
  import segment is not its name.

A root's default map (sandloom_standard.main) keeps only the entries whose
module is composed. When it leaves its issuer out (not loaded here) and
another module issues tokens, the refusal names the left-out issuer: that
composition needs its own root with its own map.
""",
        "docs/advanced/security-model.md",
    ),
    _entry(
        "SANDLOOM-B036",
        "settings-collision",
        "boot",
        "one environment name is declared twice: by the kernel and a loaded "
        "module's settings, or by two loaded modules",
        "rename the module's setting: a module's environment names start with "
        "its prefix (INVENTORY_ for inventory); two modules that need one "
        "value each declare their own name",
        """
A module declares its settings with define_module(..., settings=Model): each
field's alias is the environment name it reads. Every name has one owner, so
a value never configures two things at once and `sandloom config dump`,
redaction and the typo check know whose it is. After the modules load, the
kernel compares the names the kernel Settings and every loaded module declare;
a name declared twice refuses the boot in every entry point that builds the
composition (the app, the worker and beat, `sandloom migrate`, the composed
operator CLIs), naming both owners (ADR-0015 decision 3).
""",
    ),
    _entry(
        "SANDLOOM-B037",
        "capability-unavailable",
        "boot",
        "a module requires an infrastructure capability its composition cannot "
        "serve: no instance, no driver, a missing feature, or the driver's "
        "package is not installed (or fails to import)",
        "install what the refusal names (pip install sandloom-celery, "
        "pip install sandloom-redis), select a driver for each instance the "
        "composition leaves unselected, or select in INFRA an installed driver "
        "that advertises the features the module requires",
        """
A module requires an infrastructure capability that the composition cannot
serve: an instance is not configured, its driver is not registered, it lacks a
required feature, or its package is not installed. Install the package the
message names, select a driver in INFRA, or select one that advertises the
features the module requires.
The kernel checks this at load without importing a driver or opening a
connection, and refuses every unmet requirement of the module at once. An
optional requirement only warns. The instances the kernel itself uses
(database, cache, event bus, security atomic store) are never filled in
automatically: the composition or INFRA selects them, and startup names each
one that is missing. The docs link below describes capabilities, drivers and
features.
""",
        "docs/infrastructure/index.md",
    ),
    _entry(
        "SANDLOOM-B038",
        "fact-owner-missing",
        "boot",
        "an access-fact policy or fake names no valid owner module",
        'state the module that registers the fact: Entitled("subscription.active", '
        'owner="billing"), fake_access_fact(name, value, owner="billing")',
        """
An access fact is identified for authorization by its owner module and its
name, never by its name alone: two modules may name a fact alike, and only the
module the policy means may answer it. Entitled(fact_name, owner=...) and
fake_access_fact(name, value, owner=...) therefore take owner= as a required
keyword. Leaving it out is Python's TypeError naming owner (a type checker
flags it first); None, a non-string, an empty string or a string that is not a
module name (a Python identifier) raises this code when the policy is built,
at import, before any request. The policy accepts only that module's fact:
registered in this process by that module, or described by that module's
bound <owner>.facts.v1. Another module's fact of the same name never satisfies
it; an owner neither loaded nor bound answers 501 fact_unregistered, an owner
whose contract cannot be reached 503 fact_owner_unavailable, both
indeterminate, so a negation never turns them into an allow.
""",
        "docs/modules/http/authorization.md",
    ),
    _entry(
        "SANDLOOM-B039",
        "operator-capability-unavailable",
        "runtime",
        "an operator command's owner cannot be confirmed to provide what the "
        "command needs: no owner is assigned, its public name is unknown, its "
        "<owner>.security.v1 is neither local nor bound, the contract lacks a "
        "method or has it with another shape, this service may not call it, "
        "or the owner answered with another shape",
        "assign the owner in the composition root's claim_authorities "
        "(Authority('<name>', module='<import path>')), run the command where "
        "the owner is loaded or bind <owner>.security.v1 in SERVICE_BINDINGS, "
        "add the method to the owner's <owner>.security.v1 with the shape the "
        "refusal names (or do it at the external provider), or grant the "
        "method in RPC_ALLOWED_CALLS",
        """
An operator command (sandloom security ..., sandloom admin ...) acts on what a
module owns: sessions, accounts, credentials and the email-to-user lookup
belong to the token issuer, platform-administrator roles to the authority of
the roles claim, tenant members to the authority of tenant_ids. The kernel
names none of them: it reads the candidate owner from the composition root's
claim_authorities map (the whole declaration, also in a process of a split
that does not load the owner) and asks that module's <owner>.security.v1.

A claim authority is a candidate, not proof: the module that writes roles may
read them from LDAP and have no way to grant one. So before the first side
effect, a dry run included, the command confirms each capability by describe:
the method is in the owner's contract, read from the local schema when the
owner runs in this process, else from the bound provider's live describe
(GET /_sandloom/rpc/<owner>.security.v1). It refuses, with exit status 1 and
nothing done, when the map assigns no owner for the key; when the owner's
public name is unknown here (a module neither installed nor loaded in this
process: declare it as Authority('<name>', module='<import path>'), its
last import segment is not its name); when <owner>.security.v1 is neither
registered here nor in SERVICE_BINDINGS; when the contract has no such method
(an external identity provider cannot reset a password: do it there, or add
the method to the owner); when this service's RPC_ALLOWED_CALLS entry does
not grant the method, or the provider answers 403; or when the provider
cannot be described. The refusal names the command, the claim-map key, the
owner module and its import path, the contract, the missing method and the
fix.

A method that is there must also have the shape the kernel calls it with
(sandloom.core.cli.operator_owner.OPERATOR_METHOD_SHAPES): the parameters it
sends, in order (an extra parameter must be optional), and an answer whose
every value the command can read (a narrower answer is fine). The refusal
names both, "incompatible end_sessions: expected (list[uuid], str, str, str)
-> {affected: int, ended: list[...]}, got ... -> int": type the owner's
method with DTOs, not dict[str, Any]. The command also checks each answer
where it reads it, before its next step; an answer of another shape stops it
with this code, the batch and the --operation-id named. The owner stores its
answer for that operation, so a resume with the same --operation-id stops at
the same place: fix the owner's method, then run with a new --operation-id
(what is already done is done again, harmlessly).

sandloom admin create and admin invite act on the account and its
administrator role in one unit (create_platform_admin,
take_over_platform_admin, a set-password link the issuer mints only for an
administrator it knows), so the issuer and the owner of roles must be one
module. With two owners they are refused before anything is read or
written, never half done: create the account at the issuer, then run
sandloom security grant-admin, which reads the issuer and writes the roles
owner and works across two modules.
""",
        "docs/operate/operator-reference.md",
    ),
    _entry(
        "SANDLOOM-B040",
        "operator-owner-substitution",
        "runtime",
        "the service an operator command would call for <owner>.security.v1 "
        "is not the owner the claim map names: its binding names another "
        "service than the owner's other bindings, or its describe states "
        "another provider, or its answer is not bound to the pinned service",
        "bind <owner>.security.v1 to the owner's own service (the service_id "
        "of its other bindings, e.g. <owner>.claims.v1), and register the "
        "contract from the module the claim map names",
        """
An operator command calls the owner the composition root's claim_authorities
names, never a stand-in: a binding of <owner>.security.v1 that points at
another service would hand session revocation or an administrator grant to
whoever answers there. Before the first side effect the command checks that
the binding is pinned to a service_id, that it is the same service_id as the
owner's other bindings (<owner>.claims.v1 and every other <owner>.*), that
the describe answer is bound to that service (the pair key, ADR-0004), and
that the describe states the provider import path the claim map names; in
one process, that the local contract was registered from that import path. A
mismatch refuses the command with exit status 1 and nothing done.
""",
        "docs/operate/operator-reference.md",
    ),
    _entry(
        "SANDLOOM-B041",
        "kernel-capability-refused",
        "boot",
        "module code resolved or required a kernel-facing capability "
        "(atomic_store, lease, broadcast)",
        "use the module-facing API built on it (sandloom.sdk: cache, "
        "idempotency_guard, the event bus through the outbox), or a "
        "module-facing capability",
        """
A kernel-facing capability (its CapabilitySpec says kernel_only) serves the
kernel's own guarantees: the security marks and idempotency records
(atomic_store), the beat and sweep leases (lease), the contract-cache shadow and
the volatile bus (broadcast). Its keys and channels are the kernel's, so a module
that reached it could forge or clear a security mark or steal a lease. The kernel
reaches it through the registry's provider door; a module's CapabilityRef,
Capability(...) dependency, get_core().capability(...) or CapabilityRequirement
naming it is refused, the requirement when the module loads.
""",
        "docs/adr/0016-kernel-ports-and-driver-packages.md",
    ),
    _entry(
        "SANDLOOM-B042",
        "unknown-driver-option",
        "boot",
        "an INFRA instance carries an option its driver does not accept",
        "fix the option name the refusal lists (the accepted keys are named, "
        "with the nearest one), or remove it",
        """
Every key of an INFRA instance except driver is passed to the driver as an
option, and each driver declares the options it accepts. A key it does not
declare (urll for url, bukcet for bucket) is refused at startup instead of
being ignored, because an ignored option leaves the driver on its default (a
cache on localhost, a bucket nobody named). The refusal names the instance, the
driver, every unknown key, the accepted keys and, for a near miss, the key you
probably meant. A value of the wrong type or a missing required option is a
different refusal and reads as the driver's own options error.
""",
        "docs/infrastructure/configure.md",
    ),
    _entry(
        "SANDLOOM-B043",
        "environment-unset-remote-database",
        "boot",
        "ENVIRONMENT is not set and a configured database is not on this machine",
        "set ENVIRONMENT=prod for a deployment, or ENVIRONMENT=dev (or test) to "
        "develop against that database",
        """
ENVIRONMENT left unset reads as dev: no production validator applies and the
interactive docs are exposed. That is the setting of a development machine, so
it is allowed only against a database on this machine: 127.0.0.1 or another
loopback address, localhost, a unix socket or a file database. A deployment
that forgot ENVIRONMENT and reaches any other host does not start, in the app,
the worker, the scheduler and every `sandloom` command that boots the
configuration. The check accepts only what it can show is local: a `dsn` or
`service` query parameter, which can name any host, is refused, and so is a
non-file url that names no host. It reads DATABASE_URL and the url of every
INFRA database instance the way the app does, and for a PostgreSQL url the
libpq variables that fill in what it leaves out: PGHOST when it names no host,
PGHOSTADDR when it carries no hostaddr, and any PGSERVICE when it names no host
(a service entry can name any host). The driver reads these from the process
environment only, so one that only .env holds can refuse a local database. The
message names the setting and the host or parameter, never the url, which
carries credentials.
Left unset, a token from `sandloom dev token` is not accepted either. Setting
ENVIRONMENT, to prod or, for development against that database, to dev or
test, ends it. Without the refusal, a missing ENVIRONMENT would silently turn
off every production check of a deployment.
""",
        "docs/infrastructure/configure.md",
    ),
    _entry(
        "SANDLOOM-B020",
        "ambiguous-module",
        "boot",
        "a requested module name has two providers (two installed packages, "
        "or an installed package and a local module)",
        "uninstall the package or remove (rename) the local module; with two "
        "installed packages, uninstall one of them",
        """
A module's name keys its tables, migration chain, channels and contracts:
the name of its `sandloom.modules` entry point for an installed package, else
the last segment of its import path. SANDLOOM_MODULES may name a module by
either, so one name must have one provider. The loader resolves the list
before anything loads and refuses a requested name that two installed
distributions register, or that an installed package and an app-local module
(`app.modules.identity` next to `sandloom-identity`) both carry. The message
names both providers. An unrequested duplicate is reported only when an
application asks for it.
""",
        "docs/modules/index.md",
    ),
    # --------------------------------------------------------------- runtime
    _entry(
        "SANDLOOM-R001",
        "missing-tenant",
        "runtime",
        "a tenant-scoped operation ran with no tenant bound",
        "add a TenantScope() parameter to the endpoint (after authentication), "
        "use bind_tenant(id) in workers, or unscoped() for system work",
        """
TenantScoped models fail closed: a read, update or delete without a bound
tenant raises instead of returning every tenant's rows. The message names
the model and the route that hit it.
""",
    ),
    _entry(
        "SANDLOOM-R002",
        "unit-of-work-required",
        "runtime",
        "db(), an event publish or record_audit ran outside a Unit of Work",
        "call it inside a request handler, a contract method, an @on consumer "
        "or a task; elsewhere open a unit with `async with open_uow(...)` "
        "(sandloom.sdk.data)",
        """
db() returns the session of the innermost open unit; outside any unit there
is none. The outbox row commits with the business change; without a
transaction there is nothing to commit with, so the guarantee cannot hold and
the call raises. required=False (with a `# sandloom: best-effort` marker) is the
explicit lossy form of an effect.
""",
    ),
    _entry(
        "SANDLOOM-R003",
        "event-schema-missing",
        "runtime",
        "an event was published on a channel with no registered schema",
        "declare an Event class for the channel in the module's events.py",
        "Every versioned channel needs a schema in every profile (dev = prod). "
        "See SANDLOOM-C017 for the static check.",
        "docs/reference/event-contracts.md",
    ),
    _entry(
        "SANDLOOM-R004",
        "event-payload-invalid",
        "runtime",
        "an event payload does not match its channel's schema",
        "fix the payload (every violation is listed) or roll the channel to a "
        "new version when the shape changes",
        "publish_event validates the payload inside the transaction, so an "
        "off-schema event never reaches the outbox.",
        "docs/reference/event-contracts.md",
    ),
    _entry(
        "SANDLOOM-R005",
        "service-unavailable-in-deployment",
        "runtime",
        "a contract is neither provided locally nor bound remotely",
        "declare it in consumes= (the loader then reports it at startup), bind "
        "it in SERVICE_BINDINGS, or degrade explicitly",
        (
            "core.get_service raises 501 "
            "ServiceUnavailableInDeployment; see SANDLOOM-C019."
        ),
    ),
    _entry(
        "SANDLOOM-R006",
        "unhandled-exception",
        "runtime",
        "an endpoint raised an unhandled exception",
        "read the original exception shown with this error",
        """
Production answers an opaque 500 internal_error. The test client re-raises the
original exception (type, message, fix) instead, so the assertion shows the
cause; tests that assert a 500 opt out with
`@pytest.mark.sandloom_allow_server_errors`.
""",
    ),
    # Public API 1.0 runtime errors (spec Appendix A): reserved, H1 (WS-A).
    _landed(
        "SANDLOOM-R007",
        "multi-store-write",
        "runtime",
        "a second unit of the request tried to write",
        "do all of the request's writes in its write store unit; a second "
        "store is written only under allow_multi_db_write(...)",
        """
One writer per request: the first unit that writes becomes the writer and a
write by any other unit (later, concurrent, nested or in a child task) is
refused before it reaches the cursor.
""",
    ),
    _landed(
        "SANDLOOM-R008",
        "nested-or-concurrent-unit",
        "runtime",
        "a unit, read scope or connection started where the unit rules forbid it",
        "finish the open unit before starting another (or before "
        "external_call / release_check); open no unit while an external call "
        "or the release check runs",
        """
Nested committing units, overlapping units in an operation-intent route, and
any unit, read scope or checkout during an external_call() or
release_check() are refused, so no transaction spans a PSP call or the
authority re-read. A window also refuses to open
(503, Retry-After) after a remote contract call of the request got no answer
from its provider for an attempt (a timeout, a transport failure): its
provider unit may still be running. Retry the request with the same
Idempotency-Key; the command replays or waits for the running one.
""",
    ),
    _landed(
        "SANDLOOM-R009",
        "money-effect-without-dedupe",
        "runtime",
        "a money effect ran without an effect dedupe record",
        "key the effect with its own dedupe record (ledger key, intent key, "
        "command log) in the same unit",
        "ADR-0009 item 11: a money effect must be single by its own record, "
        "not only by the request's idempotency key.",
        docs="docs/adr/0009-route-policy-and-session-freshness.md",
    ),
    _landed(
        "SANDLOOM-R010",
        "idempotency-key-required",
        "runtime",
        "a sensitive write was called without an Idempotency-Key (428)",
        "send an Idempotency-Key header with the request",
        "A money write whose effect has no dedupe record answers 428 without "
        "an Idempotency-Key, so a retry can never repeat it.",
    ),
    _landed(
        "SANDLOOM-R011",
        "step-up-required",
        "runtime",
        "a security-sensitive route needs a fresh authentication (401, RFC 9470)",
        "re-authenticate (step-up) and retry with the new token",
        "security routes require a recent authentication; the 401 carries the "
        "RFC 9470 challenge.",
    ),
    _landed(
        "SANDLOOM-R012",
        "intent-release-unchecked",
        "runtime",
        "an operation-intent route answered 2xx outside the two release "
        "cases, or release_check() lacked the authority",
        "call release_check(account, authority=...) after the last external "
        "call, then commit exactly one unit with one write (issue), or return "
        "the stored value without an external call (issued retry)",
        """
The release rule is enforced at response time: a 2xx that matches neither the
issue case nor the issued-retry case is discarded, so a bearer URL never
leaves without the re-check. An organization account needs the authority
re-read.
""",
    ),
    _landed(
        "SANDLOOM-R013",
        "concurrent-session-use",
        "runtime",
        "db() (or the unit's session) was used from a task that does not own the unit",
        "open the child task's own unit: `async with open_uow() as session:`",
        """
db() returns the session of the innermost unit and refuses a task that does
not own it (complete rule). Passing a session object to another task is
unsupported; session methods, sync_session methods, attribute assignments and
cursor executions from such a task are detected on a best-effort basis.
""",
    ),
    _entry(
        "SANDLOOM-R014",
        "services-unreachable",
        "runtime",
        "a sandloom command cannot reach a backing service (the database or an "
        "INFRA instance)",
        "start the dev services: `uv run sandloom dev up` (then `uv run sandloom "
        "dev status` shows the ports and URLs), or start your own servers and set "
        "DATABASE_URL (and the INFRA urls) to them",
        """
The command connected to the DATABASE_URL or the INFRA instance url (cache,
broker) it was given and nothing answered, or the server refused the login.
The CLI prints one line instead of the driver's traceback; add --debug (or set
SANDLOOM_DEBUG=1) to see the traceback.

Usual causes:

- the dev services are not running: `uv run sandloom dev up` starts them (it
  never happens on its own; with `--services external` it starts nothing: start
  your own servers and set DATABASE_URL and the INFRA urls);
- `.env` points elsewhere: `sandloom dev up` writes this checkout's URLs into
  the marked block of `.env`, and a DATABASE_URL or INFRA
  exported in the shell wins over `.env` (the CLI warns when they differ);
- the container runs but its port is not published to the host (seen with
  Docker Desktop): `sandloom dev up` checks from the host and recreates it.
""",
    ),
    _entry(
        "SANDLOOM-R016",
        "nested-writer-refused",
        "runtime",
        "a second writer of the same task began on a database whose writers "
        "are serial (SQLite) while the task holds the write lock on another "
        "connection that is not one of its open units",
        "open the nested write inside the task's unit (it then runs as a "
        "savepoint of it), do it in the caller's unit, run it after the "
        "caller commits, or run the database on PostgreSQL",
        """
SQLite has one writer at a time: every unit that may write begins BEGIN
IMMEDIATE and holds the database's write lock until it ends. A local contract
call, a saga step or a child open_uow() inside a unit of the same task, on
the same database instance, runs as a SAVEPOINT on the caller's connection
and commits with it (docs/infrastructure/database.md, "Nested units commit
with their caller"). What cannot nest still would wait for its own task until
busy_timeout: a writer opened while the lock is held by a connection that is
not one of the task's open units (a bare session, a connection outside a
unit, a second engine on the same file). The driver refuses it at once
instead. The refusal is per task: a unit in another task still waits its
turn. PostgreSQL runs both units side by side.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-R015",
        "sql-form-unsupported",
        "runtime",
        "a portable SQL form the database cannot write",
        "run the module on a database whose renderer writes the form "
        "(PostgreSQL writes all of them), or add the form to the renderer",
        """
A portable form of sandloom.sdk.data refused instead of running other SQL: a
partial index that cannot be restricted would index every row, and a
transaction lock that cannot be taken would leave a check-then-act section
unprotected. SQLite, for development and tests, has no substring-search index
(the index is skipped), and its transaction lock is the unit's own write lock
(BEGIN IMMEDIATE): transaction_lock refuses in a read-only unit and on an
in-memory test database.
""",
        docs="docs/infrastructure/database.md",
    ),
    _entry(
        "SANDLOOM-R017",
        "unsealed-claims",
        "runtime",
        "a token mint received protected claims, provenance or the claim "
        "policy marker outside a sealed collect_claims result, a service "
        "token carried one, or collect_claims got an issuer or an issuer "
        "session it cannot verify",
        "mint a user token with create_access_token(data=..., "
        "claims=await core.collect_claims(user_id, issuer=<your "
        "contributor>)), data holding only the envelope (sub, token_type, "
        "auth_time); a token with no user rights with create_service_token; "
        "a test token with "
        "as_user or mint_test_token (sandloom.sdk.testing)",
        """
Protected claims (roles, permissions, tenant_ids, email, email_verified, the
access-granting billing claims and every key the composition root's
claim_authorities assigns), the tenant selectors (tenant_id, org_id),
claims_sources, claims_sources_failed, cpv and UserContext's structural
fields reach a token only through the merge that checks each key against its
assigned authority (ADR-0014 decision 5, owner answer #13). collect_claims
returns that result sealed and read-only; a hand-assembled dict carrying any
of them, a spread or copy of the sealed result, or a data key overriding one
of its claims is refused at the mint.

collect_claims takes the issuer as one of its own registered claims
contributors (the module that registered it is the issuer, never a name), and
an issuer session only from the token issuer claim_authorities names. It takes
no claim value from its caller: every claim, the issuer's email and
email_verified included, is what a registered contributor returned.

create_service_token is the limited path: it refuses every key above and
stamps an empty provenance and the current cpv, so the token authenticates
and every Role, Perm, platform and TenantScope gate denies it (403). The
kernel test authority (as_user, mint_test_token, sealed_claims) exists only
while the sandloom.sdk.testing plugin or the framework's test harness is
active; anywhere else it refuses.
""",
        docs="docs/advanced/security-model.md",
    ),
    _entry(
        "SANDLOOM-R018",
        "tenant-upsert-refused",
        "runtime",
        "tenant_upsert refused the model, the rows or the column lists it was given",
        "pass a plain TenantScoped model that has a unique key including "
        "tenant_id, rows of plain values that all name the same columns "
        "(never the tenant), and update= attributes that are neither the "
        "tenant column nor part of the primary key",
        """
tenant_upsert (sandloom.sdk.data) builds the whole statement itself, so it
accepts only what it can turn into one that stays inside the bound tenant.
It refuses, before anything is sent: a model that is not TenantScoped, is part
of an inheritance hierarchy, maps its tenant attribute to a column not named
tenant_id, has a column that is not exactly sqlalchemy.Column, declares a
conflict resolution of its own (a <dialect>_on_conflict* option on a column, a
constraint or an index: SQLite's sqlite_on_conflict* is the one that exists, and
its REPLACE deletes the row that holds the key, whichever tenant owns it; a
REPLACE clause is also refused when the model is defined, SANDLOOM-R019), or
has no unique key that includes the tenant column (several: name one with
conflict_on=[...]; a DEFERRABLE key is no candidate, PostgreSQL cannot use it
as the arbiter); a statement that would read a tenant table (a column default,
onupdate or type bind_expression that selects from one); a row that is not a
mapping, names an attribute that is not a plain column of the model, names the
tenant column, names a
column twice or carries a SQL expression (a plain value is bound as a
parameter; an expression never is); rows that do not name the same columns, or
leave out the conflict key or an updated column (it would be written as its
default); an update list that is empty or names the tenant column or a primary
key column.

The tenant is never a value of a row: it is the bound tenant, bound with the
tenant column's own type. The conflict target includes the tenant column, so a
row of another tenant is never the one that conflicts, and the update is
`SET column = excluded.column WHERE tenant_id = <bound tenant>` for the listed
columns only. Every other unique key acts as on a plain insert: a primary key
or another unique key that another tenant's row holds is the database's
integrity error (it shows that the key exists). PostgreSQL runs that check
outside row-level security, so a policy does not hide it: do not reuse a key
across tenants. A foreign key from a tenant table to another tenant table must
pair tenant_id on both sides, (tenant_id, parent_id) -> parent(tenant_id, id):
a model that declares one without it is refused when it is defined
(SANDLOOM-R020).

The conflict check reads the options the model's table declares, never the live
schema: a SQLite table that was created with PRIMARY KEY ... ON CONFLICT REPLACE
outside the model (a migration, hand-written DDL) while the model declares none
is not seen, and its REPLACE deletes the row of any tenant. Keep a REPLACE
clause out of the schema of a tenant table.

Outside unscoped(), the cursor guard admits a conflict insert on a tenant table
only for the statement tenant_upsert marked and built, and only when its SQL is,
text for text, the one the kernel's builder writes from the parts of that
statement and the bound tenant is the value of every row; any other one stays
refused with UnsafeTenantOperationError (ADR-0018, decision 6). Inside
unscoped() the guard does not apply: that is the trusted system path.
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-R019",
        "tenant-model-replace",
        "runtime",
        "a TenantScoped model's table declares a REPLACE conflict clause",
        "remove the REPLACE clause (sqlite_on_conflict, "
        "sqlite_on_conflict_primary_key, sqlite_on_conflict_unique) from the "
        "table's primary key and unique keys, and resolve a duplicate in code or "
        "with tenant_upsert",
        """
SQLite's ON CONFLICT REPLACE on a primary key or a unique key
(sqlite_on_conflict="REPLACE" on a PrimaryKeyConstraint or UniqueConstraint,
sqlite_on_conflict_primary_key or sqlite_on_conflict_unique on a column)
resolves a uniqueness conflict by deleting every row that holds the key and
inserting the new one. The key belongs to the whole table, so the row deleted
may be another tenant's: the database does it, and the INSERT the guard sees
carries only the bound tenant's own values, so neither the tenant guard nor a
row-level security policy can stop it.

A model that maps such a table is refused when it is defined, wherever the
option is written: __table_args__, a column of mapped_column or Column, a
Table mapped imperatively, a mixin, or the base table of an inheritance
hierarchy (every table of the mapper is read). A constraint or a column added
to the table of a TenantScoped model afterwards is refused when it is attached.
The value is matched as text, in any case: "replace" counts. The check reads
the spelling and not the option, so sqlite_on_conflict_not_null="REPLACE",
which swaps a NULL for the column default and deletes nothing, is refused too.
The other
conflict resolutions (IGNORE, FAIL, ABORT, ROLLBACK) do not delete a row and
are not refused here; tenant_upsert still refuses a table that declares any
of them (SANDLOOM-R018).

Only the declared options are read. A table created with the clause outside
the model (a migration, hand-written DDL) or an option set on a table after
its model was defined, by writing to dialect_kwargs, is not seen; the live
schema is never inspected. Keep a REPLACE clause out of the schema of a tenant
table.
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-R020",
        "tenant-model-foreign-key",
        "runtime",
        "a foreign key between TenantScoped tables does not pair tenant_id on "
        "both sides",
        "declare it as the composite key (tenant_id, <column>) -> "
        "parent(tenant_id, <referred column>): ForeignKeyConstraint(['tenant_id', "
        "'<column>'], ['parent.tenant_id', 'parent.id']), with "
        "UniqueConstraint('tenant_id', 'id') on the parent; for a joined "
        "subclass declare the key on its base table, and point a key to a joined "
        "subclass at the base table",
        """
A foreign key from a TenantScoped table to another TenantScoped table (the
same table included) that does not pair tenant_id on both sides lets a row of
one tenant reference a parent row of another: the database checks the
reference outside row-level security, takes a KEY SHARE lock on the parent row,
and answers with an integrity error exactly when the parent is missing. A
tenant can so probe, and lock, the rows of another tenant, and an ORM insert
of its own rows is enough.

Such a model is refused when it is defined; the table that is defined second
runs the check, so the order of the model files decides nothing, and a foreign
key added to a TenantScoped table afterwards is refused when it is attached.
Both tables must carry a tenant column, the column named tenant_id or the one
the attribute tenant_id maps (mapped_column("org_id")), and the fix names the
columns the models use and the tables as declared, schema included. A reference
to a table that is not TenantScoped is no reference to a row of a tenant and is
not refused. A foreign key declared on a table that is not TenantScoped (an
association table, say) that points at a tenant table is not read either:
give it a tenant column and pair it yourself.

A joined subclass table (a TenantScoped subclass with a table of its own)
holds no tenant column: it joins the row of its base table. It is a tenant
table all the same. The one key it may have without tenant_id is the inherit
key, the one whose columns are exactly the inherit condition of the mapper: its
primary key to the primary key of the table it inherits from. Any other key
from it (a second key from a primary key column to the base included), or to
it, is refused: declare the key on the base table, and point
a key to a joined subclass at the base table. The reverse shape, a TenantScoped
model that inherits a model that is not TenantScoped, keeps the tenant column
on the subclass table: its base table has none, and the error names the
subclass table.

The key must pair the tenant column of the child with the tenant column of the
parent:

    class Child(TenantScoped, Base):
        __tablename__ = "children"
        __table_args__ = (
            ForeignKeyConstraint(
                ["tenant_id", "parent_id"],
                ["parents.tenant_id", "parents.id"],
            ),
        )

    class Parent(TenantScoped, Base):
        __tablename__ = "parents"
        __table_args__ = (UniqueConstraint("tenant_id", "id"),)

The database then refuses a parent of another tenant as a missing parent, and
the parent's unique key (tenant_id, id) is what the key points at. A schema
that already has the single-column key needs a migration that adds the unique
key and swaps the constraint.
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-R021",
        "tenant-model-tenant-type",
        "runtime",
        "a TenantScoped model's tenant column is not one plain mapped Column of the "
        "plain Uuid type",
        "map the attribute tenant_id to one Column of the model's own tables, "
        "with no synonym, hybrid_property, expression or comparator of its own, "
        "and declare it as SQLAlchemy's Uuid, the type the TenantScoped mixin "
        "gives it: drop the TypeDecorator, UserDefinedType or variant",
        """
The tenant guard finds the tenant column by the attribute tenant_id of the
model, binds a plain uuid.UUID to it, checks it, and trusts that the database
stores it. Two things are refused when the model is defined, and so is a
tenant_id column added to its table afterwards.

The shape. The attribute tenant_id of a TenantScoped model must be a mapped
column over exactly one Column of a table the model maps, with the default
comparator, and no table of the model may have another column called tenant_id
(the cursor guard finds a column by name). A synonym, a hybrid_property or a
plain descriptor named tenant_id, a column_property over an expression
(a function of the column, type_coerce), a comparator of its own, and a concrete
subclass that does not map the column all leave the guard, the foreign-key
check (SANDLOOM-R020) and the type check reading a column other than the one a
statement binds, so the model is refused for the shape.

The type. The tenant column, in any of the tables of the model, must be exactly
sqlalchemy.Uuid (or its PostgreSQL spelling sqlalchemy.UUID), and so must every
dialect variant of it. A TypeDecorator, a UserDefinedType, a subclass of Uuid or
a variant of one (Uuid().with_variant(Mine(), "sqlite")) runs its own code on
the value as it is bound, in process_bind_param or bind_expression, so it can
write a tenant other than the bound one in a statement that the guard has
already admitted, and rewrite the criterion that filters a read. This covers
tenant_upsert, which binds the tenant with the column's own type.

Use the defaults: Uuid() and UUID() store a uuid.UUID natively on PostgreSQL
and as CHAR(32) on SQLite. Other settings of Uuid pass the check, and the
database may still not compare them: Uuid(native_uuid=False) fails scoped
reads on PostgreSQL, and Uuid(as_uuid=False) fails on SQLite.
""",
        docs="docs/modules/database/multi-tenancy.md",
    ),
    _entry(
        "SANDLOOM-R022",
        "undeclared-planner-operation",
        "runtime",
        "a planner read (Reads.one, Reads.page, ...) of an operation that no loaded "
        "module declares",
        "declare the operation at module level in the module that owns its entity "
        "(for instance in services/operations.py, imported by the module's api or "
        "services); for an entity no module package holds, call "
        "core.register_operations(op) in the setup= of a module that reads it",
        """
The planner compiles a read operation (ReadOperation, ListOperation, JoinRead)
on its first use. An operation that a module declares is found when the module
loads (define_module discovery), planned at startup, tied to its module and
listed in /diagnostics/core. An operation built where no module declares it,
inside a handler or in a helper no module imports, would be compiled lazily on
its first request with none of that, so Reads(core).one(op, ...) refuses it with
UndeclaredOperation (a PlanningError). The check runs once per adapter and
mode, on the first plan of the operation, never on the cached path, and it is
skipped for a handle on a fixed adapter (Reads(core, adapter=...)) and for
session_reads(db()), which runs on the unit's own session.

Fix. Put the operation at module level, in services/operations.py or another
file of the module that owns the entity, and import that file from the module's
api.py or services so discovery sees it. Discovery reads module variables, and
one level of a tuple, list or dict. It only registers an operation whose entity
is defined inside the module's package. An operation over a table no module
package holds (a kernel table, an app-level shared model) is never discovered:
register it explicitly with core.register_operations(op) in the setup= of the
module that reads it. In a test, build the operation, then call
ModuleAPI(core).register_operations(op) before reading it.
""",
        docs="docs/modules/database/units.md",
    ),
    _entry(
        "SANDLOOM-R023",
        "invalid-planner-operation",
        "runtime",
        "a declared read operation (ReadOperation, ListOperation, JoinRead) whose "
        "own arguments contradict each other",
        "correct the declaration the message names: key arguments, order_by, "
        "join= with via=, max_limit, and no lock= on a declared operation",
        """
A read operation is a frozen declaration, and it checks itself when it is built,
before any entity or database is looked at. It raises InvalidOperation (a
PlanningError) for a declaration that cannot mean anything:

- by= is empty on a plain ReadOperation (a ListOperation or JoinRead may have
  no by=);
- lock= is set: a lock needs a read-write Unit of Work, so keep it on db() with
  select(...).with_for_update(...);
- a JoinRead without join= and via=, or with neither by= nor join_by=;
- a ListOperation without order_by=, with join= but no via= (or the reverse),
  with max_limit below 1, or with more optional and prefix filters than the
  limit (each combination is its own statement);
- an argument name used twice across by=, join_by=, optional= and prefix=;
- join_by=, join_where= or joined_fields= given without join=.

Fix. Change the declaration as the message says. The message names the
operation. A declaration that is well formed but does not match the table it
reads is SANDLOOM-R024.
""",
        docs="docs/advanced/execution-planner.md",
    ),
    _entry(
        "SANDLOOM-R024",
        "planner-schema-mismatch",
        "runtime",
        "a declared read operation that does not fit the entity or the schema it reads",
        "change the declaration or the model so they agree: a key, order_by or "
        "filter column that exists, a pydantic result whose fields the entity "
        "has, an index for a keyset page, a ForeignKey for a join",
        """
The planner plans every declared operation against its entity when the app
boots (and on first use for one declared late). It raises OperationSchemaMismatch
(a PlanningError) when the declaration and the schema disagree, so the app does
not start, or the read does not run, rather than return a wrong or unbounded
result. It also is the code of a bare PlanningError, which a third-party
execution adapter may raise. The message names the operation and the first
violation:

- the entity is not a mapped class, a key, filter, order_by or via= name is not a
  (single) column, or a result field has no attribute on the entity;
- result= is not a pydantic model;
- tenant_scoped= says something other than the entity's TenantScoped base;
- an order_by column is nullable (a keyset page needs NOT NULL columns), or the
  equality filters and the order are not the leading columns of an index while
  require_index is true (a page would sort every matching row);
- a prefix filter is not on a string column;
- a join with no ForeignKey from via= to the other entity's one-column primary
  key (a join is never guessed), a join that could repeat rows, or a JoinRead
  whose by= is not a primary or unique key.

Fix. Change the declaration or the model. For a missing index, add it in a
migration of the module that owns the table, or declare require_index=False for
a small bounded table. An operation whose own arguments contradict each other
is SANDLOOM-R023.
""",
        docs="docs/advanced/execution-planner.md",
    ),
    _entry(
        "SANDLOOM-R025",
        "planner-no-execution-adapter",
        "runtime",
        "a planner read on a database whose driver offers no execution adapter",
        "use a database driver that supports declared operations, or read this "
        "table through db() instead of the planner",
        """
A declared operation runs on the execution adapter of the database it names
(provider.planner_adapter()). A database driver that offers none, or an
AsyncSession whose bind is not an async engine (adapter_for_session), raises
NoExecutionAdapter (a PlanningError) instead of falling back to some other
read path.

Fix. Name a database whose driver provides a planner adapter (the built-in
SQLAlchemy drivers do). For a database that cannot, read through db() or the
driver's own surface. The message names the database and its driver.
""",
        docs="docs/advanced/execution-planner.md",
    ),
    _entry(
        "SANDLOOM-R026",
        "invalid-planner-read-scope",
        "runtime",
        "a planner read handle or route used where its read scope does not allow it",
        "open the handle where the message says: a read-only scope for "
        "repeatable_read, UowReads inside a Unit of Work, one read scope per route",
        """
Planned reads run in a read scope: PlannedReads or SnapshotReads on a read-only
route, UowReads inside a Unit of Work, or Reads(core) built by hand. A use the
scope cannot honour raises InvalidReadScope (a PlanningError) rather than run
outside its transaction. The cases:

- Reads(...) built with neither a core nor an adapter;
- an isolation other than read_committed or repeatable_read;
- repeatable_read inside a Unit of Work (the unit's isolation applies) or
  without a shared read-only scope;
- a UowReads handle used after its unit closed, or in another request or task;
- an operation declared on another database than the one the unit governs
  (there is no cross-database transaction);
- a route that declares PlannedReads together with SnapshotReads, or
  PlannedReads together with a Unit of Work (get_db, a named database).

Fix. Take the handle from the scope that is open now: UowReads inside a write
route, PlannedReads or SnapshotReads on a read-only one, never both.
""",
        docs="docs/advanced/execution-planner.md",
    ),
    _entry(
        "SANDLOOM-R027",
        "planner-unencodable-cursor-value",
        "runtime",
        "a keyset value of a type a page cursor cannot carry",
        "order a page by columns of a supported type (str, int, bool, float, "
        "Decimal, UUID, date, datetime)",
        """
A page cursor carries the last row's order_by values, tagged and signed.
UnencodableCursorValue (a PlanningError) is raised when one of them has a type
the cursor has no tag for, so the page is refused rather than the value
stringified into a cursor that would not round-trip.

Fix. Order the operation by columns of a supported type. The message names the
Python type that was refused.
""",
        docs="docs/advanced/execution-planner.md",
    ),
    # ------------------------------------------------------- tests/snapshots
    _entry(
        "SANDLOOM-T001",
        "route-snapshot",
        "test",
        "a module's routes.snapshot.json does not match its routes",
        "run `sandloom routes snapshot --write` and review the diff (it is the "
        "approval of every route's operation class)",
        """
Each module commits routes.snapshot.json: method, path, auth (public or
authenticated) and the policy object of every route it mounts. The diff is
the review of a route's exposure and policy. Kernel-mounted routes (ops
endpoints, the platform console's /api/v1/platform/<module>/*) are decided by
the kernel and are not part of module snapshots.

`sandloom generate` refreshes an L1 module's snapshot, but never over a WEAKER
policy (authentication removed or the route made public, a risk removed,
idempotency removed / no longer fail-closed / no longer durable, the session
check weakened, the automatic audit dropped, step-up removed or relaxed, an
authorization dependency removed): it fails before writing anything. Review
the change, then approve it explicitly with `sandloom routes snapshot --write`,
which names each weakening it approves; the snapshot diff is the record.
`sandloom test` only checks (a stale snapshot: run `sandloom generate`).
""",
        "docs/reference/routes.md",
    ),
    _entry(
        "SANDLOOM-T002",
        "migration-chain",
        "test",
        "a table or index is not created by its owning migration chain",
        "add a revision to the owning module's chain: "
        '`sandloom migrate new <module> "<message>"` (row-level security included)',
        """
The test harness builds tables from the models, production from the chains.
The owning chain of a table is the chain whose revisions create it; a table
no chain creates, or an index missing from its chain, passes the suite and
breaks production. The check reads the revisions' source: a revision names
each table and index literally (or a table through a module-level string
constant), as `sandloom migrate new` writes it; a name built at runtime, such as
an f-string in a loop, is not recognised.

The revisions are replayed in `down_revision` order, without a database: a
`create_table` adds a table, a `drop_table` removes it and a `rename_table`
renames it (a `downgrade()` is not read). A table the chain created and a later
revision drops is no longer the chain's, so a revision that drops a table no
model declares clears the problem.

On a test database that takes its schema from the models (SQLite) coverage
and ownership skip, with the reason: no chain runs there and no revision can
be written. `sandloom migrate upgrade-all` and `upgrade-core` run the coverage
check before they apply anything and refuse with this code, naming the
missing table or index and the `sandloom migrate new` command to write it
against PostgreSQL.
""",
    ),
    _entry(
        "SANDLOOM-T004",
        "contract-snapshot",
        "test",
        "a module's contracts.snapshot.json does not match its contracts",
        "run `sandloom generate` and review the diff; a breaking change of a "
        "released contract is a new major: restore `.vN` as released, run "
        "`sandloom generate --new-major <name>` (it copies the declaration to "
        ".v(N+1) beside it), then edit the copy",
        """
Each module commits contracts.snapshot.json: the describe document of every
sync contract it provides, and a `released` map (`{contract: revision}`).
`sandloom generate` writes it after comparing it with the committed one;
`sandloom test` only checks.

A contract in the `released` map is released: a breaking change of it fails
and nothing is written. Fix it with a new major beside the old one, in this
order: restore `m.x.v1` as released (the committed contracts.snapshot.json
shows what it was), run `sandloom generate --new-major m.x.v1` (it copies the
declaration to `m.x.v2`, in the file that declares it; the copy names the
same DTO classes, so copy a DTO the new major changes), then edit the copy. A
compatible change (an added method, an added optional parameter) is written
and moves the contract's revision up by one; `sandloom generate` computes the
number and nothing verifies it, so a hand edit changes only the number.

A contract the `released` map does not list is a draft: `sandloom generate`
rewrites it freely, no T004. A draft is never inferred from a missing file: a
contracts.snapshot.json written fresh (deleted, moved, never generated)
records every contract as released, so a lost file loosens nothing. Drafts
come from the commands that create them (`sandloom new`'s sample, `add
module`, `add contract`), from a contract added to an existing snapshot, and
from `sandloom generate --draft <contract or module>`, which writes the name
as a draft (visible in the diff) and refuses one that is released.
`sandloom release` marks every current contract and event of the project
released. A snapshot written before the marks existed has no `released` key:
its contracts count as released. `sandloom docs <contract>` shows the state.

Callers compare a bound provider's live describe with it (rolling upgrades);
`sandloom contracts check --against <snapshot>` reports breaking changes.
""",
    ),
    _entry(
        "SANDLOOM-T003",
        "module-not-deployed",
        "test",
        "a module is not deployed in a deploy profile (warning)",
        "`sandloom add deploy <module> --service <name>` writes the service, "
        "gateway route and bindings together",
        "A module absent from deploy/compose/microservices.yml is "
        "unreachable there; this is reported as a warning, not a failure.",
        "deploy/README.md",
    ),
    # Public API 1.0 test gates (spec Appendix A): reserved, H2 (WS-B).
    _landed(
        "SANDLOOM-T005",
        "event-schema-compat",
        "test",
        "a breaking change to an event schema on the same .vN",
        "add only optional fields to a released channel; anything else is a "
        "new major: restore `.vN` as released, run `sandloom generate "
        "--new-major <name>` (it copies the class to .v(N+1) beside it), then "
        "edit the copy (see the event-versioning guide)",
        "Only a released event is checked: module.snapshot.json lists the "
        "released channels in its `released` map (`{channel: revision}`), and "
        "an application's exported shared/events/<channel>.json carries "
        "`x-sandloom-released` (`0`: a draft). An event an existing snapshot "
        "does not mark is a draft: `sandloom generate` rewrites it freely, no "
        "T005. A draft is never inferred from a missing file: a "
        "module.snapshot.json written fresh (deleted, moved, never generated) "
        "records every event as released. Drafts come from the commands that "
        "create them (`sandloom new`'s sample, `add module`, `add event`), "
        "from an event added to an existing snapshot, and from `sandloom "
        "generate --draft <channel or module>` (written into the file, "
        "refused for a released one); `sandloom release` marks every contract "
        "and event of the project released. A snapshot written before the "
        "marks has no `released` key, so its events count as released. The "
        "events of an installed package always count as published: this "
        "application's exported copy of them is compared whatever the "
        "package marks, and a mark of the package that is not a revision is "
        "reported. A compatible change of a released event moves its "
        "revision up by one; `sandloom generate` computes the number. "
        "Compatibility is checked against the committed snapshot before "
        "`sandloom generate` writes anything, and by `sandloom test`, at every "
        "depth and in both directions (producers and consumers of one .vN "
        "deploy independently: a new reader accepts what an old producer "
        "sends, an old reader what a new producer sends). Any changed "
        "validation constraint is breaking: a narrowed one (a raised minimum, "
        "a new pattern) rejects an old producer's payload, a loosened one (a "
        "longer maxLength, a removed bound) a new producer's; so is a removed "
        "field, open model or not.",
    ),
    _landed(
        "SANDLOOM-T006",
        "migration-drift",
        "test",
        "the models differ from the head of their migration chain",
        'run `sandloom migrate new <module> "<message>"` and review the revision',
        "sandloom test compares the module's models with its chain head: the "
        "migration drift step for every chain, and each module's "
        "`assert_migrations_match_models` test (types, server defaults, and "
        "indexes as the database reflects them: access method, operator "
        "classes, sort order, included columns, condition) on PostgreSQL. "
        "SQLite builds its schema from "
        "the models and runs no chain, so this is what keeps the two equal.",
    ),
    _landed(
        "SANDLOOM-T007",
        "contract-stub-stale",
        "test",
        "a generated contract stub is out of date",
        "run `sandloom generate` to regenerate it (a compatible change) or make "
        "an incompatible change a new contract version",
        "Contract stubs in the shared DTO package are written by `sandloom "
        "generate` and never hand-edited; `sandloom test` fails on a stale one.",
    ),
    _landed(
        "SANDLOOM-T008",
        "public-api-baseline",
        "test",
        "the public API surface or a reference block changed",
        "review the change and refresh public_api_baseline.json "
        "(`uv run python tools/packaging/check_public_api.py --update`)",
        "public_api_baseline.json records every public name and signature "
        "and the gate fails when one changes without a refreshed baseline.",
    ),
    _landed(
        "SANDLOOM-T009",
        "beginner-tier",
        "test",
        "a module imports an advanced sandloom.sdk name without a marker",
        "use a tier 1 name, or in the module file made for it a tier 2 name, or "
        "mark the line `# sandloom: advanced <reason>`",
        "Two tiers need no marker. Tier 1, 29 names, is free in any file: the 24 "
        "code names of `sandloom.sdk` (`sandloom docs sandloom.sdk`), the four "
        "test helpers of `sandloom.sdk.testing` (`sandloom docs "
        "sandloom.sdk.testing`) and the `client` fixture, which lives in "
        "`sandloom.sdk.testing.plugin` (`sandloom docs "
        "sandloom.sdk.testing.plugin`). Tier 2, 12 names, is free only in the "
        "module file `sandloom add` writes for it, at the top of the module's own "
        "directory (`<module>/sagas.py`, not `<module>/api/sagas.py`): `Saga`, "
        "`SagaContext`, `step`, "
        "`local_step` and `start_saga` of `sandloom.sdk.sagas` in `sagas.py`; "
        "`Projection`, `SourceGroup`, `full_state` and `tombstone` of "
        "`sandloom.sdk.projections` in `projections.py`; `task` and `periodic` of "
        "`sandloom.sdk.tasks` and `open_uow` of `sandloom.sdk.data` in `tasks.py`. "
        "The same name in another file needs the marker, and so does every name "
        "outside both tiers. An application's modules keep to this: `sandloom "
        "check` (which `sandloom test` runs) reports an import that has no marker "
        "and says which file a tier 2 name is free in.",
    ),
    _entry(
        "SANDLOOM-T010",
        "periodic-tasks-need-a-beat",
        "test",
        "a module with periodic tasks has no beat in a deploy profile",
        "give the module's service its worker and beat: `sandloom add deploy "
        "<module> --service <name>` for an undeployed module, `sandloom add task "
        '<module> <name> --periodic "<cron>"` or `sandloom add deploy --refresh` '
        "for a deployed one (each writes <service>-worker / <service>-beat); "
        "in a hand-written profile, add one beat per broker and a worker "
        "consuming it",
        "A schedule (a @periodic task in <module>/tasks.py) runs only "
        "where a celery beat loads the module, and exactly one may: none "
        "and the task never runs, two and it runs twice. sandloom test's static "
        "schema & deploy step checks every deploy profile.",
        "deploy/README.md",
    ),
    _entry(
        "SANDLOOM-T011",
        "route-index",
        "test",
        "the route dispatch index disagrees with the linear scan, or one "
        "bucket holds half the routes",
        "a disagreement is a kernel bug in sandloom.core.http.route_index (report "
        "it); an oversized bucket means routes of several modules share a "
        "literal prefix longer than route_index.MAX_DEPTH (a kernel change) "
        "or one module owns half the app's routes under one prefix (give it "
        "distinct literal prefixes)",
        """
The app's router scans only the routes whose leading literal path segments
(up to MAX_DEPTH) can match the request. Dispatch must be identical to
Starlette's linear scan; a bucket that holds most routes makes the index
pointless for the paths it serves (performance, not correctness).
""",
    ),
    _entry(
        "SANDLOOM-T012",
        "redundant-index",
        "test",
        "a plain index duplicates the leading column(s) of a unique key",
        "remove `index=True` / the Index from the model (the message names the "
        "unique key that already covers it) and add a revision that "
        'drops it (`sandloom migrate new <module> "<message>"`); the TenantScoped '
        "tenant_id index is dropped for you when a unique key leads with "
        "tenant_id, so keep per-tenant keys tenant-first",
        """
A unique index on (a, b) serves every lookup a plain index on (a) would, so
the plain one is pure write cost. sandloom test's static `schema & deploy` step
reports it (sandloom.core.testing.static_checks), with no database.
""",
    ),
    _entry(
        "SANDLOOM-T013",
        "tenant-natural-key",
        "test",
        "a TenantScoped table has a key without tenant_id (warning)",
        'lead the key with tenant_id (UniqueConstraint("tenant_id", ...), or a '
        "surrogate id primary key); a key that is unique across tenants on "
        "purpose (a UUID aggregate id of another module, an operation key) "
        'carries info={"sandloom_global_unique": "<reason>"}',
        """
A key of a per-tenant table without tenant_id is unique across tenants: the
same user in two organizations collides, the tenant-filtered read misses the
other tenant's row and the insert fails on the key (a consumer dead-letters).
sandloom test's static schema & deploy step warns; a globally unique id is safe,
which no static check can tell.
""",
    ),
    _entry(
        "SANDLOOM-T014",
        "split-profile",
        "test",
        "the microservices profile breaks a split invariant",
        "`sandloom add deploy --refresh` re-derives the generated blocks (services, "
        "bindings, RPC_ALLOWED_CALLS, databases, gateway routes) from what the "
        "modules provide and consume; a problem outside them (a shared setting "
        "set per service, an issuer-only key elsewhere) is fixed by hand in "
        "x-common-env / the service's anchor",
        """
deploy/compose/microservices.yml must hold what the framework's own
profile holds: shared settings identical in every process (one INFRA),
signing material on the token issuer only, a database and a migrate one-shot
per service, the durable bus, SERVICE_BINDINGS exactly the contracts each
service consumes from another one (+ the issuer's remote claims),
RPC_ALLOWED_CALLS derived from them, its own RPC keys per service, liveness
never fed by peers, and a gateway that routes every route a service's app
serves (root-level `/` and `/{slug}` included: `location = /` and the
catch-all `location /`) to that service and never /_sandloom, /diagnostics or
/metrics. sandloom test's static schema & deploy step checks it
(sandloom.core.testing.deploy_profile); `sandloom add deploy` writes a profile that
passes, and refuses two services claiming the same route prefix, `/` or the
root-level parameter paths (deploy those modules together, or give them
distinct prefixes).
""",
        "docs/operate/split-into-services.md",
    ),
    _entry(
        "SANDLOOM-T019",
        "settings-gate",
        "test",
        "the settings a module declares, or a service's environment, break the "
        "static settings gate",
        "rename a new setting with its module's prefix (INVENTORY_ for inventory); "
        "run `sandloom generate` and review the settings record of "
        "module.snapshot.json; correct the module name, remove the variable or fix "
        "the literal value in the deploy profile's service",
        """
`sandloom check` and the schema & deploy step of `sandloom test` import every
module of the application (importing reads no environment and does no I/O) and
read the settings each declares with `define_module(settings=Model)`, without
running a process (ADR-0015 decision 7; SANDLOOM-B036 is the collision it also
reports). They refuse:
- a new setting whose name lacks the module's prefix (`INVENTORY_` for
  `inventory`); a name that `module.snapshot.json` records as `legacy` is
  grandfathered, a module without a snapshot grandfathers nothing;
- a module whose snapshot does not record its settings, or records a tier
  other than the one the code declares: `sandloom generate` writes the record,
  and a semantic setting that appears there is a reviewed change;
- in a deploy profile, a `SANDLOOM_MODULES` entry that is neither an installed
  module nor an importable package, a variable set for a module the service does
  not load, and a literal value the module's declaration refuses. A profile
  carries `${VAR:?...}` placeholders and no production secrets, so only names
  and literal values are checked; values are validated where the process starts.
A secret literal is never printed.
""",
        "docs/adr/0015-module-settings.md",
    ),
)

_BY_CODE = {e.code: e for e in CATALOGUE}
_BY_SLUG = {e.slug: e for e in CATALOGUE}

#: Exception class name -> code, for exceptions defined in packages that do
#: not carry an ``sandloom_code`` attribute themselves.
EXCEPTION_CODES: dict[str, str] = {
    "ModuleLoadError": "SANDLOOM-B001",
    "ModuleRegistrationError": "SANDLOOM-B006",
    "ModuleRegistrationConflict": "SANDLOOM-B006",
    "ContractTypeError": "SANDLOOM-B006",
    "GuardOrderError": "SANDLOOM-B002",
    "ContractBindingError": "SANDLOOM-B005",
    "StoreCapabilityError": "SANDLOOM-B010",
    "DriverConflictError": "SANDLOOM-B021",
    "DriverLoadError": "SANDLOOM-B022",
    "ExperimentalCapabilityRefused": "SANDLOOM-B023",
    "KernelOnlyCapabilityRefused": "SANDLOOM-B041",
    "UnknownDriverOptionError": "SANDLOOM-B042",
    "IncompatibleSqlDialect": "SANDLOOM-B025",
    "InvalidDbapiAdapter": "SANDLOOM-B025",
    "RowSecurityUnavailable": "SANDLOOM-B026",
    "SnapshotReadsUnavailable": "SANDLOOM-B027",
    "ReadOnlySessionsUnavailable": "SANDLOOM-B031",
    "SqliteUnavailable": "SANDLOOM-B032",
    "DatabaseFeatureMissing": "SANDLOOM-B033",
    "ForeignOwnerRegistration": "SANDLOOM-B034",
    "DriverUnavailableError": "SANDLOOM-B037",
    "CapabilityUnavailable": "SANDLOOM-B037",
    "OperatorCapabilityUnavailable": "SANDLOOM-B039",
    "OperatorOwnerSubstitution": "SANDLOOM-B040",
    "ModelSchemaDrift": "SANDLOOM-B028",
    "DatabaseFileReplaced": "SANDLOOM-B028",
    "NestedWriterRefused": "SANDLOOM-R016",
    "UnsealedClaimsError": "SANDLOOM-R017",
    "UndeclaredOperation": "SANDLOOM-R022",
    "InvalidOperation": "SANDLOOM-R023",
    "OperationSchemaMismatch": "SANDLOOM-R024",
    "PlanningError": "SANDLOOM-R024",
    "NoExecutionAdapter": "SANDLOOM-R025",
    "InvalidReadScope": "SANDLOOM-R026",
    "UnencodableCursorValue": "SANDLOOM-R027",
    "UnsupportedServerVersion": "SANDLOOM-B030",
    "UnsupportedSqlForm": "SANDLOOM-R015",
    "GateOrderError": "SANDLOOM-B007",
    "MissingTenantError": "SANDLOOM-R001",
    "UnitOfWorkRequiredError": "SANDLOOM-R002",
    "ServiceUnavailableInDeployment": "SANDLOOM-R005",
}


def lookup(key: str) -> ErrorCode | None:
    """The entry for a code (``SANDLOOM-B002``, ``B002``, ``b002``) or a slug."""
    raw = key.strip()
    if raw in _BY_SLUG:
        return _BY_SLUG[raw]
    code = raw.upper()
    if not code.startswith("SANDLOOM-"):
        code = f"SANDLOOM-{code}"
    return _BY_CODE.get(code)


def get(code: str) -> ErrorCode:
    """The entry for ``code`` (KeyError for an unknown code: a framework bug)."""
    entry = lookup(code)
    if entry is None:
        raise KeyError(code)
    return entry


def code_for_exception(exc: BaseException) -> str | None:
    """The catalogue code of ``exc`` (its ``sandloom_code``, else by class name)."""
    own = getattr(exc, "sandloom_code", None)
    if isinstance(own, str):
        return own
    for cls in type(exc).__mro__:
        if cls.__name__ in EXCEPTION_CODES:
            return EXCEPTION_CODES[cls.__name__]
    return None


def documentation_url(code: str) -> str:
    """Canonical catalogue permalink; accepts the same aliases as ``get``.

    Pure formatting: error reporting stays usable without network access.
    Retired codes keep their anchors, just as they keep their catalogue entries.
    """
    return f"https://sandloom.dev/docs/reference/error-codes/#{get(code).code.lower()}"


def render(
    code: str,
    what: str,
    *,
    where: str | None = None,
    fix: str | None = None,
    severity: str = "error",
) -> str:
    """One diagnostic in the standard format (see the module docstring).

    ``where`` is ``path:line`` (clickable), optionally followed by a
    route / model / symbol; ``fix`` defaults to the catalogue's fix.
    """
    entry = get(code)
    lines = [f"{severity}[{entry.code}]: {what}"]
    if where:
        lines.append(f"  --> {where}")
    lines.append(f"  fix: {fix or entry.fix}")
    lines.append(f"  docs: {documentation_url(entry.code)}")
    lines.append(f"  help: sandloom explain {entry.code}")
    return "\n".join(lines)


def fix_line(code: str) -> str:
    """``"fix: ... (sandloom explain SANDLOOM-xxxx)"`` — appended to exception
    messages.
    """
    entry = get(code)
    return (
        f"fix: {entry.fix} (sandloom explain {entry.code}; "
        f"{documentation_url(entry.code)})"
    )


def explain_text(entry: ErrorCode) -> str:
    """The long form ``sandloom explain`` prints."""
    lines = [
        f"{entry.code} [{entry.slug}] ({entry.kind})",
        "",
        entry.title,
        "",
        entry.explain,
        "",
        f"Fix: {entry.fix}",
        f"Docs: {documentation_url(entry.code)}",
    ]
    if entry.docs:
        lines.append(f"Source reference: {entry.docs}")
    if entry.planned:
        lines.append(
            f"Status: planned, nothing raises it yet; the check lands at "
            f"{entry.planned}."
        )
    return "\n".join(lines)


def render_catalogue_markdown(entries: Iterable[ErrorCode] = CATALOGUE) -> str:
    """The generated reference page (``docs/reference/error-codes.md``)."""
    out = [
        "# Error codes",
        "",
        "<!-- Generated from sandloom.core.error_codes at docs build (also"
        " `sandloom explain --markdown`). -->",
        "",
        "Every framework diagnostic carries a stable code. "
        "`sandloom explain <code>` prints the long form; `sandloom explain --list` "
        "lists them.",
        "",
        "| Code | Id | Kind | What | Fix |",
        "|---|---|---|---|---|",
    ]
    for e in entries:
        if e.retired:
            continue
        fix = e.fix.replace("|", "\\|")
        title = e.title.replace("|", "\\|")
        kind = f"{e.kind} (planned: {e.planned})" if e.planned else e.kind
        out.append(
            f"| [`{e.code}`]({documentation_url(e.code)}) | `{e.slug}` | "
            f"{kind} | {title} | {fix} |"
        )
    return "\n".join(out) + "\n"


def _validate() -> None:
    seen: set[str] = set()
    for e in CATALOGUE:
        if not _CODE_RE.match(e.code):
            raise ValueError(f"malformed error code {e.code!r}")
        if e.code in seen or list(_BY_SLUG).count(e.slug) > 1:
            raise ValueError(f"duplicate error code / slug {e.code} {e.slug}")
        seen.add(e.code)
        if e.planned and e.retired:
            raise ValueError(f"{e.code} cannot be both planned and retired")
    for name, code in EXCEPTION_CODES.items():
        if code not in _BY_CODE:
            raise ValueError(f"{name} maps to unknown code {code}")


_validate()


def planned_codes() -> tuple[ErrorCode, ...]:
    """Reserved codes whose check has not landed yet (``planned`` set)."""
    return tuple(e for e in CATALOGUE if e.planned)


__all__ = [
    "CATALOGUE",
    "EXCEPTION_CODES",
    "ErrorCode",
    "code_for_exception",
    "documentation_url",
    "explain_text",
    "fix_line",
    "get",
    "lookup",
    "planned_codes",
    "render",
    "render_catalogue_markdown",
]
