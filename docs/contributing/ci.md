---
title: CI profiles and minute budget
type: reference
---

# CI profiles and minute budget

Automatic PR validation uses checks selected by changed area. Every
change still needs the [owner's final review and manual merge](branches.md).
The required `CI required` check blocks merging until the selected suites pass.
The final merge remains manual and restricted to the owner.

## Required merge check

`ci.yml` is the single PR entry point. It selects suites by changed paths and
calls the documentation, package, architecture, admin and dependency-review
workflows as reusable jobs, so those suites do not run twice.

The final **CI required** job runs even when an earlier job fails or is skipped.
It requires the classifier and policy checks to succeed, then verifies that every
selected suite succeeded. A failure, cancellation, missing result or unexpected
skip blocks the merge. Unrelated suites can be skipped. Heavy full-validation
jobs remain opt-in; selecting this check in branch protection does not launch
extra test runs. The result is accepted only from the GitHub Actions app.

`main` does not require a fresh rebuild merely because another PR merged first
(`strict: false`). It still requires a successful check for the PR's current
commit, and the owner reviews compatibility with the current `main`.

## Automatic PR checks

| Changed area | Checks |
| --- | --- |
| Every PR | Workflow-policy regressions, reviewed source allowlist, credential-pattern scan; the agent-context, guarantee-ledger, Pages-workflow and generated-docs tests (they cover `AGENTS.md`, `.claude/**`, `docs/adr/**` and the baselines, which select no other job); change classification |
| Backend source/tests, migrations, package/build code or dependencies | Static gates, fast backend suite on Python 3.12, the SQLite lane (`second-db-test-lane`) and the skip ledger, production image build only when something the image is built from changed (see below); package checks for their declared paths |
| The kernel, tests, tooling, driver packages or dependencies (the `kernel` area: the backend paths less the bundled modules `src/sandloom_*`) | The kernel suites without module packages (`kernel-without-batteries`) and, in a job of its own that runs in parallel, without Redis and without asyncpg (`kernel-without-redis`), the Redis driver package's tests and types (`redis-drivers`), the Celery driver package's wheel, style and types (`celery-drivers`). A PR that changes only a bundled module skips them |
| The admin console, the bundled modules, the standard composition, migrations, the SDK, or the kernel code the export script imports (`admin/scripts/export_openapi.py`: all of `src/sandloom` but `core/archcheck`, `core/testing`, `core/tests` and `core/cli` apart from `generation_input.py`) and dependencies | Admin contract drift and the admin workflow (a positive path list in `ci.yml`; the other kernel code does not select them) |
| Documentation, website, tutorial examples, SDK or documentation tooling | Strict site build, stale-symbol lint and website acceptance tests |
| Example applications | All five example applications' gates and migrations |
| Deployment profiles | Compose/observability validation and production image build (the image build is gated on what the image is built from, see below) |
| Benchmark code | Benchmark security tests and load-harness negative controls |

An update to `tools/packaging/public-source.json` alone does not run the full
backend or rebuild packages. The always-running workflow-policy job checks the
source selection. CI configuration changes have dedicated regression tests and exercise the
regular PR suites. Manual full-validation jobs remain opt-in.

Normal PR backend tests use Python 3.12, without coverage or `slow` tests.
They run in two parts of one seed: `--sandloom-shard=1/2` and `2/2`, with the
run id as the seed. Each part runs half the test files on its own runner.
Together they run the whole fast suite, split by file as xdist already does.
Rerunning a failed part keeps the run id, and so the split.
The Python 3.11/3.13/3.14 compatibility runs, coverage, serial in-process isolation suite,
generated-app quickstart/recipes/split checks and live microservices smoke run
in full validation. Those omissions from the PR profile are intentional; its
green result is not evidence that full release validation passed.

PostgreSQL is the mandatory database lane: `backend-tests` runs everything
on it. `second-db-test-lane` runs on SQLite files: the standard modules'
suites, the examples' tests and an application from `sandloom new`. A test
may skip there for a feature SQLite lacks (`skip_unless_db_feature`). Each
lane uploads a skip ledger: `backend-tests` and `examples` for PostgreSQL,
`second-db-test-lane` for SQLite. The lane runs its modules step with backend
changes and its examples step with example changes: each ledger has its
PostgreSQL counterpart. The `skip-ledger` job fails when a test was skipped on
every lane ([the skip ledger](../reference/testing.md#the-skip-ledger)). Only
`tools/ci/skip_ledger_allowlist.json` excuses one, with a reason. Full
validation collects every suite; there an allowlist entry that matches no
test fails too (`--strict-allowlist`).

`redis-drivers` and `celery-drivers` run their driver package's tests against
a real Redis. The conformance kits are included. The tests run on the
package's built wheel (`--no-sync`, so the editable source never replaces it). A Redis that is
down fails those lanes instead of skipping (`SANDLOOM_REDIS_REQUIRED`,
`SANDLOOM_CELERY_REQUIRED`). Each uploads a skip ledger, lanes `redis` and
`celery`, that the `skip-ledger` job reads.

The production image build (`docker-build`) runs when the `changes` job reports
`image`. That is a change to a file `deploy/docker/Dockerfile` copies or runs:
dependency files, migrations, `tools/packaging`, and `src/` or `packages/`
outside their `tests/` directories. A change to tests alone does not rebuild
the image. A full validation always builds it.

The kernel lane is two jobs that run in parallel (the PR waits for the slower
one). `kernel-without-batteries` runs the kernel's own test suites in a venv with
the `sandloom` package alone (ADR-0012). It also runs
the replaceability fixtures in `tests/integration/replaceability`. There,
test modules replace the bundled modules, in one process and split.
`tools/ci/no_batteries.py` hides the bundled modules from every import, the
checkout's `src/` included. It deselects what another job runs whole.
`kernel-without-redis` runs `test_nested_units_match_the_oracle_at_length`
(82 s per parameter). The test is marked `slow` and a PR's `backend-tests`
filters `slow`. So the run that names it and filters no marker is the PR job
that runs it. A policy test refuses a slow-marked deselect that no such job
runs. `backend-tests` runs `test_architecture_checker_runs_without_violations`. The
`workflow-policy` job runs five files of `tests/architecture` on every PR (the
CI-policy and docs-generator ones: see the `--deselect` list in `ci.yml`).
A kernel test that needs a bundled module belongs
in `tests/integration/with_batteries` or in the module's own tests.
`tools/ci/no_batteries_pending.json` lists the tests still waiting to move.
It is empty and stays empty: an entry outside the ceiling in
`tools/ci/no_batteries.py` fails the job. A listed test that passes without
the bundled modules fails it too, as does an entry whose test is gone.
Locally:

```bash
uv venv .venv-kernel
uv export --frozen --only-group dev --no-hashes --no-emit-project > /tmp/dev-req.txt
uv pip install --python .venv-kernel/bin/python -e "packages/sandloom[postgres,redis,celery,check,fast,sqlite,sentry]" -e packages/sandloom-redis -e packages/sandloom-celery -r /tmp/dev-req.txt
.venv-kernel/bin/python tools/ci/no_batteries.py install
.venv-kernel/bin/python -m pytest -n auto --dist loadfile -p tools.ci.no_batteries src/sandloom/core/tests tests/sdk tests/architecture tests/integration/replaceability
```

The kernel wheel names no Redis (ADR-0016). The second job,
`kernel-without-redis`, builds the same venv. It then uninstalls the Redis
client, both driver packages (`sandloom-celery` brings that client through
`celery[redis]`), `celery` and `kombu`. It asserts that none of those names
imports. The suite then selects the kernel's `memory` drivers (`conftest.py`),
and the test harness loads no family. `tools/ci/no_redis.py` refuses the run
while a Redis name imports. The job runs four things:

1. Collect-only over every kernel suite in that venv. A test module that
   imports Redis or Celery at module level fails the collection, and so does a
   stale pending entry.
2. Every file `tools/ci/no_redis_pending.json` names, read when the step runs,
   so a shrinking list shrinks the job. Their other tests must pass without
   Redis.
3. `test_no_redis.py` and `test_no_batteries.py`, the two ratchets.
   `test_no_redis.py` also scans the kernel test files for a Redis or Celery
   import anywhere in the file, a test body included. It fails on a file the
   pending list does not name.
4. The nested-units oracle test at length, named by its test id (see above).

The scan and the collect-only pass guard against a new kernel test that needs
Redis. The remaining kernel tests run in `kernel-without-batteries`, which has
the driver packages installed and selects memory drivers. A kernel test that
fails without Redis but imports nothing is not caught by the second job. The
job ends with the SQLite boot without asyncpg, below.

`tools/ci/no_redis_pending.json` would list the kernel tests that need a Redis
or Celery driver. A listed file is not collected, and a listed test is a strict
xfail. Like the batteries list it is empty and stays empty: both ceilings in
the tool are 0. A test that needs a driver runs on the kernel's `memory`
drivers or moves to `packages/sandloom-redis/tests` or
`packages/sandloom-celery/tests`. The job sets `INFRA={}`: the `.env.test`
`INFRA` states Redis urls and timeouts, which the `memory` drivers refuse as
unknown options. Locally, after the commands above:

```bash
uv pip uninstall --python .venv-kernel/bin/python redis hiredis sandloom-redis sandloom-celery celery kombu
export INFRA='{}'
.venv-kernel/bin/python -m pytest --collect-only -qq --no-cov -p no:xdist -p tools.ci.no_batteries -p tools.ci.no_redis src/sandloom/core/tests tests/sdk tests/architecture tests/integration/replaceability
pending=$(.venv-kernel/bin/python -c "from tools.ci.no_redis import load_pending; print(*sorted({t.split('::', 1)[0] for t in load_pending()[1]}))")
.venv-kernel/bin/python -m pytest -n auto --dist loadfile --no-cov -p tools.ci.no_batteries -p tools.ci.no_redis $pending tests/architecture/test_no_redis.py tests/architecture/test_no_batteries.py
```

The package checker also runs the test harness in a venv with the kernel wheel
and its `testing` and `sqlite` extras alone
(`tools/packaging/check_package_distributions.py`). Two xdist workers each run
on their own SQLite database, with no Redis client and no family.

The same checker reads the built kernel wheel and refuses a Redis or Celery
leak. It fails on three things:

- a `.py` file that imports `redis`, `aioredis`, `celery` or `kombu`. One
  guarded import in `sandloom dev` is the named exception;
- a Redis wire command or a Lua call as a code string;
- a base requirement on `asyncpg`, a Redis client or a driver package.

Only the `postgres` extra declares `asyncpg`.

A last step uninstalls `asyncpg` (the `postgres` extra) and runs
`src/sandloom/core/tests/test_postgres_extra.py` on a SQLite file. The kernel
boots without it and imports neither asyncpg nor psycopg2. It refuses a
PostgreSQL URL and names the extra (SANDLOOM-B037). Locally:

```bash
uv pip uninstall --python .venv-kernel/bin/python asyncpg
DATABASE_URL=sqlite+aiosqlite:////tmp/kernel.db SANDLOOM_TEST_DATABASE_URL=sqlite+aiosqlite:////tmp/kernel-test.db .venv-kernel/bin/python -m pytest -q --no-cov -p no:xdist -p tools.ci.no_batteries src/sandloom/core/tests/test_postgres_extra.py
```

Checks run on PRs rather than repeating the same work after a merge to `main`.
New commits cancel older runs of the same PR. Closing or merging a PR also
cancels its older Monorepo CI run without starting new test jobs. Short-lived
workflow artifacts expire after three days (the SBOM after seven, the
`ci-evidence` file of the release reuse after fourteen).

## Actions and dependency caches

JavaScript actions use Node.js 24 releases, pinned to reviewed commit SHAs
with their release versions in comments. Python and application Node.js
versions are selected separately by the setup actions.

Root dependency caches use `uv.lock` and setup-uv's Python/platform key.
Only `backend-tests` saves them, once per Python version in its matrix;
other jobs restore the same cache with `save-cache: false`. Cache misses
still install the locked dependencies normally. Concurrent full runs on the
same ref can still race to create a new key, but parallel readers within a
run do not compete to upload it. Comparative benchmarks use their separate
lock and Python selection and do not use this shared uv cache.

## Serial isolation performance

The serial pass retains every in-process test and its shuffled file order.
It runs as two shards of one seed. The two shards are disjoint and together
cover the entire selection. CI assigns whole files by estimated elapsed time,
putting the heaviest first; files without history use a test-count estimate.
Seeded variation keeps the groups from always being identical. The file and
test order **inside** a shard still comes from the original shuffle.

A leak from file A can expose itself through file B only when both share a
process. Two shuffled shards preserve a chance of meeting across releases;
do not add more isolation shards merely to cut time. The parallel Python 3.11
and 3.12 full matrices also use two whole-file shards, with their own timing
profile. Python 3.13/3.14 and the fast PR test selection are unchanged.

The optional timing profiles in `tools/ci/shard-timings-{serial,parallel}.json`
store per-file milliseconds. They start with the largest observed sums of
logged setup/call/teardown phases from full runs 47522497429, 47525809887,
and 47512216530, not a complete profile. To update them, compare multiple
full runs, remeasure the longest files and shard imbalance, and commit the
profile. Replay output includes both the seed and the profile path: use the
same checkout for a replay.

`subprocess_probe` marks only checks whose tested runtime is entirely in a
fresh child interpreter (package build/install and CLI/plugin isolation probes).
They remain in the unfiltered full matrix on Python 3.11 and 3.12; repeating
them in the parent-process isolation pass cannot expose parent runtime leaks.
The serial job prints its 25 slowest phases so later regressions are visible.
The split-conformance matrix is module-scoped: its child servers and database
connections are closed before the next test file, rather than running through
the rest of the session.

Readiness polls use a direct loopback HTTP connection rather than constructing
an HTTPX/TLS context for every poll. Child identity/nonce, early-exit, timeout
and foreign-server checks remain enforced; no production transport is changed.

## Full release validation

From GitHub Actions, choose **Full validation (manual)**, select the exact branch
or tag, and click **Run workflow**. From an authenticated terminal:

```bash
gh workflow run full-validation.yml --ref main
```

This calls the original full backend matrix (3.11, 3.12 with coverage, 3.13,
3.14), serial isolation, all example and security suites, generated-app and
deployment smoke checks, plus package, documentation, admin and data-extraction
workflows. It does not publish or deploy anything. Review every called job's
result on the exact release commit before releasing; fix failures, do not
interpret skips or an older green PR run as a completed release gate.

The full workflow also runs every Hypothesis property with all of its examples
(`HYPOTHESIS_PROFILE=full`, set by `ci.yml` for a full validation). A pull request
and a local run use the `ci` profile, a quarter of each count (at least 20).
A test names its full count through `examples(400)` of `tests/_hypothesis_profile.py`,
and `tests/conftest.py` loads the profile. The profile is process-global
(`settings.load_profile`), so it is session-wide. In a pytest session that also
collects `src/`, such as `src/sandloom/core/tests/`, a test that names no count
drops from 100 to 25 examples under `ci`.

The authz laws (`tests/laws/test_authz_algebra_laws.py`) keep 400 examples in
every profile. Their fail-closed laws reach the assertion on few generated trees,
so a quarter of the count would barely exercise them.

The full workflow remains opt-in. Data extraction has no nightly schedule;
it can also be requested manually or with the `extraction-e2e` PR label.
Comparative load benchmarks retain their explicit manual/label opt-in.
The PyPI release workflow requests full backend validation. For a routine
release, merge after the PR gate, then run Release (PyPI) once on the selected
`main` commit. It already runs the full matrix before publishing, so a separate
manual full validation is useful only when deliberately requesting pre-merge
evidence. Dry runs retain validated artifacts without uploading; real uploads
additionally require owner approval in the `pypi` environment.

Each Python 3.12 shard reports raw coverage. The full gate requires both data
files and the combined report; the final HTML upload itself is informational.

### Reusing the PR run on the same tree

A release usually follows a PR merge. Its `validate` stage used to repeat
the jobs that PR had passed on the same tree. The release's `plan` job runs
`tools/ci/pr_evidence.py select`. It names the jobs whose green PR result
covers the release commit, and `validate` skips exactly those. A job is
reused only when all of these hold:

- the release commit is the merge commit of a PR merged into `main`;
- a `pull_request` run of `ci.yml` for that PR's head succeeded, so its
  `CI required` gate passed;
- that run's `ci-evidence` artifact records the release commit's exact git
  tree (the PR's `CI required` job writes it). If `main` moved after the PR
  run, the tree differs and nothing is reused;
- GitHub's job list for that run shows the job succeeded, every matrix entry
  included. The results come from GitHub, never from the artifact.

Only a job that runs the same commands in both profiles can be reused. The
list is `REUSABLE_JOBS` in `tools/ci/required_ci.py`. The backend matrix
always runs, with its other Pythons, coverage and slow suites. So do the
isolation shards and every full-only job.

If any condition fails, nothing is reused and every job runs: a tag on a
commit without a PR, say, or an expired artifact.
The full-validation gate accepts a skip only for the jobs the release named,
and only outside a PR. The manual umbrella (`full-validation.yml`) never
reuses.

The [local CI runner](local-ci.md) retains the full four-version matrix and
heavy backend jobs by default. It deliberately overrides `full_validation` in
its private act workflow copies and local expression context. Local job
selection (`--jobs`, `--python`) is still available. The local runner does not
cover every workflow in the manual umbrella (notably the full admin workflow
and extraction scenario); validate those separately or use the umbrella.

## Reliability regressions

The extraction probe explicitly declares its synthetic, loopback-only test
routes as public with a reason. A fast regression runs the real route-policy
startup check against the actual probe router; the full extraction scenario
also exercises it in running monolith and split services.

Hosted test-service URLs and `.env.test` use numeric loopback addresses.
Resolving `localhost` runs through the event loop's thread executor and can
exhaust the bounded Redis connect deadline when that executor is busy, even
with a healthy Redis server. This reproduced the CI connection timeout;
changing only the address to `127.0.0.1` passed with the executor still blocked.
A regression checks the service addresses. The root test bootstrap also seeds
missing `.env.test` settings when CI exports `DATABASE_URL`; previously its
early return silently omitted the test cache-connect profile. Explicit shell
values retain priority, verified by importing the real bootstrap in fresh
processes. Production cache deadlines, retry
policy and security behavior are unchanged.

The focused Redis/billing regressions and full data-extraction scenario are
verified locally. Full validation must still pass on the exact selected commit
before a release; an economical PR result does not replace that gate.

## Tests on shared test servers

Several runs share one PostgreSQL and one Redis server: xdist workers, the CI
shards, and developers or agents on one machine. A test that passes alone and
fails next to another run is a bug in the test or in the harness, never a
reason to rerun. The rules:

- **Use your own resources.** A test uses this worker's database
  (`DATABASE_URL` after the harness rewrote it) or a scratch database or Redis
  index with a unique name. It never uses the run's base
  `SANDLOOM_TEST_DATABASE_URL`: every worker of the run shares that one.
- **Assert on your own resources, not on server totals.** "How many indexes
  are free" changes while the test runs; "my index counts for me and not for a
  stranger" does not.
- **Feed a snapshot for global logic.** Code that reads the whole server
  (`CLIENT LIST`, `pg_stat_activity`) is tested with a fixed answer; the live
  server only proves the wiring.
- **Hand back what you claim.** A test or a test slot that claims an index or a
  database releases it, so runs do not leak them until `prune`.
- **No real signals across threads.** Under xdist the main thread need not be
  the one running the test: raise the interrupt where the code waits.

Before a change to the harness or a test of shared services, run the fast suite
twice at once against the same servers. Give each run its own
`SANDLOOM_TEST_OWNER`, `SANDLOOM_TEST_DATABASE_URL` and Redis indexes; both
must pass. This check found five such tests during the 0.7.0a9 release, and two
harness bugs. A scanner counted as a client of every index it read, and test
slots never handed their Redis indexes back.

## Parallel branches and shared registries

Every branch adds a file of its own under `changelog.d/` and lines to
`tools/packaging/public-source.json`. A branch never edits `CHANGELOG.md` or a
package changelog. GitHub ignores merge drivers, so two PRs adding bullets to
the same changelog went CONFLICTING each time the other merged. A fragment is a
file nobody else touches, and the release preparation folds them
(`changelog.d/README.md`). Two branches adding beside each other in
`public-source.json` used to stop a merge of `main` on a conflict.
`.gitattributes` merges it without one:

- `CHANGELOG.md` keeps git's union merge for what is still edited by hand: the
  loose bullets from before fragments, and the fold in the release PR.
- `public-source.json` is merged as data by
  `tools/packaging/merge_public_source.py`. Paths are sets, and a new path goes
  beside its nearest sibling. A key or group that both sides changed
  differently is still a conflict.

The second one needs the local git config once per clone. Worktrees share it:

```bash
python3 tools/packaging/merge_public_source.py --install
```

Without that config, git falls back to its line merge. GitHub merges PRs with
its own line merge, so merge `main` into the branch locally first.

## Generated application profiles

Full validation creates applications through a standalone kernel-only CLI,
then executes its printed instructions: dependency installation, generation,
fresh-app CI, module addition, gates, migrations and an authenticated HTTP round trip.
Bare, identity, tenancy, billing and all-battery profiles run as five parallel
jobs, each with its own PostgreSQL and Redis services. This covers the
`uvx --from sandloom` dependency handoff without serializing the five applications.

## Performance evidence

[CI performance research](ci-performance-research.md) compares measured public
workflow runs, their selected suites and their execution cost. A workflow
limit is not a timing result, and a docs-only skip is not a framework test run.

The serial isolation job depends only on the full-validation input, so it can
start alongside change classification. Its result remains mandatory in the
full-validation gate; publication still waits for all required checks.

A fixture profile on the PR #6 source (pytest shuffle seed 1234, Python 3.12) measured 429.54s:
978 database-engine preparations consumed 43.68s, subprocess calls 64.39s,
conformance setup 37.54s and full GC 19.35s. Runtime snapshot/restore overhead
was below a second. Rewriting the reset probe in raw SQL improved a small
100-reset sample only from 3.925s to 3.575s median; that experiment was not
retained because the suite-level gain did not justify extra SQL handling.

The child-only audit extends `subprocess_probe` to boot-entry-point checks,
child GC/shuffle/import tests, L1 example registration and isolated metric
probes. Mixed parent/child generator, database, networking and runtime tests
remain serial. Every marked case still runs in the unfiltered full matrix.

The repeated local serial pass completed in 393.18s (5004 passed, six skipped,
52 child-only cases deselected and one expected failure), against 429.54s
before (5037 passed, seven skipped, 18 deselected and one expected failure).
The 34-case difference is exactly the audited child-only set; all remain
in the unfiltered full matrix. Recorded subprocess calls fell from 127 to 84
and their aggregate wall time from 64.39s to 44.29s. Both runs used the same
fixture profiler and pytest shuffle seed; Hypothesis inputs and OS scheduling
were not fixed, so the whole-suite difference is an observation rather than
a guaranteed 8.5% saving on every run.
