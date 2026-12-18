# Stored Discover Availability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Discover's **Available to watch** filter answer Plex from a stored copy of the Plex library, and keep confirmed Flixtor results in the database across restarts.

**Architecture:** A new `plex_library.py` module owns two tables and a `PlexLibrary` service that lists every movie and show section through new `PlexClient` methods, then matches titles by TMDB, IMDb or TVDB ID with SQL instead of network calls. A new `availability_store.py` module owns a `discover_availability` table. `DiscoverAvailability` loads it into its in-memory cache on startup and writes confirmed Flixtor results back. One Alembic migration adds the three tables.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2 (SQLite), Alembic, httpx, pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-stored-discover-availability-design.md`

All backend commands run from `family_cinema/backend/` with the virtual environment active.

## Global Constraints

- Migration revision `0019_stored_availability`, `down_revision = "0018_progress_source"`.
- Tables: `plex_library_items`, `plex_library_sync`, `discover_availability`.
- Flixtor expiry is unchanged: `FOUND_TTL` (6 hours) when found, `MISSING_TTL` (15 minutes) when not found. Unverified results are never written to the database.
- Warming candidates are titles seen in the last `RECENT_SECONDS` (2 days).
- A Plex check during Discover makes no Plex HTTP request unless the run has `refresh=true`.
- No live Plex fallback for titles missing from the stored copy.
- Never log titles, tokens or server addresses. Store no tokens or server URLs in the new tables.
- Datetimes are stored as naive UTC, like `CatalogueDetailRecord.fetched_at`.
- Keep files under ~500 lines. Python: four-space indentation and `snake_case` names.
- Release `0.8.0` (minor: new behavior), in `family_cinema/config.yaml` and `family_cinema/CHANGELOG.md`.

## Review Focus

1. **A Plex sync that runs past its deadline mid-section** must keep the previous rows for that server and mark it `failed`, not leave a half-written library. Test: `test_sync_failure_mid_section_keeps_previous_rows` (Task 3).
2. **A Plex item whose GUIDs disagree with the title** (for example `tmdb://999` alongside the matching `imdb://tt0000042`) must not count as a match, the same as `_same_title` today. Test: `test_conflicting_ids_do_not_match` (Task 2).
3. **An unreachable shared server that has never synced** makes a title that isn't found anywhere else unverified, not "not found". Test: `test_never_synced_server_makes_misses_unverified` (Task 3).
4. **A Flixtor password change** gives a new source revision. Rows saved under the old revision must not be used and must be deleted on prune. Test: `test_other_revision_rows_are_ignored_and_pruned` (Task 5).
5. **Plex token rejected during sync** (401 from resources) must expire the token as `lookup_plex` does and clear the stored library. Test: `test_unauthorized_sync_expires_token_and_clears_rows` (Task 3).

---

### Task 1: Tables, migration and state transfer

**Files:**
- Create: `family_cinema/backend/family_cinema/plex_library.py` (models only in this task)
- Create: `family_cinema/backend/family_cinema/availability_store.py` (model only in this task)
- Create: `family_cinema/backend/alembic/versions/0019_stored_availability.py`
- Modify: `family_cinema/backend/alembic/env.py` (import `plex_library`, `availability_store` to register tables)
- Modify: `family_cinema/backend/family_cinema/state_transfer.py` (`SUPPORTED_TABLES` plus the three tables; schema check `"0019_stored_availability"`)
- Test: `family_cinema/backend/tests/test_stored_availability_schema.py`

**Interfaces:**
- Produces:
  - `PlexLibraryItemRecord` (`plex_library_items`): `server_id: str` (String(128), PK), `rating_key: str` (String(20), PK), `section_key: str` (String(20)), `kind: str` (String(8), TitleRef kind `movie` or `tv`), `tmdb_id: int | None`, `imdb_id: str | None` (String(16)), `tvdb_id: int | None`, `synced_at: datetime`. Indexes `ix_plex_library_tmdb (kind, tmdb_id)`, `ix_plex_library_imdb (kind, imdb_id)`, `ix_plex_library_tvdb (kind, tvdb_id)`.
  - `PlexLibrarySyncRecord` (`plex_library_sync`): `server_id: str` (String(128), PK), `name: str` (String(120)), `token_revision: str` (String(64)), `status: str` (String(8), `ok` or `failed`), `synced_at: datetime | None`, `sections: str` (Text, JSON `{section_key: contentChangedAt}`).
  - `DiscoverAvailabilityRecord` (`discover_availability`): PK `provider` (String(16)), `source_revision` (String(64)), `kind` (String(8)), `tmdb_id` (Integer); `included: bool`, `paid: bool`, `expires_at: datetime`, `last_seen: datetime | None`.

