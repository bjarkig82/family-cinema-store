# Subtitles for Flixtor casts

Date: 2026-12-20. Status: approved by the user on 2026-12-20.

## Intent

Household members cast Flixtor movies and episodes from Family Cinema to the TV. Today the TV never gets subtitles, and nothing in Family Cinema can turn them on or change them. People want to watch with subtitles in a language they read, and to choose them from Family Cinema, not on the TV.

They choose subtitles both before casting and partway through, for example when someone joins or a scene is hard to follow. So the choice is offered in **Watch on TV** before casting and in **Now Playing** during playback.

## What we know (evidence, 2026-12-20)

- The Flixtor player response has `file` (the HLS stream) and `tracks`. `tracks` holds `captions` entries (label, default flag, `.vtt` file) and one `thumbnails` entry. The Matrix had 9 caption languages and Breaking Bad S1E1 had 26, English marked default in both. Checked with `python -m family_cinema.flixtor_track_check`.
- The HLS master has no `#EXT-X-MEDIA` renditions. Each variant (360p to 1080p) has one AAC audio track muxed in. **There is no alternate audio language to switch to**, so audio is out of scope.
- Caption files are on the Flixtor site origin (`flixtor.vip`), not the video CDN. They load without the Flixtor session, have no query string or signature, return `text/vtt` and send `Access-Control-Allow-Origin: *`. They have no `X-TIMESTAMP-MAP`.
- The household receiver is OpenChromecast 1.0.5 with mpv. OpenChromecast has no handling for Cast track messages (`EDIT_TRACKS_INFO`) and passes only the media URL to mpv. Home Assistant offers no service to change tracks on a playing cast.
- Spike: a local master playlist with the real lowest Flixtor variant plus one `TYPE=SUBTITLES` rendition (`DEFAULT=YES,AUTOSELECT=YES`) whose media playlist is a single segment pointing at the public `.vtt` file. mpv listed the subtitle track, selected it automatically, and showed the expected cue 0.17 s after its start time (the sampling interval). Video segments came straight from the CDN.
- Second spike, with the full four-variant master plus the subtitle group: mpv started at 63 minutes in (a seek) and showed the expected cue within 0.09 s. mpv reported a duration of 8177.927993 s for the direct CDN master and 8177.928000 s for the relay copy, so the two differ by microseconds, not exactly.

## Goals

- Pick a caption language, or Off, before casting a Flixtor movie or episode.
- Change the caption language, or turn captions off, from Now Playing during a Flixtor cast.
- Works on the household OpenChromecast/mpv receiver through Home Assistant, as casting does today.
- No new exposure of credentials or signed URLs beyond what casting already discloses to Home Assistant and the receiver.

## Non-goals

- Audio language switching. Flixtor offers one audio track. Now Playing says so rather than offering a control.
- Live switching without a restart (would need OpenChromecast changes and direct receiver control; possible later).
- Subtitles for Plex casts or local library casts.
- Subtitle styling, size or timing offset controls.
- Verifying physical Chromecast devices. The design should not rule them out, but acceptance is on OpenChromecast/mpv.

## Anti-goals

- Changing subtitles loses the viewer's place, or jumps them back more than a few seconds.
- Casting without subtitles gets slower, less reliable, or newly depends on the relay.
- Signed stream URLs or relay capabilities end up in logs, the database, browser storage or the React app.

## Approaches considered

1. **Family Cinema serves the receiver an edited track list (chosen).** Family Cinema builds a copy of Flixtor's HLS master that adds the chosen caption file as a subtitle rendition and serves it from its existing LAN relay. Video segments still come from the CDN and the caption file from `flixtor.vip`. A change in Now Playing recasts at the current position. Proven on mpv by the spike, goes through Home Assistant, and uses only standard HLS, so a real Chromecast should also accept it. Costs a few seconds of rebuffering per change and needs the relay configured.
2. **Attach the caption to Home Assistant's Cast request** (`media_player.play_media` `extra.subtitles`). No relay, but OpenChromecast ignores Cast subtitle tracks, so it does nothing on the household TV. Rejected.
3. **Live switching** by adding Cast track support to OpenChromecast and having Family Cinema talk to the receiver directly. No rebuffering, but needs changes in another project and a second control path beside Home Assistant. Deferred.

