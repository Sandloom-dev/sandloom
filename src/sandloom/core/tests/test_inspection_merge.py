"""Parallel branches that each add a module merge with no manual step.

``sandloom generate`` rewrites the tracked ``.sandloom/inspection.json``. It used
to be one line of JSON, so any two branches that regenerated it conflicted. Now
it is one record per line: two branches add different lines, and the
``merge=union`` line of the scaffold's ``.gitattributes`` keeps both where the
lines land in the same gap. The end-to-end test runs real ``git`` and the real
CLI; the others pin the format that makes it work.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sandloom.core.cli import add
from sandloom.core.cli.inspection import collect
from sandloom.core.cli.inspection.model import (
    LINES,
    InspectionError,
    decode_index,
    encode,
    encode_index,
)
from sandloom.core.cli.inspection.read import parse_index
from sandloom.core.cli.project import generate_project
from sandloom.core.tests._root_support import redis_free_infra_env

_APP = "mergeapp"
_CLI = "import sys; from sandloom import main; sys.argv[0] = 'sandloom'; main()"


def _env(root: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", str(root)),
        "SANDLOOM_COMPOSITION_ROOT": f"{_APP}.asgi",
        "PYTHONPATH": str(root),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        # the kernel-without-redis lane: the app's Redis drivers become memory
        **redis_free_infra_env(),
    }


def _run(
    root: Path, *argv: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        argv, cwd=root, env=_env(root), capture_output=True, text=True, timeout=240
    )
    if check:
        assert result.returncode == 0, f"{argv}: {result.stdout}{result.stderr}"
    return result


_CLI_WORKER = """\
import contextlib, io, json, os, sys, traceback
# Pre-import heavy side-effect-free dependencies once (no threads, sockets,
# or DB/metadata state).
for _mod in (
    "sandloom",
    "sandloom.core.app_factory",
    "sandloom.core.cli.generated",
    "sandloom.core.cli.inspection.cli",
    "sandloom.core.cli.inspection.collect",
    "sandloom.sdk",
    "sandloom.core.drivers",
    "sandloom.core.infra",
    "sandloom.core.projections",
    "sandloom.driverkit",
    "cryptography",
    "fastapi",
    "httpx",
    "itsdangerous",
    "pydantic",
    "pyotp",
    "redis",
    "rich",
    "click",
    "sqlalchemy",
    "yaml",
    "sandloom_identity",
    "sandloom_tenancy",
    "sandloom_billing",
    "sandloom_redis",
    "sandloom_celery",
):
    try:
        __import__(_mod)
    except ImportError:
        pass

for line in sys.stdin:
    req = json.loads(line)
    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        results = []
        try:
            os.environ.clear()
            os.environ.update(req["env"])
            cwd = req["cwd"]
            os.chdir(cwd)
            if cwd not in sys.path:
                sys.path.insert(0, cwd)
            from sandloom import main
            for args in req["commands"]:
                sys.argv = ["sandloom", *args]
                buf_out = io.StringIO()
                buf_err = io.StringIO()
                with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                    try:
                        main()
                        code = 0
                    except SystemExit as exc:
                        if isinstance(exc.code, int):
                            code = exc.code
                        elif exc.code is None:
                            code = 0
                        else:
                            buf_err.write(str(exc.code))
                            code = 1
                results.append([code, buf_out.getvalue(), buf_err.getvalue()])
        except BaseException:
            results.append([1, "", traceback.format_exc()])
        with os.fdopen(w_fd, "wb") as wf:
            wf.write(json.dumps(results).encode("utf-8"))
        os._exit(0)
    os.close(w_fd)
    with os.fdopen(r_fd, "rb") as rf:
        payload = rf.read().decode("utf-8")
    _, status = os.waitpid(pid, 0)
    if not payload:
        payload = json.dumps([[1, "", f"cli worker child exited with status {status}"]])
    sys.stdout.write(payload + "\\n")
    sys.stdout.flush()