- [ ] **Step 1: Write the failing test**

```python
def test_fresh_upgrade_creates_stored_availability_tables(tmp_path):
    # upgrade head on a fresh SQLite file (pattern: tests/test_flixtor_settings.py:244)
    assert {"plex_library_items", "plex_library_sync", "discover_availability"} <= tables
    assert version == "0019_stored_availability"

def test_state_transfer_accepts_the_new_schema(settings):
    # an export from a freshly migrated app succeeds (reuse an export helper from tests/test_state_transfer.py)
```

- [ ] **Step 2: Run to verify it fails**

Run: `python -m pytest tests/test_stored_availability_schema.py -q`
Expected: FAIL (tables missing).

- [ ] **Step 3: Add the models, migration, `env.py` imports and `state_transfer.py` changes listed above**

- [ ] **Step 4: Verify**

Run: `python -m pytest tests/test_stored_availability_schema.py tests/test_state_transfer.py tests/test_state_transfer_http.py -q`, then the CI check from a scratch database: `python -m alembic -c alembic.ini upgrade head && python -m alembic -c alembic.ini check`
Expected: PASS; `alembic check` reports no new upgrade operations.

- [ ] **Step 5: Commit**

```bash
git add family_cinema/backend/family_cinema/plex_library.py family_cinema/backend/family_cinema/availability_store.py family_cinema/backend/alembic family_cinema/backend/family_cinema/state_transfer.py family_cinema/backend/tests/test_stored_availability_schema.py
git commit -m "feat(availability): add stored Plex library and Discover availability tables"
```

---

### Task 2: Plex library listing in `PlexClient`

**Files:**
- Modify: `family_cinema/backend/family_cinema/providers/plex.py`
- Modify: `family_cinema/backend/tests/test_plex.py` (`PlexFixture`: when `title` is absent from a `/library/sections/{key}/all` request, return the whole section; add `contentChangedAt` to `/library/sections` when `self.changed_at` is set)
- Test: `family_cinema/backend/tests/test_plex_library.py`

**Interfaces:**
- Produces (all in `providers/plex.py`):
  - `LIBRARY_PAGE_SIZE = 200`
  - `@dataclass(frozen=True) class LibrarySection: key: str; kind: Literal["movie", "tv"]; changed_at: int | None`
  - `@dataclass(frozen=True) class LibraryItem: rating_key: str; kind: Literal["movie", "tv"]; tmdb_id: int | None; imdb_id: str | None; tvdb_id: int | None`
  - `def item_ids(row: dict) -> dict[str, str]`: provider (`tmdb`, `imdb`, `tvdb`) to ID from `guid` and `Guid[].id`, parsed with `EXTERNAL_GUID` and `LEGACY_AGENTS`. If one provider has two different IDs, leave that provider out.
  - `def ids_match(stored: dict[str, str], expected: dict[str, str]) -> bool`: True when at least one provider is in both and every shared provider is equal (the rule in `_same_title`).
  - `PlexClient.servers(client_id: str, token: SecretStr, budget: ProviderBudget) -> list[PlexServer]` (public wrapper for `_resources`).
  - `PlexClient.library_sections(server: PlexServer, client_id: str, budget: ProviderBudget) -> tuple[str, list[LibrarySection]]`: movie and show sections only (Plex `show` becomes `tv`); `changed_at` from `contentChangedAt` when it is an int.
  - `PlexClient.library_items(server: PlexServer, origin: str, section: LibrarySection, client_id: str, budget: ProviderBudget) -> Iterator[LibraryItem]`: pages `/library/sections/{key}/all?includeGuids=1` through `_items` with `LIBRARY_PAGE_SIZE`, skips rows of another type or with no valid rating key, and skips rows with no IDs.
