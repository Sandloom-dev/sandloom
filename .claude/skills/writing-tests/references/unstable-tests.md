# A flaky or hanging test

Treat a random failure as a bug until the cause is found. The cause may be in the
program itself. A successful retry doesn't explain it.

## Order

1. Save the output: the test's name, the message, the machine, the order of
   tests, the seed, what was running alongside.
2. Read the test's code and find what it assumes has already happened although
   nobody promised that. Hints:

   | How it fails | Where to look |
   |---|---|
   | Passes alone, fails with others; different tests fail | Shared state: a file, a port, the environment. Often an earlier test is to blame |
   | Only under load or in CI | A sleep or a timeout meant for an idle machine |
   | With some seeds | Random data, the order in a set |
   | At midnight, in another time zone | The real clock |
   | Hangs | A thread died while the test waits for it, or the event happened before anyone started waiting for it |
   | No cause in the test | A race in the program itself: fix the program, not the test |

3. Reproduce it: hold the operation at the right place and release it from the
   test, or add a temporary sleep. It didn't fail: the guess isn't confirmed, but
   it isn't disproved either. Try another order of events.
4. Fix the cause: wait for the right event, give the test its own state or remove
   the dependency. With the same order of events the test must pass. Keep that
   order in the test, remove the temporary sleep.
5. The cause wasn't found or didn't reproduce: write exactly that and attach the
   output. Don't raise the timeout, don't add a retry and don't call the test
   fixed.

## If repeats are needed

Repeat only when reading the code didn't help. Two successful runs prove nothing:
if the test failed in one case out of N, about 3 × N successes in a row are
needed under the same conditions. Limit the total time and the number of
processes, and stop at the first failure. Don't write loops that create processes
themselves: a mistake in such a loop can take over the whole machine.