"""


class _SandloomWorker:
    """Runs the real ``sandloom.main`` CLI in isolated forked processes on
    POSIX so heavy framework imports happen once per test module."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        if hasattr(os, "fork"):
            self._proc = subprocess.Popen(
                [sys.executable, "-c", _CLI_WORKER],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )

    def run_many(
        self, root: Path, commands: list[tuple[str, ...]], *, check: bool = True
    ) -> list[subprocess.CompletedProcess[str]]:
        if self._proc is None:
            return [
                _run(root, sys.executable, "-c", _CLI, *args, check=check)
                for args in commands
            ]
        assert self._proc.stdin is not None and self._proc.stdout is not None
        req = {
            "cwd": str(root.resolve()),
            "commands": [list(args) for args in commands],
            "env": _env(root),
        }
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()
        reply = self._proc.stdout.readline()
        if not reply:
            stderr = self._proc.stderr.read() if self._proc.stderr else ""
            raise RuntimeError(f"cli worker exited unexpectedly: {stderr}")
        rows = json.loads(reply)
        results: list[subprocess.CompletedProcess[str]] = []
        for args, (code, out_s, err_s) in zip(commands, rows, strict=True):
            result = subprocess.CompletedProcess(
                ["sandloom", *args], int(code), str(out_s), str(err_s)
            )
            if check:
                assert result.returncode == 0, (
                    f"{result.args}: {result.stdout}{result.stderr}"
                )
            results.append(result)
        return results

    def run(
        self, root: Path, *args: str, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        return self.run_many(root, [args], check=check)[0]

    def close(self) -> None:
        if self._proc is None:
            return
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
            self._proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=5)
        finally:
            self._proc = None


@pytest.fixture(scope="module")
def cli() -> Iterator[_SandloomWorker]:
    worker = _SandloomWorker()
    try:
        yield worker
    finally:
        worker.close()