- Leave `_same_title` and `lookup` unchanged; the title page and casting still use them.

- [ ] **Step 1: Write the failing tests** in `tests/test_plex_library.py`

```python
def test_item_ids_reads_modern_and_legacy_guids():
    assert item_ids({"Guid": [{"id": "tmdb://42"}, {"id": "imdb://tt0000042"}]}) == {"tmdb": "42", "imdb": "tt0000042"}
    assert item_ids({"guid": "com.plexapp.agents.thetvdb://1234?lang=en", "Guid": []}) == {"tvdb": "1234"}

def test_conflicting_ids_do_not_match():
    assert not ids_match({"tmdb": "999", "imdb": "tt0000042"}, {"tmdb": "42", "imdb": "tt0000042"})
    assert ids_match({"imdb": "tt0000042"}, {"tmdb": "42", "imdb": "tt0000042"})
    assert not ids_match({"tvdb": "1"}, {"tmdb": "42"})

def test_library_listing_pages_whole_sections_with_guids():
    # with the PlexFixture servers: sections == [("1","movie"),("2","tv"),("3","movie")]
    # section 3 yields LibraryItem("71", "movie", 42, None, None)
    # every section request has includeGuids == "1", no "title" param, Container-Size "200"
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_plex_library.py -q`
Expected: FAIL with ImportError for `item_ids`.

- [ ] **Step 3: Implement the interfaces above in `providers/plex.py`**, and give `_items` a `page_size: int = PAGE_SIZE` parameter.

- [ ] **Step 4: Verify**

Run: `python -m pytest tests/test_plex_library.py tests/test_plex.py tests/test_plex_cast.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add family_cinema/backend/family_cinema/providers/plex.py family_cinema/backend/tests/test_plex.py family_cinema/backend/tests/test_plex_library.py
git commit -m "feat(plex): list whole library sections with external IDs"
```

---

### Task 3: `PlexLibrary` sync and lookup

**Files:**
- Modify: `family_cinema/backend/family_cinema/plex_library.py`
- Test: `family_cinema/backend/tests/test_plex_library.py`

**Interfaces:**
- Consumes: Task 1 models; Task 2 `servers`, `library_sections`, `library_items`, `item_ids`, `ids_match`; `read_plex_token`, `expire_plex_token`, `PlexAccount` from `plex_account.py`.
- Produces:
  - `def token_revision(ciphertext: bytes) -> str`: `sha256(ciphertext).hexdigest()` (the value `provider_sources` already uses for the Plex `Source`).
  - `LibraryStatus = Literal["found", "not_found", "unverified"]`
  - `SYNC_SECONDS = 300`, `REFRESH_SYNC_SECONDS = 60`
  - `class PlexLibrary:`
    - `__init__(self, session_factory, client: PlexClient, data_dir: Path, *, clock: Callable[[], datetime] = utc_now)`
    - `sync(self, budget: ProviderBudget, *, max_age: float = 0) -> bool`: one sync at a time (`threading.Lock`; wait up to `budget.remaining()`). Skip and return True if every server for the current revision synced within `max_age` seconds. Returns False if it timed out waiting or Plex was unreachable.
    - `clear(self) -> None`: delete all rows in both tables.
    - `lookup(self, ref: TitleRef, detail: TitleDetail | None, revision: str) -> LibraryStatus`
    - `async def worker(self, schedule: Callable[[], int]) -> None`: sync once on startup, then sync when `schedule()` (seconds; 0 means warming is off) has passed since the last run. Checks every `WARM_TICK_SECONDS` (15). On every check, if there is no connected `PlexAccount` and stored rows exist, call `clear()`, so a disconnect empties the tables within 15 seconds. Each sync gets a budget with `deadline = monotonic() + SYNC_SECONDS` and runs in `asyncio.to_thread`. Exceptions are logged without details and swallowed.

How `sync` works:

