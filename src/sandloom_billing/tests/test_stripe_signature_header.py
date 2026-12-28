"""Stripe-Signature with non-ASCII bytes is a clean rejection (review hand-off).

The ``v1=`` candidates come straight from a request header (latin-1 decoded):
``hmac.compare_digest(str, str)`` raised ``TypeError`` on a non-ASCII one, so
a forged header answered 500 instead of the signature error.
"""

from __future__ import annotations

import pytest

from sandloom_billing.psp import (
    StripeSignatureError,
    sign_stripe_payload,
    verify_stripe_signature,
)

_FIXED_TS = 1_700_000_000


def test_non_ascii_signature_candidate_is_a_mismatch() -> None:
    forged = "\xe9" * 64
    header = f"t={_FIXED_TS},v1={forged}"
    with pytest.raises(StripeSignatureError, match="mismatch"):
        verify_stripe_signature(b"{}", header, "whsec_test", now=_FIXED_TS)


def test_valid_signature_still_verifies() -> None:
    header = sign_stripe_payload(b"{}", "whsec_test", timestamp=_FIXED_TS)
    verify_stripe_signature(b"{}", header, "whsec_test", now=_FIXED_TS)
