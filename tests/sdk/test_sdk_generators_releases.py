"""``sandloom generate`` released marks, ``--draft``, and ``--new-major``
(ADR-0017; ledger G-COMPAT-09).

Split from ``test_sdk_generators.py`` so xdist ``--dist loadfile`` balances
the generator suite across four workers.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from sandloom.core.cli import add
from tests.sdk._generators_helpers import (
    DROP_RECORD,
    edit,
    isolate_probe_app,
    provider_app,
    set_redis_free_infra_env,
    snapshot,
)


@pytest.fixture(autouse=True)
def _leave_no_probe_app_imported() -> Iterator[None]:
    with isolate_probe_app():
        yield


@pytest.fixture(autouse=True)
def _generated_app_children_run_without_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_redis_free_infra_env(monkeypatch)


def test_a_draft_contract_and_event_change_freely(tmp_path: Path) -> None:
    root = provider_app(tmp_path)
    contracts = root / "probe" / "modules" / "stats" / "contracts.py"
    edit(contracts, DROP_RECORD, "")
    events = root / "probe" / "modules" / "notes" / "events.py"
    edit(events, "    reason: str\n", "")
    code, output = add.run_generate(root)
    assert code == 0, output
    methods = snapshot(root, "stats", "contracts.snapshot.json")["contracts"]
    assert "record" not in methods["stats.quota.v1"]["methods"]
    schema = snapshot(root, "notes", "module.snapshot.json")["events"]
    assert "reason" not in schema["notes.note.archived.v1"]["properties"]


def test_release_marks_everything_and_a_breaking_change_is_then_refused(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    code, output = add.run_generate(root, "--release")
    assert code == 0, output
    released = snapshot(root, "stats", "contracts.snapshot.json")["released"]
    assert released == {"stats.quota.v1": 1}
    events = snapshot(root, "notes", "module.snapshot.json")["released"]
    assert events == {"notes.note.archived.v1": 1, "notes.item.created.v1": 1}
    exported = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    assert json.loads(exported.read_text(encoding="utf-8"))["x-sandloom-released"] == 1
    # A plain generate changes no mark.
    assert add.run_generate(root)[0] == 0
    assert snapshot(root, "stats", "contracts.snapshot.json")["released"] == released
    # A breaking change of the released contract and event is T004 / T005.
    edit(root / "probe" / "modules" / "stats" / "contracts.py", DROP_RECORD, "")
    edit(root / "probe" / "modules" / "notes" / "events.py", "    reason: str\n", "")
    code, output = add.run_generate(root)
    assert code == 1, output
    assert "SANDLOOM-T004" in output and "SANDLOOM-T005" in output
    assert "--new-major" in output
    assert "nothing was written" in output


def test_a_compatible_change_of_a_released_contract_moves_its_revision(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    edit(
        root / "probe" / "modules" / "stats" / "contracts.py",
        DROP_RECORD,
        DROP_RECORD + "\n    async def peek(self) -> QuotaStatus:\n"
        "        return QuotaStatus(ready=True)\n",
    )
    code, output = add.run_generate(root)
    assert code == 0, output
    snap = snapshot(root, "stats", "contracts.snapshot.json")
    assert snap["released"] == {"stats.quota.v1": 2}
    assert "peek" in snap["contracts"]["stats.quota.v1"]["methods"]
    # Generated again: the revision does not move without a change.
    assert add.run_generate(root)[0] == 0
    assert snapshot(root, "stats", "contracts.snapshot.json")["released"] == {
        "stats.quota.v1": 2
    }


def test_a_snapshot_written_before_the_marks_counts_as_released(
    tmp_path: Path,
) -> None:
    """The upgrade rule: no ``released`` key, so everything in the file was
    protected and stays so."""
    root = provider_app(tmp_path)
    for module, name in (
        ("stats", "contracts.snapshot.json"),
        ("notes", "module.snapshot.json"),
    ):
        path = root / "probe" / "modules" / module / name
        doc = json.loads(path.read_text(encoding="utf-8"))
        del doc["released"]
        path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    edit(root / "probe" / "modules" / "stats" / "contracts.py", DROP_RECORD, "")
    code, output = add.run_generate(root)
    assert code == 1 and "SANDLOOM-T004" in output, output


def test_new_major_refuses_a_draft_an_unknown_name_and_a_check_run(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    contracts = root / "probe" / "modules" / "stats" / "contracts.py"
    before = contracts.read_text()
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1")
    assert code == 2 and "is a draft" in output, output
    assert add.run_generate(root, "--release")[0] == 0
    code, output = add.run_generate(root, "--new-major", "stats.ghost.v1")
    assert code == 2 and "has no contract or event stats.ghost.v1" in output
    code, output = add.run_generate(root, "--new-major", "stats.quota")
    assert code == 2 and "not a versioned" in output
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1", "--check")
    assert code == 2 and "drop --check" in output
    assert contracts.read_text() == before


def test_draft_writes_a_named_entry_as_a_draft_in_a_fresh_file(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    (root / "probe" / "modules" / "stats" / "contracts.snapshot.json").unlink()
    code, output = add.run_generate(root, "--draft", "stats.quota.v1")
    assert code == 0, output
    assert snapshot(root, "stats", "contracts.snapshot.json")["released"] == {}
    # A draft changes freely, as before.
    edit(root / "probe" / "modules" / "stats" / "contracts.py", DROP_RECORD, "")
    assert add.run_generate(root)[0] == 0


def test_draft_refuses_a_released_entry_and_an_unknown_name_and_a_check_run(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    snapshot = root / "probe" / "modules" / "stats" / "contracts.snapshot.json"
    before = snapshot.read_text()
    code, output = add.run_generate(root, "--draft", "stats.quota.v1")
    assert code != 0 and "stats.quota.v1 is released" in output, output
    code, output = add.run_generate(root, "--draft", "stats.ghost.v1")
    assert code == 2 and "names no module, contract or event" in output, output
    assert "stats.ghost.v1" in output
    code, output = add.run_generate(root, "--draft", "stats.quota.v1", "--check")
    assert code == 2 and "drop --check" in output, output
    assert snapshot.read_text() == before


def test_new_major_after_a_refused_break_says_where_the_copy_went(
    tmp_path: Path,
) -> None:
    """The T004 hint names `--new-major`; run against a tree whose contract is
    already broken it copies the broken declaration, and says that the generated
    files wait until the old major is restored."""
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    contracts = root / "probe" / "modules" / "stats" / "contracts.py"
    edit(contracts, DROP_RECORD, "")
    assert add.run_generate(root)[0] == 1
    code, output = add.run_generate(root, "--new-major", "stats.quota.v1")
    assert code != 0 and "stats.quota.v2" in output, output
    assert "restored as released" in output, output
