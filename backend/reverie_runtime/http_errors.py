"""HTTP client policy errors shared by the runtime adapters and tools."""


class SSRFBlockedError(ValueError):
    """Raised when an outbound HTTP request targets a forbidden URL or address."""
