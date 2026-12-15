"""The quickstart: one source (``project.QUICKSTART``), the docs and the
generated README match it, ``sandloom test`` runs without pytest-xdist, the dev
services' ports come from ``sandloom dev up``, ``--framework-path`` takes the repository
root, and ``sandloom new`` writes the generated files.

The quickstart itself runs end to end in the CI job ``quickstart``
(``tools/smoke/quickstart_check.py``); ``test_quickstart_end_to_end`` runs that
script when ``SANDLOOM_QUICKSTART_POSTGRES_URL`` is set.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import sandloom.core.cli.project as project_cli
from sandloom.core.cli import run_tests
from sandloom.core.cli.project import (
    DEV_TOOL_PINS,
    QUICKSTART,
    generate_project,
    quickstart,
    quickstart_module,
    write_generated_files,
)
from sandloom.core.tests._root_support import redis_free_infra_env

BACKEND = Path(__file__).resolve().parents[4]
REPO = BACKEND
DOCS = REPO / "docs" / "getting-started" / "index.md"


def _docs_block() -> list[str]:
    text = DOCS.read_text(encoding="utf-8")
    begin = text.index("<!-- quickstart:begin")
    end = text.index("<!-- quickstart:end -->")
    return text[begin:end].splitlines()[1:]


def test_the_docs_quickstart_is_what_sandloom_new_prints() -> None:
    if not DOCS.is_file():
        pytest.skip("no source tree (installed wheel)")
    assert _docs_block() == ["```bash", *quickstart("myapp"), "```"]


def test_repository_readme_uses_the_scaffolded_dev_workflow() -> None:
    readme = REPO / "README.md"
    if not readme.is_file():
        pytest.skip("no source tree (installed wheel)")
    block = (
        readme.read_text(encoding="utf-8")
        .split("<!-- readme:quickstart:start -->\n```bash\n", 1)[1]
        .split("\n```\n<!-- readme:quickstart:end -->", 1)[0]
    )
    new, *setup = [shlex.split(line, comments=True) for line in block.splitlines()]
    # Derive the project and sample module from the copyable invocation.
    # Breaking the connection to the CLI's actual quickstart should fail here
    # (e.g. direct Compose misses the ports and URLs from `dev up`).
    app = new[new.index("new") + 1]
    module = new[new.index("--module") + 1]
    canonical = [shlex.split(line, comments=True) for line in quickstart(app, module)]
    # `new --module` already provides a route. The README defers adding the
    # second module and running tests to the "Make your first change" section.
    deferred = (
        ["uv", "run", "sandloom", "add", "module", quickstart_module(module)],
        ["uv", "run", "sandloom", "test"],
    )
    assert setup == [command for command in canonical if command not in deferred]


def test_the_quickstart_covers_the_inner_loop() -> None:
    commands = [command for command, _ in QUICKSTART]
    assert commands[:2] == ["cd {path}", "uv sync"]
    assert "uv run sandloom add module {module}" in commands
    assert "uv run sandloom test" in commands
    # The golden path: sync, the dev services, migrate, then serve.
    golden = [
        "uv sync",
        "uv run sandloom dev up",
        "uv run sandloom migrate upgrade-all --apply",
        "uv run sandloom dev run",
    ]
    assert [c for c in commands if c in golden] == golden
    assert commands[-1] == "uv run sandloom dev run"
    assert not any("docker compose" in c or "uvicorn" in c for c in commands)
    assert not any("pytest" in command for command in commands)
    assert commands[2] == "uv run sandloom generate"
    assert quickstart("shop", "notes")[4].startswith("uv run sandloom add module tasks")
    assert quickstart("shop", path="/w/shop")[0] == "cd /w/shop"


def test_a_long_cd_path_does_not_pad_the_comments() -> None:
    """The comments align on the commented commands, whatever the ``cd`` path."""
    short = quickstart("shop")
    long = quickstart("shop", path="/" + "very/long/" * 12 + "shop")
    assert long[1:] == short[1:]
    assert long[0].startswith("cd /very/long/")


def test_the_readme_repeats_the_quickstart(tmp_path: Path) -> None:
    generate_project("probe", tmp_path, framework_source="pypi")
    readme = (tmp_path / "probe" / "README.md").read_text(encoding="utf-8")
    for line in quickstart("probe")[1:]:
        assert line in readme
    assert "SANDLOOM_DEV_POSTGRES_PORT" not in readme
    assert "uv run sandloom dev status" in readme
    assert "sandloom admin create" not in readme  # no console in this app


def test_an_admin_app_readme_creates_the_first_administrator(tmp_path: Path) -> None:
    """With the console, the first-admin step lands between migrate and serve."""
    generate_project(
        "probe", tmp_path, framework_source="pypi", with_batteries=["admin"]
    )
    readme = (tmp_path / "probe" / "README.md").read_text(encoding="utf-8")
    for line in quickstart("probe")[1:]:
        assert line in readme
    migrate = readme.index("uv run sandloom migrate upgrade-all --apply")
    create = readme.index("uv run sandloom admin create --email")
    assert migrate < create < readme.index("uv run sandloom dev run")
    # Which address is the administrator's, and a new password for it.
    assert "uv run sandloom admin list" in readme
    assert "uv run sandloom admin invite --email you@example.com" in readme
    env = (tmp_path / "probe" / ".env").read_text(encoding="utf-8")
    assert "\nNOTIFIER_LOG_LINKS=true\n" in env
    example = (tmp_path / "probe" / ".env.example").read_text(encoding="utf-8")
    assert "\n# NOTIFIER_LOG_LINKS=true\n" in example


@pytest.mark.parametrize("batteries", [[], ["identity"], ["admin"]])
def test_the_readme_hard_codes_no_app_port(
    batteries: list[str], tmp_path: Path
) -> None:
    """The app's port is the one `dev up` chose (8001 when 8000 is taken):
    the README points at the address `dev run` prints, never at :8000; with
    identity, email links are printed in development, not mailed."""
    generate_project(
        "probe", tmp_path, framework_source="pypi", with_batteries=batteries
    )
    readme = (tmp_path / "probe" / "README.md").read_text(encoding="utf-8")
    quick = readme.split("## Architecture checks", 1)[0]
    assert "127.0.0.1:8000" not in quick and "8000 is taken" not in quick
    assert "the address `sandloom dev run` prints" in quick
    assert "receive verification mail locally" not in readme
    if batteries:
        assert "NOTIFIER_LOG_LINKS=true" in readme
    else:
        assert "NOTIFIER_LOG_LINKS" not in readme


@pytest.mark.parametrize(
    ("batteries", "named"),
    [
        (["identity", "tenancy", "billing"], True),
        (["identity"], False),
        ([], False),
    ],
)
def test_the_readme_names_the_worker_and_beat_only_with_billing(
    batteries: list[str], named: bool, tmp_path: Path
) -> None:
    """Billing's reconciler needs a worker and a beat, which `dev run` starts:
    the quick start says so (and how to skip them) in that app alone."""
    generate_project(
        "probe", tmp_path, framework_source="pypi", with_batteries=batteries
    )
    readme = (tmp_path / "probe" / "README.md").read_text(encoding="utf-8")
    quick = readme.split("## Architecture checks", 1)[0]
    for command in ("uv run sandloom worker", "uv run sandloom beat"):
        assert (command in quick) is named, command
    assert ("`never_ran`" in quick) is named
    assert ("`sandloom dev run` also starts" in quick) is named
    assert ("`--no-background`" in quick) is named


def test_dev_service_ports_are_configurable(tmp_path: Path) -> None:
    """The host ports are variables `sandloom dev up` fills per repository."""
    generate_project("probe_app", tmp_path, framework_source="pypi")
    compose = (tmp_path / "probe_app" / "deploy" / "docker-compose.dev.yml").read_text(
        encoding="utf-8"
    )
    for var in (
        "SANDLOOM_DEV_POSTGRES_PORT",
        "SANDLOOM_DEV_REDIS_PORT",
        "SANDLOOM_DEV_TEST_POSTGRES_PORT",
        "SANDLOOM_DEV_TEST_REDIS_PORT",
    ):
        # Required: a raw `docker compose up` fails with a pointer.
        assert f"127.0.0.1:${{{var}:?" in compose
        assert f"${{{var}:-" not in compose
    # No fixed project name: `sandloom dev up` names it per repository.
    assert "\nname:" not in compose
    assert compose.count('"--databases", "1024"') == 2


def test_the_app_depends_on_pytest_xdist() -> None:
    assert any(pin.startswith("pytest-xdist==") for pin in DEV_TOOL_PINS)


def test_framework_path_takes_the_repository_root(tmp_path: Path) -> None:
    if not (REPO / "packages").is_dir():
        pytest.skip("no source tree (installed wheel)")
    generate_project("rooted", tmp_path, framework_source="path", framework_path=REPO)
    pyproject = (tmp_path / "rooted" / "pyproject.toml").read_text(encoding="utf-8")
    package = json.dumps(str((BACKEND / "packages" / "sandloom").resolve()))
    # Editable: the app always runs the checkout's current tree (a non-editable
    # path source is a copy uv rebuilds only when the package's pyproject changes).
    assert f"sandloom = {{ path = {package}, editable = true }}" in pyproject
    with pytest.raises(ValueError, match="framework repository directory"):
        generate_project(
            "nowhere", tmp_path, framework_source="path", framework_path=tmp_path
        )


def test_every_sourced_distribution_is_a_direct_dependency(tmp_path: Path) -> None:
    """uv honours ``[tool.uv.sources]`` for direct dependencies only: a
    batteries app on an unpublished checkout must name every framework
    distribution it sources, or ``uv sync`` looks sandloom-billing up
    in the registry and fails."""
    if not (REPO / "packages").is_dir():
        pytest.skip("no source tree (installed wheel)")
    generate_project(
        "batteries",
        tmp_path,
        with_batteries=["identity", "tenancy", "billing"],
        framework_source="path",
        framework_path=REPO,
    )
    pyproject = tomllib.loads(
        (tmp_path / "batteries" / "pyproject.toml").read_text(encoding="utf-8")
    )
    deps = {
        re.split(r"[\[<>=!~ ]", dep, maxsplit=1)[0]
        for dep in pyproject["project"]["dependencies"]
    }
    sourced = set(pyproject["tool"]["uv"]["sources"])
    assert sourced == {
        "sandloom",
        "sandloom-redis",
        "sandloom-celery",
        "sandloom-identity",
        "sandloom-tenancy",
        "sandloom-billing",
    }
    assert sourced <= deps, f"{sourced - deps} sourced but not direct dependencies"


@pytest.mark.subprocess_probe
@pytest.mark.slow
def test_an_editable_framework_install_is_the_live_tree(tmp_path: Path) -> None:
    """The editable install a ``--framework-source path`` app gets copies no
    ``sandloom`` file (a copy would shadow the tree and go stale): its ``.pth`` puts
    ``packages/editable/sandloom`` (only ``sandloom``, linked to
    ``src/sandloom``) on ``sys.path``: no other distribution's package."""
    packages = BACKEND / "packages"
    if not (packages / "sandloom").is_dir() or shutil.which("uv") is None:
        pytest.skip("no source tree (installed wheel) or no uv")
    editable = packages / "editable" / "sandloom"
    assert (editable / "sandloom").resolve() == (BACKEND / "src" / "sandloom").resolve()
    assert sorted(p.name for p in editable.iterdir()) == ["sandloom"]
    venv = tmp_path / "venv"
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    subprocess.run(["uv", "venv", "-q", str(venv)], check=True, env=env)
    install = ["uv", "pip", "install", "-q", "--no-deps"]
    install += ["--python", str(venv / "bin" / "python")]
    install += ["-e", str(packages / "sandloom")]
    subprocess.run(install, check=True, env=env)
    (site,) = venv.glob("lib/python*/site-packages")
    assert not (site / "sandloom").exists()
    pth = (site / "_sandloom.pth").read_text().split()
    assert [Path(p).resolve() for p in pth] == [editable.resolve()]


