"""pytest plugin: run the collected tests in a seeded random order.

Every test must pass alone, in any order, serial or parallel. A parallel run
with a fixed distribution hides a test that only passes because an earlier
one left a registry, a cache or a row behind; a shuffled serial run finds it.

    pytest -p sandloom.core.testing.shuffle --sandloom-shuffle=random     # a fresh seed
    pytest -p sandloom.core.testing.shuffle --sandloom-shuffle=1234       # replay a
    seed

The order is shuffled in two levels: the test files, then the tests inside
each file (a file's module-scoped fixtures are still set up once). The seed
is printed in the report header and again in the terminal summary, so a
failure replays with ``--sandloom-shuffle=<seed>``. Without the option the plugin
changes nothing.

A file holding a test marked ``slow`` comes first (the slow files in their
seeded order, then the others in theirs). Under pytest-xdist a run lasts at
least as long as its longest file, and a long file handed out last makes it
that much longer. With a seed the plugin also turns off xdist's
``--loadscope-reorder``, which would otherwise hand out the files of
``--dist loadfile`` by test count, largest first, so a slow one-test file
always started last and the seeded file order was lost.

``--sandloom-shard=K/N`` (with a seed) keeps the K-th of N parts of the
shuffled run: whole files, dealt in the seeded order to the part with the
fewest tests so far. The N parts of one seed are disjoint and together
are the whole selection; another seed deals the files differently, so two
files that never meet in one process under one seed meet under others.

``--sandloom-durations=<json>`` accepts a ``{path: seconds}`` mapping so
files are ordered longest-processing-time-first (LPT) for xdist and
``--sandloom-shard`` balances shards by duration instead of test count alone
(falling back to test count for ties or when no durations file is given).

Imports nothing from the framework: it only reorders the collected items.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

_SEED_KEY = pytest.StashKey[int]()
_DURATIONS_KEY = pytest.StashKey[dict[str, float] | None]()
_SHARD_KEY = pytest.StashKey[tuple[int, int, int, int]]()
#: A file with a test marked this way is handed out first (see above).
SLOW_MARKER = "slow"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("sandloom").addoption(
        "--sandloom-shuffle",
        action="store",
        default=None,
        metavar="SEED",
        help=(
            "run the tests in a seeded random order (files, then the tests "
            "inside each file); SEED is an integer, or 'random' for a fresh one"
        ),
    )
    parser.getgroup("sandloom").addoption(
        "--sandloom-shard",
        action="store",
        default=None,
        metavar="K/N",
        help=(
            "with --sandloom-shuffle: run only the K-th of N disjoint parts "
            "(whole files, balanced by test count) of the shuffled run"
        ),
    )
    parser.getgroup("sandloom").addoption(
        "--sandloom-durations",
        action="store",
        default=None,
        metavar="PATH",
        help=(
            "optional JSON file mapping test file paths to durations in "
            "seconds; enables longest-processing-time-first (LPT) ordering "
            "for xdist and duration-balanced sharding"
        ),
    )


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/").removeprefix("./")


def _load_durations(raw: str) -> dict[str, float]:
    path = Path(raw)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise pytest.UsageError(
            f"--sandloom-durations={raw}: could not read JSON ({exc})"
        ) from None
    if not isinstance(data, dict):
        raise pytest.UsageError(
            f"--sandloom-durations={raw}: expected a JSON object mapping "
            "path to seconds"
        )
    parsed: dict[str, float] = {}
    for key, value in data.items():
        if (
            not isinstance(key, str)
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise pytest.UsageError(
                f"--sandloom-durations={raw}: invalid entry {key!r}: {value!r} "
                "(expected string path -> non-negative finite number)"
            )
        parsed[_normalize_path(key)] = float(value)
    return parsed


def _durations(config: pytest.Config) -> dict[str, float] | None:
    if _DURATIONS_KEY in config.stash:
        return config.stash[_DURATIONS_KEY]
    worker_input = getattr(config, "workerinput", None)
    if worker_input is not None and "sandloom_durations" in worker_input:
        loaded: dict[str, float] | None = {
            _normalize_path(k): float(v)
            for k, v in worker_input["sandloom_durations"].items()
        }
        config.stash[_DURATIONS_KEY] = loaded
        return loaded
    raw = config.getoption("sandloom_durations", None)
    loaded = None if raw is None else _load_durations(str(raw))
    config.stash[_DURATIONS_KEY] = loaded
    return loaded


def _shard(config: pytest.Config) -> tuple[int, int] | None:
    raw = config.getoption("sandloom_shard", None)
    if raw is None:
        return None
    try:
        index, total = (int(part) for part in str(raw).split("/"))
    except ValueError:
        index = total = 0
    if not 1 <= index <= total:
        raise pytest.UsageError(
            f"--sandloom-shard={raw}: expected K/N with 1 <= K <= N"
        )
    if config.getoption("sandloom_shuffle", None) is None:
        raise pytest.UsageError("--sandloom-shard needs --sandloom-shuffle=<seed>")
    return index, total


def _seed(config: pytest.Config) -> int | None:
    if _SEED_KEY in config.stash:
        return config.stash[_SEED_KEY]
    raw = config.getoption("sandloom_shuffle", None)
    if raw is None:
        return None
    seed = random.SystemRandom().randrange(1, 10**8) if raw == "random" else int(raw)
    # xdist: every worker must collect the SAME order (the controller compares
    # the collections), so the controller's seed is handed to the workers.
    worker_input = getattr(config, "workerinput", None)
    if worker_input is not None and "sandloom_shuffle_seed" in worker_input:
        seed = int(worker_input["sandloom_shuffle_seed"])
    config.stash[_SEED_KEY] = seed
    return seed


def pytest_configure(config: pytest.Config) -> None:
    if config.pluginmanager.hasplugin("xdist"):
        config.pluginmanager.register(_XdistHooks(), "sandloom-shuffle-xdist")
    _shard(config)
    seed = _seed(config)
    durations = _durations(config)
    if (seed is not None or durations is not None) and hasattr(
        config.option, "loadscopereorder"
    ):
        # The controller hands out the files in the seeded / LPT order (see above).
        config.option.loadscopereorder = False


class _XdistHooks:
    """Registered only when xdist is installed (its hook would be unknown)."""

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: Any) -> None:
        seed = _seed(node.config)
        if seed is not None:
            node.workerinput["sandloom_shuffle_seed"] = seed
        durations = _durations(node.config)
        if durations is not None:
            node.workerinput["sandloom_durations"] = durations


def pytest_report_header(config: pytest.Config) -> str | None:
    seed = _seed(config)
    durations = _durations(config)
    if seed is None and durations is None:
        return None
    parts: list[str] = []
    if seed is not None:
        parts.append(f"seed {seed}")
    if durations is not None:
        parts.append("durations (LPT)")
    shard = _shard(config)
    if shard is not None:
        parts.append(f"shard {shard[0]}/{shard[1]}")
    return "sandloom-shuffle: " + ", ".join(parts)


def _order_files(
    by_file: Mapping[str, list[pytest.Item]],
    *,
    seed: int | None,
    durations: Mapping[str, float] | None,
) -> tuple[list[str], dict[str, float] | None]:
    slow = {
        name
        for name, tests in by_file.items()
        if any(t.get_closest_marker(SLOW_MARKER) is not None for t in tests)
    }
    if durations is not None:
        weights = {name: durations.get(_normalize_path(name), 0.0) for name in by_file}
        if seed is not None:
            return (
                sorted(
                    by_file, key=lambda n: (-weights[n], n not in slow, _rank(seed, n))
                ),
                weights,
            )
        original_order = {name: idx for idx, name in enumerate(by_file)}
        return (
            sorted(
                by_file, key=lambda n: (-weights[n], n not in slow, original_order[n])
            ),
            weights,
        )
    if seed is not None:
        return sorted(by_file, key=lambda n: (n not in slow, _rank(seed, n))), None
    return list(by_file), None


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    seed = _seed(config)
    durations = _durations(config)
    if seed is None and durations is None:
        return
    by_file: dict[str, list[pytest.Item]] = defaultdict(list)
    for item in items:
        by_file[item.nodeid.split("::", 1)[0]].append(item)
    files, weights = _order_files(by_file, seed=seed, durations=durations)
    shard = _shard(config)
    if shard is not None:
        index, total = shard
        counts = {name: len(by_file[name]) for name in files}
        if weights is not None:
            kept = _deal(files, weights, total, tie_counts=counts)[index - 1]
        else:
            kept = _deal(files, counts, total)[index - 1]
        dropped = [i for name in files if name not in kept for i in by_file[name]]
        if dropped:
            config.hook.pytest_deselected(items=dropped)
        config.stash[_SHARD_KEY] = (
            len(kept),
            len(files),
            len(items) - len(dropped),
            len(items),
        )
        files = [name for name in files if name in kept]
    reordered: list[pytest.Item] = []
    for name in files:
        if seed is not None:
            reordered.extend(sorted(by_file[name], key=lambda i: _rank(seed, i.nodeid)))
        else:
            reordered.extend(by_file[name])
    items[:] = reordered


def _deal(
    files: list[str],
    sizes: Mapping[str, int | float],
    total: int,
    *,
    tie_counts: Mapping[str, int] | None = None,
) -> list[set[str]]:
    """Deal ``files`` (already in their seeded / LPT order) to ``total`` parts.

    Files with positive weight are dealt first to the part with the smallest
    load so far (LPT bin-packing). Zero-weight (untimed) files are dealt in a
    second pass to the part with the fewest tests (or files when
    ``tie_counts`` is omitted), then smallest load, so an untimed tail never
    piles onto whichever single shard had the lowest timed sum.
    """
    parts: list[set[str]] = [set() for _ in range(total)]
    loads = [0.0] * total
    counts = [0] * total
    untimed: list[str] = []
    for name in files:
        weight = float(sizes[name])
        if weight == 0.0:
            untimed.append(name)
            continue
        if tie_counts is None:
            smallest = min(range(total), key=lambda i: (loads[i], i))
        else:
            smallest = min(range(total), key=lambda i: (loads[i], counts[i], i))
            counts[smallest] += tie_counts[name]
        parts[smallest].add(name)
        loads[smallest] += weight
    for name in untimed:
        smallest = min(range(total), key=lambda i: (counts[i], loads[i], i))
        parts[smallest].add(name)
        counts[smallest] += 1 if tie_counts is None else tie_counts[name]
    return parts


def _rank(seed: int, name: str) -> bytes:
    """A seeded sort key: the order of two names depends only on the seed and
    the names, so a replay with the same seed is the same order even on a
    host that collected the tests in a different order."""
    return hashlib.blake2b(f"{seed}:{name}".encode(), digest_size=8).digest()


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    seed = _seed(config)
    durations_raw = config.getoption("sandloom_durations", None)
    if seed is None:
        if durations_raw is not None:
            terminalreporter.write_line("sandloom-shuffle: durations (LPT)")
        return
    shard = _shard(config)
    replay = f"--sandloom-shuffle={seed}"
    if durations_raw is not None:
        replay += f" --sandloom-durations={durations_raw}"
    if shard is not None:
        replay += f" --sandloom-shard={shard[0]}/{shard[1]}"
        if _SHARD_KEY in config.stash:
            files, all_files, tests, all_tests = config.stash[_SHARD_KEY]
            terminalreporter.write_line(
                f"sandloom-shuffle: shard {shard[0]}/{shard[1]} ran {files} of "
                f"{all_files} files, {tests} of {all_tests} tests"
            )
    terminalreporter.write_line(f"sandloom-shuffle: seed {seed} (replay: {replay})")
