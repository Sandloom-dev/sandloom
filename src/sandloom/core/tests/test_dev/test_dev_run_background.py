"""``sandloom dev run`` beside its worker and beat: the processes it starts, their
prefixed output, an early exit, and that nothing outlives the run, not even a run
that is killed (the next one stops what it left).

The app server is a stand-in (a fake child) and the worker and the beat are real
short Python processes, so what is proved about the stop is proved on real pids:
each test ends with them reaped and with the status the stop gave them."""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from sandloom.core.cli.dev import commands, process
from sandloom.core.cli.dev import context as dev_context
from sandloom.core.cli.dev.identity import Identity

#: A worker stand-in: reports what it was started with, then runs until stopped.
_WORKER = (
    "import os, time\n"
    "print('probe=' + os.environ.get('DEV_RUN_PROBE', 'missing'), "
    "'cwd=' + os.getcwd(), "
    "'unbuffered=' + os.environ.get('PYTHONUNBUFFERED', ''), flush=True)\n"
    "print('second line', flush=True)\n"
    "time.sleep(300)\n"
)
#: A beat stand-in: writes to stderr (the relay merges it with stdout).
_BEAT = (
    "import sys, time\nprint('tick', file=sys.stderr, flush=True)\ntime.sleep(300)\n"
)
_EARLY_EXIT = "import sys\nprint('boom', flush=True)\nsys.exit(3)\n"


def _stand_ins() -> dict[str, list[str]]:
    return {
        "worker": [sys.executable, "-c", _WORKER],
        "beat": [sys.executable, "-c", _BEAT],
    }


def _eventually(check: Callable[[], object], what: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def _dead_pid() -> int:
    """The pid of a process that ran and was reaped."""
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    return done.pid


class _Web:
    """The app server child: its first ``wait`` returns once ``until`` holds or
    it was sent a signal (raising ``KeyboardInterrupt`` first when ``interrupt``,
    as Ctrl-C does); a later ``wait`` returns at once, as after a stop. ``pid``:
    what the run marker records for it (a test that reads the marker gives a
    dead one)."""

    def __init__(
        self, until: Callable[[], object], *, interrupt: bool = False, pid: int = 0
    ) -> None:
        self._until = until
        self._interrupt = interrupt
        self.pid = pid
        self.signals: list[int] = []
        self.waits = 0

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if self.waits == 1:
            _eventually(lambda: self._until() or self.signals, "the app to stop")
            if self._interrupt:
                raise KeyboardInterrupt
        return 0

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)

    def kill(self) -> None:  # pragma: no cover - only a stop that hangs
        raise AssertionError("the app server was killed")


@pytest.fixture
def ctx(tmp_path: Path) -> commands.Context:
    identity = Identity(
        repository=tmp_path,
        state_dir=tmp_path / "state",
        checkout=tmp_path,
        root=tmp_path,
        main=True,
        app="shop",
        machine="m",
        git=False,
    )
    return commands.Context(
        identity=identity, environ={}, out=io.StringIO(), err=io.StringIO()
    )


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[subprocess.Popen[bytes]]]:
    """The background processes ``dev run`` started, in order; whatever a failing
    test leaves running is killed."""
    real = process.spawn_piped
    started: list[subprocess.Popen[bytes]] = []

    def record(
        argv: list[str], *, env: dict[str, str], cwd: Path
    ) -> subprocess.Popen[bytes]:
        child = real(argv, env=env, cwd=cwd)
        started.append(child)
        return child

    monkeypatch.setattr(process, "spawn_piped", record)
    yield started
    for child in started:
        if child.poll() is None:
            child.kill()
            child.wait()


def _out(ctx: commands.Context) -> str:
    assert isinstance(ctx.out, io.StringIO)
    return ctx.out.getvalue()


def _err(ctx: commands.Context) -> str:
    assert isinstance(ctx.err, io.StringIO)
    return ctx.err.getvalue()


def _both_ready(ctx: commands.Context) -> bool:
    out = _out(ctx)
    return "worker | second line" in out and "beat | tick" in out


def _terminated(children: list[subprocess.Popen[bytes]]) -> list[int | None]:
    """How each child ended: ``-SIGTERM`` is the graceful stop."""
    return [child.poll() for child in children]


