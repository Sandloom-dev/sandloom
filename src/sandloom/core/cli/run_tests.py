"""``sandloom test`` — the one command for the inner loop and the gates.

    sandloom test                  fast suite + static gates
    sandloom test --fast           pure/fast tests only (0 PG/Redis, fast-guard active)
    sandloom test billing          billing's own tests first, then the same
    sandloom test --full           the parallel FULL suite (slow tests included)
    sandloom test --no-gates       tests only
    sandloom test --plan           print the steps, run nothing
    sandloom test --ci             CI: the same gates, no route-effect recording
    sandloom test --seed N         replay a test order (default: a fresh seed, printed)
    sandloom test --no-shuffle     run the tests in file order

Every test step runs in a seeded random order (``sandloom.core.testing.shuffle``:
the files, then the tests inside each file), so a test that passes only after
another one fails here instead of in someone else's run. The seed is printed
before the steps and again after a failure.

Steps, in order (all run; the summary lists each, exit 1 if any failed):

1. ``generated files`` (with the gates): the L1 modules' generated files --
   ``module.snapshot.json``, the route and contract snapshots, the exported
   producer event schemas, the contract stubs and the DTO copies in the
   shared DTO package (:mod:`sandloom.core.cli.generated`) -- compared with
   what ``sandloom generate`` would write. ``sandloom test`` NEVER writes (dev
   and ``--ci`` alike): an incompatible change fails with its code
   (SANDLOOM-T001 / T004 / T005 / T007 / C012) and a stale file fails with
   "generated files are stale: run `sandloom generate`" and the list; then ``schema &
   deploy`` (:mod:`sandloom.core.testing.static_checks`, no database or Redis):
   migration-chain coverage (SANDLOOM-T002), redundant indexes (SANDLOOM-T012) and one
   beat per module with periodic tasks in each deploy profile (SANDLOOM-T010);
2. ``<module>``: the module's own ``tests/`` (when a module is named);
3. ``suite``: ``pytest -m "not slow" -n auto --dist loadfile`` with the
   environment each harness family asks for a parallel run
   (``HarnessFamily.parallel_env``; ``sandloom-redis``:
   ``SANDLOOM_TEST_REDIS_DB_STRIDE=auto``) (``--full``: without ``-m "not slow"``;
   serially, with a notice, when pytest-xdist is not installed);
4. static gates: ``ruff check --no-fix`` (a project's ``fix = true`` never
   rewrites source here: ``sandloom test`` writes nothing, so a violation
   fails and ``ruff check --fix`` is yours to run), ``ruff format
   --check``, ``mypy``,
   ``sandloom check`` (architecture rules, SANDLOOM-Cnnn; it FAILS when the root
   holds no ``architecture_rules.yml``, it is never skipped), the framework tree's
   architecture tests (which reuse the rule run ``sandloom check`` recorded,
   :data:`ARCH_RECORD_ENV`), ``lint-imports`` (when the project has a
   ``.importlinter``), the contract snapshots (SANDLOOM-T004), the route
   snapshots (SANDLOOM-T001), the migration drift (SANDLOOM-T006: every module chain
   applied to a scratch database and compared with the models) and, in the
   framework tree, the public API baseline (SANDLOOM-T008);
5. ``typing tests`` (``--full``, framework tree): the L1 typing proofs under
   mypy ``--strict`` and pyright (``tests/typing``).

When the app's agent files (``.sandloom/agent-files.json``: the skills and the
module-author contract) differ from the installed sandloom's templates, it prints
one info line before the steps ("agent files are from an older sandloom: run
`sandloom add skills` (`--force` replaces a file you edited)"); it is not a
failure and makes no network call.

Run it from the project root (the directory holding ``pyproject.toml`` /
``architecture_rules.yml``): the framework's ``backend/`` or an ``sandloom new``
app. Tests need the project's test services and test env, like ``pytest``.

Every step sees the SAME test environment, loaded once before the first step
exactly as the pytest harness loads it (:func:`load_project_test_env`): on a
checkout ``sandloom dev up`` prepared, the run's test-run slot first
(:mod:`sandloom.core.testing.slots`: its own database, owner and backend
resources, held until ``sandloom test`` exits), then the nearest ``.env.test``
(override) and its ``.env.test.local``, then the ``SANDLOOM_TEST_*`` variables on top —
so the in-process snapshot checks work on a checkout without ``.env``. Every
xdist step (``-n``) gets each family's parallel-run environment unless the caller
exported the names, so parallel steps never collide with other runs' backend
resources.

Not covered, framework tree only: the benchmark security suite
(``benchmarks/tests``, CI job ``benchmarks-security``). It needs a superuser
connection to build its RLS roles (``S5_TEST_ROLE``) and runs ~6 minutes;
run it with ``tools/ci/ci_local.sh <ref> --jobs benchmarks-security``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import importlib
import importlib.util
import os
import random
import shutil
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sandloom.core.cli.skills as _skills
import sandloom.core.cli.tool_process as _tool_process
import sandloom.core.testing.connections as _connections
from sandloom.core.archcheck.manifest import ManifestError, load_rules
from sandloom.core.descriptors.module_names import installed_modules
from sandloom.core.testing.env import find_env_file, load_test_env
from sandloom.core.testing.families import harness_families
from sandloom.core.testing.slots import (
    SLOT_LOST_MESSAGE,
    SlotsExhausted,
    acquire_test_slot,
    slot_lost,
)


def __getattr__(name: str) -> Any:
    if name in {
        "COMPOSITION_ROOT_ENV",
        "CompositionRootError",
        "composition_root_name",
    }:
        return getattr(importlib.import_module("sandloom.core.composition"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: Catalogue code a failing step points to (``sandloom explain <code>``).
_STEP_CODES = {
    "sandloom check": "SANDLOOM-C0xx (per violation)",
    "route snapshots": "SANDLOOM-T001",
    "contract snapshots": "SANDLOOM-T004",
    "generated files": "SANDLOOM-T005 / T007 / C012 (stale: sandloom generate)",
    "migration drift": "SANDLOOM-T006",
    "schema & deploy": "SANDLOOM-T002 / SANDLOOM-T010 / SANDLOOM-T012 (per problem)",
    "public API baseline": "SANDLOOM-T008",
}


@dataclass
class Step:
    """One step: an external command (``argv``) or an in-process ``call``.

    ``env`` holds DEFAULTS for the command's environment (an exported value
    of the same variable wins); ``run_env`` holds values of this run that
    always win (set by :func:`main`, never planned)."""

    name: str
    argv: list[str] = field(default_factory=list)
    call: Callable[[], int] | None = None
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path | None = None
    #: After the step ran: what it skipped, shown on its summary line.
    note: Callable[[], str | None] | None = None
    run_env: dict[str, str] = field(default_factory=dict)
    #: Variables resolved when the step starts, after the project's test env is
    #: loaded. They win over the process environment, which they already fold in.
    resolve_env: Callable[[], dict[str, str]] | None = None
    #: ``os.pathsep``-joined entries prepended to existing environment values.
    path_env: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def describe(self) -> str:
        if self.call is not None:
            return f"(in-process) {self.name}"
        prefix = " ".join(f"{k}={v}" for k, v in self.env.items())
        return (prefix + " " if prefix else "") + " ".join(self.argv)


def _exec_command(step: Step, root: Path, *, capture: bool = False) -> tuple[int, str]:
    # A step's variables are defaults: a value the caller exported wins.
    env = dict(os.environ)
    for key, value in step.env.items():
        env.setdefault(key, value)
    if step.resolve_env is not None:
        comp_error = sys.modules[__name__].CompositionRootError
        try:
            env.update(step.resolve_env())
        except comp_error as exc:  # a malformed composition root
            message = f"sandloom test: {step.name}: {exc}\n"
            if capture:
                return 1, message
            print(message, end="", file=sys.stderr)
            return 1, ""
        except SystemExit as exc:  # settings that refuse to load exit with a message
            message = f"sandloom test: {step.name}: {exc}\n"
            if capture:
                return 1, message
            print(message, end="", file=sys.stderr)
            return 1, ""
    env.update(step.run_env)
    for key, entries in step.path_env.items():
        if not entries:
            continue
        existing = env.get(key, "")
        env[key] = os.pathsep.join((*entries, existing) if existing else entries)
    proc = _tool_process.run_tool(
        step.argv, cwd=step.cwd or root, env=env, capture=capture
    )
    return proc.returncode, (proc.stdout or "") if capture else ""


def _run_command(step: Step, root: Path) -> int:
    code, _ = _exec_command(step, root, capture=False)
    return code


def _parallel_env() -> dict[str, str]:
    """Defaults for every pytest-xdist step (an exported value wins): what each
    harness family needs of a parallel run (its ``parallel_env`` hook), so that
    parallel steps never collide with other runs' backend resources."""
    env: dict[str, str] = {}
    for family in harness_families():
        env.update(family.parallel_env())
    return env


