"""Keep credential-bearing request URLs and transport traces out of diagnostic logs."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging


_private_request = ContextVar("provider_private_http", default=False)


class _ProviderLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _private_request.get()


# Filters attach to the emitting logger. Parent logger filters do not run on
# propagated records. The pinned httpcore transport uses these protocol loggers.
_filter = _ProviderLogFilter()
for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
              "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_name).addFilter(_filter)


@contextmanager
def private_http():
    token = _private_request.set(True)
    try:
        yield
    finally:
        _private_request.reset(token)
