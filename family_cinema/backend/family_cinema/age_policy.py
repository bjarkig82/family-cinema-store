"""Decide title access using the editorial ages shown in Content guidance."""
from fastapi import HTTPException

from .catalogue import CatalogueService, ProviderError
from .library import REF
from .models import EpisodeRef, MediaRef, Rating, TitleRef
from .providers.budget import ProviderBudget
from .providers.commonsense import CommonSenseAdapter, match_review
from .providers.screenwise import ScreenwiseClient


class TitleAgePolicy:
    def __init__(self, limit: int | None, catalogue: CatalogueService,
                 screenwise: ScreenwiseClient, budget: ProviderBudget):
        self.limit = limit
        self.catalogue = catalogue
        self.screenwise = screenwise
        self.budget = budget
        self.common_sense = CommonSenseAdapter(catalogue=catalogue)
        self.decisions: dict[TitleRef, bool] = {}

    def allows(self, ref: MediaRef) -> bool:
        if self.limit is None:
            return True
        title = ref.series if isinstance(ref, EpisodeRef) else ref
        if title not in self.decisions:
            self.decisions[title] = self._allows_title(title, self.limit)
        return self.decisions[title]

    def _allows_title(self, ref: TitleRef, limit: int) -> bool:
        try:
            detail = self.catalogue.get_cached_detail(ref) or self.catalogue.detail(ref)
        except ProviderError:
            return False
        session = self.catalogue.session
        age = None
        if self.common_sense.configured:
            review = match_review(session, detail)
            if review is not None:
                rating = Rating.model_validate_json(review.payload)
                if rating.status == "known":
                    age = rating.recommended_age
        if age is not None and age > limit:
            return False
        screenwise = self.screenwise.guidance(session, detail, self.budget)
        if screenwise is not None and screenwise.age_low is not None:
            return screenwise.age_low <= limit
        return age is not None

    def require(self, ref: MediaRef) -> None:
        if not self.allows(ref):
            raise unavailable_title()

    def filter(self, items):
        return items if self.limit is None else [item for item in items if self.allows(item.ref)]

    def require_record(self, model, identifier: str) -> MediaRef | None:
        if self.limit is None:
            return
        row = self.catalogue.session.get(model, identifier)
        if row is None:
            raise unavailable_title()
        ref = REF.validate_json(row.ref_json)
        self.require(ref)
        return ref


def unavailable_title() -> HTTPException:
    return HTTPException(404, "Title unavailable for this account.")
