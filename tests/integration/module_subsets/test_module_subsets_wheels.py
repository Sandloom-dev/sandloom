"""The sixteen module subsets boot from built wheels in clean venvs (slow, KB-04).

The wheels of ``sandloom``, ``sandloom-standard``, the four module
distributions and the driver packages of the standard set (``sandloom-redis``,
``sandloom-celery``)
are built from this tree once, then:

- **P2** (I-19): one clean venv per subset with plain ``sandloom`` and exactly
  the subset's module wheels, each with only the dependencies its published
  metadata declares (no Celery, no Redis). The composition root
  ``sandloom.main`` composes what is installed, by entry point, and selects
  no driver: every subset is refused (SANDLOOM-B037). A subset with identity
  (a token issuer) adds the ``sandloom-standard`` wheel and boots
  ``sandloom_standard.main``, since the lean root assigns no claim
  authorities and refuses an issuer (SANDLOOM-B035); its ``DEFAULT_INFRA``
  names the Redis drivers the venv lacks, so it is refused (B037) too.
- **P3 extras**: one clean venv with ``sandloom[standard,admin]`` (every module
  wheel, Celery and Redis); each subset is chosen with ``SANDLOOM_MODULES``
  through the standard root ``sandloom_standard.main``, what the image and
  the deploy profiles run. The empty subset is the kernel factory with no
  default modules.

The expected outcomes are :func:`_module_subset_matrix.expected`. The P2 venvs
are booted a second time with the health probes of the cache and the taskqueue
real (``test_subset_on_plain_sandloom_p2_unstubbed``, KB-IC-4): a stub for them
hid that plain ``sandloom`` has no redis-py. Only the database probe is
replaced (no database runs). The CI
``packages`` job runs this file; the repository profile is
``test_module_subsets_repository.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from _module_subset_matrix import (
    MODULES,
    REDIS_INFRA,
    REPO,
    SUBSETS,
    SubsetRun,
    check_run,
    expected,
    probe_environment,
    run_help,
    run_subset,
    subset_id,
)

pytestmark = [
    pytest.mark.slow,
    pytest.mark.subprocess_probe,
    pytest.mark.skipif(
        not (REPO / "packages").is_dir() or shutil.which("uv") is None,
        reason="needs the source tree's packages/ and uv",
    ),
]

sys.path.insert(0, str(REPO / "tools" / "packaging"))
import release_packages  # noqa: E402  (stdlib only; the one package list)

#: The kernel, the root and the module distributions, from the one list, in its
#: release order, and the driver packages of the standard set (a subset is a set
#: of modules, but the ``sandloom[standard]`` extra requires those drivers, so
#: the extras install resolves them from these wheels).
PACKAGES = tuple(
    p.name
    for p in release_packages.PACKAGES
    if p.kind in ("kernel", "root", "module") or (p.kind == "driver" and p.standard)
)
assert set(PACKAGES) >= {
    "sandloom",
    "sandloom-standard",
    *(d for _, d in MODULES.values()),
}


def _bin(venv: Path, name: str) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin") / name


def _uv(*args: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    done = subprocess.run(
        ["uv", *args], capture_output=True, text=True, check=False, env=env, timeout=900
    )
    assert done.returncode == 0, f"uv {' '.join(args)}\n{done.stdout}{done.stderr}"[
        -4000:
    ]


def _venv(path: Path, *requirements: str, compile_bytecode: bool = False) -> Path:
    """A clean venv on this interpreter's Python with ``requirements`` only."""
    _uv("venv", "--quiet", "--python", sys.executable, str(path))
    python = _bin(path, "python")
    args = ["pip", "install", "--quiet", "--python", str(python)]
    if compile_bytecode:
        args.append("--compile-bytecode")
    _uv(*args, *requirements)
    return python


