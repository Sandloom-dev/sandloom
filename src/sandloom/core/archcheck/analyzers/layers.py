"""UoW, best-effort effect, API-layer, ORM-leakage, and schema analyzers."""

from __future__ import annotations

import ast
from collections.abc import Sequence
from pathlib import Path

from sandloom.core.archcheck.analyzers._ast import (
    _has_marker,
    _parsed,
    _root_name_and_attrs,
    dynamic_imports,
    parse_file,
)

#: FastAPI HTTP method decorator names.
HTTP_METHODS = frozenset(
    {"get", "post", "put", "delete", "patch", "options", "head", "trace", "websocket"}
)

#: Directory / file names that mark a module's API (presentation) layer.
API_DIR_HINTS = frozenset({"api", "routers", "routes", "endpoints", "presentation"})

API_FILE_HINTS = frozenset({"api.py", "router.py", "routes.py"})


def is_endpoint_decorator(dec: ast.AST) -> bool:
    """Detect ``@router.get`` / ``@app.post`` / ``@api_router.put(...)``."""
    target = dec.func if isinstance(dec, ast.Call) else dec
    root, attrs = _root_name_and_attrs(target)
    if not attrs or attrs[-1] not in HTTP_METHODS:
        return False
    if isinstance(root, str) and any(
        k in root.lower() for k in ("router", "app", "api")
    ):
        return True
    return any("router" in a.lower() for a in attrs)


def endpoint_method(dec: ast.AST) -> str | None:
    target = dec.func if isinstance(dec, ast.Call) else dec
    _root, attrs = _root_name_and_attrs(target)
    if not attrs:
        return None
    return attrs[-1] if attrs[-1] in HTTP_METHODS else None


def has_any_endpoint(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(is_endpoint_decorator(d) for d in node.decorator_list)
        for node in ast.walk(tree)
    )


def _package_relative_dirs(path: Path) -> tuple[str, ...]:
    """Directories between the top of ``path``'s package chain and the file.

    Without an explicit module root the API layer is judged only inside the
    file's own package (directories carrying ``__init__.py``), never by an
    unrelated ancestor such as ``/srv/api/`` or ``~/routes/``. A file outside
    any package (an analyzer fixture) is judged by its parent directory.
    """
    dirs: list[str] = []
    cur = path.parent
    while (cur / "__init__.py").exists() and cur.parent != cur:
        dirs.append(cur.name)
        cur = cur.parent
    if not dirs:
        return (path.parent.name,)
    return tuple(reversed(dirs))


def is_api_file(path: Path, module_root: Path | None = None) -> bool:
    """``path`` belongs to a module's API (presentation) layer.

    Judged on the path RELATIVE to ``module_root`` (the business module's
    package directory) — an ``api`` component above the module (a checkout in
    ``/srv/api/``) must not exempt every file from the rule. Without a module
    root the file's own package chain is used.
    """
    if module_root is not None:
        try:
            dirs: tuple[str, ...] = path.relative_to(module_root).parts[:-1]
        except ValueError:
            dirs = _package_relative_dirs(path)
    else:
        dirs = _package_relative_dirs(path)
    return bool(set(dirs) & API_DIR_HINTS) or path.name in API_FILE_HINTS


UOW_FORBIDDEN_METHODS = frozenset({"commit", "rollback"})


def find_uow_boundary_breaks(file_path: Path) -> list[str]:
    violations: list[str] = []
    for node in ast.walk(parse_file(file_path)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in UOW_FORBIDDEN_METHODS
            and not node.args
            and not node.keywords
        ):
            violations.append(f"Line {node.lineno}: .{node.func.attr}()")  # noqa: PERF401 - cold path (startup / diagnostics)
    return violations


def find_unawaited_get_core(file_path: Path) -> list[str]:
    """Direct ``get_core(request)`` calls that are not awaited (0.6.0 break).

    ``sandloom.core.di.get_core`` is ``async`` since 0.6.0 (no thread-pool hop per
    request). ``Depends(get_core)`` is unchanged; a DIRECT call must be
    ``await get_core(request)`` — or use the sync accessor
    ``core_from_request(request)``. An un-awaited call returns a coroutine
    (and a "never awaited" warning) instead of the runtime.
    """
    tree = parse_file(file_path)
    awaited = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Await)}
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in awaited:
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr
            if isinstance(func, ast.Attribute)
            else None
        )
        if name == "get_core" and (node.args or node.keywords):
            out.append(
                f"Line {node.lineno}: get_core(...) not awaited — use "
                "`await get_core(request)` or `core_from_request(request)`"
            )
    return out