1. No connected `PlexAccount`: `clear()` and return True.
2. `servers()` raises `PlexUnauthorized`: `expire_plex_token(session, ciphertext)`, `clear()`, return False. `PlexUnavailable`: return False and change nothing.
3. Delete sync and item rows for servers that are no longer listed or have another `token_revision`.
4. For each server, call `library_sections`. A section whose `changed_at` is not None and equals the stored value keeps its rows. Any other section is listed in full into memory. Then, in one transaction per server, replace the changed sections' rows, delete rows of sections that are gone, and write the sync row (`status="ok"`, `synced_at=now`, `sections` JSON).
5. `PlexUnavailable`, `httpx.TimeoutException` or a deadline hit for a server: write nothing for its items. Upsert its sync row with `status="failed"` and keep the previous `synced_at` (None if it never synced).

How `lookup` works:

- Read sync rows with `token_revision == revision`. If there are none, return `"unverified"`.
- Expected IDs: `{"tmdb": str(ref.tmdb_id)}`, plus `imdb` from `detail.external_ids.imdb_id`, plus `tvdb` when `ref.kind == "tv"`, both only when `detail` is given.
- Query `plex_library_items` rows of `ref.kind` whose `tmdb_id`, `imdb_id` or `tvdb_id` equals an expected value, on servers in those sync rows. If any row passes `ids_match`, return `"found"`.
- Otherwise return `"unverified"` if any sync row has `synced_at is None`, else `"not_found"`.

- [ ] **Step 1: Write the failing tests** (use `create_app` with `PlexFixture`, `connect` and `store_titles` from `tests/test_plex.py`; call `app.state.plex_library` directly)

```python
def test_sync_stores_items_and_lookup_matches_by_any_id(settings):
    # after sync: lookup(MOVIE 42, detail, rev) == "found"  (section 3, tmdb://42)
    #             lookup(SERIES 9, detail with tvdb 1234, rev) == "found"  (legacy agent)
    #             lookup(SERIES 9, None, rev) == "unverified"  (only tvdb stored; the "offline" server never synced)
    # no "plex.direct" request happens during lookup

def test_never_synced_server_makes_misses_unverified(settings):
    # the fixture's "offline" server has no usable connection → lookup(movie 7) == "unverified"
    # drop "offline" from the fixture, sync again → lookup(movie 7) == "not_found"

def test_unchanged_sections_are_not_listed_again(settings):
    # fixture.changed_at = 100; sync; clear fixture.calls; sync(max_age=0)
    # assert no "/library/sections/{key}/all" calls on the second sync

def test_sync_failure_mid_section_keeps_previous_rows(settings):
    # sync once; make section 3 return 503 on page 2 (or raise); sync again
    # lookup(MOVIE 42) still "found"; sync row status == "failed"

def test_unauthorized_sync_expires_token_and_clears_rows(settings):
    # sync; fixture.revoked = True; sync → False
    # PlexAccount.status == "reauthorization_required"; both tables empty

def test_worker_clears_rows_after_disconnect(settings):
    # sync; set PlexAccount.token_ciphertext = None; run one worker check (patch the sleep)
    # both tables empty

def test_concurrent_refresh_syncs_share_one_listing(settings):
    # two threads call sync(budget, max_age=REFRESH_SYNC_SECONDS); the section listing happens once
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_plex_library.py -q`
Expected: the new tests FAIL (no `PlexLibrary`).

- [ ] **Step 3: Implement `PlexLibrary` and `token_revision` in `plex_library.py`.** Create `app.state.plex_library` in `main.py` before `create_discover_availability`, so the app-based tests can reach it.

- [ ] **Step 4: Verify**

Run: `python -m pytest tests/test_plex_library.py tests/test_plex.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add family_cinema/backend/family_cinema/plex_library.py family_cinema/backend/family_cinema/main.py family_cinema/backend/tests/test_plex_library.py
git commit -m "feat(plex): sync a stored copy of the Plex library"
```

---

### Task 4: Discover reads Plex from the stored library

**Files:**
- Modify: `family_cinema/backend/family_cinema/api/discover_availability.py`
- Modify: `family_cinema/backend/family_cinema/main.py` (start and cancel `plex_library.worker`)
- Test: `family_cinema/backend/tests/test_discover_availability.py`

