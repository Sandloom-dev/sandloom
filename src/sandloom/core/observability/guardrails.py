"""Security & guardrail utilities (Phase K).

Features introduced:
- Redaction helper for structured logging
- Safe task wrapper to isolate failures
- Simple execution time & size guards (extensible)
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any, Protocol, TypeVar, cast

from sandloom.core.url_mask import mask_query_secrets, mask_url_userinfo

# pyright: reportUnknownVariableType=false

logger = logging.getLogger("sandloom.core.observability.guardrails")

T = TypeVar("T")

# Matched as case-insensitive SUBSTRINGS of a key name, so compound fields like
# ``db_password``, ``x-api-key``, ``client_secret``, ``stripe_secret_key`` and
# ``set-cookie`` are caught too. Over-redaction is acceptable; under-redaction
# leaks credentials into logs/audit.
SENSITIVE_KEYS = {
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "authorization",
    "auth",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "cookie",
}


#: Name segments that mark a credential setting (``JWT_SECRET``,
#: ``SMTP_PASSWORD``, ``INTERNAL_API_TOKEN``, ``JWT_PRIVATE_KEY``,
#: ``SENTRY_DSN``, ...). Shared by ``sandloom config dump`` and the log
#: redactor so the two agree on what a secret setting is.
_SECRET_SEGMENTS = frozenset(
    {
        "SECRET",
        "SECRETS",
        "PASSWORD",
        "PASSWD",
        "TOKEN",
        "DSN",
        "PRIVATE",
        "CREDENTIALS",
    }
)
#: Segments that make a matching name NOT a credential (public keys, hashing
#: parameters, key ids).
_PUBLIC_SEGMENTS = frozenset({"PUBLIC", "HASH", "KID"})
#: Public verification keys keyed by service (``RPC_SERVICE_KEYS``, ...).
_PUBLIC_NAMES = frozenset({"RPC_SERVICE_KEYS", "RPC_SERVICE_DH_KEYS"})
#: Qualifiers that make a trailing ``KEY`` a lookup key, not a credential
#: (``operation_key``, ``idempotency_key``, ``dedupe_key`` in audit data and
#: log extras).
_LOOKUP_KEY_QUALIFIERS = frozenset(
    {"OPERATION", "IDEMPOTENCY", "DEDUPE", "CLAIM", "MARK", "CACHE"}
)
_SPLIT_NON_ALNUM = re.compile(r"[^A-Z0-9]+")


def is_secret_name(name: str) -> bool:
    """Whether a setting (or JSON option) called ``name`` holds a credential.

    Judged by ``_``/``-``-separated name segments: a credential segment
    (``SECRET``, ``TOKEN``, ``DSN``, ...) or a trailing ``KEY``/``KEYS``
    (``TWOFA_ENCRYPTION_KEY``) marks a secret, unless a public segment
    (``PUBLIC``, ``HASH``, ``KID``), a known public name or a lookup-key
    qualifier (``OPERATION_KEY``, ``IDEMPOTENCY_KEY``) says otherwise.
    This is the rule ``sandloom config dump`` redacts by.
    """
    upper = str(name).upper()
    if upper in _PUBLIC_NAMES:
        return False
    parts = [p for p in _SPLIT_NON_ALNUM.split(upper) if p]
    if any(p in _PUBLIC_SEGMENTS for p in parts):
        return False
    if any(p in _SECRET_SEGMENTS for p in parts):
        return True
    if parts and parts[-1] in {"KEY", "KEYS"}:
        return len(parts) < 2 or parts[-2] not in _LOOKUP_KEY_QUALIFIERS
    return upper.endswith("ACCESS_KEY_ID")


@lru_cache(maxsize=2048)
def _is_sensitive(key: str) -> bool:
    """Whether the log redactor masks the value of ``key``.

    Either rule suffices: a :data:`SENSITIVE_KEYS` substring (broad, catches
    ``x-api-key`` or ``set-cookie``) or :func:`is_secret_name`, so every key
    ``sandloom config dump`` masks is masked in logs too.
    """
    # Normalize separators so ``x-api-key`` matches the ``api_key`` marker.
    low = key.lower().replace("-", "_")
    return any(marker in low for marker in SENSITIVE_KEYS) or is_secret_name(key)


def is_sensitive_key(key: str) -> bool:
    """Public: True if a field/attribute name looks like it holds a secret.

    A superset of :func:`is_secret_name`: the log redactor masks at least
    every setting ``sandloom config dump`` redacts.
    """
    return _is_sensitive(key)


# Free-text scrubbing (log messages, exception text, tracebacks). Key-based
# redaction cannot see inside an f-string, so these patterns catch the common
# shapes secrets take in prose.
#
# The url credentials and the secret-named query values are masked by
# ``sandloom.core.url_mask`` (the masker of ``sandloom config``, ``sandloom
# doctor`` and the migration logs too; its docstring has the rules): one pattern
# for all of them. ``scrub_text`` runs it last, after the ``key=value`` pairs.
_PROVIDER_SECRET = re.compile(
    r"\b(?:sk_(?:live|test)_|rk_(?:live|test)_|whsec_)[A-Za-z0-9_]+"
)
# SQLAlchemy appends "[parameters: (...)]" with the BOUND values to statement
# errors — emails, tokens, password hashes. Drop the whole block.
_SQL_PARAMETERS = re.compile(r"\[parameters: .*?\](?=\s*(?:\n|\(Background|$))", re.S)
_BEARER = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9\-._~+/]+=*")
# The key may only START at a word boundary of the ``[\w-]`` run (lookbehind)
# and its prefix is lazy. Without the lookbehind the engine retried the match
# from every position of every word (each retry rescanning the rest of the
# word for a keyword) — quadratic on long identifiers / tracebacks. The
# leftmost match of the old pattern always started at the run start anyway
# (``[\w-]*`` absorbs any prefix) and the greedy suffix runs to the run end in
# both, so the matches — and the output — are identical.
_KEY_VALUE = re.compile(
    r"(?i)(?P<key>(?<![\w\-])[\w\-]*?(?:password|passwd|pwd|secret|token|"
    r"api[_\-]?key|authorization|credential|private[_\-]?key|cookie)[\w\-]*)"
    r"(?P<sep>[\"']?\s*[=:]\s*[\"']?)(?P<value>[^\s,;&\"'\)\]}]+)"
)
# Cheap substring prefilters (ASCII text only: under re.IGNORECASE a few
# non-ASCII letters case-fold onto ASCII — e.g. U+212A KELVIN SIGN matches
# ``k`` — which ``str.lower`` does not reproduce, so non-ASCII text always runs
# every pattern). A pattern whose mandatory literal is absent cannot match.
_KEY_VALUE_MARKERS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api",
    "authorization",
    "credential",
    "private",
    "cookie",
)
#: Module declarations whose key matches a secret marker but whose value is
#: a boolean, never a credential (``issues_tokens=True`` in a SANDLOOM-B035
#: refusal). Only the exact key with a ``True``/``False`` value is kept: any
#: other value under it, and every other key, is still masked.
_DECLARATION_KEYS = frozenset({"issues_tokens"})
_DECLARATION_VALUES = frozenset({"true", "false"})


def _mask_value(match: re.Match[str]) -> str:
    """``key<sep>***``, except a declaration's boolean (kept as written)."""
    if (
        match["key"].lower() in _DECLARATION_KEYS
        and match["value"].rstrip(".").lower() in _DECLARATION_VALUES
    ):
        return match[0]
    return f"{match['key']}{match['sep']}***"


