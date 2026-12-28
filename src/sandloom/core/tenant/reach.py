"""Statement reach analysis, ReachRecorder SQL compiler, and compiled-CTE checks."""

from __future__ import annotations

import functools
import re
import types
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from sqlalchemy import Column
from sqlalchemy.orm import ColumnProperty, Mapper, RelationshipProperty
from sqlalchemy.orm.exc import UnmappedColumnError
from sqlalchemy.orm.strategy_options import Load
from sqlalchemy.orm.util import LoaderCriteriaOption
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.base import Executable
from sqlalchemy.sql.compiler import Compiled, SQLCompiler
from sqlalchemy.sql.dml import Delete, Insert, Update, ValuesBase
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    BooleanClauseList,
    ClauseElement,
    ColumnClause,
    TextClause,
)
from sqlalchemy.sql.lambdas import LambdaElement
from sqlalchemy.sql.schema import ColumnElementColumnDefault, Table
from sqlalchemy.sql.selectable import (
    Alias,
    Join,
    SelectBase,
    TableClause,
    TextualSelect,
    Values,
)

from sandloom.core import error_codes
from sandloom.core.tenant import model as _model
from sandloom.core.tenant.model import (
    _CRITERION,
    _GUARD_CACHE_MAX,
    _SCOPED_TEXT,
    _SCOPED_TEXT_APPROVAL,
    _TRUSTED,
    _UNREADABLE,
    TENANT_CRITERIA_PARAM,
    _approval_of,
    _bound_tenant,
    _columns_set_by_every_row,
    _is_bound_tenant,
    _is_tenant_class,
    _mapper_layout_cache,
    _mapper_names_cache,
    _mapper_sql_cache,
    _missing_tenant,
    _params_of,
    _reach_names,
    _reference_cache,
    _unsafe_core_cache,
    guard_cache_stats,
)
from sandloom.core.tenant_context import (
    MissingTenantError,
    UnsafeTenantOperationError,
    _current_tenant,
    bypass_active,
)


def _is_tenant_table(node: Any, names: frozenset[str]) -> bool:
    """``node`` is a table (any object, any metadata) named like a tenant table."""
    return isinstance(node, TableClause) and str(node.name).lower() in names


def _path_hits_tenant(path: Any) -> bool:
    try:
        elements = list(path)
    except TypeError:
        return False
    for element in elements:
        if _is_tenant_class(getattr(element, "class_", None)):
            return True
        mapper = getattr(element, "mapper", None)
        if _is_tenant_class(getattr(mapper, "class_", None)):
            return True
    return False


def _insert_select_without_defaults(statement: Any) -> bool:
    """``insert(...).from_select(..., include_defaults=False)``: it renders no
    client-side column default."""
    return (
        isinstance(statement, Insert)
        and statement.select is not None
        and not statement.include_insert_from_select_defaults
    )


def _verdict_cacheable(statement: Any) -> bool:
    """A verdict may be memoized under the statement's structural cache key only
    when that key fixes the SQL the statement renders.

    A lambda whose closure variables are not tracked
    (``track_closure_variables=False``, ``enable_tracking=False``) keeps one
    cache key for different SQL: the second statement would reuse the verdict of
    the first (a "safe" one could then bless a raw tenant subquery). Such a
    statement is walked on every execution. So is ``INSERT ... SELECT`` with
    ``include_defaults=False``: the flag decides which column defaults render, yet
    SQLAlchemy leaves it out of the cache key, so one key would stand for both
    variants and a "safe" verdict of one could bless the other.
    """
    if _insert_select_without_defaults(statement):
        return False
    if isinstance(statement, LambdaElement) and _untracked(statement.opts):
        return False
    if isinstance(statement, Executable):
        for option in statement._with_options:
            if (
                isinstance(option, LoaderCriteriaOption)
                and option.deferred_where_criteria
            ):
                lam = option.where_criteria
                if isinstance(lam, LambdaElement) and _untracked(lam.opts):
                    return False
    return True


def _untracked(opts: Any) -> bool:
    return not (opts.enable_tracking and opts.track_closure_variables)


_UNSET: Any = object()


