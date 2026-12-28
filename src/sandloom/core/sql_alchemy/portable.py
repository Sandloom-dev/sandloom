"""Database-portable building blocks for module tables and writes.

A business module never imports ``sqlalchemy.dialects`` (SANDLOOM-C028), and
neither does this module: it names no database. What a dialect offers, a
module asks for here, and the **SQL dialect renderer** of the database decides
how it is written. A renderer belongs to a database driver: the built-in
PostgreSQL and SQLite renderers live in ``sandloom.core.drivers.sql_dialects``,
and every renderer, built-in or a driver package's, is found by its SQLAlchemy
dialect name in the ``sandloom.sql_dialects`` entry-point group. Models and
migrations need the renderers before any driver is configured, which is why
they are found by name rather than handed over by the driver bootstrap.

No form falls back silently. A database without a renderer, or whose renderer
lacks a form, refuses with :class:`UnsupportedSqlForm` (SANDLOOM-R015) when
the statement or the DDL is compiled, and startup refuses a configured
database without a renderer, served by a driver that does not declare its
dialect (SANDLOOM-B024), or with a partial index its renderer cannot restrict
(SANDLOOM-R015, :func:`unrendered_partial_indexes`; the migration environment
checks the same). A migration keeps the options its renderers wrote when it was
generated: it is one database's history, so run it on that database.

- :class:`CaseInsensitiveText`: text compared without regard to case.
- :func:`partial_index`: an index over the rows a condition selects.
- :func:`search_index`: an index that serves substring search
  (``ILIKE '%term%'``), created where the database has one.
- :func:`conflict_insert`: ``INSERT ... ON CONFLICT DO NOTHING / DO UPDATE``.
- :func:`greatest`: the largest of its arguments.
- :class:`WallClock`: the database's clock at the statement (a timestamp's
  default), and :class:`UtcDateTime`, a time that reads back in UTC.
- :func:`transaction_lock`: a lock held until the transaction ends, built
  on the renderer's :meth:`SqlDialect.lock_statement` like the kernel's own
  locks (:func:`lock_statement_for`).

**Feature forms.** Some forms need a ``database`` feature the database may
not have (:data:`~sandloom.core.infra.capabilities.DATABASE_FORM_FEATURES`):

- :class:`Array` (``arrays``): a column of a list of one item type;
- :func:`fulltext_index` and :func:`matches` (``fulltext_search``): a
  full-text search over text columns and the index that serves it;
- :func:`json_path` (``json_path``) and :func:`json_contains`
  (``json_contains``): a scalar inside a JSON column, and containment;
- :func:`transaction_lock` (``transaction_locks``);
- :func:`aggregate_list` (``list_aggregates``): the values of a group as one
  Python list. Every built-in renderer declares it.

A renderer that declares one of these features writes its forms (optional
members of contract 2, :data:`FEATURE_FORM_MEMBERS`); one that does not
answers nothing and the form refuses (SANDLOOM-R015). A module that uses a
form declares the feature (SANDLOOM-C030), and a table built with one is
refused at startup on an instance without it (SANDLOOM-B033,
:func:`table_feature_uses`).

On PostgreSQL each renders exactly the SQL the standard modules wrote by hand
before, so moving a module onto them changes no schema and needs no migration.
"""

from __future__ import annotations

