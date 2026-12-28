"""``TenantScope`` — bind the request's tenant from its verified access token.

The HTTP half of the tenant scope (:mod:`sandloom.core.tenant` holds the ORM guard
and the context it enforces): a FastAPI dependency that resolves the tenant
from the ``X-Tenant-Id`` selector and the signed ``tenant_id`` / ``org_id`` /
``tenant_ids`` claims, rejects a revoked token, and binds the tenant context
for the endpoint's whole scope. It reads the bearer through
``sandloom.core.auth``, so it lives in the auth & HTTP layer (ADR-0007);
``sandloom.core.di`` re-exports it.
"""

from __future__ import annotations

import uuid
from collections import OrderedDict
from collections.abc import AsyncGenerator
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from sandloom.core.auth import claims_view as _claims_view
from sandloom.core.auth.bearer import bearer_claims, bearer_token_and_claims
from sandloom.core.auth.verification import ensure_token_not_revoked
from sandloom.core.tenant_context import _current_tenant

#: ``code`` of the 400 a request without a resolvable tenant gets.
TENANT_REQUIRED = "tenant_required"
#: ``code`` of the 403 for a selected tenant the access token does not list
#: (the name the shared authorization atoms use for the same refusal).
TENANT_NOT_AUTHORIZED = "tenant_not_authorized"
#: ``code`` of the 403 in ``TENANCY_MODE=single`` for a selector or a token
#: tenant that is not the configured one (also the shared authorization atoms'
#: name for the same refusal).
TENANT_MISMATCH = "tenant_mismatch"


