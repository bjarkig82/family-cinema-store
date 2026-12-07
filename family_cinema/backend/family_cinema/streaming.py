"""Regional watch-provider listings and reviewed Android TV Remote launch targets.

TMDB's watch/providers feed, supplied by JustWatch, identifies the distributor
and offer type. Its link is a TMDB information page, never a provider title ID.
"""
from dataclasses import dataclass
from datetime import datetime
import re
from typing import Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel

from .availability import AvailabilityRecord, OfferType, Ref, Scope, utc_now
from .models import EpisodeRef
from .providers.watch_providers import information_link


class StreamingService(BaseModel):
    id: str
    name: str


@dataclass(frozen=True)
class LaunchTarget:
    media_type: Literal["url", "app"]
    media_id: str


@dataclass(frozen=True)
class TVApp:
    name: str
    target: LaunchTarget


# https://www.home-assistant.io/integrations/androidtv_remote/#launching-activities
# Package IDs are from the publishers' listings in Google Play's TV catalogue
# (https://play.google.com/store/apps?device=tv). A TV may decline an app launch.
APPS = {
    "netflix": TVApp("Netflix", LaunchTarget("url", "netflix://")),
    "prime_video": TVApp("Prime Video", LaunchTarget("url", "https://app.primevideo.com")),
    "disney_plus": TVApp("Disney+", LaunchTarget("url", "https://www.disneyplus.com")),
    "crunchyroll": TVApp("Crunchyroll", LaunchTarget("app", "com.crunchyroll.crunchyroid")),
    "apple_tv": TVApp("Apple TV", LaunchTarget("app", "com.apple.atve.androidtv.appletv")),
    "hbo_max": TVApp("HBO Max", LaunchTarget("app", "com.wbd.stream")),
}

# https://developer.themoviedb.org/reference/watch-providers-movie-list.md
# Keep channel bundles and storefront IDs distinct. An unfamiliar ID or name
# retains its original listing without a launch target.
DIRECT_OFFERS = {
    8: ("netflix", {"Netflix"}),
    175: ("netflix", {"Netflix Kids"}),
    1796: ("netflix", {"Netflix basic with Ads", "Netflix Standard with Ads"}),
    9: ("prime_video", {"Amazon Prime Video"}),
    119: ("prime_video", {"Amazon Prime Video"}),
    337: ("disney_plus", {"Disney Plus", "Disney+"}),
    390: ("disney_plus", {"Disney Plus", "Disney+"}),
    283: ("crunchyroll", {"Crunchyroll"}),
    350: ("apple_tv", {"Apple TV Plus", "Apple TV+", "Apple TV"}),
    384: ("hbo_max", {"HBO Max"}),
    616: ("hbo_max", {"HBO Max Free"}),
}


def supported_services() -> list[StreamingService]:
    """Services with supported handoff, independent of regional availability."""
    return [StreamingService(id=key, name=app.name) for key, app in APPS.items()]


class StreamingChoice(BaseModel):
    provider_id: int
    name: str
    service: str
    offer_types: list[OfferType]
    scope: Scope
    listing_url: str | None
    app_name: str | None
    accepts_title_link: bool


def choices(record: AvailabilityRecord, ref: Ref, region: str, *, now: datetime | None = None) -> list[StreamingChoice]:
    """Group current offers for this exact request, preserving their reported scope."""
    now = now or utc_now()
    if (record.provider != "tmdb" or record.ref != ref or record.region != region
            or not re.fullmatch(r"[A-Z]{2}", region) or record.last_error is not None
            or record.scope_status != "available" or record.checked_at is None or record.expires_at is None
            or any(stamp.utcoffset() is None for stamp in (now, record.checked_at, record.expires_at))
            or not record.checked_at <= now < record.expires_at):
        return []
    if isinstance(ref, EpisodeRef):
        # The TMDB season endpoint cannot confirm a specific episode.
        if (record.scope, record.status) != ("season", "unknown"):
            return []
    elif record.scope != ("title" if ref.kind == "movie" else "series") or record.status != "available":
        return []

    listing = (information_link(record.link, ref, region) if record.link
               and not re.search(r"[\x00-\x20\x7f]", record.link) else None)
    grouped: dict[int, StreamingChoice] = {}
    for offer in record.offers:
        choice = grouped.get(offer.id)
        if choice is None:
            mapping = DIRECT_OFFERS.get(offer.id)
            service = mapping[0] if mapping and offer.name in mapping[1] else "other"
            app = APPS.get(service)
            choice = grouped[offer.id] = StreamingChoice(
                provider_id=offer.id, name=offer.name, service=service, scope=record.scope,
                offer_types=[], listing_url=listing, app_name=app.name if app else None,
                accepts_title_link=service == "netflix" and not isinstance(ref, EpisodeRef),
            )
        elif choice.name != offer.name:
            # Ambiguous upstream identity: preserve offer types, withhold handoff.
            choice.service, choice.app_name, choice.accepts_title_link = "other", None, False
        if offer.type not in choice.offer_types:
            choice.offer_types.append(offer.type)
    return list(grouped.values())


NETFLIX_ID = r"[1-9][0-9]{0,15}"
NETFLIX_PATH = re.compile(rf"/(?:[a-z]{{2}}(?:-[a-z]{{2}})?/)?title/({NETFLIX_ID})/?")
NETFLIX_TV_LINK = re.compile(rf"https://www\.netflix\.com/title/{NETFLIX_ID}\?source=30")


def canonical_netflix_title_url(raw: str) -> str:
    """Extract the public title ID from a household-provided Netflix page URL."""
    invalid = "Use an official Netflix title link."
    if (not isinstance(raw, str) or len(raw) > 2048 or not raw.isascii()
            or re.search(r"[\x00-\x20\x7f\\#]", raw)):
        raise ValueError(invalid)
    try:
        url = urlsplit(raw)
        params = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=12)
    except ValueError:
        raise ValueError(invalid) from None
    title = NETFLIX_PATH.fullmatch(url.path)
    if (url.scheme != "https" or url.netloc.lower() not in ("netflix.com", "www.netflix.com") or title is None
            or any(k not in {"s", "vlang", "trkid", "trackId", "trg", "source", "preventIntent"}
                   or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", value) for k, value in params)):
        raise ValueError(invalid)
    return f"https://www.netflix.com/title/{title[1]}"


def resolve_target(choice: StreamingChoice, netflix_url: str | None = None) -> LaunchTarget | None:
    if netflix_url is not None:
        if choice.service != "netflix" or not choice.accepts_title_link or choice.scope not in ("title", "series"):
            raise ValueError("A Netflix title link requires a matching movie or series listing.")
        return LaunchTarget("url", canonical_netflix_title_url(netflix_url) + "?source=30")
    app = APPS.get(choice.service)
    return app.target if app else None


def valid_target(target: LaunchTarget) -> bool:
    """Final allowlist check before any Home Assistant service call."""
    return isinstance(target, LaunchTarget) and (
        any(target == app.target for app in APPS.values())
        or (target.media_type == "url" and isinstance(target.media_id, str)
            and NETFLIX_TV_LINK.fullmatch(target.media_id) is not None)
    )
