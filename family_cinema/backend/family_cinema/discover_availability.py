"""Bounded, shared availability checks for Discover's current result page."""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import logging
from time import monotonic
from typing import TYPE_CHECKING, Callable, Literal
from uuid import uuid4

from pydantic import BaseModel

from .models import Attribution, TitleRef
from .providers.watch_providers import WATCH_ATTRIBUTION

if TYPE_CHECKING:
    from .availability_store import AvailabilityStore

logger = logging.getLogger(__name__)
PAGE_SECONDS = 40
LOOKUP_SECONDS = 12
RUN_SECONDS = 120
CACHE_SIZE = 1024
RUN_LIMIT = 128
QUEUE_LIMIT = 50
RECENT_LIMIT = 128
RECENT_SECONDS = 2 * 86400
WARM_SECONDS = 25
WARM_TITLES = 12
WARM_TICK_SECONDS = 15

Provider = Literal["tmdb", "plex", "flixtor", "jellyfin"]
PERSISTED: frozenset[Provider] = frozenset({"flixtor"})


@dataclass(frozen=True)
class Source:
    provider: Provider
    revision: str


@dataclass(frozen=True)
class Observation:
    included: bool = False
    paid: bool = False
    unverified: bool = False
    seconds: float = 900


UNVERIFIED = Observation(unverified=True, seconds=120)
Work = Observation | asyncio.Task[Observation]
CacheKey = tuple[Source, TitleRef]


class TitleAvailability(BaseModel):
    ref: TitleRef
    included: bool
    paid: bool
    checking: bool
    unverified: bool


class AvailabilityPage(BaseModel):
    run_id: str
    configured: bool
    items: list[TitleAvailability]
    attribution: Attribution | None = None


@dataclass
class Run:
    owner: str
    age_limit: int | None
    sources: tuple[Source, ...]
    deadline: float
    titles: dict[TitleRef, list[Work]]

    def snapshot(self, run_id: str, now: float) -> AvailabilityPage:
        items = []
        for ref, checks in self.titles.items():
            results = []
            pending = False
            for check in checks:
                if isinstance(check, Observation):
                    results.append(check)
                elif check.done():
                    results.append(check.result())
                elif now < self.deadline:
                    pending = True
                else:
                    results.append(UNVERIFIED)
            included = any(result.included for result in results)
            items.append(TitleAvailability(
                ref=ref, included=included, paid=any(result.paid for result in results),
                checking=pending and not included, unverified=any(result.unverified for result in results),
            ))
        return AvailabilityPage(
            run_id=run_id, configured=bool(self.sources), items=items,
            attribution=WATCH_ATTRIBUTION if any(source.provider == "tmdb" for source in self.sources) else None,
        )


