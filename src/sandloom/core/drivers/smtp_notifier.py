"""Built-in ``smtp`` notifier driver — email delivery via the stdlib.

Constructs no client at import (the connection opens per send), so it adds no
dependency and no startup I/O. It delivers the ``email`` channel only; other
channels raise so a misconfiguration is loud rather than silently dropped. The
blocking ``smtplib`` call runs in a worker thread to stay off the event loop.

TLS: ``use_tls`` upgrades with STARTTLS under ``ssl.create_default_context()``
(certificate and hostname verified — a bare ``starttls()`` verifies nothing).
In production, credentials without ``use_tls`` are refused: the login would
send the password in clear.
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
import threading
from collections.abc import Mapping
from email.message import EmailMessage
from typing import Any, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from sandloom.core.config.settings import settings
from sandloom.core.infra.config import InstanceConfig
from sandloom.core.infra.contracts import Notification, NotifierProvider
from sandloom.core.infra.errors import (
    InfraError,
    InvalidArgument,
    PermissionDenied,
    Timeout,
    Unavailable,
    Unsupported,
)
from sandloom.core.observability.metrics_utils import safe_inc

#: This driver delivers email and nothing else.
NOTIFIER_SMTP_FEATURES = frozenset({"email"})


class NotifierOptions(BaseModel):
    """Config-shape schema for the built-in notifier drivers (``log``/``smtp``).

    The default config synthesizes the SMTP connection fields for whichever
    notifier driver is selected, so both drivers share this schema (``log``
    ignores the values, ``smtp`` uses them). All optional; ``extra="forbid"``
    rejects a typo'd key (e.g. ``hots`` for ``host``) at startup.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    from_addr: str | None = None
    #: STARTTLS on unless the instance says ``false`` (a local mail catcher);
    #: the default lives here, not in the kernel, so a provider built from its
    #: own options (``from_config``, ``override_instance``) never sends in clear
    #: by omission.
    use_tls: bool = True


class SmtpNotifierOptions(NotifierOptions):
    """SMTP-specific build-free validation; the log notifier needs no host."""

    host: str = Field(min_length=1)

    @field_validator("host", mode="before")
    @classmethod
    def _host(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


_S = TypeVar("_S", bound="SmtpNotifierProvider")


class SmtpNotifierProvider(NotifierProvider):
    """Email notifier backed by ``smtplib`` (host/port/credentials from options)."""

    contract_version = 2
    supported_features = NOTIFIER_SMTP_FEATURES
    options_schema = SmtpNotifierOptions

    @classmethod
    def from_config(cls, config: InstanceConfig) -> Self:
        return _build_smtp_notifier(cls, config)

    def __init__(
        self,
        *,
        name: str,
        driver: str,
        options: dict[str, object],
    ) -> None:
        super().__init__(name=name, driver=driver, options=options)
        self._ssl_context: ssl.SSLContext | None = None
        self._ssl_context_lock = threading.Lock()

    def _get_ssl_context(self) -> ssl.SSLContext:
        ctx = self._ssl_context
        if ctx is not None:
            return ctx
        with self._ssl_context_lock:
            if self._ssl_context is None:
                self._ssl_context = ssl.create_default_context()
            return self._ssl_context

    async def isolation_identity(self) -> str | None:
        """``smtp:<host>:<port>``: the server the mail goes through, whatever
        the instance's name; no credential."""
        host = str(self.options.get("host") or "localhost").strip().lower()
        return f"smtp:{host}:{int(self.options.get('port') or 25)}"

    async def send(self, notification: Notification) -> None:
        if notification.channel != "email":
            raise Unsupported(
                notification.channel, capability="notification", instance=self.name
            )
        message = EmailMessage()
        message["From"] = str(self.options.get("from_addr") or "no-reply@example.com")
        message["To"] = notification.recipient
        message["Subject"] = notification.subject
        message.set_content(notification.body)
        _refuse_cleartext_login_in_prod(self.options)
        try:
            await asyncio.to_thread(self._send_sync, message)
        except Exception as exc:
            raise _delivery_error(exc, self.name) from exc
        safe_inc("notifications_sent_total", {"channel": "email", "result": "sent"})

    def _send_sync(self, message: EmailMessage) -> None:
        host = str(self.options.get("host") or "localhost").strip()
        port = int(self.options.get("port") or 25)
        with smtplib.SMTP(host, port, timeout=10) as client:
            if _use_tls(self.options):
                client.starttls(context=self._get_ssl_context())
            username = self.options.get("username")
            password = self.options.get("password")
            if username and password:
                client.login(str(username), str(password))
            client.send_message(message)


def _permanent(code: object) -> bool:
    """A 5xx SMTP reply: the server will refuse the same message again."""
    return isinstance(code, int) and 500 <= code < 600


def _delivery_error(exc: Exception, instance: str) -> InfraError:
    """The contract's error for an SMTP failure (spec 10): a permanent (5xx)
    refusal is not retryable (``InvalidArgument``, ``PermissionDenied`` for
    authentication), a transient (4xx) one or a lost connection is
    ``Unavailable``. The message names the error type only: an SMTP reply
    can echo the recipient."""
    message = f"smtp delivery failed: {type(exc).__name__}"
    kind: type[InfraError] = Unavailable
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [reply[0] for reply in exc.recipients.values()]
        if not codes or any(_permanent(code) for code in codes):
            kind = InvalidArgument
    elif isinstance(exc, smtplib.SMTPAuthenticationError):
        if _permanent(exc.smtp_code):
            kind = PermissionDenied
    elif isinstance(exc, (smtplib.SMTPSenderRefused, smtplib.SMTPDataError)):
        if _permanent(exc.smtp_code):
            kind = InvalidArgument
    elif isinstance(exc, TimeoutError):
        kind = Timeout
    return kind(message, capability="notification", instance=instance)


def _use_tls(options: Mapping[str, Any]) -> bool:
    """STARTTLS unless the options say ``False``: absent (or null) is on, the
    schema default of :class:`NotifierOptions`."""
    return options.get("use_tls") is not False


def _refuse_cleartext_login_in_prod(options: Mapping[str, Any]) -> None:
    """Credentials over a connection without TLS are refused in prod."""

    if (
        settings.is_prod
        and options.get("username")
        and options.get("password")
        and not _use_tls(options)
    ):
        raise ValueError(
            "smtp notifier: SMTP credentials without use_tls would send the "
            "password in clear; set the instance's use_tls option to true "
            "(STARTTLS, verified) in prod"
        )


def _build_smtp_notifier(cls: type[_S], cfg: InstanceConfig) -> _S:
    """``cls`` over the instance's options (so a subclass's ``from_config``
    returns the subclass)."""
    if not str(cfg.options.get("host") or "").strip():
        raise ValueError(
            "smtp notifier requires a non-empty host option on the instance"
        )
    _refuse_cleartext_login_in_prod(cfg.options)
    return cls(name=cfg.name, driver=cfg.driver, options=dict(cfg.options))


def create_smtp_notifier(cfg: InstanceConfig) -> SmtpNotifierProvider:
    """Driver factory for ``notification`` capability / ``smtp`` driver."""
    return _build_smtp_notifier(SmtpNotifierProvider, cfg)


__all__ = [
    "SmtpNotifierProvider",
    "NotifierOptions",
    "create_smtp_notifier",
    "NOTIFIER_SMTP_FEATURES",
]
