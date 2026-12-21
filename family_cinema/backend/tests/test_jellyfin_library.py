import httpx
from sqlalchemy import func, select, update

from family_cinema.jellyfin_account import JellyfinAccount
from family_cinema.jellyfin_library import JellyfinLibraryItemRecord, JellyfinLibrarySyncRecord
from family_cinema.models import CatalogueDetailRecord, TitleDetail, TitleRef
from family_cinema.plex_library import token_revision
from family_cinema.providers.budget import ProviderBudget
from jellyfin_app import SETTINGS, app_client, connect, store_titles
from jellyfin_fixture import COPY_MOVIE_ID, IMDB_ONLY_MOVIE_ID, ITEMS, MOVIE_ID, JellyfinFixture

MOVIE = TitleRef(kind="movie", tmdb_id=42)
SERIES = TitleRef(kind="tv", tmdb_id=9)
ABSENT = TitleRef(kind="movie", tmdb_id=555)
IMDB_ONLY = TitleRef(kind="movie", tmdb_id=77)
STORED = sum(1 for row in ITEMS.values() if row["Type"] in ("Movie", "Series"))


def revision(app) -> str:
    with app.state.session_factory() as session:
        return token_revision(session.get(JellyfinAccount, 1).token_ciphertext)


def detail(app, ref):
    with app.state.session_factory() as session:
        row = session.get(CatalogueDetailRecord, ("tmdb", ref.kind, ref.tmdb_id))
        return TitleDetail.model_validate_json(row.payload)


def counts(app) -> tuple[int, int]:
    with app.state.session_factory() as session:
        return (session.scalar(select(func.count()).select_from(JellyfinLibraryItemRecord)),
                session.scalar(select(func.count()).select_from(JellyfinLibrarySyncRecord)))


def test_sync_stores_items_and_lookup_finds_them(settings):
    with app_client(settings, JellyfinFixture()) as client:
        app = client.app
        store_titles(app)
        connect(client)
        assert app.state.jellyfin_library.sync(ProviderBudget()) is True
        rev, library = revision(app), app.state.jellyfin_library
        assert library.lookup(MOVIE, detail(app, MOVIE), rev) == "found"
        assert library.lookup(SERIES, detail(app, SERIES), rev) == "found"
        assert library.lookup(ABSENT, detail(app, ABSENT), rev) == "not_found"
        assert counts(app) == (STORED, 1)


def test_sync_marks_copy_unverified_until_first_sync(settings):
    with app_client(settings, JellyfinFixture()) as client:
        app = client.app
        store_titles(app)
        connect(client)
        library = app.state.jellyfin_library
        assert library.lookup(MOVIE, detail(app, MOVIE), revision(app)) == "unverified"
        assert library.sync(ProviderBudget()) is True
        assert library.lookup(MOVIE, detail(app, MOVIE), revision(app)) == "found"


def test_token_change_mid_sync_discards_results(settings):
    fake = JellyfinFixture()
    holder = {}

    def transport(request: httpx.Request) -> httpx.Response:
        if request.url.path.lower() == "/items" and "app" in holder:
            with holder["app"].state.session_factory.begin() as session:
                session.execute(update(JellyfinAccount).values(token_ciphertext=b"changed-during-sync"))
        return fake(request)

    with app_client(settings, transport) as client:
        app = client.app
        holder["app"] = app
        connect(client)
        assert app.state.jellyfin_library.sync(ProviderBudget()) is False
        assert counts(app) == (0, 0)


def test_disconnect_clears_copy(settings):
    with app_client(settings, JellyfinFixture()) as client:
        app = client.app
        connect(client)
        library = app.state.jellyfin_library
        assert library.sync(ProviderBudget()) is True and counts(app)[0] == STORED
        assert library._connected() == revision(app)
        assert client.delete(SETTINGS).json()["status"] == "disconnected"
        assert library._connected() is None
        assert counts(app) == (0, 0)

        connect(client)
        assert library.sync(ProviderBudget()) is True and counts(app)[0] == STORED
        with app.state.session_factory.begin() as session:
            session.execute(update(JellyfinAccount).values(token_ciphertext=None, reauthorization_required=True))
        assert library._connected() is None
        assert counts(app) == (0, 0)


def test_new_server_replaces_copy(settings):
    fake = JellyfinFixture()
    with app_client(settings, fake) as client:
        app = client.app
        store_titles(app)
        connect(client)
        library = app.state.jellyfin_library
        assert library.sync(ProviderBudget()) is True
        old_revision = revision(app)
        fake.server_id = "otherserver00000000000000000002"
        connect(client)
        new_revision = revision(app)
        assert new_revision != old_revision
        # Before the next sync the stored copy belongs to another server, so nothing is trusted.
        assert library.lookup(MOVIE, detail(app, MOVIE), new_revision) == "unverified"
        assert library._connected() == new_revision
        assert counts(app) == (0, 0)
        assert library.sync(ProviderBudget()) is True
        with app.state.session_factory() as session:
            assert session.get(JellyfinLibrarySyncRecord, 1).server_id == "otherserver00000000000000000002"
        assert library.lookup(MOVIE, detail(app, MOVIE), new_revision) == "found"


def test_candidates_include_imdb_only_items(settings):
    with app_client(settings, JellyfinFixture()) as client:
        app = client.app
        store_titles(app)
        connect(client)
        library = app.state.jellyfin_library
        assert library.candidates(IMDB_ONLY, detail(app, IMDB_ONLY), revision(app)) == []
        assert library.sync(ProviderBudget()) is True
        rev = revision(app)
        assert library.candidates(IMDB_ONLY, detail(app, IMDB_ONLY), rev) == [IMDB_ONLY_MOVIE_ID]
        assert library.has_items_without_tmdb("movie", rev) is True
        assert library.has_items_without_tmdb("tv", rev) is False
        assert sorted(library.candidates(MOVIE, detail(app, MOVIE), rev)) == sorted([MOVIE_ID, COPY_MOVIE_ID])
        assert library.candidates(MOVIE, None, rev) == sorted([MOVIE_ID, COPY_MOVIE_ID])
        assert library.candidates(ABSENT, detail(app, ABSENT), rev) == []
