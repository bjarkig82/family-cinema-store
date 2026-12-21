"""Shared setup for Jellyfin tests that need a connected app and synthetic catalogue titles."""
from datetime import UTC, datetime

import httpx
from ingress_identity import ingress_client

from family_cinema.main import create_app
from family_cinema.models import Attribution, CatalogueDetailRecord, ExternalIds, TitleDetail, TitleRef
from jellyfin_fixture import ORIGIN, PASSWORD, USERNAME

SETTINGS = "/api/settings/jellyfin"
HEADERS = {"X-Family-Cinema-Jellyfin": "1"}
SIGN_IN = {"server_url": ORIGIN, "username": USERNAME, "password": PASSWORD}
SOURCE = "https://www.themoviedb.org/"


def app_client(settings, fake, **options):
    app = create_app(settings.model_copy(update={"ingress_only": True}),
                     jellyfin_transport=httpx.MockTransport(fake), **options)
    return ingress_client(app, headers=HEADERS)


def connect(client, **body) -> dict:
    response = client.post(SETTINGS + "/sign-in", json={**SIGN_IN, **body})
    assert response.is_success, response.text
    return response.json()


def store_titles(app) -> None:
    """Catalogue details whose IDs and titles match the fixture library."""
    attribution = Attribution(provider="tmdb", source_url=SOURCE, notice="TMDB")
    titles = [
        TitleDetail(ref=TitleRef(kind="movie", tmdb_id=42), title="Fixture Film", source_url=SOURCE,
                    certifications={}, external_ids=ExternalIds(imdb_id="tt0000042"), attribution=attribution),
        TitleDetail(ref=TitleRef(kind="tv", tmdb_id=9), title="Fixture Show", source_url=SOURCE,
                    certifications={}, external_ids=ExternalIds(tvdb_id=900), attribution=attribution),
        TitleDetail(ref=TitleRef(kind="movie", tmdb_id=77), title="Fixture Imdb Only", source_url=SOURCE,
                    certifications={}, external_ids=ExternalIds(imdb_id="tt0000077"), attribution=attribution),
        TitleDetail(ref=TitleRef(kind="movie", tmdb_id=555), title="Fixture Absent", source_url=SOURCE,
                    certifications={}, external_ids=ExternalIds(), attribution=attribution),
    ]
    with app.state.session_factory.begin() as session:
        session.add_all([
            CatalogueDetailRecord(provider="tmdb", kind=title.ref.kind, tmdb_id=title.ref.tmdb_id,
                                  payload=title.model_dump_json(), fetched_at=datetime.now(UTC).replace(tzinfo=None))
            for title in titles
        ])
