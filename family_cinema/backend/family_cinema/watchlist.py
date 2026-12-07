"""Profile-scoped saved title snapshots, with typed identities and durable storage."""
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .catalogue import CatalogueService, ProviderNotFound
from .models import HouseholdProfile, TitleRef, TitleSummary, WatchlistRecord


class WatchlistService:
    def __init__(self, session: Session, catalogue: CatalogueService):
        self.session = session
        self.catalogue = catalogue

    def _require_profile(self, profile_id: str) -> None:
        if self.session.get(HouseholdProfile, profile_id) is None:
            raise ProviderNotFound()

    def set_saved(self, profile_id: str, ref: TitleRef, saved: bool) -> None:
        self._require_profile(profile_id)
        record = self.session.get(WatchlistRecord, (profile_id, ref.kind, ref.tmdb_id))
        if not saved:
            if record is not None:
                self.session.delete(record)
                self.session.commit()
            return
        if record is not None:
            return
        detail = self.catalogue.get_cached_detail(ref) or self.catalogue.detail(ref)
        summary = TitleSummary.model_validate(detail.model_dump())
        statement = insert(WatchlistRecord).values(
            profile_id=profile_id, kind=ref.kind, tmdb_id=ref.tmdb_id,
            payload=summary.model_dump_json(), saved_at=datetime.now(UTC).replace(tzinfo=None),
        )
        self.session.execute(statement.on_conflict_do_nothing())
        self.session.commit()

    def list_saved(self, profile_id: str) -> list[TitleSummary]:
        self._require_profile(profile_id)
        rows = self.session.scalars(select(WatchlistRecord).where(
            WatchlistRecord.profile_id == profile_id
        ).order_by(WatchlistRecord.saved_at.desc(), WatchlistRecord.kind, WatchlistRecord.tmdb_id))
        return [TitleSummary.model_validate_json(row.payload) for row in rows]
