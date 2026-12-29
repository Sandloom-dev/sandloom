"""Regression tests for CLI DX fixes (dto_copies, add_contract, add_module)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sandloom.core.cli.add.contract import (
    _check_contract_dto_target,
    _ensure_contract_imports,
)
from sandloom.core.cli.add.layout import GeneratorError, _import_requirement
from sandloom.core.cli.add.module import _module_files
from sandloom.core.cli.dto_copies import fit


def test_fit_wraps_short_literal_default_rhs_like_ruff_format() -> None:
    line = (
        '    kind: Literal["blocker", "decision", "replan_trigger", '
        '"insight", "observation"] = "observation"'
    )
    assert fit(line) == (
        '    kind: Literal["blocker", "decision", "replan_trigger", '
        '"insight", "observation"] = (\n'
        '        "observation"\n'
        "    )"
    )


def test_fit_does_not_parenthesize_def_signature_or_kwarg_defaults() -> None:
    sig = (
        "    def __init__(self, a: str, b: str, c: str, d: str, "
        'e: str = "features") -> None:'
    )
    out = fit(sig)
    compile(f"class C:\n{out}\n        pass\n", "<stub>", "exec")
    assert '"features") -> None:' in out

    param = (
        '        kind: Literal["blocker", "decision", "replan_trigger", '
        '"insight", "observation"] = "observation",'
    )
    assert ' = (\n            "observation",' not in fit(param)


def test_ensure_contract_imports_merges_missing_names_without_substring_check() -> None:
    single = "from sandloom.sdk import contract\n\nclass Existing:\n    pass\n"
    merged = _ensure_contract_imports(single, Path("contracts.py"))
    assert "from sandloom.sdk import command, contract" in merged

    multi = "from sandloom.sdk import (\n    Contract,\n    contract,\n)\n"
    merged_multi = _ensure_contract_imports(multi, Path("contracts.py"))
    assert "command" in merged_multi
    assert "contract" in merged_multi
    assert "Contract" in merged_multi


def test_ensure_contract_imports_rejects_syntax_error_before_writes() -> None:
    with pytest.raises(GeneratorError, match="does not parse"):
        _ensure_contract_imports("def broken(:\n", Path("contracts.py"))


def test_check_contract_dto_target_rejects_invalid_schemas_before_writes(
    tmp_path: Path,
) -> None:
    schemas = tmp_path / "schemas.py"
    schemas.write_text("class Foo:\n    pass\n", encoding="utf-8")
    with pytest.raises(GeneratorError, match="BaseModel"):
        _check_contract_dto_target(tmp_path)


def test_scaffolded_module_tests_are_marked_integration() -> None:
    files = _module_files("notes", with_settings=False)
    assert "pytestmark = pytest.mark.integration" in files["tests/test_notes.py"]
    assert "pytestmark = pytest.mark.integration" in files["tests/test_migrations.py"]


def test_import_requirement_wraps_long_merged_import_like_ruff_format() -> None:
    import ast

    source = (
        "from sandloom.sdk import define_module\n"
        "from sandloom.sdk.module import ContractRequirement  "
        "# sandloom: advanced contract\n"
    )
    out = _import_requirement(
        source,
        ast.parse(source),
        "CapabilityRequirement",
        "from sandloom.sdk.module import CapabilityRequirement  "
        "# sandloom: advanced capability",
    )
    assert out == (
        "from sandloom.sdk import define_module\n"
        "from sandloom.sdk.module import (  # sandloom: advanced contract\n"
        "    CapabilityRequirement,\n"
        "    ContractRequirement,\n"
        ")\n"
    )
    assert all(len(line) <= 88 for line in out.splitlines())


def test_testing_plugin_registers_integration_marker() -> None:
    from sandloom.core.testing.plugin import pytest_configure

    class _Cfg:
        def __init__(self) -> None:
            self.markers: list[str] = []

        def addinivalue_line(self, name: str, line: str) -> None:
            if name == "markers":
                self.markers.append(line)

    cfg = _Cfg()
    pytest_configure(cfg)  # type: ignore[arg-type]
    assert any(m.startswith("integration:") for m in cfg.markers)
