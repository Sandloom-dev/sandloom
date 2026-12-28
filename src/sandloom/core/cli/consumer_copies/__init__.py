"""Consumer copies owned by the consuming distribution (ADR-0013, KB-20).

A module that ships as its own distribution (a top-level module package: the
framework's modules, an ecosystem module) holds what it consumes in a
reserved subpackage of its own package::

    <module>/_generated/contracts/<x_y_vN>.py            the stub
    <module>/_generated/contracts/<provider>_dto.py       the DTO copies
    <module>/_generated/contracts/<x_y_vN>.describe.json  the expectation

The module's ``consumes`` is the single source of the set (ADR-0013 decision
2). ``sandloom generate`` plans it twice:

- **before composition**, from the declarations' AST (module-level
  ``Contract(REF)`` and ``define_module(consumes=[...])``), so a module that
  imports a stub it has not generated yet still loads; the stubs and DTO
  copies are written from the importable providers, never composed;
- **after composition**, from the composed ``consumes``: the expectations
  narrowed to the methods each entry lists. The two sets must be equal, and
  an entry with no method list is refused with a fix naming ``consumes=``.
  A module-level client the module never names again is refused (a
  ``consumes`` entry for nothing); the copies of a contract no longer
  consumed are removed (``--check`` reports them).

An application (modules under ``<app>.modules``, stubs in
``<app>/shared/contracts``) is planned before composition too
(:func:`plan_shared`): the same AST scan finds the ``<app>.shared.contracts``
imports and ``consumes`` entries, and each missing stub is written from an
importable provider before the app loads; an import no importable provider
declares is refused naming the file and line (SANDLOOM-T018).

Every consumer file carries a provenance header whose digest covers the body
(decision 7), and every expectation the digest of its content, so a hand edit
is found without the provider. With the provider not importable (decision 5),
a committed copy whose digest verifies is kept; an edited or missing one is
refused (SANDLOOM-T018). ``sandloom check`` refuses any other file in
``_generated/`` (SANDLOOM-C032). DTO copies are
rendered in their final layout by the generator, never by the project's
formatter (decision 6). Kernel contract families (``<m>.claims.v1``,
``<m>.facts.v1``, only ``.v1``) have kernel-defined shapes and get no copy.
"""

from __future__ import annotations

from .event_views import event_collision_problem, render_event_view
from .planner import (
    StaticPlan,
    committed_contracts,
    orphans,
    plan_composed,
    plan_shared,
    plan_static,
    static_event_plan,
    static_plan,
)
from .provenance import (
    CODE,
    EXPECTATION_FORMAT,
    EXPECTATION_SUFFIX,
    FIRST_LINE,
    GENERATED,
    GENERATOR_FORMAT,
    Planned,
    Stubs,
    collision_problem,
    explain_diff,
    is_kernel_family,
    read_header,
    stem_collisions,
    stem_of,
    verify,
    with_provenance,
)
from .provenance import INIT as INIT
from .providers import (
    EventProducer,
    Provider,
    distribution_label,
    event_fingerprint,
    event_producers_of,
    importable_event_producers,
    importable_providers,
)
from .render import (
    ModuleCopies,
    dto_file,
    expectation,
    keep_committed,
    keep_committed_event,
    module_event_files,
    module_files,
    stub_file,
)

__all__ = [
    "CODE",
    "EXPECTATION_FORMAT",
    "EXPECTATION_SUFFIX",
    "FIRST_LINE",
    "GENERATED",
    "GENERATOR_FORMAT",
    "EventProducer",
    "ModuleCopies",
    "Planned",
    "Provider",
    "StaticPlan",
    "Stubs",
    "collision_problem",
    "committed_contracts",
    "distribution_label",
    "dto_file",
    "event_collision_problem",
    "event_fingerprint",
    "event_producers_of",
    "expectation",
    "explain_diff",
    "importable_event_producers",
    "importable_providers",
    "is_kernel_family",
    "keep_committed",
    "keep_committed_event",
    "module_event_files",
    "module_files",
    "orphans",
    "plan_composed",
    "plan_shared",
    "plan_static",
    "read_header",
    "render_event_view",
    "static_event_plan",
    "static_plan",
    "stem_collisions",
    "stem_of",
    "stub_file",
    "verify",
    "with_provenance",
]
