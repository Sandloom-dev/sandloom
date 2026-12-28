"""Multi-tenancy isolation — a sanctioned, fail-closed tenant scope.

Manually adding ``where(Model.tenant_id == ...)`` to every query is the classic
multi-tenant footgun: forget it once and you leak data across tenants. This
package gives modules a paved path instead:

* a request-scoped **tenant context** (a contextvar bound by the ``TenantScope``
  dependency — :mod:`sandloom.core.http.tenant_scope`, re-exported by
  ``sandloom.core.di`` — or ``bind_tenant`` for workers/scripts);
* **explicit, fail-closed helpers** — ``scoped(select(Model), Model)`` /
  ``tenant_filter(Model)`` raise if no tenant is bound, so an un-scoped read can
  never silently run;
* **automatic enforcement** — any ORM read or bulk mutation against a model
  that inherits the ``TenantScoped`` mixin is rejected without a bound tenant,
  otherwise auto-filtered to that tenant via a SQLAlchemy ``do_orm_execute``
  hook (defense in depth), with an explicit ``unscoped()`` escape hatch for
  admin/system queries.

Models opt in by inheriting :class:`TenantScoped` (which also declares the
indexed ``tenant_id`` column). Nothing here filters models that do NOT opt in.
Tenant-owned operations always require a bound tenant; migrations and deliberate
cross-tenant system work use the explicit ``unscoped()`` context.
"""

from __future__ import annotations

from sandloom.core.tenant.guard_hooks import (
    _original_legacy_bulk as _original_legacy_bulk,
)
from sandloom.core.tenant.guard_hooks import (
    _stamp_of as _stamp_of,
)
from sandloom.core.tenant.guard_hooks import (
    check_tenant_reach as check_tenant_reach,
)
from sandloom.core.tenant.guard_hooks import (
    install_tenant_guard,
)
from sandloom.core.tenant.model import (
    _CRITERION as _CRITERION,
)
from sandloom.core.tenant.model import (
    TENANT_CRITERIA_PARAM as TENANT_CRITERIA_PARAM,
)
from sandloom.core.tenant.model import (
    TenantScoped,
    scoped,
    scoped_text,
    tenant_filter,
)
from sandloom.core.tenant.model import (
    _adopt_bound_tenant as _adopt_bound_tenant,
)
from sandloom.core.tenant.model import (
    _approve as _approve,
)
from sandloom.core.tenant.model import (
    _bound_tenant as _bound_tenant,
)
from sandloom.core.tenant.model import (
    _invalidate_guard_caches as _invalidate_guard_caches,
)
from sandloom.core.tenant.model import (
    _is_bound_tenant as _is_bound_tenant,
)
from sandloom.core.tenant.model import (
    _plain_uuid as _plain_uuid,
)
from sandloom.core.tenant.model import (
    _reference_cache as _reference_cache,
)
from sandloom.core.tenant.model import (
    _supplies_tenant_id as _supplies_tenant_id,
)
from sandloom.core.tenant.model import (
    _tenant_column as _tenant_column,
)
from sandloom.core.tenant.model import (
    _tenant_criteria_value as _tenant_criteria_value,
)
from sandloom.core.tenant.model import (
    _tenant_names as _tenant_names,
)
from sandloom.core.tenant.model import (
    _tenant_tables as _tenant_tables,
)
from sandloom.core.tenant.model import (
    _unsafe_core_cache as _unsafe_core_cache,
)
from sandloom.core.tenant.model import (
    guard_cache_stats as guard_cache_stats,
)
from sandloom.core.tenant.reach import (
    ReachRecorder as ReachRecorder,
)
from sandloom.core.tenant.reach import (
    _check_criterion as _check_criterion,
)
from sandloom.core.tenant.reach import (
    _references_tenant_scoped as _references_tenant_scoped,
)
from sandloom.core.tenant.reach import (
    _row_keys as _row_keys,
)
from sandloom.core.tenant.reach import (
    _unsafe_core_reference as _unsafe_core_reference,
)
from sandloom.core.tenant.reach import (
    _verdict_cacheable as _verdict_cacheable,
)
from sandloom.core.tenant.reach import (
    _walk_references_tenant_scoped as _walk_references_tenant_scoped,
)
from sandloom.core.tenant.reach import (
    check_compiled_statement as check_compiled_statement,
)
from sandloom.core.tenant.reach import (
    install_reach_recorder as install_reach_recorder,
)
from sandloom.core.tenant.schema_checks import (
    UnsafeTenantModelError as UnsafeTenantModelError,
)
from sandloom.core.tenant.schema_checks import (
    _foreign_keys_involving as _foreign_keys_involving,
)
from sandloom.core.tenant.schema_checks import (
    _inherited_tables as _inherited_tables,
)
from sandloom.core.tenant.schema_checks import (
    _inherits_from as _inherits_from,
)
from sandloom.core.tenant.schema_checks import (
    declared_conflict_options as declared_conflict_options,
)
from sandloom.core.tenant.upsert import (
    _UPSERT_SHAPES as _UPSERT_SHAPES,
)
from sandloom.core.tenant.upsert import (
    _UPSERTS as _UPSERTS,
)
from sandloom.core.tenant.upsert import (
    TENANT_UPSERT_PARAM as TENANT_UPSERT_PARAM,
)
from sandloom.core.tenant.upsert import (
    _seal_tenant_upsert as _seal_tenant_upsert,
)
from sandloom.core.tenant.upsert import (
    _tenant_tables_read as _tenant_tables_read,
)
from sandloom.core.tenant.upsert import (
    _tenant_upsert_shape as _tenant_upsert_shape,
)
from sandloom.core.tenant.upsert import (
    _tenant_upsert_where as _tenant_upsert_where,
)
from sandloom.core.tenant.upsert import (
    _unseal_tenant_upsert as _unseal_tenant_upsert,
)
from sandloom.core.tenant.upsert import (
    has_plain_columns as has_plain_columns,
)
from sandloom.core.tenant_context import (
    MissingTenantError,
    TenantMismatchError,
    UnsafeTenantOperationError,
    bind_tenant,
    current_tenant_id,
    current_tenant_id_optional,
    unscoped,
)

# Register the automatic guard as soon as this package is imported (e.g. via
# sandloom.core.orm or sandloom.core.di re-exports), so any tenant-scoped query is
# covered.
install_tenant_guard()


__all__ = [
    "TenantScoped",
    "MissingTenantError",
    "TenantMismatchError",
    "UnsafeTenantOperationError",
    "current_tenant_id",
    "current_tenant_id_optional",
    "bind_tenant",
    "unscoped",
    "tenant_filter",
    "scoped",
    "scoped_text",
    "install_tenant_guard",
]