def _link_or_copy(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _site_packages(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Lib" / "site-packages"
    return next((venv / "lib").glob("python*/site-packages"))


def _clone_venv(template: Path, dest: Path) -> Path:
    """Create a fresh venv sharing ``template``'s read-only ``site-packages``
    entries by top-level symlink (fallback to hardlink/copy if symlinks fail).

    All sixteen P2 subsets install the exact same ``sandloom[postgres]`` base;
    symlinking its ~110 top-level entries avoids both copying thousands of
    files and compiling ``sandloom[postgres]`` bytecode 16 times, while
    keeping each subset's installed module wheels isolated.
    """
    _uv("venv", "--quiet", "--python", sys.executable, str(dest))
    src_sp = _site_packages(template)
    dst_sp = _site_packages(dest)
    for entry in src_sp.iterdir():
        target = dst_sp / entry.name
        if target.exists() or target.is_symlink():
            continue
        try:
            if entry.is_dir() and entry.name.endswith(".dist-info"):
                # uv ignores symlinked .dist-info directories when indexing
                # already-installed packages, which forces re-resolution against
                # PyPI (failing before a release version is published) and
                # reinstalls base transitive deps into every subset venv.
                shutil.copytree(entry, target, copy_function=_link_or_copy)
            else:
                os.symlink(entry, target)
        except OSError:
            if entry.is_dir():
                shutil.copytree(
                    entry, target, symlinks=True, copy_function=_link_or_copy
                )
            else:
                _link_or_copy(entry, target)
    bin_name = "Scripts" if os.name == "nt" else "bin"
    old_roots = tuple(
        dict.fromkeys((str(template).encode(), str(template.resolve()).encode()))
    )
    new_root = str(dest).encode()
    for name in ("sandloom", "sandloom.exe"):
        src_bin = template / bin_name / name
        if not src_bin.exists():
            continue
        out = dest / bin_name / name
        data = src_bin.read_bytes()
        if data.startswith(b"#!"):
            first, sep, rest = data.partition(b"\n")
            for old in old_roots:
                if old in first:
                    first = first.replace(old, new_root)
                    data = first + sep + rest
                    break
        out.write_bytes(data)
        shutil.copymode(src_bin, out)
    return _bin(dest, "python")


@pytest.fixture(scope="module")
def wheels(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Use ``SANDLOOM_SUBSET_WHEELS_DIR`` when set (validated CI wheels), else build."""
    prebuilt = os.environ.get("SANDLOOM_SUBSET_WHEELS_DIR")
    if prebuilt:
        wheel_dir = Path(prebuilt)
        if not wheel_dir.is_dir():
            raise RuntimeError(
                "SANDLOOM_SUBSET_WHEELS_DIR does not exist or is not a directory: "
                f"{wheel_dir}"
            )
        found: dict[str, Path] = {}
        for package in PACKAGES:
            stem = package.replace("-", "_")
            matches = sorted(wheel_dir.glob(f"{stem}-[0-9]*.whl"))
            if len(matches) != 1:
                raise RuntimeError(
                    f"Expected 1 wheel for {package!r} in {wheel_dir}, "
                    f"found {[p.name for p in matches]}"
                )
            found[package] = matches[0]
        return found

    out = tmp_path_factory.mktemp("subset-wheels")

    def build(package: str) -> Path:
        target = out / package
        _uv(
            "build",
            "--quiet",
            "--wheel",
            "--out-dir",
            str(target),
            str(REPO / "packages" / package),
        )
        return next(target.glob("*.whl"))

    with ThreadPoolExecutor(max_workers=len(PACKAGES)) as pool:
        return dict(zip(PACKAGES, pool.map(build, PACKAGES), strict=True))


@pytest.fixture(scope="module")
def p2_template(
    tmp_path_factory: pytest.TempPathFactory, wheels: dict[str, Path]
) -> Path:
    """One precompiled ``sandloom[postgres]`` base venv cloned per P2 subset."""
    template = tmp_path_factory.mktemp("subset-p2-base") / "base"
    _venv(
        template,
        f"sandloom[postgres] @ {wheels['sandloom'].resolve().as_uri()}",
        compile_bytecode=True,
    )
    return template


@pytest.fixture(scope="module")
def p2_venvs(
    tmp_path_factory: pytest.TempPathFactory,
    wheels: dict[str, Path],
    p2_template: Path,
) -> dict[tuple[str, ...], Path]:
    """One clean venv per subset: ``sandloom`` with its ``postgres`` extra (the
    probe environment names a PostgreSQL database; no Redis, no Celery) and the
    subset's wheels."""
    root = tmp_path_factory.mktemp("subsets-p2")

    def make(subset: tuple[str, ...]) -> Path:
        dest = root / subset_id(subset)
        python = _clone_venv(p2_template, dest)
        extra_wheels = [
            *([str(wheels["sandloom-standard"])] if "identity" in subset else []),
            *(str(wheels[MODULES[m][1]]) for m in subset),
        ]
        if extra_wheels:
            # Base bytecode is already compiled in p2_template; omit
            # --compile-bytecode here so uv does not re-walk all base entries.
            _uv("pip", "install", "--quiet", "--python", str(python), *extra_wheels)
        return python

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(zip(SUBSETS, pool.map(make, SUBSETS), strict=True))


@pytest.fixture(scope="module")
def _all_wheel_runs(
    tmp_path_factory: pytest.TempPathFactory,
    wheels: dict[str, Path],
    p2_venvs: dict[tuple[str, ...], Path],
) -> tuple[
    dict[tuple[str, ...], SubsetRun],
    dict[tuple[str, ...], SubsetRun],
    dict[tuple[str, ...], SubsetRun],
]:
    """Run P2, P2 unstubbed and P3 together, running ``sandloom --help`` once per venv."""
    p2_cwd = tmp_path_factory.mktemp("work-p2")
    p2_live_cwd = tmp_path_factory.mktemp("work-p2-live")
    p3_root = tmp_path_factory.mktemp("subsets-p3")
    p3_cwd = p3_root / "work"
    p3_cwd.mkdir()
    p3_venv = p3_root / "extras"
    p3_python = _venv(
        p3_venv,
        f"sandloom[standard,admin] @ {wheels['sandloom'].resolve().as_uri()}",
        *(str(w) for p, w in wheels.items() if p != "sandloom"),
        compile_bytecode=True,
    )
    p3_sandloom = _bin(p3_venv, "sandloom")
    p2_env = probe_environment()
    p3_base_env = probe_environment({"INFRA": REDIS_INFRA})

    with ThreadPoolExecutor(max_workers=4) as pool:
        p2_help_futures = {
            subset: pool.submit(
                run_help, p2_venvs[subset].parent / "sandloom", cwd=p2_cwd, env=p2_env
            )
            for subset in SUBSETS
        }
        p3_help_future = pool.submit(run_help, p3_sandloom, cwd=p3_cwd, env=p3_base_env)
        p2_help = {subset: fut.result() for subset, fut in p2_help_futures.items()}
        p3_help = p3_help_future.result()

        def run_p2(subset: tuple[str, ...]) -> SubsetRun:
            python = p2_venvs[subset]
            return run_subset(
                subset,
                python=python,
                sandloom=python.parent / "sandloom",
                root="sandloom_standard.main"
                if "identity" in subset
                else "sandloom.main",
                cwd=p2_cwd,
                env=p2_env,
                help_result=p2_help[subset],
            )

        def run_p2_live(subset: tuple[str, ...]) -> SubsetRun:
            python = p2_venvs[subset]
            return run_subset(
                subset,
                python=python,
                sandloom=python.parent / "sandloom",
                root="sandloom_standard.main"
                if "identity" in subset
                else "sandloom.main",
                cwd=p2_live_cwd,
                env=p2_env,
                probe_config={"stub": ["db"]},
                help_result=p2_help[subset],
            )

        def run_p3(subset: tuple[str, ...]) -> SubsetRun:
            extra = {"INFRA": REDIS_INFRA}
            if subset:
                extra["SANDLOOM_MODULES"] = json.dumps([MODULES[m][0] for m in subset])
            return run_subset(
                subset,
                python=p3_python,
                sandloom=p3_sandloom,
                root="sandloom_standard.main" if subset else "kernel",
                cwd=p3_cwd,
                env=probe_environment(extra),
                help_result=p3_help,
            )

        p2_futs = {subset: pool.submit(run_p2, subset) for subset in SUBSETS}
        p2_live_futs = {subset: pool.submit(run_p2_live, subset) for subset in SUBSETS}
        p3_futs = {subset: pool.submit(run_p3, subset) for subset in SUBSETS}
        return (
            {subset: fut.result() for subset, fut in p2_futs.items()},
            {subset: fut.result() for subset, fut in p2_live_futs.items()},
            {subset: fut.result() for subset, fut in p3_futs.items()},
        )


@pytest.fixture(scope="module")
def p2_runs(
    _all_wheel_runs: tuple[
        dict[tuple[str, ...], SubsetRun],
        dict[tuple[str, ...], SubsetRun],
        dict[tuple[str, ...], SubsetRun],
    ],
) -> dict[tuple[str, ...], SubsetRun]:
    return _all_wheel_runs[0]


@pytest.fixture(scope="module")
def p2_unstubbed_runs(
    _all_wheel_runs: tuple[
        dict[tuple[str, ...], SubsetRun],
        dict[tuple[str, ...], SubsetRun],
        dict[tuple[str, ...], SubsetRun],
    ],
) -> dict[tuple[str, ...], SubsetRun]:
    """The same venvs, the cache and taskqueue probes real (only ``db`` stubbed)."""
    return _all_wheel_runs[1]


@pytest.fixture(scope="module")
def p3_runs(
    _all_wheel_runs: tuple[
        dict[tuple[str, ...], SubsetRun],
        dict[tuple[str, ...], SubsetRun],
        dict[tuple[str, ...], SubsetRun],
    ],
) -> dict[tuple[str, ...], SubsetRun]:
    return _all_wheel_runs[2]


@pytest.mark.parametrize("subset", SUBSETS, ids=subset_id)
def test_subset_boots_on_plain_sandloom_p2(
    p2_runs: dict[tuple[str, ...], SubsetRun], subset: tuple[str, ...]
) -> None:
    """Plain ``sandloom`` selects no driver: every subset is refused (B037)."""
    check_run(p2_runs[subset], expected(subset, celery=False), celery=False, names={})


@pytest.mark.parametrize("subset", SUBSETS, ids=subset_id)
def test_subset_on_plain_sandloom_p2_unstubbed(
    p2_unstubbed_runs: dict[tuple[str, ...], SubsetRun], subset: tuple[str, ...]
) -> None:
    """No driver package (``sandloom-redis``, ``sandloom-celery``), no stub (I-19, KB-IC-4).

    The kernel names no driver and never ``memory``, and the venv has no
    composition that selects one (the identity subsets bring
    ``sandloom-standard``, whose ``DEFAULT_INFRA`` names the Redis drivers
    this venv lacks): every subset is refused with SANDLOOM-B037, naming the
    required instances, at startup instead of booting without a cache.
    A missing redis-py behind an installed package is the infrastructure
    lane's (``test_a_missing_redis_driver_is_refused_or_visible``).
    """
    run = p2_unstubbed_runs[subset]
    check_run(run, expected(subset, celery=False), celery=False, names={})
    message = run.probe["message"]
    for token in ("cache/default", "atomic_store/security"):
        assert token in message, (token, message)


@pytest.mark.parametrize("subset", SUBSETS, ids=subset_id)
def test_subset_boots_through_the_extras_p3(
    p3_runs: dict[tuple[str, ...], SubsetRun], subset: tuple[str, ...]
) -> None:
    check_run(p3_runs[subset], expected(subset, celery=True), celery=True)
