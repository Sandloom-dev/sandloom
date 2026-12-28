---
name: writing-tests
description: >-
  Writes, changes, moves, reviews, repairs and speeds up automated tests in a
  project in any language. Helps to choose what to check with fakes and what
  with real processes, network and databases, to prove that a test catches the
  bug, to remove waiting and to keep every CPU thread busy with tests. Use when
  new or changed code behavior needs tests, when fixing a bug in code, when
  deleting or merging tests, when judging the quality of existing tests, when
  designing a test rig or a test run in CI, and when tests are slow, flaky,
  hang or pass on one machine only. Not for manual testing, load testing of the
  product, or CI settings unrelated to tests.
---

# Working with tests

The project's rules outrank this skill. Where they differ, follow the project
and name the difference in the report.

Before editing, open every file that fits the task:

- moving, merging or deleting tests: [moving-tests.md](references/moving-tests.md);
- checking, reviewing or cleaning up existing tests: [reviewing-tests.md](references/reviewing-tests.md);
- a test fails now and then, or hangs: [unstable-tests.md](references/unstable-tests.md);
- tests are slow: both files. The order of analysis and rules S1–S19 are in [fast-tests.md](references/fast-tests.md), architecture rules A1–A13 in [test-architecture.md](references/test-architecture.md). Always check the architecture, but name the main cause only from the data of this run;
- a new test suite, a rig, fakes, CI, or a decision to check in a project that has nothing to fake time or processes with: [test-architecture.md](references/test-architecture.md);
- only threads, batches or the build: [fast-tests.md](references/fast-tests.md).

## Order of work

This order is for a new or changed test. When checking existing tests, do
step 1 and then follow the order in reviewing-tests.md.

1. **Learn how the project does it.** Read the instructions for agents and
   contributors, the CI and test runner settings, and two or three neighboring
   tests. Find:
   - the commands for one test and for the full run;
   - where the fast tests live, and where the tests with real programs live;
   - what the project uses to fake time, network and processes;
   - whether you may run tests directly or there is a queue.

   Whatever you don't find, do in the way that is standard for the language.
   Don't add a new test library without consent.
2. **Name in one sentence the bug the test will catch,** and how the correct
   behavior is known: a requirement, documentation, a confirmed bug. Don't take
   it from the code itself: that way the test would lock the bug in. If you
   can't name the bug, the test isn't needed. If such a check already exists,
   extend it.
   Then list everything the documentation promises about the action you are
   changing: the response, the state, the effect on other parts, the failure.
   Every promise needs a check, new or already existing. If the code disagrees
   with the documentation on something you weren't asked about, don't change it
   and don't lock it in with a test: report it.
3. **Choose the place** from the table below, not from the neighbors. Neighbors
   show the style; where they run isn't a rule unless the project wrote it down.
   A suite becomes slow one normal-looking test at a time, when each launches
   the real program because the previous one did.
   If the place needs a fake the project doesn't have yet, add a small boundary
   for what this task needs, usually time (A5, A9), and use it for the new
   tests. Leave the old ones alone. If that goes beyond the task, say in the
   report what is missing instead of silently adding another real launch.
4. **Write the test** by rules T1–T18 and in the style of its neighbors. When
   editing existing tests, also follow T19–T21.
5. **Make sure it can fail.** When fixing a bug, run the test before the fix.
   Otherwise break the code under test temporarily: shift a boundary, invert a
   condition, remove a call. First save a copy of the file in a new folder from
   `mktemp -d` and restore it from there, not from git: git doesn't have the
   uncommitted edits.
   - It failed on the intended check: done.
   - It failed in the build or the setup: that is not proof.
   - It passed: find out whether the broken place ran and whether the behavior
     changed. If both, the check is weak: go back to step 4. If not, break it
     another way.
6. **Run the affected tests** and make sure the new ones are among those that
   ran, not filtered out or skipped. Fix what you broke. Report failures that
   aren't yours.
7. **Before handing over, run everything the project requires** and fill in the
   report. If the full run exists only in CI, write what is left to check there.

## Where a test belongs

Take the first row that fits.

| What can break | How to check it |
|---|---|
| Calculation, parsing, text | Call the function directly |
| A decision of the program: order, retry, deadline, response to a failure | The program's real code, with time and the outside world faked |
| Work with the outside: a database query, files, processes, signals, network, browser | With the real thing, separately from the fast tests |
| The user's path through the whole system | A few end-to-end tests, only for what can't be caught above |