**Interfaces:**
- Consumes: `PlexLibrary.sync`, `PlexLibrary.lookup`, `PlexLibrary.worker`, `token_revision`, `REFRESH_SYNC_SECONDS`, `SYNC_SECONDS`.
- Produces:
  - `provider_sources` builds the Plex `Source` with `token_revision(plex.token_ciphertext)`; the value is unchanged.
  - `check_source` for `plex`: if `refresh and not background`, call `state.plex_library.sync(budget, max_age=REFRESH_SYNC_SECONDS)` first. Then `lookup(ref, catalogue.get_cached_detail(ref), source.revision)`, which never calls `catalogue.detail`. Map `found` to `Observation(included=True, seconds=0)`, `not_found` to `Observation(seconds=0)` and `unverified` to `UNVERIFIED`. `seconds=0` keeps Plex results out of the in-memory cache, so every check reads the latest sync.
  - `warm_settings` leaves out `plex` as well as `tmdb`.
  - `def library_interval(state) -> int`: `60 * availability_warming_interval_minutes`, or 0 when warming is off. Passed to `plex_library.worker` in `main.py`; cancel it on shutdown like the other workers.

- [ ] **Step 1: Update and add tests**

```python
def test_discover_page_accepts_exact_plex_and_flixtor_matches_and_rechecks_hidden_titles(settings):
    # existing test: after connect(), call app.state.plex_library.sync(ProviderBudget()) before the "both" page
    # assert warm_settings(app.state)[1] has no "plex" source

def test_plex_checks_make_no_plex_requests_after_sync(settings):
    # connect, sync, clear fake_plex.calls; run a page for MOVIE and SERIES
    # both included; fake_plex.calls == []

def test_refresh_resyncs_plex_before_checking(settings):
    # sync; add a movie (tmdb 55) to fixture section 3; normal page → not included
    # page with refresh=True → included
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_discover_availability.py -q`
Expected: the new tests FAIL (Plex is still searched live).

- [ ] **Step 3: Implement the interfaces above**

- [ ] **Step 4: Verify**

Run: `python -m pytest tests/test_discover_availability.py tests/test_background_responsiveness.py tests/test_request_latency.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add family_cinema/backend/family_cinema/api/discover_availability.py family_cinema/backend/family_cinema/main.py family_cinema/backend/tests/test_discover_availability.py
git commit -m "feat(discover): check Plex availability from the stored library"
```

---

### Task 5: Saved Flixtor results

**Files:**
- Modify: `family_cinema/backend/family_cinema/availability_store.py`
- Modify: `family_cinema/backend/family_cinema/discover_availability.py`
- Modify: `family_cinema/backend/family_cinema/api/discover_availability.py`
- Modify: `family_cinema/backend/family_cinema/main.py`
- Test: `family_cinema/backend/tests/test_availability_store.py`, `family_cinema/backend/tests/test_discover_availability.py`

