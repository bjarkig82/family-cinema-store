"""Transport deadlines and WebSocket connection to the Supervisor Core API."""
import asyncio
import logging
from contextlib import asynccontextmanager

from websockets.asyncio.client import connect

WS = 'ws://supervisor/core/websocket'
DISCOVERY_TIMEOUT = 5
REST_TIMEOUT = 10
WS_SEND_TIMEOUT = 5


class HAError(RuntimeError):
    """Safe message only; never include response body, credentials or URLs."""


class HACommandUncertain(HAError):
    """A service call was attempted but its outcome isn't proven."""


@asynccontextmanager
async def discovery_deadline():
    try:
        async with asyncio.timeout(DISCOVERY_TIMEOUT):
            yield
    except TimeoutError:
        raise HAError('Home Assistant receiver discovery timed out') from None


class SupervisorWebSocketConnect(connect):
    """Pinned websockets 15.0.1 hook: never follow any HTTP redirect."""
    def process_redirect(self, exc):
        return exc


@asynccontextmanager
async def supervisor_websocket(url):
    if url != WS:
        raise HAError("Unsupported Home Assistant WebSocket endpoint")
    logger = logging.getLogger("family_cinema.ha.websocket")
    logger.setLevel(logging.WARNING)  # never debug-log authentication frames
    async with SupervisorWebSocketConnect(url, proxy=None, logger=logger, open_timeout=10, close_timeout=2,
                                          ping_interval=20, ping_timeout=20, max_size=16*1024*1024) as socket:
        yield socket
