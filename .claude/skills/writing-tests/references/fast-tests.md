# Rules for fast tests

The goal: the shortest run that can be trusted. All that time the CPU computes
tests instead of waiting. Which cause is the main one isn't known in advance:
below is what to check, and the run itself gives the conclusion.

A worker here is a process or a thread that runs tests one after another.

Contents: order of analysis, finding the cause, waiting and setup, threads and
load, real tests, build, measurements.

## Order of analysis for a slow run

1. **Break the run's time down** into build, tests and the rest, from an
   existing log. Look in the project's documents for earlier speed
   measurements: they replace a new run or contradict your guess.
2. **From the CPU load and the code, work out whether the tests wait or
   compute** (S1). It can be both: estimate the share of each, separately for
   different groups of tests.
3. **Group the tests by what they start:** nothing, a service, network, a
   database, external commands. Estimate the time of each group. Many such tests
   in the code doesn't yet mean the run's time goes to them.
4. **Check everything below, even if the cause already seems clear:**
   - architecture: what a long test checks and whether that needs a real launch.
     Order, choice, deadline, retry and response to a failure are decisions of
     the program; they belong inside the process (A1, A5–A9);
   - waiting in the tests and in the program (S2, S3);
   - computing: a test build without optimization, excess data, the same work
     repeated;
   - setup, process launches, threads, build (S5–S17).
5. **For each cause, find an argument against it** in the same data.
6. **Rank the causes by the gain in seconds.** For each, name the place, what the
   estimate rests on, and the fix. For architecture, add which tests move, which
   stay real and which boundary to start with.

Don't put a cause first without an estimate from data: write "contribution not
measured" and which single measurement would settle it. If there isn't enough
data to pick the main one, say so. The order of work may differ from the order of
causes: a cheap and safe fix can go earlier.

## Finding the cause

- **S1. First find out where the time goes.** Split it into build, test
  discovery, setup and the tests themselves. Compute two numbers:
  - worker occupancy = sum of test times / (run time × workers);
  - CPU load = CPU time including child processes / (run time × available
    threads).

  Services that detached from the test aren't counted by `time`, and a busy run
  will look like a waiting one. With them, measure the load of the whole machine.

  The table gives a guess; confirm it with the code or a log.

| What you see | Likely cause | What to do |
|---|---|---|
| Workers are busy, the CPU is idle | The tests or the program itself wait: sleeps, deadlines, polling, a lock, disk, network | S2, S3 |
| Workers are free towards the end | A long test or a large batch runs last | S8, S9, S14 |
| The CPU is busy, but the tests themselves are short | Process launches or repeated setup | S4, S9 |
| A long time before the first test | Build, test discovery, heavy module loading in every worker | S9, S15–S17 |
| The CPU is busy with the tests themselves | Heavy computation, a build without optimization, excess data, coverage collection | Compare an optimized build including its build time, remove repeated work, collect coverage separately |

A list of the slowest tests doesn't show a setup of 0.2 s in each of 600 tests.
Add up the same setup across all of them.

In CI, speed up the job that finishes last. Speeding up the others won't shorten
the wait.

## Waiting and setup

- **S2. A fast test has no real waiting.** Deadlines pass on a fake clock,
  everything else waits for events.
  Check: the fast run fails on a real sleep.
- **S3. Look for waiting in the program itself, not only in the tests.** Go
  through the code that the long tests pass through:
  - loops with a sleep and timers: polling every 100 ms loses time at every step
    of every test, while an event speeds up both the program and the tests;
  - default retry delays and timeouts: fake the clock (A9);
  - forced writes to disk (`fsync`, `synchronous`): test data doesn't need them.
    Keep them in checks of durability after a crash.

  A wait that was switched off may still be there: the switch comes after the
  first writes, or a setup script or a library sets it back.
  Check: read the setting back at the point of use, after all setup, and compare
  the CPU load of the run before and after. If the load didn't rise, the wait is
  still there or it wasn't the cause. Keep the read-back as a test.

  If the fix changes behavior or goes beyond the task, propose it first.