def test_sandloom_test_runs_serially_without_xdist(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = run_tests.plan(
        BACKEND, None, full=False, gates=True, workers="auto", xdist=False
    )
    by_name = {step.name: step for step in steps}
    suite = by_name["suite (not slow)"]
    assert "-n" not in suite.argv and "--dist" not in suite.argv
    assert suite.argv[-2:] == ["-m", "not slow"]
    assert "SANDLOOM_TEST_REDIS_DB_STRIDE" not in suite.env
    if "architecture tests" in by_name:
        assert "-n" not in by_name["architecture tests"].argv
    parallel = run_tests.plan(
        BACKEND, None, full=False, gates=False, workers="2", xdist=True
    )
    assert parallel[0].argv[-6:] == ["-n", "2", "--dist", "loadfile", "-m", "not slow"]

    monkeypatch.setattr(run_tests, "xdist_available", lambda: False)
    monkeypatch.chdir(tmp_path)
    assert run_tests.main(["--plan", "--no-gates"]) == 0
    out = capsys.readouterr()
    assert run_tests.XDIST_MISSING_NOTICE in out.err
    assert " -n " not in out.out


def test_sandloom_new_writes_the_generated_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The generate child boots the app, whose own selection names the Redis
    # drivers: without ``sandloom-redis`` they are the ``memory`` drivers.
    for key, value in redis_free_infra_env().items():
        monkeypatch.setenv(key, value)
    generate_project("fresh", tmp_path, framework_source="pypi")
    root = tmp_path / "fresh"
    assert write_generated_files(root) is None
    module = root / "fresh" / "modules" / "example"
    assert (module / "module.snapshot.json").is_file()
    assert (module / "routes.snapshot.json").is_file()
    assert list((root / "fresh" / "shared" / "events").glob("example.*.json"))


@pytest.mark.parametrize(
    "batteries",
    [["identity"], ["tenancy"], ["billing"], ["identity", "tenancy", "billing"]],
)
def test_missing_batteries_defer_generation_without_a_failed_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batteries: list[str]
) -> None:
    generate_project(
        "fresh", tmp_path, with_batteries=batteries, framework_source="pypi"
    )
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)

    def unexpected_boot(root: Path) -> tuple[int, str]:
        pytest.fail(
            "the bare CLI must not try booting an app with missing dependencies"
        )

    monkeypatch.setattr(project_cli._add, "run_generate", unexpected_boot)
    problem = write_generated_files(tmp_path / "fresh")
    assert problem is not None
    assert "uv sync" in problem
    assert "ModuleLoadError" not in problem
    for name in batteries:
        assert f"sandloom-{name}" in problem


@pytest.mark.subprocess_probe
@pytest.mark.slow
def test_quickstart_end_to_end(tmp_path: Path) -> None:
    """The CI job's script; opt-in (it needs uv, network and servers)."""
    postgres = os.environ.get("SANDLOOM_QUICKSTART_POSTGRES_URL")
    if not postgres:
        pytest.skip(
            "set SANDLOOM_QUICKSTART_POSTGRES_URL (+ _REDIS_URL, _REDIS_DB_BASE)"
        )
    argv = [
        sys.executable,
        str(REPO / "tools" / "smoke" / "quickstart_check.py"),
        "--workdir",
        str(tmp_path / "work"),
        "--postgres-url",
        postgres,
        "--redis-url",
        os.environ.get("SANDLOOM_QUICKSTART_REDIS_URL", "redis://localhost:6380"),
        "--redis-db-base",
        os.environ.get("SANDLOOM_QUICKSTART_REDIS_DB_BASE", "0"),
    ]
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]
    assert "quickstart: OK" in proc.stdout
