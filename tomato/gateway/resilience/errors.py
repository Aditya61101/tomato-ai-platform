from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

from tomato.contracts.chat import Usage
from tomato.runtime import ApiError

Failure = Literal[
    "rate_limit",
    "upstream_server",
    "timeout",
    "connect_timeout",
    "read_timeout",
    "transport",
    "upstream_auth",
    "request_rejected",
    "protocol",
    "safety",
    "unavailable",
    "health_store",
    "deadline",
]

ERRORS = {
    "rate_limit": (429, "provider_rate_limit", "The provider is rate limited.", "rate_limit_error"),
    "upstream_server": (
        502,
        "provider_error",
        "The provider could not complete the request.",
        "server_error",
    ),
    "timeout": (504, "provider_timeout", "The provider timed out.", "server_error"),
    "transport": (502, "provider_unreachable", "The provider connection failed.", "server_error"),
    "upstream_auth": (502, "provider_error", "The provider is unavailable.", "server_error"),
    "request_rejected": (
        400,
        "provider_rejected_request",
        "The provider rejected the request.",
        "invalid_request_error",
    ),
    "protocol": (502, "provider_protocol_error", "Invalid upstream response.", "server_error"),
    "safety": (
        400,
        "content_filter",
        "The provider filtered the request or response.",
        "invalid_request_error",
    ),
    "unavailable": (
        503,
        "provider_unavailable",
        "No provider is available for this model.",
        "server_error",
    ),
    "health_store": (
        503,
        "provider_health_unavailable",
        "Provider health state is unavailable.",
        "server_error",
    ),
    "deadline": (504, "request_deadline", "The gateway request deadline expired.", "server_error"),
}
ERRORS["connect_timeout"] = ERRORS["read_timeout"] = ERRORS["timeout"]
TRANSIENT = frozenset(
    {
        "rate_limit",
        "upstream_server",
        "timeout",
        "connect_timeout",
        "read_timeout",
        "transport",
        "protocol",
    }
)


class ProviderError(ApiError):
    def __init__(
        self,
        category: Failure,
        *,
        upstream_status: int | None = None,
        retry_after: float | None = None,
        nonbillable: bool = False,
        usage: Usage | None = None,
    ):
        super().__init__(*ERRORS[category])
        self.category = category
        self.upstream_status = upstream_status
        self.retry_after = retry_after
        self.retryable = category in TRANSIENT
        self.nonbillable = nonbillable
        self.usage = usage


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> float | None:
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        # Very large delays are valid for scheduling purposes: they preclude retry.
        return float(min(int(value.lstrip("0")[:12] or "0"), 1_000_000_000))
    try:
        date = parsedate_to_datetime(value)
        if date.tzinfo is not None:
            return max(0, (date - (now or datetime.now(UTC))).total_seconds())
    except (ValueError, TypeError, OverflowError):
        pass
    return None
