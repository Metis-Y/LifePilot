"""Bounded retry policy for read-only calls."""
import random

import httpx
from openai import APIConnectionError

MAX_ATTEMPTS = 3


def transient(exc):
    code = getattr(exc, "status_code", None) or getattr(getattr(exc, "error", None), "code", None)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
    return (isinstance(exc, (TimeoutError, ConnectionError, httpx.TransportError, APIConnectionError))
            or code in (408, 429) or isinstance(code, int) and 500 <= code < 600)


def backoff(attempt):
    return min(3.0, 0.2 * 2 ** (attempt - 2) * random.uniform(0.8, 1.2))
