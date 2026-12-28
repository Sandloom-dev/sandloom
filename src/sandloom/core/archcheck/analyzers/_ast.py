"""AST parsing, caching, dynamic-import, and import-reference helpers."""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator, Sequence
from pathlib import Path


@functools.lru_cache(maxsize=4096)
def _parse_cached(path: str, _mtime_ns: int, _size: int) -> tuple[str, ast.AST]:
    source = Path(path).read_text(encoding="utf-8")
    return source, ast.parse(source, filename=path)


def _parsed(file_path: Path) -> tuple[str, ast.AST]:
    """``(source, tree)`` of a file, parsed once per run.

    ``sandloom check`` runs a dozen analyzers over every module file; the cache key
    includes the file's mtime and size, so an edited file is re-parsed. The
    returned tree is shared — analyzers only read it.
    """
    st = file_path.stat()
    return _parse_cached(str(file_path), st.st_mtime_ns, st.st_size)


def read_source(file_path: Path) -> str:
    return _parsed(file_path)[0]


def parse_file(file_path: Path) -> ast.AST:
    return _parsed(file_path)[1]


def _const_str(node: ast.AST | None) -> str | None:
    """A string the analyzer can prove statically (literal, ``+`` or f-string)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _const_str(node.left), _const_str(node.right)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = [_const_str(v) for v in node.values]
        return "".join(p for p in parts if p is not None) if None not in parts else None
    return None


def _is_getattr(func: ast.AST, builtins_aliases: set[str]) -> bool:
    return (isinstance(func, ast.Name) and func.id == "getattr") or (
        isinstance(func, ast.Attribute)
        and func.attr == "getattr"
        and isinstance(func.value, ast.Name)
        and func.value.id in builtins_aliases
    )


def _reflective_attr_names(tree: ast.AST) -> list[tuple[int, ast.AST | None, str]]:  # noqa: C901
    """``(line, target, attr)`` of attributes reached by name, not by dot.

    ``getattr(obj, "x")`` / ``builtins.getattr(obj, "x")`` (target ``obj``) and
    ``operator.attrgetter("x")`` / ``attrgetter("a.x")`` (target ``None``; one
    entry per dotted segment) — the reflective spellings of ``obj.x``.
    """
    builtins_aliases = {"builtins"}
    operator_aliases = {"operator"}
    attrgetters = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "builtins":
                    builtins_aliases.add(alias.asname or "builtins")
                elif alias.name == "operator":
                    operator_aliases.add(alias.asname or "operator")
        elif isinstance(node, ast.ImportFrom) and node.module == "operator":
            for alias in node.names:
                if alias.name == "attrgetter":
                    attrgetters.add(alias.asname or "attrgetter")
    out: list[tuple[int, ast.AST | None, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if _is_getattr(func, builtins_aliases) and len(node.args) >= 2:
            attr = _const_str(node.args[1])
            if attr is not None:
                out.append((node.lineno, node.args[0], attr))
        elif (isinstance(func, ast.Name) and func.id in attrgetters) or (
            isinstance(func, ast.Attribute)
            and func.attr == "attrgetter"
            and isinstance(func.value, ast.Name)
            and func.value.id in operator_aliases
        ):
            for arg in node.args:
                dotted = _const_str(arg)
                for attr in (dotted or "").split("."):
                    if attr:
                        out.append((node.lineno, None, attr))  # noqa: PERF401 - cold path (startup / diagnostics)
    return out


def _dynamic_import_callables(tree: ast.AST) -> tuple[set[str], set[str]]:  # noqa: C901
    """``(module_aliases, function_names)`` that perform a dynamic import.

    ``module_aliases`` name the ``importlib`` / ``builtins`` modules (so
    ``<alias>.import_module`` / ``<alias>.__import__`` import); ``function_names``
    are bare names bound to ``importlib.import_module`` or ``__import__``
    (``from importlib import import_module as im``, ``im = il.import_module``).
    """
    modules = {"importlib", "builtins"}
    functions = {"__import__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("importlib", "builtins"):
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            for alias in node.names:
                if (node.module, alias.name) in (
                    ("importlib", "import_module"),
                    ("builtins", "__import__"),
                ):
                    functions.add(alias.asname or alias.name)
    # One level of plain re-binding: ``imp = importlib.import_module``.
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
            if not isinstance(target, ast.Name):
                continue
            if (isinstance(value, ast.Name) and value.id in functions) or (
                isinstance(value, ast.Attribute)
                and value.attr in ("import_module", "__import__")
                and isinstance(value.value, ast.Name)
                and value.value.id in modules
            ):
                functions.add(target.id)
    return modules, functions


def _dynamic_import_target(
    node: ast.Call, modules: set[str], functions: set[str]
) -> tuple[str, str] | None:
    """``(label, module)`` when ``node`` is a dynamic import with a statically
    known module name, else ``None``."""
    func = node.func
    if isinstance(func, ast.Name) and func.id in functions:
        label = func.id
    elif (
        isinstance(func, ast.Attribute)
        and func.attr in ("import_module", "__import__")
        and isinstance(func.value, ast.Name)
        and func.value.id in modules
    ):
        label = f"{func.value.id}.{func.attr}"
    else:
        return None
    kwargs = {k.arg: k.value for k in node.keywords if k.arg}
    name = _const_str(node.args[0] if node.args else kwargs.get("name"))
    if not name:
        return None
    if name.startswith("."):
        package = _const_str(
            node.args[1] if len(node.args) > 1 else kwargs.get("package")
        )
        level = len(name) - len(name.lstrip("."))
        resolved = (
            resolve_relative(package.split("."), level, name[level:] or None)
            if package
            else None
        )
        if resolved is None:
            return None
        # resolve_relative treats ``package`` as the importing module's
        # package: ``import_module(".x", "a.b")`` is ``a.b.x``.
        name = resolved
    return label, name


def dynamic_imports(tree: ast.AST) -> list[tuple[int, str, str]]:
    """``(line, module, call text)`` of each constant-string dynamic import.

    Covers ``importlib.import_module`` and ``__import__`` under any alias
    (``import importlib as il``, ``from importlib import import_module as im``,
    ``builtins.__import__``, a re-bound name) with a statically known module
    name (literal, constant concatenation, constant f-string). A relative
    ``import_module(".x", "pkg")`` is resolved against a constant package.
    """
    modules, functions = _dynamic_import_callables(tree)
    out: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            target = _dynamic_import_target(node, modules, functions)
            if target is not None:
                label, name = target
                out.append((node.lineno, name, f"{label}('{name}')"))
    return out


def _root_name_and_attrs(expr: ast.AST) -> tuple[str | None, list[str]]:
    """Return ``(root_name, attrs)`` for attribute chains like ``x.y.z``."""
    attrs: list[str] = []
    cur = expr
    while isinstance(cur, ast.Attribute):
        attrs.append(cur.attr)
        cur = cur.value
    root = cur.id if isinstance(cur, ast.Name) else None
    attrs.reverse()
    return root, attrs


def _callee(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _keyword_names(node: ast.Call) -> list[str]:
    """Keyword names of a call, including the keys of a literal ``**{...}``."""
    names: list[str] = []
    for keyword in node.keywords:
        if keyword.arg is not None:
            names.append(keyword.arg)
        elif isinstance(keyword.value, ast.Dict):
            names.extend(
                key.value
                for key in keyword.value.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            )
    return names


def _is_true(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _all_lines(tree: ast.AST) -> set[int]:
    """Every line a node of ``tree`` starts on."""
    return {n.lineno for n in ast.walk(tree) if hasattr(n, "lineno")}


def _has_marker(line: str, marker: str) -> bool:
    """``marker`` on ``line`` followed by a non-empty justification."""
    idx = line.find(marker)
    return idx >= 0 and bool(line[idx + len(marker) :].strip(" :-—"))


def resolve_relative(package: list[str], level: int, module: str | None) -> str | None:
    """Resolve ``from <dots><module> import ...`` to an absolute module name."""
    if level - 1 > len(package):
        return None
    anchor = package[: len(package) - (level - 1)]
    if module:
        anchor = anchor + module.split(".")
    return ".".join(anchor) if anchor else None


def _package_of(py_path: Path, source_root: Path | None) -> list[str]:
    """The dotted package (as parts) ``py_path`` lives in under ``source_root``."""
    if source_root is None:
        return []
    try:
        rel = py_path.relative_to(source_root)
    except ValueError:
        return []
    # A module and a package's ``__init__`` both live in their directory.
    return list(rel.parts[:-1])


def _assignment_pairs(node: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    """``(name, value)`` of a plain assignment, a walrus or an annotated
    assignment with a value; a tuple target paired with a tuple value of the
    same length is paired element by element (``a, b = event, 1``)."""
    if isinstance(node, ast.Assign):
        pairs = [(target, node.value) for target in node.targets]
    elif isinstance(node, ast.AnnAssign | ast.NamedExpr) and node.value is not None:
        pairs = [(node.target, node.value)]
    else:
        return
    while pairs:
        target, value = pairs.pop()
        if isinstance(target, ast.Name):
            yield target.id, value
        elif (
            isinstance(target, ast.Tuple | ast.List)
            and isinstance(value, ast.Tuple | ast.List)
            and len(target.elts) == len(value.elts)
            and not any(isinstance(e, ast.Starred) for e in (*target.elts, *value.elts))
        ):
            pairs.extend(zip(target.elts, value.elts, strict=True))


def import_refs(tree: ast.AST, package: Sequence[str]) -> list[tuple[int, str, str]]:
    """``(line, absolute module, source text)`` of every import in ``tree``.

    ``from m import a, b`` yields ``m.a`` and ``m.b`` — the analyzer cannot
    tell a submodule from a symbol, and ``from sandloom import identity`` must
    resolve to ``sandloom_identity``, not to the bare namespace ``sandloom`` (a star
    import yields ``m``). Relative imports are resolved against ``package``;
    constant-string dynamic imports (:func:`dynamic_imports`) are included.
    """
    refs: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            refs.extend(
                (node.lineno, a.name, f"import {a.name}") for a in node.names if a.name
            )
        elif isinstance(node, ast.ImportFrom):
            base = (
                resolve_relative(list(package), node.level, node.module)
                if node.level
                else node.module
            )
            if not base:
                continue
            names = ", ".join(a.name for a in node.names)
            text = f"from {'.' * node.level}{node.module or ''} import {names}"
            for alias in node.names:
                target = base if alias.name == "*" else f"{base}.{alias.name}"
                refs.append((node.lineno, target, text))
    refs.extend(dynamic_imports(tree))
    return refs


def parse_imports(py_path: Path, *, source_root: Path) -> list[str]:
    """Absolute module names a file imports (see :func:`import_refs`)."""
    try:
        tree = parse_file(py_path)
    except Exception:  # noqa: BLE001 - unparsable file contributes no imports
        return []
    return [m for _l, m, _t in import_refs(tree, _package_of(py_path, source_root))]
