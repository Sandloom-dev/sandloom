"""pytest plugin: enforce the fast-test boundary (A2/A3) at runtime.

Fast tests must not wait on real time, spawn subprocesses, or open network
sockets. Agreement alone erodes; this opt-in plugin enforces the boundary by
blocking those calls during test setup, execution, and teardown and raising a
clear ``RuntimeError`` (:class:`FastGuardViolation`) naming what was blocked,
the offending test node ID, and where to move or mark the test.

Activation (default OFF so existing CI and real-infra runs are unaffected):

    pytest -p sandloom.core.testing.fast_guard --fast-guard
    SANDLOOM_FAST_GUARD=1 pytest -p sandloom.core.testing.fast_guard

Or run the separate fast command::

    sandloom test --fast

Blocked during test setup, call, and teardown:

* ``time.sleep(secs)`` and ``asyncio.sleep(delay)`` when ``seconds > 0``.
  Non-positive values are allowed because ``asyncio.sleep(0)`` is a
  cooperative single-turn event-loop yield (no timer or wall-clock wait) and
  ``time.sleep(0)`` yields the OS thread slice without sleeping on the clock
  (negative values still raise stdlib ``ValueError`` in ``time.sleep``).
* ``subprocess.Popen`` (covers ``subprocess.run``, ``call``, ``check_call``,
  and ``check_output``), ``os.system``, ``os.exec*``,
  ``asyncio.create_subprocess_exec``, and ``asyncio.create_subprocess_shell``.
* ``socket.create_connection``, ``socket.socket.connect``, and
  ``socket.socket.connect_ex``. POSIX ``asyncio`` event loops use
  ``socket.socketpair()`` (which does not call ``connect``), so all socket
  families — including ``AF_UNIX``, which can reach local PostgreSQL or Docker
  daemons — are blocked.

There is intentionally NO auto-bypass marker inside ``--fast-guard``. Tests
that legitimately need real time, subprocesses, or sockets belong outside the
fast run (for example marked ``@pytest.mark.subprocess_probe``,
``@pytest.mark.integration``, or ``@pytest.mark.slow`` and deselected by
``sandloom test --fast``).

Imports nothing from the framework (safe before the settings snapshot).
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from typing import Any

import pytest

#: Environment variable that enables the plugin when loaded.
ENV_VAR = "SANDLOOM_FAST_GUARD"

_ENABLED_KEY = pytest.StashKey[bool]()
_TRUTHY = frozenset({"1", "true", "yes"})
_EXEC_FUNCS = (
    "execl",
    "execle",
    "execlp",
    "execlpe",
    "execv",
    "execve",
    "execvp",
    "execvpe",
)

_HINT_SLEEP = (
    "use FakeClock / controlled time in fast tests, "
    "or mark with @pytest.mark.slow / @pytest.mark.integration"
)
_HINT_SUBPROCESS = (
    "move to the real-infra suite, or mark with "
    "@pytest.mark.subprocess_probe or @pytest.mark.integration"
)
_HINT_SOCKET = (
    "move to tests/integration/ or the real-infra suite, "
    "or mark with @pytest.mark.integration"
)

_LOCK = threading.Lock()
_ACTIVE_DEPTH = 0
_ACTIVE_NODE_ID = "<unknown>"
_ORIGINALS: dict[tuple[Any, str], Any] = {}


class FastGuardViolation(RuntimeError):
    """Raised when a guarded test performs real sleep, subprocess, or socket I/O."""


def _env_enabled() -> bool:
    return (os.environ.get(ENV_VAR) or "").strip().lower() in _TRUTHY


def _is_enabled(config: pytest.Config) -> bool:
    if _ENABLED_KEY in config.stash:
        return config.stash[_ENABLED_KEY]
    enabled = bool(config.getoption("fast_guard", False)) or _env_enabled()
    config.stash[_ENABLED_KEY] = enabled
    return enabled


def _format_value(value: Any, *, limit: int = 100) -> str:
    text = repr(value)
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _format_message(what: str, nodeid: str, hint: str) -> str:
    return (
        f"sandloom fast-guard blocked {what} in {nodeid}. "
        "Fast tests must not wait on real time, spawn subprocesses, or open "
        f"sockets (A2/A3). To fix: {hint}."
    )


def _block(what: str, hint: str) -> None:
    raise FastGuardViolation(_format_message(what, _ACTIVE_NODE_ID, hint))


def _is_positive_delay(seconds: Any) -> bool:
    try:
        return bool(seconds > 0)
    except TypeError:
        return False


def _make_exec_blocker(name: str) -> Callable[..., Any]:
    def _blocked_exec(*args: Any, **kwargs: Any) -> Any:
        target = _format_value(args[0]) if args else ""
        _block(f"os.{name}({target})", _HINT_SUBPROCESS)

    return _blocked_exec


def _sleep_patches() -> list[tuple[Any, str, Any]]:
    orig_time_sleep = time.sleep
    orig_asyncio_sleep = asyncio.sleep

    def _blocked_time_sleep(secs: float) -> None:
        if _is_positive_delay(secs):
            _block(f"time.sleep({secs!r})", _HINT_SLEEP)
        orig_time_sleep(secs)

    def _blocked_asyncio_sleep(delay: float, result: Any = None) -> Any:
        if _is_positive_delay(delay):
            _block(f"asyncio.sleep({delay!r})", _HINT_SLEEP)
        return orig_asyncio_sleep(delay, result=result)

    return [
        (time, "sleep", _blocked_time_sleep),
        (asyncio, "sleep", _blocked_asyncio_sleep),
    ]


def _subprocess_patches() -> list[tuple[Any, str, Any]]:
    def _blocked_popen(args: Any, *rest: Any, **kwargs: Any) -> Any:
        _block(f"subprocess.Popen({_format_value(args)})", _HINT_SUBPROCESS)

    def _blocked_system(command: Any) -> int:
        _block(f"os.system({_format_value(command)})", _HINT_SUBPROCESS)
        return 0  # unreachable; keeps mypy strict

    def _blocked_create_subprocess_exec(program: Any, *args: Any, **kwargs: Any) -> Any:
        _block(
            f"asyncio.create_subprocess_exec({_format_value(program)})",
            _HINT_SUBPROCESS,
        )

    def _blocked_create_subprocess_shell(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        _block(
            f"asyncio.create_subprocess_shell({_format_value(cmd)})",
            _HINT_SUBPROCESS,
        )

    patches: list[tuple[Any, str, Any]] = [
        (subprocess, "Popen", _blocked_popen),
        (os, "system", _blocked_system),
        (asyncio, "create_subprocess_exec", _blocked_create_subprocess_exec),
        (asyncio, "create_subprocess_shell", _blocked_create_subprocess_shell),
    ]
    patches.extend(
        (os, name, _make_exec_blocker(name))
        for name in _EXEC_FUNCS
        if hasattr(os, name)
    )
    return patches


def _socket_patches() -> list[tuple[Any, str, Any]]:
    def _blocked_connect(self: socket.socket, address: Any) -> Any:
        _block(f"socket.socket.connect({_format_value(address)})", _HINT_SOCKET)

    def _blocked_connect_ex(self: socket.socket, address: Any) -> int:
        _block(f"socket.socket.connect_ex({_format_value(address)})", _HINT_SOCKET)
        return 0  # unreachable; keeps mypy strict

    def _blocked_create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        _block(f"socket.create_connection({_format_value(address)})", _HINT_SOCKET)

    return [
        (socket.socket, "connect", _blocked_connect),
        (socket.socket, "connect_ex", _blocked_connect_ex),
        (socket, "create_connection", _blocked_create_connection),
    ]


def _build_patches() -> list[tuple[Any, str, Any]]:
    return [*_sleep_patches(), *_subprocess_patches(), *_socket_patches()]


def _enter_guard(nodeid: str) -> str:
    global _ACTIVE_DEPTH, _ACTIVE_NODE_ID
    with _LOCK:
        previous = _ACTIVE_NODE_ID
        _ACTIVE_NODE_ID = nodeid
        if _ACTIVE_DEPTH == 0:
            for target, attr, replacement in _build_patches():
                _ORIGINALS[(target, attr)] = getattr(target, attr)
                setattr(target, attr, replacement)
        _ACTIVE_DEPTH += 1
        return previous


def _exit_guard(previous_nodeid: str) -> None:
    global _ACTIVE_DEPTH, _ACTIVE_NODE_ID
    with _LOCK:
        _ACTIVE_DEPTH -= 1
        _ACTIVE_NODE_ID = previous_nodeid
        if _ACTIVE_DEPTH == 0:
            for (target, attr), original in _ORIGINALS.items():
                setattr(target, attr, original)
            _ORIGINALS.clear()


def _guarded(item: pytest.Item) -> Generator[None, None, None]:
    if not _is_enabled(item.config):
        yield
        return
    previous = _enter_guard(item.nodeid)
    try:
        yield
    finally:
        _exit_guard(previous)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.getgroup("sandloom").addoption(
        "--fast-guard",
        action="store_true",
        default=False,
        help=(
            "block real sleep (> 0s), subprocess launches, and socket "
            f"connections during test execution (also enabled by {ENV_VAR}=1)"
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    _is_enabled(config)


def pytest_report_header(config: pytest.Config) -> str | None:
    return "sandloom-fast-guard: active" if _is_enabled(config) else None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item: pytest.Item) -> Generator[None, None, None]:
    yield from _guarded(item)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None, None, None]:
    yield from _guarded(item)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, None, None]:
    yield from _guarded(item)


__all__ = [
    "ENV_VAR",
    "FastGuardViolation",
    "pytest_addoption",
    "pytest_configure",
    "pytest_report_header",
    "pytest_runtest_call",
    "pytest_runtest_setup",
    "pytest_runtest_teardown",
]
