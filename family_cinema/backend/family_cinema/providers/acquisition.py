"""Explicit acquisition adapter contract, not an availability or playback URL.

Only application-registered, audited adapters may attest authorization to make
a local copy. The built-in mock serves only its packaged synthetic test clip.
"""
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ..models import MediaRef


@dataclass
class AuthorizedMediaStream:
    name: str
    mime: str
    expected_size: int | None
    entitled: bool
    chunks: AsyncIterator[bytes]
    close: Callable[[], Awaitable[None]] | None = None

    async def aclose(self):
        try:
            close_iterator = getattr(self.chunks, "aclose", None)
            if close_iterator is not None:
                await close_iterator()
        finally:
            if self.close is not None:
                await self.close()


class AcquisitionSource(Protocol):
    source_id: str
    configured: bool

    async def open(self, ref: MediaRef) -> AuthorizedMediaStream:
        """Return an authorized copy stream for exactly this reference.

        The caller owns the stream and closes it, including metadata probes.
        Cancelled opens must release their own resources. Adapters may not
        infer copy entitlement from a viewing link or a login.
        """
        ...
