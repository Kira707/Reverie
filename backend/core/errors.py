"""Domain exception hierarchy for Reverie backend."""

from __future__ import annotations

from typing import Any


class ReverieError(Exception):
    """Base domain error mapped cleanly by the API gateway."""

    status_code: int = 400
    code: str = "reverie_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class ValidationError(ReverieError):
    status_code = 400
    code = "validation_error"


class PathSecurityError(ValidationError):
    code = "path_security_error"


class AuthError(ReverieError):
    status_code = 401
    code = "auth_error"


class PermissionDeniedError(ReverieError):
    status_code = 403
    code = "permission_denied"


class NotFoundError(ReverieError):
    status_code = 404
    code = "not_found"


class ConflictError(ReverieError):
    status_code = 409
    code = "conflict"


class QuotaError(ReverieError):
    status_code = 402
    code = "quota_exceeded"


class RateLimitError(ReverieError):
    status_code = 429
    code = "rate_limit_exceeded"


class UpstreamError(ReverieError):
    status_code = 502
    code = "upstream_error"