- **S4. Don't launch the program to check its decision.** Call its code inside
  the test, passing in the environment, folder, input and output. Keep a real
  launch for argument parsing, the exit code and the ending of processes.
  The same goes for rules checked through services, network and external
  commands: order, deadlines, retries, choice. How to draw the boundary and what
  to fake the outside world with: A5–A9.
  Check: the fast run starts no processes.
- **S5. Do expensive setup once per worker.** First make its result immutable,
  then shared. Give each test a cheap part of its own: a transaction rollback, a
  copy of a template, a separate schema.
  Check: the tests pass in random order.

## Threads and load

- **S6. As many workers as there are hardware threads available to the run, no
  more.** Extra ones hide waiting, take time from each other and cause random
  failures. If the CPU is idle, go back to S2.
  - A thread is not a core. Check what the runner's automatic mode counts:
    `-n auto` in pytest-xdist takes physical cores, `-n logical` takes threads.
  - In a container use its limit, not the machine's CPU count.
  - Use fewer threads if memory is short: workers × memory of one.
  - Remove the waiting first: workers only hide it, and one test that waits 5 s
    keeps the run at 5 s with any number of them.
  - Then compare one worker with all threads and keep the faster. High CPU load
    isn't the goal, a short run is. Write the run's time next to the setting and
    compare again when the time has doubled: a small suite outgrows one worker
    without anyone noticing.
- **S7. Count the threads of all levels together:** several runners, workers,
  parallel tests inside them, threads of the program and of libraries. Usually
  one level is parallel.
  Check: no more threads compute at once than are available.
- **S8. A free worker takes the next piece of work at once.** Turn this on in the
  runner (`--dist worksteal` in pytest-xdist). Don't divide the tests in advance
  and don't wait for one program to end before starting another. Put the long
  ones first; the short ones will fill the end.
- **S9. Group short tests into batches** if starting a process or the setup costs
  more than the tests themselves. There must be many more batches than workers,
  otherwise workers sit idle at the end. Leave a separate process to tests that
  change the shared state of the process.
  If the runner gives each test its own process, everything that was done once
  per process is repeated in each: a build, shared setup. Before recommending
  such a runner, look for build calls in the tests and their helpers. Do the
  build before the run and pass the path.
- **S10. A test that itself takes several threads declares their number,** and
  the runner subtracts them from the free ones.
- **S11. Limit by a resource, not by a guess.** A limit is justified if there
  really is only one of the resource: a device, a license, a port. Write the
  reason next to the limit. Lists of "give this one more time" and "run this one
  alone" guess the load: remove the waiting or the dependence on speed from the
  test.
- **S12. One heavy run at a time on a machine.** It takes the whole machine, and a
  second one slows down both. Put builds and runs in a queue. On different CI
  machines they can go at the same time.

Write your own runner only if no existing one can do what is needed. In it, an
empty list, a lost test, a launch error and a hang all count as failure.

## Real tests

- **S13. There are few of them, and they have a separate run.** On one machine it
  goes after the fast one. Its limit is set by an external resource: connections,
  memory, disk. Merge checks that need the same expensive launch, if a failure
  still shows the cause.
- **S14. The longest test sets the lower bound of the run.** Split it if the parts
  won't repeat the expensive setup. If it can't be split, start it first.

## Build

- **S15. Keep test programs few if each is built separately,** as in Rust or C++.
  Attach a new file to an existing one. Where a test file is the unit of
  parallelism, as in Vitest, don't merge.
- **S16. Dependencies aren't rebuilt.** For ordinary runs use one set of packages
  and options and keep the cache. Check required variants and platforms
  separately.
  Check: a repeated build without edits builds nothing.
- **S17. While working, run only what is affected:** what changed and everything
  that depends on it, including settings, shared data and setup. If the link is
  unknown, run everything. A full run is needed before merging.

## Measurements

- **S18. Look for the cause in the code and existing logs, not in series of
  runs.** Those take up the machine and get in others' way. For a large speed-up
  one measurement before and one after is enough: the same set, machine and
  cache. A difference of a few percent from a single measurement proves nothing,
  so write that.
- **S19. A speed-up takes no checks away.** Compare the lists of names before and
  after and the number skipped: every name that disappeared is explained. Don't
  shorten a deadline that a check depends on: on a busy machine it will start to
  fail.