#: Outside ``--ci`` the tests record the effects each route ran (G-ROUTE-05),
#: which ``sandloom routes snapshot --write`` attaches as observed_effects.
_OBSERVE_ENV = {"SANDLOOM_TEST_OBSERVE_EFFECTS": "1"}


def load_project_test_env(root: Path) -> Path | None:
    """Load the project's test env for every step (``None``: no ``.env.test``).

    The harness's own loader (:func:`sandloom.core.testing.env.load_test_env`):
    the nearest ``.env.test`` with override, then ``SANDLOOM_TEST_*`` overrides.
    Must run before anything imports ``sandloom.core.config.settings``.
    """
    if find_env_file([root]) is None:
        return None
    # This run's test-run slot first (`sandloom dev up` checkouts): held by
    # this process across every step, which inherit SANDLOOM_TEST_SLOT_HELD.
    acquire_test_slot([root])
    return load_test_env([root])


#: The seeded-order plugin every test step loads (``--seed`` / ``--no-shuffle``).
SHUFFLE_PLUGIN = "sandloom.core.testing.shuffle"
#: The fast-test boundary plugin (A2/A3) loaded by ``sandloom test --fast``.
FAST_GUARD_PLUGIN = "sandloom.core.testing.fast_guard"
#: Environment flag enabling :data:`FAST_GUARD_PLUGIN`.
FAST_GUARD_ENV = "SANDLOOM_FAST_GUARD"
#: Marker expression selecting pure/fast tests (0 PG/Redis, no subprocesses).
FAST_MARKER_EXPR = (
    "not slow and not integration and not subprocess_probe "
    "and not e2e and not split_conformance and not extraction_e2e"
)
#: ``tests/architecture`` files excluded from ``sandloom test --fast``.
#: Most spawn subprocesses (git, python, bash, lint-imports) blocked by A3
#: ``fast_guard``; two require framework settings (``DATABASE_URL``) that
#: ``--noconftest`` skips. Keep this list minimal and shrink it as tests move
#: off subprocesses or gain explicit markers.
FAST_ARCH_IGNORES: tuple[str, ...] = (
    # Subprocess / git / external-tool probes blocked by A3 fast_guard.
    "tests/architecture/test_agent_reference.py",
    "tests/architecture/test_ci_local_lock.py",
    "tests/architecture/test_ci_local_runner.py",
    "tests/architecture/test_ci_workflow_policy.py",
    "tests/architecture/test_config_reference_page.py",
    "tests/architecture/test_docs_generated.py",
    "tests/architecture/test_dx_eval_metrics.py",
    "tests/architecture/test_kernel_edges.py",
    "tests/architecture/test_kernel_import_contracts.py",
    "tests/architecture/test_merge_public_source.py",
    "tests/architecture/test_no_batteries.py",
    "tests/architecture/test_no_redis.py",
    "tests/architecture/test_pages_workflow.py",
    "tests/architecture/test_prepush_ci_pass_marker.py",
    "tests/architecture/test_release_packages.py",
    "tests/architecture/test_release_sync.py",
    "tests/architecture/test_required_ci.py",
    "tests/architecture/test_schema_on_a_second_database.py",
    "tests/architecture/test_sdk_import_isolation.py",
    "tests/architecture/test_source_export.py",
    "tests/architecture/test_task_done_checks.py",
    # Require Settings (DATABASE_URL) which --noconftest leaves unloaded.
    "tests/architecture/test_contract_methods_no_session.py",
    "tests/architecture/test_operation_classes.py",
)
#: Pure property/law test files that pass under ``--noconftest --fast-guard``.
FAST_PURE_LAW_FILES: tuple[str, ...] = (
    "tests/laws/test_authz_algebra_laws.py",
    "tests/laws/test_generated_atoms_laws.py",
    "tests/laws/test_hypothesis_profile.py",
    "tests/laws/test_risk_join_laws.py",
    "tests/laws/test_wire_codec_laws.py",
)


