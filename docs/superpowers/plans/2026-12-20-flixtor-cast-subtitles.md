# Flixtor Cast Subtitles Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let household members pick Flixtor subtitles before casting and change them from Now Playing, by serving the receiver an edited HLS master from Family Cinema's LAN relay.

**Architecture:** The Flixtor provider exposes caption tracks from the player response next to the validated stream. With a caption chosen, the backend builds a master copy (Flixtor's variants plus one `TYPE=SUBTITLES` rendition) and a one-segment subtitle playlist, and the existing relay (`plex_relay.py`) serves both behind a capability. Off casts the direct CDN URL exactly as today. A Now Playing change recasts on the same receiver and seeks to an in-memory restart point.

**Tech Stack:** Python 3.12, FastAPI, httpx, pydantic, pytest; React, TypeScript, Vitest, React Testing Library, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-20-flixtor-cast-subtitles-design.md`

## Global Constraints

- Signed CDN URLs, caption URLs and relay capabilities never reach React, logs, the database or browser storage. API responses carry caption labels only.
- Caption URLs are accepted only if HTTPS, on the configured Flixtor origin's host, path ending `.vtt`, and no userinfo, query or fragment.
- Labels: control characters removed, `"` removed, trimmed, cut to 64 characters.
- Off (`subtitles` null) casts exactly as today: direct `RemoteMedia`, no relay.
- Duration match tolerance for Flixtor resume and restart seeks: `0.5` seconds.
- The HA option key stays `plex_cast_url`; user-facing text calls it the **Cast media relay**.
- Exact copy: "These subtitles are no longer offered. Choose again." · "Subtitles need the Cast media relay. Ask an administrator to set it up." · "No subtitles from Flixtor" · "Loading subtitles…" · "Changing subtitles restarts playback on the TV at the current spot." · "Original audio (Flixtor offers one)".
- New Python provider code goes in new modules; `providers/flixtor.py` gains only thin methods (it is already over 500 lines).
- All test data synthetic. Backend tests can't import on Windows (`os.O_DIRECTORY`); run them in Docker from the repo root:
  `docker run --rm -v "$(pwd -W):/repo" -w /repo/family_cinema/backend family-cinema-backend-test:latest python -m pytest -q -p no:cacheprovider <tests>` (Git Bash). Frontend: from `family_cinema/frontend`, `npm run test -- --run <file>`, `npm run build`, `npm run e2e`.

## Review Focus

1. A caption label containing `"`, commas or line breaks must not break the master copy's `#EXT-X-MEDIA` line (Task 2 test).
2. A Flixtor `file` that is a media playlist, not a master, must still get subtitles (wrapped in a one-variant master) (Task 2 test).
3. A subtitle change while the cast is still connecting (no reported position) must start where the original cast would, not at 0 (Task 6 test).
4. A second subtitle change while the first restart is in flight must be refused with a clear message, not cast twice (Task 6 test).
5. Watch history resume with a remembered label that Flixtor no longer offers, or with the relay off, must resume without subtitles instead of failing (Task 5 test).

---

### Task 0: Branch and baseline

- [ ] **Step 1:** `git switch -c feat/flixtor-cast-subtitles` from `main`.
- [ ] **Step 2:** Commit the existing track check and the spec by path (leave `App.tsx` and unrelated files alone):
  `git add -- family_cinema/backend/family_cinema/flixtor_track_check.py family_cinema/backend/family_cinema/providers/flixtor_tracks.py family_cinema/backend/family_cinema/providers/flixtor.py family_cinema/backend/tests/test_flixtor_tracks.py docs/flixtor-integration/08-direct-cast-prototype.md docs/superpowers/specs/2026-12-20-flixtor-cast-subtitles-design.md docs/superpowers/plans/2026-12-20-flixtor-cast-subtitles.md`
  then `git commit -m "feat(flixtor): add a track check and the cast subtitles design" -- <same paths>`.
- [ ] **Step 3:** Run the Flixtor backend tests in Docker: `tests/test_flixtor_tracks.py tests/test_flixtor_playback.py tests/test_flixtor_episode_playback.py tests/test_flixtor_cast_api.py`. Expected: all pass.

### Task 1: Duration tolerance for Flixtor resume

**Files:**
- Modify: `family_cinema/backend/family_cinema/progress.py`, `playback.py` (`_observe_remote`), `ha.py` (`control_remote`)
- Test: `family_cinema/backend/tests/test_flixtor_cast_api.py`, `tests/test_progress.py`

**Interfaces:**
- Produces: `DURATION_TOLERANCE = 0.5` and `same_duration(a: float | None, b: float | None) -> bool` in `progress.py` (False if either is None).

- [ ] **Step 1: Write failing tests.** In `test_progress.py`: `test_same_duration_allows_half_a_second` asserting `same_duration(8177.927993, 8177.928)`, `same_duration(120, 120.5)`, `not same_duration(120, 120.6)`, `not same_duration(None, 120)`. In `test_flixtor_cast_api.py`, extend the parametrize of `test_flixtor_checkpoint_survives_restart_and_resumes_only_matching_duration` with `(120.000007, False)` and change the branch to `if resume_duration != 140:` so that case expects the seek to 60.
- [ ] **Step 2:** Run both tests in Docker. Expected: FAIL (import error; no seek for 120.000007).
- [ ] **Step 3: Implement.** Add `same_duration`. Replace the two `event.duration != saved.duration` checks in `PlaybackService._observe_remote` and the `current.duration != expected_duration` check in `HAAdapter.control_remote` with `not same_duration(...)`. Local managed playback checks stay exact.
- [ ] **Step 4:** Run `tests/test_progress.py tests/test_flixtor_cast_api.py tests/test_plex_cast.py tests/test_ha.py`. Expected: PASS.
- [ ] **Step 5:** Commit: `fix(playback): accept sub-second duration differences when resuming streams`.

### Task 2: Caption tracks and subtitle playlists (pure functions)

**Files:**
- Create: `family_cinema/backend/family_cinema/providers/flixtor_subtitles.py`
- Modify: `providers/flixtor_tracks.py` (rename `_text` to public `clean_text`; also remove `"`)
- Test: `family_cinema/backend/tests/test_flixtor_subtitles.py`

**Interfaces:**
- Produces, in `flixtor_subtitles.py`:
  - `@dataclass(frozen=True) class CaptionTrack: label: str; default: bool; url: str = field(repr=False)`
  - `caption_tracks(payload: dict, origin: str) -> list[CaptionTrack]` — `kind == "captions"` entries only, in Flixtor's order, URL rules from Global Constraints, labels via `clean_text`, entries with no label or a rejected URL dropped, duplicate labels keep the first.
  - `choose_caption(tracks: list[CaptionTrack], label: str) -> CaptionTrack | None` — exact label match.
  - `SUBTITLE_PLAYLIST = "subtitles.m3u8"`
  - `subtitle_master(playlist: str, playlist_url: str, label: str) -> str` — makes every variant URI absolute against `playlist_url`, adds `#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="fc-subs",NAME="<label>",DEFAULT=YES,AUTOSELECT=YES,URI="subtitles.m3u8"` before the first `#EXT-X-STREAM-INF`, and appends `,SUBTITLES="fc-subs"` to each `#EXT-X-STREAM-INF` line. If `playlist` has no `#EXT-X-STREAM-INF` (a media playlist), returns `#EXTM3U`, the media line, `#EXT-X-STREAM-INF:BANDWIDTH=1,SUBTITLES="fc-subs"` and `playlist_url`. Existing `#EXT-X-MEDIA` lines with `TYPE=SUBTITLES` are dropped.
  - `subtitle_playlist(vtt_url: str, duration: float) -> str` — `#EXTM3U`, `#EXT-X-VERSION:3`, `#EXT-X-PLAYLIST-TYPE:VOD`, `#EXT-X-TARGETDURATION:<ceil(duration)>`, `#EXTINF:<duration .3f>,`, the URL, `#EXT-X-ENDLIST`.

- [ ] **Step 1: Write failing tests** (synthetic origin `https://flixtor.vip`, CDN `https://media.xcdn.to/hls/master?vp=1&sig=synthetic`):
  - `test_caption_tracks_keep_captions_on_the_flixtor_host`: payload with captions English (default) and French on `https://flixtor.vip/sub/a/en.vtt`, a thumbnails entry, a caption on `https://evil.example/x.vtt`, one with `?token=x`, one `.srt`, one `http://` → `[("English", True), ("French", False)]` as `(label, default)`.
  - `test_caption_labels_are_cleaned_and_deduplicated`: labels `'Eng"lish\n'` and a second `English` → one track labelled `English`; a 100-char label is cut to 64.
  - `test_subtitle_master_adds_one_rendition_and_absolute_variants`: master with two relative variants and an existing `TYPE=SUBTITLES` line → output contains exactly one `TYPE=SUBTITLES` line with `NAME="English"`, both variant lines end `,SUBTITLES="fc-subs"`, both variant URIs start `https://media.xcdn.to/hls/`.
  - `test_subtitle_master_wraps_a_media_playlist` (Review Focus 2).
  - `test_subtitle_master_label_cannot_break_the_tag` (Review Focus 1): label from `caption_tracks` with `"`, `,` and `\n` → the `#EXT-X-MEDIA` line parses with `flixtor_tracks._attributes` to `NAME` equal to the cleaned label and the output has the same line count as the clean-label case.
  - `test_subtitle_playlist_is_one_vod_segment`: duration `8177.928` → `#EXT-X-TARGETDURATION:8178`, `#EXTINF:8177.928,`, the URL, ends with `#EXT-X-ENDLIST\n`.
- [ ] **Step 2:** Run `tests/test_flixtor_subtitles.py tests/test_flixtor_tracks.py` in Docker. Expected: FAIL (module missing).
- [ ] **Step 3:** Implement the module and the `clean_text` rename (update its two callers in `flixtor_tracks.py`).
- [ ] **Step 4:** Run the same tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(flixtor): build subtitle playlists from caption tracks`.

### Task 3: Provider returns stream, duration and captions

**Files:**
- Modify: `family_cinema/backend/family_cinema/providers/flixtor.py`
- Test: `family_cinema/backend/tests/test_flixtor_subtitles.py` (service section)

**Interfaces:**
- Consumes: Task 2's `CaptionTrack`, `caption_tracks`.
- Produces, in `flixtor.py`:
  - `_validate_hls(...)` now returns `ValidatedHls(playlist: str, duration: float)` — `playlist` is the top-level text, `duration` the sum of `#EXTINF` values of the first media playlist read. Existing callers ignore it.
  - `@dataclass(frozen=True) class FlixtorStream: media: RemoteMedia; playlist: str = field(repr=False); duration: float; captions: tuple[CaptionTrack, ...]`
  - `FlixtorService.cast_stream(ref, imdb_id, credentials, on_signed_in=None, *, deadline=None, native_player=False) -> FlixtorStream | None` — today's `playback()` body, also returning playlist, duration and `caption_tracks(payload, self.base_url)`.
  - `FlixtorService.playback(...)` keeps its signature and returns `stream.media if stream else None`.
  - `FlixtorService.caption_choices(ref, imdb_id, credentials, on_signed_in=None, *, deadline=None) -> list[CaptionChoice]` with `CaptionChoice(label: str, default: bool)` (pydantic, `extra="forbid"`); reads the player response only (no playlists); caches per `(subject, credentials.revision)` for 5 minutes, max 512 entries like `_remember`. Returns `[]` when the title isn't found; raises `FlixtorUnavailable` like `playback`.

- [ ] **Step 1: Write failing tests** using `PlaybackFeed` / `EpisodeFeed` with `player_text` containing two caption tracks on `https://flixtor.vip/sub/...vtt`:
  - `test_cast_stream_returns_captions_and_duration`: `stream.duration == 4.0` with the default `MEDIA` fixture; labels `["English", "French"]`; `"sig=" not in repr(stream)`.
  - `test_caption_choices_lists_labels_without_reading_playlists`: `feed.manifest_calls == []`, result `[CaptionChoice(label="English", default=True), ...]`.
  - `test_caption_choices_are_cached_per_revision`: second call makes no new `/ajax/v4/` request.
  - `test_caption_choices_for_an_episode_use_the_episode_player`: `feed.player_calls == ["/ajax/v4/e/555/2/6"]`.
- [ ] **Step 2:** Run in Docker. Expected: FAIL.
- [ ] **Step 3:** Implement. Reuse `_found_url` and `_player`.
- [ ] **Step 4:** Run `tests/test_flixtor_subtitles.py tests/test_flixtor_playback.py tests/test_flixtor_episode_playback.py tests/test_flixtor_tracks.py`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(flixtor): expose caption tracks with the cast stream`.

### Task 4: Relay serves subtitle playlists

**Files:**
- Modify: `family_cinema/backend/family_cinema/remote_media.py`, `plex_relay.py`, `ha.py` (`play_remote_media` type check), `playback.py` (`request_remote` type check), `config.yaml` (`ports_description` → `Cast media relay (Plex casting and Flixtor subtitles)`)
- Test: `family_cinema/backend/tests/test_plex_cast.py` (relay section) or new `tests/test_cast_relay_playlists.py`

**Interfaces:**
- Produces:
  - `remote_media.RelayPlaylistMedia(url: str (repr=False), native_player: bool = False)` with `media_type = HLS`, `validate()` requiring `plex_relay_origin(origin)` and path `^/cast-hls/[A-Za-z0-9_-]{43}/master\.m3u8$`, no query/fragment/userinfo; `cast_content_type` like `RemoteMedia` (`"video"` when native).
  - `PlexRelay.issue_playlists(master: str, subtitles: str, native_player: bool, valid: Callable[[], bool]) -> tuple[RelayPlaylistMedia, Callable[[], None]]` — raises `PlexRelayError("Subtitles need the Cast media relay. Ask an administrator to set it up.")` without an origin; same lease rules as `issue` (start lease, active lease once `master.m3u8` is fetched, `MAX_LEASES`).
  - Route `GET|HEAD|OPTIONS /cast-hls/{capability}/{name}` with `name` in `master.m3u8`, `subtitles.m3u8`; 404 for anything else, a query string, or an unavailable/invalid lease; body from memory; `Content-Type: application/vnd.apple.mpegurl`, `Cache-Control: no-store`, `Access-Control-Allow-Origin: *`, plus the existing nosniff/no-referrer headers.
  - `request_remote` accepts `RemoteMedia | RelayPlaylistMedia` for provider `flixtor`; `play_remote_media` accepts `RelayPlaylistMedia`.
- [ ] **Step 1: Write failing tests** with `PlexRelay("http://192.168.1.20:8100")` and `TestClient(relay.app)`:
  - `test_relay_serves_both_playlists_from_memory`: bodies equal inputs, content type and CORS headers as above, `media.url` matches the path rule.
  - `test_relay_refuses_unknown_names_queries_and_revoked_leases`: `/cast-hls/<cap>/other.m3u8`, `?x=1`, after `revoke()`, and with `valid` returning False → 404.
  - `test_relay_playlists_need_a_configured_relay`: `PlexRelay(None).issue_playlists(...)` raises with the exact message.
  - `test_remote_cast_dispatches_relay_playlist_as_video_in_native_mode` (in `test_ha_remote_cast.py` style): `play_remote_media` posts `media_content_type == "video"` for native and `application/x-mpegURL` otherwise.
- [ ] **Step 2:** Run in Docker. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the new tests plus `tests/test_plex_cast.py tests/test_ha_remote_cast.py tests/test_remote_media.py tests/test_package.py`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(cast): serve Flixtor subtitle playlists from the Cast media relay`.

### Task 5: Cast API with subtitles

**Files:**
- Modify: `family_cinema/backend/family_cinema/api/flixtor.py`, `remote_cast.py`, `playback.py` (`request_remote`)
- Test: `family_cinema/backend/tests/test_flixtor_subtitle_api.py` (new; reuse `fixture_app`, `RemoteHA`, `BODY`, `HEADERS` from `test_flixtor_cast_api.py`)

**Interfaces:**
- Consumes: Task 3 `cast_stream`, `caption_choices`; Task 4 `issue_playlists`; Task 2 `choose_caption`, `subtitle_master`, `subtitle_playlist`.
- Produces:
  - `FlixtorCast` gains `subtitles: str | None = Field(default=None, min_length=1, max_length=64)` and `subtitles_optional: bool = False`.
  - `GET /api/flixtor/subtitles/{kind}/{tmdb_id}` with optional `season`, `episode` query → `SubtitleOptions(available: bool, choices: list[CaptionChoice])`; `available` is `request.app.state.plex_relay.origin is not None`; `not_configured` account → `available=False, choices=[]`; temporary failure → 503 as `/cast`.
  - `remote_cast.SubtitleState(available: bool, active: str | None, choices: tuple[str, ...])` and `RemoteCastView.subtitles: SubtitleState | None = None`, preserved in every `RemoteCastView(...)` rebuild in `remote_cast.py`.
  - `PlaybackService.request_remote(..., subtitles: SubtitleState | None = None)` stores it on the `RemoteCast` view.
  - Cast flow: with `subtitles` set, resolve via `cast_stream`; if `choose_caption` finds nothing → 409 "These subtitles are no longer offered. Choose again." (or, with `subtitles_optional`, cast Off); if the relay has no origin → 409 with the relay message (or Off with `subtitles_optional`); otherwise `issue_playlists(subtitle_master(stream.playlist, stream.media.url, track.label), subtitle_playlist(track.url, stream.duration), query.native_player, valid)` where `valid` checks the credential revision is unchanged, and pass the relay `revoke` to `request_remote`. Every Flixtor cast stores `SubtitleState(available=relay configured, active=label or None, choices=labels)`.
- [ ] **Step 1: Write failing tests** (a `PlaybackFeed` whose player JSON has English and French captions; settings with `plex_cast_url="http://127.0.0.1:8100"` and `plex_relay_port=None` for the relay cases):
  - `test_subtitle_options_list_labels_only`: response `{"available": true, "choices": [{"label": "English", "default": true}, {"label": "French", "default": false}]}`; `"vtt" not in response.text`.
  - `test_cast_with_subtitles_sends_the_relay_master`: `RemoteHA.media` is a `RelayPlaylistMedia`; fetching `/cast-hls/<cap>/master.m3u8` from `app.state.plex_relay.app` contains `NAME="English"`; `/api/flixtor/now-playing` shows `subtitles == {"available": true, "active": "English", "choices": ["English", "French"]}`; no `sig=` or `.vtt` in any API response.
  - `test_cast_without_subtitles_is_unchanged`: `RemoteHA.media` is a `RemoteMedia` equal to `MEDIA_URL`.
  - `test_cast_with_a_missing_label_is_refused`: `subtitles="Klingon"` → 409 with the exact message; `RemoteHA.sent is False`.
  - `test_cast_with_subtitles_needs_the_relay`: no `plex_cast_url` → 409 with the relay message.
  - `test_optional_subtitles_fall_back_to_off` (Review Focus 5): `subtitles="Klingon", subtitles_optional=True` and, separately, relay off → success with `RemoteMedia`, `active is None`.
- [ ] **Step 2:** Run in Docker. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the new file plus `tests/test_flixtor_cast_api.py tests/test_flixtor_episode_cast_api.py tests/test_plex_cast.py`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(flixtor): cast with a chosen subtitle language`.

### Task 6: Change subtitles during a cast

**Files:**
- Modify: `family_cinema/backend/family_cinema/remote_cast.py`, `playback.py`, `api/flixtor.py`
- Test: `family_cinema/backend/tests/test_flixtor_subtitle_api.py`

**Interfaces:**
- Consumes: Task 5 cast flow (factor it into `_resolve_media(request, query) -> tuple[revision, media, revoke | None, SubtitleState]` so both endpoints share it).
- Produces:
  - `remote_cast.RestartPoint(position: float, duration: float)` (frozen dataclass); `RemoteCast` gains `restart: RestartPoint | None`.
  - `PlaybackService.remote_restart(owner: str, session_id: str) -> RemoteRestart` with `RemoteRestart(receiver_id: str, registry_id: str, ref: TitleRef | EpisodeRef, native_player: bool, point: RestartPoint | None)`: reads the receiver state now and uses `PlayerState.current_position(now)` and its duration when the cast is confirmed playing or paused; otherwise `point=None`, and the change casts with `resume=None` so the saved checkpoint applies exactly as for a normal cast (Review Focus 3).
  - `request_remote(..., session_id: str | None = None, restart_at: RestartPoint | None = None)`: reuses `session_id` as the new view id; with `restart_at`, skips the DB checkpoint lookup and `_observe_remote` seeks once to `restart_at.position` when the receiver reports a duration that `same_duration` matches, without comparing to the stored checkpoint, and doesn't save progress until the position reaches `restart_at.position - 1`. Nothing about the restart point is written to the database.
  - `POST /api/flixtor/now-playing/{session_id}/subtitles` with body `{"subtitles": str | null}` → `{"status": "requested", "session_id": <same id>}`; same age, account-revision and ownership checks as `/cast`; casts with `replace_playback=True`, `native_player` taken from the session's original request (store it on `RemoteCast`).
- [ ] **Step 1: Write failing tests** (using `ReplacingFixture` from `test_flixtor_cast_api.py` so play/seek calls are recorded):
  - `test_changing_subtitles_restarts_at_the_current_spot`: cast with English; observe playing at 600 of 8177.93; post change to French → second `play_media` with a new relay URL; observe playing at 0 with duration 8177.928 → one `media_seek` near 600 (within 2 s); view `id` unchanged and `subtitles.active == "French"`; the first capability now 404s.
  - `test_turning_subtitles_off_uses_the_direct_stream`: change to `null` → second `play_media` with `MEDIA_URL`.
  - `test_change_before_playback_starts_keeps_the_resume_point` (Review Focus 3): cast with `resume: True` and a saved checkpoint at 60; change before any observation → after restart, seek to 60.
  - `test_concurrent_changes_are_refused` (Review Focus 4): hold the first change inside `play_remote_media` (an `asyncio.Event` in the fake HA), send a second → 409 "Receiver playback verification already in progress".
  - `test_restart_point_is_not_saved_as_progress`: after the change and before the receiver reports ≥ 599, `GET /api/progress/history` still shows the last receiver-reported position.
  - `test_other_profiles_cannot_change_subtitles`: different profile → 409 "Cast session not found".
- [ ] **Step 2:** Run in Docker. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the subtitle API tests plus `tests/test_flixtor_cast_api.py tests/test_flixtor_episode_cast_api.py tests/test_plex_cast.py tests/test_playback.py`. Expected: PASS. Then the full backend suite from the repo root mount. Expected: all pass.
- [ ] **Step 5:** Commit: `feat(flixtor): change subtitles from Now Playing`.

### Task 7: Subtitle picker in Watch on TV and Watch history

**Files:**
- Modify: `family_cinema/frontend/src/App.tsx` (`useLastTv` → also remembers subtitles), `components/ui.tsx` (`TvMemoryContext`), `components/FlixtorDirectCast.tsx`, `components/WatchHistoryEntries.tsx`, `types.ts`
- Create: `family_cinema/frontend/src/components/SubtitlePicker.tsx`
- Test: `family_cinema/frontend/src/__tests__/flixtor-cast.test.tsx`, `__tests__/watch-history.test.tsx`

**Interfaces:**
- Consumes: Task 5 endpoints.
- Produces:
  - `TvMemoryContext` value gains `lastSubtitles: string | null` and `rememberSubtitles: (label: string | null) => void`, stored under `"family-cinema:last-subtitles:" + profileScope` (`null` means Off; a missing key also means Off).
  - `types.ts`: `SubtitleOptions { available: boolean; choices: { label: string; default: boolean }[] }` and `SubtitleState { available: boolean; active: string | null; choices: string[] }`.
  - `SubtitlePicker({ value, onChange, options, loading, error, disabled }: { value: string | null; onChange: (label: string | null) => void; options?: SubtitleOptions; loading: boolean; error?: string; disabled?: boolean })` — a labelled `<select>` "Subtitles" with "Off" first, the copy from Global Constraints for loading/none/relay-off (relay hint wrapped in `AdminHint` as other admin hints are).
  - `ProviderCastControls` gains optional `onCast?: () => void`, called after a successful cast. `FlixtorDirectCast` loads `flixtor/subtitles/...`, starts at `lastSubtitles` when listed (else Off), sends `subtitles` in `selection`, and calls `rememberSubtitles` in `onCast`. Watch history's Flixtor resume sends `subtitles: lastSubtitles, subtitles_optional: true` and shows no picker.
- [ ] **Step 1: Write failing tests** with mocked fetch:
  - `flixtor-cast.test.tsx`: "starts at the remembered subtitles and sends them" (remembered `French` in localStorage → select shows French; cast body has `subtitles: "French"`); "falls back to Off when the remembered label isn't offered"; "disables the picker with the relay hint when subtitles aren't available"; "shows No subtitles from Flixtor when the list is empty"; "remembers the choice after a successful cast"; "Cast stays available while subtitles load and sends no subtitles" (the list request never resolves; the cast body has no `subtitles` key).
  - `watch-history.test.tsx`: "Flixtor resume sends the remembered subtitles as optional" (body has `subtitles: "English", subtitles_optional: true`; no Subtitles select in the dialog).
- [ ] **Step 2:** `npm run test -- --run src/__tests__/flixtor-cast.test.tsx src/__tests__/watch-history.test.tsx`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Same tests, then `npm run test -- --run` and `npm run build`. Expected: PASS, no type errors.
- [ ] **Step 5:** Commit: `feat(flixtor): pick subtitles before casting`.

### Task 8: Subtitle picker in Now Playing

**Files:**
- Modify: `family_cinema/frontend/src/pages/NowPlaying.tsx`
- Test: `family_cinema/frontend/src/__tests__/now-playing-subtitles.test.tsx` (new)

**Interfaces:**
- Consumes: Task 6 endpoint; `SubtitleState`; `SubtitlePicker`; `rememberSubtitles`.
- Produces: `Cast` gains `subtitles?: SubtitleState | null`. For `provider === "flixtor"` with `subtitles`, the tracks list shows the picker (value `active`, choices from `choices`) with the restart hint, and the audio row "Original audio (Flixtor offers one)". Plex and local keep today's rows.
- [ ] **Step 1: Write failing tests:** "changing subtitles posts to the session and remembers it" (POST `flixtor/now-playing/<id>/subtitles` with `{subtitles: "French"}`; `rememberSubtitles("French")`); "the picker is disabled while connecting and while a change is in flight"; "Plex casts keep the unavailable rows"; "shows an error notice when the change is refused".
- [ ] **Step 2:** `npm run test -- --run src/__tests__/now-playing-subtitles.test.tsx`. Expected: FAIL.
- [ ] **Step 3:** Implement. Disable while `session.status === "requested"`, while a control or change is in flight, or when `!subtitles.available`.
- [ ] **Step 4:** Same test, then the full Vitest run and `npm run build`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(now-playing): change Flixtor subtitles during a cast`.

### Task 9: End-to-end flow and documentation

**Files:**
- Modify: `family_cinema/backend/tests/ingress_fixture.py` (Flixtor instance: `plex_cast_url="http://127.0.0.1:8100"`, `plex_relay_port=None`, `PlaybackFeed` with English and French captions), `family_cinema/frontend/e2e/streaming.spec.ts`, `family_cinema/DOCS.md`, `docs/flixtor-integration/08-direct-cast-prototype.md`, `family_cinema/CHANGELOG.md` (add the entry under the next release heading the repo uses; versioning happens at release)
- [ ] **Step 1: Write the failing Playwright test** "casts a Flixtor movie with subtitles and changes them in Now Playing": open the fixture title, choose Flixtor, pick English, cast; assert the fixture receiver's last `play_media` content ID contains `/cast-hls/`; in Now Playing choose French; assert a second `play_media` and that the Subtitles select shows French.
- [ ] **Step 2:** `npm run build && npm run e2e -- streaming.spec.ts` with the backend environment active (Docker or WSL, since the backend can't import on Windows). Expected: FAIL.
- [ ] **Step 3:** Update the fixture; update DOCS: replace the "no subtitle or audio-track controls" paragraph with how to pick and change subtitles, that subtitles need the **Cast media relay** (the `plex_cast_url` option and port), that changing restarts at the current spot, that Watch history resume uses the remembered choice, and that Flixtor offers one audio track. Rename "Plex Cast media relay" to "Cast media relay" in DOCS. In `08-direct-cast-prototype.md`, replace "Subtitle and audio-track switching remain unavailable" with a short description of the subtitle path and the spike evidence.
- [ ] **Step 4:** Run the e2e test, the full Vitest run, `npm run build`, and the full backend suite. Expected: all pass.
- [ ] **Step 5:** Commit: `docs(flixtor): document cast subtitles and the Cast media relay`.
- [ ] **Step 6: Hand the manual acceptance checks to the user** (spec "Acceptance" 1–6 on the household OpenChromecast/mpv receiver). Do not claim them as passed.
