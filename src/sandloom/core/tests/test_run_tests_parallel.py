"""Parallel execution and connection-budget wiring in ``sandloom.core.cli.run_tests``."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from sandloom.core.cli import check, run_tests, tool_process
from sandloom.core.testing import connections


def test_static_subprocess_steps_run_concurrently_and_preserve_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    barrier = threading.Barrier(3, timeout=5.0)
    in_process_thread: list[threading.Thread] = []
    main_thread = threading.current_thread()

    def fake_exec(
        step: run_tests.Step, root: Path, *, capture: bool = False
    ) -> tuple[int, str]:
        assert capture is True
        if step.name in {"ruff check", "ruff format", "mypy"}:
            barrier.wait()
            if step.name == "ruff format":
                # Finish out of order to prove output & outcomes keep plan order.
                return 2, "format issue\n"
            if step.name == "ruff check":
                time.sleep(0.05)
                return 1, "lint issue\n"
            return 0, "mypy clean\n"
        return 0, f"{step.name} ok\n"

    monkeypatch.setattr(run_tests, "_exec_command", fake_exec)

    def record_in_process_thread() -> int:
        in_process_thread.append(threading.current_thread())
        return 0

    steps = [
        run_tests.Step("generated files", call=record_in_process_thread),
        run_tests.Step("suite (not slow)", call=lambda: 0),
        run_tests.Step("ruff check", ["ruff", "check"]),
        run_tests.Step("ruff format", ["ruff", "format", "--check"]),
        run_tests.Step("mypy", ["mypy", "src"]),
        run_tests.Step("route snapshots", call=lambda: 0),
    ]
    outcomes = run_tests.run(steps, tmp_path)

    assert in_process_thread == [main_thread]
    assert [o.step.name for o in outcomes] == [s.name for s in steps]
    assert [o.code for o in outcomes] == [0, 0, 1, 2, 0, 0]

    out = capsys.readouterr().out
    assert out.index("=== sandloom test: ruff check") < out.index(
        "=== sandloom test: ruff format"
    )
    assert out.index("=== sandloom test: ruff format") < out.index(
        "=== sandloom test: mypy"
    )
    assert "lint issue" in out and "format issue" in out and "mypy clean" in out


def test_sandloom_check_still_precedes_architecture_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def fake_exec(
        step: run_tests.Step, root: Path, *, capture: bool = False
    ) -> tuple[int, str]:
        if step.name == "architecture tests":
            order.append(f"arch:{step.run_env.get(run_tests.ARCH_RECORD_ENV, '')}")
        else:
            order.append(step.name)
        return 0, ""

    def fake_check(argv: list[str], *, record: Path | None = None) -> int:
        assert record is not None
        record.write_text("{}")
        order.append(f"check:{record}")
        return 0

    monkeypatch.setattr(run_tests, "_exec_command", fake_exec)
    monkeypatch.setattr(check, "main", fake_check)

    steps = [
        run_tests.Step("ruff check", ["ruff", "check"]),
        run_tests.Step("mypy", ["mypy", "src"]),
        run_tests.Step("sandloom check", call=lambda: run_tests._sandloom_check([])),
        run_tests.Step("architecture tests", ["pytest", "tests/architecture"]),
    ]
    outcomes = run_tests._run_recording_the_rules(steps, tmp_path)
    assert [o.code for o in outcomes] == [0, 0, 0, 0]
    check_entry = next(e for e in order if e.startswith("check:"))
    arch_entry = next(e for e in order if e.startswith("arch:"))
    assert check_entry.removeprefix("check:") == arch_entry.removeprefix("arch:")
    assert order.index(check_entry) < order.index(arch_entry)


def test_plan_sets_connection_budget_env_defaults(tmp_path: Path) -> None:
    (tmp_path / "tests" / "architecture").mkdir(parents=True)
    fast = run_tests.plan(
        tmp_path, None, full=False, gates=True, workers="auto", xdist=True
    )
    fast_suite = next(s for s in fast if s.name == "suite (not slow)")
    assert fast_suite.env[connections.RESERVE_SUBPROCESS_ENV] == "0"
    arch = next(s for s in fast if s.name == "architecture tests")
    # Root conftest.py still runs for architecture tests, so PG checks stay on.
    assert connections.NO_DATABASE_ENV not in arch.env
    assert connections.SKIP_ENV not in arch.env

    full = run_tests.plan(
        tmp_path, None, full=True, gates=True, workers="auto", xdist=True
    )
    full_suite = next(s for s in full if s.name == "full suite")
    assert connections.RESERVE_SUBPROCESS_ENV not in full_suite.env


def test_typing_tests_runs_mypy_and_pyright_concurrently(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    typing_dir = tmp_path / "tests" / "typing"
    proofs = typing_dir / "proofs"
    proofs.mkdir(parents=True)
    (proofs / "sample.py").write_text("x: int = 1\n")

    barrier = threading.Barrier(2, timeout=5.0)
    monkeypatch.setattr(shutil, "which", lambda _name, path=None: "/bin/pyright")

    def fake_run_tool(
        argv: list[str], *, cwd: Path, capture: bool = False, **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        assert capture is True
        barrier.wait()
        if "mypy" in argv:
            return subprocess.CompletedProcess(argv, 0, "Success: no issues found\n")
        return subprocess.CompletedProcess(argv, 0, "0 errors, 0 warnings\n")

    monkeypatch.setattr(tool_process, "run_tool", fake_run_tool)
    assert run_tests._run_typing_tests(tmp_path, "python", typing_dir) == 0
    out = capsys.readouterr().out
    assert "Success: no issues found" in out and "0 errors" in out

    # Failure in one checker returns non-zero and names the failing checker.
    def fake_fail(
        argv: list[str], *, cwd: Path, capture: bool = False, **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if "mypy" in argv:
            return subprocess.CompletedProcess(argv, 0, "Success: no issues found\n")
        return subprocess.CompletedProcess(argv, 1, "1 error\n")

    monkeypatch.setattr(tool_process, "run_tool", fake_fail)
    assert run_tests._run_typing_tests(tmp_path, "python", typing_dir) == 1
    assert "typing tests (pyright) failed" in capsys.readouterr().err


def test_typing_tests_fails_without_proofs_or_pyright(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    typing_dir = tmp_path / "tests" / "typing"
    (typing_dir / "proofs").mkdir(parents=True)
    assert run_tests._run_typing_tests(tmp_path, "python", typing_dir) == 1
    assert "is empty" in capsys.readouterr().err

    (typing_dir / "proofs" / "a.py").write_text("x: int = 1\n")
    monkeypatch.setattr(shutil, "which", lambda _name, path=None: None)
    assert run_tests._run_typing_tests(tmp_path, "python", typing_dir) == 1
    assert "pyright is not installed" in capsys.readouterr().err