def test_the_app_exiting_stops_the_worker_and_the_beat_and_their_output_is_prefixed(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web = _Web(lambda: _both_ready(ctx))
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    env = {**os.environ, "DEV_RUN_PROBE": "from-the-web-env"}
    assert commands._serve(ctx, ["uvicorn"], env, background=_stand_ins()) == 0
    lines = _out(ctx).splitlines()
    worker = [line for line in lines if line.startswith("worker | ")]
    # both streams reach the terminal, each line behind its process's name
    assert "beat | tick" in lines
    assert worker[1] == "worker | second line"
    # the same environment and working directory as the web process
    assert "probe=from-the-web-env" in worker[0]
    child_cwd = worker[0].split("cwd=")[1].split(" unbuffered=")[0]
    assert Path(child_cwd).resolve() == ctx.root.resolve()
    # unbuffered, or a print of the worker would wait in the pipe
    assert worker[0].endswith("unbuffered=1")
    # no orphan: both are reaped, by the graceful stop, and nothing was reported
    assert len(spawned) == 2
    assert _terminated(spawned) == [-signal.SIGTERM, -signal.SIGTERM]
    assert _err(ctx) == ""


def test_ctrl_c_stops_the_app_the_worker_and_the_beat(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web = _Web(lambda: _both_ready(ctx), interrupt=True)
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    assert commands._serve(ctx, ["uvicorn"], {}, background=_stand_ins()) == 0
    assert web.signals == [signal.SIGINT]
    assert len(spawned) == 2
    assert _terminated(spawned) == [-signal.SIGTERM, -signal.SIGTERM]
    assert _err(ctx) == ""  # a stop is not an early death


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_sigterm_and_a_hang_up_stop_the_app_the_worker_and_the_beat(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    """A closing terminal sends SIGHUP: it stops everything like SIGTERM, with
    the app server asked in the same way (SIGTERM, its own clean shutdown)."""
    web = _Web(lambda: False)
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)

    def idle(_signum: int, _frame: object) -> None:
        return None

    # The test's own handler, so that a `_serve` that installs none leaves a
    # failing test and not a pytest process that the signal ended.
    before = signal.signal(signum, idle)

    def signal_dev_run() -> None:
        # only once the background processes run: `_serve` installed its handler
        _eventually(lambda: _both_ready(ctx), "the worker and the beat")
        os.kill(os.getpid(), signum)

    sender = threading.Thread(target=signal_dev_run, daemon=True)
    try:
        sender.start()
        assert commands._serve(ctx, ["uvicorn"], {}, background=_stand_ins()) == 0
        assert signal.getsignal(signum) is idle  # the handler it replaced is back
    finally:
        # the sender is done before the handler is restored: a signal it sent
        # late would reach the restored (default) handler and end pytest
        sender.join(timeout=30)
        signal.signal(signum, before)
    assert web.signals == [signal.SIGTERM]  # forwarded to the app server
    assert len(spawned) == 2
    assert _terminated(spawned) == [-signal.SIGTERM, -signal.SIGTERM]
    assert _err(ctx) == ""


def test_a_background_process_that_exits_early_is_reported_and_the_app_keeps_running(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def reported() -> bool:
        if "exited with status" not in _err(ctx):
            return False
        # at the moment the report is out: the beat runs, the app was not signalled
        seen["beat_running"] = spawned[1].poll() is None
        seen["app_signals"] = list(web.signals)
        return True

    web = _Web(reported)
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    background = {
        "worker": [sys.executable, "-c", _EARLY_EXIT],
        "beat": [sys.executable, "-c", _BEAT],
    }
    assert commands._serve(ctx, ["uvicorn"], {}, background=background) == 0
    report = [line for line in _err(ctx).splitlines() if "exited with status" in line]
    assert len(report) == 1
    assert report[0].startswith("warning: worker exited with status 3;")
    assert "uv run sandloom worker" in report[0]
    assert "worker | boom" in _out(ctx).splitlines()  # its last words are on screen
    assert seen == {"beat_running": True, "app_signals": []}
    assert _terminated(spawned)[1] == -signal.SIGTERM  # the beat stopped with the run
    assert "beat exited" not in _err(ctx)


def test_a_background_process_that_cannot_start_is_reported_and_the_other_runs(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web = _Web(lambda: "beat | tick" in _out(ctx))
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    background = {
        "worker": [str(ctx.root / "no-such-interpreter"), "-c", "pass"],
        "beat": [sys.executable, "-c", _BEAT],
    }
    announced: list[list[str]] = []
    assert (
        commands._serve(
            ctx,
            ["uvicorn"],
            {},
            background=background,
            announce=lambda names: announced.append(list(names)),
        )
        == 0
    )
    report = _err(ctx).splitlines()
    assert len(report) == 1
    assert report[0].startswith("warning: worker did not start: ")
    assert len(spawned) == 1  # the beat
    # said after the start, of the process that did start
    assert announced == [["beat"]]
    assert _terminated(spawned) == [-signal.SIGTERM]


def test_a_failure_other_than_the_system_refusing_stops_the_app_and_the_started_ones(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only an ``OSError`` is reported and survived: anything else is ours, it
    raises, and neither the app server nor the worker already started stays."""
    web = _Web(lambda: True)
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    recording = process.spawn_piped

    def refuse_the_beat(
        argv: list[str], *, env: dict[str, str], cwd: Path
    ) -> subprocess.Popen[bytes]:
        if "refuse" in argv:
            raise ValueError("not an OSError")
        return recording(argv, env=env, cwd=cwd)

    monkeypatch.setattr(process, "spawn_piped", refuse_the_beat)
    background = {
        "worker": [sys.executable, "-c", _WORKER],
        "beat": [sys.executable, "-c", _BEAT, "refuse"],
    }
    with pytest.raises(ValueError, match="not an OSError"):
        commands._serve(ctx, ["uvicorn"], {}, background=background)
    assert web.signals == [signal.SIGINT]
    assert len(spawned) == 1  # the worker
    assert _terminated(spawned) == [-signal.SIGTERM]
    assert _err(ctx) == ""


def test_without_background_processes_only_the_app_runs(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web = _Web(lambda: True)
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    assert commands._serve(ctx, ["uvicorn"], {}) == 0
    assert commands._serve(ctx, ["uvicorn"], {}, background={}) == 0
    assert spawned == []
    assert _out(ctx) == "" and _err(ctx) == ""


def test_a_process_that_ignores_sigterm_is_killed_after_the_grace(
    tmp_path: Path,
) -> None:
    out = io.StringIO()
    deaths: list[tuple[str, int]] = []
    stubborn = (
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('ready', flush=True)\n"
        "time.sleep(300)\n"
    )
    background = process.Background(
        "worker",
        [sys.executable, "-c", stubborn],
        env=os.environ,
        cwd=tmp_path,
        out=out,
        lock=threading.Lock(),
        died=lambda name, code: deaths.append((name, code)),
    )
    try:
        _eventually(lambda: "worker | ready" in out.getvalue(), "the handler")
        # in a thread: a stop that never kills would wait for this process for ever
        stopper = threading.Thread(
            target=process.stop_all, args=([background],), kwargs={"grace": 0.5}
        )
        stopper.daemon = True
        stopper.start()
        stopper.join(timeout=15)
        assert not stopper.is_alive(), (
            "stop_all waits for a process that ignores SIGTERM"
        )
        assert background.child.returncode == -signal.SIGKILL
    finally:
        if background.child.poll() is None:
            background.child.kill()
            background.child.wait()
    assert deaths == []  # a kill after the grace is still a stop, not a death


def _background(
    tmp_path: Path,
    script: str,
    *,
    out: io.StringIO | None = None,
    died: Callable[[str, int], None] = lambda name, code: None,
) -> process.Background:
    return process.Background(
        "worker",
        [sys.executable, "-c", script],
        env=os.environ,
        cwd=tmp_path,
        out=out if out is not None else io.StringIO(),
        lock=threading.Lock(),
        died=died,
    )


_STUBBORN = (
    "import signal, time\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('ready', flush=True)\n"
    "time.sleep(300)\n"
)


def test_a_background_process_has_a_session_of_its_own_and_the_app_does_not(
    tmp_path: Path,
) -> None:
    """A terminal's hang-up reaches the app server's process group, never a
    worker (Celery turns a hang-up with piped output into a restart whose new
    image would outlive `dev run`): `dev run` gets it and stops the worker."""
    background = _background(tmp_path, _BEAT)
    app = process.spawn(
        [sys.executable, "-c", "import time; time.sleep(300)"],
        cwd=tmp_path,
        env=os.environ,
    )
    try:
        pid = background.child.pid
        assert os.getsid(pid) == pid != os.getsid(0)
        assert os.getsid(app.pid) == os.getsid(0)
    finally:
        app.kill()
        app.wait()
        process.stop_all([background])


def test_a_keyboard_interrupt_while_waiting_for_a_process_kills_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second Ctrl-C during the grace is no more waiting: the process that
    ignores SIGTERM is killed at once, not after the whole grace."""
    out = io.StringIO()
    background = _background(tmp_path, _STUBBORN, out=out)
    real_wait = background.child.wait
    calls: list[float | None] = []

    def interrupted(timeout: float | None = None) -> int:
        calls.append(timeout)
        if len(calls) == 1:
            raise KeyboardInterrupt
        return real_wait(timeout)

    try:
        _eventually(lambda: "worker | ready" in out.getvalue(), "the handler")
        monkeypatch.setattr(background.child, "wait", interrupted)
        background.terminate()
        started = time.monotonic()
        try:
            background.finish(started + 120.0)
        except KeyboardInterrupt:  # not pytest's own: it would end the session
            pytest.fail("finish let a second Ctrl-C through")
        assert time.monotonic() - started < 60.0
        assert background.child.returncode == -signal.SIGKILL
    finally:
        if background.child.poll() is None:
            background.child.kill()
            background.child.wait()


class _Hanging:
    """An app server that does not stop: its ``wait`` blocks until killed or
    the timeout it is given runs out (the first ``wait`` is Ctrl-C)."""

    pid = 0

    def __init__(self, until: Callable[[], object]) -> None:
        self._until = until
        self._killed = threading.Event()
        self.signals: list[int] = []
        self.waits = 0
        self.interrupted_at = 0.0
        self.wait_timeouts: list[float | None] = []

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if self.waits == 1:
            _eventually(self._until, "the worker")
            self.interrupted_at = time.monotonic()
            raise KeyboardInterrupt
        self.wait_timeouts.append(timeout)
        if self._killed.wait(timeout=timeout or 0.0):
            return -signal.SIGKILL
        raise subprocess.TimeoutExpired("uvicorn", timeout or 0.0)

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)

    def kill(self) -> None:
        self._killed.set()


def test_ctrl_c_gives_the_app_and_the_background_processes_one_grace_between_them(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The app server that ignores the interrupt and a worker that ignores
    SIGTERM wait out one grace period together, not one after the other."""
    grace = 1.5
    monkeypatch.setattr(process, "STOP_GRACE_SECONDS", grace)
    web = _Hanging(lambda: "worker | ready" in _out(ctx))
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    deadlines: list[float | None] = []
    real_stop_all = process.stop_all

    def spy_stop_all(
        background: list[process.Background],
        *,
        grace: float = process.STOP_GRACE_SECONDS,
        deadline: float | None = None,
    ) -> None:
        deadlines.append(deadline)
        real_stop_all(background, grace=grace, deadline=deadline)

    monkeypatch.setattr(process, "stop_all", spy_stop_all)
    background = {"worker": [sys.executable, "-c", _STUBBORN]}
    assert commands._serve(ctx, ["uvicorn"], {}, background=background) == 0
    elapsed = time.monotonic() - web.interrupted_at
    assert web._killed.is_set() and web.signals == [signal.SIGINT]
    assert _terminated(spawned) == [-signal.SIGKILL]
    # one shared deadline for both the app server and the background worker
    assert deadlines and deadlines[0] is not None
    assert web.wait_timeouts and web.wait_timeouts[0] is not None
    assert 0 < web.wait_timeouts[0] <= grace
    assert deadlines[0] <= web.interrupted_at + grace + 0.5
    assert grace <= elapsed < 1.9 * grace, elapsed


class _InterruptedTwice(_Hanging):
    """An app server whose stop is interrupted too: the stop's own ``wait`` is
    a second Ctrl-C."""

    def wait(self, timeout: float | None = None) -> int:
        self.waits += 1
        if self.waits == 1:
            raise KeyboardInterrupt
        return -signal.SIGKILL if self._killed.is_set() else self._second_ctrl_c()

    def _second_ctrl_c(self) -> int:
        raise KeyboardInterrupt


def test_the_app_server_that_is_interrupted_while_it_is_stopped_is_killed() -> None:
    web = _InterruptedTwice(lambda: True)
    with pytest.raises(KeyboardInterrupt):
        web.wait()  # the run's own wait, as in `_serve`
    try:
        commands._stop_app(web, time.monotonic() + 60)  # type: ignore[arg-type]
    except KeyboardInterrupt:  # not pytest's own: it would end the session
        pytest.fail("the stop let a second Ctrl-C through")
    assert web._killed.is_set() and web.signals == [signal.SIGINT]


def test_stop_all_waits_until_the_deadline_it_is_given_and_no_longer(
    tmp_path: Path,
) -> None:
    outs = [io.StringIO(), io.StringIO()]
    stubborn = [_background(tmp_path, _STUBBORN, out=out) for out in outs]
    try:
        for out in outs:
            _eventually(
                lambda out=out: "worker | ready" in out.getvalue(), "the handler"
            )
        # an overdue deadline: both are killed with no waiting, whatever the grace
        stopper = threading.Thread(
            target=process.stop_all,
            args=(stubborn,),
            kwargs={"grace": 120.0, "deadline": time.monotonic() - 1.0},
            daemon=True,
        )
        stopper.start()
        stopper.join(timeout=30)
        assert not stopper.is_alive(), "stop_all ignored the deadline it was given"
        assert [each.child.returncode for each in stubborn] == [
            -signal.SIGKILL,
            -signal.SIGKILL,
        ]
    finally:
        for each in stubborn:
            if each.child.poll() is None:
                each.child.kill()
                each.child.wait()


class _Writes(io.StringIO):
    """An output that refuses some lines: ``fail`` raises for a line that holds
    the text it is mapped to."""

    def __init__(self, fail: dict[str, BaseException]) -> None:
        super().__init__()
        self._fail = fail

    def write(self, text: str) -> int:
        for marker, error in self._fail.items():
            if marker in text:
                raise error
        return super().write(text)


_FOUR_LINES = (
    "import time\n"
    "for word in ('bad-one', 'bad-two', 'good-one', 'good-two'):\n"
    "    print(word, flush=True)\n"
    "time.sleep(300)\n"
)


def test_an_output_that_refuses_a_line_does_not_stop_the_relay(
    tmp_path: Path,
) -> None:
    """A terminal that went away (`OSError`) or cannot encode a line
    (`UnicodeError`) loses that line only: the pipe is still read, or the worker
    would block once it filled."""
    out = _Writes(
        {
            "bad-one": BrokenPipeError(32, "Broken pipe"),
            "bad-two": UnicodeEncodeError("ascii", "bad-two", 0, 1, "ordinal"),
        }
    )
    background = _background(tmp_path, _FOUR_LINES, out=out)
    try:
        _eventually(lambda: "worker | good-two" in out.getvalue(), "the good lines")
    finally:
        process.stop_all([background])
    assert out.getvalue().splitlines() == ["worker | good-one", "worker | good-two"]


def test_an_error_of_another_kind_is_not_swallowed_by_the_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the two losses above are survived: anything else is a bug of ours
    and reaches the thread's exception hook."""
    raised: list[BaseException] = []
    monkeypatch.setattr(
        threading, "excepthook", lambda args: raised.append(args.exc_value)
    )
    out = _Writes({"bad-one": RuntimeError("a bug of ours")})
    background = _background(tmp_path, _FOUR_LINES, out=out)
    try:
        _eventually(lambda: raised, "the relay's exception")
    finally:
        process.stop_all([background])
    assert [str(error) for error in raised] == ["a bug of ours"]


class _SlowLock:
    """A lock that holds the first acquirer until the test releases it, so the
    relay of a line finishes after the process exits (as with a busy terminal)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._once = threading.Lock()
        self._held_once = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def __enter__(self) -> bool:
        hold = False
        with self._once:
            if not self._held_once:
                self._held_once = True
                hold = True
        if hold:
            self.entered.set()
            self.release.wait(timeout=15)
        return self._lock.acquire()

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


def test_an_exit_is_reported_after_the_last_lines_of_the_process(
    tmp_path: Path,
) -> None:
    """The worker's last words explain its death, so they come first: the
    report waits for the relay of what was written before the exit."""
    out = io.StringIO()
    seen: list[str] = []
    reported = threading.Event()
    lock = _SlowLock()
    script = (
        "import sys\n"
        "print('first', flush=True)\n"
        "print('last', flush=True)\n"
        "sys.exit(3)\n"
    )

    def on_died(_name: str, _code: int) -> None:
        seen.append(out.getvalue())
        reported.set()

    background = process.Background(
        "worker",
        [sys.executable, "-c", script],
        env=os.environ,
        cwd=tmp_path,
        out=out,
        lock=lock,  # type: ignore[arg-type]
        died=on_died,
    )
    try:
        assert lock.entered.wait(timeout=15), "relay did not enter lock"
        assert background.child.wait(timeout=15) == 3
        lock.release.set()
        assert reported.wait(timeout=15), "exit was not reported"
    finally:
        lock.release.set()
        process.stop_all([background])
    assert seen == ["worker | first\nworker | last\n"]


def test_started_at_reads_when_a_process_started_and_is_none_for_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = time.time()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    try:
        started = process.started_at(child.pid, os.environ)
        assert started is not None
        assert before - 5 <= started <= time.time() + 1
    finally:
        child.kill()
        child.wait()
    assert process.started_at(child.pid, os.environ) is None  # gone
    # `ps` that says something unreadable, or cannot run: no answer, no crash
    monkeypatch.setattr(
        process,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, "not a date\n", ""
        ),
    )
    assert process.started_at(1, os.environ) is None

    def missing(*args: object, **kwargs: object) -> object:
        raise FileNotFoundError("ps is not installed")

    monkeypatch.setattr(process, "run", missing)
    assert process.started_at(1, os.environ) is None


# --------------------------------------------------------------------------- #
# The processes of a run that was killed
# --------------------------------------------------------------------------- #


def test_the_run_marker_records_the_processes_while_they_run(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = commands.run_file(ctx.root)
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"pid": os.getpid(), "host": socket.gethostname()}))
    recorded_pids: dict[str, int] = {}
    live: list[tuple[dict[str, int], list[str]]] = []

    def recorded() -> bool:
        children = commands._recorded_children(ctx.root)
        if set(children) != {"web", "worker", "beat"}:
            return False
        recorded_pids.update({name: pid for name, (pid, _) in children.items()})
        live.append(commands._live_recorded(ctx))
        return True

    web = _Web(recorded, pid=_dead_pid())
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    assert (
        commands._serve(ctx, ["uvicorn"], {}, background=_stand_ins(), marker=marker)
        == 0
    )
    assert recorded_pids == {
        "web": web.pid,
        "worker": spawned[0].pid,
        "beat": spawned[1].pid,
    }
    # what the next run checks: `ps` agrees with the start recorded for each one
    # that runs (the app server's stand-in does not)
    assert live == [({"worker": spawned[0].pid, "beat": spawned[1].pid}, [])]
    assert json.loads(marker.read_text())["pid"] == os.getpid()  # still the run's


@pytest.fixture
def sleepers() -> Iterator[Callable[..., subprocess.Popen[bytes]]]:
    """Start real processes that stand for a killed run's leftovers. A thread
    reaps each (a stopped child stays a zombie, which `pid_alive` still counts
    as running, until it is waited for); what is left is killed at the end."""
    made: list[subprocess.Popen[bytes]] = []

    def start(*, ignore_sigterm: bool = False) -> subprocess.Popen[bytes]:
        script = (
            _STUBBORN if ignore_sigterm else _STUBBORN.replace("SIG_IGN", "SIG_DFL")
        )
        child = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE)
        assert child.stdout is not None
        assert child.stdout.readline() == b"ready\n"
        threading.Thread(target=child.wait, daemon=True).start()
        made.append(child)
        return child

    yield start
    for child in made:
        if child.poll() is None:
            child.kill()
        _eventually(lambda child=child: child.poll() is not None, "the reaping")
        if child.stdout is not None:
            child.stdout.close()


def _started(child: subprocess.Popen[bytes]) -> float:
    started = process.started_at(child.pid, os.environ)
    assert started is not None
    return started


def _write_marker(
    ctx: commands.Context,
    children: dict[str, tuple[int, float]],
    *,
    host: str | None = None,
) -> None:
    """The marker of a run that is gone (its own pid ended)."""
    marker = commands.run_file(ctx.root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        json.dumps(
            {
                "pid": _dead_pid(),
                "host": host or socket.gethostname(),
                "children": {
                    name: {"pid": pid, "started": started}
                    for name, (pid, started) in children.items()
                },
            }
        )
    )


def test_what_a_killed_run_left_is_stopped_and_named_in_one_line(
    ctx: commands.Context, sleepers: Callable[..., subprocess.Popen[bytes]]
) -> None:
    worker, beat = sleepers(), sleepers()
    _write_marker(
        ctx,
        {
            "web": (_dead_pid(), time.time()),
            "worker": (worker.pid, _started(worker)),
            "beat": (beat.pid, _started(beat)),
        },
    )
    commands.stop_leftovers(ctx)
    _eventually(
        lambda: worker.poll() is not None and beat.poll() is not None, "the exits"
    )
    assert (worker.returncode, beat.returncode) == (-signal.SIGTERM, -signal.SIGTERM)
    lines = _err(ctx).splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(
        "warning: a previous dev run did not shut down; stopped what it left running: "
    )
    assert f"worker (pid {worker.pid})" in lines[0]
    assert f"beat (pid {beat.pid})" in lines[0]
    assert "web" not in lines[0]  # that one was gone already


def test_a_pid_that_another_process_took_is_left_alone(
    ctx: commands.Context, sleepers: Callable[..., subprocess.Popen[bytes]]
) -> None:
    """The system hands a pid to another process once it is free: one that
    started at another time than the marker says is not ours to stop."""
    stranger = sleepers()
    _write_marker(ctx, {"worker": (stranger.pid, _started(stranger) - 3600)})
    commands.stop_leftovers(ctx)
    assert stranger.poll() is None
    assert _err(ctx) == ""


def test_a_leftover_whose_start_cannot_be_read_is_named_and_left_running(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    survivor = sleepers()
    _write_marker(ctx, {"beat": (survivor.pid, time.time())})
    monkeypatch.setattr(process, "started_at", lambda pid, env: None)
    commands.stop_leftovers(ctx)
    assert survivor.poll() is None
    lines = _err(ctx).splitlines()
    assert len(lines) == 1
    assert f"beat (pid {survivor.pid})" in lines[0] and "left alone" in lines[0]


def test_the_marker_of_another_host_names_nothing_to_stop(
    ctx: commands.Context, sleepers: Callable[..., subprocess.Popen[bytes]]
) -> None:
    other = sleepers()
    _write_marker(ctx, {"worker": (other.pid, _started(other))}, host="another-host")
    commands.stop_leftovers(ctx)
    assert other.poll() is None
    assert _err(ctx) == ""


def test_a_leftover_that_ignores_sigterm_is_killed_after_the_wait(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dev_context, "LEFTOVER_STOP_SECONDS", 0.5)
    stubborn = sleepers(ignore_sigterm=True)
    _write_marker(ctx, {"worker": (stubborn.pid, _started(stubborn))})
    commands.stop_leftovers(ctx)
    _eventually(lambda: stubborn.poll() is not None, "the kill")
    assert stubborn.returncode == -signal.SIGKILL


@pytest.mark.parametrize(
    "children",
    [
        None,  # a marker from before the children were recorded
        "worker",
        {"worker": "not-an-entry"},
        {"worker": {"pid": "7", "started": 1.0}},
        {"worker": {"pid": True, "started": 1.0}},  # a bool is no pid (1)
        {"worker": {"pid": 7}},
        {"worker": {"pid": 7, "started": "yesterday"}},
    ],
)
def test_a_marker_without_usable_children_names_none(
    ctx: commands.Context, children: object
) -> None:
    marker = commands.run_file(ctx.root)
    marker.parent.mkdir(parents=True)
    record: dict[str, object] = {"pid": _dead_pid(), "host": socket.gethostname()}
    if children is not None:
        record["children"] = children
    marker.write_text(json.dumps(record))
    assert commands._recorded_children(ctx.root) == {}
    commands.stop_leftovers(ctx)
    assert _err(ctx) == ""


def test_an_unreadable_marker_names_no_children(ctx: commands.Context) -> None:
    assert commands._recorded_children(ctx.root) == {}  # none at all
    marker = commands.run_file(ctx.root)
    marker.parent.mkdir(parents=True)
    marker.write_text("{not json")
    assert commands._recorded_children(ctx.root) == {}
    marker.write_text("[1, 2]")
    assert commands._recorded_children(ctx.root) == {}


#: A whole ``dev run`` in a process of its own, serving sleeping stand-ins.
_RUN_TO_KILL = (
    "import io, json, os, socket, sys\n"
    "from pathlib import Path\n"
    "from sandloom.core.cli.dev import commands\n"
    "from sandloom.core.cli.dev.identity import Identity\n"
    "root = Path(sys.argv[1])\n"
    "identity = Identity(repository=root, state_dir=root / 'state', checkout=root,"
    " root=root, main=True, app='shop', machine='m', git=False)\n"
    "ctx = commands.Context(identity=identity, environ={}, out=io.StringIO(),"
    " err=io.StringIO())\n"
    "marker = commands.run_file(root)\n"
    "marker.parent.mkdir(parents=True, exist_ok=True)\n"
    "marker.write_text(json.dumps({'pid': os.getpid(), 'host': socket.gethostname()}))\n"
    "sleeper = [sys.executable, '-c', 'import time; time.sleep(300)']\n"
    "commands._serve(ctx, sleeper, dict(os.environ),"
    " background={'worker': sleeper, 'beat': sleeper}, marker=marker)\n"
)


def _exited(pid: int) -> bool:
    """Gone, or a zombie (its parent has not reaped it yet: it runs no more,
    but a pid check still finds it)."""
    if not commands.pid_alive(pid):
        return True
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return state == "" or state.startswith("Z")


def test_the_next_run_stops_what_a_killed_run_left_running(
    ctx: commands.Context,
) -> None:
    """The scenario of the finding: SIGKILL of `dev run` runs no `finally`, and
    the app server, the worker and the beat go on."""
    run = subprocess.Popen([sys.executable, "-c", _RUN_TO_KILL, str(ctx.root)])
    pids: list[int] = []
    try:
        _eventually(
            lambda: len(commands._recorded_children(ctx.root)) == 3,
            "the run's three processes",
        )
        pids = [pid for pid, _ in commands._recorded_children(ctx.root).values()]
        run.kill()
        run.wait()
        assert all(commands.pid_alive(pid) for pid in pids)  # they stayed
        commands.stop_leftovers(ctx)
        _eventually(lambda: all(_exited(pid) for pid in pids), "their exit")
        assert len(_err(ctx).splitlines()) == 1
    finally:
        if run.poll() is None:
            run.kill()
            run.wait()
        for pid in pids:
            if commands.pid_alive(pid):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)


# --------------------------------------------------------------------------- #
# One SIGTERM per process, an interrupt after the start, a hung app server
# --------------------------------------------------------------------------- #

#: A worker that counts the SIGTERMs it gets: its warm shutdown takes a while, so
#: a second signal of the stop would land inside it and print a second line.
_COUNTS_TERMS = (
    "import signal, sys, time\n"
    "def on_term(signum, frame):\n"
    "    print('term', flush=True)\n"
    "    time.sleep(1.0)\n"
    "    sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, on_term)\n"
    "print('ready', flush=True)\n"
    "time.sleep(300)\n"
)


def test_a_background_process_is_asked_to_stop_once_however_many_paths_ask(
    tmp_path: Path,
) -> None:
    out = io.StringIO()
    deaths: list[tuple[str, int]] = []
    background = _background(
        tmp_path, _COUNTS_TERMS, out=out, died=lambda n, c: deaths.append((n, c))
    )
    try:
        _eventually(lambda: "worker | ready" in out.getvalue(), "the handler")
        background.terminate()
        background.terminate()
        _eventually(lambda: "worker | term" in out.getvalue(), "the first signal")
        process.stop_all([background])  # the `finally` of a run: a third ask
    finally:
        if background.child.poll() is None:
            background.child.kill()
            background.child.wait()
    assert background.child.returncode == 0
    assert out.getvalue().splitlines().count("worker | term") == 1
    assert deaths == []


@contextlib.contextmanager
def _delivered(
    ctx: commands.Context,
    signum: signal.Signals,
    ready: Callable[[commands.Context], bool] = _both_ready,
) -> Iterator[None]:
    """``signum`` reaches this process once ``ready`` holds (by default the
    worker and the beat stand-ins run). A handler of the test's own stands in, so
    that a `_serve` that installs none fails a test and does not end pytest; the
    sender is done before the handler is restored."""

    def idle(_signum: int, _frame: object) -> None:
        return None

    before = signal.signal(signum, idle)

    def send() -> None:
        _eventually(lambda: ready(ctx), "the worker and the beat")
        os.kill(os.getpid(), signum)

    sender = threading.Thread(target=send, daemon=True)
    try:
        sender.start()
        yield
    finally:
        sender.join(timeout=30)
        signal.signal(signum, before)


@pytest.mark.parametrize("how", ["ctrl-c", "sigterm"])
def test_every_stop_path_signals_each_background_process_once(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Ctrl-C (`_stop_run`) and a forwarded signal (`_forward`) both ask, and so
    does the `finally`: the worker still sees one SIGTERM, the beat releases its
    lease once."""
    stand_ins = {
        "worker": [sys.executable, "-c", _COUNTS_TERMS],
        "beat": [sys.executable, "-c", _BEAT],
    }

    def ready(ctx: commands.Context) -> bool:
        return "worker | ready" in _out(ctx) and "beat | tick" in _out(ctx)

    # Ctrl-C: the app's wait is interrupted once they run; SIGTERM: it waits
    # until the signal was forwarded to it
    web = _Web(lambda: ready(ctx), interrupt=how == "ctrl-c")
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    if how == "ctrl-c":
        assert commands._serve(ctx, ["uvicorn"], {}, background=stand_ins) == 0
    else:
        with _delivered(ctx, signal.SIGTERM, ready):
            assert commands._serve(ctx, ["uvicorn"], {}, background=stand_ins) == 0
    assert _out(ctx).splitlines().count("worker | term") == 1
    assert _terminated(spawned) == [0, -signal.SIGTERM]
    assert _err(ctx) == ""


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_an_interrupt_between_the_start_and_the_owner_holding_it_kills_the_process(
    tmp_path: Path, spawned: list[subprocess.Popen[bytes]], error: type[BaseException]
) -> None:
    """The process has a session of its own, so nothing else would stop it: a
    Ctrl-C (or an error) before it joined the owner's list kills it and is
    raised again."""

    class Refusing(list[process.Background]):
        def append(self, item: process.Background) -> None:
            raise error

    deaths: list[tuple[str, int]] = []
    with pytest.raises(error):
        process.Background(
            "worker",
            [sys.executable, "-c", _WORKER],
            env=os.environ,
            cwd=tmp_path,
            out=io.StringIO(),
            lock=threading.Lock(),
            died=lambda name, code: deaths.append((name, code)),
            into=Refusing(),
        )
    assert len(spawned) == 1
    assert spawned[0].poll() == -signal.SIGKILL  # gone, and reaped
    _eventually(
        lambda: (
            not any(
                t.name == "dev-run-worker-exit" and t.is_alive()
                for t in threading.enumerate()
            )
        ),
        "the exit watcher",
    )
    assert deaths == []  # killed by us: no early death to report


def test_a_background_process_joins_the_owners_list_when_it_starts(
    tmp_path: Path,
) -> None:
    owned: list[process.Background] = []
    background = process.Background(
        "worker",
        [sys.executable, "-c", _WORKER],
        env=os.environ,
        cwd=tmp_path,
        out=io.StringIO(),
        lock=threading.Lock(),
        died=lambda name, code: None,
        into=owned,
    )
    try:
        assert owned == [background]
    finally:
        process.stop_all(owned)


class _Stuck:
    """An app server that never finishes its shutdown: ``wait`` blocks until
    killed or its timeout expires."""

    pid = 0

    def __init__(self) -> None:
        self._killed = threading.Event()
        self.signals: list[int] = []

    def wait(self, timeout: float | None = None) -> int:
        if self._killed.wait(timeout=timeout):
            return -signal.SIGKILL
        raise subprocess.TimeoutExpired("uvicorn", timeout or 0.0)

    def send_signal(self, signum: int) -> None:
        self.signals.append(signum)

    def kill(self) -> None:
        self._killed.set()


def test_an_app_server_that_hangs_after_sigterm_is_killed_at_the_deadline(
    ctx: commands.Context,
    spawned: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait on the app server has an end once a stop began: the background
    processes are stopped, gracefully, and the run ends."""
    grace = 1.0
    monkeypatch.setattr(process, "STOP_GRACE_SECONDS", grace)
    web = _Stuck()
    monkeypatch.setattr(process, "spawn", lambda argv, env, cwd: web)
    # `_serve` installs signal handlers: it runs in this (the main) thread, and
    # a thread sends the signal once the stand-ins run
    with _delivered(ctx, signal.SIGTERM):
        stopped_at = time.monotonic()
        result = commands._serve(ctx, ["uvicorn"], {}, background=_stand_ins())
    assert web._killed.is_set() and web.signals == [signal.SIGTERM]
    assert result == -signal.SIGKILL
    assert _terminated(spawned) == [-signal.SIGTERM, -signal.SIGTERM]
    assert time.monotonic() - stopped_at < 30 * grace  # not for ever


def test_the_wait_on_the_app_server_is_unbounded_until_a_stop_began() -> None:
    """Before any stop the server may run as long as it likes."""
    clock = commands._StopClock()
    answers = iter([subprocess.TimeoutExpired("uvicorn", 0.5)] * 3 + [7])

    class Running:
        def wait(self, timeout: float | None = None) -> int:
            answer = next(answers)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        def kill(self) -> None:  # pragma: no cover - a failing test
            raise AssertionError("killed with no stop begun")

    assert commands._wait_app(Running(), clock) == 7  # type: ignore[arg-type]


def test_the_app_server_ignores_the_hang_up_and_this_process_keeps_its_handler(
    tmp_path: Path,
) -> None:
    """The app server shares the terminal's process group: a closing terminal
    would end it before `dev run` forwards its own SIGTERM."""
    answer = tmp_path / "answer"
    script = (
        "import signal, sys\n"
        "ignored = signal.getsignal(signal.SIGHUP) == signal.SIG_IGN\n"
        "open(sys.argv[1], 'w').write(str(ignored))\n"
    )

    def mine(_signum: int, _frame: object) -> None:
        return None

    before = signal.signal(signal.SIGHUP, mine)
    try:
        child = process.spawn(
            [sys.executable, "-c", script, str(answer)], env=os.environ, cwd=tmp_path
        )
        child.wait()
        assert signal.getsignal(signal.SIGHUP) is mine  # this process: as it was
    finally:
        signal.signal(signal.SIGHUP, before)
    assert answer.read_text() == "True"


# --------------------------------------------------------------------------- #
# The run marker's own pid, the tolerance, the check before SIGKILL
# --------------------------------------------------------------------------- #


def _marker_of(ctx: commands.Context, record: dict[str, object]) -> None:
    marker = commands.run_file(ctx.root)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"host": socket.gethostname(), **record}))


def test_a_pid_the_system_reused_is_no_live_run(
    ctx: commands.Context, sleepers: Callable[..., subprocess.Popen[bytes]]
) -> None:
    """After a reboot a marker's pid may belong to any process: one that started
    at another time than the run did is not that run."""
    other = sleepers()
    now = _started(other)
    _marker_of(ctx, {"pid": other.pid, "pid_started": now - 3600})
    assert commands.live_run(ctx.root) is None
    _marker_of(ctx, {"pid": other.pid, "pid_started": now})
    found = commands.live_run(ctx.root)
    assert found is not None and found["pid"] == other.pid
    # a marker from before the start time was recorded: the pid alone, as before
    _marker_of(ctx, {"pid": other.pid})
    assert commands.live_run(ctx.root) is not None


def test_a_run_whose_start_cannot_be_read_is_taken_for_live(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = sleepers()
    _marker_of(ctx, {"pid": other.pid, "pid_started": 1.0})
    monkeypatch.setattr(process, "started_at", lambda pid, env: None)
    assert commands.live_run(ctx.root) is not None


def test_a_leftover_that_started_seconds_off_the_record_is_not_ours(
    ctx: commands.Context, sleepers: Callable[..., subprocess.Popen[bytes]]
) -> None:
    """The tolerance is about the second `ps` rounds to, not ten of them."""
    stranger = sleepers()
    _write_marker(ctx, {"worker": (stranger.pid, _started(stranger) - 5)})
    commands.stop_leftovers(ctx)
    assert stranger.poll() is None
    assert _err(ctx) == ""


def test_a_leftover_that_is_another_process_by_the_time_of_the_kill_is_spared(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It ignored SIGTERM; during the wait its pid went to another process: the
    check made again before SIGKILL says so, and nothing is killed."""
    monkeypatch.setattr(dev_context, "LEFTOVER_STOP_SECONDS", 0.3)
    stubborn = sleepers(ignore_sigterm=True)
    recorded = _started(stubborn)
    _write_marker(ctx, {"worker": (stubborn.pid, recorded)})
    real = process.started_at
    calls: list[int] = []

    def reused(pid: int, env: object) -> float | None:
        calls.append(pid)
        found = real(pid, os.environ)
        return found if len(calls) == 1 else (found or 0) - 3600

    monkeypatch.setattr(process, "started_at", reused)
    commands.stop_leftovers(ctx)
    assert len(calls) == 2  # once to name it, once before the kill
    assert stubborn.poll() is None
    lines = _err(ctx).splitlines()
    assert len(lines) == 1
    assert f"worker (pid {stubborn.pid})" in lines[0] and "left alone" in lines[0]
    assert "stopped what it left running" not in _err(ctx)


def test_the_stopped_line_lists_only_leftovers_that_were_actually_stopped(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When one leftover is stopped and another is spared on the pre-SIGKILL
    recheck, the final summary names only the one that was stopped."""
    monkeypatch.setattr(dev_context, "LEFTOVER_STOP_SECONDS", 0.3)
    spared = sleepers(ignore_sigterm=True)
    stopped = sleepers()
    _write_marker(
        ctx,
        {
            "worker": (spared.pid, _started(spared)),
            "beat": (stopped.pid, _started(stopped)),
        },
    )
    real = process.started_at
    spared_checks = 0

    def reused(pid: int, env: object) -> float | None:
        nonlocal spared_checks
        found = real(pid, os.environ)
        if pid == spared.pid:
            spared_checks += 1
            return found if spared_checks == 1 else (found or 0) - 3600
        return found

    monkeypatch.setattr(process, "started_at", reused)
    commands.stop_leftovers(ctx)
    assert spared.poll() is None
    _eventually(lambda: stopped.poll() is not None, "the stopped beat")
    lines = _err(ctx).splitlines()
    assert len(lines) == 2
    assert f"worker (pid {spared.pid})" in lines[0] and "left alone" in lines[0]
    assert lines[1].startswith(
        "warning: a previous dev run did not shut down; stopped what it left running: "
    )
    assert f"beat (pid {stopped.pid})" in lines[1]
    assert f"worker (pid {spared.pid})" not in lines[1]


def test_stop_leftovers_waits_for_the_killed_pid_to_exit(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After SIGKILL, ``stop_leftovers`` waits until the process is gone before
    returning to the port check that follows."""
    monkeypatch.setattr(dev_context, "LEFTOVER_STOP_SECONDS", 0.2)
    monkeypatch.setattr(dev_context, "LEFTOVER_KILL_SECONDS", 5.0)
    stubborn = sleepers(ignore_sigterm=True)
    _write_marker(ctx, {"worker": (stubborn.pid, _started(stubborn))})

    real_kill = os.kill
    real_alive = commands.pid_alive
    killed = False
    post_kill_polls = 0
    lingering_polls = 3

    def spy_kill(pid: int, sig: int) -> None:
        nonlocal killed
        real_kill(pid, sig)
        if pid == stubborn.pid and sig == signal.SIGKILL:
            killed = True

    def spy_alive(pid: int) -> bool:
        nonlocal post_kill_polls
        if killed and pid == stubborn.pid:
            post_kill_polls += 1
            if post_kill_polls <= lingering_polls:
                return True
        return real_alive(pid)

    monkeypatch.setattr(os, "kill", spy_kill)
    monkeypatch.setattr(dev_context, "pid_alive", spy_alive)
    commands.stop_leftovers(ctx)

    assert killed
    assert post_kill_polls > lingering_polls
    assert not real_alive(stubborn.pid)
    _eventually(lambda: stubborn.poll() is not None, "the kill")
    assert stubborn.returncode == -signal.SIGKILL


def test_the_wait_after_a_kill_is_bounded(
    ctx: commands.Context,
    sleepers: Callable[..., subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A process that SIGKILL does not take away at once (uninterruptible sleep)
    does not hold the run for ever."""
    monkeypatch.setattr(dev_context, "LEFTOVER_STOP_SECONDS", 0.2)
    monkeypatch.setattr(dev_context, "LEFTOVER_KILL_SECONDS", 0.3)
    stubborn = sleepers(ignore_sigterm=True)
    _write_marker(ctx, {"worker": (stubborn.pid, _started(stubborn))})
    monkeypatch.setattr(dev_context, "pid_alive", lambda pid: True)
    runner = threading.Thread(target=commands.stop_leftovers, args=(ctx,), daemon=True)
    runner.start()
    runner.join(timeout=30)
    assert not runner.is_alive(), "stop_leftovers waits for ever for a killed process"
    _eventually(lambda: stubborn.poll() is not None, "the kill")
    assert stubborn.returncode == -signal.SIGKILL


def test_bytes_that_are_not_text_do_not_stop_the_output(tmp_path: Path) -> None:
    out = io.StringIO()
    script = (
        "import sys, time\n"
        "sys.stdout.buffer.write(b'caf\\xe9\\n')\n"
        "sys.stdout.buffer.flush()\n"
        "print('after', flush=True)\n"
        "time.sleep(300)\n"
    )
    background = process.Background(
        "worker",
        [sys.executable, "-c", script],
        env=os.environ,
        cwd=tmp_path,
        out=out,
        lock=threading.Lock(),
        died=lambda name, code: None,
    )
    try:
        _eventually(lambda: "worker | after" in out.getvalue(), "the line after")
    finally:
        process.stop_all([background])
    assert out.getvalue().splitlines() == ["worker | caf�", "worker | after"]
