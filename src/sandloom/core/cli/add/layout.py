"""Project layout, shared formatting helpers, AST rewriters and ``generate`` runner."""

from __future__ import annotations

import ast
import importlib
import json
import keyword
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import sandloom.core.cli.tool_process as _tool_process
from sandloom.core.archcheck.manifest import (
    MANIFEST_REFUSAL_CODES,
    ManifestError,
    load_rules,
)

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")

#: ruff format's line length (generated files pass the project's format gate).
_LINE = 88

_DEFS = ("def ", "async def ")

_CLASS = re.compile(r"^[A-Z][A-Za-z0-9]*$")

_CHANNEL = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+\.v[1-9][0-9]*$")

#: ``--field name:type`` types and the import each needs.
FIELD_TYPES: dict[str, tuple[str, str | None]] = {
    "str": ("str", None),
    "int": ("int", None),
    "float": ("float", None),
    "bool": ("bool", None),
    "UUID": ("UUID", "from uuid import UUID"),
    "datetime": ("datetime", "from datetime import datetime"),
    "date": ("date", "from datetime import date"),
    "Decimal": ("Decimal", "from decimal import Decimal"),
}


class GeneratorError(ValueError):
    """A generator refused (bad name, unparsable target, missing module)."""


@dataclass(frozen=True)
class Layout:
    """Where an application keeps its modules and its shared DTO package."""

    modules_dir: Path
    modules_package: str
    #: The application's generated DTO package; ``None`` in a tree of top-level
    #: module packages, where each module keeps its own ``_generated/`` home.
    shared_dir: Path | None
    shared_package: str | None
    source_root: Path
    #: Whether a generated table is ``TenantScoped`` and a generated event
    #: carries ``tenant_id``. The default; ``--no-tenant`` (an app without
    #: tenants) turns it off. Never read from the app's settings.
    tenant_scoped: bool = True

    def module_dir(self, module: str) -> Path:
        return self.modules_dir / module

    def dotted(self, module: str) -> str:
        return f"{self.modules_package}.{module}" if self.modules_package else module

    def generated_home(self, module: str) -> tuple[Path, str]:
        """``(directory, import package)`` of the generated contract stubs and
        DTO copies a module's code imports: the application's
        ``<app>.shared/contracts``, else ``<module>/_generated/contracts``
        (ADR-0013 decision 1)."""
        if self.shared_dir is not None and self.shared_package is not None:
            return self.shared_dir / "contracts", f"{self.shared_package}.contracts"
        return (
            self.module_dir(module) / "_generated" / "contracts",
            f"{self.dotted(module)}._generated.contracts",
        )

    @property
    def framework_tree(self) -> bool:
        """The framework checkout (top-level modules next to ``sandloom``)."""
        return not self.modules_package and (self.source_root / "sandloom").is_dir()


def layout(root: Path, *, tenant_scoped: bool = True) -> Layout:
    """The layout of the project at ``root`` (its ``architecture_rules.yml``);
    ``tenant_scoped=False`` is ``--no-tenant``."""
    try:
        rules = load_rules(root / "architecture_rules.yml")
    except ManifestError as exc:
        if any(code in str(exc) for code in MANIFEST_REFUSAL_CODES):
            # The manifest was found and read: the project root is right, the
            # message already says which entries to delete.
            raise GeneratorError(str(exc)) from exc
        raise GeneratorError(
            f"{exc}; run `sandloom add` from the project root (where "
            "architecture_rules.yml is)"
        ) from exc
    return Layout(
        modules_dir=rules.modules_path,
        modules_package=rules.modules_package,
        shared_dir=rules.shared_dir,
        shared_package=rules.shared_dto_package,
        source_root=rules.source_root,
        tenant_scoped=tenant_scoped,
    )


def _check_name(name: str, what: str) -> None:
    if not _NAME.fullmatch(name) or keyword.iskeyword(name):
        raise GeneratorError(
            f"{what} must be snake_case starting with a letter: {name!r}"
        )


def camel(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in name.split("_"))