**Interfaces:**
- Consumes: Task 1 `DiscoverAvailabilityRecord`; `Source`, `Observation`, `RECENT_SECONDS` from `discover_availability.py`.
- Produces:
  - `@dataclass(frozen=True) class StoredObservation: source: Source; ref: TitleRef; observation: Observation | None; expires_in: float; seen_ago: float | None`. `observation` is None for rows that have expired but are still recent. `expires_in` and `seen_ago` are seconds relative to now, so the caller can convert them to its monotonic clock.
  - `class AvailabilityStore:`
    - `__init__(self, session_factory, *, clock: Callable[[], datetime] = utc_now)`
    - `save(self, source: Source, ref: TitleRef, observation: Observation) -> None`: upsert with `expires_at = now + observation.seconds`; keep `last_seen`. Does nothing for unverified observations.
    - `touch(self, source: Source, refs: list[TitleRef]) -> None`: upsert `last_seen = now`. New rows get `included=False, paid=False, expires_at=now` (already expired).
    - `load(self) -> list[StoredObservation]`: rows not expired, or seen within `RECENT_SECONDS`.
    - `prune(self, current: tuple[Source, ...]) -> int`: delete rows for persisted providers whose revision isn't in `current`, plus rows that are expired and were last seen over `RECENT_SECONDS` ago (or never). Returns the number deleted.
  - `DiscoverAvailability.__init__(..., store: AvailabilityStore | None = None)`; `PERSISTED: frozenset[Provider] = frozenset({"flixtor"})`. `availability_store.py` imports from `discover_availability.py`, so `discover_availability.py` imports `AvailabilityStore` only under `TYPE_CHECKING`.
  - `async def DiscoverAvailability.load(self) -> None`: for each `StoredObservation`, put observed rows in `cache` with `clock() + expires_in`, and put recent rows in `recent` with `clock() - seen_ago`, oldest first. Called in `main.py` before the worker starts.
  - In `_check`, after a confirmed result for a provider in `PERSISTED`: `await asyncio.to_thread(self.store.save, source, ref, observation)`. On failure, log `"Discover availability could not be saved"` and keep the in-memory result.
  - In `worker`, after each schedule read with sources: `await asyncio.to_thread(self.store.prune, sources)`.
  - `start_check` (endpoint): when `sources` has a Flixtor source, call `state.availability_store.touch(source, titles)` inside the existing `authorize` thread.
  - `main.py`: `app.state.availability_store = AvailabilityStore(app.state.session_factory)`, passed through `create_service`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_availability_store.py
def test_saved_results_reload_with_remaining_time(settings):
    # save(FLIXTOR, MOVIE, Observation(included=True, seconds=21600)); advance clock 1h
    # load() → one StoredObservation, observation.included, expires_in == 18000

def test_unverified_results_are_not_saved(settings):
    # save(FLIXTOR, MOVIE, UNVERIFIED) → load() == []

def test_other_revision_rows_are_ignored_and_pruned(settings):
    # save under Source("flixtor","old"); prune((Source("flixtor","new"),)) == 1; load() == []

def test_touch_keeps_titles_recent_for_two_days(settings):
    # touch(FLIXTOR, [MOVIE]); load() has seen_ago == 0 and observation None
    # clock + RECENT_SECONDS + 1 → prune(...) deletes it

# tests/test_discover_availability.py
def test_flixtor_results_survive_a_new_service_instance():
    # service A with a store: start → check returns included; await
    # service B with the same store: await load(); start → included, not checking, check not called
```

- [ ] **Step 2: Run to verify they fail**

Run: `python -m pytest tests/test_availability_store.py tests/test_discover_availability.py -q`
Expected: FAIL (no `AvailabilityStore`).

- [ ] **Step 3: Implement the interfaces above**

- [ ] **Step 4: Verify**

Run: `python -m pytest -q`
Expected: the whole backend suite passes.

- [ ] **Step 5: Commit**

```bash
git add family_cinema/backend/family_cinema/availability_store.py family_cinema/backend/family_cinema/discover_availability.py family_cinema/backend/family_cinema/api/discover_availability.py family_cinema/backend/family_cinema/main.py family_cinema/backend/tests/test_availability_store.py family_cinema/backend/tests/test_discover_availability.py
git commit -m "feat(discover): keep Flixtor availability results across restarts"
```

---

### Task 6: Docs and release 0.8.0

**Files:**
- Modify: `family_cinema/DOCS.md` (the Available to watch section: Plex answers come from a copy of the library that refreshes at the warming interval and on **Refresh availability**; new Plex additions appear after the next refresh; if warming is off, the copy refreshes only on startup and **Refresh availability**)
- Modify: `family_cinema/CHANGELOG.md` (new `## 0.8.0` entry above `0.7.1`, in the existing plain-language style)
- Modify: `family_cinema/config.yaml` (`version: "0.8.0"`)

- [ ] **Step 1: Make the three edits**

- [ ] **Step 2: Verify**

Run (backend): `python -m pytest -q`. Run (frontend): `npm run test -- --run`, `npm run build` and `npm run e2e`, since the e2e Discover availability flow uses the backend fixture.
Expected: all pass.

- [ ] **Step 3: Commit**

```bash
git add family_cinema/DOCS.md family_cinema/CHANGELOG.md family_cinema/config.yaml
git commit -m "docs(discover): describe stored availability in 0.8.0"
```