def fresh_seed() -> int:
    """A new test-order seed (printed, so a failure replays with ``--seed``)."""
    return random.SystemRandom().randrange(1, 10**8)


#: Printed once when the project's python has no pytest-xdist.
XDIST_MISSING_NOTICE = (
    "sandloom test: pytest-xdist is not installed in this environment; the test "
    "steps run serially (add pytest-xdist to the dev dependencies)"
)


def xdist_available() -> bool:
    """Whether pytest-xdist is importable by the python running ``sandloom test``
    (every pytest step runs ``sys.executable -m pytest``)."""
    return importlib.util.find_spec("xdist") is not None


def _xdist_step(
    name: str,
    argv: list[str],
    *,
    xdist: bool,
    xdist_args: list[str],
    tail: tuple[str, ...] = (),
) -> Step:
    """A pytest-xdist step: ``argv + xdist_args + tail``, with the families'
    parallel-run defaults (see module doc).

    Without xdist the step runs serially: ``xdist_args`` (``-n`` /
    ``--dist``) are left out, so pytest does not refuse them (exit 4)."""
    if not xdist:
        return Step(name, [*argv, *tail])
    return Step(name, [*argv, *xdist_args, *tail], env=_parallel_env())


def _module_tests(root: Path, module: str) -> Path | None:
    """The tests of ``module``: its directory name, or the module name of a
    module package (``billing`` -> ``src/sandloom_billing/tests``)."""
    names = [module]
    names += [m.path for m in installed_modules() if m.name == module]
    rules = root / "architecture_rules.yml"
    if rules.is_file():
        modules_path = load_rules(rules).modules_path
        for name in names:
            tests = modules_path.joinpath(*name.split(".")) / "tests"
            if tests.is_dir():
                return tests
    for candidate in (
        *(root / "src" / name / "tests" for name in names),
        root / module / "tests",
    ):
        if candidate.is_dir():
            return candidate
    return None


