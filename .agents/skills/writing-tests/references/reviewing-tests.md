# Checking existing tests

A green run doesn't prove that the tests catch anything. A suspicious place isn't
a defect yet either: prove it first, then repair.

## Order

1. **Agree on the scope.** If you were asked only to check, repair nothing and
   hand over the list. Take a large suite in parts, starting with the behavior
   whose breakage would cost the most. Write in the report what was left
   unreviewed.
2. **Find suspicious places** with the table below. A text search only gives a
   reading list: open each test together with its setup and shared helpers. The
   check may be in them.
3. **Prove it.** The method is in the table. For an empty test it is breaking the
   code as in step 5 of the main order: name the bug the test promises to catch by
   its name, introduce it and run the test. It passed although the broken place
   ran and the behavior changed: the check is empty. It failed: the test works,
   cross it off. You couldn't check: write exactly that, "suspicion".
4. **See whether another test catches the same bug.** If one does, the empty test
   can be removed by [moving-tests.md](moving-tests.md). If none does, it is a
   gap, and gaps are closed first.
5. **Repair one cause at a time,** separately from edits to the program itself. A
   repaired test must fail on the same breakage on which it used to pass.
6. **A repaired test fails on intact code.** It may have found a bug in the
   program that the empty test was hiding. Compare with the requirement. Don't
   adjust the expected value and don't skip the test; report separately what is
   promised, what happens and how to reproduce it.

## What to look for

| Suspicion | How to prove it |
|---|---|
| No checks at all, a check that is always true, checks commented out | Break the code |
| A check inside a branch, a loop or an error handler that may never run | Put a certain failure in that place: the test still passes |
| Any outcome is accepted: several response codes at once, an error collected into a list and never checked | Break the code: return a failure instead of success |
| A skip on a condition that may itself be a bug: "response isn't 200, skipping" | Break the response: the test is skipped instead of failing |
| Only what the test itself gave to the fake is compared (T4, T9) | Break the code that should have worked in between |
| The test never runs: not discovered, disabled, repeats another test's name | Its name isn't in the list of tests that ran |
| A process, thread, server or file is closed only on success (T17) | Put a failure before the closing and see what is left |
| The environment or shared state is changed and not restored (T16) | Run the test alone, then with its neighbors in a different order |
| A sleep, a loop without a limit, a comparison with clock time (T11–T14) | [unstable-tests.md](unstable-tests.md) |

Not everything in the table is a defect. A test without an explicit check may
check that the code doesn't crash; a skip may be the project's rule for another
platform. Find out from the name, the history and the project's rules.

Setup shared by a whole file speeds tests up but ties them together. If you
introduce it during a repair, run the tests one by one and in a different order.

## Report

One line per finding, gaps without a replacement first:

| Test | Which bug it misses | How it was proved | What was done |
|---|---|---|---|

After the table, name the bugs in the program, the places that remained a
suspicion, and what wasn't reviewed. The number of findings says nothing about
how much better the suite became: what matters is which bugs it now catches.