def _verdict_key(statement: Any) -> tuple[bool, Any]:
    """Return ``(cacheable, cache_key)`` once for ``statement``."""
    if not _verdict_cacheable(statement):
        return False, None
    try:
        cache_key = statement._generate_cache_key()
    except Exception:  # noqa: BLE001 - uncacheable: just walk
        return False, None
    if cache_key is None:
        return False, None
    return True, cache_key.key


def _cache_get(cache: dict[Any, bool], key: Any) -> bool | None:
    verdict = cache.get(key)
    if verdict is not None:
        # Promote to MRU inside the insertion-ordered dict.
        cache[key] = cache.pop(key)
    return verdict


def _cache_put(cache: dict[Any, bool], key: Any, verdict: bool) -> None:
    if key in cache:
        cache.pop(key)
    elif len(cache) >= _GUARD_CACHE_MAX:
        cache.pop(next(iter(cache)))
    cache[key] = verdict


def _references_tenant_scoped(statement: Any, *, _cache_info: Any = _UNSET) -> bool:
    """Memoized :func:`_walk_references_tenant_scoped` (see guard caches)."""
    cacheable, key = _verdict_key(statement) if _cache_info is _UNSET else _cache_info
    if not cacheable or key is None:
        return _walk_references_tenant_scoped(statement)
    try:
        verdict = _cache_get(_reference_cache, key)
    except TypeError:  # unhashable structural key: never cache, just walk
        return _walk_references_tenant_scoped(statement)
    if verdict is not None:
        guard_cache_stats["hits"] += 1
        return verdict
    verdict = _walk_references_tenant_scoped(statement)
    _cache_put(_reference_cache, key, verdict)
    return verdict


def _unsafe_core_reference(statement: Any, *, _cache_info: Any = _UNSET) -> bool:
    """Reject raw tenant sources while preserving ORM aliases and subqueries.

    SQLAlchemy also exposes an implicit *raw* FROM table for a selected ORM
    column. Each SELECT therefore carries its own set of ORM-protected sources;
    a raw alias of that table is a different source and remains unsafe. Nested
    SELECTs establish a fresh scope so an ORM source in a subquery cannot bless
    a raw tenant table in the outer query.
    """
    cacheable, key = _verdict_key(statement) if _cache_info is _UNSET else _cache_info
    if cacheable and key is not None:
        try:
            cached = _cache_get(_unsafe_core_cache, key)
        except TypeError:  # unhashable structural key: skip cache
            key = None
        else:
            if cached is not None:
                return cached
    else:
        key = None
    walk = _UnsafeCoreWalk(_reach_names(), Alias, SelectBase)

    try:
        verdict = walk.unsafe(statement, frozenset())
    except Exception:  # noqa: BLE001 - fail closed for opaque tenant SQL
        verdict = True
    if key is not None:
        _cache_put(_unsafe_core_cache, key, verdict)
    return verdict


def check_compiled_statement(compiled: SQLCompiler) -> None:
    """Refuse a COMPILED statement that carries a data-modifying CTE.

    The loader criteria of the ``do_orm_execute`` guard scope the SELECTs of a
    statement; they never reach an INSERT/UPDATE/DELETE that rides along as a
    CTE, so ``insert(Other).add_cte(update(Item)...)`` would rewrite another
    tenant's rows. Which tables such a CTE reaches cannot be told reliably from
    the statement (quote-free names, ``schema_translate_map``, tables only
    named through columns, SQL-expression defaults), so no table is matched:
    a CTE whose element is not a SELECT is DML and is refused unless inside
    ``unscoped()``, whatever its target.

    The check runs on what is about to be sent, at the cursor boundary
    (``write_admission.install_write_admission``, which every kernel-built
    engine gets): ``compiled.ctes`` holds every CTE the SQL renders, wherever
    the statement tree hung it (options, multi-row ``VALUES``, any table
    object) and whatever ran it (a session, ``session.connection().execute``,
    an engine). The caller reads ``compiled.ctes`` first: a statement without a
    CTE costs one attribute read.

    A ``nesting=True`` CTE below the top level leaves ``compiled.ctes`` once
    rendered; PostgreSQL itself refuses data-modifying statements there.
    """
    if bypass_active():
        return
    for cte in compiled.ctes or ():
        if isinstance(cte.element, SelectBase):
            continue
        if _current_tenant.get() is None:
            raise MissingTenantError(
                "a data-modifying CTE ran with no tenant bound. "
                + error_codes.fix_line("SANDLOOM-R001")
            )
        raise UnsafeTenantOperationError(
            "a CTE holding INSERT/UPDATE/DELETE cannot be tenant-scoped; use "
            "ORM statements outside the CTE or explicit unscoped() for "
            "trusted system access"
        )