class TenantSelectionError(HTTPException):
    """A tenant selection the request cannot be served with (400 / 403): the
    ``detail`` says what the client does about it, ``code`` is stable."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


#: The ``400 tenant_required`` text of a ``MissingTenantError`` that reached the
#: request boundary. The route bound no tenant (a server-side fault), so no
#: header the client sends changes the answer and the text does not offer one.
BOUNDARY_TENANT_REQUIRED_DETAIL = (
    "tenant context required: this route bound no tenant; "
    "it needs a tenant scope (a fix on the server, not in the request)"
)


def tenant_required_detail(header: str) -> str:
    """The ``400 tenant_required`` text of a ``TenantScope`` that reads
    ``header`` as its selector."""
    return (
        "tenant context required: select an organization by sending "
        f"the {header} header with an organization id that the access token lists"
    )


def tenant_required_error(header: str) -> TenantSelectionError:
    return TenantSelectionError(
        status.HTTP_400_BAD_REQUEST, TENANT_REQUIRED, tenant_required_detail(header)
    )


def TenantScope(  # dependency factory, reads like a type
    *,
    header: str = "X-Tenant-Id",
    claim_keys: tuple[str, ...] = ("tenant_id", "org_id"),
    required: bool = True,
) -> Any:
    """FastAPI dependency that binds the request's tenant for its whole scope.

    Resolves the tenant id from the ``X-Tenant-Id`` header, else a JWT claim
    (``tenant_id``/``org_id``). Binds the contextvar before the endpoint runs and
    resets it afterwards, so ``scoped()`` / automatic enforcement see it. With
    ``required`` (default) a missing tenant is a 400; otherwise it yields
    ``None`` and leaves the context unbound.

    Usage::
        async def handler(tenant: Annotated[UUID, TenantScope()]):
            ...
    """

    async def _dep(request: Request) -> AsyncGenerator[uuid.UUID | None, None]:
        token, claims = bearer_token_and_claims(request)
        if claims:
            # A token issued before a revocation (e.g. membership removal) must
            # not keep selecting a tenant from its stale ``tenant_ids`` claim.
            await ensure_token_not_revoked(request, claims)
        else:
            claims = {}
        try:
            tid = _resolve_tenant(request, header, claim_keys, claims, token)
        except HTTPException as exc:
            # ADR-0014 decision 3: a grant the trusted view dropped because
            # the token predates the claim policy is a refresh (401), and one
            # issuer and verifier disagree on is a 503; never a denial.
            policy_error = _grant_policy_error(claims)
            if exc.status_code in (400, 403) and policy_error is not None:
                raise policy_error from exc
            raise
        if tid is None and required:
            policy_error = _grant_policy_error(claims)
            if policy_error is not None:
                raise policy_error
        if tid is None:
            if required:
                raise tenant_required_error(header)
            yield None
            return
        token_var = _current_tenant.set(tid)
        try:
            yield tid
        finally:
            _current_tenant.reset(token_var)

    # Read by create_app's gate-order check (SANDLOOM-B007).
    _dep.__sandloom_binds_tenant__ = True  # type: ignore[attr-defined]
    return Depends(_dep)


def _grant_policy_error(claims: dict[str, Any]) -> HTTPException | None:
    """The 401 / 503 of a ``tenant_ids`` grant the trusted view removed for
    a reason a refresh or a retry may change, else ``None``."""
    reasons = _claims_view.untrusted_reasons(claims)
    return _claims_view.outdated_or_mismatch(reasons.get("tenant_ids"))


def _resolve_tenant(  # noqa: C901
    request: Request,
    header: str,
    claim_keys: tuple[str, ...],
    claims: dict[str, Any] | None = None,
    token: str | None = None,
) -> uuid.UUID | None:
    raw = request.headers.get(header)
    selected = _parse_uuid(raw) if raw else None
    if claims is None:
        token, claims = bearer_token_and_claims(request)
        claims = claims or {}
    granted, keyed, preferred = _claimed_tenants(claims, claim_keys, token)

    request_core = getattr(request.app.state, "core", None)
    request_settings = getattr(request_core, "settings", None)
    mode = getattr(request_settings, "tenancy_mode", "multi")
    canonical = getattr(request_settings, "single_tenant_id", None)

    if mode == "single":
        if canonical is None:  # Settings validation normally makes this impossible.
            raise RuntimeError(
                "TENANCY_MODE=single requires a configured SINGLE_TENANT_ID"
            )
        if not isinstance(canonical, uuid.UUID):
            canonical = uuid.UUID(str(canonical))
        if selected is not None and selected != canonical:
            raise TenantSelectionError(
                status.HTTP_403_FORBIDDEN,
                TENANT_MISMATCH,
                "tenant does not match the configured tenant",
            )
        if (granted or keyed) and canonical not in granted and canonical not in keyed:
            raise TenantSelectionError(
                status.HTTP_403_FORBIDDEN,
                TENANT_MISMATCH,
                "token tenant does not match the configured tenant",
            )
        return canonical

    if selected is not None:
        if selected not in granted and selected not in keyed:
            raise TenantSelectionError(
                status.HTTP_403_FORBIDDEN,
                TENANT_NOT_AUTHORIZED,
                f"the organization in {header} is not listed by the access "
                "token; if the user joined or created it after the token was "
                "issued, refresh the access token or log in again",
            )
        return selected

    if preferred is not None:
        return preferred
    # No ``claim_keys`` claim (else ``preferred`` is set): ``granted`` is all.
    if len(granted) == 1:
        return next(iter(granted))
    if len(granted) > 1:
        raise TenantSelectionError(
            status.HTTP_400_BAD_REQUEST,
            TENANT_REQUIRED,
            f"{header} is required when the token grants multiple tenants",
        )
    return None


def _tenant_claims(request: Request) -> dict[str, Any]:
    return bearer_claims(request) or {}


#: Bound of :data:`_parsed_tenant_ids` (as the verified-token cache).
_TENANT_IDS_MEMO_SIZE = 2048
#: verified access token -> its parsed ``tenant_ids`` claim. A verified token's
#: claims are immutable, so the parse (≈ 0.7 µs per id, up to
#: ``TENANT_CLAIMS_MAX_ORGANIZATIONS`` ids) runs once per token, not per
#: request. Only a fully valid list is remembered: a malformed (but signed)
#: entry is re-parsed — and answers ``400`` — on every request.
_parsed_tenant_ids: OrderedDict[str, frozenset[uuid.UUID]] = OrderedDict()


def _granted_tenant_ids(values: Any, token: str | None) -> frozenset[uuid.UUID]:
    # No grant in THESE claims: nothing, whatever the memo holds for the
    # token. The trusted view drops ``tenant_ids`` from a token that does not
    # prove its policy (no ``cpv``, or a mismatch), so the memo's earlier
    # parse is no longer this token's grant (ADR-0014 decision 4).
    if not values or not isinstance(values, (list, tuple, set)):
        return frozenset()
    memo: dict[str, frozenset[uuid.UUID]] = _parsed_tenant_ids
    if token is not None:
        cached = memo.get(token)
        if cached is not None:
            if isinstance(memo, OrderedDict):
                memo.move_to_end(token)
            return cached
    parsed = frozenset(_parse_uuid(str(value)) for value in values)
    if token is not None and _TENANT_IDS_MEMO_SIZE > 0:
        if token not in memo:
            while len(memo) >= _TENANT_IDS_MEMO_SIZE:
                if isinstance(memo, OrderedDict):
                    memo.popitem(last=False)
                else:
                    memo.pop(next(iter(memo)), None)
        memo[token] = parsed
        if isinstance(memo, OrderedDict):
            memo.move_to_end(token)
    return parsed


def _claimed_tenants(
    claims: dict[str, Any], claim_keys: tuple[str, ...], token: str | None = None
) -> tuple[frozenset[uuid.UUID], tuple[uuid.UUID, ...], uuid.UUID | None]:
    """``(tenant_ids grant, claim_keys tenants, preferred)`` of ``claims``.

    ``token`` — the verified access token ``claims`` were decoded from — keys
    the parse memo; pass ``None`` for claims of any other origin.
    """
    keyed: tuple[uuid.UUID, ...] = ()
    for key in claim_keys:
        value = claims.get(key)
        if value:
            keyed = (*keyed, _parse_uuid(str(value)))
    granted = _granted_tenant_ids(claims.get("tenant_ids", ()), token)
    return granted, keyed, keyed[0] if keyed else None


def _parse_uuid(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid tenant id",
        ) from exc


__all__ = ["TenantScope"]