#: Write-path effects whose ``required=False`` form is best-effort (0.7).
BEST_EFFORT_EFFECTS = frozenset(
    {"publish_event", "publish_event_versions", "record_audit"}
)

#: Comment that allows ONE best-effort call; it must carry a justification.
BEST_EFFORT_MARKER = "# sandloom: best-effort"


def _best_effort_effect_names(tree: ast.AST) -> dict[str, str]:
    """Local name -> effect it is bound to (``publish_event as emit``, ``emit =
    publish_event``, ``emit = di.publish_event``); the plain names map to
    themselves."""
    names = {n: n for n in BEST_EFFORT_EFFECTS}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in BEST_EFFORT_EFFECTS and alias.asname:
                    names[alias.asname] = alias.name
    # One level of plain re-binding (``functools.partial`` is not followed).
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            value = node.value
            if isinstance(value, ast.Name) and value.id in names:
                names[node.targets[0].id] = names[value.id]
            elif isinstance(value, ast.Attribute) and value.attr in BEST_EFFORT_EFFECTS:
                names[node.targets[0].id] = value.attr
    return names


def find_unmarked_best_effort_effects(file_path: Path) -> list[str]:  # noqa: C901
    """``publish_event`` / ``record_audit`` downgraded to best-effort, unmarked.

    Since 0.7 both are GUARANTEED by default (outside a Unit of Work they
    raise). ``required=False`` — or any non-literal ``required=`` the analyzer
    cannot prove is ``True``, including one that may arrive through
    ``**kwargs`` — opts into best-effort: an event published straight to the
    bus (no outbox, no retry) or an audit record silently skipped. A business
    module may do that only with an explicit ``# sandloom: best-effort <reason>``
    comment on a line of the call or on the line directly above it. Aliased
    imports (``publish_event as emit``) and re-bound names count as the effect.
    """
    source, tree = _parsed(file_path)
    lines = source.splitlines()
    effects = _best_effort_effect_names(tree)
    out: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            name = effects.get(func.id)
        elif isinstance(func, ast.Attribute) and func.attr in BEST_EFFORT_EFFECTS:
            name = func.attr
        else:
            name = None
        if name is None:
            continue
        kw = next((k for k in node.keywords if k.arg == "required"), None)
        splat = next((k for k in node.keywords if k.arg is None), None)
        if kw is None and splat is None:
            continue
        if kw is not None and (
            isinstance(kw.value, ast.Constant) and kw.value.value is True
        ):
            continue
        first = max(node.lineno - 1, 1)
        last = node.end_lineno or node.lineno
        if any(_has_best_effort_marker(lines[i - 1]) for i in range(first, last + 1)):
            continue
        shown = func.id if isinstance(func, ast.Name) else name
        if shown != name:
            shown = f"{shown} (= {name})"
        if kw is not None:
            required = f"required={ast.unparse(kw.value)}"
        else:
            assert splat is not None  # noqa: S101 - type narrowing of an invariant
            required = f"**{ast.unparse(splat.value)}"
        out.append(
            f"Line {node.lineno}: {shown}(..., {required}) "
            f"is best-effort — drop it (guaranteed, needs a UoW) or justify it "
            f"with `{BEST_EFFORT_MARKER} <reason>`"
        )
    return out


def _has_best_effort_marker(line: str) -> bool:
    return _has_marker(line, BEST_EFFORT_MARKER)


def find_endpoints_outside_api(
    file_path: Path, *, module_root: Path | None = None
) -> list[str]:
    """Endpoints defined in a non-API file (empty for API-layer files).

    ``module_root`` is the business module's directory; the API layer is
    judged on the path relative to it (see :func:`is_api_file`).
    """
    if is_api_file(file_path, module_root):
        return []
    try:
        tree = parse_file(file_path)
    except SyntaxError:
        return []
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            decs = [d for d in node.decorator_list if is_endpoint_decorator(d)]
            if decs:
                methods = sorted({m for m in map(endpoint_method, decs) if m})
                violations.append(
                    f"Line {node.lineno}: endpoint ({', '.join(methods) or 'router'})"
                    f" defined in non-API file: function '{node.name}'"
                )
    return violations