def _write(path: Path, content: str) -> Path:
    """Write a new file; an existing target is never touched (``*.new``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    target = path if not path.exists() else path.with_name(path.name + ".new")
    target.write_text(content, encoding="utf-8")
    return target


def _append(path: Path, block: str, *, header: str) -> Path:
    """Append ``block`` to ``path`` (created with ``header`` when absent)."""
    if not path.exists():
        return _write(path, header + block)
    source = path.read_text(encoding="utf-8")
    try:
        ast.parse(source)
    except SyntaxError as exc:
        raise GeneratorError(f"{path} does not parse ({exc}); fix it first") from exc
    path.write_text(source.rstrip("\n") + "\n\n\n" + block, encoding="utf-8")
    return path


def _imports_present(path: Path, needed: list[str]) -> list[str]:
    """The import lines of ``needed`` that ``path`` does not have (refuses a
    file that does not parse first)."""
    if not path.exists():
        return []
    source = path.read_text(encoding="utf-8")
    try:
        ast.parse(source)
    except SyntaxError as exc:
        raise GeneratorError(f"{path} does not parse ({exc}); fix it first") from exc
    return [line for line in needed if line not in source]


def _require_module(where: Layout, module: str) -> Path:
    _check_name(module, "the module name")
    directory = where.module_dir(module)
    if not (directory / "__init__.py").is_file():
        raise GeneratorError(f"no module {module!r} at {directory}")
    return directory


def _call(head: str, args: str, suffix: str = "") -> str:
    """``head(args)suffix`` laid out the way ruff format does (one line when it
    fits, else the arguments on their own line), whatever the module name.
    ``suffix`` is what follows the closing parenthesis (``:``, `` -> None:``,
    ``.publish()``)."""
    one = f"{head}({args}){suffix}"
    if len(one) <= _LINE:
        return one
    indent = head[: len(head) - len(head.lstrip())]
    if len(f"{indent}    {args}") <= _LINE:
        # ruff format adds the magic trailing comma to a def with no comma in it.
        comma = "," if "," not in args and head.lstrip().startswith(_DEFS) else ""
        return f"{head}(\n{indent}    {args}{comma}\n{indent}){suffix}"
    # Still too long: one argument per line, with the magic trailing comma.
    parts: list[str] = []
    depth, quote, start = 0, "", 0
    for i, ch in enumerate(args):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(args[start:i].strip())
            start = i + 1
    parts.append(args[start:].strip())
    lines = "".join(f"{indent}    {part},\n" for part in parts)
    return f"{head}(\n{lines}{indent}){suffix}"


def _import_line(source: str, names: str) -> str:
    """``from source import names`` laid out the way ruff format does."""
    one = f"from {source} import {names}"
    if len(one) <= _LINE:
        return one
    lines = "".join(f"    {n.strip()},\n" for n in names.split(","))
    return f"from {source} import (\n{lines})"


def _assign(head: str, expression: str) -> str:
    """``head = expression``, in parentheses on its own line when it is too long."""
    one = f"{head} = {expression}"
    if len(one) <= _LINE:
        return one
    indent = head[: len(head) - len(head.lstrip())]
    return f"{head} = (\n{indent}    {expression}\n{indent})"


def _rls_block(table: str, *, system_access: bool = False) -> tuple[str, str]:
    """The upgrade / downgrade lines of a ``TenantScoped`` table: one call each,
    acting only where the database's INFRA instance sets ``tenant_rls``."""
    extra = ", system_access=True" if system_access else ""
    quoted = json.dumps(table)
    enable = _call("    enable_tenant_rls", f"op, {quoted}{extra}, if_configured=True")
    disable = _call("    disable_tenant_rls", f"op, {quoted}, if_configured=True")
    return f"{enable}\n", f"{disable}\n"


def _stubs() -> Any:
    """:mod:`sandloom.core.cli.generated`, imported when a stub is named: the
    other generators stay static (no settings module)."""
    return importlib.import_module("sandloom.core.cli.generated")


#: ``sandloom generate`` in a child process (the project's ``.env.test``;
#: nothing connects to a database), run after every generator.
_GENERATE = """\
import sys
from pathlib import Path
from sandloom.core.cli.run_tests import load_project_test_env
from sandloom.core.observability import log_level
log_level.request_default("WARNING")
root = Path(sys.argv[1])
load_project_test_env(root)
from sandloom.core.cli.generated import main
sys.exit(main(["--root", str(root), *sys.argv[2:]]))
"""


def own_modules(root: Path) -> list[str]:
    """The names of the modules under the project's modules directory."""
    try:
        return load_rules(root / "architecture_rules.yml").business_modules()
    except ManifestError as exc:
        raise GeneratorError(str(exc)) from exc


