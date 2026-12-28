"""``sandloom add`` — generators that write code against the public API.

    sandloom add module <m> [--entity NAME | --empty] [--settings]
    a module (one example entity: model, route, event, test; or none)
    sandloom add event <m> <Name> [--field n:type ...]   append an event to
    <m>/events.py
    sandloom add contract <m> <name>              a provider in <m>/contracts.py and
    its DTO in <m>/schemas.py
    sandloom add contract-use <m> <contract>      declare that <m> consumes a contract
    and write its stub before the code imports it
    sandloom add consumer <m> <channel> [--field n:type ...]   a view and an @on handler
    sandloom add saga <m> <name>                  a saga with a typed command step
    sandloom add projection <m> <name>            a projection, its row model and
    migration
    sandloom add skills [--force]                 the app's agent skills (also from
    sandloom new)

Rules every generator keeps:

- it writes new files inside the module package only (``deploy`` writes the
  deploy profile); every generator but ``skills`` and ``deploy`` then runs
  ``sandloom generate``, which writes the generated files (snapshots, contract
  stubs and DTO copies in the shared DTO package, exported event schemas),
  so they are current after scaffolding;
- it never rewrites a hand-written file: ``sandloom add event`` (and a second
  ``contract`` / ``consumer``) only APPEND to their file, refusing a file
  that does not parse; any other existing target is written as ``*.new``;
- the code uses only the beginner tier of ``sandloom.sdk`` (SANDLOOM-T009), and
  tier 2 in the file named for it (``sagas.py``, ``projections.py``,
  ``tasks.py``); any other advanced name carries ``# sandloom: advanced <reason>``;
- ``module`` and ``event`` scaffold tenant-scoped (a ``TenantScoped`` table,
  ``tenant_id`` on the event); ``--no-tenant`` drops both, for an app without
  tenants. The choice is the developer's, never read from the environment or
  ``.env`` (a gitignored per-machine file would scaffold a table without
  row-level security into an app that is multi-tenant in production);
  ``add projection`` always keys its rows by tenant; ``add consumer`` gives a
  view it builds from ``--field`` alone (no producer schema yet) a ``tenant_id``
  too, unless ``--no-tenant``: a view of a found producer keeps that producer's
  required fields.

Every generator is run into a fresh app by the framework's tests and the
result must pass ``sandloom check`` and the app's own tests.
"""

from __future__ import annotations

from .cli import (
    _EXAMPLES as _EXAMPLES,
)
from .cli import (
    _parser as _parser,
)
from .cli import (
    _run as _run,
)
from .cli import (
    add_skills,
    main,
)
from .cli import (
    add_stack as add_stack,
)
from .cli import (
    created_names as created_names,
)
from .consumer import (
    _consumer_test as _consumer_test,
)
from .consumer import (
    add_consumer,
)
from .contract import add_contract, add_contract_use
from .event import add_event, event_channel, parse_fields
from .layout import (
    _GENERATE as _GENERATE,
)
from .layout import (
    FIELD_TYPES,
    GeneratorError,
    Layout,
    draft_options,
    layout,
    own_modules,
    run_generate,
)
from .module import add_module
from .projection import add_projection
from .saga import add_saga
from .task import add_task

__all__ = [
    "FIELD_TYPES",
    "GeneratorError",
    "Layout",
    "add_consumer",
    "add_contract",
    "add_contract_use",
    "add_event",
    "add_module",
    "add_projection",
    "add_saga",
    "add_skills",
    "add_task",
    "draft_options",
    "event_channel",
    "layout",
    "main",
    "own_modules",
    "parse_fields",
    "run_generate",
]
