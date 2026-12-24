"""Bounded retries for transient HTTP responses."""

from __future__ import annotations

import logging
import math
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

log = logging.getLogger("fernhollow.retry")


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 3
    max_wait_seconds: float = 8.0

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("MAX_RETRIES must be non-negative")
        if not math.isfinite(self.max_wait_seconds) or self.max_wait_seconds < 0:
            raise ValueError("RETRY_MAX_WAIT_SECONDS must be a non-negative finite number")


def _retry_after(value: str) -> float | None:
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                raise ValueError("Retry-After date has no timezone")
            return max(0.0, (when - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            log.warning("Ignoring invalid Retry-After header")
            return None
    if not math.isfinite(seconds) or seconds < 0:
        log.warning("Ignoring invalid Retry-After header")
        return None
    return seconds


def request_with_retry(
    http: httpx.Client, method: str, url: str, policy: RetryPolicy, **kwargs
) -> httpx.Response:
    """Retry 429 and 5xx responses; preserve the final response for the caller."""
    for attempt in range(policy.max_retries + 1):
        response = http.request(method, url, **kwargs)
        if not (response.status_code == 429 or 500 <= response.status_code <= 599):
            return response
        if attempt == policy.max_retries:
            return response

        header = response.headers.get("Retry-After")
        delay = _retry_after(header) if header is not None else None
        if delay is None:
            ceiling = min(policy.max_wait_seconds, 0.5 * (2 ** min(attempt, 60)))
            delay = random.uniform(0, ceiling)  # noqa: S311
        elif delay > policy.max_wait_seconds:
            log.warning(
                "HTTP %s requests a retry after %.2fs, above the %.2fs limit; not retrying",
                response.status_code,
                delay,
                policy.max_wait_seconds,
            )
            return response
        log.warning(
            "HTTP %s; retrying after %.2fs (retry %s of %s)",
            response.status_code,
            delay,
            attempt + 1,
            policy.max_retries,
        )
        response.close()
        time.sleep(delay)
    raise AssertionError("unreachable")