class ReachRecorder(SQLCompiler):
    """A statement compiler that records the table NAMES a statement renders.

    The cursor guard (:func:`check_tenant_reach`) asks what a statement
    reaches, not how it was built: the names are read where the SQL is
    rendered, so a lightweight ``table()``, a second ``Table`` of the same name,
    a mapper-level ``column_property``, a ``secondary``, a rendered column
    default, a ``text()`` / ``literal_column()`` fragment and a custom
    ``@compiles`` element are all seen alike. ``reads`` holds every table the
    SQL selects from or names in a fragment, ``targets`` the table a DML writes.
    Compile-time only: SQLAlchemy caches the compiled object, so an execution
    costs one set check. Installed on a dialect by :func:`install_reach_recorder`.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # the statement is rendered inside ``super().__init__``
        self.reads: set[str] = set()
        self.targets: set[str] = set()
        super().__init__(*args, **kwargs)

    def process(self, obj: visitors.Visitable, **kwargs: Any) -> str:
        rendered = super().process(obj, **kwargs)
        # ``sqlalchemy.ext.compiler.compiles`` sets this class attribute on an
        # element that carries its own renderer (SQLAlchemy declares no type for
        # it). Its function returns SQL no ``visit_*`` hook saw: read the
        # fragment it rendered, and only that one (the statement's own target
        # table is not a read of it), as an opaque fragment.
        if hasattr(obj, "_compiler_dispatcher"):
            self.reads |= _identifiers(rendered)
        return rendered

    def visit_table(self, table: TableClause, **kw: Any) -> str:  # type: ignore[override]
        (self.targets if kw.get("iscrud") else self.reads).add(str(table.name).lower())
        return str(super().visit_table(table, **kw))  # type: ignore[no-untyped-call]

    def visit_insert(self, insert_stmt: Insert, **kw: Any) -> str:  # type: ignore[override]
        self.targets.add(str(insert_stmt.table.name).lower())
        return str(super().visit_insert(insert_stmt, **kw))  # type: ignore[no-untyped-call]

    def visit_textclause(self, textclause: TextClause, **kw: Any) -> str:  # type: ignore[override]
        self.reads |= _identifiers(textclause.text)
        return str(super().visit_textclause(textclause, **kw))  # type: ignore[no-untyped-call]

    def visit_column(self, column: ColumnClause[Any], **kw: Any) -> str:  # type: ignore[override]
        if column.is_literal:
            self.reads |= _identifiers(str(column.name))
        return super().visit_column(column, **kw)

    @functools.cached_property
    def persistence_shaped(self) -> bool:
        """The statement is a plain Core ``Insert`` / ``Update`` / ``Delete`` of
        the class the persistence layer builds: no dialect subclass
        (``ON CONFLICT``, ``ON DUPLICATE KEY``), no prefix (``OR REPLACE``,
        ``IGNORE``), no post-values clause, no ``INSERT ... SELECT``. Anything
        else is not a flush's own write, whatever it targets. Memoized with the
        compiled statement."""
        statement = self.statement
        if (
            not isinstance(statement, (Insert, Update, Delete))
            or type(statement) not in (Insert, Update, Delete)
            or statement._prefixes
        ):
            return False
        return not (
            isinstance(statement, Insert)
            and (
                statement._post_values_clause is not None
                or statement.select is not None
            )
        )

    @functools.cached_property
    def row_pins(self) -> tuple[str, ...] | None:
        """The parameter keys that pin the primary key of the row an UPDATE /
        DELETE writes, in primary-key order; ``None`` when the statement does not
        pin every primary-key column of its table with ``column = :param``
        (read from the top-level AND terms of its WHERE: a term can only narrow
        the rows). A pin carries the column's OWN type object, as the
        persistence layer builds it (``bindparam(key, type_=column.type)``): a
        parameter of another type (a ``TypeDecorator`` that rewrites the value
        on its way to the database) is no pin of the verified key. Memoized with
        the compiled statement."""
        statement = self.statement
        if not isinstance(statement, (Update, Delete)):
            return None
        table = statement.table
        if not isinstance(table, Table):
            return None
        binds: dict[str, str] = {}
        for criterion in statement._where_criteria:
            for term in _and_terms(criterion):
                if (
                    isinstance(term, BinaryExpression)
                    and term.operator is operators.eq
                    and isinstance(term.left, ColumnClause)
                    and term.left.table is table
                    and isinstance(term.right, BindParameter)
                    and term.right.type is term.left.type
                ):
                    if term.left.name in binds:
                        return None  # the same column pinned twice: not a row key
                    binds[term.left.name] = term.right.key
        pins = tuple(binds.get(column.name, "") for column in table.primary_key)
        return pins if pins and all(pins) else None


def _and_terms(clause: Any) -> Iterator[Any]:
    """The terms of a WHERE criterion that are ANDed at its top level."""
    if isinstance(clause, BooleanClauseList) and clause.operator is operators.and_:
        for term in clause.clauses:
            yield from _and_terms(term)
    else:
        yield clause


_recorder_classes: dict[type, type] = {}


def _recorder_class(base: type) -> type:
    """``base`` (a dialect's statement compiler) with :class:`ReachRecorder` mixed
    in; ``base`` itself when it already records."""
    if issubclass(base, ReachRecorder):
        return base
    recorder = _recorder_classes.get(base)
    if recorder is None:
        recorder = types.new_class(f"Reach{base.__name__}", (ReachRecorder, base))
        _recorder_classes[base] = recorder
    return recorder


def install_reach_recorder(dialect: Any) -> None:
    """Make ``dialect`` compile with :class:`ReachRecorder` (idempotent)."""
    dialect.statement_compiler = _recorder_class(dialect.statement_compiler)


def _shown(hits: Iterable[str]) -> str:
    return ", ".join(
        'an identifier no scan can read (U&"...")' if hit == _UNREADABLE else hit
        for hit in sorted(hits)
    )


def _check_unrecorded(compiled: Compiled, reach: frozenset[str]) -> None:
    """A compiled statement that is no :class:`ReachRecorder` reports no names:
    a DDL element (``DDL("UPDATE ...")``), a compiled object from a dialect
    without the recorder, any compiler a driver or an extension swaps in. Fail
    closed: its rendered SQL is read whole, and it is refused outside
    ``unscoped()`` when that names a tenant table."""
    hits = reach & _identifiers(compiled.string)
    if not hits or bypass_active():
        return
    shown = _shown(hits)
    if _current_tenant.get() is None:
        raise _missing_tenant("a statement compiled outside the guard", shown)
    raise UnsafeTenantOperationError(
        f"a {type(compiled).__name__} statement that reaches TenantScoped table "
        f"{shown} (a DDL element, a compiled object from another dialect) cannot "
        "be tenant-scoped: it is neither an ORM statement nor a statement the "
        "guard's compiler read. Use ORM statements over the entity, or explicit "
        "unscoped() for trusted system access (schema DDL included)"
    )


def _approval_admitted(context: Any) -> bool:
    """Handle ORM-approved statements and ``scoped_text()`` clauses at the cursor."""
    approval = _approval_of(context.invoked_statement)
    if approval == _CRITERION:
        _check_criterion(context)
        return True
    if (
        approval == _SCOPED_TEXT_APPROVAL
        or _scoped_text_param(context.invoked_statement) is not None
    ):
        _check_scoped_text(context)
        return True
    return approval == _TRUSTED


def _scoped_text_param(statement: Any) -> str | None:
    """The bound tenant parameter name of a :func:`scoped_text` statement
    (directly, or wrapped in ``.columns(...)``), else ``None``."""
    try:
        param = _SCOPED_TEXT.get(statement)
    except TypeError:
        return None
    if param is not None:
        return param
    if isinstance(statement, TextualSelect) and isinstance(
        statement.element, TextClause
    ):
        try:
            return _SCOPED_TEXT.get(statement.element)
        except TypeError:
            return None
    return None


def _check_scoped_text(context: Any) -> None:
    """A :func:`scoped_text` approval holds only while a tenant is bound and
    every parameter set carries that exact bound tenant in the statement's
    bound tenant parameter."""
    param = _scoped_text_param(context.invoked_statement)
    tid = _bound_tenant()
    if tid is None:
        raise _missing_tenant("a scoped_text() statement", "")
    params = _params_of(context)
    if (
        param is None
        or not params
        or not all(_is_bound_tenant(row.get(param), tid) for row in params)
    ):
        raise UnsafeTenantOperationError(
            f"the tenant parameter {param!r} of scoped_text() is missing or "
            "carries a value other than the bound tenant (execution parameters "
            "cannot override it, and a statement built under another tenant "
            "cannot be reused)"
        )


def _check_criterion(context: Any) -> None:
    """A criterion approval holds only while the criterion's bound parameter is
    in the statement and holds the BOUND tenant: the bind's callable read it for
    this execution, a parameter of the caller cannot replace it, and a statement
    that lost the parameter after the guard looked at it is no longer scoped."""
    tid = _bound_tenant()
    params = _params_of(context)
    if (
        tid is None
        or not params
        or not all(
            _is_bound_tenant(row.get(TENANT_CRITERIA_PARAM), tid) for row in params
        )
    ):
        raise UnsafeTenantOperationError(
            "the tenant criterion of a guarded statement is missing or carries a "
            "value other than the bound tenant (parameters of an execution cannot "
            "override it)"
        )


def _source_owned(source: Any, names: frozenset[str]) -> bool:
    """``source`` is a table of the entity, a plain alias of one, or a join of
    them: the sources the loader criteria of the guard really reach."""
    while isinstance(source, Alias):
        source = source.element
    if isinstance(source, Join):
        return _source_owned(source.left, names) and _source_owned(source.right, names)
    return isinstance(source, TableClause) and str(source.name).lower() in names


def _tenant_annotated(node: Any) -> bool:
    """``node`` is the OWN source of a TenantScoped entity: carries an ORM
    annotation of one AND is that mapper's table or a plain alias of it.

    The annotation alone proves nothing: ``aliased(Item, <any selectable>)``
    annotates an arbitrary subquery as the entity, and the criterion then lands
    on whatever ``tenant_id`` column the caller picked. Such a node is raw.
    """
    annotations = getattr(node, "_annotations", None)
    if not annotations:
        return False
    for name in ("parentmapper", "parententity"):
        entity = annotations.get(name)
        if _is_tenant_class(getattr(entity, "class_", None)):
            mapper = getattr(entity, "mapper", entity)
            names = frozenset(str(table.name).lower() for table in mapper.tables)
            return _source_owned(getattr(node, "table", node), names)
    return False


def _orm_sources(select: Any, select_base: type[Any]) -> frozenset[Any]:
    """The ORM-protected sources of ONE select (nested selects excluded)."""
    sources: set[Any] = set()
    seen: set[int] = set()
    for node in (
        *getattr(select, "_raw_columns", ()),
        *getattr(select, "_from_obj", ()),
    ):
        _collect_orm_sources(node, select_base, sources, seen)
    for join in getattr(select, "_setup_joins", ()):
        for part in join[:3]:
            if part is not None:
                _collect_orm_sources(part, select_base, sources, seen)
    return frozenset(sources)


def _collect_orm_sources(
    node: Any, select_base: type[Any], sources: set[Any], seen: set[int]
) -> None:
    if id(node) in seen or isinstance(node, select_base):
        return
    seen.add(id(node))
    if _tenant_annotated(node):
        table = getattr(node, "table", None)
        sources.add(table if table is not None else node)
        return
    children = getattr(node, "get_children", None)
    if callable(children):
        for child in children():
            _collect_orm_sources(child, select_base, sources, seen)


def _as_clause(value: Any) -> ClauseElement | None:
    """``value`` as a SQL expression, by SQLAlchemy's ``__clause_element__``
    protocol (a mapped attribute resolves to its annotated column)."""
    if isinstance(value, ClauseElement):
        return value
    resolve = getattr(value, "__clause_element__", None)
    clause = resolve() if callable(resolve) else None
    return clause if isinstance(clause, ClauseElement) else None


def _option_expressions(option: Any) -> Iterator[ClauseElement]:
    """The SQL expressions ONE loader option carries inside itself.

    ``with_loader_criteria`` holds a criterion (possibly a lambda, resolved
    against EVERY mapper it applies to: a lambda may branch on the class and
    hide raw SQL behind the second mapper), ``with_expression`` holds its
    expression in ``local_opts`` and ``rel.and_(...)`` holds
    ``_extra_criteria``: none of them is a child of the statement, yet each is
    compiled into its SQL.
    """
    if option is _model._tenant_criteria:
        return  # the guard's own criterion: it only names the tenant column
    if isinstance(option, LoaderCriteriaOption):
        for mapper in option._all_mappers():
            yield option._resolve_where_criteria(mapper)
    elif isinstance(option, Load):
        for element in option.context:
            for value in (*element._extra_criteria, *element.local_opts.values()):
                clause = _as_clause(value)
                if clause is not None:
                    yield clause


def _table_default_expressions(
    table: Any, *, onupdate: bool, set_by_statement: set[str]
) -> Iterator[ClauseElement]:
    """The SQL-expression defaults a table's INSERT (``default``) or UPDATE
    (``onupdate``) renders for the columns the statement does not set itself
    (``set_by_statement``: the columns every row of its ``.values()`` sets)."""
    if not isinstance(table, Table):
        return
    for column in table.c:
        default = column.onupdate if onupdate else column.default
        if isinstance(default, ColumnElementColumnDefault) and (
            column.key not in set_by_statement
        ):
            yield default.arg


def _row_expressions(batches: Iterable[Iterable[Any]]) -> Iterator[ClauseElement]:
    """The SQL expressions among the values of ``VALUES`` row batches."""
    for rows in batches:
        for row in rows:
            for value in row.values() if isinstance(row, dict) else row:
                clause = _as_clause(value)
                if clause is not None:
                    yield clause


def _hidden_expressions(node: Any) -> Iterator[ClauseElement]:
    """SQL a node renders that ``get_children()`` does not yield: loader-option
    expressions, the rows of a multi-row ``VALUES`` and the SQL-expression
    defaults of an INSERT/UPDATE target. A guard that stops at ``get_children``
    reads past each of them."""
    if isinstance(node, Executable):
        for option in node._with_options:
            yield from _option_expressions(option)
    if isinstance(node, ValuesBase):
        yield from _row_expressions(node._multi_values)
    if isinstance(node, Values):
        # ``values(...).data([...])``: the rows are not children of the node
        yield from _row_expressions(node._data)
    if isinstance(node, (Insert, Update)) and not _insert_select_without_defaults(node):
        yield from _table_default_expressions(
            node.table,
            onupdate=isinstance(node, Update),
            set_by_statement=_columns_set_by_every_row(node),
        )


#: Every bare word of a SQL fragment, read from the RAW text: no quoting rule is
#: applied, so nothing a dialect's quoting hides (dollar quotes, ``E'..'``
#: strings with escaped quotes, comments, a word inside a literal) is skipped.
#: A superset by design: a literal that spells a tenant table's name counts.
_BARE_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


#: A quoted identifier (double quote, backtick, bracket), read whole too: a
#: table named ``"my items"`` is one name, not two words.
_QUOTED_IDENTIFIER = re.compile(r'"((?:[^"]|"")*)"|`((?:[^`]|``)*)`|\[([^\]]*)\]')


#: A PostgreSQL unicode identifier, ``U&"\0070gq_items"``: its characters are
#: escapes, so no scan reads the name it spells.
_UNICODE_IDENTIFIER = re.compile(r'u&"', re.IGNORECASE)


def _identifiers(sql: str) -> frozenset[str]:
    """The lower-cased words a SQL fragment names (see :data:`_BARE_WORD`), plus
    the :data:`_UNREADABLE` marker when it holds a ``U&"`` identifier (treated as
    reaching every tenant table)."""
    found = {word.lower() for word in _BARE_WORD.findall(sql)}
    for match in _QUOTED_IDENTIFIER.finditer(sql):
        name = match.group(1) or match.group(2) or match.group(3)
        if name:
            found.add(name.replace('""', '"').lower())
    if _UNICODE_IDENTIFIER.search(sql):
        found.add(_UNREADABLE)
    return frozenset(found)


def _opaque_text_reaches(node: Any, names: frozenset[str]) -> bool:
    """A ``text()`` or ``literal_column()`` fragment INSIDE a statement that
    names a tenant table: it carries SQL no clause walk can read."""
    if isinstance(node, TextClause):
        return not names.isdisjoint(_identifiers(node.text))
    if isinstance(node, ColumnClause) and node.is_literal:
        return not names.isdisjoint(_identifiers(str(node.name)))
    return False


class _UnsafeCoreWalk:
    """One :func:`_unsafe_core_reference` walk (visited set per statement)."""

    __slots__ = ("alias", "names", "select_base", "visited")

    def __init__(
        self, names: frozenset[str], alias: type[Any], select_base: type[Any]
    ) -> None:
        self.names = names
        self.alias = alias
        self.select_base = select_base
        self.visited: set[tuple[int, frozenset[Any]]] = set()

    def unsafe(self, node: Any, scope: frozenset[Any]) -> bool:
        if isinstance(node, self.select_base):
            scope = _orm_sources(node, self.select_base)
        identity = (id(node), scope)
        if identity in self.visited:
            return False
        self.visited.add(identity)
        if _tenant_annotated(node) or node in scope:
            return False
        if (
            _is_tenant_table(node, self.names)
            or self._raw_alias_of_tenant_table(node)
            or _opaque_text_reaches(node, self.names)
        ):
            return True
        table = getattr(node, "table", None)
        if table is not None and self.unsafe(table, scope):
            return True
        for join in getattr(node, "_setup_joins", ()):
            if any(part is not None and self.unsafe(part, scope) for part in join[:3]):
                return True
        children = getattr(node, "get_children", None)
        if callable(children) and any(
            self.unsafe(child, scope) for child in children()
        ):
            return True
        return any(self.unsafe(child, scope) for child in _hidden_expressions(node))

    def _raw_alias_of_tenant_table(self, node: Any) -> bool:
        # An alias is not protected by the ORM predicate on its underlying
        # table: it can independently range across every tenant.
        raw: Any = node
        while isinstance(raw, self.alias):
            raw = raw.element
        return raw is not node and _is_tenant_table(raw, self.names)


def _mapper_table_names(mapper: Mapper[Any]) -> frozenset[str]:
    """The lower-cased names of the tables ``mapper`` writes (memoized)."""
    cached = _mapper_names_cache.get(mapper)
    if cached is None:
        cached = frozenset(str(table.name).lower() for table in mapper.tables)
        _mapper_names_cache[mapper] = cached
    return cached


def _mapper_row_layout(
    mapper: Mapper[Any],
) -> tuple[tuple[Table, tuple[int, ...]], ...]:
    """For each ``Table`` ``mapper`` writes, where the columns of that table's
    primary key sit in the mapper's identity key (memoized).

    An identity key follows the MAPPER's ``primary_key`` order, the WHERE of a
    statement the TABLE's: ``Mapper(primary_key=[b, a])`` over a table keyed
    ``(a, b)`` reverses them. A table with a key column the mapper does not map
    to one of its key properties is left out, so no statement over it is ever
    admitted (it fails closed)."""
    layout = _mapper_layout_cache.get(mapper)
    if layout is None:
        key_props = [mapper.get_property_by_column(col) for col in mapper.primary_key]
        placed: list[tuple[Table, tuple[int, ...]]] = []
        for table in mapper.tables:
            if not isinstance(table, Table):
                continue
            try:
                positions = [
                    next(
                        (
                            i
                            for i, key in enumerate(key_props)
                            if key is mapper.get_property_by_column(column)
                        ),
                        -1,
                    )
                    for column in table.primary_key.columns
                ]
            except UnmappedColumnError:
                continue
            if -1 not in positions:
                placed.append((table, tuple(positions)))
        layout = tuple(placed)
        _mapper_layout_cache[mapper] = layout
    return layout


def _row_keys(
    mapper: Mapper[Any], identity: Sequence[Any]
) -> Iterator[tuple[Table, tuple[Any, ...]]]:
    """``(table, primary key)`` of the row ``identity`` names in each table of
    ``mapper``, the key in that table's own primary-key order."""
    for table, positions in _mapper_row_layout(mapper):
        yield table, tuple(identity[i] for i in positions)


