"""Bounded retry policy for transport failures and rejected model decisions."""
import random

import httpx
from openai import APIConnectionError

MAX_ATTEMPTS = 3


class CallValidationError(ValueError):
    """Only application-defined diagnostics may enter traces and repair prompts."""

    def __init__(self, reason, *, repairable=True):
        super().__init__(reason)
        self.repairable = repairable


def schema_error(exc):
    """Do not copy model values, extra keys or underlying exceptions into the trace."""
    errors = []
    for item in exc.errors(include_input=False, include_context=False, include_url=False)[:3]:
        field = ".".join(map(str, item["loc"])) if item["type"] != "extra_forbidden" else "多余字段"
        errors.append(f"{field or 'JSON'} ({item['type']})")
    return "、".join(errors)


def transient(exc):
    code = getattr(exc, "status_code", None) or getattr(getattr(exc, "error", None), "code", None)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
    return (isinstance(exc, (TimeoutError, ConnectionError, httpx.TransportError, APIConnectionError))
            or code in (408, 429) or isinstance(code, int) and 500 <= code < 600)


def backoff(attempt):
    return min(3.0, 0.2 * 2 ** (attempt - 2) * random.uniform(0.8, 1.2))
