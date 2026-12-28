# Ledger delta: A1 pure integration test moves (a1-moves)

Pure integration tests that require bundled batteries moved from `tests/integration/` to
`tests/integration/with_batteries/` so battery-free lanes skip them cleanly. Only the recorded test
node IDs changed; no guarantee statement, enforcing assertion, or residual-risk requirement changed.

| Id | Disposition |
| --- | --- |
| G-AUTH-01 | Changed (path move only): `tests/integration/test_review_hardening.py::test_guard_rejects_token_without_access_type` moved to `tests/integration/with_batteries/test_review_hardening.py::test_guard_rejects_token_without_access_type`. |
| G-AUTH-02 | Changed (path move only): `tests/integration/test_review_hardening.py::test_decode_token_requires_exp` moved to `tests/integration/with_batteries/test_review_hardening.py::test_decode_token_requires_exp`. |

No guarantee, enforcing assertion, or residual-risk requirement is removed.