def _mapper_sql_reaches_raw_tenant(mapper: Mapper[Any]) -> bool:
    """The SQL the MAPPER adds to every statement over it reads a tenant table
    as raw Core (memoized per mapper).

    A ``column_property`` / ``deferred`` / ``query_expression`` expression and a
    relationship's ``secondary`` are compiled with the entity yet are not part
    of any statement the caller wrote, so the statement walk never sees them. A
    subquery over a raw tenant table there is not scoped by the guard's loader
    criteria. The mapper's own tables stay safe (a computed column reads its own
    row); a nested select starts a fresh scope.
    """
    verdict = _mapper_sql_cache.get(mapper)
    if verdict is None:
        own = frozenset(mapper.tables)
        walk = _UnsafeCoreWalk(_reach_names(), Alias, SelectBase)
        verdict = False
        for prop in mapper.iterate_properties:
            parts: list[ClauseElement]
            if isinstance(prop, ColumnProperty):
                parts = [col for col in prop.columns if not isinstance(col, Column)]
            elif isinstance(prop, RelationshipProperty) and prop.secondary is not None:
                parts = [prop.secondary]
            else:
                continue
            if any(walk.unsafe(part, own) for part in parts):
                verdict = True
                break
        _mapper_sql_cache[mapper] = verdict
    return verdict


