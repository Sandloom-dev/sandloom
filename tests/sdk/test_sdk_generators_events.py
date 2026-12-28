"""``sandloom generate`` event schemas, orphan cleanup, and subset runs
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


def _drop_note_archived(root: Path) -> None:
    """Remove the ``NoteArchived`` class ``_provider_app`` appended last."""
    events = root / "probe" / "modules" / "notes" / "events.py"
    text = events.read_text(encoding="utf-8")
    kept = text.split("\n\nclass NoteArchived", 1)[0]
    assert kept != text
    events.write_text(kept.rstrip("\n") + "\n", encoding="utf-8")


def test_new_major_copies_a_released_event(tmp_path: Path) -> None:
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    code, output = add.run_generate(root, "--new-major", "notes.note.archived.v1")
    assert code == 0, output
    events = (root / "probe" / "modules" / "notes" / "events.py").read_text()
    assert 'channel="notes.note.archived.v1"' in events
    assert 'channel="notes.note.archived.v2"' in events
    schemas = snapshot(root, "notes", "module.snapshot.json")["events"]
    assert {"notes.note.archived.v1", "notes.note.archived.v2"} <= set(schemas)


def test_a_released_event_stays_protected_when_its_snapshot_file_is_gone(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    (root / "probe" / "modules" / "notes" / "module.snapshot.json").unlink()
    code, output = add.run_generate(root)
    assert code == 0, output
    released = snapshot(root, "notes", "module.snapshot.json")["released"]
    assert released == {"notes.note.archived.v1": 1, "notes.item.created.v1": 1}
    edit(root / "probe" / "modules" / "notes" / "events.py", "    reason: str\n", "")
    code, output = add.run_generate(root)
    assert code == 1 and "SANDLOOM-T005" in output, output


def test_generate_removes_the_schema_of_an_event_no_module_declares_any_more(
    tmp_path: Path,
) -> None:
    root = provider_app(tmp_path)
    schemas = root / "probe" / "shared" / "events"
    gone = schemas / "notes.note.archived.v1.json"
    kept = schemas / "notes.item.created.v1.json"
    gone_view = schemas / "notes_note_archived_v1.py"
    kept_view = schemas / "notes_item_created_v1.py"
    assert gone.is_file() and kept.is_file()
    assert gone_view.is_file() and kept_view.is_file()
    _drop_note_archived(root)
    code, output = add.run_generate(root, "--check")
    assert code == 1, output
    assert "notes.note.archived.v1.json" in output and "orphan" in output, output
    assert "notes_note_archived_v1.py" in output, output
    assert "notes.item.created.v1.json" not in output, output
    assert "notes_item_created_v1.py" not in output, output
    assert gone.is_file() and gone_view.is_file()  # --check never writes
    code, output = add.run_generate(root)
    assert code == 0, output
    assert "removed" in output and "notes.note.archived.v1.json" in output, output
    assert "notes_note_archived_v1.py" in output, output
    assert not gone.exists() and kept.is_file()
    assert not gone_view.exists() and kept_view.is_file()
    code, output = add.run_generate(root, "--check")
    assert code == 0, output


def test_generate_of_named_modules_leaves_an_event_schema_it_did_not_plan(
    tmp_path: Path,
) -> None:
    """A subset run plans only the named modules' files, so it cannot tell
    another module's schema from an orphan: only a whole run removes."""
    root = provider_app(tmp_path)
    _drop_note_archived(root)
    gone = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    code, output = add.run_generate(root, "stats")
    assert code == 0, output
    assert gone.is_file()
    code, output = add.run_generate(root, "--check")
    assert code == 1 and "orphan" in output, output


def test_only_a_schema_of_a_composed_module_can_be_an_orphan(tmp_path: Path) -> None:
    """``notes`` is composed, so a channel it no longer declares is an orphan;
    ``billing`` is not, so nothing says its file is not still wanted."""
    root = provider_app(tmp_path)
    schemas = root / "probe" / "shared" / "events"
    other = schemas / "billing.invoice.paid.v1.json"
    other.write_text("{}\n", encoding="utf-8")
    code, output = add.run_generate(root, "--check")
    assert code == 0, output
    renamed = schemas / "notes.note.renamed.v1.json"
    renamed.write_text("{}\n", encoding="utf-8")
    code, output = add.run_generate(root, "--check")
    assert code == 1 and "notes.note.renamed.v1.json" in output, output
    assert "billing" not in output, output
    code, output = add.run_generate(root)
    assert code == 0, output
    assert not renamed.exists() and other.is_file()


def test_a_json_file_that_is_no_channel_is_never_an_orphan(tmp_path: Path) -> None:
    """Only ``<channel>.json`` is a schema ``generate`` wrote: another JSON a
    team keeps in ``shared/events`` (named for a composed module or not) is
    neither deleted nor reported stale."""
    root = provider_app(tmp_path)
    schemas = root / "probe" / "shared" / "events"
    kept = [
        schemas / "notes.json",
        schemas / "notes.draft.json",
        schemas / "notes.note.archived.json",  # no version segment
        schemas / "notes.note.arch-ived.v1.json",  # not a channel's characters
        schemas / "notes-note-archived.v1.json",
        schemas / "readme.json",
    ]
    for path in kept:
        path.write_text("{}\n", encoding="utf-8")
    code, output = add.run_generate(root, "--check")
    assert code == 0, output
    code, output = add.run_generate(root)
    assert code == 0, output
    assert all(path.is_file() for path in kept)


def test_event_channel_patterns_agree() -> None:
    """The orphan filter keeps its own copy of the channel pattern (the kernel
    does not import the SDK): pinned to the declaration's."""
    from sandloom.core.cli import generated
    from sandloom.sdk._decl import events

    assert generated._EVENT_CHANNEL.pattern == events._CHANNEL.pattern


def test_a_run_composing_a_subset_of_the_modules_leaves_the_others_schemas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``SANDLOOM_MODULES`` makes a process load fewer modules: the schemas of
    the ones it did not load are not orphans (``--check`` shows none)."""
    root = provider_app(tmp_path)
    monkeypatch.setenv("SANDLOOM_MODULES", json.dumps(["probe.modules.stats"]))
    _, output = add.run_generate(root, "--check")
    assert "generated files" in output, output  # it ran: stale or up to date
    assert "orphan" not in output and "notes.note.archived" not in output, output
    assert (
        root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    ).is_file()


def test_a_released_event_that_is_dropped_loses_its_mark_and_its_schema_file(
    tmp_path: Path,
) -> None:
    """The release marks let a name go (ADR-0017: it loses its mark), so the
    exported file goes with it, like the module snapshot's entry."""
    root = provider_app(tmp_path)
    assert add.run_generate(root, "--release")[0] == 0
    _drop_note_archived(root)
    code, output = add.run_generate(root)
    assert code == 0, output
    released = snapshot(root, "notes", "module.snapshot.json")["released"]
    assert "notes.note.archived.v1" not in released
    gone = root / "probe" / "shared" / "events" / "notes.note.archived.v1.json"
    assert not gone.exists()