def _mypy_targets(root: Path) -> list[str]:
    try:
        config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        config = {}
    if config.get("tool", {}).get("mypy", {}).get("files"):
        return []  # mypy reads its own `files`
    if (root / "src").is_dir():
        return ["src"]
    name = config.get("project", {}).get("name", "")
    package = name.replace("-", "_")
    return [package] if package and (root / package).is_dir() else ["."]


def _lint_targets(root: Path) -> list[str]:
    return (
        (["src/", "tests/", "conftest.py"] if (root / "tests").is_dir() else ["src/"])
        if (root / "src").is_dir()
        else ["."]
    )


def _in_process(fn: Callable[[list[str]], int], argv: list[str]) -> Callable[[], int]:
    def _call() -> int:
        try:
            return fn(argv)
        except SystemExit as exc:  # a configuration refusal
            print(exc, file=sys.stderr)
            return int(exc.code) if isinstance(exc.code, int) else 1

    return _call


#: The variable that names, for the architecture tests step, the file where
#: the ``sandloom check`` step of the same run recorded its violations (a
#: directory this run creates): the architecture tests then reuse that rule
#: run instead of repeating it.
ARCH_RECORD_ENV = "SANDLOOM_TEST_ARCH_RECORD"


@dataclass
class _ArchRecord:
    """The record file of the running ``sandloom test`` (set by :func:`main`)."""

    path: Path | None = None


_ARCH_RECORD = _ArchRecord()


def _sandloom_check(argv: list[str]) -> int:
    code: int = importlib.import_module("sandloom.core.cli.check").main(
        argv, record=_ARCH_RECORD.path
    )
    return code


def _manifest_missing(root: Path) -> int:
    """The ``sandloom check`` step of a run whose root holds no manifest: it fails,
    so deleting or misplacing ``architecture_rules.yml`` never turns the module
    isolation gate off without a word."""
    print(
        f"sandloom test: {root / 'architecture_rules.yml'} not found, so the "
        "architecture check (module isolation, SANDLOOM-Cnnn) cannot run. Run "
        "`sandloom test` from the project root, or restore the manifest; "
        "`--no-gates` runs the tests alone.",
        file=sys.stderr,
    )
    return 2


def _contracts(argv: list[str]) -> int:
    from sandloom.core.cli.contracts import main  # noqa: PLC0415 - cold: configured command - builds settings; sandloom test loads .env.test first, the static steps stay settings-free

    return main(argv)


def _generated(argv: list[str]) -> int:
    code: int = importlib.import_module("sandloom.core.cli.generated").main(argv)
    return code


def _static_checks(argv: list[str]) -> int:
    code: int = importlib.import_module("sandloom.core.testing.static_checks").main(
        argv
    )
    return code


def _static_checks_skip_note() -> str | None:
    note: str | None = importlib.import_module(
        "sandloom.core.testing.static_checks"
    ).skip_note()
    return note


def _composition_env(root: Path) -> dict[str, str]:
    """``SANDLOOM_COMPOSITION_ROOT`` for a step that reads only the variable: the
    root the in-process steps build (:func:`composition_root_name` with the
    project root: env, ``.env``, then ``[tool.sandloom] composition-root``)."""
    mod = sys.modules[__name__]
    env_key: str = mod.COMPOSITION_ROOT_ENV
    root_name = mod.composition_root_name
    return {env_key: root_name(project_root=root)}


def _drift_note() -> str | None:
    """ "skipped" on the drift step's summary line when it skipped itself."""
    migrate_drift = importlib.import_module("sandloom.core.cli.migrate_drift")
    dep_error: type[BaseException] = importlib.import_module(
        "sandloom.core.migrations.migrations"
    ).MigrationDependencyError
    try:
        skipped = migrate_drift.drift_supported() is not None
    except dep_error:  # no default database: the step said so
        return None
    return "skipped: no migration chains" if skipped else None


def _routes(argv: list[str]) -> int:
    from sandloom.core.cli.routes import main  # noqa: PLC0415 - cold: configured command - builds settings; sandloom test loads .env.test first, the static steps stay settings-free

    return main(argv)