The user chose approach 1.

## Design

### What people see

**Watch on TV → Flixtor**, beside the receiver picker and Cast button:

```
Subtitles   [ English            v ]      (Off, then Flixtor's labels in Flixtor's order)
            Subtitles need the Cast media relay. Ask an administrator to set it up.   (only when the relay is off)
[ Cast movie (experimental) ]
```

- The list loads when the Flixtor source is shown for a movie or a selected episode. While loading, the picker shows "Loading subtitles…" and Cast stays available (it casts with the current choice; Off if none yet).
- If Flixtor lists no captions, the picker shows "No subtitles from Flixtor" and is disabled.
- If the relay isn't configured, the picker is disabled with the hint above. Casting without subtitles works as today.

**Now Playing**, for a Flixtor cast, the existing track rows become:

```
Subtitles     [ English  v ]   Changing subtitles restarts playback on the TV at the current spot.
Audio track   Original audio (Flixtor offers one)
```

- Choosing another value restarts the cast at the current position with the new choice. During the restart the remote shows the usual "Waiting for the TV to confirm playback." message, then playback continues.
- The picker is disabled while the cast is starting or restarting, while a control command is in flight, and when the relay isn't configured. Plex casts keep today's "Unavailable on this Cast connection" rows.

### Rules

- **Default choice (proposed):** each profile remembers its last caption choice by label (for example "English", or Off) in this browser, like the remembered TV. If that label isn't listed for the title, the default is Off. A profile with no remembered choice starts at Off. Changing the choice in Now Playing also updates the remembered choice.
- **Resume from Watch history (user's decision):** **Resume on Flixtor** in Watch history shows no picker. It casts with the profile's remembered choice when that label is offered for the title and the relay is configured. Otherwise it casts with Off, as today, and the Now Playing picker can turn subtitles on afterwards. A missing label or relay never blocks the resume.
- **Off casts exactly as today:** the direct CDN URL, no relay, no extra playlist. Any language goes through the relay.
- **Matching a choice:** the browser sends the chosen label. At cast time the backend re-reads the player response (URLs are never cached), keeps `captions` tracks only, and uses the first track whose label matches exactly. If none matches, the cast fails with "These subtitles are no longer offered. Choose again." and nothing is sent to the TV.
- **Restart position (designer's call):** a change restarts at the position Now Playing shows at the moment of the change, extrapolated from the TV's last timestamped report as `PlayerState.current_position` already does. That position is held in memory as a one-shot seek target for the replacing cast only. It is **not** written to watch progress, so the existing rule that saved progress comes only from receiver-timestamped samples stays intact. If the cast has no reported position yet, the restart begins where the original cast was going to start (its resume checkpoint, or the beginning).
- **Duration match (designer's call):** the one-shot restart seek, and the existing saved-checkpoint resume for Flixtor, accept a receiver duration within 0.5 s of the expected one instead of requiring exact equality. Without this, switching between Off (direct stream) and a language (relay copy) would refuse to resume, because the reported durations differ by microseconds.
- **Same TV, same title:** a change replaces the current cast on the same receiver; it can't target another TV or title.
- Age limits, profile ownership of the session, account revision checks and receiver identity checks apply to a change exactly as to a new cast.

### How it works

**Player response.** The Flixtor provider keeps returning only the validated stream for casting, and additionally exposes the caption tracks: label, default flag and `.vtt` URL, as backend-only data. A caption URL is accepted only if it is HTTPS, on the configured Flixtor origin's host, ends in `.vtt`, and has no credentials, fragment or query. Other entries (thumbnails, other kinds) are ignored.

**Listing captions.** A new endpoint returns the caption labels and default flag for a movie or exact episode, plus whether subtitles are available (relay configured). It never returns URLs. It reuses the title lookup and player request; a short in-memory cache of labels (a few minutes, per title or episode and credential revision) keeps reopening the panel cheap. Labels are cut to 64 characters with control characters removed, as in the track check.

**Cast request.** The existing Flixtor cast request gains an optional caption label. With a label, the backend resolves the stream as today (including playlist validation), then builds two playlists in memory:

- *Master copy:* Flixtor's master with every variant URI made absolute, unchanged otherwise, plus one `#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="fc-subs",NAME="<label>",DEFAULT=YES,AUTOSELECT=YES,URI="<relay subtitle playlist>"` line, and `SUBTITLES="fc-subs"` added to each `#EXT-X-STREAM-INF`. `NAME` is the sanitized label; `LANGUAGE` is omitted unless the label maps to a known code (builder's call).
- *Subtitle playlist:* `#EXTM3U`, `#EXT-X-VERSION:3`, `#EXT-X-PLAYLIST-TYPE:VOD`, `#EXT-X-TARGETDURATION` and one `#EXTINF` equal to the stream duration (sum of the variant's `#EXTINF`s, read during validation), the absolute `.vtt` URL, `#EXT-X-ENDLIST`.

The relay issues one capability for the pair and the cast sends the master copy's relay URL to Home Assistant with the same content type rules as today (`video` in native-player mode). The receiver fetches the two playlists from the relay, segments from the CDN and the caption from `flixtor.vip`.

**Relay.** The existing Plex relay (`plex_relay.py`, port 8100, `plex_cast_url`) becomes the general Cast media relay:

- New routes serve a Flixtor master copy and its subtitle playlist under one capability, with `Content-Type: application/vnd.apple.mpegurl`, `Cache-Control: no-store`, `Access-Control-Allow-Origin: *` and the relay's other existing headers. Bodies are served from memory; the relay makes no upstream request for them.
- Leases follow the Plex rules: short start lease, extended once the receiver fetches the master, revoked when the cast ends, is replaced, or Family Cinema restarts. The `RemoteCast.revoke` hook already exists for this.
- The option key stays `plex_cast_url` so existing installs keep working; the port description, Settings text and DOCS call it the **Cast media relay** and say it's used by Plex casting and Flixtor subtitles.

**Now Playing change.** A new action on the Flixtor now-playing session takes a caption label (or Off). The backend checks the session belongs to the requester, takes the current extrapolated position as the one-shot restart target (see Rules), resolves the stream again with the new choice, and requests a replacing cast on the same receiver that seeks to that target once the TV confirms playback. The Now Playing session ID stays the same across the restart (designer's call), so open remotes keep working. The session's view reports the active caption label so every Now Playing view shows the same value. A replaced cast's relay capability is revoked.

`RemoteCastView` gains `subtitles: {"available": bool, "active": str | None, "choices": [str]}` for Flixtor casts (choices captured at cast time), so Now Playing needs no extra Flixtor request to show the picker.

### Constraints

- Python 3.12 backend, FastAPI; React and TypeScript frontend. Tests follow AGENTS.md: pytest for backend, Vitest for components, Playwright through the Ingress fixture with a simulated receiver. All test data synthetic; no real Flixtor pages, URLs or captions in fixtures.
- The relay is reachable only on the local network. Nothing new is exposed through Ingress.
- Signed CDN URLs and caption URLs stay backend-only and must not be logged or persisted. The master copy necessarily contains the signed variant URLs, as the cast URL does today, and is served only behind the capability.
- `providers/flixtor.py` is already over the 500-line guideline; new provider code goes in its own module.

### Acceptance

The automated tests can't reach the household TV. These checks are a manual step for the user at the end of the build, on the household OpenChromecast/mpv receiver through Home Assistant:

1. Cast a movie with English subtitles: subtitles appear in sync.
2. Change to another language in Now Playing: playback restarts within a few seconds of the previous spot with the new subtitles.
3. Turn subtitles Off in Now Playing: playback restarts without subtitles, using the direct stream.
4. Cast an episode with subtitles: same results.
5. With the relay not configured: the picker is disabled with the hint, and casting without subtitles works.
6. Watch progress and resume from Watch history keep working across a subtitle change, and the resume uses the remembered subtitles.

## Left to the builder

- Endpoint paths, request and response field names, and how the label cache is keyed and expired.
- How the relay routes and capability are structured, as long as the lease rules above hold.
- Whether to map labels to BCP 47 `LANGUAGE` codes.
- Exact copy for messages not given above, following the app's existing tone.
- Frontend component structure for the picker and its loading states.