_NON_SPACE_RUN = re.compile(r"\S+")


def _mask_token_userinfo(match: re.Match[str]) -> str:
    """The userinfo of a url that is one word, masked (any other word as written)."""
    word = match[0]
    return mask_url_userinfo(word, keep_user=False) if "://" in word else word


def _mask_url_words(text: str) -> str:
    """The credentials of every url that is one word of ``text``, masked."""
    return _NON_SPACE_RUN.sub(_mask_token_userinfo, text) if "://" in text else text


def scrub_text(text: str) -> str:
    """Redact secrets embedded in free text (messages, exception strings).

    Masks the value of a secret-named query parameter (``?password=``,
    ``&sig=``, ...), the credentials of every url that is one word, SQL
    bound-parameter blocks, bearer tokens, ``<secret-ish key>=<value>`` pairs,
    then DSN credentials of the whole line
    (``scheme://user:pass@`` -> ``scheme://***@``; the userinfo runs to the last
    ``@`` of the line, so a password with a raw ``@`` is hidden whole, and the
    secrets in front of it are gone already, so the run does not eat their
    names). The url words go before the ``key=value`` pairs: a pair's value
    stops at ``,``, ``;``, ``&`` or a quote, all of which a password may hold, and
    ``SECRET_URL=postgresql://u:a,b@h`` would print ``,b@h`` after it. See
    :mod:`sandloom.core.url_mask`. Best-effort and never raises.
    """
    if not text:
        return text
    try:
        out = text
        if "=" in out:
            out = mask_query_secrets(out)
        out = _mask_url_words(out)
        if any(
            prefix in out
            for prefix in ("sk_live_", "sk_test_", "rk_live_", "rk_test_", "whsec_")
        ):
            out = _PROVIDER_SECRET.sub("***", out)
        if "[parameters: " in out:
            out = _SQL_PARAMETERS.sub("[parameters: ***]", out)
        if not out.isascii():
            out = _BEARER.sub(r"\1 ***", out)
            out = _KEY_VALUE.sub(_mask_value, out)
        else:
            low = out.lower()
            if "bearer" in low:
                out = _BEARER.sub(r"\1 ***", out)
                low = out.lower()
            if any(marker in low for marker in _KEY_VALUE_MARKERS):
                out = _KEY_VALUE.sub(_mask_value, out)
        if "://" in out:
            out = mask_url_userinfo(out, keep_user=False)
        return out
    except Exception:  # pragma: no cover  # noqa: BLE001 - redaction must never break logging
        return text


