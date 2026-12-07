"""Elapsed-time budget shared by the synchronous metadata calls for one request."""
import json
from time import monotonic

import httpx


REQUEST_SECONDS = 20.0
QUEUE_SECONDS = 2.0
MAX_JSON_BYTES = 8 * 1024 * 1024


class ProviderBudget:
    def __init__(self):
        self.deadline = monotonic() + REQUEST_SECONDS

    def remaining(self) -> float:
        return max(0.0, self.deadline - monotonic())

    def check(self) -> float:
        remaining = self.remaining()
        if not remaining:
            raise httpx.TimeoutException("Provider request deadline reached")
        return remaining

    def timeout(self, phase_limit: float = 10) -> httpx.Timeout:
        remaining = min(phase_limit, self.check())
        return httpx.Timeout(remaining, connect=min(5, remaining))

    def read_json(self, response: httpx.Response):
        # A socket read timeout restarts with each read. Check elapsed time
        # between chunks as well, including before parsing a complete body.
        body = bytearray()
        self.check()
        for chunk in response.iter_bytes():
            self.check()
            if len(body) + len(chunk) > MAX_JSON_BYTES:
                raise ValueError("Provider JSON response exceeds size limit")
            body.extend(chunk)
        self.check()
        return json.loads(body)