def plan(
    root: Path,
    module: str | None,
    *,
    full: bool,
    gates: bool,
    workers: str,
    ci: bool = False,
    xdist: bool | None = None,
    shuffle_seed: int | None = None,
    fast: bool = False,
) -> list[Step]:
    """The steps ``sandloom test`` runs, in order.

    ``xdist`` (default: detected, :func:`xdist_available`) selects parallel
    pytest steps; without it they run serially. ``shuffle_seed`` runs the
    module's tests and the suite in that seeded random order
    (:mod:`sandloom.core.testing.shuffle`). ``fast`` runs only the pure/fast
    tests with :data:`FAST_GUARD_PLUGIN` enabled, 0 PG/Redis env defaults, and
    1:1 CPU workers (``SANDLOOM_TEST_NO_DB=1``)."""
    if fast and full:
        raise ValueError("--fast and --full cannot be combined")
    python = sys.executable
    shuffle = (
        []
        if shuffle_seed is None
        else ["-p", SHUFFLE_PLUGIN, f"--sandloom-shuffle={shuffle_seed}"]
    )
    if xdist is None:
        xdist = xdist_available()
    if fast:
        return _fast_steps(
            root, module, python=python, shuffle=shuffle, workers=workers, xdist=xdist
        )
    steps: list[Step] = []
    if gates and (root / "architecture_rules.yml").is_file():
        argv = ["--root", str(root), "--check"]  # sandloom test never writes
        steps.append(Step("generated files", call=_in_process(_generated, argv)))
        steps.append(
            Step(
                "schema & deploy",
                call=_in_process(_static_checks, ["--root", str(root)]),
                note=_static_checks_skip_note,
            )
        )
    if module:
        tests = _module_tests(root, module)
        if tests is None:
            raise ValueError(f"no tests/ directory found for module {module!r}")
        steps.append(
            Step(
                module,
                [python, "-m", "pytest", "-q", *shuffle, str(tests)],
                env={} if ci else dict(_OBSERVE_ENV),
            )
        )
    step = _xdist_step(
        "full suite" if full else "suite (not slow)",
        [python, "-m", "pytest", "-q", *shuffle],
        xdist=xdist,
        xdist_args=["-n", workers, "--dist", "loadfile"],
        tail=() if full else ("-m", "not slow"),
    )
    if not full and xdist:
        # Fast non-slow runs start no multi-process slow/e2e suites, so do not
        # hold back SUBPROCESS_RESERVE from the PostgreSQL worker budget.
        step.env.setdefault(_connections.RESERVE_SUBPROCESS_ENV, "0")
    if not ci:
        step.env.update(_OBSERVE_ENV)
    steps.append(step)
    if not gates:
        return steps
    return steps + _gate_steps(root, python, workers=workers, full=full, xdist=xdist)


def _fast_pythonpath(root: Path) -> tuple[str, ...]:
    """``root`` and ``root/tests`` entries for ``PYTHONPATH`` under ``--noconftest``.

    Prepended without replacing ``pyproject.toml``'s ``pythonpath`` or any
    caller-supplied ``PYTHONPATH`` so ``tools.*`` and ``_hypothesis_profile``
    stay importable without loading ``conftest.py``.
    """
    return tuple(str(p) for p in (root, root / "tests") if p.is_dir())


def _fast_suite_targets(root: Path) -> tuple[list[str], list[str]]:
    """Curated pure targets and ``--ignore`` args for ``sandloom test --fast``."""
    arch_dir = root / "tests" / "architecture"
    if not arch_dir.is_dir():
        return [], []
    targets = ["tests/architecture"]
    targets.extend(f for f in FAST_PURE_LAW_FILES if (root / f).is_file())
    ignores = [f"--ignore={f}" for f in FAST_ARCH_IGNORES if (root / f).is_file()]
    return targets, ignores


def _fast_steps(
    root: Path,
    module: str | None,
    *,
    python: str,
    shuffle: list[str],
    workers: str,
    xdist: bool,
) -> list[Step]:
    """The pure/fast suite steps: fast-guard active, 0 PG/Redis, worksteal."""
    # --noconftest keeps root conftest.py from calling apply_worker_env() and
    # connecting to PostgreSQL when PG/Redis are absent (same as workflow-policy).
    fast_args = ["--noconftest", "-p", FAST_GUARD_PLUGIN, "--fast-guard"]
    fast_env = {
        FAST_GUARD_ENV: "1",
        _connections.NO_DATABASE_ENV: "1",
        _connections.SKIP_ENV: "1",
    }
    marker_args = ["-m", FAST_MARKER_EXPR]
    steps: list[Step] = []
    if module:
        tests = _module_tests(root, module)
        if tests is None:
            raise ValueError(f"no tests/ directory found for module {module!r}")
        steps.append(
            Step(
                module,
                [
                    python,
                    "-m",
                    "pytest",
                    "-q",
                    *shuffle,
                    *fast_args,
                    *marker_args,
                    str(tests),
                ],
                env=dict(fast_env),
            )
        )
    targets, ignores = _fast_suite_targets(root)
    argv = [python, "-m", "pytest", "-q", *shuffle, *fast_args]
    if xdist:
        argv += ["-n", workers, "--dist", "worksteal"]
    argv += [*marker_args, *ignores, *targets]
    path_env = {"PYTHONPATH": _fast_pythonpath(root)} if targets else {}
    # Deliberately omit _parallel_env() (Redis DB stride) and _OBSERVE_ENV.
    steps.append(Step("fast suite", argv, env=dict(fast_env), path_env=path_env))
    return steps


