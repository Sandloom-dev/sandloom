"""Tests for the opt-in fast-test boundary plugin (A2/A3) and ``sandloom test --fast``.

The subprocess probes invoke real ``pytest`` on tiny temporary projects so
the tests prove the plugin blocks real sleep, subprocesses, and sockets during
test execution, leaves default runs untouched, and lets pure tests pass.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from sandloom.core.cli import run_tests
from sandloom.core.testing import connections, fast_guard


def _project(root: Path, body: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = ["-p", "no:cacheprovider"]\n',
        encoding="utf-8",
    )
    (root / "test_probe.py").write_text(body, encoding="utf-8")
    return root


def _run_pytest(
    root: Path, *args: str, env_overrides: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("PYTEST_") and k != fast_guard.ENV_VAR
    }
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:xdist",
            "-p",
            "sandloom.core.testing.fast_guard",
            "-q",
            "--tb=short",
            *args,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_fast_guard_blocks_and_restores_in_process() -> None:
    orig_sleep = time.sleep
    orig_asyncio_sleep = asyncio.sleep
    orig_popen = subprocess.Popen
    orig_system = os.system
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    orig_create_conn = socket.create_connection

    previous = fast_guard._enter_guard("test_mod.py::test_example")
    try:
        with pytest.raises(fast_guard.FastGuardViolation) as sleep_exc:
            time.sleep(0.05)
        assert isinstance(sleep_exc.value, RuntimeError)
        msg = str(sleep_exc.value)
        assert "time.sleep(0.05)" in msg
        assert "test_mod.py::test_example" in msg
        assert "FakeClock" in msg and "@pytest.mark." in msg

        # Zero-delay yields are allowed.
        time.sleep(0)
        coro = asyncio.sleep(0)
        coro.close()

        with pytest.raises(RuntimeError, match=r"asyncio\.sleep\(0\.05\)"):
            asyncio.sleep(0.05)

        with pytest.raises(RuntimeError, match=r"subprocess\.Popen"):
            subprocess.Popen(["true"])

        with pytest.raises(RuntimeError, match=r"os\.system"):
            vars(os)["system"]("true")

        with pytest.raises(RuntimeError, match=r"os\.execvp"):
            vars(os)["execvp"]("true", ["true"])

        with pytest.raises(RuntimeError, match=r"asyncio\.create_subprocess_exec"):
            asyncio.create_subprocess_exec("true")

        with pytest.raises(RuntimeError, match=r"asyncio\.create_subprocess_shell"):
            asyncio.create_subprocess_shell("true")

        with pytest.raises(RuntimeError, match=r"socket\.create_connection"):
            socket.create_connection(("127.0.0.1", 1))

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            with pytest.raises(RuntimeError, match=r"socket\.socket\.connect"):
                sock.connect(("127.0.0.1", 1))
            with pytest.raises(RuntimeError, match=r"socket\.socket\.connect_ex"):
                sock.connect_ex(("127.0.0.1", 1))
    finally:
        fast_guard._exit_guard(previous)

    assert time.sleep is orig_sleep
    assert asyncio.sleep is orig_asyncio_sleep
    assert subprocess.Popen is orig_popen
    assert os.system is orig_system
    assert socket.socket.connect is orig_connect
    assert socket.socket.connect_ex is orig_connect_ex
    assert socket.create_connection is orig_create_conn


@pytest.mark.subprocess_probe
@pytest.mark.parametrize(
    ("name", "body", "expected_what", "expected_hint"),
    [
        (
            "time_sleep",
            "import time\n\ndef test_sleep():\n    time.sleep(0.05)\n",
            "time.sleep(0.05)",
            "@pytest.mark.integration",
        ),
        (
            "asyncio_sleep",
            "import asyncio\n\ndef test_async_sleep():\n    asyncio.run(asyncio.sleep(0.05))\n",
            "asyncio.sleep(0.05)",
            "@pytest.mark.slow",
        ),
        (
            "subprocess_popen",
            "import subprocess\n\ndef test_proc():\n    subprocess.Popen(['true'])\n",
            "subprocess.Popen(['true'])",
            "@pytest.mark.subprocess_probe",
        ),
        (
            "os_system",
            "import os\n\ndef test_sys():\n    os.system('true')\n",
            "os.system('true')",
            "@pytest.mark.subprocess_probe",
        ),
        (
            "os_execvp",
            "import os\n\ndef test_exec():\n    os.execvp('true', ['true'])\n",
            "os.execvp('true')",
            "@pytest.mark.subprocess_probe",
        ),
        (
            "asyncio_subprocess_exec",
            "import asyncio\n\n"
            "def test_asub():\n"
            "    asyncio.run(asyncio.create_subprocess_exec('true'))\n",
            "asyncio.create_subprocess_exec('true')",
            "@pytest.mark.subprocess_probe",
        ),
        (
            "socket_create_connection",
            "import socket\n\n"
            "def test_net():\n"
            "    socket.create_connection(('127.0.0.1', 1))\n",
            "socket.create_connection(('127.0.0.1', 1))",
            "@pytest.mark.integration",
        ),
        (
            "socket_connect",
            "import socket\n\n"
            "def test_raw_connect():\n"
            "    s = socket.socket()\n"
            "    try:\n"
            "        s.connect(('127.0.0.1', 1))\n"
            "    finally:\n"
            "        s.close()\n",
            "socket.socket.connect(('127.0.0.1', 1))",
            "@pytest.mark.integration",
        ),
    ],
)
def test_fast_guard_flag_blocks_forbidden_calls_with_actionable_error(
    tmp_path: Path,
    name: str,
    body: str,
    expected_what: str,
    expected_hint: str,
) -> None:
    root = _project(tmp_path / name, body)
    proc = _run_pytest(root, "--fast-guard")
    output = proc.stdout + proc.stderr
    assert proc.returncode == 1, output
    assert (
        "sandloom-fast-guard: active" in proc.stdout or "fast-guard blocked" in output
    )
    assert "RuntimeError" in output or "FastGuardViolation" in output
    assert expected_what in output, output
    assert "test_probe.py::test_" in output, output
    assert expected_hint in output, output


@pytest.mark.subprocess_probe
def test_fast_guard_env_var_activates_guard(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "env",
        "import time\n\ndef test_sleep():\n    time.sleep(0.05)\n",
    )
    proc = _run_pytest(root, env_overrides={fast_guard.ENV_VAR: "1"})
    output = proc.stdout + proc.stderr
    assert proc.returncode == 1, output
    assert "time.sleep(0.05)" in output
    assert "test_probe.py::test_sleep" in output


@pytest.mark.subprocess_probe
def test_fast_guard_allows_pure_sync_and_async_tests_and_zero_yield(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path / "pure",
        "import asyncio\n"
        "import time\n\n"
        "def test_pure_math():\n"
        "    assert 2 + 2 == 4\n\n"
        "def test_zero_sleep_yield():\n"
        "    time.sleep(0)\n"
        "    async def _run():\n"
        "        await asyncio.sleep(0)\n"
        "        return 'ok'\n"
        "    assert asyncio.run(_run()) == 'ok'\n",
    )
    proc = _run_pytest(root, "--fast-guard")
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    assert "2 passed" in output


@pytest.mark.subprocess_probe
def test_fast_guard_is_off_by_default(tmp_path: Path) -> None:
    root = _project(
        tmp_path / "default_off",
        "import time\n\ndef test_sleep_allowed_by_default():\n    time.sleep(0.01)\n",
    )
    proc = _run_pytest(root)
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output
    assert "sandloom-fast-guard" not in output


def test_run_tests_fast_plan_sets_guard_no_db_and_excludes_real_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    steps = run_tests.plan(
        tmp_path, None, full=False, gates=True, workers="auto", xdist=True, fast=True
    )
    assert [s.name for s in steps] == ["fast suite"]
    suite = steps[0]
    assert "--noconftest" in suite.argv
    assert "-p" in suite.argv
    assert run_tests.FAST_GUARD_PLUGIN in suite.argv
    assert "--fast-guard" in suite.argv
    assert ["-n", "auto", "--dist", "worksteal"] == suite.argv[
        suite.argv.index("-n") : suite.argv.index("-n") + 4
    ]
    assert suite.argv[-2:] == ["-m", run_tests.FAST_MARKER_EXPR]
    for marker in ("not slow", "not integration", "not subprocess_probe"):
        assert marker in run_tests.FAST_MARKER_EXPR
    assert suite.env == {
        run_tests.FAST_GUARD_ENV: "1",
        connections.NO_DATABASE_ENV: "1",
        connections.SKIP_ENV: "1",
    }
    assert "SANDLOOM_TEST_REDIS_DB_STRIDE" not in suite.env
    assert "SANDLOOM_TEST_OBSERVE_EFFECTS" not in suite.env
    assert suite.path_env == {}

    # Framework root selects curated pure architecture + laws suites and ignores
    # subprocess/settings files while preserving caller PYTHONPATH.
    repo_root = Path(__file__).resolve().parents[4]
    fw_steps = run_tests.plan(
        repo_root, None, full=False, gates=True, workers="auto", xdist=True, fast=True
    )
    assert [s.name for s in fw_steps] == ["fast suite"]
    fw_suite = fw_steps[0]
    assert ["-n", "auto", "--dist", "worksteal"] == fw_suite.argv[
        fw_suite.argv.index("-n") : fw_suite.argv.index("-n") + 4
    ]
    assert "tests/architecture" in fw_suite.argv
    for law_file in run_tests.FAST_PURE_LAW_FILES:
        assert law_file in fw_suite.argv
    for ignored in run_tests.FAST_ARCH_IGNORES:
        assert f"--ignore={ignored}" in fw_suite.argv
    assert fw_suite.path_env == {
        "PYTHONPATH": (str(repo_root), str(repo_root / "tests"))
    }
    captured_env: dict[str, str] = {}

    def _capture_tool(
        argv: list[str], *, cwd: Path, env: dict[str, str], capture: bool = False
    ) -> subprocess.CompletedProcess[str]:
        captured_env.update(env)
        return subprocess.CompletedProcess(argv, 0, "")

    monkeypatch.setenv("PYTHONPATH", "/custom/path")
    monkeypatch.setattr(run_tests._tool_process, "run_tool", _capture_tool)
    assert run_tests._run_command(fw_suite, repo_root) == 0
    assert captured_env["PYTHONPATH"].split(os.pathsep) == [
        str(repo_root),
        str(repo_root / "tests"),
        "/custom/path",
    ]

    with pytest.raises(ValueError, match="cannot be combined"):
        run_tests.plan(tmp_path, None, full=True, gates=False, workers="2", fast=True)

    assert run_tests.main(["--fast", "--plan"]) == 0
    out = capsys.readouterr().out
    assert "fast suite" in out
    assert "--fast-guard" in out
    assert "--dist worksteal" in out
    assert "SANDLOOM_TEST_NO_DB=1" in out
