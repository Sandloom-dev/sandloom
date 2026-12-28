"""Module test import-boundary analyzers."""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path

from sandloom.core.archcheck.analyzers._ast import _package_of, import_refs, parse_file

#: Kernel internals a module's TESTS must not import: the harness
#: (``sandloom.core.testing`` — plugin fixtures, ``make_user_headers``, UoW helpers)
#: covers what they were used for, and it is the one surface the framework
#: keeps stable for tests.
FORBIDDEN_TEST_IMPORTS = frozenset(
    {
        "sandloom.core._internal",
        "sandloom.core.sql_alchemy",
        "sandloom.core.database",
        "sandloom.core.drivers",
    }
)


def _is_forbidden_test_import(module: str) -> bool:
    return any(
        module == m or module.startswith(m + ".") for m in FORBIDDEN_TEST_IMPORTS
    )


def kernel_internal_test_imports(file_path: Path) -> list[tuple[int, str, str]]:
    """``(line, imported module, source text)`` of each kernel-internal import.

    The context-free subset of the ``test-imports`` rule (no module context
    needed); ``sandloom check`` runs the whitelist :func:`module_test_import_hits`.

    Covers ``import x``, ``from x import y`` and ``from sandloom.core import
    database``-style spellings, at any nesting (function-local imports too).
    """
    hits: list[tuple[int, str, str]] = []
    for node in ast.walk(parse_file(file_path)):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = ", ".join(a.name for a in node.names)
            text = f"from {node.module} import {names}"
            if _is_forbidden_test_import(node.module):
                hits.append((node.lineno, node.module, text))
                continue
            for alias in node.names:
                dotted = f"{node.module}.{alias.name}"
                if _is_forbidden_test_import(dotted):
                    hits.append((node.lineno, dotted, text))
                    break
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_test_import(alias.name):
                    hits.append((node.lineno, alias.name, (f"import {alias.name}")))  # noqa: PERF401 - cold path (startup / diagnostics)
    return hits


def find_kernel_internal_test_imports(file_path: Path) -> list[str]:
    """Kernel-internal imports in a module test file (or its conftest)."""
    return [
        f"Line {line}: {text}"
        for line, _m, text in kernel_internal_test_imports(file_path)
    ]


def _covers(module: str, prefixes: Iterable[str]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def module_test_import_hits(
    file_path: Path,
    *,
    own_package: str,
    allowed: Iterable[str],
    namespaces: Iterable[str] = ("sandloom",),
    source_root: Path | None = None,
) -> list[tuple[int, str, str]]:
    """``(line, imported module, source text)`` of each disallowed test import.

    WHITELIST, not a list of banned internals: an import inside one of the
    ``namespaces`` (``sandloom`` and the application's modules package) must be
    covered by ``allowed`` (public API + test API + shared API) or be the
    module's ``own_package``. So a module test reaches neither a kernel
    internal nor ANOTHER business module (cross-module imports are as
    forbidden in tests as in production code — tests build other modules'
    state through their contracts / events, or mint users via JWT). Static,
    relative and constant-string dynamic imports are all resolved.
    """
    scope = tuple(namespaces)
    permitted = (*allowed, own_package)
    refs = import_refs(parse_file(file_path), _package_of(file_path, source_root))
    return [
        (line, module, text)
        for line, module, text in refs
        if _covers(module, scope) and not _covers(module, permitted)
    ]