def _ruff_check(root: Path, python: str) -> Step:
    """Always ``--no-fix``: ``sandloom test`` writes nothing, whatever ``fix``
    the project's ruff configuration sets (every ``sandloom new`` app sets it)."""
    return Step(
        "ruff check",
        [python, "-m", "ruff", "check", "--no-fix", *_lint_targets(root)],
    )


def _gate_steps(
    root: Path,
    python: str,
    *,
    workers: str,
    full: bool,
    xdist: bool,
) -> list[Step]:
    """The static gates of :func:`plan`, in order."""
    steps: list[Step] = [
        _ruff_check(root, python),
        Step(
            "ruff format",
            [python, "-m", "ruff", "format", "--check", *_lint_targets(root)],
        ),
        Step("mypy", [python, "-m", "mypy", *_mypy_targets(root)]),
    ]
    if (root / "architecture_rules.yml").is_file():
        steps.append(Step("sandloom check", call=_in_process(_sandloom_check, [])))
    else:  # a gate that skips itself without its manifest is a gate to delete
        steps.append(Step("sandloom check", call=lambda: _manifest_missing(root)))
    arch_tests = root / "tests" / "architecture"
    if arch_tests.is_dir():  # the framework tree's own architecture suite
        # Keep PostgreSQL connection budgeting active while root conftest.py is
        # loaded (it calls apply_worker_env() / check_run_resources() per worker).
        steps.append(
            _xdist_step(
                "architecture tests",
                [python, "-m", "pytest", "-q"],
                xdist=xdist,
                xdist_args=["-n", workers],
                tail=(str(arch_tests),),
            )
        )
    if (root / ".importlinter").is_file():
        src = root / "src" if (root / "src").is_dir() else root
        steps.append(
            Step(
                "lint-imports",
                [
                    str(Path(python).with_name("lint-imports")),
                    "--config",
                    str(root / ".importlinter"),
                    "--no-cache",
                ],
                cwd=src,
            )
        )
    steps += [
        Step(
            "contract snapshots",
            call=_in_process(_contracts, ["snapshot", "--check"]),
        ),
        Step("route snapshots", call=_in_process(_routes, ["snapshot", "--check"])),
    ]
    if (root / "architecture_rules.yml").is_file():
        steps.append(
            Step(
                "migration drift",
                [python, "-m", "sandloom.core.cli.migrate", "drift"],
                note=_drift_note,
                # migrate reads the variable only: hand it the root the other
                # steps build (the project default when nothing else names one).
                resolve_env=lambda: _composition_env(root),
            )
        )
    baseline = root / "tools" / "packaging" / "check_public_api.py"
    if baseline.is_file():  # the framework tree's surface gate
        steps.append(Step("public API baseline", [python, str(baseline)]))
    typing_tests = root / "tests" / "typing"
    if full and typing_tests.is_dir():
        steps.append(
            Step(
                "typing tests",
                call=lambda: _run_typing_tests(root, python, typing_tests),
            )
        )
    return steps


#: Independent read-only static subprocess steps safe to run concurrently.
_PARALLEL_STATIC_SUBPROCESS_STEPS: frozenset[str] = frozenset(
    {
        "ruff check",
        "ruff format",
        "mypy",
        "lint-imports",
        "public API baseline",
    }
)
#: Independent read-only in-process static steps that run on the main thread
#: while the subprocess static pool runs concurrently.
_STATIC_IN_PROCESS_STEPS: frozenset[str] = frozenset(
    {
        "generated files",
        "schema & deploy",
    }
)


def _run_typing_tests(root: Path, python: str, typing_tests: Path) -> int:
    """Run the L1 typing proofs under mypy ``--strict`` and pyright concurrently."""
    proofs = sorted(str(p) for p in (typing_tests / "proofs").glob("*.py"))
    if not proofs:
        print(
            f"sandloom test: typing tests: {typing_tests / 'proofs'} is empty",
            file=sys.stderr,
        )
        return 1
    pyright = shutil.which("pyright", path=str(Path(python).parent))
    if pyright is None:
        print(
            "sandloom test: typing tests: pyright is not installed: run `uv sync`",
            file=sys.stderr,
        )
        return 1
    commands: list[tuple[str, list[str], Path, str]] = [
        (
            "mypy --strict",
            [
                python,
                "-m",
                "mypy",
                "--config-file",
                str(typing_tests / "mypy.ini"),
                "--no-incremental",
                *proofs,
            ],
            root,
            "Success: no issues found",
        ),
        (
            "pyright",
            [
                pyright,
                "--pythonpath",
                python,
                "-p",
                str(typing_tests / "pyrightconfig.json"),
            ],
            typing_tests,
            "0 errors",
        ),
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_tool_process.run_tool, argv, cwd=cwd, capture=True)
            for _label, argv, cwd, _expected in commands
        ]
        results = [future.result() for future in futures]
    exit_code = 0
    for (label, _argv, _cwd, expected), proc in zip(commands, results, strict=True):
        output = proc.stdout or ""
        if output:
            print(output, end="" if output.endswith("\n") else "\n", flush=True)
        if proc.returncode != 0 or expected not in output:
            print(f"sandloom test: typing tests ({label}) failed", file=sys.stderr)
            exit_code = proc.returncode or 1
    return exit_code