def redact(obj: Any) -> Any:
    """Recursively redact sensitive values in common containers.

    Rules: if key (case-insensitive) in SENSITIVE_KEYS -> value replaced with "***".
    Strings longer than 2048 chars truncated for safety.
    Non-collection objects returned as-is.
    """
    try:
        if isinstance(obj, dict):
            obj_dict = cast(dict[str, Any], obj)
            new_dict: dict[str, Any] = {}
            for k_obj, v_obj in obj_dict.items():
                key_str: str = str(k_obj)
                new_dict[key_str] = "***" if _is_sensitive(key_str) else redact(v_obj)
            return new_dict
        if isinstance(obj, list):
            return [redact(v) for v in obj]
        if isinstance(obj, tuple):
            return tuple(redact(v) for v in obj)
        if isinstance(obj, set):
            return {redact(v) for v in obj}
        if isinstance(obj, str) and len(obj) > 2048:
            return obj[:2048] + "…"  # truncate long strings
        return obj
    except Exception:  # pragma: no cover  # noqa: BLE001 - redaction must never break logging
        return "<redaction-error>"


class TaskErrorPolicy(Protocol):  # pragma: no cover - structural protocol
    def __call__(self, exc: BaseException) -> None: ...


def log_and_swallow(exc: BaseException) -> None:
    logger.error("Safe task exception: %s", exc, exc_info=True)


def raise_after_log(exc: BaseException) -> None:
    logger.error("Safe task exception (re-raised): %s", exc, exc_info=True)
    raise exc


async def safe_task(
    func: Callable[[], Awaitable[T]],
    *,
    on_error: TaskErrorPolicy = log_and_swallow,
    time_budget: float | None = None,
) -> T | None:
    """Execute async callable isolating errors & optional time guard.

    - Catches all exceptions -> dispatches to `on_error`
    - If time_budget set (seconds) and execution exceeds, logs warning
    - Returns result or None on failure
    """
    start = time.perf_counter()
    try:
        res = await func()
    except Exception as exc:  # noqa: BLE001 - reported through on_error
        on_error(exc)
        return None
    elapsed = time.perf_counter() - start
    if time_budget is not None and elapsed > time_budget:
        logger.warning(
            "Safe task exceeded time budget %.3fs (%.3fs)", time_budget, elapsed
        )
    return res


def enforce_max_size(name: str, value: Any, max_bytes: int) -> Any:
    """Ensure a value's encoded representation doesn't exceed max_bytes.

    Returns original value; raises ValueError if serialized size limit exceeded.
    Currently uses UTF-8 for string-like values and repr() for others.
    """
    if isinstance(value, str | bytes):
        size = len(value.encode("utf-8") if isinstance(value, str) else value)
    else:
        size = len(repr(value).encode("utf-8"))
    if size > max_bytes:
        raise ValueError(f"{name} exceeds max size {max_bytes} bytes (got {size})")
    return value


__all__ = [
    "redact",
    "scrub_text",
    "is_secret_name",
    "is_sensitive_key",
    "safe_task",
    "enforce_max_size",
    "log_and_swallow",
    "raise_after_log",
]
