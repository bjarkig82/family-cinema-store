"""TMDB's documented movie, series and season watch-provider information API.

The feed is attributed to JustWatch. It provides service listings, not
entitlement, playable media, exact episode availability or resolution.
"""
import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from ..availability import AvailabilityError, ProviderResult, Ref, WatchOffer, utc_now
from ..models import Attribution, EpisodeRef
from .budget import ProviderBudget

WATCH_ATTRIBUTION = Attribution(
    provider="tmdb",
    source_url="https://www.justwatch.com/",
    notice="Streaming availability data provided by JustWatch via TMDB. "
           "This product uses the TMDB API but is not endorsed or certified by TMDB.",
)


class WireModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")


class WireOffer(WireModel):
    provider_id: int = Field(gt=0)
    provider_name: str = Field(min_length=1)


class WireMarket(WireModel):
    link: str | None = None
    flatrate: list[WireOffer] | None = None
    free: list[WireOffer] | None = None
    ads: list[WireOffer] | None = None
    rent: list[WireOffer] | None = None
    buy: list[WireOffer] | None = None


class WireResults(WireModel):
    id: int = Field(gt=0)
    results: dict[str, WireMarket]


def information_link(link: str | None, ref: Ref, region: str) -> str | None:
    """Only a returned TMDB information-page URL for the requested identity/market."""
    if not link or re.search(r"[\s\\]", link):
        return None
    try:
        parsed = urlsplit(link)
        title = ref.series if isinstance(ref, EpisodeRef) else ref
        path = rf"/{title.kind}/{title.tmdb_id}(?:-[a-zA-Z0-9_-]+)?"
        if isinstance(ref, EpisodeRef):
            path += rf"(?:/season/{ref.season})?"
        path += r"/watch/?"
        if (parsed.scheme == "https" and parsed.netloc == "www.themoviedb.org"
                and re.fullmatch(path, parsed.path) and not parsed.fragment
                and parsed.query in ("", f"locale={region}")):
            return link
    except ValueError:
        pass
    return None


def retry_time(header: str | None, now: datetime) -> datetime:
    if header:
        try:
            if header.isdecimal():
                return now + timedelta(seconds=int(header))
            date = parsedate_to_datetime(header)
            if date.tzinfo is not None:
                return max(date.astimezone(UTC), now)
        except (ValueError, OverflowError, TypeError):
            pass
    return now + timedelta(seconds=60)


class TMDBWatchProviderAdapter:
    provider = "tmdb"

    def __init__(self, token: SecretStr | None, *, transport: httpx.BaseTransport | None = None,
                 clock=utc_now, budget: ProviderBudget | None = None):
        self._token = token
        self._transport = transport
        self.clock = clock
        self._budget = budget

    @property
    def configured(self) -> bool:
        return self._token is not None

    def check(self, ref: Ref, region: str) -> ProviderResult:
        budget = self._budget or ProviderBudget()
        if self._token is None:
            raise AvailabilityError("provider_unauthorized")
        title = ref.series if isinstance(ref, EpisodeRef) else ref
        path = f"{title.kind}/{title.tmdb_id}"
        scope = "title" if title.kind == "movie" else "series"
        if isinstance(ref, EpisodeRef):
            path += f"/season/{ref.season}"
            scope = "season"
        try:
            with httpx.Client(
                base_url="https://api.themoviedb.org/3/",
                headers={"Authorization": f"Bearer {self._token.get_secret_value()}", "Accept": "application/json"},
                transport=self._transport, follow_redirects=False, trust_env=False,
            ) as client, client.stream("GET", path + "/watch/providers", timeout=budget.timeout()) as response:
                if response.status_code == 429:
                    raise AvailabilityError("provider_rate_limited", retry_time(response.headers.get("Retry-After"), self.clock()))
                if response.status_code in (401, 403):
                    raise AvailabilityError("provider_unauthorized")
                if response.status_code == 404:
                    raise AvailabilityError("provider_not_found")
                response.raise_for_status()
                raw = WireResults.model_validate(budget.read_json(response))
            # Season endpoints identify the season, not necessarily the series ID.
            if not isinstance(ref, EpisodeRef) and raw.id != title.tmdb_id:
                raise ValueError("Mismatched title ID")
        except httpx.TimeoutException:
            raise AvailabilityError("provider_timeout") from None
        except (httpx.HTTPError, ValidationError, ValueError):
            raise AvailabilityError() from None
        market = raw.results.get(region)
        offers = []
        known_categories = False
        seen = set()
        if market:
            for category in ("flatrate", "free", "ads", "rent", "buy"):
                entries = getattr(market, category)
                if entries is not None:
                    known_categories = True
                    for offer in entries:
                        key = (offer.provider_id, category)
                        if key not in seen:
                            seen.add(key)
                            offers.append(WatchOffer(id=offer.provider_id, name=offer.provider_name, type=category))
        # Missing markets/categories are unknown, not negative evidence.
        status = "available" if offers else ("unavailable" if known_categories else "unknown")
        return ProviderResult(
            status=status, scope=scope, offers=offers,
            link=information_link(market.link, ref, region) if market else None,
            attribution=WATCH_ATTRIBUTION,
        )
