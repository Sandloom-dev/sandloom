"""Contract DTO leakage analyzer."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from sandloom.core.archcheck.analyzers._ast import (
    _root_name_and_attrs,
    parse_file,
    resolve_relative,
)


def _is_contract_method_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "contract_method"
    return isinstance(target, ast.Attribute) and target.attr == "contract_method"


def _annotation_roots(node: ast.AST | None) -> list[tuple[str, list[str]]]:
    """``(root_name, attrs)`` of every name an annotation expression uses."""
    if node is None:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        try:
            node = ast.parse(node.value, mode="eval").body
        except SyntaxError:
            return []
    if isinstance(node, ast.Attribute):
        root, attrs = _root_name_and_attrs(node)
        return [(root, attrs)] if root is not None else []
    if isinstance(node, ast.Name):
        return [(node.id, [])]
    roots: list[tuple[str, list[str]]] = []
    for child in ast.iter_child_nodes(node):
        roots += _annotation_roots(child)
    return roots


def find_contract_dto_leaks(
    file_path: Path,
    module_package: str,
    *,
    source_root: Path,
    generated: Path | None = None,
) -> list[str]:
    """Contract signatures naming a DTO of the module's OWN package that has
    no generated copy (SANDLOOM-C012).

    A provider authors its contract DTOs in its own package; ``sandloom
    generate`` copies each one a signature names into the shared DTO package
    (``generated``: the module's ``<shared>/contracts/<module>_dto.py``),
    where every caller imports the copy. A ``@contract`` class's public
    method or a ``@contract_method`` whose annotation names a model / Enum
    defined in this file or imported from ``module_package`` (absolute or
    relative import) is reported when ``generated`` lacks a class of that
    name: run ``sandloom generate``. Static mirror of the generated-files
    check, so ``sandloom check`` catches a missing copy early (without
    ``generated``, nothing is reported).
    """
    if generated is None:
        return []
    try:
        tree = parse_file(file_path)
    except SyntaxError:
        return []
    package = _dto_file_package(file_path, module_package, source_root)
    from_imports, module_aliases = _dto_import_bindings(tree, package)
    origins = _DtoOrigins(
        package=package,
        own=module_package,
        local_classes={
            node.name
            for node in getattr(tree, "body", [])
            if isinstance(node, ast.ClassDef)
        },
        from_imports=from_imports,
        module_aliases=module_aliases,
    )
    copies = _generated_classes(generated)
    violations: list[str] = []
    for node in _contract_signature_functions(tree):
        violations += _contract_method_dto_leaks(node, origins, copies, generated)
    return violations


def _generated_classes(path: Path) -> set[str]:
    """Class names a generated DTO module defines (empty when absent)."""
    try:
        tree = parse_file(path)
    except (OSError, SyntaxError):
        return set()
    return {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}


def _is_contract_class_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(target, ast.Name):
        return target.id == "contract"
    return isinstance(target, ast.Attribute) and target.attr == "contract"


def _contract_signature_functions(
    tree: ast.AST,
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """``@contract_method`` functions and the public methods of ``@contract``
    classes (the L1 provider)."""
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if any(_is_contract_method_decorator(d) for d in node.decorator_list):
                found.append(node)
        elif isinstance(node, ast.ClassDef) and any(
            _is_contract_class_decorator(d) for d in node.decorator_list
        ):
            found += [
                item
                for item in node.body
                if isinstance(item, ast.AsyncFunctionDef)
                and not item.name.startswith("_")
                and item not in found
            ]
    return found


def _dto_file_package(
    file_path: Path, module_package: str, source_root: Path
) -> list[str]:
    """The package (as parts) ``file_path`` lives in; the module's if outside."""
    try:
        rel = file_path.relative_to(source_root)
        package = list(rel.with_suffix("").parts)[:-1]
        if file_path.name == "__init__.py":
            package = list(rel.parts[:-1])
    except ValueError:
        package = module_package.split(".")
    return package


def _dto_import_bindings(
    tree: ast.AST, package: list[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """``(from_imports, module_aliases)`` bound by the file's imports.

    ``from_imports``: name -> the module it comes from (``from m import X``);
    ``module_aliases``: name -> the module it IS (``import m as X``).
    """
    from_imports: dict[str, str] = {}
    module_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = (
                resolve_relative(package, node.level, node.module)
                if node.level
                else node.module
            )
            if not source:
                continue
            for alias in node.names:
                bound = alias.asname or alias.name
                from_imports[bound] = source
                module_aliases.setdefault(bound, f"{source}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    module_aliases[alias.asname] = alias.name
                else:
                    top = alias.name.split(".")[0]
                    module_aliases[top] = top
    return from_imports, module_aliases


@dataclass(frozen=True)
class _DtoOrigins:
    """Where the names a contract-method annotation uses come from."""

    package: list[str]
    own: str
    local_classes: set[str]
    from_imports: dict[str, str]
    module_aliases: dict[str, str]

    def owned(self, dotted: str | None) -> bool:
        own = self.own
        return bool(dotted) and (dotted == own or str(dotted).startswith(own + "."))

    def origin(self, root: str, attrs: list[str]) -> str | None:
        """Why ``root.attrs`` is the module's OWN class, else ``None``."""
        if not attrs and root in self.local_classes:
            return f"defined in {'.'.join(self.package)}"
        if (
            not attrs
            and root in self.from_imports
            and self.owned(self.from_imports[root])
        ):
            return f"imported from {self.from_imports[root]}"
        if attrs and root in self.module_aliases:
            dotted = ".".join([self.module_aliases[root], *attrs[:-1]])
            if self.owned(dotted):
                return f"imported from {dotted}"
        return None


def _contract_method_dto_leaks(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    origins: _DtoOrigins,
    copies: set[str],
    generated: Path,
) -> list[str]:
    all_args = [
        *node.args.posonlyargs,
        *node.args.args,
        *node.args.kwonlyargs,
    ]
    annotations = [(a.arg, a.annotation) for a in all_args]
    annotations.append(("return", node.returns))
    reported: set[str] = set()
    violations: list[str] = []
    for position, ann in annotations:
        for root, attrs in _annotation_roots(ann):
            origin = origins.origin(root, attrs)
            if origin is None:
                continue
            shown = ".".join([root, *attrs])
            if shown in reported or (attrs[-1] if attrs else root) in copies:
                continue
            reported.add(shown)
            violations.append(
                f"Line {node.lineno}: contract method '{node.name}' "
                f"({position}) uses {shown} {origin}, which has no generated "
                f"copy in {generated.name} (callers import the copy): run "
                "`sandloom generate`"
            )
    return violations