def _walk_references_tenant_scoped(statement: Any) -> bool:  # noqa: C901
    """True if ANY TenantScoped table/entity is reachable from ``statement``.

    Walks the whole clause tree (joins, ``select_from``, EXISTS / IN / scalar
    subqueries, correlated selects), ORM relationship joins (``_setup_joins``)
    and eager-loader option paths (``joinedload(Parent.children)`` adds the
    child table to the SAME SQL without a separate ORM execution). A table is a
    tenant table by NAME, whatever its ``Table`` object; a ``text()`` /
    ``literal_column()`` fragment inside the statement counts when it names one.
    """

    guard_cache_stats["walks"] += 1
    names = _reach_names()
    if not names:
        return False

    def _hit(element: Any) -> bool:
        if _is_tenant_table(element, names) or _opaque_text_reaches(element, names):
            return True
        annotations = getattr(element, "_annotations", None) or {}
        parent = annotations.get("parententity")
        if _is_tenant_class(getattr(parent, "class_", None)):
            return True
        prop = getattr(element, "property", None)
        if _is_tenant_class(getattr(getattr(prop, "mapper", None), "class_", None)):
            return True
        for join in getattr(element, "_setup_joins", ()) or ():
            for part in join[:3]:
                if part is not None and _hit_shallow(part):
                    return True
        for option in getattr(element, "_with_options", ()) or ():
            for load in getattr(option, "context", ()) or ():
                if _path_hits_tenant(getattr(load, "path", ())):
                    return True
        return any(_hit_shallow(hidden) for hidden in _hidden_expressions(element))

    def _hit_shallow(part: Any) -> bool:
        prop = getattr(part, "property", None)
        if _is_tenant_class(getattr(getattr(prop, "mapper", None), "class_", None)):
            return True
        if _is_tenant_class(part) or _is_tenant_table(part, names):
            return True
        return (
            any(_hit(sub) for sub in visitors.iterate(part))
            if hasattr(part, "get_children")
            else False
        )

    try:
        return any(_hit(element) for element in visitors.iterate(statement))
    except Exception:  # noqa: BLE001 - never let introspection open a hole
        # If the statement cannot be introspected, fail closed: it is only
        # reached with NO tenant bound, where unscoped() is the explicit path.
        return True
