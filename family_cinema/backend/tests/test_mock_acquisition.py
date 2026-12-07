"""The demo grant permits only a generated clip for an exact catalogue match."""
import asyncio

import pytest
from pydantic import SecretStr

from e2e_fixture import CatalogueFixture
from family_cinema.acquisition import JobError, JobService
from family_cinema.catalogue import CatalogueService
from family_cinema.models import TitleRef
from family_cinema.providers.acquisition import AuthorizedMediaStream
from family_cinema.providers.mock import MockProvider
from family_cinema.providers.mock_acquisition import DEMO_CLIP, SyntheticAcquisitionSource
from family_cinema.providers.tmdb import TMDBProvider
from test_acquisition import jobs


def test_demo_rechecks_grant_before_transfer_and_retry(jobs):
    service, _, factory, library, _, settings = jobs
    provider = MockProvider(factory)
    source = SyntheticAcquisitionSource(provider)
    service.sources[source.source_id] = source
    movie = TitleRef(kind="movie", tmdb_id=41)
    remake = TitleRef(kind="movie", tmdb_id=42)
    with factory() as session:
        catalogue = CatalogueService(session, TMDBProvider(SecretStr("fixture-token"),
                                      transport=CatalogueFixture().transport()))
        catalogue.detail(movie)
        catalogue.detail(remake)

    async def scenario():
        with pytest.raises(JobError):
            await service.enqueue(movie, source.source_id)
        provider.set_connected(True)
        with pytest.raises(JobError):
            await service.enqueue(remake, source.source_id)
        job = await service.enqueue(movie, source.source_id)
        assert job.status == "queued"
        provider.set_connected(False)
        await service.run_next()
        assert service.list_jobs()[0].status == "failed"
        assert not list(settings.media_root.glob(".part-*"))
        with factory() as session:
            assert library(session).list_items() == []
        with pytest.raises(JobError):
            await service.retry(job.id)
        provider.set_connected(True)
        await service.retry(job.id)
        await service.run_next()
        completed, = service.list_jobs()
        assert completed.id == job.id and completed.status == "completed"
        with factory() as session:
            item, = library(session).list_items()
            assert item.id == completed.library_item_id
            assert item.name == "Family Cinema demo.mp4" and item.ref == movie
            assert item.cast_candidate and completed.cast_candidate
            assert completed.received_bytes == completed.expected_bytes == item.size
            assert (settings.media_root / item.relative_path).read_bytes() == DEMO_CLIP.read_bytes()

    asyncio.run(scenario())


@pytest.mark.parametrize(("filename", "mime", "size"), [
    ("demo.mp4", "video/webm", 10),
    ("demo.exe", "video/mp4", 10),
    ("demo.mp4", "application/octet-stream", 10),
    ("demo.mp4", "video/mp4", 0),
])
def test_refuse_invalid_stream_metadata(filename, mime, size):
    async def empty():
        yield b""

    stream = AuthorizedMediaStream(name=filename, mime=mime, expected_size=size,
                                   entitled=True, chunks=empty())
    with pytest.raises(JobError):
        JobService._metadata(stream)
