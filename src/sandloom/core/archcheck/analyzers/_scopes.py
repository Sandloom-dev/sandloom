"""Lexical-scope name resolution helpers for AST analyzers."""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable

from sandloom.core.archcheck.analyzers._ast import (
    _dynamic_import_callables,
    _dynamic_import_target,
)

_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    *_COMPREHENSIONS,
)

_ScopeNode = (
    ast.FunctionDef
    | ast.AsyncFunctionDef
    | ast.Lambda
    | ast.ClassDef
    | ast.ListComp
    | ast.SetComp
    | ast.DictComp
    | ast.GeneratorExp
)


def _walrus_targets(node: ast.AST) -> list[ast.AST]:
    """The targets of the ``:=`` inside a comprehension: they bind in the scope
    that ENCLOSES the comprehension, not in the comprehension. A function, lambda
    or class nested in it binds its own."""
    found: list[ast.AST] = []
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, ast.NamedExpr):
            found.append(child.target)
        if not isinstance(
            child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            stack.extend(ast.iter_child_nodes(child))
    return found


def _parameter_names(args: ast.arguments) -> list[str]:
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    if args.vararg is not None:
        every.append(args.vararg)
    if args.kwarg is not None:
        every.append(args.kwarg)
    return [a.arg for a in every]


def _scope_split(node: _ScopeNode) -> tuple[list[ast.AST], list[ast.AST], list[str]]:
    """What a scope-opening node evaluates in its ENCLOSING scope (decorators,
    defaults, annotations, bases), the roots of its own body and its parameter
    names."""
    if isinstance(node, ast.ClassDef):
        class_outer: list[ast.AST] = [*node.bases, *node.keywords, *node.decorator_list]
        return class_outer, [*node.body], []
    if isinstance(node, _COMPREHENSIONS):
        # the leftmost iterable is evaluated in the enclosing scope, the rest (the
        # targets, the conditions, the element) in the comprehension's own
        first, *rest = node.generators
        comp_body: list[ast.AST] = [first.target, *first.ifs]
        for generator in rest:
            comp_body.extend([generator.target, generator.iter, *generator.ifs])
        if isinstance(node, ast.DictComp):
            comp_body.extend([node.key, node.value])
        else:
            comp_body.append(node.elt)
        return [first.iter, *_walrus_targets(node)], comp_body, []
    args = node.args
    outer: list[ast.AST] = [*args.defaults, *(d for d in args.kw_defaults if d)]
    outer.extend(
        a.annotation
        for a in (
            *args.posonlyargs,
            *args.args,
            *args.kwonlyargs,
            args.vararg,
            args.kwarg,
        )
        if a is not None and a.annotation is not None
    )
    if isinstance(node, ast.Lambda):
        return outer, [node.body], _parameter_names(args)
    outer.extend(node.decorator_list)
    if node.returns is not None:
        outer.append(node.returns)
    return outer, [*node.body], _parameter_names(args)


def _bound_names_of(node: ast.AST) -> list[str]:
    """Names ``node`` binds in its scope, by any means: an assignment or other
    store, an import, a ``def`` / ``class``, an ``except ... as`` target."""
    if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
        return [node.id]
    if isinstance(node, ast.ExceptHandler) and node.name:
        return [node.name]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Import):
        return [a.asname or a.name.split(".")[0] for a in node.names]
    if isinstance(node, ast.ImportFrom):
        return [a.asname or a.name for a in node.names if a.name != "*"]
    if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
        return [node.name]  # ``case Foo() as tc`` / ``case [*tc]`` / ``case tc``
    if isinstance(node, ast.MatchMapping) and node.rest:
        return [node.rest]  # ``case {**tc}``
    return []


def _scope_visible(
    inherited: frozenset[str],
    own: set[str],
    good: set[str],
    declared: set[str],
    module_visible: frozenset[str] | None,
) -> set[str]:
    """The names a scope sees: what it inherits minus what it binds itself, plus
    what it binds to the thing looked for. ``global name`` resolves the name in
    the MODULE, whatever an enclosing function binds; a name the scope also binds
    stays hidden."""
    visible = set((inherited - own - declared) | good)
    if module_visible is not None:
        visible.update((declared - own) & module_visible)
    return visible


def _global_names_of(nodes: list[ast.AST]) -> set[str]:
    return {
        name for node in nodes if isinstance(node, ast.Global) for name in node.names
    }


def _no_aliases(_node: ast.AST) -> list[tuple[str, str]]:
    return []