def _is_models_module(name: str, roots: Sequence[str]) -> bool:
    return any(name.startswith(r + ".") for r in roots) and ".models" in name


def collect_models_imports(  # noqa: C901
    tree: ast.AST, *, model_roots: Sequence[str] = ("sandloom",)
) -> tuple[set[str], set[str], list[tuple[int, str]], list[tuple[int, str]]]:
    """``(models_aliases, imported_model_names, model_imports, sqlalchemy_imports)``.

    ``model_roots`` are the top-level packages whose ``.models`` count as ORM
    (``sandloom`` for the framework; an application adds its own package).
    """
    models_aliases: set[str] = set()
    imported_model_names: set[str] = set()
    import_violations: list[tuple[int, str]] = []
    sqlalchemy_violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                fullname = alias.name
                if fullname.startswith("sqlalchemy"):
                    sqlalchemy_violations.append((node.lineno, f"import {fullname}"))
                if _is_models_module(fullname, model_roots):
                    import_violations.append((node.lineno, f"import {fullname}"))
                    if alias.asname:
                        models_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.startswith("sqlalchemy"):
                target = ", ".join(a.asname or a.name for a in node.names)
                sqlalchemy_violations.append(
                    (node.lineno, f"from {mod} import {target}")
                )
            if _is_models_module(mod, model_roots):
                targets = ", ".join(a.asname or a.name for a in node.names)
                import_violations.append((node.lineno, f"from {mod} import {targets}"))
                for a in node.names:
                    imported_model_names.add(a.asname or a.name)
            if any(mod.startswith(r + ".") for r in model_roots) and (
                ".models" not in mod
            ):
                for a in node.names:
                    if a.name == "models":
                        models_aliases.add(a.asname or "models")
                        import_violations.append(
                            (node.lineno, f"from {mod} import {a.asname or a.name}")
                        )
            # Relative ``from ..models import X`` / ``from .. import models``.
            if node.level > 0:
                if (
                    mod == "models"
                    or mod.startswith("models.")
                    or (".models" in f".{mod}")
                ):
                    targets = ", ".join(a.asname or a.name for a in node.names)
                    import_violations.append(
                        (node.lineno, f"from {'.' * node.level}{mod} import {targets}")
                    )
                    for a in node.names:
                        imported_model_names.add(a.asname or a.name)
                elif not mod:
                    for a in node.names:
                        if a.name == "models":
                            models_aliases.add(a.asname or "models")
                            import_violations.append(
                                (node.lineno, f"from {'.' * node.level} import models")
                            )
    return (
        models_aliases,
        imported_model_names,
        import_violations,
        sqlalchemy_violations,
    )


def _annotation_uses_orm(  # noqa: C901
    expr: ast.AST, models_aliases: set[str], imported_model_names: set[str]
) -> tuple[bool, str]:
    if isinstance(expr, ast.Name):
        if expr.id in imported_model_names:
            return True, f"annotation references ORM model '{expr.id}'"
        return False, ""
    if isinstance(expr, ast.Attribute):
        root, attrs = _root_name_and_attrs(expr)
        if root in models_aliases:
            dotted = ".".join([root, *attrs])
            return True, f"annotation references ORM model via alias '{dotted}'"
        if root in imported_model_names:
            return True, f"annotation references ORM model '{root}'"
        return False, ""
    if isinstance(expr, ast.Subscript):
        ok, msg = _annotation_uses_orm(expr.value, models_aliases, imported_model_names)
        if ok:
            return ok, msg
        elts = expr.slice.elts if isinstance(expr.slice, ast.Tuple) else [expr.slice]
        for elt in elts:
            ok, msg = _annotation_uses_orm(elt, models_aliases, imported_model_names)
            if ok:
                return ok, msg
        return False, ""
    if isinstance(expr, ast.BinOp):  # ``Model | None``
        for side in (expr.left, expr.right):
            ok, msg = _annotation_uses_orm(side, models_aliases, imported_model_names)
            if ok:
                return ok, msg
        return False, ""
    if isinstance(expr, ast.Tuple | ast.List | ast.Set):
        for elt in expr.elts:
            ok, msg = _annotation_uses_orm(elt, models_aliases, imported_model_names)
            if ok:
                return ok, msg
    return False, ""