If both the decision and the work with the outside can break, two tests are
needed. Example for cancelling a job: a fast test checks that the job got the
state "cancelled", and a real one that all its processes ended.

## Example: a deadline without waiting

`Cache` keeps an entry for `ttl` seconds from the moment it was written. Time is
passed into the code from outside, and the test moves it itself:

```python
class FakeClock:
    def __init__(self):
        self.time = 0.0

    def now(self):
        return self.time


def test_entry_expires_when_ttl_passes():
    clock = FakeClock()
    cache = Cache(ttl=7, now=clock.now)
    cache.put("k", 1)

    clock.time = 6.999
    assert cache.get("k") == 1

    clock.time = 7
    assert cache.get("k") is None
```

Both sides of the boundary are checked (T5) without waiting (T12). The ttl of 7
is deliberately unlike the default value: otherwise the test wouldn't notice
that `ttl` is ignored.

## Rules for writing

### What to check

- **T1. One test checks one behavior.** Several assertions are fine if they
  describe one result.
- **T2. The name states the condition and the expected result:**
  `expired_entry_is_not_returned`.
- **T3. Check a result visible from outside:** response, state, output, exit
  code. Violation: the test fails after a refactoring that didn't change
  behavior. Don't check the work of someone else's library.
- **T4. The expected value doesn't depend on the code under test.** Usually it
  is a ready value. For a large set of inputs, use a property ("read back what
  was written") or an independent reference implementation. Violation: the test
  computes the expected value with the same formula, or compares a response it
  gave to the fake itself.
- **T5. The check is exact.** For an error check its kind, for a boundary both
  sides. Make an invalid input from a valid one with a single change: otherwise
  another check will reject it. Choose data for which a similar wrong rule gives
  a different answer: delays 1 and 2 fit both doubling and adding, while 1, 2, 4
  fit only doubling.
- **T6. Every fixed bug has a test that fails without the fix.**

### How to build it

- **T7. Setup, action and check are separate from each other.** Everything that
  affects the result is visible in the test.
- **T8. A test has no branches.** Put different inputs into a table of cases,
  each with a name.
- **T9. The code under test is real.** Fake the outside world: time, network,
  processes, other services, including through the project's own wrapper around
  them. Violation: the faked part is the one whose work this test checks.
- **T10. The failure text explains the cause:** what was expected, what came
  back, with which data. If the data is random, print the seed.

### Time and waiting

- **T11. No sleeps.** Wait for the event itself. A timeout only protects from a
  hang, so make it generous.
- **T12. Check a deadline with a fake clock,** not with real waiting.
- **T13. Check "nothing happened" after the point by which it would have
  happened:** related work has finished, the queue is empty, the deadline has
  passed on the fake clock. A response to the next request will do only if the
  program handles requests strictly one after another.
- **T14. Don't check speed by the clock.** Count the work: queries, calls,
  launches.

### Independence

- **T15. A test passes alone, in any order and next to others.**
- **T16. Everything shared is the test's own:** a temporary folder, a free port
  from the system, a separate database or schema. Don't change the environment
  or the current folder of the process.
- **T17. Nothing keeps running after the test,** even if it failed: it waited
  for its tasks or stopped them, and the processes it started have ended. Find
  them by id, not by name.
- **T18. An error from another thread reaches the test.**

### Changing tests

- **T19. Don't force a green result** with a retry, a skip, a larger timeout or
  a weaker comparison. Find the cause.
- **T20. Change an expected value only if the requirement changed,** and name it
  in the report.
- **T21. Delete a check only once its replacement is named,** or the reason it
  is no longer needed.

## Running

- Don't replace the project's settings with your own. Run a single file without
  parallel workers: starting them costs more.
- The full run uses all available CPU threads, but no more. For a run of a few
  seconds, starting the workers can cost more than it saves: compare one worker
  with all threads and keep the faster (S6). If the runner can't run tests in
  parallel, say so in the report and propose how to add it.
- One heavy run at a time on a machine. Don't start a second while the first is
  running.

## Report

Write it in the language the user writes in.

```
Test: <name> — catches <which bug>
Can fail: <how it was checked, the failure text, or why it wasn't checked>
Runs: <command> — <passed / failed / skipped>
Real launches and waiting added: <how many tests and why, or "none">
Not checked: <what and why, or "nothing">
Departures from the rules: <number and reason, or "none">
Removed and weakened checks: <which → replaced by what, or "none">
```
