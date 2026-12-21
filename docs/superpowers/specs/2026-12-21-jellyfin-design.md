# Jellyfin support

## Why

Some households keep their films and series on a self-hosted Jellyfin server instead of, or as well as, Plex. They want Jellyfin to work in Family Cinema the way Plex does today: see that a title is on the server, open it, cast it to the TV, and keep watching episode after episode from **Now Playing**.

## Decisions by the user

- **Full Plex parity in one release**: connect, **Watch on TV** link, Discover availability, casting, **Now Playing**, **Up next**, auto-play and **Watch history** resume.
- **Approach A**: Jellyfin is built alongside Plex with its own connection, sign-in, matching and saved library; the playback parts that are already shared in shape are widened to accept Jellyfin. Plex code is not refactored into a general layer.
- **Plain `http://` is allowed for local-network server addresses.** Anything else needs `https://`. Settings says when the connection is not encrypted.
- **An optional separate address for browsers**, used by **Open in Jellyfin**.
- **Jellyfin administrator accounts are allowed, with a warning** recommending an ordinary Jellyfin user.

## Goals, non-goals, anti-goals

- Goal: a household with only Jellyfin gets everything a Plex household gets today.
- Goal: casting plays files the TV cannot play directly, by asking Jellyfin to convert them.
- Goal: a household with both Plex and Jellyfin sees both as separate services under **Watch on TV**.
- Non-goal: more than one Jellyfin server; per-profile Jellyfin accounts; Jellyfin's own Cast or "play on device" remote control; syncing watched state or progress back to Jellyfin; Jellyfin parental-control ratings (Family Cinema's age limits apply instead).
- Non-goal: a general "media server" layer shared with Plex (approach B, rejected).
- Anti-goal: any Plex behaviour changing.
- Anti-goal: the Jellyfin password being stored, or the Jellyfin access token reaching the browser, the TV, Home Assistant state, logs or app state transfers.
- Anti-goal: casting the wrong item or a title the profile's age limit does not allow.

## Approaches

1. **Alongside Plex, sharing playback (chosen).** Separate Jellyfin client, account record, settings card, matching and saved library tables. The Cast media relay, remote cast tracking, next episode, Watch history and Discover availability gain a `"jellyfin"` provider. Some setup code is similar to Plex's, but Plex is untouched.
2. **General media-server layer first.** Least repetition and cheaper third servers, but it rewrites working Plex code and migrates existing Plex library data, risking every Plex feature for a Jellyfin change. Plex and Jellyfin sign in and find servers too differently for the shared layer to stay small. Rejected.

## Design

### Connecting (Settings → Jellyfin server)

Administrator only, like **Plex account**.