def draft_options(names: Iterable[str]) -> list[str]:
    """``--draft NAME`` for each name: what the creating commands pass to
    ``sandloom generate`` so what they just created is written as a draft
    (a snapshot written fresh would record it as released, ADR-0017)."""
    return [option for name in names for option in ("--draft", name)]


def run_generate(root: Path, *options: str) -> tuple[int, str]:
    """``sandloom generate [options]`` for the project at ``root``, in a child
    process of this interpreter (a fresh import of the project's files);
    returns ``(exit code, output)``."""
    proc = _tool_process.run_tool(
        [sys.executable, "-c", _GENERATE, str(root.resolve()), *options],
        cwd=root,
        capture=True,
    )
    return proc.returncode, proc.stdout or ""


def _define_module_site(
    init: Path,
) -> tuple[str, ast.Module, ast.Assign, ast.Call] | None:
    """The source of ``init``, its tree and its one ``x = define_module(...)``
    statement; ``None`` where a rewrite is not safe (no file, not exactly one
    call, comments inside it)."""
    if not init.is_file():
        return None
    source = init.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise GeneratorError(f"{init} does not parse ({exc}); fix it first") from exc
    found = [
        (node, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "define_module"
    ]
    if len(found) != 1:
        return None
    statement, call = found[0]
    text = ast.get_source_segment(source, statement)
    if text is None or "#" in text or call.end_lineno is None:
        return None
    return source, tree, statement, call


def _with_keyword(
    source: str,
    statement: ast.Assign,
    call: ast.Call,
    keyword: str,
    entries: list[str],
) -> str:
    """``source`` with the ``define_module`` statement's ``keyword=[entries]``
    set (the other arguments as written), laid out as ruff format does."""
    args = [ast.get_source_segment(source, a) or "" for a in call.args]
    args += [
        f"{k.arg}={ast.get_source_segment(source, k.value)}"
        if k.arg
        else f"**{ast.get_source_segment(source, k.value)}"
        for k in call.keywords
        if k.arg != keyword
    ]
    args.append(f"{keyword}=[{', '.join(entries)}]")
    targets = " = ".join(
        ast.get_source_segment(source, t) or "" for t in statement.targets
    )
    rewritten = _call(f"{targets} = define_module", ", ".join(args))
    lines = source.split("\n")
    start, end = statement.lineno - 1, statement.end_lineno or statement.lineno
    lines[start:end] = rewritten.split("\n")
    return "\n".join(lines)


def _import_requirement(source: str, tree: ast.Module, name: str, line: str) -> str:
    """``source`` importing ``name`` (``CapabilityRequirement`` or
    ``ContractRequirement``; ``line`` is its whole import line) from
    ``sandloom.sdk.module`` (lines before the rewritten ``define_module`` are
    those of ``tree``), in the place isort keeps it: merged into an existing
    one-line import of that module, else among the ``sandloom`` imports in
    order."""
    imports = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.level == 0]
    if any(
        (alias.asname or alias.name) == name for node in imports for alias in node.names
    ):
        return source
    lines = source.split("\n")
    module = "sandloom.sdk.module"
    for node in imports:
        if node.module == module:
            if any(a.asname for a in node.names):
                break  # an aliased import: a separate line keeps it readable
            comment = lines[node.lineno - 1].partition("#")[2]
            names = sorted({*(a.name for a in node.names), name})
            tail = f"  #{comment}" if comment else ""
            one = f"from {module} import {', '.join(names)}{tail}"
            if len(one) <= _LINE:
                replacement = [one]
            else:
                replacement = [
                    f"from {module} import ({tail}",
                    *(f"    {item}," for item in names),
                    ")",
                ]
            end = node.end_lineno or node.lineno
            lines[node.lineno - 1 : end] = replacement
            return "\n".join(lines)
    ours = [n for n in imports if (n.module or "").split(".")[0] == "sandloom"]
    after = [n for n in ours if (n.module or "") > module]
    if after:
        at = after[0].lineno - 1
    elif ours:
        at = ours[-1].end_lineno or ours[-1].lineno
    else:
        everything = [
            n for n in tree.body if isinstance(n, ast.Import | ast.ImportFrom)
        ]
        at = (everything[-1].end_lineno or 0) if everything else 0
    lines[at:at] = [line]
    return "\n".join(lines)
