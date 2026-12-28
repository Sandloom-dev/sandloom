"""The seeded shuffle plugin (``-p sandloom.core.testing.shuffle --sandloom-shuffle=SEED``).

The isolation gate runs the suite in a random order with a printed seed, so a
test that passes only after another one fails there, and the seed replays it.
Each case collects a tiny project in a real ``pytest`` subprocess.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from sandloom.core.testing import shuffle

_FILES = {
    f"test_{name}.py": "".join(f"def test_{name}_{i}(): pass\n" for i in range(6))
    for name in ("a", "b", "c", "d")
}


def _project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = ["-p", "no:cacheprovider"]\n'
    )
    for name, body in _FILES.items():
        (root / name).write_text(body)
    return root


def _collect(root: Path, *args: str) -> tuple[list[str], str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:xdist",
            "-p",
            "sandloom.core.testing.shuffle",
            "--collect-only",
            "-q",
            *args,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ids = [line for line in proc.stdout.splitlines() if "::" in line]
    return ids, proc.stdout


def _collect_all(root: Path, *runs: list[str]) -> list[tuple[list[str], str]]:
    """:func:`_collect` for each argument list, the subprocesses side by side
    (each is a cold interpreter: one after another they made this file the
    longest of the suite); the results in the order of ``runs``."""
    with ThreadPoolExecutor(max_workers=len(runs)) as pool:
        return list(pool.map(lambda args: _collect(root, *args), runs))


@pytest.mark.subprocess_probe
def test_without_the_option_the_order_is_unchanged(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    ids, out = _collect(root)
    assert ids == sorted(ids, key=lambda i: (i.split("::")[0], int(i[-1])))
    assert "sandloom-shuffle" not in out


@pytest.mark.subprocess_probe
def test_a_seed_fixes_the_order_and_is_printed_for_replay(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    (first, out), (again, _), (other, _) = _collect_all(
        root,
        ["--sandloom-shuffle=1234"],
        ["--sandloom-shuffle=1234"],
        ["--sandloom-shuffle=99"],
    )
    assert first == again
    assert first != other
    assert sorted(first) == sorted(other)
    assert "sandloom-shuffle: seed 1234 (replay: --sandloom-shuffle=1234)" in out


@pytest.mark.subprocess_probe
def test_files_stay_contiguous_and_their_tests_are_shuffled(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    ids, _ = _collect(root, "--sandloom-shuffle=7")
    files = [i.split("::")[0] for i in ids]
    # each file's tests are one block (module fixtures are set up once) ...
    blocks = [f for n, f in enumerate(files) if n == 0 or files[n - 1] != f]
    assert sorted(blocks) == sorted(_FILES)
    # ... and inside the blocks the definition order is gone
    assert ids != sorted(ids, key=lambda i: (blocks.index(i.split("::")[0]), i))


@pytest.mark.subprocess_probe
def test_random_picks_a_fresh_seed_and_prints_it(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    ids, out = _collect(root, "--sandloom-shuffle=random")
    match = re.search(r"sandloom-shuffle: seed (\d+)", out)
    assert match is not None, out
    replay, _ = _collect(root, f"--sandloom-shuffle={match.group(1)}")
    assert replay == ids


@pytest.mark.subprocess_probe
def test_the_shards_of_one_seed_split_whole_files_and_cover_the_run(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path / "p")
    shards = [["--sandloom-shuffle=5", f"--sandloom-shard={k}/3"] for k in (1, 2, 3)]
    seeds = [
        [f"--sandloom-shuffle={seed}", "--sandloom-shard=1/2"] for seed in range(1, 8)
    ]
    (whole, _), *runs = _collect_all(root, ["--sandloom-shuffle=5"], *shards, *seeds)
    parts = []
    for index, (ids, out) in zip((1, 2, 3), runs[:3], strict=True):
        assert f"sandloom-shuffle: shard {index}/3 ran " in out
        assert f"replay: --sandloom-shuffle=5 --sandloom-shard={index}/3" in out, out
        # the shard keeps the shuffled run's order of what it runs
        assert ids == [i for i in whole if i in ids]
        parts.append(ids)
    assert sorted(i for part in parts for i in part) == sorted(whole)
    files = [{i.split("::")[0] for i in part} for part in parts]
    assert all(files) and not (files[0] & files[1] or files[1] & files[2])
    # another seed deals the files differently
    others = [{i.split("::")[0] for i in ids} for ids, _ in runs[3:]]
    assert len({frozenset(f) for f in others}) > 1


@pytest.mark.subprocess_probe
def test_the_files_with_a_slow_test_come_first(tmp_path: Path) -> None:
    root = _project(tmp_path / "p")
    (root / "test_c.py").write_text(
        "import pytest\n\n" + _FILES["test_c.py"] + "@pytest.mark.slow\n"
        "def test_c_slow(): pass\n"
    )
    (root / "test_e.py").write_text(
        "import pytest\n\npytestmark = pytest.mark.slow\n\ndef test_e_0(): pass\n"
    )
    *seeded, (plain, _) = _collect_all(
        root, *([f"--sandloom-shuffle={seed}"] for seed in (1, 2, 3)), []
    )
    for seed, (ids, _) in zip((1, 2, 3), seeded, strict=True):
        files = list(dict.fromkeys(i.split("::")[0] for i in ids))
        assert set(files[:2]) == {"test_c.py", "test_e.py"}, (seed, files)
        assert len(ids) == 4 * 6 + 2  # nothing dropped or added
    # without a seed nothing moves
    assert next(i.split("::")[0] for i in plain) == "test_a.py"


@pytest.mark.subprocess_probe
def test_xdist_runs_the_files_in_the_seeded_order(tmp_path: Path) -> None:
    """xdist's default ``--loadscope-reorder`` hands the files of ``--dist
    loadfile`` out largest first, so a slow one-test file ran last. A seeded
    run hands them out in its own order: the slow file first."""
    pytest.importorskip("xdist")
    root = _project(tmp_path / "p")
    (root / "test_b.py").write_text(
        "".join(f"def test_b_{i}(): pass\n" for i in range(12))
    )
    (root / "test_e.py").write_text(
        "import pytest\n\n@pytest.mark.slow\ndef test_e_0(): pass\n"
    )
    (root / "conftest.py").write_text(
        "from pathlib import Path\n\n"
        "def pytest_runtest_logstart(nodeid, location):\n"
        "    with (Path(__file__).parent / 'ran.txt').open('a') as ran:\n"
        "        ran.write(nodeid.split('::')[0] + '\\n')\n"
    )
    seed = "--sandloom-shuffle=3"
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    with ThreadPoolExecutor(max_workers=1) as pool:
        collecting = pool.submit(_collect, root, seed)  # the seeded order
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-p",
                "xdist",
                "-p",
                "sandloom.core.testing.shuffle",
                "-n",
                "1",
                "--dist",
                "loadfile",
                "-q",
                seed,
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        collected, _ = collecting.result()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ran = list(dict.fromkeys((root / "ran.txt").read_text().split()))
    assert ran == list(dict.fromkeys(i.split("::")[0] for i in collected))
    assert ran[0] == "test_e.py"


@pytest.mark.subprocess_probe
@pytest.mark.parametrize(
    "args", [["--sandloom-shard=1/2"], ["--sandloom-shuffle=1", "--sandloom-shard=3/2"]]
)
def test_a_shard_needs_a_seed_and_a_valid_part(tmp_path: Path, args: list[str]) -> None:
    root = _project(tmp_path / "p")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:xdist",
            "-p",
            "sandloom.core.testing.shuffle",
            "--collect-only",
            "-q",
            *args,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "--sandloom-shard" in proc.stderr


def test_deal_balances_by_duration_with_count_tie_break() -> None:
    files = ["heavy.py", "mid.py", "u1.py", "u2.py", "u3.py", "u4.py"]
    durations = {
        "heavy.py": 30.0,
        "mid.py": 10.0,
        "u1.py": 0.0,
        "u2.py": 0.0,
        "u3.py": 0.0,
        "u4.py": 0.0,
    }
    tie_counts = {
        "heavy.py": 1,
        "mid.py": 1,
        "u1.py": 2,
        "u2.py": 2,
        "u3.py": 2,
        "u4.py": 2,
    }
    parts = shuffle._deal(files, durations, 2, tie_counts=tie_counts)
    # Timed files split heavy/mid across shards; untimed files balance by count
    # instead of dumping all zero-weight files onto the lowest-timed shard.
    assert "heavy.py" in parts[0] and "mid.py" in parts[1]
    assert len(parts[0]) == 3 and len(parts[1]) == 3
    assert parts[0] | parts[1] == set(files)
    assert not (parts[0] & parts[1])

    # Empty durations: tie-breaking by test count distributes evenly like fallback.
    zero = dict.fromkeys(files, 0.0)
    even = shuffle._deal(files, zero, 2, tie_counts=dict.fromkeys(files, 1))
    assert len(even[0]) == 3 and len(even[1]) == 3

    # Untimed tail never dumps onto the lowest-timed shard even with many files.
    tail = [f"t{i}.py" for i in range(60)]
    all_files = ["heavy.py", "mid.py", "small.py", *tail]
    weights = {
        "heavy.py": 150.0,
        "mid.py": 140.0,
        "small.py": 130.0,
        **dict.fromkeys(tail, 0.0),
    }
    counts = {"heavy.py": 10, "mid.py": 10, "small.py": 10, **dict.fromkeys(tail, 20)}
    three = shuffle._deal(all_files, weights, 3, tie_counts=counts)
    assert all(len(p) == 21 for p in three)


@pytest.mark.subprocess_probe
def test_durations_orders_longest_file_first_and_balances_shards(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path / "p")
    (root / "test_fast_many.py").write_text(
        "".join(f"def test_fast_{i}(): pass\n" for i in range(12))
    )
    (root / "test_slow_one.py").write_text("def test_slow_only(): pass\n")
    (root / "test_mid.py").write_text("def test_mid_0(): pass\n")
    durations_file = root / "durations.json"
    durations_file.write_text(
        json.dumps(
            {
                "./test_slow_one.py": 30.0,
                "test_mid.py": 12.0,
                "test_fast_many.py": 1.0,
                "test_a.py": 0.2,
                "test_b.py": 0.2,
                "test_c.py": 0.2,
                "test_d.py": 0.2,
            }
        )
    )
    (seeded, out_seeded), (plain, out_plain), (shard1, _), (shard2, _) = _collect_all(
        root,
        ["--sandloom-shuffle=5", f"--sandloom-durations={durations_file}"],
        [f"--sandloom-durations={durations_file}"],
        [
            "--sandloom-shuffle=5",
            f"--sandloom-durations={durations_file}",
            "--sandloom-shard=1/2",
        ],
        [
            "--sandloom-shuffle=5",
            f"--sandloom-durations={durations_file}",
            "--sandloom-shard=2/2",
        ],
    )
    for ids in (seeded, plain):
        files = list(dict.fromkeys(i.split("::")[0] for i in ids))
        assert files[:3] == ["test_slow_one.py", "test_mid.py", "test_fast_many.py"]
    assert f"--sandloom-durations={durations_file}" in out_seeded
    assert "durations (LPT)" in out_plain
    # Shards isolate the 30s one-test file on shard 1 and pack the rest on shard 2.
    s1_files = {i.split("::")[0] for i in shard1}
    s2_files = {i.split("::")[0] for i in shard2}
    assert s1_files == {"test_slow_one.py"}
    assert "test_mid.py" in s2_files and "test_fast_many.py" in s2_files
    assert not (s1_files & s2_files)
    assert sorted(shard1 + shard2) == sorted(seeded)


@pytest.mark.subprocess_probe
def test_xdist_respects_lpt_durations_order(tmp_path: Path) -> None:
    pytest.importorskip("xdist")
    root = _project(tmp_path / "p")
    (root / "test_b.py").write_text(
        "".join(f"def test_b_{i}(): pass\n" for i in range(12))
    )
    (root / "test_one_slow.py").write_text("def test_one(): pass\n")
    (root / "conftest.py").write_text(
        "from pathlib import Path\n\n"
        "def pytest_runtest_logstart(nodeid, location):\n"
        "    with (Path(__file__).parent / 'ran.txt').open('a') as ran:\n"
        "        ran.write(nodeid.split('::')[0] + '\\n')\n"
    )
    durations_file = root / "durations.json"
    durations_file.write_text(json.dumps({"test_one_slow.py": 45.0, "test_b.py": 0.5}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "xdist",
            "-p",
            "sandloom.core.testing.shuffle",
            "-n",
            "1",
            "--dist",
            "loadfile",
            "-q",
            "--sandloom-shuffle=3",
            f"--sandloom-durations={durations_file}",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ran = list(dict.fromkeys((root / "ran.txt").read_text().split()))
    assert ran[0] == "test_one_slow.py"


@pytest.mark.subprocess_probe
@pytest.mark.parametrize(
    "payload",
    ["not-json", "[]", '{"a.py": -1}', '{"a.py": true}', '{"a.py": "1.2"}'],
)
def test_invalid_durations_file_is_a_usage_error(tmp_path: Path, payload: str) -> None:
    root = _project(tmp_path / "p")
    bad = root / "bad.json"
    bad.write_text(payload)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:xdist",
            "-p",
            "sandloom.core.testing.shuffle",
            "--collect-only",
            "-q",
            f"--sandloom-durations={bad}",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "--sandloom-durations" in proc.stderr