def _names_by_scope(
    tree: ast.AST,
    binds: Callable[[ast.AST], Iterable[str]],
    aliases: Callable[[ast.AST], Iterable[tuple[str, str]]] = _no_aliases,
) -> dict[int, frozenset[str]]:
    """For the ``id`` of every node of ``tree``: the names that, in the lexical
    scope the node is in, name something ``binds`` accepts.

    ``binds(node)`` gives the names the node binds to the thing looked for (an
    import of a framework module, a name bound to ``sqlalchemy``);
    ``aliases(node)`` gives ``(target, source)`` pairs of a plain re-binding,
    followed to a fixed point. A name resolves as Python does: a scope that binds
    it in any way (a parameter, an assignment, a ``def``) decides, so an unrelated
    local named like an import elsewhere neither hides that import from another
    function nor lends it to itself. A class body is not visible to the functions
    nested in it."""
    result: dict[int, frozenset[str]] = {}

    def resolve(
        roots: list[ast.AST],
        parameters: list[str],
        inherited: frozenset[str],
        *,
        class_body: bool,
        module_visible: frozenset[str] | None,
    ) -> None:
        nodes: list[ast.AST] = []
        nested: list[tuple[_ScopeNode, list[ast.AST], list[str]]] = []
        stack = list(roots)
        while stack:
            node = stack.pop()
            nodes.append(node)
            if isinstance(node, _SCOPES):
                outer, body, nested_parameters = _scope_split(node)
                stack.extend(outer)
                nested.append((node, body, nested_parameters))
            else:
                stack.extend(ast.iter_child_nodes(node))
        own = set(parameters)
        good: set[str] = set()
        pairs: list[tuple[str, str]] = []
        for node in nodes:
            own.update(_bound_names_of(node))
            good.update(binds(node))
            pairs.extend(aliases(node))
        visible = _scope_visible(
            inherited, own, good, _global_names_of(nodes), module_visible
        )
        grown = True
        while grown:  # an alias chain is followed whatever order it was written in
            grown = False
            for target, source in pairs:
                if source in visible and target not in visible:
                    visible.add(target)
                    grown = True
        frozen = frozenset(visible)
        for node in nodes:
            result[id(node)] = frozen
        for node, body, nested_parameters in nested:
            resolve(
                body,
                nested_parameters,
                inherited if class_body else frozen,
                class_body=isinstance(node, ast.ClassDef),
                module_visible=frozen if module_visible is None else module_visible,
            )

    module_roots: list[ast.AST] = [tree]
    resolve(module_roots, [], frozenset(), class_body=False, module_visible=None)
    return result


#: What ``sqlalchemy.engine`` hands out that only DESCRIBES a result or a URL:
#: importing it builds and reaches nothing (everything else there, and all of
#: ``sqlalchemy.pool``, is refused).
_ENGINE_VALUE_TYPES = frozenset(
    {
        "CursorResult",
        "Result",
        "ResultProxy",
        "Row",
        "RowMapping",
        "Connection",
        "URL",
        "make_url",
    }
)


def _sqlalchemy_dynamic_imports(tree: ast.AST) -> set[int]:
    """The ``id`` of every call that imports ``sqlalchemy`` (or a submodule) by a
    constant name: ``importlib.import_module("sqlalchemy")``, ``__import__``."""
    modules, functions = _dynamic_import_callables(tree)
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = _dynamic_import_target(node, modules, functions)
            if target is not None and target[1].split(".")[0] == "sqlalchemy":
                found.add(id(node))
    return found


def _rooted_in_sqlalchemy(
    expr: ast.expr, bound: frozenset[str], sa_imports: set[int]
) -> bool:
    """``expr`` is a chain of attributes and calls that starts at a name bound to
    ``sqlalchemy`` or at a constant dynamic import of it."""
    while True:
        if isinstance(expr, ast.Call):
            if id(expr) in sa_imports:
                return True
            expr = expr.func
        elif isinstance(expr, ast.Attribute):
            expr = expr.value
        else:
            return isinstance(expr, ast.Name) and expr.id in bound


def _sqlalchemy_bound_names(
    tree: ast.AST, sa_imports: set[int]
) -> dict[int, frozenset[str]]:
    """Per node, the names bound to ``sqlalchemy`` or something imported from it
    (a submodule imported with ``from sqlalchemy.ext import asyncio as aio``
    cannot be told from a class, so both count), or assigned a constant dynamic
    import of it (``sa = importlib.import_module("sqlalchemy")``), or re-bound
    from such a name by a plain assignment (``other = sa``), however long the
    chain and in whatever order it is written. Names resolve by lexical scope
    (:func:`_names_by_scope`): ``alias = sa`` in one function makes ``alias`` a
    ``sqlalchemy`` name there only, not in a function that assigns it something
    else."""

    def assigned(node: ast.AST) -> tuple[list[ast.expr], ast.expr | None]:
        if isinstance(node, ast.Assign):
            return node.targets, node.value
        if isinstance(node, ast.AnnAssign):
            return [node.target], node.value
        return [], None

    def binds(node: ast.AST) -> list[str]:
        targets, value = assigned(node)
        if isinstance(value, ast.Call) and id(value) in sa_imports:
            return [t.id for t in targets if isinstance(t, ast.Name)]
        if isinstance(node, ast.Import):
            return [
                alias.asname or "sqlalchemy"
                for alias in node.names
                if alias.name.split(".")[0] == "sqlalchemy"
            ]
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and (node.module or "").split(".")[0] == "sqlalchemy"
        ):
            # a result / URL type is a value, not a namespace of engine factories:
            # ``getattr(Row, "__name__")`` is not a factory lookup
            return [
                a.asname or a.name
                for a in node.names
                if a.name != "*" and a.name not in _ENGINE_VALUE_TYPES
            ]
        return []

    def rebinds(node: ast.AST) -> list[tuple[str, str]]:
        targets, value = assigned(node)
        if not isinstance(value, ast.Name):
            return []
        return [(t.id, value.id) for t in targets if isinstance(t, ast.Name)]

    return _names_by_scope(tree, binds, rebinds)


def _chain(expr: ast.expr) -> tuple[str | None, set[str]]:
    """``(root name, every name along the chain)`` of ``a.b().c`` -> ``a``,
    ``{a, b, c}``; the root is ``None`` when the chain starts at no name."""
    names: set[str] = set()
    while True:
        if isinstance(expr, ast.Attribute):
            names.add(expr.attr)
            expr = expr.value
        elif isinstance(expr, ast.Call):
            expr = expr.func
        elif isinstance(expr, ast.Name):
            names.add(expr.id)
            return expr.id, names
        else:
            return None, names
