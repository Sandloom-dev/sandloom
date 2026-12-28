"""Database-portable feature forms (full-text search, JSON, list aggregates).

Part of :mod:`sandloom.core.sql_alchemy.portable`; each form needs a declared
``database`` feature (``DATABASE_FORM_FEATURES``).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import (
    JSON,
    ColumnElement,
    Index,
    String,
    Table,
    Text,
    bindparam,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql import coercions, operators, roles
from sqlalchemy.sql import functions as sql_functions
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BindParameter,
    ClauseElement,
    ClauseList,
    ColumnClause,
    Grouping,
    Null,
    Tuple,
)
from sqlalchemy.sql.selectable import ScalarSelect
from sqlalchemy.sql.visitors import InternalTraversal
from sqlalchemy.types import (
    ARRAY,
    Boolean,
    LargeBinary,
    NullType,
    TypeDecorator,
    TypeEngine,
)

from sandloom.core.infra.capabilities import DATABASE_FORM_FEATURES
from sandloom.core.sql_alchemy.portable_dialect import (
    INDEX_FORM,
    _feature_member,
    _track,
    _written,
)
from sandloom.core.sql_alchemy.portable_types import Array

if TYPE_CHECKING:
    from sqlalchemy.orm import QueryableAttribute
    from sqlalchemy.sql.compiler import SQLCompiler
    from sqlalchemy.sql.selectable import FromClause


# --------------------------------------------------------------------------- #
# Feature forms: each needs a ``database`` feature (DATABASE_FORM_FEATURES)
# --------------------------------------------------------------------------- #


#: SQLAlchemy's traversal spec of a clause: what its cache key and copy see.
_Internals = list[tuple[str, InternalTraversal]]


_FULLTEXTDOCUMENT_INTERNALS: _Internals = [
    ("columns", InternalTraversal.dp_clauseelement_tuple),
    ("language", InternalTraversal.dp_string),
]

_FULLTEXTMATCH_INTERNALS: _Internals = [
    ("document", InternalTraversal.dp_clauseelement),
    ("query", InternalTraversal.dp_clauseelement),
    ("language", InternalTraversal.dp_string),
]

_JSONPATH_INTERNALS: _Internals = [
    ("column", InternalTraversal.dp_clauseelement),
    # The path is part of the statement's cache key: the renderer binds
    # its steps when it writes the statement.
    ("path", InternalTraversal.dp_plain_obj),
]

_JSONCONTAINS_INTERNALS: _Internals = [
    ("column", InternalTraversal.dp_clauseelement),
    ("value", InternalTraversal.dp_clauseelement),
]


#: The languages a full-text form takes, by their English name: stemming and
#: stop words of that language, or ``"simple"`` for neither. A renderer maps
#: each to its database's own configuration (PostgreSQL: the text search
#: configuration of the same name).
FULLTEXT_LANGUAGES: frozenset[str] = frozenset(
    {
        "simple",
        "arabic",
        "armenian",
        "basque",
        "catalan",
        "danish",
        "dutch",
        "english",
        "finnish",
        "french",
        "german",
        "greek",
        "hindi",
        "hungarian",
        "indonesian",
        "irish",
        "italian",
        "lithuanian",
        "nepali",
        "norwegian",
        "portuguese",
        "romanian",
        "russian",
        "serbian",
        "spanish",
        "swedish",
        "tamil",
        "turkish",
        "yiddish",
    }
)


def _check_language(language: str) -> str:
    if not isinstance(language, str) or language not in FULLTEXT_LANGUAGES:
        raise ValueError(
            f"a full-text search language is a language's English name such as "
            f"'english', 'german' or 'russian', or 'simple' for no stemming; got "
            f"{language!r} (one of: {', '.join(sorted(FULLTEXT_LANGUAGES))})"
        )
    return language


def _columns(column: Any) -> tuple[ColumnElement[Any], ...]:
    # ``column``: a column, or a list / tuple of them (see ``matches``).
    items = column if isinstance(column, (list, tuple)) else (column,)
    if not items:
        raise ValueError("matches() needs at least one column")
    return tuple(coercions.expect(roles.ExpressionElementRole, c) for c in items)


class _FulltextDocument(ColumnElement[Any]):
    """The searchable document of some text columns, written by the renderer
    (an index expression, and the left side of :func:`matches`)."""

    __visit_name__ = "sandloom_fulltext_document"
    inherit_cache = True
    _traverse_internals = _FULLTEXTDOCUMENT_INTERNALS

    def __init__(self, columns: Sequence[ColumnElement[Any]], language: str) -> None:
        self.columns = tuple(columns)
        self.language = language


@compiles(_FulltextDocument)
def _compile_fulltext_document(
    element: _FulltextDocument, compiler: SQLCompiler, **kw: Any
) -> str:
    dialect = compiler.dialect.name
    member = _feature_member(dialect, "fulltext_index", "fulltext_document")
    document = member(element.columns, element.language)
    return str(compiler.process(_written(document, "fulltext_index", dialect), **kw))


class _FulltextMatch(ColumnElement[bool]):
    """``document`` matches a search query, written by the renderer."""

    __visit_name__ = "sandloom_fulltext_match"
    inherit_cache = True
    type = Boolean()
    _traverse_internals = _FULLTEXTMATCH_INTERNALS

    def __init__(
        self, document: _FulltextDocument, query: ColumnElement[str], language: str
    ) -> None:
        self.document = document
        self.query = query
        self.language = language


@compiles(_FulltextMatch)
def _compile_fulltext_match(
    element: _FulltextMatch, compiler: SQLCompiler, **kw: Any
) -> str:
    dialect = compiler.dialect.name
    member = _feature_member(dialect, "matches", "fulltext_match")
    condition = member(element.document, element.query, element.language)
    return str(compiler.process(_written(condition, "matches", dialect), **kw))


def fulltext_index(name: str, *columns: str, language: str = "english") -> Index:
    """An index that serves :func:`matches` over ``columns`` (feature
    ``fulltext_search``), for ``__table_args__``::

        fulltext_index("ix_articles_text", "title", "body")

    ``language`` is the language of the text by its English name
    (``"english"``, ``"german"``, ``"russian"``, ...: its stemming and stop
    words; ``"simple"`` for neither), one of :data:`FULLTEXT_LANGUAGES`; each
    database's renderer maps it to its own configuration. :func:`matches` over the same
    columns, in the same order and language, uses the index. PostgreSQL: a GIN
    index over ``to_tsvector``. A database without full-text search refuses
    the index when its DDL is compiled, and startup refuses the module on
    such an instance (SANDLOOM-B033).
    """
    if not columns:
        raise ValueError(f"fulltext_index {name!r}: name at least one column")
    document = _FulltextDocument(
        [ColumnClause(column) for column in columns], _check_language(language)
    )
    index = Index(name, document)
    index.info[INDEX_FORM] = "fulltext_index"
    return _track(index)


def matches(
    column: ColumnElement[Any]
    | QueryableAttribute[Any]
    | Sequence[ColumnElement[Any] | QueryableAttribute[Any]],
    query: str | ColumnElement[str],
    *,
    language: str = "english",
) -> ColumnElement[bool]:
    """``column`` (or a list of columns) matches the search ``query``
    (feature ``fulltext_search``)::

        select(Article).where(matches([Article.title, Article.body], "cat -dog"))

    ``query`` is what a user types: words, ``"quoted phrases"``, ``or`` and
    ``-excluded`` words (PostgreSQL ``websearch_to_tsquery``). Name the
    columns of a :func:`fulltext_index`, in its order, and its language to
    use it: with another language the database scans every row. A database
    without full-text search refuses the statement when it is compiled
    (SANDLOOM-R015).
    """
    lang = _check_language(language)
    bound: ColumnElement[str] = (
        bindparam(None, query, type_=Text())
        if isinstance(query, str)
        else coercions.expect(roles.ExpressionElementRole, query)
    )
    return _FulltextMatch(_FulltextDocument(_columns(column), lang), bound, lang)


#: One step of a :func:`json_path`: an object key or an array index.
JsonPathKey = str | int


#: The operators whose other side a json_path text checks: a text compared
#: with a number is an error on PostgreSQL and a different answer on SQLite
#: (any TEXT sorts after any number there), so it is refused.
_JSON_PATH_COMPARISONS = frozenset(
    {
        operators.eq,
        operators.ne,
        operators.lt,
        operators.le,
        operators.gt,
        operators.ge,
        operators.between_op,
        operators.not_between_op,
        operators.in_op,
        operators.not_in_op,
        operators.is_distinct_from,
        operators.is_not_distinct_from,
    }
)


def _is_json_path_text(element: Any) -> bool:
    return isinstance(getattr(element, "type", None), _JsonPathText)


def _is_text_type(kind: Any) -> bool:
    """A string type (``String``, ``Text``, a decorator over one); never
    ``NullType``: an untyped ``literal_column("1")`` may be a number."""
    if kind is None or isinstance(kind, NullType):
        return False
    try:
        return issubclass(kind._type_affinity, String)
    except TypeError:  # an affinity that is not a class
        return False


def _json_path_operand_problem(other: Any) -> str | None:
    """Why ``other`` cannot be compared with a json_path text, or None."""
    if other is None or isinstance(other, str):
        return None
    if isinstance(other, (list, tuple, set, frozenset)):
        return next(
            (p for p in map(_json_path_operand_problem, other) if p is not None), None
        )
    if hasattr(other, "__clause_element__"):
        other = other.__clause_element__()
    if not isinstance(other, ClauseElement):
        return f"the {type(other).__name__} {other!r}"
    return _json_path_clause_problem(other)


def _json_path_clause_problem(other: ClauseElement) -> str | None:
    """Why the SQL expression ``other`` cannot be compared with a json_path
    text, or None: a subquery's columns, a grouping's element, a list's
    items are read; ``NULL`` passes; anything else must be text."""
    columns = getattr(other, "selected_columns", None)
    if columns is not None:
        return next(
            (p for p in map(_json_path_clause_problem, columns) if p is not None),
            None,
        )
    if isinstance(other, Null):
        return None
    if isinstance(other, (Grouping, ScalarSelect)):
        return _json_path_clause_problem(cast("ClauseElement", other.element))
    if isinstance(other, (ClauseList, Tuple)):
        return next(
            (p for p in map(_json_path_clause_problem, other.clauses) if p is not None),
            None,
        )
    if isinstance(other, BindParameter) and isinstance(other.type, NullType):
        return None  # typed as the json_path's text by the comparison
    kind = getattr(other, "type", None)
    if _is_text_type(kind):
        return None
    return f"an expression of type {kind!r}"


def _refuse_json_path_operand(other: Any) -> None:
    problem = _json_path_operand_problem(other)
    if problem is not None:
        _refuse_json_path_operand_problem(problem)


class _JsonPathText(TypeDecorator[str]):
    """:func:`json_path`'s type: text that refuses to be compared with a
    number (risk fix 3). The scalar's JSON text is the same on every
    database; a number compared with it is not. Refused when the expression
    is built (this comparator), when the statement compiles (a json_path on
    the right of a comparison, ``coalesce`` with a number) and when a value
    is bound (a non-``str`` given to a parameter compared with it)."""

    impl = Text
    cache_ok = True

    class Comparator(TypeDecorator.Comparator[str]):
        def operate(self, op: Any, *other: Any, **kwargs: Any) -> Any:
            if op in _JSON_PATH_COMPARISONS:
                for operand in other:
                    _refuse_json_path_operand(operand)
            return super().operate(op, *other, **kwargs)

        def reverse_operate(self, op: Any, other: Any, **kwargs: Any) -> Any:
            if op in _JSON_PATH_COMPARISONS:
                _refuse_json_path_operand(other)
            return super().reverse_operate(op, other, **kwargs)

    comparator_factory = Comparator

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        # A parameter compared with a json_path (``== bindparam("x")``) is
        # typed as it: a number bound later fails the same on every database.
        if value is None or isinstance(value, str):
            return value
        _refuse_json_path_operand(value)
        return None  # unreachable: a non-str value is refused


#: The compile dispatch ``BinaryExpression`` had when this module was
#: imported: SQLAlchemy's generated one, or a ``sqlalchemy.ext.compiler``
#: dispatcher an application registered first (``@compiles(BinaryExpression,
#: "<dialect>")``). The refusing dispatch runs its check, then hands over to
#: it, so such a hook keeps working; with none, it calls ``visit_binary``
#: itself (no extra frame). A hook registered later wraps the refusing
#: dispatch as its default, or joins the earlier dispatcher (which it calls).
_BINARY_DISPATCH_BEFORE = BinaryExpression.__dict__["_compiler_dispatch"]
_BINARY_HOOKED = _BINARY_DISPATCH_BEFORE is not BinaryExpression.__dict__.get(
    "_original_compiler_dispatch"
)
#: ``coalesce``'s own dispatch when this module was imported (an application's
#: ``@compiles(coalesce)``), else ``None``: the refusing dispatch then hands
#: over to its parent's dispatch, looked up at each compile (a ``coalesce`` is
#: rare; a hook on ``Function`` registered later still applies).
_COALESCE_DISPATCH_BEFORE = sql_functions.coalesce.__dict__.get("_compiler_dispatch")
_COALESCE_PARENT: Any = sql_functions.coalesce.__mro__[1]
_COALESCE_PARENT_GENERATED = _COALESCE_PARENT._original_compiler_dispatch


def _binary_dispatch(element: BinaryExpression[Any], visitor: Any, **kw: Any) -> str:
    """``BinaryExpression``'s compile dispatch: refuse a json_path compared
    with a number, then compile as before (SQLAlchemy's ``visit_binary``, or
    the dispatch installed before this module, see
    :data:`_BINARY_DISPATCH_BEFORE`).

    The comparator refuses a number on the right of a json_path when the
    expression is built; this sees the other order (``Model.id ==
    json_path(...)``: the left side's comparator built it, and no hook of
    the json_path's type is consulted there) and anything typed after the
    fact. It replaces the generated dispatch (one frame, as before), so an
    expression without a json_path pays one ``frozenset`` membership and,
    for a comparison, two type checks: no ``sqlalchemy.ext.compiler``
    dispatch per binary (measured: ``XCmp``, STANDS.md section D)."""
    if element.operator in _JSON_PATH_COMPARISONS:
        try:
            left = isinstance(element.left.type, _JsonPathText)
            right = isinstance(element.right.type, _JsonPathText)
        except AttributeError:  # an operand without a type (a clause list)
            left = isinstance(getattr(element.left, "type", None), _JsonPathText)
            right = isinstance(getattr(element.right, "type", None), _JsonPathText)
        if right and not left:
            _refuse_json_path_clause(element.left)
        elif left and not right:
            _refuse_json_path_clause(element.right)
    # (no typing.cast here: it is a call per binary expression)
    if _BINARY_HOOKED:
        return _BINARY_DISPATCH_BEFORE(element, visitor, **kw)  # type: ignore[no-any-return]
    try:
        visit = visitor.visit_binary
    except AttributeError:
        return _BINARY_DISPATCH_BEFORE(element, visitor, **kw)  # type: ignore[no-any-return]
    return visit(element, **kw)  # type: ignore[no-any-return]


def _coalesce_dispatch(
    element: sql_functions.coalesce[Any], visitor: Any, **kw: Any
) -> str:
    """``coalesce``'s compile dispatch: ``coalesce(json_path(...), 0)`` is
    text or a number, by row on SQLite, an error on PostgreSQL. Then the
    dispatch it had before (see :data:`_COALESCE_DISPATCH_BEFORE`)."""
    arguments = element.clauses.clauses
    for argument in arguments:
        if isinstance(getattr(argument, "type", None), _JsonPathText):
            for other in arguments:
                if not _is_json_path_text(other):
                    _refuse_json_path_clause(other)
            break
    if _COALESCE_DISPATCH_BEFORE is not None:
        return _COALESCE_DISPATCH_BEFORE(element, visitor, **kw)  # type: ignore[no-any-return]
    parent = _COALESCE_PARENT._compiler_dispatch
    if parent is _COALESCE_PARENT_GENERATED:  # no hook on a parent: visit directly
        try:
            visit = visitor.visit_function
        except AttributeError:
            pass
        else:
            return visit(element, **kw)  # type: ignore[no-any-return]
    return parent(element, visitor, **kw)  # type: ignore[no-any-return]


BinaryExpression._compiler_dispatch = _binary_dispatch  # type: ignore[method-assign,assignment]
sql_functions.coalesce._compiler_dispatch = _coalesce_dispatch  # type: ignore[method-assign,assignment]


def _refuse_json_path_clause(other: ClauseElement) -> None:
    problem = _json_path_clause_problem(other)
    if problem is not None:
        _refuse_json_path_operand_problem(problem)


def _refuse_json_path_operand_problem(problem: str) -> None:
    raise TypeError(
        f"json_path() reads text; it is compared with {problem}. Compare "
        "it with a str (a number as stored: '1.50', '1e2'), or read the "
        "value and compare it in Python: PostgreSQL refuses text against "
        "a number and SQLite answers differently"
    )


class _JsonPath(ColumnElement[str]):
    """The scalar at ``path`` in a JSON column, as text (renderer-written)."""

    __visit_name__ = "sandloom_json_path"
    inherit_cache = True
    type = _JsonPathText()
    _traverse_internals = _JSONPATH_INTERNALS

    def __init__(
        self, column: ColumnElement[Any], path: tuple[JsonPathKey, ...]
    ) -> None:
        self.column = column
        self.path = path


@compiles(_JsonPath)
def _compile_json_path(element: _JsonPath, compiler: SQLCompiler, **kw: Any) -> str:
    dialect = compiler.dialect.name
    member = _feature_member(dialect, "json_path", "json_path")
    value = _written(member(element.column, element.path), "json_path", dialect)
    return str(compiler.process(value, **kw))


def json_path(
    column: ColumnElement[Any] | QueryableAttribute[Any], *path: JsonPathKey
) -> ColumnElement[str]:
    """The scalar at ``path`` inside a JSON column, as text (feature
    ``json_path``)::

        select(Order).where(json_path(Order.meta, "shipping", "country") == "FR")

    Each step is an object key (``str``) or an array index (``int``, from 0;
    an index step on an object reads ``NULL``, a negative one is refused).
    The value is the scalar's JSON text as stored, the same on every
    database: a string reads as itself (unquoted), a boolean ``'true'`` /
    ``'false'``, a number as written (``1.50`` reads ``'1.50'``, ``1e2``
    ``'1e2'``, a 30-digit integer all its digits); ``NULL`` when the path is
    missing or holds JSON ``null``. Objects and arrays read differently on
    each database (whitespace). Compare the value with a ``str``: a number
    on either side (``== 1.5``, ``Model.id == json_path(...)``, an integer
    subquery, ``coalesce(..., 0)``) is refused when the query is built or
    compiled, and a non-``str`` bound to a parameter compared with it when
    the statement runs (``TypeError``), since PostgreSQL refuses text
    against a number and SQLite answers otherwise. Do not cast it to a
    number in SQL either (SQLite reads ``CAST('1e2' AS INTEGER)`` as 1 and
    ``CAST('abc' AS NUMERIC)`` as 0, PostgreSQL raises): compare numbers in
    Python. Ordering (``<``, ``ORDER BY``, ``GROUP BY``, ``DISTINCT``)
    uses the database's collation: SQLite's is byte order, PostgreSQL's
    usually linguistic (``'a' < 'B'``), even for ASCII; use
    ``.collate("C")`` on PostgreSQL when byte order matters, or compare in
    Python. ``column`` is a ``sqlalchemy.JSON`` column (or one the
    database stores JSON in). The steps are bound parameters, so an index on
    a ``json_path`` expression would not serve the query.
    """
    if not path:
        raise ValueError("json_path() needs at least one key or index")
    for step in path:
        if isinstance(step, bool) or not isinstance(step, (str, int)):
            raise TypeError(
                f"a json_path step is a str key or an int index; got {step!r}"
            )
        if isinstance(step, int) and step < 0:
            raise ValueError(
                f"a json_path index counts from 0; got {step} (databases "
                "disagree on counting from the end)"
            )
        if isinstance(step, str) and ('"' in step or not step):
            raise ValueError(
                f"a json_path key is a non-empty name without '\"'; got {step!r}"
            )
    return _JsonPath(coercions.expect(roles.ExpressionElementRole, column), tuple(path))


class _JsonContains(ColumnElement[bool]):
    """The JSON in ``column`` contains ``value`` (renderer-written)."""

    __visit_name__ = "sandloom_json_contains"
    inherit_cache = True
    type = Boolean()
    _traverse_internals = _JSONCONTAINS_INTERNALS

    def __init__(self, column: ColumnElement[Any], value: ColumnElement[Any]) -> None:
        self.column = column
        self.value = value


@compiles(_JsonContains)
def _compile_json_contains(
    element: _JsonContains, compiler: SQLCompiler, **kw: Any
) -> str:
    dialect = compiler.dialect.name
    member = _feature_member(dialect, "json_contains", "json_contains")
    condition = member(element.column, element.value)
    return str(compiler.process(_written(condition, "json_contains", dialect), **kw))


def json_contains(
    column: ColumnElement[Any] | QueryableAttribute[Any], value: Any
) -> ColumnElement[bool]:
    """The JSON in ``column`` contains ``value`` (feature ``json_contains``)::

        select(Order).where(json_contains(Order.meta, {"tags": ["gift"]}))

    An object contains another when it has each of its keys with a contained
    value; an array contains each item of another array; a scalar only
    itself (PostgreSQL ``jsonb @>``). ``value`` is bound as JSON. A database
    without JSON containment refuses the statement when it is compiled
    (SANDLOOM-R015).
    """
    bound = bindparam(None, value, type_=JSON())
    return _JsonContains(coercions.expect(roles.ExpressionElementRole, column), bound)


# --------------------------------------------------------------------------- #
# aggregate_list (feature ``list_aggregates``; every built-in renderer has it)
# --------------------------------------------------------------------------- #

_LISTAGGREGATE_INTERNALS: _Internals = [
    ("value", InternalTraversal.dp_clauseelement),
]


class _AggregatedList(TypeDecorator[list[Any]]):
    """The result of :func:`aggregate_list`: a Python list of ``item_type``
    values, read through the type the renderer names for the aggregate
    (``aggregate_list_type``); no rows read ``[]``."""

    impl = JSON
    cache_ok = True

    def __init__(self, item_type: TypeEngine[Any]) -> None:
        super().__init__()
        self.item_type = item_type

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        member = _feature_member(dialect.name, "aggregate_list", "aggregate_list_type")
        type_ = _written(member(self.item_type), "aggregate_list", dialect.name)
        return dialect.type_descriptor(type_)

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        raise TypeError("aggregate_list() is a result, never a bound value")

    def process_result_value(self, value: Any, dialect: Dialect) -> list[Any]:
        return [] if value is None else list(value)

    @property
    def python_type(self) -> type[list[Any]]:
        """``list``."""
        return list


class _ListAggregate(ColumnElement[list[Any]]):
    """The values of an expression over a group, as one list (renderer-written)."""

    __visit_name__ = "sandloom_list_aggregate"
    inherit_cache = True
    _traverse_internals = _LISTAGGREGATE_INTERNALS

    def __init__(self, value: ColumnElement[Any]) -> None:
        self.value = value
        self.type = _AggregatedList(value.type)

    @property
    def _from_objects(self) -> list[FromClause]:
        # The tables the value reads: ``select(aggregate_list(T.c.x))`` reads
        # FROM T, and a scalar subquery of it correlates as its value does.
        return self.value._from_objects


@compiles(_ListAggregate)
def _compile_list_aggregate(
    element: _ListAggregate, compiler: SQLCompiler, **kw: Any
) -> str:
    dialect = compiler.dialect.name
    member = _feature_member(dialect, "aggregate_list", "aggregate_list")
    value = _written(member(element.value), "aggregate_list", dialect)
    return str(compiler.process(value, **kw))


def aggregate_list(
    value: ColumnElement[Any] | QueryableAttribute[Any],
) -> ColumnElement[list[Any]]:
    """The values of ``value`` over the rows of a group, as one Python list
    (an aggregate, like ``count``)::

        select(Tag.post_id, aggregate_list(Tag.name)).group_by(Tag.post_id)

    Each item reads back as ``value``'s type does: a ``Uuid`` as a
    ``UUID``, a ``Boolean`` as a ``bool``. A ``NULL`` value is a ``None``
    item, and no rows read ``[]``. The order of the items is unspecified, as in
    SQL: sort them in Python. A scalar subquery of it returns a list per
    outer row in the same statement::

        roles = select(aggregate_list(Role.code)).where(
            UserRole.role_id == Role.id, UserRole.user_id == User.id
        )
        select(User, roles.scalar_subquery())

    It needs the database feature ``list_aggregates``, which every built-in
    database has (PostgreSQL ``array_agg``, SQLite ``json_group_array`` read
    back to the same list): declare it like any feature form
    (SANDLOOM-C030), so startup refuses a database whose renderer lacks it
    (SANDLOOM-B033). ``value`` is a scalar: a JSON, array or binary value is
    refused.
    """
    element = coercions.expect(roles.ExpressionElementRole, value)
    if isinstance(element.type, (JSON, ARRAY, Array, _AggregatedList, LargeBinary)):
        raise TypeError(
            "aggregate_list() collects scalar values; got a "
            f"{type(element.type).__name__} value"
        )
    return _ListAggregate(element)


#: ``(form, feature, where)``: a feature form a table is built with
#: (:func:`table_feature_uses`); ``where`` is ``table.column`` or
#: ``table.index``.
FeatureUse = tuple[str, str, str]


def table_feature_uses(table: Table) -> list[FeatureUse]:
    """The feature forms ``table`` is built with: :class:`Array` columns and
    :func:`fulltext_index` indexes. Startup refuses a module whose tables
    use one on an instance without its feature (SANDLOOM-B033)."""
    uses: list[FeatureUse] = [
        ("Array", DATABASE_FORM_FEATURES["Array"], f"{table.name}.{column.name}")
        for column in table.columns
        if isinstance(column.type, Array)
    ]
    uses += [
        (form, DATABASE_FORM_FEATURES[form], f"{table.name}.{index.name}")
        for index in sorted(table.indexes, key=lambda i: str(i.name))
        if isinstance(form := index.info.get(INDEX_FORM), str)
        and form in DATABASE_FORM_FEATURES
    ]
    return uses
