# Rules of test architecture

Architecture determines what a test is forced to wait for. Checking a decision
through the real program waits for its launch, the network and deadlines. The
same check inside the process on a fake clock doesn't wait. Threads and launch
order don't remove this waiting. How much time it takes in this project is shown
by the analysis of the run.

Apply these when you create or change a test suite, a rig or a run, and when
tests are slow.
"Check" helps to notice a violation but doesn't prove there is none. If it is
impossible in the project, choose another. For a small library without network,
processes and deadlines, A1, A2 and A10–A13 are enough.

Contents: levels, boundary and fakes, time, independence, limits, CI, order of
adoption. Threads, CPU load and build: the S rules in fast-tests.md.

## Levels

- **A1. A check sits at the cheapest level that can catch the bug.** Levels by
  cost: a function, the program with fakes, the real outside world, an
  end-to-end path.
  Check: for every real test you can name what only the real system can break.
  If there is nothing to name, the test checks a decision and moves inside the
  process.
- **A2. Fast and real tests run separately.** The fast run starts no programs,
  doesn't use the network and doesn't wait.
  Check: each run has its own command.
- **A3. The boundary between the runs is held by code, not by agreement.** The
  fast run fails on a real sleep, a process launch or a network call, and says
  where to move the test.
  Check: a temporary test with a sleep fails.
- **A4. End-to-end tests are few.** They check that the parts are connected, not
  the variants of behavior.
  Check: an end-to-end test doesn't go through cases already checked below.

## Boundary and fakes

- **A5. The outside world is reached through a narrow interface.** Time,
  processes, network and other services are called only through it.
  Check: a search for direct calls outside the interface finds nothing.
- **A6. Inside the boundary everything is real.** Fast storage, such as an
  in-memory database, isn't faked either if the same one is used in production.
  Check: for every fake you can say what it replaces and where the original is
  checked.
- **A7. A fake is verified against the original.** One set of checks runs on the
  fake in the fast run and on the original in the real run. If the original is
  unavailable, use a recorded response or documentation, not a guess. On an
  unknown request the fake fails instead of answering with success.
  Check: a new response of the fake appears together with a check in the set.
- **A8. The test controls the fake.** It can hold an operation, release it, return
  an error, cut the connection.
  Check: a failure doesn't require guessing the moment.

## Time

- **A9. Code gets the time and waits through one place.** Use an existing
  controllable clock if the language has one. Better one that moves to the
  nearest deadline by itself when everyone is waiting. If the test moves the
  clock, wait for the woken tasks after the move and only then check. Don't
  shorten the product's deadlines for a test.
  Check: a search for direct clocks and sleeps outside this place finds nothing.

## Independence

- **A10. Tests can run in parallel.** There is no shared mutable state. First get
  them to pass in random order, then turn on parallelism: otherwise order bugs
  mix with races.
  Check: the run passes in several random orders.

## Limits

- **A11. Every test has a hard, generous time limit.** When it expires, the run
  names the test and ends the whole process tree.
  Check: a temporary endless test is stopped, and no processes remain.
- **A12. There are no automatic retries.** Success after a retry hides a bug.
  Check: retries are off in the run's settings.

## CI

- **A13. CI and the developer use one command.** Skipped tests and unchecked
  platforms are visible in the summary. If zero tests are selected, the run
  fails.

## Order of adoption

1. From the code and existing logs, find where the time goes and which rules are
   broken.
2. Draw the boundary for one part of the outside world, usually time (A5, A9).
3. Move one test and prove by breaking the code that it catches the same thing.
4. Move the rest in groups. For each, make a list "what was checked → where it is
   checked now".
5. Turn on the ban on real sleeps and launches (A3).
