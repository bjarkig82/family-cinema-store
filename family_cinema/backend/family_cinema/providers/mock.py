"""Offline test provider. Its grant authorizes only the bundled synthetic clip."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import delete

from ..availability import AvailabilityCacheRecord, ProviderResult, Ref, utc_now
from ..catalogue import CatalogueService
from ..models import Attribution, EpisodeRef
from ..ratings import normalized_title
from ..settings import SettingRecord
from .connection import ConnectionStatus

GRANT = "mock_demo_grant_expiry"
ATTRIBUTION = Attribution(
    provider="Family Cinema",
    source_url="https://github.com/bjarkig82/family-cinema-store",
    notice="Original synthetic test clip from the Family Cinema demo provider.",
)


@dataclass(frozen=True)
class Listing:
    kind: Literal["movie", "tv"]
    title: str
    year: int
    season: int | None = None
    episode: int | None = None


# Each listing offers the same synthetic clip, including the discoverable movie
# example. These entries never refer to a copy of the named film or TV show.
CATALOGUE = (
    Listing("movie", "Big Buck Bunny", 2008),
    Listing("movie", "Shared Name", 2001),
    Listing("tv", "Shared Name", 2011, 0, 1),
)


class MockProvider:
    provider = "mock"
    name = "Demo provider"
    unconfigured_status = "auth_required"

    def __init__(self, session_factory, clock=utc_now, listings=CATALOGUE):
        self.session_factory = session_factory
        self.clock = clock
        self.listings = listings

    def connection_status(self) -> ConnectionStatus:
        with self.session_factory() as session:
            grant = session.get(SettingRecord, GRANT)
            if grant is None:
                return "disconnected"
            try:
                if self.clock() < datetime.fromisoformat(grant.value):
                    return "connected"
            except (ValueError, TypeError):
                pass
            return "reauthorization_required"

    @property
    def configured(self) -> bool:
        return self.connection_status() == "connected"

    def set_connected(self, connected: bool) -> None:
        # A local, expiring demo grant has no credential or remote account.
        with self.session_factory() as session:
            if connected:
                expiry = self.clock() + timedelta(days=1)
                session.merge(SettingRecord(name=GRANT, value=expiry.isoformat()))
            else:
                session.execute(delete(SettingRecord).where(SettingRecord.name == GRANT))
            session.execute(delete(AvailabilityCacheRecord).where(AvailabilityCacheRecord.provider == self.provider))
            session.commit()

    def _match(self, ref: Ref):
        title_ref = ref.series if isinstance(ref, EpisodeRef) else ref
        if title_ref.kind == "tv" and not isinstance(ref, EpisodeRef):
            return "unknown"
        with self.session_factory() as session:
            detail = CatalogueService(session, None).get_cached_detail(title_ref)
        if detail is None:
            return "unknown"
        title = normalized_title(detail.title)
        matches = [item for item in self.listings if item.kind == title_ref.kind
                   and normalized_title(item.title) == title
                   and (not isinstance(ref, EpisodeRef) or (item.season, item.episode) == (ref.season, ref.episode))]
        if detail.year is None:
            return "ambiguous" if len(matches) > 1 else "unknown"
        matches = [item for item in matches if item.year == detail.year]
        if len(matches) > 1:
            return "ambiguous"
        return "available" if matches else "unavailable"

    def check(self, ref: Ref, region: str) -> ProviderResult:
        status = self._match(ref)
        scope = "episode" if isinstance(ref, EpisodeRef) else ("title" if ref.kind == "movie" else "series")
        return ProviderResult(status=status, scope=scope, attribution=ATTRIBUTION,
                              source_id=self.provider if status == "available" else None)

    def authorized_name(self, ref: Ref) -> str | None:
        # Revalidate when the job opens the source, independent of any cached observation.
        if self.configured and self._match(ref) == "available":
            return "Family Cinema demo.mp4"
        return None
