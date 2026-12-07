"""Authorized copy adapter for the packaged, synthetic test pattern."""
from pathlib import Path
from typing import TYPE_CHECKING

from ..models import MediaRef
from .acquisition import AuthorizedMediaStream

if TYPE_CHECKING:
    from .mock import MockProvider


# Generated solely from FFmpeg's testsrc2=s=160x90:r=12:d=2, H.264 baseline.
DEMO_CLIP = Path(__file__).with_name("demo.mp4")


class SyntheticAcquisitionSource:
    def __init__(self, provider: "MockProvider"):
        self.provider = provider
        self.source_id = provider.provider

    @property
    def configured(self) -> bool:
        return self.provider.configured

    async def open(self, ref: MediaRef) -> AuthorizedMediaStream:
        name = self.provider.authorized_name(ref)
        if name is None:
            raise PermissionError("Synthetic clip unavailable for this selection")

        async def chunks():
            # This small fixed package asset is the entire demo catalogue.
            # A probe closes the iterator without opening the file.
            yield DEMO_CLIP.read_bytes()

        return AuthorizedMediaStream(name=name, mime="video/mp4", expected_size=DEMO_CLIP.stat().st_size,
                                     entitled=True, chunks=chunks())