@dataclass
class Outcome:
    step: Step
    code: int
    seconds: float
    #: What the step skipped (:attr:`Step.note`), shown after a pass.
    note: str = ""


def _run_step_inline(step: Step, root: Path) -> Outcome:
    print(f"\n=== sandloom test: {step.name}\n$ {step.describe()}", flush=True)
    started = time.perf_counter()
    code = step.call() if step.call is not None else _run_command(step, root)
    note = (step.note() if step.note is not None else None) or ""
    return Outcome(step, code, time.perf_counter() - started, note)


def _run_step_captured(step: Step, root: Path) -> tuple[Outcome, str]:
    started = time.perf_counter()
    code, output = _exec_command(step, root, capture=True)
    note = (step.note() if step.note is not None else None) or ""
    return Outcome(step, code, time.perf_counter() - started, note), output


def run(steps: list[Step], root: Path) -> list[Outcome]:
    parallel_indices = [
        idx
        for idx, step in enumerate(steps)
        if step.name in _PARALLEL_STATIC_SUBPROCESS_STEPS and step.call is None
    ]
    if len(parallel_indices) < 2:
        return [_run_step_inline(step, root) for step in steps]

    results: dict[int, Outcome] = {}
    parallel_set = set(parallel_indices)
    in_process_static = [
        idx
        for idx, step in enumerate(steps)
        if step.name in _STATIC_IN_PROCESS_STEPS and step.call is not None
    ]
    in_process_set = set(in_process_static)
    max_workers = min(len(parallel_indices), max(1, os.cpu_count() or 1))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            idx: pool.submit(_run_step_captured, steps[idx], root)
            for idx in parallel_indices
        }
        # In-process read-only static steps stay on the main thread (sys.stdout
        # is global) while the subprocess static pool saturates CPU cores.
        for idx in in_process_static:
            results[idx] = _run_step_inline(steps[idx], root)
        for idx in parallel_indices:
            outcome, output = futures[idx].result()
            step = steps[idx]
            print(f"\n=== sandloom test: {step.name}\n$ {step.describe()}", flush=True)
            if output:
                print(output, end="" if output.endswith("\n") else "\n", flush=True)
            results[idx] = outcome

    # Remaining steps run sequentially in original plan order, preserving
    # `sandloom check` -> `architecture tests` (ARCH_RECORD_ENV reuse).
    for idx, step in enumerate(steps):
        if idx in parallel_set or idx in in_process_set:
            continue
        results[idx] = _run_step_inline(step, root)
    return [results[idx] for idx in range(len(steps))]


def _run_recording_the_rules(steps: list[Step], root: Path) -> list[Outcome]:
    """:func:`run`, the ``sandloom check`` step recording its violations in a
    file of this run that the architecture tests step reads back."""
    with tempfile.TemporaryDirectory(prefix="sandloom-test-") as scratch:
        record = Path(scratch) / "architecture-check.json"
        _ARCH_RECORD.path = record
        for step in steps:
            if step.name == "architecture tests":
                # Always this run's file: an exported or inherited path (a
                # `sandloom test` inside a test) could name another run's.
                step.run_env[ARCH_RECORD_ENV] = str(record)
        try:
            return run(steps, root)
        finally:
            _ARCH_RECORD.path = None


def agent_files_notice(root: Path) -> str | None:
    """The one info line when the app's agent files (skills, module-author
    contract) are older than the installed sandloom's templates, else ``None``.

    The record's hashes against the packaged templates: no network, no write, no
    failure. An app without the record (a project that never ran ``sandloom new``
    or ``sandloom add skills``) or without a readable manifest gets no line: the
    ``sandloom check`` step reports the manifest. A record that does not parse is
    named in one line (it is an info line, never a traceback before the steps)."""
    try:
        app = load_rules(root / "architecture_rules.yml").modules_package.split(".")[0]
    except ManifestError:
        return None
    if not app:
        return None
    try:
        outdated = _skills.outdated_files(root, app)
    except ValueError as exc:
        return (
            f"sandloom test: {_skills.RECORD} is unreadable ({exc}): "
            "delete it and run `sandloom add skills` to write it again"
        )
    if not outdated:
        return None
    return f"sandloom test: {_skills.OUTDATED_NOTICE}"


def _print_agent_files_notice(root: Path) -> None:
    if (notice := agent_files_notice(root)) is not None:
        print(notice)


