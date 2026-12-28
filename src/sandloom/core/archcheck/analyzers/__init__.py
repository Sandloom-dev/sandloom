"""Pure AST analyzers behind the Sandloom architecture rules.

The package is pure stdlib (no framework or third-party imports) so that the
framework's pytest architecture suite (``tests/architecture/``) and
``sandloom check`` (an application's CI gate) run the SAME analyzers — the
rules cannot drift between them.
"""

from __future__ import annotations

from sandloom.core.archcheck.analyzers._ast import (
    _const_str as _const_str,
)
from sandloom.core.archcheck.analyzers._ast import (
    _root_name_and_attrs as _root_name_and_attrs,
)
from sandloom.core.archcheck.analyzers._ast import (
    dynamic_imports,
    import_refs,
    parse_file,
    parse_imports,
    read_source,
    resolve_relative,
)
from sandloom.core.archcheck.analyzers.boundaries import (
    find_cross_module_imports,
    sys_modules_reads,
)
from sandloom.core.archcheck.analyzers.contracts import find_contract_dto_leaks
from sandloom.core.archcheck.analyzers.infra import (
    FORBIDDEN_BACKEND_ROOTS,
    FORBIDDEN_FROM_CORE,
    FORBIDDEN_FROM_DI,
    FORBIDDEN_INFRA_MODULES,
    RAW_PROVIDER_METHODS,
    find_engine_constructors,
    find_kernel_handle_access,
    find_kernel_handle_access_in_source,
    find_legacy_infra_imports,
    find_raw_provider_calls,
)
from sandloom.core.archcheck.analyzers.layers import (
    API_DIR_HINTS,
    API_FILE_HINTS,
    BEST_EFFORT_EFFECTS,
    BEST_EFFORT_MARKER,
    HTTP_METHODS,
    UOW_FORBIDDEN_METHODS,
    collect_models_imports,
    endpoint_method,
    find_endpoints_outside_api,
    find_orm_leakage,
    find_schema_orm_imports,
    find_unawaited_get_core,
    find_unmarked_best_effort_effects,
    find_uow_boundary_breaks,
    has_any_endpoint,
    is_api_file,
    is_endpoint_decorator,
    scan_endpoint,
)
from sandloom.core.archcheck.analyzers.sql import (
    RAW_SQL_MARKER,
    find_cursor_listeners,
    find_unportable_sql,
    sql_function_hint,
)
from sandloom.core.archcheck.analyzers.sql import (
    find_bare_aware_datetimes as find_bare_aware_datetimes,
)
from sandloom.core.archcheck.analyzers.sql import (
    find_dialect_imports as find_dialect_imports,
)
from sandloom.core.archcheck.analyzers.tenant import (
    TENANT_LIKE_COLUMNS,
    TENANT_SCOPED_MIXIN,
    collect_tenant_tables,
    find_unsafe_tenant_sql,
    find_yield_inside_unscoped,
    tenant_column_hits,
    tenant_model_hits,
)
from sandloom.core.archcheck.analyzers.tests_rules import (
    FORBIDDEN_TEST_IMPORTS,
    find_kernel_internal_test_imports,
    kernel_internal_test_imports,
    module_test_import_hits,
)

__all__ = [
    "API_DIR_HINTS",
    "BEST_EFFORT_EFFECTS",
    "BEST_EFFORT_MARKER",
    "API_FILE_HINTS",
    "FORBIDDEN_BACKEND_ROOTS",
    "FORBIDDEN_FROM_CORE",
    "FORBIDDEN_FROM_DI",
    "FORBIDDEN_INFRA_MODULES",
    "FORBIDDEN_TEST_IMPORTS",
    "HTTP_METHODS",
    "RAW_PROVIDER_METHODS",
    "RAW_SQL_MARKER",
    "TENANT_LIKE_COLUMNS",
    "TENANT_SCOPED_MIXIN",
    "UOW_FORBIDDEN_METHODS",
    "collect_models_imports",
    "collect_tenant_tables",
    "dynamic_imports",
    "import_refs",
    "find_unportable_sql",
    "find_unsafe_tenant_sql",
    "find_yield_inside_unscoped",
    "find_engine_constructors",
    "find_cursor_listeners",
    "module_test_import_hits",
    "read_source",
    "endpoint_method",
    "find_contract_dto_leaks",
    "find_cross_module_imports",
    "find_endpoints_outside_api",
    "find_legacy_infra_imports",
    "find_kernel_handle_access",
    "find_kernel_handle_access_in_source",
    "find_kernel_internal_test_imports",
    "kernel_internal_test_imports",
    "find_orm_leakage",
    "find_raw_provider_calls",
    "find_schema_orm_imports",
    "find_unawaited_get_core",
    "find_unmarked_best_effort_effects",
    "find_uow_boundary_breaks",
    "has_any_endpoint",
    "is_api_file",
    "is_endpoint_decorator",
    "parse_file",
    "parse_imports",
    "resolve_relative",
    "scan_endpoint",
    "sql_function_hint",
    "sys_modules_reads",
    "tenant_column_hits",
    "tenant_model_hits",
]
