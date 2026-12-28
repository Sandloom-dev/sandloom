# Moving, merging and deleting tests

A lost check is invisible: the run stays green. That is why the list is made
before the edit.

1. Write down every check of the old test, not only its name: comparisons,
   waiting for a state, the exit code, output, leftover processes and files. Find
   out from the history whether the test was added together with a bug fix.
2. Fill in the table:

   | What was checked | Where it is checked now |
   |---|---|
   | exit code 130 after a cancel | `cancel_returns_130` |
   | child processes ended | stays in the old test |

3. If there is no replacement, write it first or keep the old test. Name a check
   that lost its meaning in the report, together with the reason.
4. For every moved check, break the code as in step 5 of the main order. Both the
   old test and the new one must fail. Only the old one failed: there is no
   replacement.
5. Delete the old test and run the affected ones, and everything before handing
   over.
6. Compare the lists of names before and after and the number skipped. The
   difference must match the table.

In real tests keep what the system can break, and move checks of decisions into
the fast ones.