- **Server address** field, such as `http://192.168.1.10:8096`. Accepted: `https://` to any host, or `http://` when the host is a local-network address (see Constraints). A path prefix is allowed for servers behind a reverse proxy at a sub-path.
- Optional **Address for browsers** field, such as `http://jellyfin.home:8096`, for when the server address only works from Home Assistant (for example Jellyfin running as another HA app on its internal hostname). **Open in Jellyfin** uses it; when empty it uses the server address. It must be an `http://` or `https://` URL and is never used by the backend. *(User's decision.)*
- Sign in with **Username** and **Password**, or **Use Quick Connect**: Family Cinema shows a code, the admin approves it in Jellyfin under their user's Quick Connect page, and Family Cinema picks up the result.
- On success Family Cinema stores the server address, server ID and name, the Jellyfin user ID and name, and the access token encrypted with the app's credential key (same scheme as the Plex token). The password is never stored.
- The card shows the server name, the user, the last successful check, and **Not encrypted (local network)** for `http://`.
- **Jellyfin administrator accounts are allowed with a warning.** On sign-in and each connection check, Family Cinema reads the account's policy. If it is a server administrator, the card warns that every Family Cinema user casts through this sign-in and that it can manage the whole Jellyfin server, and recommends an ordinary Jellyfin user. `DOCS.md` recommends a dedicated non-admin user with Jellyfin's permission for playback that requires transcoding. *(User's decision.)*
- If the account lacks permission for playback that requires transcoding, the card says so, and casting a file that needs conversion explains why it can't start.
- **Check Jellyfin connection** reports: rejected sign-in (token revoked), server unreachable, timeout, or the server answering with a different server ID than the one saved (treated as "this is a different server; sign in again").
- **Disconnect Jellyfin** removes the token, signs the session out on the server when it can, clears the saved library copy and ends active Jellyfin casts.
- Changing the server address requires signing in again.

### Watch on TV → Jellyfin

- **Jellyfin** appears as a service when the movie, series or selected episode is found on the server.
- Matching is by TMDB ID first, then IMDb, then TVDB, using the IDs Jellyfin stores on each item. When IDs conflict (one ID points at a different item than another), the item is not matched. Episodes match by the series plus season and episode number.
- When several Jellyfin items match (the same title in different libraries), a copy picker is shown, as for Plex. Versions inside one item (Jellyfin's alternate versions, such as 1080p and 4K files of one film) are not separate copies: casting picks one automatically, preferring a version the receiver can play directly, the way Plex picks a version inside the chosen item. *(Designer's call.)*
- **Open in Jellyfin** opens the item in the Jellyfin web app in a new tab, at the **Address for browsers** if set, else at the server address.
- Casting controls (below) sit in the same panel.

### Discover availability

- A saved copy of the Jellyfin library (item ID, kind, TMDB/IMDb/TVDB IDs, library) is kept in its own tables and refreshed in the background, like the Plex library copy.
- Discover's availability check gains a `jellyfin` provider that reads from that copy. Results are not cached when the copy is out of date or the token changed.

### Casting

- Any signed-in Family Cinema user can cast from the household Jellyfin connection (like Flixtor). The profile's age limit is checked as for Plex.
- The user picks a **Playback target** and presses **Cast movie** or **Cast episode**; a busy receiver gets the existing **Stop playback and cast** option.
- Family Cinema asks Jellyfin how to play the file for a native-player receiver. If the file can be played directly, the relay serves a seekable direct stream (as Plex does). Otherwise the relay serves Jellyfin's converted HLS stream.
- The receiver only ever sees a relay URL with a one-time capability. The relay adds the Jellyfin token when it fetches from the server; playlists and segments are proxied, so no Jellyfin URL or token reaches the receiver.
- Jellyfin subtitles are out of scope for the first release, except that a converted stream may carry burned-in subtitles chosen by the server's own defaults. (Builder: if Jellyfin's text subtitles fit the existing subtitle playlist path cheaply, raise it as a follow-up rather than adding it.)
- When a converted stream ends or the cast stops, Family Cinema tells Jellyfin to stop the conversion.

### Now Playing, Up next, auto-play, Watch history

- Jellyfin casts appear in **Now Playing** with the same controls the receiver supports.
- **Up next** and auto-play work for Jellyfin episodes. The next episode comes from the same Jellyfin server, found by series and season/episode number; if there is not exactly one copy, **Up next** says why.
- Progress is saved as for Plex, and **Watch history** offers resume on Jellyfin.

### Release

- Minor version bump (new feature), with a changelog entry and a new **Jellyfin server** section in `DOCS.md` that covers the local-http rule, Quick Connect, casting and what conversion means for the server's CPU.
- Upgrade note: a database migration adds the Jellyfin account and library tables; take the usual cold backup.

## Constraints

- **Local-network rule.** `http://` is allowed when the host is an IP literal in a private, loopback or link-local range, or a hostname that resolves only to such addresses. Resolution is checked on each connection, not only when saving, so a hostname that later points elsewhere is refused. (Builder's call how; the rule is fixed.)
- The token is a secret: kept out of logs (use `private_http()`), out of URLs given to the browser or receiver, and out of app state transfers (add the new tables to the excluded list in `state_transfer.py`).
- Requests to Jellyfin carry the token in the `Authorization` header, never in a query string.
- No redirects are followed to another host.
- Follows existing time budgets (`ProviderBudget`) and the Discover concurrency limits pattern.
- Plex tests must keep passing unchanged.
- **Supported Jellyfin versions:** the oldest Jellyfin release the Jellyfin project still supports when this is built, and newer. No compatibility code for older servers. A server reporting an older version gets a clear "update Jellyfin" result from sign-in and **Check Jellyfin connection**, and `DOCS.md` states the minimum. *(Designer's call.)*

## Left to the builder

- Module names and layout (expected to mirror the Plex files: `providers/jellyfin.py`, `jellyfin_account.py`, `jellyfin_library.py`, `api/jellyfin.py`, `api/jellyfin_cast.py`, `JellyfinSettings.tsx`, `JellyfinDirectCast.tsx`).
- How the relay is widened to serve a second source type and proxied HLS.
- The device profile sent to Jellyfin to decide direct play versus conversion.
- Library refresh schedule (match Plex's unless there is a reason not to).
- Migration details.
- Test fixtures: a fake Jellyfin server in the backend tests and the browser fixture, with synthetic data only.
