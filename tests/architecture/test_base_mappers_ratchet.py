"""Architecture ratchet: read ORM mappers through ``base_mappers()``, never ``Base.registry.mappers``.

``Base.registry.mappers`` raises ``UnmappedClassError`` whenever a refused
model declaration (e.g. an unchecked ``Versioned`` class or a table without a
primary key) is still alive in the registry awaiting GC. Kernel code reads
mappers through :func:`sandloom.core.sql_alchemy.base.base_mappers`; module
tests use public ``sandloom.sdk.testing`` seams such as ``model_tables()``.

This AST ratchet refuses any new reader of ``<x>.registry.mappers`` (or
``getattr(<x>.registry, "mappers")``) across ``src/`` and ``tests/``.
"""

from __future__ import annotations

import ast
import re
import sys
import unicodedata
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _repo_scan as repo_scan

REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN_ROOTS = (REPO_ROOT / "src", REPO_ROOT / "tests")

#: Files permitted to reference ``.registry.mappers`` directly.
ALLOWED_FILES = frozenset(
    {
        # Owner of ``base_mappers()``.
        "src/sandloom/core/sql_alchemy/base.py",
        # Regression test proving ``Base.registry.mappers`` raises
        # ``UnmappedClassError`` on a half-built refused declaration.
        "src/sandloom/core/tests/test_dx_eager_defaults.py",
    }
)
_NON_ASCII = re.compile(r"[^\x00-\x7f]+")


def _has_nfkc_ascii_ident(source: str) -> bool:
    """True if any non-ASCII char NFKC-normalizes to an ASCII letter or ``_``."""
    if source.isascii():
        return False
    return any(
        ch.isascii() and (ch.isalpha() or ch == "_")
        for run in _NON_ASCII.findall(source)
        for ch in unicodedata.normalize("NFKC", run)
    )


def _is_registry_attr(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "registry"


def _find_registry_mappers_reads_in_tree(tree: ast.AST) -> list[str]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "mappers"
            and _is_registry_attr(node.value)
        ):
            found.append((node.lineno, f"Line {node.lineno}: .registry.mappers"))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and _is_registry_attr(node.args[0])
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "mappers"
        ):
            found.append(
                (node.lineno, f"Line {node.lineno}: getattr(.registry, 'mappers')")
            )
    found.sort()
    return [msg for _, msg in found]


def find_registry_mappers_reads(source: str, filename: str = "<string>") -> list[str]:
    """Return ``Line N: ...`` hits for ``.registry.mappers`` reads in *source*."""
    return _find_registry_mappers_reads_in_tree(ast.parse(source, filename=filename))


def _iter_python_files() -> list[Path]:
    files: list[Path] = []
    for root in SCAN_ROOTS:
        for path in repo_scan.py_files(root):
            if "_fixtures" in path.parts:
                continue
            files.append(path)
    return files


def test_no_unallowed_readers_of_base_registry_mappers() -> None:
    """No code outside ``ALLOWED_FILES`` may read ``Base.registry.mappers``."""
    offences: list[str] = []
    for path in _iter_python_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel in ALLOWED_FILES:
            continue
        source = repo_scan.read_text(path)
        # Every violation requires both ``.registry`` and ``mappers``;
        # files with non-ASCII chars that NFKC-normalize to identifier chars
        # bypass the fast check (typographic punctuation like ``—`` does not).
        if not _has_nfkc_ascii_ident(source) and (
            "registry" not in source or "mappers" not in source
        ):
            continue
        hits = _find_registry_mappers_reads_in_tree(repo_scan.parse(path))
        if hits:
            offences.append(f"\n  {rel}:\n    " + "\n    ".join(hits))
    if offences:
        pytest.fail(
            "Direct read of Base.registry.mappers outside allowed files. "
            "Use sandloom.core.sql_alchemy.base.base_mappers() in kernel code "
            "or sandloom.sdk.testing.model_tables() in module tests:"
            + "".join(offences),
            pytrace=False,
        )


def test_allowlist_entries_exist() -> None:
    """Every allowlist entry points to a real file in the repository."""
    missing = [rel for rel in sorted(ALLOWED_FILES) if not (REPO_ROOT / rel).is_file()]
    assert missing == [], f"stale allowlist entries: {missing}"


def test_ratchet_detects_direct_and_reflective_reads() -> None:
    """Self-test: the AST check bites on both direct and ``getattr`` violations."""
    sample = (
        "def bad(Base, orm):\n"
        "    a = list(Base.registry.mappers)\n"
        "    b = list(orm.Base.registry.mappers)\n"
        "    c = getattr(Base.registry, 'mappers')\n"
        "    return a, b, c\n"
    )
    hits = find_registry_mappers_reads(sample)
    assert len(hits) == 3, hits
    assert hits[0].endswith(".registry.mappers")
    assert hits[1].endswith(".registry.mappers")
    assert hits[2].endswith("getattr(.registry, 'mappers')")


def test_ratchet_allows_base_mappers_and_docstrings() -> None:
    """Self-test: ``base_mappers()`` and docstring mentions are not flagged."""
    sample = (
        '"""Never read Base.registry.mappers directly."""\n'
        "from sandloom.core.sql_alchemy.base import base_mappers\n"
        "def ok():\n"
        "    # Base.registry.mappers in a comment is fine\n"
        "    return list(base_mappers())\n"
    )
    assert find_registry_mappers_reads(sample) == []