def summary(outcomes: list[Outcome]) -> str:
    lines = ["", "sandloom test summary", "----------------"]
    for o in outcomes:
        status = "PASS" if o.code == 0 else f"FAIL (exit {o.code})"
        code = _STEP_CODES.get(o.step.name)
        hint = f"  -> sandloom explain {code}" if o.code and code else ""
        if not o.code and o.note:
            hint = f"  ({o.note})"
        lines.append(f"  {status:16} {o.step.name:20} {o.seconds:7.1f}s{hint}")
    failed = [o.step.name for o in outcomes if o.code]
    lines.append("")
    lines.append(
        f"sandloom test: FAILED ({', '.join(failed)})"
        if failed
        else "sandloom test: OK"
    )
    return "\n".join(lines)


def _prepare_test_env(root: Path, *, fast: bool) -> bool:
    """Prepare the run environment, returning False on slot exhaustion."""
    if fast:
        if (root / "tests" / "architecture").is_dir():
            print(
                "sandloom test: fast mode (0 PG/Redis, fast-guard active, "
                "worksteal; covers pure tests/architecture + pure tests/laws "
                "— PG/Redis/subprocess/app suites require `sandloom test` or "
                "`--full`)"
            )
        else:
            print(
                "sandloom test: fast mode (0 PG/Redis, fast-guard active, "
                "worksteal; PG/Redis/subprocess suites require `sandloom test` "
                "or `--full`)"
            )
        return True
    try:
        env_file = load_project_test_env(root)
    except SlotsExhausted as exc:
        print(f"error: {exc}", file=sys.stderr)
        return False
    if env_file is None:
        print(
            "sandloom test: no .env.test found walking up from "
            f"{root}; steps use the current environment",
            file=sys.stderr,
        )
    else:
        print(f"sandloom test: test environment from {env_file} (+ SANDLOOM_TEST_*)")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sandloom test",
        description="Module tests, the fast (or full) suite and the static gates",
    )
    parser.add_argument("module", nargs="?", help="run this module's tests first")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--full", action="store_true", help="include slow tests")
    mode.add_argument(
        "--fast",
        action="store_true",
        help="run pure/fast tests only (0 PG/Redis, fast-guard enabled, 1:1 CPU)",
    )
    parser.add_argument("--no-gates", action="store_true", help="skip the static gates")
    parser.add_argument("-n", "--workers", default="auto", help="pytest-xdist workers")
    parser.add_argument("--plan", action="store_true", help="print the steps only")
    parser.add_argument(
        "--ci",
        action="store_true",
        help="CI: the same gates without the route-effect recording (ruff check "
        "and the generated files are always only checked; `ruff check --fix` "
        "and `sandloom generate` write)",
    )
    order = parser.add_mutually_exclusive_group()
    order.add_argument(
        "--seed",
        type=int,
        default=None,
        help="replay this test-order seed (default: a fresh one, printed)",
    )
    order.add_argument(
        "--no-shuffle",
        action="store_true",
        help="run the tests in file order (default: a seeded random order)",
    )
    args = parser.parse_args(argv)
    seed = None if args.no_shuffle else (args.seed or fresh_seed())
    root = Path.cwd()
    xdist = xdist_available()
    try:
        steps = plan(
            root,
            args.module,
            full=args.full,
            gates=not args.no_gates and not args.fast,
            workers=args.workers,
            ci=args.ci,
            xdist=xdist,
            shuffle_seed=seed,
            fast=args.fast,
        )
    except ValueError as exc:
        print(f"sandloom test: {exc}", file=sys.stderr)
        return 2
    if not xdist:
        print(XDIST_MISSING_NOTICE, file=sys.stderr)
    if args.plan:
        for step in steps:
            print(f"{step.name:20} {step.describe()}")
        return 0
    if not _prepare_test_env(root, fast=args.fast):
        return 1
    if seed is not None:
        print(
            f"sandloom test: test order seed {seed} (replay: "
            f"sandloom test --seed {seed})"
        )
    _print_agent_files_notice(root)
    outcomes = _run_recording_the_rules(steps, root)
    print(summary(outcomes))
    if slot_lost():
        print(SLOT_LOST_MESSAGE, file=sys.stderr)
        return 1
    if seed is not None and any(o.code for o in outcomes):
        print(
            f"sandloom test: test order seed {seed} (replay: "
            f"sandloom test --seed {seed})"
        )
    return 1 if any(o.code for o in outcomes) else 0


__all__ = [
    "ARCH_RECORD_ENV",
    "FAST_ARCH_IGNORES",
    "FAST_GUARD_ENV",
    "FAST_GUARD_PLUGIN",
    "FAST_MARKER_EXPR",
    "FAST_PURE_LAW_FILES",
    "SHUFFLE_PLUGIN",
    "XDIST_MISSING_NOTICE",
    "Outcome",
    "Step",
    "agent_files_notice",
    "fresh_seed",
    "main",
    "plan",
    "run",
    "summary",
    "xdist_available",
]