def scan_endpoint(  # noqa: C901
    func: ast.FunctionDef | ast.AsyncFunctionDef,
    models_aliases: set[str],
    imported_model_names: set[str],
) -> list[str]:
    violations: list[str] = []
    for dec in func.decorator_list:
        if isinstance(dec, ast.Call) and is_endpoint_decorator(dec):
            for kw in dec.keywords or []:
                if kw.arg == "response_model":
                    ok, msg = _annotation_uses_orm(
                        kw.value, models_aliases, imported_model_names
                    )
                    if ok:
                        violations.append(f"Line {dec.lineno}: response_model {msg}")
    if func.returns:
        ok, msg = _annotation_uses_orm(
            func.returns, models_aliases, imported_model_names
        )
        if ok:
            violations.append(f"Line {func.lineno}: function return {msg}")
    args = [
        *getattr(func.args, "posonlyargs", []),
        *func.args.args,
        *func.args.kwonlyargs,
    ]
    if func.args.vararg:
        args.append(func.args.vararg)
    if func.args.kwarg:
        args.append(func.args.kwarg)
    for arg in args:
        if arg.annotation:
            ok, msg = _annotation_uses_orm(
                arg.annotation, models_aliases, imported_model_names
            )
            if ok:
                violations.append(f"Line {arg.lineno}: parameter {msg}")
    for node in ast.walk(func):
        if isinstance(node, ast.Name) and node.id in imported_model_names:
            violations.append(f"Line {node.lineno}: body uses ORM model '{node.id}'")
        elif isinstance(node, ast.Attribute):
            root, attrs = _root_name_and_attrs(node)
            if root in models_aliases and attrs:
                violations.append(
                    f"Line {node.lineno}: body uses ORM via alias '{root}.{attrs[0]}'"
                )
    return violations


def find_orm_leakage(
    file_path: Path, *, model_roots: Sequence[str] = ("sandloom",)
) -> list[str]:
    """ORM/SQLAlchemy leakage in a file that defines endpoints."""
    try:
        tree = parse_file(file_path)
    except SyntaxError:
        return []
    if not has_any_endpoint(tree):
        return []
    aliases, names, model_imports, sqla_imports = collect_models_imports(
        tree, model_roots=model_roots
    )
    violations = [
        f"Line {ln}: import of ORM models in endpoint file: {text}"
        for ln, text in model_imports
    ] + [
        f"Line {ln}: sqlalchemy import in endpoint file: {text}"
        for ln, text in sqla_imports
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and any(
            is_endpoint_decorator(d) for d in node.decorator_list
        ):
            violations += scan_endpoint(node, aliases, names)
    return violations


def _names_models(dotted: str) -> bool:
    return "models" in dotted.split(".")


def find_schema_orm_imports(file_path: Path) -> list[str]:
    """ORM / SQLAlchemy imports in a module's ``schemas`` (package or file).

    Every spelling of a ``models`` import counts: ``import x.models``,
    ``from x.models import M``, ``from x import models``, the relative
    ``from ..models import M`` / ``from .. import models``, and a dynamic
    import of a ``*.models`` module; so does any ``sqlalchemy`` import.
    """
    tree = parse_file(file_path)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _names_models(alias.name) or alias.name.startswith("sqlalchemy"):
                    violations.append(f"Line {node.lineno}: import {alias.name}")  # noqa: PERF401 - cold path (startup / diagnostics)
        elif isinstance(node, ast.ImportFrom):
            names = ", ".join(a.name for a in node.names)
            mod = node.module or ""
            shown = f"{'.' * node.level}{mod}"
            if (
                _names_models(mod)
                or (node.level == 0 and mod.startswith("sqlalchemy"))
                or any(a.name == "models" for a in node.names)
            ):
                violations.append(f"Line {node.lineno}: from {shown} import {names}")
    for line, name, text in dynamic_imports(tree):
        if _names_models(name) or name.startswith("sqlalchemy"):
            violations.append(f"Line {line}: {text}")
    return violations