from sandloom.core.sql_alchemy.portable_clauses import (
    TAKE_WRITE_LOCK,
    WRITE_LOCK_HELD,
    WRITE_LOCK_TASK,
    array_insert_sql_for,
    begin_statement_for,
    conflict_insert,
    conflict_insert_for,
    for_update_for,
    greatest,
    greatest_for,
    hold_transaction_lock,
    id_in_for,
    is_partial_index,
    is_plain_index,
    lock_statement_for,
    optional_lock_statement_for,
    partial_index,
    prefix_index,
    relaxed_commit_clause_for,
    row_security_for,
    row_security_of_url,
    search_index,
    transaction_lock,
    transaction_options_for,
    unlock_statement_for,
)
from sandloom.core.sql_alchemy.portable_clauses import (
    prefix_match as prefix_match,
)
from sandloom.core.sql_alchemy.portable_clauses import (
    prefix_pattern as prefix_pattern,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    ARRAY_INSERT_TYPES,
    FEATURE_FORM_MEMBERS,
    RENDERER_FEATURES,
    ROW_SECURITY_MEMBERS,
    SQL_DIALECT_CONTRACT,
    SQL_DIALECTS_GROUP,
    TENANT_SETTING,
    ArrayInsert,
    ConflictInsert,
    ErrorKind,
    IncompatibleSqlDialect,
    LockKey,
    LockScope,
    LockStatement,
    RowSecurity,
    SqlDialect,
    UnsupportedServerVersion,
    UnsupportedSqlForm,
    aware_times,
    check_lock_key,
    check_server_version,
    check_unit_shape,
    classify_error,
    development_only,
    dialect_name,
    dialect_of_url,
    has_sql_dialect,
    is_error_kind,
    register_sql_dialect,
    renderer_features,
    schema_from_models,
    serial_writers,
    skips_locked_rows,
    sql_dialect,
    unrendered_dialect,
    unrendered_partial_indexes,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    INDEX_FORM as INDEX_FORM,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    PARTIAL_WHERE as PARTIAL_WHERE,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    RENDERED_ON as RENDERED_ON,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    REQUIRED_MEMBERS as REQUIRED_MEMBERS,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    _registered as _registered,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    _renderers as _renderers,
)
from sandloom.core.sql_alchemy.portable_dialect import (
    _state as _state,
)
from sandloom.core.sql_alchemy.portable_features import (
    FULLTEXT_LANGUAGES as FULLTEXT_LANGUAGES,
)
from sandloom.core.sql_alchemy.portable_features import (
    FeatureUse,
    JsonPathKey,
    aggregate_list,
    fulltext_index,
    json_contains,
    json_path,
    matches,
    table_feature_uses,
)
from sandloom.core.sql_alchemy.portable_features import (
    _ListAggregate as _ListAggregate,
)
from sandloom.core.sql_alchemy.portable_types import (
    Array,
    CaseInsensitiveText,
    NaiveDateTimeError,
    UtcDateTime,
    WallClock,
)

__all__ = [
    "Array",
    "CaseInsensitiveText",
    "FEATURE_FORM_MEMBERS",
    "FeatureUse",
    "JsonPathKey",
    "ConflictInsert",
    "ErrorKind",
    "IncompatibleSqlDialect",
    "LockKey",
    "LockScope",
    "LockStatement",
    "RENDERER_FEATURES",
    "ROW_SECURITY_MEMBERS",
    "RowSecurity",
    "SQL_DIALECTS_GROUP",
    "SQL_DIALECT_CONTRACT",
    "ARRAY_INSERT_TYPES",
    "ArrayInsert",
    "SqlDialect",
    "TENANT_SETTING",
    "UnsupportedServerVersion",
    "UnsupportedSqlForm",
    "UtcDateTime",
    "NaiveDateTimeError",
    "WallClock",
    "begin_statement_for",
    "check_lock_key",
    "check_server_version",
    "check_unit_shape",
    "array_insert_sql_for",
    "classify_error",
    "conflict_insert",
    "conflict_insert_for",
    "dialect_name",
    "development_only",
    "dialect_of_url",
    "for_update_for",
    "greatest",
    "greatest_for",
    "has_sql_dialect",
    "is_error_kind",
    "is_partial_index",
    "is_plain_index",
    "id_in_for",
    "aggregate_list",
    "fulltext_index",
    "json_contains",
    "json_path",
    "matches",
    "table_feature_uses",
    "lock_statement_for",
    "optional_lock_statement_for",
    "partial_index",
    "prefix_index",
    "register_sql_dialect",
    "relaxed_commit_clause_for",
    "renderer_features",
    "row_security_for",
    "row_security_of_url",
    "aware_times",
    "schema_from_models",
    "serial_writers",
    "search_index",
    "skips_locked_rows",
    "sql_dialect",
    "transaction_lock",
    "hold_transaction_lock",
    "WRITE_LOCK_HELD",
    "WRITE_LOCK_TASK",
    "TAKE_WRITE_LOCK",
    "transaction_options_for",
    "unlock_statement_for",
    "unrendered_dialect",
    "unrendered_partial_indexes",
]
