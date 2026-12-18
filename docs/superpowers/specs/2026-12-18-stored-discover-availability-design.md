# Stored Discover availability

Date: 2026-12-18
Status: approved

## Why

With **Available to watch** on, Discover checks every title on the page
against each source (TMDB, Plex, Flixtor) and polls until the checks finish.
TMDB results are already stored in `availability_cache`. Plex and Flixtor
results are kept only in memory, so they are lost on restart, and a fresh Plex
check makes several network calls per title: list servers, list sections, then
a title search in every matching section. The goal is for the filter to answer
from the database instead.

## Goals

- Answer the Plex part of the filter from a stored copy of the Plex library,
  with no Plex network calls during a Discover check.
- Store confirmed Flixtor results in the database so that they survive
  restarts and come back immediately for titles that were checked before.
- Keep background warming going after a restart.

## Non-goals

- TMDB stays as it is (already stored).
- No change to the title page, episode matching or casting. They keep live
  Plex lookups because they need fresh data and episode details.
- No change to the filter's UI or to filtering within one TMDB result page.

## Anti-goals

- A live Plex fallback for titles missing from the stored copy. Most titles
  are not in Plex, so a fallback would make the filter almost as slow as it
  is now.
- Storing Plex tokens or server addresses in the new tables.

## Approaches

1. **Persist per-title observations only** (one table for Plex and Flixtor
   results). Simple, but a title that hasn't been seen still needs the slow
   per-title Plex search.
2. **Stored Plex library plus persisted Flixtor results** (chosen). Plex
   becomes a local lookup for every title. Flixtor can't be listed in full, so
   storing its results is the most that can be done there.
3. **Stored library with a live fallback for misses.** Keeps new Plex
   additions current, but runs the slow path for most titles. Rejected.

The user picked approach 2 and accepted that a new Plex addition appears
after the next sync, which is at most the warming interval (default 30
minutes), or sooner if someone presses Refresh availability.

## Design

### Stored Plex library

New tables (one Alembic migration, `0019_stored_availability`):

- `plex_library_items`: `server_id`, `section_key`, `rating_key` (primary
  key: server_id, rating_key), `kind` (`movie` or `show`), `tmdb_id`,
  `imdb_id`, `tvdb_id` (nullable), `synced_at`. Indexes on
  `(kind, tmdb_id)`, `(kind, imdb_id)` and `(kind, tvdb_id)`.
- `plex_library_sync`: one row per server with `server_id`, `name`,
  `token_revision` (the same SHA-256 of `token_ciphertext` that
  `provider_sources` uses), `status` (`ok` or `failed`), `synced_at`, and
  each section's last `contentChangedAt` (JSON text).

How the sync works:

- A `PlexClient` method lists every movie and show section on each server
  with `includeGuids=1` and yields `(rating_key, kind, guids)`, parsing GUIDs
  with the existing `EXTERNAL_GUID` and `LEGACY_AGENTS` rules. Page size is
  the builder's call; larger pages than the current 50 are fine for a
  background job.
- A section whose `contentChangedAt` is the same as at the last sync is
  skipped. If Plex doesn't send that field, list the section again.
- Each server's rows are replaced in one transaction, so a failed sync keeps
  the previous copy and marks the server `failed`.
- The sync runs on startup, on each warming tick once the interval has
  passed, and when a Discover check is started with `refresh=true`. Only one
  sync runs at a time.
- Rows for servers no longer listed by Plex are deleted. Disconnecting Plex
  or changing its token (a different `token_revision`) deletes all rows.

How the filter checks a title (`check_source` for `plex`):

- The title is included if any row matches its `kind` and `tmdb_id`, or its
  IMDb or TVDB ID when the title's details are already cached
  (`get_cached_detail`). This lookup never fetches details.
- The result is unverified if any server has never synced, or its last sync
  failed and it has no stored rows. Otherwise a missing title is not found.
- These checks make no Plex network calls, except that a run started with
  `refresh=true` syncs first.
- *My call:* If availability warming is turned off, the stored copy refreshes
  only on startup and on Refresh availability, respecting that setting's
  intent to limit background provider traffic.

### Saved Flixtor results

New table `discover_availability`: `provider`, `source_revision`, `kind`,
`tmdb_id` (primary key: all four), `included`, `paid`, `expires_at`,
`last_seen`.

- `DiscoverAvailability` reads from and writes to this table instead of its
  in-memory `cache` for Flixtor. Confirmed results only; unverified results
  stay in memory with their current 2-minute expiry.
- Expiry times stay the same: 6 hours if found (`FOUND_TTL`), 15 minutes if
  not (`MISSING_TTL`).
- `last_seen` is updated whenever a non-TMDB Discover check includes the
  title, and replaces the in-memory `recent` list. Warming picks candidates
  from rows seen in the last 2 days (`RECENT_SECONDS`).
- Rows whose `source_revision` no longer matches the current Flixtor source
  are ignored and deleted.
- *My call:* The warming worker deletes rows that have expired and were last
  seen over 2 days ago. The existing `retention` job only cleans up library
  files, so it isn't the right place.

### Other changes

- Add `plex_library_items`, `plex_library_sync` and `discover_availability`
  to `SUPPORTED_TABLES` in `state_transfer.py`, handled the same way as
  `availability_cache`.
- Database writes happen off the event loop (`asyncio.to_thread`), as other
  checks already do.
- Note the stored Plex library and its refresh timing in `DOCS.md` and the
  changelog. The version bump follows the release rules in `AGENTS.md`
  (minor, for new behaviour).

## Testing

- Sync: GUID parsing (modern and legacy agents), section skip on unchanged
  `contentChangedAt`, a failed sync keeps the previous rows, removed servers
  and token changes clear rows.
- Filter: matches by TMDB, IMDb and TVDB ID; unsynced and failed servers are
  reported as unverified; no Plex HTTP calls during a check.
- Flixtor: results survive a new `DiscoverAvailability` instance, expired and
  stale-revision rows are ignored, and warming candidates come from
  `last_seen`.
- Migration: fresh Alembic upgrade matches the models (CI checks this).

## Left to the builder

- Page size for the library listing, and how sync progress is logged (no
  titles or tokens in logs).
- Whether the sync lives in `providers/plex.py` or a new
  `plex_library.py` module (keep files under ~500 lines).
- Exact wiring of the sync trigger into the existing warming worker.
