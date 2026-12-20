# Experimental direct Flixtor Cast prototype

Reviewed December 14, 2026; episodes added December 17, 2026. This is a fixture-verified prototype for movies and exact TV episodes. It does not establish live Flixtor or physical Chromecast compatibility. The provider-origin cautions in [Phase 2](01-provider-capabilities.md) still apply.

## Provider evidence used

The public Flixtor web script shows this browser flow:

1. A clicked movie row can supply `data-typ="m"` and `data-pid`; current watch pages can instead explicitly auto-start one inline `playVid('m', pid)` player.
2. The player requests `GET /ajax/v4/m/{pid}` with the ambient same-origin session.
3. The response is decoded as ROT13, Base64, UTF-8, then ROT47. Raw JSON is also accepted as a fallback.
4. Its `file` field is passed to JW Player as HLS.
5. The provider enables its own Cast configuration only when the returned URL already has `vp=1`.

For episodes, the same script and a signed-in series page showed the following (inspected December 17, 2026, recording only page structure):

1. A series watch page lists every season. Each episode is a `tr.rowclick.eplist` row with `data-typ="e"`, the series player ID in `data-pid`, the season in `data-pes` and the episode number in `data-pep`.
2. An episode deep link, `/watch/tv/{id}/{slug}/season/{s}/episode/{e}`, also starts `playVid('e', pid, s, e, false)` inline.
3. Clicking a row calls `playVid('e', pid, s, e)`, which requests `GET /ajax/v4/e/{pid}/{s}/{e}`.
4. The response uses the same obfuscation and JSON shape as movies. Its `file` is an HTTPS HLS URL on `xcdn.to` that already carries `vp=1`.

Family Cinema does not invent a player ID from the watch URL, add `vp=1`, or treat a title page as a media URL. An unambiguous inline `playVid` call is the provider's explicit default and takes precedence over alternate source rows; otherwise one unambiguous row is required. Conflicting inline players or multiple rows without that default are refused. The public script provides no general server-selection rule that Family Cinema can safely reproduce.

For an episode, Family Cinema reads the validated series page and collects the player IDs of clickable `data-typ="e"` rows and any inline `playVid('e', …)` call whose season and episode numbers exactly equal the requested ones. Rows and calls for other episodes are ignored. Exactly one distinct player ID is required. A missing episode, conflicting IDs or a non-numeric attribute is refused with reason `episode_player`, and no player request is made. Season 0 specials are matched like any other season.

## Request path

With the household Flixtor account enabled, a signed-in Family Cinema user opens **Watch on TV → Flixtor** on a matched movie or a selected episode, selects a registered Cast receiver and explicitly chooses **Cast movie (experimental)** or **Cast episode (experimental)**. The browser sends the TMDB movie or series ID, the season and episode for a series, the entity ID, the registry ID and any selected playback options. A series request without both season and episode is rejected. The backend resolves the media URL and uses the saved credentials.

The backend then:

1. Rechecks the enabled account and exact TMDB/IMDb identity. For an episode, this is the series IMDb ID.
2. Resolves the same validated watch page used by the title-link integration.
3. Reads one unambiguous movie `data-pid` or exact-episode player ID and the matching `/ajax/v4/m/…` or `/ajax/v4/e/…/{s}/{e}` player response.
4. Requires an HTTPS HLS URL on `xcdn.to` or a subdomain, with the provider-supplied `vp=1` parameter.
5. Reads at most eight playlists, three levels deep and 1 MiB per playlist. Every referenced media or playlist URL must remain HTTPS on the approved CDN host. Redirects, encrypted key methods, unexpected resource-bearing tags and live playlists without an end marker are refused. The app requests native-player mode for receivers such as mpv or VLC that read playlists directly. Requests in standard Cast mode also require playlist CORS approval.
6. Revalidates the credential revision, local-session exclusion, receiver state and registry identity immediately before one `media_player.play_media` request with `application/x-mpegURL`.

TMDB, sign-in, player and playlist work share one 45-second monotonic deadline. Streamed response bodies have byte limits and deadline checks between chunks. A temporary provider/TMDB/CDN failure returns a retryable availability error; positively unsupported media returns the compatibility fallback instead.

The API returns `{"status":"requested"}` when Home Assistant accepts the service request. **Now Playing** enables transport commands after the selected receiver confirms the requested movie. The session lasts until playback ends or Family Cinema restarts. Progress is saved to the exact movie or episode. Audio-track switching is unavailable: Flixtor offers one audio track. Subtitles use a separate path. With a caption chosen, Family Cinema casts an edited copy of the master playlist from its Cast media relay, with one `TYPE=SUBTITLES` rendition added. The video segments still come from the CDN and the caption file from flixtor.vip. In the spike, mpv selected the rendition and the cues stayed in sync within 0.1 to 0.2 seconds, including after a seek to 63 minutes. With subtitles off, the direct CDN URL is cast as before.

