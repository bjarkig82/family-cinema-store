# Family Cinema operator guide

## Local installation

Use an isolated amd64 Home Assistant OS system to test a source build. Check **Settings → System → Repairs → System information** for the OS, Core, Supervisor and architecture. **Supervisor 2026.11.0 or newer is required.** Family Cinema verifies the installed Supervisor before accepting Home Assistant account and role information. Update Supervisor before upgrading the app. [Home Assistant Ingress accounts](https://contributors.home-assistant.io/apps/guides/ingress/#know-who-is-there)

1. On your development workstation, check out the revision you want to test. Export the tracked app folder with `git archive --format=tar --output=/tmp/family-cinema-local.tar HEAD family_cinema`. Transfer that source-only archive to the authorized test system and extract it in the local apps folder. In the official Terminal & SSH app this is `/local_apps`. Verify `family_cinema/config.yaml` exists under that folder. Keep the checkout, personal media and login material off the share.
2. In **Settings → Apps → Install app**, open the top-right menu, select **Check for updates**, then refresh. Under **Local apps**, select **Family Cinema → Install**. Supervisor builds from source and needs access to the declared container images and package registries. [HA local app tutorial](https://contributors.home-assistant.io/apps/first-app/)
3. Select **Start**, check the app log, enable **Show in sidebar** and open Family Cinema. Verify that an administrator and a regular Home Assistant user can open the app and that only the administrator can open shared settings. If regular users lose the shortcut after upgrading from an administrator-only version, turn **Show in sidebar** off and back on to register the current manifest.
4. In **Settings**, configure the region and appearance. Automatic reads an unambiguous color scheme from an accessible embedding frame and otherwise uses the system preference. **System**, **Light** and **Dark** are explicit alternatives. Test the actual host theme and nested routes on the target HA version.

The app trusts the Supervisor TCP peer on its internal Ingress port 8099. The only shared mount requested is read/write media. The backend uses the scoped Home Assistant Core API permission for Cast. Keep Ingress as the entry point and the app port internal. [HA Ingress guide](https://contributors.home-assistant.io/apps/guides/ingress/)

## Provider credentials

In the app's **Settings**, all supported providers show their credential status. Under **TMDB**, enter your own **API Read Access Token** and choose **Add key** or **Replace key**. **Remove stored key** clears it. The backend stores the token in its private SQLite database and uses it for TMDB requests. A household installing its own copy supplies its own authorized credentials. This product uses the TMDB API but is not endorsed or certified by TMDB. [TMDB access and attribution](https://developer.themoviedb.org/docs/faq)

Once a credential is saved, choose **Test connection** on its TMDB, OMDb or Common Sense Media card. The check uses the stored credential. Save a replacement before testing it. The result distinguishes a rejected credential, a rate limit, a timeout and a provider that could not confirm the connection.

### Flixtor title links

Enable and save a **Flixtor account** in Settings. On a movie or series page, open **Watch on TV**. Family Cinema signs in to Flixtor and searches by the title’s IMDb ID. When it finds an exact match, **Flixtor** appears in the streaming service list, even when no regional offers are listed.

Choose **Open on Flixtor** for a movie or **Open series on Flixtor** for a series. The series link also appears when an episode is selected. It opens the series page in a new tab, where your browser’s Flixtor session handles playback.

Family Cinema signs in when it first looks up a title with the saved account. **Last successful Flixtor sign-in** in Settings records when sign-in worked. Choose **Remove credentials** to clear the saved account and stop automatic lookup. Credentials, session cookies and provider HTML stay in the backend.

Flixtor credential management requires a Home Assistant administrator on a supported Supervisor. Changing the saved email requires entering the password for that email. If another tab replaces or removes the saved credentials, reload Settings before editing or removing them again.

Flixtor passwords are write-only and encrypted in the app database with AES-256-GCM. The installation generates a separate private key in its app data directory. The OAuth/API keys for other supported providers follow their own storage path in the private SQLite database and are not covered by Flixtor password encryption. Keep app data and cold backups private and encrypted, and restore the Flixtor database and key together. App state exports exclude these credentials. Never copy database files, key files or unredacted logs into reports or repository files. If a Flixtor credential error persists after a restore, verify that the database and key came from the same backup. If recovery isn't needed, remove the saved record and configure it again. There is no exposed automatic key-rotation workflow.

### Experimental Flixtor movie and episode Cast

Once a Home Assistant administrator enables the household Flixtor account, any signed-in Family Cinema user can cast a matched movie or TV episode. Choose **Watch on TV → Flixtor**, select a Cast device under **Playback target**, and choose **Cast movie (experimental)**. For a series, first choose a season and episode, then choose **Cast episode (experimental)**. Family Cinema finds that exact season and episode in the Flixtor series listing. If the listing doesn't include it, or names more than one player for it, Family Cinema doesn't cast. Use **Open series on Flixtor** instead. Family Cinema uses native-player mode for receivers such as OpenChromecast running mpv or VLC.

If the receiver is already playing, paused, or buffering and supports Stop, choose **Stop playback and cast**. Family Cinema prepares the stream first, then requests Stop. If an external Cast app still reports playback after acknowledging Stop, Family Cinema uses the Cast request to switch apps on that receiver.

Family Cinema resolves a short-lived Cast stream and sends it to Home Assistant and the receiver. The URL can appear in Home Assistant receiver state or logs. Family Cinema opens **Now Playing** as soon as the request is accepted. Check playback on the TV while the remote connects. The browser link remains available for movies and series. [Experimental Cast troubleshooting](../docs/flixtor-integration/08-direct-cast-prototype.md)

Open **Now Playing** on any device signed into the Home Assistant account that started the cast. Once the receiver confirms playback, the remote shows the movie or episode, TV, and current position. Receiver support determines whether play, pause, stop, seek, volume, and mute are available. The skip buttons jump back 10 seconds or forward 30 seconds. Leaving Now Playing keeps playback running. Use **Stop** to end the cast.

The Home Assistant Cast connection currently reports no subtitle or audio-track controls to Family Cinema. When the TV switches to another title or Family Cinema loses the session, the remote disables playback controls. Restarting Family Cinema clears its active Flixtor session records.

### Plex shared libraries

As a Home Assistant administrator, open **Settings → Plex account → Connect Plex**. Choose **Continue to Plex sign-in** and approve Family Cinema in Plex. Return to Settings and choose **Check Plex connection**.

On a title page, choose **Watch on TV → Plex → Open in Plex**. Family Cinema searches the movie and TV libraries available to the linked account, including shared libraries. Plex appears when it can confirm the movie, series, or selected episode. The link opens the matching item in Plex Web on your current device. Use a Plex session with access to that item and press Play there.

The Home Assistant app must be able to reach the Plex server over HTTPS. Matching needs an external ID supported by both catalogues, so a title with missing or conflicting IDs may need to be found in Plex itself. Remote playback follows [Plex’s remote playback requirements](https://support.plex.tv/articles/requirements-for-remote-playback-of-personal-media/).

Family Cinema encrypts the linked account token in its private app database using a separate key in the app data directory. App state transfers exclude that connection. Choose **Disconnect Plex** to remove the saved token and its viewing options. You can manage Plex’s app authorization under **Authorized Devices** in Plex.

### Cast Plex movies and episodes

1. In the Home Assistant **Family Cinema app configuration**, enable the **Plex Cast media relay** network port. Use host port 8100 or another available port. Set `plex_cast_url` to the Home Assistant machine’s private IPv4 address and that host port, such as `http://192.168.1.20:8100`. Restart Family Cinema. The receiver must be able to reach that address over the local network.
2. In Family Cinema, open **Settings → Plex account → Enable Plex casting for this profile**. Authorize your Plex account once and choose **Check Cast authorization**. Use the Plex account with access to the shared library. Only this Home Assistant profile can cast using the linked account.
3. Choose a matched movie or select an exact TV episode. Open **Watch on TV → Plex**, choose a copy if shown, choose a **Playback target**, and press **Cast movie** or **Cast episode**. If the receiver is busy, the replacement button explicitly requests that it stop its current playback.
4. **Now Playing** opens automatically for the selected item and receiver. Play, pause, stop, seek, skip, volume, and mute are available when the receiver confirms playback and reports support for them.

The relay provides the receiver with a temporary URL for the selected item. Plex credentials stay in Family Cinema, and the relay port serves only media for active Cast requests. Keep this port on your local network. **Disable Plex casting** revokes casting for the profile. Disconnecting Plex also revokes casting.

Plex Cast uses a seekable direct-play stream in native-player mode. The selected receiver must be able to play the file’s container and codecs. Native players such as mpv and VLC can also play compatible MKV files. Use **Open in Plex** for media that requires conversion or a format the receiver cannot play. Plex’s server reachability and playback permissions apply. [Plex Media Server API](https://developer.plex.tv/pms/)

## Household streaming services

Choose your household's services in **Settings**. These preferences help you choose between competing offers. Sign in and manage subscriptions, rentals and purchases in the provider's own app. New installations use Iceland (IS) for availability. Existing installations keep their saved region.

Household service choices and saved Netflix title IDs are included in app state transfers. To import a bundle containing these choices, use a destination with streaming-service settings. Existing 0.1.13 bundles can still be imported.

In **Title Details**, choose **Watch on TV** to see the streaming services. Family Cinema checks regional availability if the listing is missing or stale. When a service supports TV launches, choose a playback target and request the title or app launch. **Check availability** in the separate viewing options rechecks listings. A subscription offer can carry an additional fee for your plan. Rental, purchase, free and ad-supported offers are shown separately. A season listing does not establish coverage of a specific episode. The regional watch page can help you find the provider's own link. [TMDB watch providers and JustWatch attribution](https://developer.themoviedb.org/reference/movie-watch-providers)

**Watch on TV** lists the household's own copy first under **In your library**, with **Cast from library**. The **Streaming service** list groups sources. **Play on a TV from here** holds Flixtor and Plex. **Streaming apps** holds subscription, free and ad-supported services, and **Rent or buy** holds paid offers. For a series, the panel stays open, with the same source chosen, when you pick another episode. Family Cinema remembers the TV each profile last cast to in this browser and selects it next time when it's free. Otherwise it selects the household **Preferred receiver**. A TV that is offline or already playing is never selected for you. If you choose a busy TV, a notice says that casting stops what's playing.

In **Discover**, turn on **Available to watch** to filter the current browse or search page by your enabled streaming services, linked Plex library, and enabled Flixtor account. Titles stay visible while checks run. When checks finish, a title needs one provider match to stay visible. Turn on **Include rentals and purchases** to count paid offers as well. Use **Next** to keep browsing after a short or empty page, or **Refresh availability** to recheck the current page, including hidden titles.

Family Cinema refreshes recently checked Plex and Flixtor titles in the background when either provider is configured. In **Settings → Appearance & discovery**, administrators can turn off background refresh or change the default 30-minute interval. The Plex and Flixtor cache is rebuilt after an app restart, and unfamiliar titles can take longer to check.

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

In **Discover**, choose a **Maximum content rating** for the configured region. This includes titles with that regional rating or a lower one and excludes titles with missing or unrecognized classifications. For Iceland (`IS`), TMDB has few Icelandic classifications, so a title without one is checked against its Screenwise minimum age instead. Screenwise lookups are limited per minute, so a first visit to a page can show fewer matches than later visits. If you also choose a Common Sense age limit, results need to meet both limits. Under **More filters**, set a release-year range, select any number of genres, choose an original language, or cap movie runtime. A title can match any selected genre. **Clear all** resets the search and filters.

The catalogue API accepts `max_certification`, repeated `genres`, `original_language`, and `max_runtime_minutes` alongside the existing year range. `min_rating` defaults to IMDb's 0–10 scale, while `rating_source=rotten_tomatoes_critic` or `rotten_tomatoes_audience` selects the corresponding 0–100 percentage. `max_age` uses known Common Sense Media age guidance. When filtering requires checking individual results, Discover explains that page totals come from TMDB. Use **Next** to check additional pages, including when the current page has zero matches.

The watchlist stores title snapshots under the default household profile in the private SQLite database. Movie and TV identities remain distinct, listing and deletion work offline, and repeated save/delete requests are idempotent. The HTTP API exposes the fixed household profile; it does not treat arbitrary caller-supplied IDs as identities.

## Regional watch-provider availability

Supply your own TMDB API Read Access Token through the write-only Settings key endpoint after confirming your use meets the [TMDB terms](https://www.themoviedb.org/terms-of-use). Availability uses only TMDB's documented movie, TV series and TV season watch-provider endpoints; regional listings come from JustWatch and must be attributed to JustWatch as well as TMDB. An information-page link is not a stream link, an entitlement check, a download or a playback command. The adapter does not check resolution, accounts, subscriptions or individual episodes. Unknown resolutions are null. Episode requests can show their season's listing scope, but exact episode availability remains unknown; never use these records to infer that an episode can be watched. If a market is absent, availability is unknown rather than unavailable. An explicit empty listing means no listed services for that observed scope and market, not proof of absence from every service.

Availability is on demand: GET /api/availability?kind=movie&id=123 reads the local cache without contacting a provider. POST /api/availability/refresh with JSON {"kind":"movie","id":123} requests a fresh check even if the cache has not expired. For a specific TV episode include kind=tv, id (series TMDB ID), season and episode; both episode coordinates are required. An optional two-uppercase-letter region overrides the configured market. The private cache distinguishes never checked, unknown, no reported offers, available, stale, error, unconfigured and unsupported. Successful observations expire after the configured number of hours (24 by default); old results and their observation times are preserved when refresh fails. No scheduled checks or alerts occur. Concurrent refreshes of the same provider/reference/market share an in-flight request; provider throttling persists across restart, respects Retry-After and uses a 60-second fallback when the provider supplies no usable header.

Flixtor title-page lookup is separate from this regional availability cache. A resolved Flixtor page means the provider returned a matching title, not that playback or household entitlement exists. It adds no regional offer or availability record.

## Demo provider workflow

For synthetic playback tests, send an administrator `POST` to `/api/settings/providers/mock/connect` relative to the app's Ingress mount. The demo grants access locally for 24 hours. Repeat the request to renew access or send a `POST` to `/api/settings/providers/mock/disconnect` to revoke it. Both requests take an empty body.

With TMDB configured, search Discover for **Big Buck Bunny (2008)**. Open its details and choose **Check availability**. The demo offers an original two-second test pattern called **Family Cinema demo.mp4**. The film itself is not included. Choose **Save for later** to follow the transfer in Downloads. Once complete, open Library, choose a Cast receiver and cast the saved file. The local copy remains available after disconnecting. Use Library’s delete action to remove it.

## Import, storage and recovery

Open **Downloads → Import a local file**, choose an owned or explicitly authorized file, specify the exact TMDB movie ID or series ID, season and episode, and submit. The original filename is a display label. The app publishes the completed bytes under a generated filename in its private root. The browser saves an import ID before sending bytes. If browser storage is unavailable, copy the displayed ID. After a connection loss or reload, open Downloads or use **Recover an import** to check the original ID. If the file was never published and cleanup is complete, choose **Retry this import ID** and reselect the original file and title or episode. When the server rejects the submitted details before accepting a file and confirms the ID has no associated transfer, choose **Correct rejected import**. Select the corrected file and submit under the same ID. A separate file can be imported while recovery is pending. Interrupted manual stages are reconciled when their original managed root is available. The bundled demo is the only built-in acquisition source.

The default destination is `/media/family_cinema`. The app can initialize it on the first import when the parent passes its mount checks. Before initialization, storage can show unavailable. Settings lists eligible immediate submounts as alternate roots. Use only a verified, writable local mount of type ext4, xfs, btrfs or f2fs, with trusted parent ownership and permissions. The app creates its own 0700 directory and 0600 files. It rejects an existing unmanaged directory and a changed root identity. SMB/CIFS and NFS fail the filesystem checks. No network mount or HA OS mount has been validated on hardware.

The default warning threshold is 20% free. The default hard reserve is the greater of 10% free and 2 GiB. The managed-library cap defaults to unlimited. Settings lets you change each limit. Admission accounts for active transfers and queued acquisitions on the same root. A root switch changes the active index view and write destination. Existing records keep their original binding and can show unavailable until the original mount returns. The app does not move media on a root change. Preserve the original disk when migrating hosts.

## Personal profiles and Cast

Open Family Cinema while signed in to Home Assistant. Each account opens its own profile automatically. Watchlists, watched marks and resume points follow the account across devices. The library, viewing options and available TVs are shared. Home Assistant administrators manage provider credentials, shared Settings, manual imports, file protection and deletion, and transfer cancellation or retry.

Open **Watch history** to see your unfinished and watched movies and episodes. Recent unfinished titles also appear under **Continue watching** on Discover. **Resume** opens the source that saved your position, whether it came from your local library, Flixtor, or Plex. For older entries, choose the source you watched if more than one is available. Choose a TV that supports seeking and confirm playback. If the source is unavailable, the saved position stays in Watch history. Choose **Choose another way to watch** to open the title page, with an episode already selected. A title page shows unfinished progress with **Resume on TV**. If the TV can't seek, choose **Play from start** to play the local file from the beginning.

Movies and episodes cast from Flixtor or Plex through Family Cinema save progress to your profile when the TV reports its position, even when **Now Playing** is closed. Streaming resume requires the receiver to report the same duration. To start a Flixtor or Plex movie or episode from the beginning, clear **Resume from** on its title page. Playback started in a provider’s own player uses that provider’s viewing history.

Set up the Google Cast integration in HA, then select an eligible video receiver in Family Cinema. Explicit and preferred choices include the receiver’s stable registry identity. Reselect the device if its entity has been reassigned or the preference came from an older app version. Choose **Cast** for a complete imported MP4 or WebM. The backend checks the registered Cast entity and the exact playable entry and MIME in that receiver's media browser. It reads a short-lived signed path from the internal `homeassistant` host on Core's active HTTP or HTTPS port and compares the full size and SHA-256 against the managed file. Very large or slow files can time out. The receiver also needs a route to a configured Home Assistant URL. Preserve the private file permissions. [HA Cast](https://www.home-assistant.io/integrations/cast/) · [HA media source](https://www.home-assistant.io/integrations/media_source/)

When Core serves HTTPS, Family Cinema validates its certificate using the configured internal HTTPS hostname, or the external HTTPS hostname if the internal URL uses HTTP. If Core's certificate uses a different name, set `core_tls_hostname` in **Settings → Apps → Family Cinema → Configuration** to a hostname or IP address covered by the certificate, then restart Family Cinema. This setting leaves the connection on the internal `homeassistant` host. Core must present a certificate chain trusted by the app.

For local Cast, progress belongs to the person who started the session. Any Family Cinema user with access to the TV can control that active session. The app accepts fresh position and duration from the selected receiver playing that exact media. Stopping halfway keeps a partial checkpoint. Resume waits for matching playback and a supported seek, and watched status defaults to 95% verified progress or an explicit manual mark. A disconnect or ambiguous command can leave progress unknown and the file pinned. A matching departure releases the session. If the app missed that event during an outage, choose **Verify idle receiver and release session**. The app checks the original registered device for a current idle state with no media. Watch history stays unknown and automatic cleanup continues to exclude the file. A service acknowledgement alone cannot prove that a frame played. Incomplete transfers wait for publication and require an explicit start. Progressive playback, transcoding and track selection are unavailable. Real HA OS, receiver access to private files and codec compatibility still need a physical test. [Cast validation protocol](../docs/research/haos-cast-validation.md)

Choose the receiver in **Library** or **Downloads** for local files. The receiver picker also appears for supported streaming services in **Watch on TV**. A discovery failure disables the picker, and unavailable receivers cannot be selected. Local casts open **Now Playing**, where supported controls include **Pause**, **Play** (resume), **Stop**, **Seek** and **Volume**. **Disconnect controls** closes the controls in the current browser view. Use **Stop** to end local playback. For playback started in a streaming provider’s own app, use that provider’s controls. See the [local Cast acceptance checklist](../docs/flixtor-integration/06-casting.md).

## Retention and deletion

The default **Keep** policy retains ordinary imports. Other choices apply one policy at a time. Select watched after the grace period (24 hours by default), age in days, or low space with oldest eligible watched files first. Age can include an old, never-played ordinary import. Partial progress, ambiguous Cast history, an active or paused session, incomplete transfers, protection and an unavailable root constrain eligibility. Protect any file you want to retain. The test-only watch-now job intent has separate temporary-file rules requiring verified completion and grace.

An unfinished movie or episode in any personal profile protects the matching file from automatic cleanup. Archived Household progress keeps its existing protection after upgrade. An administrator can open **Local library → Watch status & protection → Clear archived Household protection** to remove that reason for keeping the file. The archived progress stays in the database. Personal progress and other cleanup checks still apply.

Saving a cleanup policy enables background deletion. **Preview** reads candidates under the saved policy and can change as usage and playback change. Manual deletion in **Local library** shows exact names, sizes and total bytes, then requires confirmation. Deletion rechecks protection, playback and file identity. Keep a separate copy of any media you need to recover.

## Age limits

Home Assistant administrators can open **Settings → Age limits**, choose an account and save one maximum age for movies and TV. Set the limit before the user first visits Family Cinema. If the account list is unavailable, copy the user ID from **Home Assistant Settings → People → Users** and choose **Enter a user ID**. Use separate Home Assistant sign-ins for people with different limits.

Restricted accounts can see titles with usable Content guidance at or below the limit. Family Cinema uses the Common Sense Says editorial age and the youngest age in the Screenwise range. When both supply an age, the higher one applies. When only one supplies an age, that age applies. Titles without usable ages stay hidden, including from saved lists and watch history. Direct links, viewing options and playback started from Family Cinema apply the same limit. TV episodes use the series guidance. Streaming apps manage access in their own catalogues.

A Home Assistant backup of the app includes these limits. The portable app state export excludes personal profiles and their limits. Reapply the limits before those users open the destination after a portable transfer.

## Backup, restore and update

Use a private, encrypted HA backup that includes Family Cinema. The app requests a cold backup so the database is captured while stopped. Private `/data` includes `family_cinema.sqlite3`, watchlist, progress, library index, provider caches, write-only keys. Keep the backup accessible only to authorized users. Back up authorized media separately from the app and exclude credentials, caches and files from distribution packages. [HA OS backups](https://www.home-assistant.io/common-tasks/os/#backup)

After upgrading, each personal profile starts empty. The original Household watchlist and viewing progress stay in an archive. A Home Assistant backup that includes the app preserves personal profiles, archived Household data and cleared legacy protections. Restore under the same app identity with the original Home Assistant accounts to recover the personal data.

Restore the app data with the app stopped, reconnect the original disk and check protected status, mount, watchlist and file availability before resuming imports or cleanup. A copied tree can have new directory/file identities even when the bytes match. Existing entries may remain unavailable after a move to a new filesystem. Keep the backups and originals, choose a fresh private root on a verified local mount and import authorized copies again if needed. Never edit ownership markers to force adoption.

For a planned migration or update, select **Keep** and save it first if you want ordinary imports held during inspection. Record the installed revision, cold-back up data and retain media separately. For local development, install the reviewed source in the same local app directory and use a newer manifest version for an update, then check for updates and install it. Startup applies database migrations. Check the watchlist, library, storage and progress afterward. To roll back a migration, restore the matching cold backup and compatible app revision on the test system. [HA local update procedure](https://contributors.home-assistant.io/apps/first-app/)

## Repository installation

In **Settings → Apps → Install app → Repositories**, add `https://github.com/bjarkig82/family-cinema-store`. Select Family Cinema in that repository, review the permissions, and choose **Install**. Future store versions appear as updates for this installation.

### Move an existing local installation

Home Assistant gives the GitHub installation its own private database and app ID. Supervisor backups restore their original app ID. Family Cinema 0.1.13 adds an administrator-operated transfer for two installations on the **same Home Assistant host**. Both must support the transfer format. Keep a working copy of the old local app source for rollback. [Repository identity](https://contributors.home-assistant.io/apps/guides/repository/#the-repository-id) · [Supervisor backup restore](https://contributors.home-assistant.io/apps/supervisor-api/backups/#post-backupsbackuprestorepartial)

1. Finish transfers and playback, record the installed versions, and take a recoverable encrypted cold backup of the source. Back up the authorized media separately. If the source predates 0.1.13, update it **in place** after verifying the backup.
2. In the source app, open **Settings → App state transfer → Export state file**. Store the JSON privately. It contains household preferences, archived Household activity, library filenames and media references. Personal profiles and cleared legacy protections require a Home Assistant backup. An imported archived partial checkpoint retains its cleanup protection. The checksum detects accidental changes. Use a file you exported yourself.
3. Stop the source, then open the fresh GitHub installation. In Settings, select the transfer file and choose **Preview import**. Check the counts and any providers listed. Enter required credentials yourself through the destination's normal provider settings and preview the same file again. Keep the source credentials available for rollback.
4. Choose **Confirm import** and check the settings, watchlist, progress, library and playback from the destination. Import checks the destination and original files again before committing. Keep the local installation stopped and available until you have verified the move.
5. Imported media entries are protected read-only references to the original files. Keep the original media mount attached. For new imports or acquisitions, open **Settings → Storage root** and select the available `family_cinema_store` directory on the same mount, or a separate supported mount. Save the selection and verify an authorized import. Each installation retains its own writable directory. If no writable choice is available and new writes are needed, keep using the local installation.

The export excludes media bytes, provider credentials and sessions, caches, transfer and Cast history, and links saved in the web browser. The destination checks whether required providers have been configured. The owner can verify each new connection separately. To roll back, stop the destination before starting the source. If the source itself needs restoration, restore its encrypted cold backup with the matching source revision and original media mount.