def _git(
    root: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return _run(root, "git", *args, check=check)


@pytest.fixture(scope="module")
def base(cli: _SandloomWorker, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A new app with one commit on ``main``: generated, inspection index tracked."""
    parent = tmp_path_factory.mktemp("merge-base")
    generate_project(_APP, parent, agents=("claude",))
    root = parent / _APP
    if redis_free_infra_env():
        # The kernel-without-redis lane: the project's `.env.test` INFRA (urls of
        # Redis instances) would win over the memory drivers of the child's INFRA.
        env_test = root / ".env.test"
        env_test.write_text(
            "".join(
                line
                for line in env_test.read_text("utf-8").splitlines(keepends=True)
                if not line.startswith("INFRA=")
            ),
            "utf-8",
        )
    cli.run(root, "generate", *add.draft_options(add.own_modules(root)))
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


@pytest.fixture(scope="module")
def branch_trees(
    cli: _SandloomWorker, base: Path, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, Path]:
    """Generated ``alpha`` and ``beta`` working-tree snapshots built once via
    ``add.add_module`` + the real ``sandloom generate`` CLI."""
    parent = tmp_path_factory.mktemp("merge-branches")
    trees: dict[str, Path] = {}
    for name in ("alpha", "beta"):
        root = parent / name / _APP
        shutil.copytree(base, root, ignore=shutil.ignore_patterns(".git"))
        add.add_module(name, add.layout(root))
        cli.run(root, "generate", *add.draft_options(add.own_modules(root)))
        trees[name] = root
    return trees


def _replace_working_tree(root: Path, snapshot: Path, *, drop_attrs: bool) -> None:
    for child in list(root.iterdir()):
        if child.name == ".git":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    for child in snapshot.iterdir():
        target = root / child.name
        if child.is_dir():
            shutil.copytree(child, target)
        else:
            shutil.copy2(child, target)
    if drop_attrs:
        (root / ".gitattributes").unlink(missing_ok=True)


def _two_branches(
    base: Path,
    branch_trees: dict[str, Path],
    tmp_path: Path,
    first: str,
    second: str,
    *,
    drop_attrs: bool = False,
) -> Path:
    root = tmp_path / _APP
    shutil.copytree(base, root)
    if drop_attrs:
        (root / ".gitattributes").unlink()
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "no attributes")
    base_ref = _git(root, "rev-parse", "HEAD").stdout.strip()
    for name in (first, second):
        _git(root, "checkout", "-q", "-b", name, base_ref)
        _replace_working_tree(root, branch_trees[name], drop_attrs=drop_attrs)
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", name)
    _git(root, "checkout", "-q", first)
    return root


def _module_ids(root: Path) -> list[str]:
    document = parse_index((root / ".sandloom/inspection.json").read_text("utf-8"))
    return [m["id"] for m in document["modules"]]


@pytest.mark.subprocess_probe
def test_two_branches_that_each_add_a_module_merge_and_need_no_generate(
    cli: _SandloomWorker, base: Path, branch_trees: dict[str, Path], tmp_path: Path
) -> None:
    """``alpha`` and ``beta`` both sort before the app's ``example`` module: every
    section of the index gets both modules' lines in one gap."""
    attributes = (base / ".gitattributes").read_text("utf-8")
    assert ".sandloom/inspection.json merge=union text eol=lf" in attributes
    root = _two_branches(base, branch_trees, tmp_path, "alpha", "beta")
    merge = _git(root, "merge", "--no-edit", "beta", check=False)
    assert merge.returncode == 0, merge.stdout + merge.stderr
    assert _module_ids(root) == ["module:alpha", "module:beta", "module:example"]
    # what the merge left is current: the gate passes and generate changes nothing
    # (and it is readable as it is)
    check, generate, graph = cli.run_many(
        root,
        [
            ("generate", "--check"),
            ("generate",),
            ("graph", "--format", "json"),
        ],
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    assert generate.returncode == 0, generate.stdout + generate.stderr
    assert _git(root, "status", "--porcelain").stdout == ""
    assert graph.returncode == 0, graph.stdout + graph.stderr


@pytest.mark.subprocess_probe
def test_a_crlf_copy_of_the_index_is_read_by_graph_and_generate(
    cli: _SandloomWorker, base: Path, tmp_path: Path
) -> None:
    """Windows ``core.autocrlf`` and some editors write CRLF line ends."""
    root = tmp_path / _APP
    shutil.copytree(base, root)
    index = root / ".sandloom/inspection.json"
    lf_bytes = index.read_bytes()
    assert b"\r" not in lf_bytes
    index.write_bytes(lf_bytes.replace(b"\n", b"\r\n"))
    graph, generate, check = cli.run_many(
        root,
        [
            ("graph", "--format", "json"),
            ("generate",),
            ("generate", "--check"),
        ],
        check=False,
    )
    assert graph.returncode == 0, graph.stdout + graph.stderr
    assert "SANDLOOM-T015" not in graph.stdout + graph.stderr
    assert generate.returncode == 0, generate.stdout + generate.stderr
    assert check.returncode == 0, check.stdout + check.stderr


@pytest.mark.subprocess_probe
def test_without_the_union_attribute_the_same_gap_still_conflicts(
    base: Path, branch_trees: dict[str, Path], tmp_path: Path
) -> None:
    """The attribute is what keeps both modules where their lines meet: take it
    away and git reports the conflict the one-line index used to give."""
    root = _two_branches(base, branch_trees, tmp_path, "alpha", "beta", drop_attrs=True)
    merge = _git(root, "merge", "--no-edit", "beta", check=False)
    assert merge.returncode != 0
    assert ".sandloom/inspection.json" in merge.stdout


# --------------------------------------------------------------------------- #
# The format: what makes the merge above possible.
# --------------------------------------------------------------------------- #


def _document(*names: str) -> dict[str, Any]:
    modules = [
        {"id": f"module:{n}", "name": n, "routes": [{"path": f"/{n}"}]} for n in names
    ]
    return {
        "schema": "sandloom.inspection",
        "schema_version": 2,
        "layout": {"modules_path": "app/modules"},
        "scope": {
            "kind": "authoring_composition",
            "module_ids": sorted(m["id"] for m in modules),
        },
        "modules": modules,
        "nodes": [{"id": f"module:{n}", "kind": "module", "name": n} for n in names],
        "edges": [],
        "unresolved": [
            {"kind": "provider_not_in_composition", "module_id": f"module:{n}"}
            for n in names
        ],
        "event_schemas": {f"{n}.created.v1": {"type": "object"} for n in names},
        "wire_documents": {},
    }


def test_the_index_is_one_record_per_line_and_reads_back_as_the_document() -> None:
    document = _document("alpha", "example")
    text = encode_index(document)
    lines = text.splitlines()
    assert lines[0] == LINES
    assert all(json.loads(line) for line in lines)  # each line is a JSON value
    assert len([line for line in lines if '"module:alpha"' in line]) == 3
    assert decode_index(text) == document
    # an empty section stays declared
    assert decode_index(text)["wire_documents"] == {}
    assert decode_index(text)["edges"] == []


def test_adding_a_module_only_adds_lines() -> None:
    """The property the merge rests on: another module's records are never
    rewritten, so two branches never edit one line."""
    before = set(encode_index(_document("example")).splitlines())
    after = set(encode_index(_document("alpha", "example")).splitlines())
    assert before - after == set()  # no line of the others is touched
    added = after - before
    assert len(added) == 4  # its module, node, unresolved entry and event schema
    assert all("alpha" in line for line in added)


def test_lines_that_union_repeats_are_read_once() -> None:
    """``merge=union`` writes a line both sides share once per side."""
    document = _document("alpha", "example")
    lines = encode_index(document).splitlines()
    repeated = [*lines, lines[1], lines[3], lines[-1]]
    assert decode_index("\n".join(repeated) + "\n") == document


def test_the_order_of_the_lines_does_not_change_the_document() -> None:
    document = _document("alpha", "beta", "example")
    lines = encode_index(document).splitlines()
    body = lines[1:]
    random.Random(7).shuffle(body)
    assert decode_index("\n".join([lines[0], *body]) + "\n") == document


def test_a_merged_file_is_kept_as_it_is_when_it_is_the_same_document() -> None:
    document = _document("alpha", "beta")
    lines = encode_index(document).splitlines()
    shuffled = "\n".join([lines[0], *reversed(lines[1:])]) + "\n"
    assert shuffled != encode_index(document)
    assert collect.rendered(document, shuffled) == shuffled


def test_a_merged_file_that_is_another_document_is_regenerated() -> None:
    old = encode_index(_document("alpha"))
    new = _document("alpha", "beta")
    assert collect.rendered(new, old) == encode_index(new)
    assert collect.rendered(new, "not an index\n") == encode_index(new)
    assert collect.rendered(new, None) == encode_index(new)
    # the one-line form of an earlier release is the same document, and is
    # still rewritten as lines
    assert collect.rendered(new, encode(new)) == encode_index(new)


def test_two_versions_of_one_record_are_refused_not_read() -> None:
    """A merge that kept both sides' version of a changed record (`union` on a
    real conflict) is stale, and says so."""
    document = _document("alpha")
    lines = encode_index(document).splitlines()
    changed = json.loads(next(line for line in lines if line.startswith('["nodes",')))
    changed[1]["name"] = "renamed"
    text = "\n".join([*lines, encode(changed).strip()]) + "\n"
    with pytest.raises(InspectionError) as caught:
        decode_index(text)
    assert caught.value.kind == "invalid_artifact"
    assert "sandloom generate" in str(caught.value)
    assert collect.rendered(document, text) == encode_index(document)


@pytest.mark.parametrize(
    "line",
    [
        "not json",
        '{"an": "object"}',
        '["edges",{"id":"x"}]',  # an item of a section nothing declared
        '["nodes","a","b"]',  # a map entry in a list section
        '["@val","nodes",[]]',  # declared twice, differently
        '["@map","nodes"]',
        '["@val"]',
    ],
)
def test_a_damaged_index_is_one_typed_error(line: str) -> None:
    text = "\n".join([LINES, '["@list","nodes"]', line]) + "\n"
    with pytest.raises(InspectionError) as caught:
        decode_index(text)
    assert caught.value.kind == "invalid_artifact"


def test_crlf_line_ends_read_as_the_same_document() -> None:
    document = _document("alpha", "example")
    text = encode_index(document)
    crlf = text.replace("\n", "\r\n")
    assert decode_index(crlf) == document
    assert parse_index(crlf) == document  # recognised as the lines format
    assert collect.rendered(document, crlf) == crlf  # a CRLF copy is not a change
    # the one-line form of an earlier release with a CRLF end still reads
    assert parse_index(encode(document).replace("\n", "\r\n")) == document


def test_a_non_string_module_id_is_one_typed_error() -> None:
    document = _document("alpha", "beta")  # two ids: sorting them compares
    del document["scope"]["module_ids"]
    for bad in (None, 7, ["module:alpha"]):
        document["modules"][0]["id"] = bad
        with pytest.raises(InspectionError) as encoded:
            encode_index(document)
        assert encoded.value.kind == "invalid_artifact"
        lines = [LINES, '["@val","scope",{"kind":"authoring_composition"}]']
        lines += ['["@list","modules"]', '["modules",{"id":"module:beta"}]']
        lines += [json.dumps(["modules", {"id": bad}])]
        with pytest.raises(InspectionError) as decoded:
            decode_index("\n".join(lines) + "\n")
        assert decoded.value.kind == "invalid_artifact"


def test_a_summary_with_unicode_line_separators_survives_the_round_trip() -> None:
    """``encode_index`` leaves U+2028, U+2029 and U+0085 unescaped: only LF
    ends a record."""
    document = _document("alpha")
    separators = "".join(chr(code) for code in (0x2028, 0x2029, 0x85, 0x0B, 0x0C))
    summary = "first" + separators + "last"
    document["modules"][0]["summary"] = summary
    text = encode_index(document)
    assert decode_index(text) == document
    assert decode_index(text.replace("\n", "\r\n")) == document
    assert parse_index(text)["modules"][0]["summary"] == summary


def test_a_repeated_key_within_a_record_is_refused_not_read() -> None:
    """``json.loads`` keeps the last of a repeated key: a conflicting record
    inside one line would go unreported."""
    lines = [LINES, '["@list","nodes"]', '["nodes",{"id":"x","name":"a","name":"b"}]']
    with pytest.raises(InspectionError) as caught:
        decode_index("\n".join(lines) + "\n")
    assert caught.value.kind == "invalid_artifact"
    assert "Duplicate JSON keys" in str(caught.value)


def test_the_one_line_index_of_an_earlier_release_is_still_read() -> None:
    document = _document("alpha")
    assert parse_index(encode(document)) == document
