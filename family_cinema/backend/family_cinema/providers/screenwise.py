"""Public Screenwise guidance for a verified movie or series."""
from collections import deque
from datetime import UTC, datetime, timedelta
import re
from threading import Lock
from time import monotonic, time

import httpx
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from ..models import RatingCacheRecord, TitleDetail
from ..ratings import normalized_title, ref_key
from .budget import ProviderBudget, QUEUE_SECONDS

API = "https://screenwiseapp.com/api/v1/media"
SOURCE = "screenwise"
CACHE_VERSION = "screenwise-1"
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,199}")


class ScreenwiseGuidance(BaseModel):
    age_low: int | None = None
    age_high: int | None = None
    wise_score: int | None = None
    source_url: str
    fetched_at: datetime


class Snapshot(BaseModel):
    guidance: ScreenwiseGuidance | None = None
    max_age: int = Field(ge=0)


class ScreenwiseClient:
    def __init__(self, transport: httpx.BaseTransport | None):
        self.transport = transport
        self.lock = Lock()
        self.calls: deque[float] = deque()
        self.blocked_until = 0.0

    def _get(self, client: httpx.Client, budget: ProviderBudget, suffix: str, params: dict | None = None):
        now = monotonic()
        while self.calls and self.calls[0] <= now - 60:
            self.calls.popleft()
        if len(self.calls) >= 20 or now < self.blocked_until:
            raise ValueError("Screenwise request budget exhausted")
        timeout = budget.timeout(5)
        self.calls.append(now)
        with client.stream("GET", f"{API}/{suffix}", params=params, timeout=timeout) as response:
            if response.status_code == 429:
                reset = response.headers.get("x-ratelimit-reset", "")
                retry = response.headers.get("retry-after", "")
                delay = float(retry) if retry.isascii() and retry.isdecimal() else 60
                if reset.isascii() and reset.isdecimal():
                    delay = max(delay if retry else 0, float(reset) - time())
                self.blocked_until = now + max(delay, 1)
            response.raise_for_status()
            return budget.read_json(response), cache_age(response)

    def _lookup(self, detail: TitleDetail, now: datetime, budget: ProviderBudget) -> Snapshot:
        if detail.year is None:
            return Snapshot(max_age=0)
        kind = "show" if detail.ref.kind == "tv" else "movie"
        titles = {normalized_title(name) for name in (detail.title, detail.original_title) if name}

        def matches(media):
            return (isinstance(media, dict) and media.get("type") == kind
                    and type(media.get("releaseYear")) is int and media["releaseYear"] == detail.year
                    and isinstance(media.get("title"), str) and normalized_title(media["title"]) in titles
                    and isinstance(media.get("slug"), str) and SLUG.fullmatch(media["slug"]))

        queries = [{"tmdb_id": detail.ref.tmdb_id, "type": kind}]
        if detail.external_ids.imdb_id:
            queries.append({"imdb_id": detail.external_ids.imdb_id, "type": kind})
        queries.append({"q": detail.title[:200], "year": detail.year, "type": kind})
        with httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False) as client:
            for query in queries:
                payload, age = self._get(client, budget, "search", query)
                entries = payload.get("results") if isinstance(payload, dict) else None
                if not isinstance(entries, list):
                    raise ValueError("Invalid Screenwise search")
                exact = "q" not in query
                candidates = {}
                for entry in entries:
                    if not isinstance(entry, dict) or (exact and entry.get("matchType") != "external_id"):
                        continue
                    media = entry.get("media")
                    if matches(media):
                        candidates[media["slug"]] = media
                if not candidates:
                    continue
                if len(candidates) != 1:
                    return Snapshot(max_age=age)
                slug = next(iter(candidates))
                media, age = self._get(client, budget, slug)
                if not matches(media) or media["slug"] != slug:
                    return Snapshot(max_age=age)
                ages = media.get("ageRange")
                low = ages.get("low") if isinstance(ages, dict) else None
                high = ages.get("high") if isinstance(ages, dict) else None
                if type(low) is not int or type(high) is not int or not 0 <= low <= high <= 99:
                    low = high = None
                wise = media.get("wise")
                score = wise.get("overall") if isinstance(wise, dict) else None
                if type(score) is not int or not 0 <= score <= 100:
                    score = None
                if low is None and score is None:
                    return Snapshot(max_age=age)
                return Snapshot(max_age=age, guidance=ScreenwiseGuidance(
                    age_low=low, age_high=high, wise_score=score,
                    source_url=f"https://screenwiseapp.com/media/{slug}", fetched_at=now,
                ))
            return Snapshot(max_age=age)

    def guidance(self, session: Session, detail: TitleDetail, budget: ProviderBudget) -> ScreenwiseGuidance | None:
        key = ref_key(detail.ref)

        def cached_snapshot() -> Snapshot | None:
            cached = session.get(RatingCacheRecord, (SOURCE, key), populate_existing=True)
            if cached and cached.version == CACHE_VERSION:
                try:
                    snapshot = Snapshot.model_validate_json(cached.payload)
                    if cached.fetched_at.replace(tzinfo=UTC) + timedelta(seconds=snapshot.max_age) > datetime.now(UTC):
                        return snapshot
                except ValidationError:
                    pass
            return None

        if not self.lock.acquire(blocking=False):
            if cached := cached_snapshot():
                return cached.guidance
            if not self.lock.acquire(timeout=min(QUEUE_SECONDS, budget.remaining())):
                return None
        try:
            if cached := cached_snapshot():
                return cached.guidance
            now = datetime.now(UTC)
            try:
                snapshot = self._lookup(detail, now, budget)
            except (httpx.HTTPError, ValueError):
                return None
            if snapshot.max_age:
                statement = insert(RatingCacheRecord).values(
                    source=SOURCE, ref_key=key, version=CACHE_VERSION,
                    payload=snapshot.model_dump_json(), fetched_at=now.replace(tzinfo=None),
                )
                session.execute(statement.on_conflict_do_update(
                    index_elements=["source", "ref_key"], set_={
                        "payload": statement.excluded.payload, "version": CACHE_VERSION,
                        "fetched_at": statement.excluded.fetched_at,
                    },
                ))
                session.commit()
            return snapshot.guidance
        finally:
            self.lock.release()


def cache_age(response: httpx.Response) -> int:
    directives = {directive.strip() for directive in response.headers.get("cache-control", "").lower().split(",")}
    if {"no-store", "no-cache"} & directives:
        return 0
    match = re.search(r"(?:^|,\s*)max-age=([0-9]{1,9})(?:,|$)",
                      response.headers.get("cache-control", ""), re.IGNORECASE)
    return int(match[1]) if match else 0
