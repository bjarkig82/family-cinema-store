# Family Cinema operator guide

## Local installation

Use an isolated amd64 Home Assistant OS system to test a source build. Check **Settings → System → Repairs → System information** for the OS, Core, Supervisor and architecture. **Supervisor 2026.10.2 or newer is mandatory** for server-side enforcement of admin-only Ingress. The manifest cannot enforce this minimum at install time. [Supervisor release notes](https://github.com/home-assistant/supervisor/releases/tag/2026.10.2)

1. On your development workstation, check out the revision you want to test. Export the tracked app folder with `git archive --format=tar --output=/tmp/family-cinema-local.tar HEAD family_cinema`. Transfer that source-only archive to the authorized test system and extract it in the local apps folder. In the official Terminal & SSH app this is `/local_apps`. Verify `family_cinema/config.yaml` exists under that folder. Keep the checkout, personal media and login material off the share.
2. In **Settings → Apps → Install app**, open the top-right menu, select **Check for updates**, then refresh. Under **Local apps**, select **Family Cinema → Install**. Supervisor builds from source and needs access to the declared container images and package registries. [HA local app tutorial](https://contributors.home-assistant.io/apps/first-app/)
3. Select **Start**, check the app log, enable **Show in sidebar** and open Family Cinema as an administrator. Use a separate non-admin test account to verify that opening the app directly also denies an Ingress session and API access. Stop testing on that host if access control fails.
4. In **Settings**, configure the region and appearance. Automatic reads an unambiguous color scheme from an accessible embedding frame and otherwise uses the system preference. **System**, **Light** and **Dark** are explicit alternatives. Test the actual host theme and nested routes on the target HA version.

The app trusts the Supervisor TCP peer on its internal Ingress port 8099. The only shared mount requested is read/write media. The backend uses the scoped Home Assistant Core API permission for Cast. Keep Ingress as the entry point and the app port internal. [HA Ingress guide](https://contributors.home-assistant.io/apps/guides/ingress/)

## Provider credentials

In the app's **Settings**, all supported providers show their credential status. Under **TMDB**, enter your own **API Read Access Token** and choose **Add key** or **Replace key**. **Remove stored key** clears it. The backend stores the token in its private SQLite database and uses it for TMDB requests. A household installing its own copy supplies its own authorized credentials. This product uses the TMDB API but is not endorsed or certified by TMDB. [TMDB access and attribution](https://developer.themoviedb.org/docs/faq)

Once a credential is saved, choose **Test connection** on its TMDB, OMDb or Common Sense Media card. The check uses the stored credential. Save a replacement before testing it. The result distinguishes a rejected credential, a rate limit, a timeout and a provider that could not confirm the connection.

### Flixtor: automatic title links and experimental direct Cast

On a movie or series page, the **Flixtor** card can fill in the exact Flixtor title page automatically. When an enabled **Flixtor account** is saved, the backend signs in to flixtor.vip, searches by the title's IMDb ID from TMDB, and accepts only an exact movie or TV watch page on flixtor.vip. The address is cached briefly in backend memory, then shown as **Open in Flixtor** and prefilled as **Title page URL**. Choose **Save title page** to keep the shortcut in this browser. Credentials, session cookies and Flixtor HTML stay in the backend and are not sent to the browser.

If no account is saved, automatic lookup is unavailable, or no unambiguous page is found, the card offers **Search on Flixtor** and the manual save flow. Verify the title and year before saving a manually pasted address. A found title page does not confirm playback access; sign in, check availability and use the provider's own player or casting controls.

The optional **Flixtor account** card stores the account used for this lookup and an explicit experimental Cast request. Saving or enabling an account does not contact Flixtor. The backend signs in on the first title lookup or direct-Cast resolution and records the last successful sign-in. There is no separate Flixtor **Test connection** operation. You don't need to save a password to use manual bookmarks. Choose **Remove credentials** to stop automatic lookup/direct resolution and remove the local record. Browser playback uses a separate Flixtor sign-in.

Family Cinema verifies the installed Supervisor version through its internal API before displaying or changing the account. Credential management requires administrator Ingress and a verified stable Supervisor version of 2026.10.2 or newer. Changing the saved email requires entering the password for that email. If another tab replaces or removes the saved credentials, reload Settings before editing or removing them again.

Flixtor passwords are write-only and encrypted in the app database with AES-256-GCM. The installation generates a separate private key in its app data directory. The OAuth/API keys for other supported providers follow their own storage path in the private SQLite database and are not covered by Flixtor password encryption. Keep app data and cold backups private and encrypted, and restore the Flixtor database and key together. App state exports exclude these credentials. Never copy database files, key files or unredacted logs into reports or repository files. If a Flixtor credential error persists after a restore, verify that the database and key came from the same backup. If recovery isn't needed, remove the saved record and configure it again. There is no exposed automatic key-rotation workflow.

### Experimental direct Chromecast for movies

On a movie page, open **Experimental direct Cast**, choose a registered receiver and explicitly choose **Cast movie (experimental)**. The backend uses the saved account and exact TMDB/IMDb identity to request Flixtor's own Cast-enabled HLS source. It accepts only an unambiguous movie player, a provider-returned `vp=1` URL on the approved HTTPS CDN, and bounded unencrypted playlists whose resource URLs stay on that CDN. The browser never supplies a stream URL, headers, cookies or credentials.

For an OpenChromecast receiver running mpv or VLC, select **Receiver uses a native player (mpv or VLC)**. Native players fetch playlists directly and can read responses without browser CORS headers. Standard Chromecast playback uses the playlist CORS check.

If your OpenChromecast receiver uses mpv and the CDN returns HTTP 429 during playback, use a receiver-specific `mpv.conf` to limit prefetch and fetch segments serially. Start with the lowest available rendition. This configuration was verified with OpenChromecast 1.0.5 and its bundled mpv. Restart the receiver after saving the file. [mpv configuration guide](https://mpv.io/manual/stable/#configuration-files)

```ini
cache-secs=6
hls-bitrate=min
demuxer-lavf-o=http_multiple=0,http_persistent=1,seg_max_retry=0
```

The result is **Cast requested**, not proof of playback. Check the TV. There is no automatic retry, local movie copy, managed remote session, playback progress, resume, subtitle handling or Family Cinema transport control for this stream. TV series/episodes, multiple different movie player IDs, DRM/encrypted key methods, live playlists and unsupported resource hosts are refused. Temporary provider failures are reported separately from unsupported media. **Open in Flixtor** remains the fallback.

The signed HLS URL is resolved fresh and is not returned to React, cached, stored in Family Cinema's database or included in its application logs/state exports. It must be sent to Home Assistant Core and the selected receiver, however, and can appear in HA receiver state or diagnostics. Keep those systems and logs private and redact them from reports.

Physical Chromecast compatibility remains unverified. Backend playlist prefetch, single-use or expiring URLs, receiver source IP, segment CORS, codecs and rendition graphs can still prevent playback. Use an authorized account and title for the physical acceptance checklist, and keep the provider’s Cast flag and playlist validation in place. [Physical acceptance checklist](../docs/flixtor-integration/08-direct-cast-prototype.md)

## Household streaming services

Choose your household's services in **Settings**. These preferences help you choose between competing offers. Sign in and manage subscriptions, rentals and purchases in the provider's own app. New installations use Iceland (IS) for availability. Existing installations keep their saved region.

Household service choices and saved Netflix title IDs are included in app state transfers. To import a bundle containing these choices, use a destination with streaming-service settings. Existing 0.1.13 bundles can still be imported.

In **Title Details**, choose **Watch on TV** to open the provider and playback-target selector. Regional availability is checked if missing or stale. Select a provider, choose a playback target and explicitly request the title or app launch. **Check availability** in the separate viewing options rechecks listings. A subscription offer can carry an additional fee for your plan. Rental, purchase, free and ad-supported offers are shown separately. A season listing does not establish coverage of a specific episode. The regional watch page can help you find the provider's own link. [TMDB watch providers and JustWatch attribution](https://developer.themoviedb.org/reference/movie-watch-providers)

### Pair your TV in Home Assistant

1. Turn on your Android TV or Google TV and connect it to your home network. Ensure Android TV Remote Service is available.
2. In Home Assistant, open **Settings → Devices & services → Add integration**, select **Android TV Remote**, choose your device and follow the pairing instructions, including any code displayed on the TV.
3. Open each streaming app on the TV and sign in using its normal account flow. Family Cinema does not need your streaming password.
4. For a Cast receiver, add the **Google Cast** integration in Home Assistant. Discovery requires local network mDNS. Use the provider app's Cast control for supported streaming titles.

[Android TV Remote setup](https://www.home-assistant.io/integrations/androidtv_remote/#configuration) · [Google Cast setup](https://www.home-assistant.io/integrations/cast/#configuration)

On a TV paired through Home Assistant's **Android TV Remote** integration, select the TV and use the displayed launch button. A successful request means Home Assistant accepted the command. Check the TV for the app, title, account and playback. For Netflix, an official title URL supplied by the household lets Family Cinema request that title page. The numeric ID comes from Netflix and must match the intended title. [Home Assistant Android TV launch support](https://www.home-assistant.io/integrations/androidtv_remote/#launching-activities)

| Provider on a current regional listing | Action on a powered-on Android TV Remote device |
| --- | --- |
| Netflix | Open the app, or open the household's saved Netflix title page for the selected movie or series. |
| Prime Video, Disney+ | Open the provider app. Select the title in the app. |
| Crunchyroll, Apple TV, HBO Max | Request the installed Android TV app by its published package ID. Some devices decline this request. |
| Other listings, including channels sold through another provider | Follow the regional watch listing when TMDB supplies one. |

Only recognized direct-provider IDs and names enable the corresponding TV action. Provider plans and regional catalogs can change. Home Assistant documents device-dependent limits for app launches by package ID. [Android TV Remote app launches](https://www.home-assistant.io/integrations/androidtv_remote/#launching-apps) · [Crunchyroll](https://play.google.com/store/apps/details?id=com.crunchyroll.crunchyroid) · [Apple TV](https://play.google.com/store/apps/details?id=com.apple.atve.androidtv.appletv) · [HBO Max](https://play.google.com/store/apps/details?id=com.wbd.stream)

For a classic Chromecast, start playback in the provider's app and use its Cast control when available for your plan and device. Choose the receiver again in that app. Local-library Cast continues to use the existing playback controls. [Netflix device and plan support](https://help.netflix.com/en/node/100131) · [Prime Video Chromecast instructions](https://www.primevideo.com/help/?nodeId=GLK7BRU8S9LCUV8K) · [Disney+ casting](https://help.disneyplus.com/article/disneyplus-cast-airplay-tv) · [Crunchyroll Chromecast support](https://help.crunchyroll.com/article/how-can-i-fix-video-playing-issues-on-chromecast)

## Provider website bookmarks

In **Settings → Provider website**, enter a public HTTPS homepage and choose **Save homepage**. Open a movie or series in **Title Details** to save its page on the same website. Use ordinary page addresses without credentials, query strings or fragments. Choose **Open homepage** or **Open title page** to visit the displayed host in a new tab. Sign in and check availability on the provider’s website.

Bookmarks stay in the current browser profile for this Home Assistant address. **Remove title page** clears one bookmark. Replacing or removing the homepage clears its title bookmarks. Family Cinema cannot see your account or sign-in status on the provider’s website.

## Optional ratings sources and watchlist

Ratings never substitute TMDB's score for IMDb, audience for critic, or a certification for editorial age. Each response distinguishes known, unknown and not-configured sources, includes a source link and attribution when known, and retains fetch times. The ratings cache is private and source-specific.

In **Settings → IMDb ratings cache**, choose **Enable IMDb cache** to download the ratings file for your individual, personal, non-commercial use. Family Cinema downloads from the official IMDb dataset host into private app storage. IMDb updates the file daily. Review the terms before enabling. [IMDb datasets](https://developer.imdb.com/non-commercial-datasets/) · [IMDb licensing and attribution](https://help.imdb.com/article/imdb/general-information/can-i-use-imdb-data-in-my-software/G5JTRESSHJBBHTGX)

The cache checks nightly at 03:00 UTC. Settings shows the row count, last check, last snapshot update and next check. **Refresh IMDb cache** checks earlier, subject to a cooldown. An interrupted or invalid download leaves the last good snapshot available. **Disable IMDb cache** stops checks and use of its ratings. The private snapshot stays on disk for the next opt-in. Both the snapshot and opt-in are excluded from state transfers and Home Assistant app backups. After restoration, enable the cache again to rebuild it.

For scale, a 1.75-million-row synthetic file produced a 47.35 MiB database. During replacement the two snapshots together occupied 94.70 MiB. The importer also keeps a 96 MiB free-space reserve. On that workload, allow about 145 MiB free before a refresh, in addition to any existing snapshot. Actual dataset size and refresh time depend on the file and host.

Title Details uses an exact IMDb title or episode ID to display a rating and vote count. If a match is unavailable, the usual provider fallbacks apply. Metacritic, Rotten Tomatoes and content guidance still use their own sources. Dataset ratings display the required credit: Information courtesy of IMDb (https://www.imdb.com). Used with permission.

- **IMDb, Metacritic and Rotten Tomatoes critic:** Request a personal non-commercial [OMDb API key](https://www.omdbapi.com/apikey.aspx), activate it, then enter it under **OMDb** in Settings → Provider credentials and choose **Add key** or **Replace key**. Saving automatically tests a known movie and shows sample ratings or a safe error; use **Test connection** to recheck an existing key. Scores are looked up by exact IMDb ID on demand and cached per title with their original fetch timestamps for seven days, including valid responses with missing scores. Ratings refresh when a title is next requested after expiry. Choose **Refresh ratings** in the title details to check OMDb immediately. Connection failures do not replace the cache or count as a successful refresh. OMDb is separate from TMDB, which remains required for discovery, artwork and availability. OMDb data is provided under CC BY-NC 4.0. Discover and title details show available scores and link each one to its source. A score opens the provider’s title search when a direct title link is unavailable.

- **Rotten Tomatoes audience:** Displayed separately when OMDb supplies an audience percentage.
- **Content classifications:** Discover and title details use TMDB’s certification for the configured region, then the OMDb classification when available.
- **Screenwise:** Title details display the age range and WISE score from a verified match via the [public API](https://screenwiseapp.com/developers). The app uses its advertised cache lifetime and links to the full Screenwise review.
- **Common Sense Media:** Title details include a search link. To display Common Sense Says, Parents Say and Kids Say ages when available, request a v3 partner key through the [partnership form](https://www.commonsensemedia.org/about-us/partner-with-us). Save it under Settings → Provider credentials → Common Sense Media and use Test connection. The app syncs English-language movie and series reviews to local storage daily and displays the last successful sync in Settings.

Storing a provider key alone does not enable any of these currently unsupported network integrations. RT and CSM adapter constructors accept a normalized lookup callback solely for controlled integration fixtures; the production factory does not supply one. The backend does not implement a web scraper or invent a provider endpoint.

The catalogue API's `min_rating` defaults to IMDb's 0–10 scale; query `rating_source=rotten_tomatoes_critic` or `rotten_tomatoes_audience` selects the corresponding 0–100 percentage. `max_age` filters only on known Common Sense Media age guidance. Filters operate on the currently returned provider page, exclude unknown values, and include explicit limitations; page totals are the unfiltered provider totals, not a complete count of matching titles.

The watchlist stores title snapshots under the default household profile in the private SQLite database. Movie and TV identities remain distinct, listing and deletion work offline, and repeated save/delete requests are idempotent. The HTTP API exposes the fixed household profile; it does not treat arbitrary caller-supplied IDs as identities.

## Regional watch-provider availability

Supply your own TMDB API Read Access Token through the write-only Settings key endpoint after confirming your use meets the [TMDB terms](https://www.themoviedb.org/terms-of-use). Availability uses only TMDB's documented movie, TV series and TV season watch-provider endpoints; regional listings come from JustWatch and must be attributed to JustWatch as well as TMDB. An information-page link is not a stream link, an entitlement check, a download or a playback command. The adapter does not check resolution, accounts, subscriptions or individual episodes. Unknown resolutions are null. Episode requests can show their season's listing scope, but exact episode availability remains unknown; never use these records to infer that an episode can be watched. If a market is absent, availability is unknown rather than unavailable. An explicit empty listing means no listed services for that observed scope and market, not proof of absence from every service.

Availability is on demand: GET /api/availability?kind=movie&id=123 reads the local cache without contacting a provider. POST /api/availability/refresh with JSON {"kind":"movie","id":123} requests a fresh check even if the cache has not expired. For a specific TV episode include kind=tv, id (series TMDB ID), season and episode; both episode coordinates are required. An optional two-uppercase-letter region overrides the configured market. The private cache distinguishes never checked, unknown, no reported offers, available, stale, error, unconfigured and unsupported. Successful observations expire after the configured number of hours (24 by default); old results and their observation times are preserved when refresh fails. No scheduled checks or alerts occur. Concurrent refreshes of the same provider/reference/market share an in-flight request; provider throttling persists across restart, respects Retry-After and uses a 60-second fallback when the provider supplies no usable header.

Flixtor title-page lookup is separate from this regional availability cache. A resolved Flixtor page means the provider returned a matching title, not that playback or household entitlement exists. It adds no regional offer or availability record.

## Demo provider workflow

Open **Settings → Media providers → Demo provider** as an administrator and choose **Connect**. The demo grants access locally for 24 hours and takes no account details. Choose **Reauthorize** when it expires or **Disconnect** to revoke access.

With TMDB configured, search Discover for **Big Buck Bunny (2008)**. Open its details and choose **Check availability**. The demo offers an original two-second test pattern called **Family Cinema demo.mp4**. The film itself is not included. Choose **Save for later** to follow the transfer in Downloads. Once complete, open Library, choose a Cast receiver and cast the saved file. The local copy remains available after disconnecting. Use Library’s delete action to remove it.

## Import, storage and recovery

Open **Downloads → Import a local file**, choose an owned or explicitly authorized file, specify the exact TMDB movie ID or series ID, season and episode, and submit. The original filename is a display label. The app publishes the completed bytes under a generated filename in its private root. The browser saves an import ID before sending bytes. If browser storage is unavailable, copy the displayed ID. After a connection loss or reload, open Downloads or use **Recover an import** to check the original ID. If the file was never published and cleanup is complete, choose **Retry this import ID** and reselect the original file and title or episode. When the server rejects the submitted details before accepting a file and confirms the ID has no associated transfer, choose **Correct rejected import**. Select the corrected file and submit under the same ID. A separate file can be imported while recovery is pending. Interrupted manual stages are reconciled when their original managed root is available. The bundled demo is the only built-in acquisition source.

The default destination is `/media/family_cinema`. The app can initialize it on the first import when the parent passes its mount checks. Before initialization, storage can show unavailable. Settings lists eligible immediate submounts as alternate roots. Use only a verified, writable local mount of type ext4, xfs, btrfs or f2fs, with trusted parent ownership and permissions. The app creates its own 0700 directory and 0600 files. It rejects an existing unmanaged directory and a changed root identity. SMB/CIFS and NFS fail the filesystem checks. No network mount or HA OS mount has been validated on hardware.

The default warning threshold is 20% free. The default hard reserve is the greater of 10% free and 2 GiB. The managed-library cap defaults to unlimited. Settings lets you change each limit. Admission accounts for active transfers and queued acquisitions on the same root. A root switch changes the active index view and write destination. Existing records keep their original binding and can show unavailable until the original mount returns. The app does not move media on a root change. Preserve the original disk when migrating hosts.

## Cast and household progress

Set up the Google Cast integration in HA, then select an eligible video receiver in Family Cinema. Explicit and preferred choices include the receiver’s stable registry identity. Reselect the device if its entity has been reassigned or the preference came from an older app version. Choose **Cast** for a complete imported MP4 or WebM. The backend checks the registered Cast entity, the exact playable entry and MIME in that receiver's media browser, and the file returned by Core. It reads a short-lived signed path at the fixed internal origin `http://homeassistant:8123` and compares full size and SHA-256 with its managed file. Very large or slow files can time out. A configured internal or external HA URL and a route from the receiver to HA are also necessary. If verification fails, check the local media mapping, configured Core URL/port, network reachability, receiver eligibility and file format. Preserve the private file permissions. [HA Cast](https://www.home-assistant.io/integrations/cast/) · [HA media source](https://www.home-assistant.io/integrations/media_source/)

Watch progress belongs to one household. The app accepts fresh position and duration from the selected receiver playing that exact media. Stopping halfway keeps a partial checkpoint. Resume waits for matching playback and a supported seek, and watched status defaults to 95% verified progress or an explicit manual mark. A disconnect or ambiguous command can leave progress unknown and the file pinned. A matching departure releases the session. If the app missed that event during an outage, choose **Verify idle receiver and release session**. The app checks the original registered device for a current idle state with no media. Watch history stays unknown and automatic cleanup continues to exclude the file. A service acknowledgement alone cannot prove that a frame played. Incomplete transfers wait for publication and require an explicit start. Progressive playback, transcoding and track selection are unavailable. Real HA OS, receiver access to private files and codec compatibility still need a physical test. [Cast validation protocol](../docs/research/haos-cast-validation.md)

The same picker is used for eligible local Cast devices and supported provider launches. Unavailable receivers cannot be selected; a discovery failure disables the picker rather than presenting old values as live. Local controls are offered for the receiver and current session: **Pause**, **Play** (resume), **Stop**, **Seek** and **Volume**, where supported. **Disconnect controls** only disconnects the controls in that browser view. It doesn't stop the receiver or release its session. Use **Stop** to request that local playback end. For a provider’s own cast, use that provider's player or remote instead. Experimental remote Flixtor requests are intentionally separate from these verified local sessions and do not create progress or retention pins. A local-media acceptance checklist is in [Phase 7 casting](../docs/flixtor-integration/06-casting.md); the remote prototype has a [separate checklist](../docs/flixtor-integration/08-direct-cast-prototype.md).

## Retention and deletion

The default **Keep** policy retains ordinary imports. Other choices apply one policy at a time. Select watched after the grace period (24 hours by default), age in days, or low space with oldest eligible watched files first. Age can include an old, never-played ordinary import. Partial progress, ambiguous Cast history, an active or paused session, incomplete transfers, protection and an unavailable root constrain eligibility. Protect any file you want to retain. The test-only watch-now job intent has separate temporary-file rules requiring verified completion and grace.

Saving a cleanup policy enables background deletion. **Preview** reads candidates under the saved policy and can change as usage and playback change. Manual deletion in **Local library** shows exact names, sizes and total bytes, then requires confirmation. Deletion rechecks protection, playback and file identity. Keep a separate copy of any media you need to recover.

## Backup, restore and update

Use a private, encrypted HA backup that includes Family Cinema. The app requests a cold backup so the database is captured while stopped. Private `/data` includes `family_cinema.sqlite3`, watchlist, progress, library index, provider caches, write-only keys. Keep the backup accessible only to authorized users. Back up authorized media separately from the app and exclude credentials, caches and files from distribution packages. [HA OS backups](https://www.home-assistant.io/common-tasks/os/#backup)

Restore the app data with the app stopped, reconnect the original disk and check protected status, mount, watchlist and file availability before resuming imports or cleanup. A copied tree can have new directory/file identities even when the bytes match. Existing entries may remain unavailable after a move to a new filesystem. Keep the backups and originals, choose a fresh private root on a verified local mount and import authorized copies again if needed. Never edit ownership markers to force adoption.

For a planned migration or update, select **Keep** and save it first if you want ordinary imports held during inspection. Record the installed revision, cold-back up data and retain media separately. For local development, install the reviewed source in the same local app directory and use a newer manifest version for an update, then check for updates and install it. Startup applies database migrations. Check the watchlist, library, storage and progress afterward. To roll back a migration, restore the matching cold backup and compatible app revision on the test system. [HA local update procedure](https://contributors.home-assistant.io/apps/first-app/)

## Repository installation

In **Settings → Apps → Install app → Repositories**, add `https://github.com/bjarkig82/family-cinema-store`. Select Family Cinema in that repository, review the permissions, and choose **Install**. Future store versions appear as updates for this installation.

### Move an existing local installation

Home Assistant gives the GitHub installation its own private database and app ID. Supervisor backups restore their original app ID. Family Cinema 0.1.13 adds an administrator-operated transfer for two installations on the **same Home Assistant host**. Both must support the transfer format. Keep a working copy of the old local app source for rollback. [Repository identity](https://contributors.home-assistant.io/apps/guides/repository/#the-repository-id) · [Supervisor backup restore](https://contributors.home-assistant.io/apps/supervisor-api/backups/#post-backupsbackuprestorepartial)

1. Finish transfers and playback, record the installed versions, and take a recoverable encrypted cold backup of the source. Back up the authorized media separately. If the source predates 0.1.13, update it **in place** after verifying the backup.
2. In the source app, open **Settings → App state transfer → Export state file**. Store the JSON privately. It contains household preferences, title and playback history, library filenames and media references. The checksum detects accidental changes. Use a file you exported yourself.
3. Stop the source, then open the fresh GitHub installation. In Settings, select the transfer file and choose **Preview import**. Check the counts and any providers listed. Enter required credentials yourself through the destination's normal provider settings and preview the same file again. Keep the source credentials available for rollback.
4. Choose **Confirm import** and check the settings, watchlist, progress, library and playback from the destination. Import checks the destination and original files again before committing. Keep the local installation stopped and available until you have verified the move.
5. Imported media entries are protected read-only references to the original files. Keep the original media mount attached. For new imports or acquisitions, open **Settings → Storage root** and select the available `family_cinema_store` directory on the same mount, or a separate supported mount. Save the selection and verify an authorized import. Each installation retains its own writable directory. If no writable choice is available and new writes are needed, keep using the local installation.

The export excludes media bytes, provider credentials and sessions, caches, transfer and Cast history, and links saved in the web browser. The destination checks whether required providers have been configured. The owner can verify each new connection separately. To roll back, stop the destination before starting the source. If the source itself needs restoration, restore its encrypted cold backup with the matching source revision and original media mount.