## Audio and subtitle track check

Track switching during a cast needs to know where Flixtor puts its audio languages and subtitles: as alternate renditions in the HLS playlist, or as separate subtitle files in the player response. To find out for one title, run this from `family_cinema/backend` with the backend environment active and `FLIXTOR_EMAIL` and `FLIXTOR_PASSWORD` set:

```
python -m family_cinema.flixtor_track_check tt1234567
python -m family_cinema.flixtor_track_check tt7654321 --season 1 --episode 2
```

For an episode, give the series IMDb ID. The command signs in, reads the player response and the top-level playlist only, and prints JSON:

- `player.keys` names the player response fields, and `player.lists` describes each list of objects, such as `tracks`, by kind, label, language and default flag. A file is shown only as its host and extension.
- `stream.playlist.renditions` lists each `#EXT-X-MEDIA` entry by type, group, language, name and default, autoselect and forced flags. `stream.playlist.variants` lists bandwidth, resolution, codecs and the audio and subtitle groups each variant uses. A `media` playlist with no renditions means the audio is muxed into the video.

The report holds no URL, query string, signature, cookie, provider ID or account detail. Labels are cut to 64 characters. It's still worth reading before you share it.

## Credential and URL exposure

Flixtor passwords, cookies, CSRF tokens, provider HTML and signed media URLs are not returned to React or stored in Family Cinema's database, browser storage, state exports or application logs. Resolved media URLs are not cached.

**A direct Cast request necessarily discloses the signed HLS URL to Home Assistant Core and the selected receiver.** Home Assistant can expose it as receiver `media_content_id` and can include it in receiver state or diagnostics. Treat those systems and their logs as private. Do not attach unredacted diagnostics to a report. A deployment that cannot accept this exposure must keep using Flixtor's own player rather than this direct URL path.

The prototype does not download or publish a local movie, weaken managed-file content proofs, enable remote acquisition, forward provider cookies to the CDN, attach custom media headers, or bypass DRM. Encrypted playlist key methods are rejected; no claim is made about formats that cannot be inspected by this implementation.

## Automated evidence

- Raw and obfuscated player JSON, non-ASCII decoding, session renewal, inline `playVid` and row-based player-ID selection.
- CDN/origin/container validation, `vp=1`, recursive playlist hosts, exact encryption attributes, CORS, live/malformed playlist refusal and bounded trickling responses.
- Exact-episode selection from series rows and inline players, season 0, conflicting or missing episodes, movie rows on series pages, and per-episode progress.
- Ingress identity and action-header enforcement, arbitrary URL/header rejection, series requests without an exact episode, credential revision fencing, transient-error distinction and no local session writes.
- Cast receiver platform, feature, state and registry checks, including a receiver becoming busy during authorization and uncertain acknowledgement without retry.
- Casting as a regular Home Assistant user, preferred or explicit receiver selection, requests sent only on click, safe errors and Cast request acknowledgement.
- Playwright through nested Home Assistant Ingress with a saved synthetic account and the real HA adapter: one service request, no external navigation and no replay after reload.

All provider pages, media URLs, playlists and receiver events in these tests are synthetic. No provider media or real account was used.

## Physical acceptance checklist

Use an isolated HA OS installation, your own authorized account and a movie you are authorized to watch. Do not record credentials or unredacted media URLs.

1. Configure TMDB, the saved Flixtor account and the Google Cast integration. Sign in as a regular Home Assistant user, open a movie with one unambiguous source and choose **Watch on TV → Flixtor**.
2. Select the intended receiver once and request Cast once. Confirm that Home Assistant records only one request and inspect the TV for actual picture and sound. A `requested` response alone is not acceptance.
3. Establish whether backend playlist prefetch consumes a single-use URL, whether `vp=1` permits the receiver's different source IP, and whether every playlist, rendition, key-free initialization resource, segment and subtitle request has suitable CORS behavior. The prototype checks playlist CORS, not segment CORS.
4. Verify the actual HLS variant graph stays within the depth/count limits and that its codecs, audio renditions and containers work on the receiver model/firmware. Test seek/pause/stop with the TV or provider's own controls, not Family Cinema progress.
5. Check expiry and network changes. Flixtor documents IP binding for ordinary playback; a backend-issued URL cannot be assumed to work from the receiver. Do not weaken validation or manually add `vp=1` to make a failing URL work.
6. If validation fails, retain **Open in Flixtor** as the fallback and record only sanitized status/error evidence. Do not claim live Flixtor support until this checklist passes on real hardware.