class DiscoverAvailability:
    def __init__(
        self, check: Callable[[Source, TitleRef, bool, bool, float], Observation | None],
        schedule: Callable[[], tuple[int, tuple[Source, ...]]], *, clock=monotonic,
        store: "AvailabilityStore | None" = None,
    ):
        self.check = check
        self.schedule = schedule
        self.clock = clock
        self.store = store
        self.cache: OrderedDict[CacheKey, tuple[float, Observation]] = OrderedDict()
        self.inflight: dict[CacheKey, asyncio.Task[Observation]] = {}
        self.runs: OrderedDict[str, Run] = OrderedDict()
        self.recent: OrderedDict[TitleRef, float] = OrderedDict()
        self.limits = {"tmdb": asyncio.Semaphore(1), "plex": asyncio.Semaphore(3),
                       "flixtor": asyncio.Semaphore(1), "jellyfin": asyncio.Semaphore(3)}
        self.closed = False

    async def load(self) -> None:
        """Restore saved results and recently seen titles, as of now."""
        if self.store is None:
            return
        stored = await asyncio.to_thread(self.store.load)
        now = self.clock()
        seen = []
        for item in stored:
            if item.observation is not None:
                self.cache[(item.source, item.ref)] = (now + item.expires_in, item.observation)
            if item.seen_ago is not None:
                seen.append((item.seen_ago, item.ref))
        self._trim(self.cache, CACHE_SIZE)
        for seen_ago, ref in sorted(seen, key=lambda entry: -entry[0]):
            self.recent[ref] = now - seen_ago
            self.recent.move_to_end(ref)
        self._trim(self.recent, RECENT_LIMIT)

    @staticmethod
    def _trim(mapping: OrderedDict, size: int) -> None:
        while len(mapping) > size:
            mapping.popitem(last=False)

    def _cached(self, key: CacheKey, now: float, refresh: bool) -> Observation | None:
        entry = self.cache.get(key)
        if entry and now < entry[0] and (not refresh or entry[1].unverified):
            self.cache.move_to_end(key)
            return entry[1]
        return None

    async def _check(self, key: CacheKey, refresh: bool, background: bool, deadline: float) -> Observation:
        source, ref = key
        limit = self.limits[source.provider]
        try:
            remaining = deadline - self.clock()
            if remaining <= 0:
                return UNVERIFIED
            await asyncio.wait_for(limit.acquire(), remaining)
            try:
                now = self.clock()
                if self.closed or now >= deadline:
                    return UNVERIFIED
                observation = await asyncio.to_thread(
                    self.check, source, ref, refresh, background, min(deadline, now + LOOKUP_SECONDS),
                )
                if observation is None:
                    return UNVERIFIED
                if self.clock() >= deadline:
                    return UNVERIFIED
                if observation.seconds > 0:
                    # Zero-second results (Plex, Jellyfin) stay out, so they cannot evict results worth keeping.
                    self.cache[key] = (self.clock() + observation.seconds, observation)
                    self.cache.move_to_end(key)
                    self._trim(self.cache, CACHE_SIZE)
                if self.store is not None and source.provider in PERSISTED and not observation.unverified:
                    try:
                        await asyncio.to_thread(self.store.save, source, ref, observation)
                    except Exception:
                        logger.warning("Discover availability could not be saved")
                return observation
            finally:
                limit.release()
        except TimeoutError:
            return UNVERIFIED
        except Exception:
            logger.warning("Discover availability check failed for %s tmdb_id=%d", source.provider, ref.tmdb_id)
            return UNVERIFIED
        finally:
            del self.inflight[key]

    def _start(self, key: CacheKey, now: float, deadline: float, *, refresh: bool, background: bool = False) -> Work:
        if (cached := self._cached(key, now, refresh)) is not None:
            return cached
        if refresh and not background:
            # A forced recheck supersedes an older match, even if the queue times out.
            self.cache.pop(key, None)
        if key in self.inflight:
            return self.inflight[key]
        if self.closed or sum(source.provider == key[0].provider for source, _ in self.inflight) >= QUEUE_LIMIT:
            return UNVERIFIED
        task = asyncio.create_task(self._check(key, refresh, background, deadline))
        self.inflight[key] = task
        return task

    def start(self, owner: str, age_limit: int | None, sources: tuple[Source, ...],
              titles: list[TitleRef], refresh: bool) -> AvailabilityPage:
        now = self.clock()
        deadline = now + PAGE_SECONDS
        if any(source.provider != "tmdb" for source in sources):
            for ref in titles:
                self.recent[ref] = now
                self.recent.move_to_end(ref)
            self._trim(self.recent, RECENT_LIMIT)
        run = Run(owner, age_limit, sources, deadline, {
            ref: [self._start((source, ref), now, deadline, refresh=refresh) for source in sources]
            for ref in titles
        })
        run_id = uuid4().hex
        self.runs[run_id] = run
        self._trim(self.runs, RUN_LIMIT)
        return run.snapshot(run_id, now)

    def read(self, run_id: str, owner: str, age_limit: int | None, sources: tuple[Source, ...]) -> AvailabilityPage | None:
        run = self.runs.get(run_id)
        now = self.clock()
        if (run is None or now >= run.deadline + RUN_SECONDS
                or (run.owner, run.age_limit, run.sources) != (owner, age_limit, sources)):
            return None
        return run.snapshot(run_id, now)

    async def _warm_source(self, source: Source, interval: int, deadline: float) -> None:
        now = self.clock()
        candidates = []
        for ref, seen in self.recent.items():
            if now - seen >= RECENT_SECONDS:
                continue
            key = (source, ref)
            entry = self.cache.get(key)
            if entry is None or entry[0] <= (now if entry[1].unverified else now + interval):
                candidates.append((entry[0] if entry else 0, -seen, ref))
        candidates.sort(key=lambda candidate: candidate[:2])
        for _, _, ref in candidates[:WARM_TITLES]:
            now = self.clock()
            if now >= deadline or any(other.provider == source.provider for other, _ in self.inflight):
                return
            work = self._start((source, ref), now, deadline, refresh=True, background=True)
            if isinstance(work, asyncio.Task):
                observation = await asyncio.shield(work)
                if observation.unverified:
                    return

    async def worker(self) -> None:
        last_run = None
        while True:
            await asyncio.sleep(WARM_TICK_SECONDS)
            try:
                interval, sources = await asyncio.to_thread(self.schedule)
                if self.store is not None:
                    # Prune against the current sources, also when warming is off or Flixtor is gone.
                    await asyncio.to_thread(self.store.prune, sources)
                now = self.clock()
                if not interval or not sources:
                    last_run = None
                elif self.recent and (last_run is None or now >= last_run + interval):
                    last_run = now
                    await asyncio.gather(*(self._warm_source(source, interval, now + WARM_SECONDS) for source in sources))
            except Exception:
                logger.warning("Discover availability warming could not run")

    async def close(self) -> None:
        self.closed = True
        await asyncio.gather(*self.inflight.values())
