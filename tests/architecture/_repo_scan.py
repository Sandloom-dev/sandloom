"""Process-scoped repository file, text, AST, and comment cache for architecture tests.

Each pytest worker process scans the repository tree and parses Python modules
once instead of repeating ``rglob("*.py")``, ``read_text()``, ``ast.parse()``,
and ``tokenize.generate_tokens()`` across every ratchet test.

Source and AST caching delegates to :mod:`sandloom.core.archcheck.analyzers._ast`
so architecture tests and ``archcheck`` analyzers share one
``(path, mtime_ns, size)``-keyed cache and never parse a file twice.
"""

from __future__ import annotations

import ast
import functools
import io
import os
import tokenize
from pathlib import Path

from sandloom.core.archcheck.analyzers import _ast as _arch_ast

REPO_ROOT = Path(__file__).resolve().parents[2]


@functools.lru_cache(maxsize=64)
def _rglob_py_cached(root: str) -> tuple[Path, ...]:
    base = Path(root)
    if not base.exists():
        return ()
    return tuple(sorted(base.rglob("*.py")))


def py_files(root: Path) -> tuple[Path, ...]:
    """Return sorted ``*.py`` paths under *root*, cached per process.

    Preserves ``Path.rglob("*.py")`` semantics (returns ``()`` when *root* does
    not exist). Callers apply their own exclusions on the returned tuple.
    """
    return _rglob_py_cached(str(root))


@functools.lru_cache(maxsize=64)
def _glob_py_cached(root: str, pattern: str) -> tuple[Path, ...]:
    base = Path(root)
    if not base.exists():
        return ()
    return tuple(sorted(base.glob(pattern)))


def glob_py(root: Path, pattern: str) -> tuple[Path, ...]:
    """Return sorted paths matching ``root.glob(pattern)``, cached per process."""
    return _glob_py_cached(str(root), pattern)


def _file_key(path: Path) -> tuple[str, int, int]:
    st = os.stat(path)
    return (str(path), st.st_mtime_ns, st.st_size)


@functools.lru_cache(maxsize=4096)
def _read_text_cached(path: str, _mtime_ns: int, _size: int) -> str:
    return Path(path).read_text(encoding="utf-8")


def read_text(path: Path) -> str:
    """Return UTF-8 text of *path*, cached per process without retaining an AST.

    Keeping plain ``str`` values avoids CPython cyclic-GC overhead when a test
    sweeps the full repository; callers that also need an AST should use
    :func:`parse`.
    """
    return _read_text_cached(*_file_key(path))


def parse(path: Path) -> ast.AST:
    """Return the parsed AST of *path*, sharing archcheck's ``(path, mtime_ns, size)`` cache.

    The returned tree is shared across callers and must be treated as read-only.
    """
    return _arch_ast.parse_file(path)


@functools.lru_cache(maxsize=4096)
def _comments_cached(
    path: str, _mtime_ns: int, _size: int
) -> tuple[tuple[int, str], ...]:
    source = _read_text_cached(path, _mtime_ns, _size)
    return tuple(
        (tok.start[0], tok.string)
        for tok in tokenize.generate_tokens(io.StringIO(source).readline)
        if tok.type == tokenize.COMMENT
    )


def comments(path: Path) -> tuple[tuple[int, str], ...]:
    """Return ``(lineno, text)`` for every comment token in *path*, cached per process."""
    return _comments_cached(*_file_key(path))
