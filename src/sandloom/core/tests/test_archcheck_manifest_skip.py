"""Regression tests for scope/skip guards in ``check_manifest_imports``."""

from __future__ import annotations

from pathlib import Path

import pytest

import sandloom.core.archcheck.analyzers as az
from sandloom.core.archcheck.manifest import ArchRules
from sandloom.core.archcheck.runner import check_manifest_imports


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_check_manifest_imports_skips_parsing_out_of_scope_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "src"
    kernel_file = _write(src / "sandloom" / "core" / "mod.py", "def broken(:\n")
    fw_file = _write(src / "fw_pkg" / "mod.py", "def broken(:\n")
    test_file = _write(src / "acme" / "tests" / "test_x.py", "def broken(:\n")
    mig_file = _write(src / "acme" / "migrations" / "0001.py", "def broken(:\n")
    module_file = _write(
        src / "acme" / "service.py",
        "from sandloom.core.di import unscoped\n"
        "from sandloom.core.di import unscoped\n"
        "import sandloom.core.orm\n"
        "from sandloom.core.di import unscoped\n",
    )
    _write(src / "acme" / "__init__.py", "")

    parsed: list[Path] = []
    real_parse_file = az.parse_file
    real_import_refs = az.import_refs

    def tracking_parse(path: Path):
        parsed.append(path)
        return real_parse_file(path)

    import_ref_calls = 0

    def tracking_import_refs(tree, package):
        nonlocal import_ref_calls
        import_ref_calls += 1
        return real_import_refs(tree, package)

    monkeypatch.setattr(az, "parse_file", tracking_parse)
    monkeypatch.setattr(az, "import_refs", tracking_import_refs)

    rules = ArchRules(
        root=tmp_path,
        modules_path=src,
        modules_package="",
        source_root=src,
        kernel_package="sandloom",
        framework_packages={"fw_pkg"},
        layers_enabled=False,
    )
    violations = check_manifest_imports(rules)

    for skipped in (kernel_file, fw_file, test_file, mig_file):
        assert skipped not in parsed
    assert module_file in parsed
    assert import_ref_calls == len(parsed)
    assert [(v.file, v.line, v.message) for v in violations] == [
        (
            module_file,
            1,
            "sandloom.core.di.unscoped (non_public_api: not in public_api)",
        ),
        (
            module_file,
            2,
            "sandloom.core.di.unscoped (non_public_api: not in public_api)",
        ),
        (
            module_file,
            4,
            "sandloom.core.di.unscoped (non_public_api: not in public_api)",
        ),
        (
            module_file,
            3,
            "sandloom.core.orm (non_public_api: not in public_api)",
        ),
    ]


def test_check_manifest_imports_parses_kernel_when_layers_enabled(
    tmp_path: Path,
) -> None:
    src = tmp_path / "src"
    low = _write(src / "sandloom" / "low" / "x.py", "X = 1\n")
    high = _write(src / "sandloom" / "high" / "y.py", "from sandloom.low.x import X\n")
    _write(src / "sandloom" / "__init__.py", "")
    _write(low.parent / "__init__.py", "")
    _write(high.parent / "__init__.py", "")

    rules = ArchRules(
        root=tmp_path,
        modules_path=src,
        modules_package="",
        source_root=src,
        kernel_package="sandloom",
        layers_enabled=True,
        layers_defs={"high": {"sandloom.high"}, "low": {"sandloom.low"}},
        layer_rules=[("high", {"high", "low"}), ("low", {"low"})],
    )
    assert check_manifest_imports(rules) == []

    # Flip direction: low importing high is flagged.
    _write(src / "sandloom" / "low" / "z.py", "from sandloom.high.y import X\n")
    violations = check_manifest_imports(rules)
    assert len(violations) == 1
    assert violations[0].file == src / "sandloom" / "low" / "z.py"
    assert "layer low -> high" in violations[0].detail
