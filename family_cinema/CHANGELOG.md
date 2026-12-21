# Changelog

## 0.13.0

- Connect a Jellyfin server under **Settings → Jellyfin server** with a username and password, or with **Use Quick Connect**. Plain `http://` works only for addresses on your local network; anything else needs `https://`. **Settings** shows **Not encrypted (local network)** for an `http://` connection.
- Choose **Watch on TV → Jellyfin** to see a matched movie, series or episode. **Open in Jellyfin** opens it in Jellyfin Web, and the optional **Address for browsers** sets the address those links use.
- Discover shows which titles your Jellyfin libraries have, after the next library refresh.
- Cast Jellyfin movies and episodes to a TV through the **Cast media relay**. When the TV can't play the file as it is, Jellyfin converts it, which uses your Jellyfin server's processor.
- **Now Playing**, **Up next**, auto-play and **Watch history** work for Jellyfin as they do for Plex.
- Signing in with a Jellyfin administrator account works, but **Settings** warns that a regular user is safer.
- Upgrade note: startup applies database migrations for the Jellyfin tables. Take your usual cold backup first; rolling back needs that backup.

## 0.12.0

- Install Family Cinema on 64-bit ARM systems (`aarch64`), such as a Raspberry Pi 4 or 5 running 64-bit Home Assistant OS, as well as on 64-bit Intel and AMD systems. Home Assistant builds the app on the device, so the first installation takes longer on a Raspberry Pi.
- Give **Settings → Age limits** the full width of the settings page, so the table no longer scrolls sideways, account names don't break mid-word and the save buttons aren't cut off. Each row shows the account name with a short ID and a **Save** button.

## 0.11.1

- Show every Home Assistant account in **Settings → Age limits** in one table, each with its own **Maximum age** and **Save age limit**, so you can set different limits for several people at a glance. Accounts with a limit are listed first, and each row shows its own saved, cleared or error message.
- Add an account the list doesn't show by pasting its ID into **Home Assistant user ID** under **Add by user ID**. An ID that's already in the table says where it is instead of adding a second row.
- Keep a row and its **Age limit cleared.** message on screen after clearing the limit of an account Home Assistant doesn't list.

## 0.11.0

- Play the next episode from **Now Playing**. In the last few minutes of a Flixtor or Plex episode, **Up next** shows the following episode and a **Play next episode** button that casts it to the same TV and marks the current episode watched.
- Tick **Auto-play next episode** in **Now Playing** to start the next episode by itself when one finishes, even with **Now Playing** closed. The setting stays on for your profile. **Stop**, turning the TV off or playing something else never starts the next episode.
- Set up the **Cast media relay** automatically, so choosing **Plex** under **Watch on TV** shows the device picker without any app configuration. Family Cinema finds Home Assistant's local network address and publishes the relay on host port 8100. Flixtor subtitles use the same relay.
- `plex_cast_url` is now optional. Set it only if receivers can't reach the address Family Cinema finds, for example when Home Assistant has more than one network.
- If the relay still can't be used, **Watch on TV → Plex** and **Settings → Plex account** now say whether its network port is turned off or the local address couldn't be found.
- Upgrade note: the relay's network port now defaults to host port 8100, so it is published even if you never turned it on. A host port you already chose is kept. If another app already uses host port 8100, give the **Cast media relay** a different port under **Network**. To keep the relay off, clear its port there.
- Upgrade note: startup applies a database migration for the auto-play setting. Take your usual cold backup first; rolling back needs that backup.

## 0.10.0

- Choose subtitles before casting a Flixtor movie or episode. **Watch on TV → Flixtor** has a **Subtitles** picker with the captions Flixtor offers; **Off** casts the stream as before.
- Change subtitles while a Flixtor cast is playing from **Now Playing**. The TV restarts at the current spot. **Now Playing** also shows that Flixtor offers one audio track.
- Subtitles need the **Cast media relay** (the `plex_cast_url` option and its network port) that Plex casting already uses. Without it the picker is disabled and casting works without subtitles.
- **Resume on Flixtor** in **Watch history** now uses the subtitle choice this browser remembers. If Flixtor no longer offers it or the relay is off, it resumes without subtitles.
- The Plex Cast media relay port is now called **Cast media relay**.
- Show **Continue watching** posters like the other Discover rows: they grow and show a preview with the episode and time left when you point at them, and the progress bar stays visible.

## 0.9.1

- Show **Continue watching** on Discover as a row of posters like the other rows, with a progress bar and the time left on each. A series appears once, at its most recent unfinished episode.
- Choose a poster in **Continue watching** to open its title page, with the episode already selected, and use **Resume on TV** there. **Watch history** keeps its **Resume** buttons.
- Show **Continue watching** only on the browse rows, not above search and filter results.

## 0.9.0

- Open **Discover** on a featured popular title and rows to browse, like a streaming service home screen: **Continue watching**, **Popular now**, **New this year**, **Top rated** and genre rows for **Movies** or **TV Shows**. Rows load as you scroll down to them and scroll sideways with arrow buttons.
- Point at or focus a poster in a row to see its year and scores. Choose **See all** to open a row as the full, paged list.
- Move Discover's filters behind **Filters**. A content rating or age limit chosen there applies to every row. Searching or setting any other filter shows the results list as before; **Back to browse** or **Clear all** returns to the rows.
- Only include titles with at least 200 TMDB votes in **Top rated** and the **TMDB score** sort, so titles with a handful of perfect votes no longer fill the top.

## 0.8.1

- Fix titles showing as not verified after **Refresh availability** on a large or remote Plex library. When the refresh can't finish the Plex sync in time, the rest of the page now answers from the stored copy while the sync finishes in the background.
- Fix Plex titles from libraries using Plex's older metadata agents showing as not verified after a long **Refresh availability**.

## 0.8.0

- Make **Available to watch** in **Discover** answer Plex from a stored copy of your linked Plex libraries instead of asking Plex about each title. The copy refreshes on startup, after you sign in to Plex again, at the background refresh interval and when you choose **Refresh availability**. A title newly added to Plex appears after the next refresh.
- Clear the stored Plex copy within about 15 seconds of disconnecting Plex.
- Keep Flixtor results for **Available to watch** across app restarts: found results for 6 hours and not-found results for 15 minutes. Background refresh also continues after a restart for titles viewed in the last 2 days.

## 0.7.1

- Fix **Maximum content rating** returning no titles for Iceland. TMDB has few Icelandic classifications, so a title without one now uses its Screenwise minimum age instead. Titles with neither are still excluded.

## 0.7.0

- Keep Family Cinema usable when something goes wrong. A page that fails to load now shows **Reload page** and **Back to Discover** instead of a blank panel, and the sidebar stays available.
- Fix a blank screen after editing the address or following some links between Discover, Local library, Now Playing and Watch history. Each view now keeps its own filters and position.
- Stay on the current page when a background check of your Home Assistant profile fails, with a **Lost connection to Home Assistant. Retrying…** notice, instead of closing the app.
- Show the **Cast** button in **Local library** on phones for every household member, not only administrators.
- Tell household members who can finish setup. Hints that point to **Settings** now ask a household admin when you can’t open Settings, and **Settings** explains that your household admin manages it.
- Show **Connect your catalogue** on a title page when TMDB isn’t set up, instead of an error with **Try again**.
- Offer **Resume from** for a movie or episode you last watched through Plex when you cast it from the title page. Saved positions over an hour now show hours.
- Describe TV states in plain words, such as **Ready**, **Playing now**, **Paused** and **Offline**. A household TV that is offline is no longer preselected for a cast.
- Give **Now Playing** a clear message when nothing is playing or a cast has finished, with links to Discover and Watch history.
- Always offer **Choose another way to watch** when resuming from Watch history. For an episode, the title page opens with that episode selected.
- Show the open state of **Watch on TV** and a clearer message when nothing is available to play.
- Correct the Supervisor version shown in Flixtor settings to 2026.11.0, and list the Plex Cast media relay setup steps in Settings.
- Offer the household’s own copy first in **Watch on TV**, under **In your library**, with **Cast from library**.
- Keep **Watch on TV** open, with the same source chosen, when you pick another episode. A series with one season selects it for you.
- Show unfinished progress on a title page, such as **Watched 42:10 of 1:52:00**, with **Resume on TV**.
- Remember the TV each profile last cast to in this browser, and start from it next time when it’s free.
- Warn that casting stops what’s playing when you choose a busy TV, and never preselect a busy household TV.
- Group the **Streaming service** list into **Play on a TV from here**, **Streaming apps** and **Rent or buy**. Flixtor shows a **Beta** note, and the list shows when regional services are still being checked.
- Describe viewing options in plain words, such as **Listed in US**, **Not listed in US** and **Needs sign-in**. Hide **Quality unknown**, and hide unsupported or unconfigured sources from household members who can’t set them up.
- Add **Play from start** to **Resume** when the TV can’t seek, and **Send again** after a streaming app launch. A launch also starts from the household TV when it’s free.
- Show **No ratings yet** and **No Common Sense review yet** instead of empty sections.
- Rename download choices to **Download to watch once** and **Download and keep**. **Save for later** is unchanged.

## 0.6.0

- Cast a TV episode from Flixtor. Choose a season and episode, then **Watch on TV → Flixtor → Cast episode (experimental)**. Family Cinema finds that exact episode in the Flixtor series listing and doesn't cast when the listing is missing or ambiguous.
- Save watch progress for Flixtor episodes and resume the exact episode from **Watch history** or **Continue watching**.

## 0.5.0

- Open the **Now Playing** remote automatically after starting or resuming a Flixtor, Plex, or local cast. The remote selects the session you just started, even when another TV is already playing.
- Use **Now Playing** for local-library casts as well as streaming casts. Available controls depend on the receiver.

## 0.4.0

- Resume directly from the saved position in **Watch history** or **Continue watching** using the original playback source.
- Save watch progress and resume movies and episodes cast through Family Cinema from Plex.
- Keep existing saved positions. Older movie entries can resume on Flixtor when a matching stream is available. If a local copy is also available, choose the source you watched.

## 0.3.1

- Explain when Plex casting needs setup or profile authorization under **Watch on TV**. Retry failed access checks from the title page.
- For Plex series, prompt viewers to select an episode before casting.

## 0.3.0

- Add **Available to watch** to Discover browsing and search. Turn on **Include rentals and purchases** to count paid offers.
- Show titles while availability checks run and keep **Next** available when a filtered page is empty.
- Add **Refresh availability** and configurable background refresh for recently checked Plex and Flixtor titles. When either provider is configured, the default interval is 30 minutes.

## 0.2.0

- Save the position reported by the TV during Flixtor movie casts to your personal Watch history and Continue watching.
- Resume from the saved position on the next Flixtor cast when the receiver supports seeking and reports a matching duration. Clear **Resume from** to start over.

## 0.1.41

- The title page’s Back link and browser Back now return you to the view you came from, with your page, search, filters, sort order, and scroll position restored.

## 0.1.40

- Use native-player mode automatically when casting from Flixtor or Plex. The receiver checkbox is gone.

## 0.1.39

- Show a disabled **Plex · Checking…** option and a spinner in the **Watch on TV** dropdown while Plex looks for a match.
- Remember confirmed Plex matches across page reloads in the same tab and refresh them when a title or episode loads.

## 0.1.38

- Add **Settings → Age limits** so Home Assistant administrators can set one limit for movies and TV per account before the account’s first visit.
- Use the higher age when Common Sense Says and Screenwise disagree. Restricted accounts only see titles with usable age guidance within their limit.
- Apply the limit throughout Family Cinema, including saved lists, direct title links, and playback.

## 0.1.37

- Cast Plex movies and selected TV episodes to a Home Assistant Cast receiver from **Watch on TV → Plex**. Now Playing shows the controls supported by the receiver.
- Set up the local Plex media relay and authorize casting once for your profile. Household members can still open shared matches in Plex.
- Add Discover filters for multiple genres, original language, movie runtime, and regional age ratings.
- Remove the demo provider from the app’s provider settings.

## 0.1.36

- Add personal **Watch history** for movies and TV episodes, including saved positions and watched marks.
- Show recent unfinished titles under **Continue watching** on Discover.
- Resume local-library Cast from either view on a TV that supports seeking. Keep the saved position visible if the matching file is unavailable.

## 0.1.35

- Let a Home Assistant administrator link a Plex account in **Settings → Plex account**.
- Show Plex to everyone in the household when the linked account can access a matching movie, series, or selected episode, including matches from shared libraries.
- Open the matching item in Plex on the device you are browsing from. Press Play in Plex with an account that has access.

## 0.1.34

- Let regular Home Assistant users cast matched Flixtor movies from **Watch on TV** when the household Flixtor account is enabled.
- Keep Flixtor account management and credentials restricted to Home Assistant administrators.

## 0.1.33

- Fix local Cast when Home Assistant Core serves HTTPS. Family Cinema verifies the certificate and the managed video using the internal Core connection.
- Add the optional `core_tls_hostname` app setting for installations where Core’s certificate uses a different hostname than the configured Home Assistant URL.
- Document how to refresh the sidebar shortcut if regular users cannot open Family Cinema after an upgrade.

## 0.1.32

- Add a dedicated **Now Playing** screen for movies cast from Flixtor. Open it on any device signed in to the Home Assistant account that started the movie.
- Show the movie, receiver, playback state, and position. Use large play, pause, stop, and skip buttons, a draggable progress bar, and volume and mute controls when the receiver supports them.
- Subtitle and audio-track switching are pending. Playback controls were tested with a simulated Cast receiver and are ready for testing on physical hardware.

## 0.1.31

- Give each Home Assistant account its own watchlist and viewing progress while keeping the library and TV controls shared.
- Reserve shared administration for Home Assistant administrators. This change requires Supervisor 2026.11.0 or later.
- Keep legacy Household activity separately, preserve protection for unfinished viewing, and include personal profiles in Home Assistant backups.
- Verify local Cast media on Home Assistant Core’s active HTTP port, including ports 80 and 8123.

## 0.1.30

- Fix **Stop playback and cast** when an external Cast app such as Spotify acknowledges Stop but stays paused. Family Cinema sends the movie Cast request to switch apps on the selected receiver.

## 0.1.29

- Add **Stop playback and cast** for Flixtor movies when the selected Cast receiver is playing, paused, or buffering and supports Stop.
- Prepare the new stream before interrupting playback. Wait for the receiver to report it’s ready before sending the movie.

## 0.1.28

- Restore the **Playback target** selector and **Cast movie (experimental)** button under **Watch on TV → Flixtor** for matched movies, including the mpv or VLC native-player option.
- Keep the Flixtor browser links for movies and series. When an episode is selected, the link opens the series page.

## 0.1.27

- Show Flixtor in **Watch on TV** when an enabled account finds a matching movie or series, even when no regional streaming services are listed.
- Open the matched title in a browser tab. For a selected episode, Flixtor opens the series page.
- Remove the standalone **Cast local media**, **Flixtor**, and **Provider website** tiles, the generic provider bookmark settings, and experimental direct Flixtor casting. Cast local files from **Library** or **Downloads**.

## 0.1.26

- Document the verified OpenChromecast and mpv setup for native Flixtor movie casting, including how to limit HLS prefetch when the CDN returns HTTP 429.

## 0.1.25

- Identify native-player Flixtor Cast requests as video so OpenChromecast enables picture output for HLS movies.

## 0.1.24

- Let administrators opt in to native-player mode for an experimental Flixtor Cast request to an mpv or VLC receiver. Native players can read playlists without browser CORS headers.

## 0.1.23

- Record the failed check in the app log when experimental Flixtor Cast rejects a movie. The entry contains the TMDB identifier and a fixed reason code.
- Preserve title detail links and let users share them.

## 0.1.22

- Fix experimental Flixtor casting on watch pages that auto-start an inline `playVid('m', …)` player instead of exposing one clickable movie row. The provider's unambiguous inline choice takes precedence over alternate source rows; conflicting players still fall back to Flixtor's own player.

## 0.1.21

- Add a movie-only experimental Flixtor direct-Cast prototype inside Home Assistant. The backend resolves Cast-enabled HLS without accepting browser-supplied URLs, validates CDN playlists and receiver identity, and reports requested rather than verified playback. Live provider and physical Chromecast compatibility still require acceptance testing; episodes and unsupported sources retain the browser player.

## 0.1.20

- Resolve the opened title's exact Flixtor page automatically when an enabled account is saved. The backend signs in with the stored credentials, searches by TMDB's IMDb ID and fills **Open in Flixtor**. Manual search and saved browser links remain available when lookup is unavailable. Playback still happens in Flixtor's own browser session.

## 0.1.19

- Republishes the verified browser-only Flixtor links on flixtor.vip. Title bookmarks open in a new tab; no in-app sign-in, title lookup, or casting.
- Restores the browser-test fixture for Flixtor settings.

## 0.1.18

- Adds direct Flixtor bookmarks on title pages and a labeled browser search fallback. No in-app sign-in, availability checks or casting.

## 0.1.17

- Adds optional encrypted local Flixtor account settings and a browser handoff. Saving does not connect to Flixtor; direct Flixtor playback is not supported.
- Shares TV selection and improves managed playback controls and recovery when a receiver disconnects.
- Requires verified administrator Ingress on Supervisor 2026.10.2 or newer for Flixtor credential settings.

## 0.1.16

- Discover uses larger poster cards with clearer title and year spacing, adapting to the available space on desktop and mobile.
- IMDb, Rotten Tomatoes critic and Metacritic scores share one compact row with links to their sources. Missing scores stay clearly unavailable.
- Vote counts, fetch times and source details stay in Title Details; IMDb dataset attribution appears once when relevant.

## 0.1.15

- Choose a streaming service and household TV from **Watch on TV** in Title Details. The action shows whether it can open the title, open the provider app, or guide you through casting from the provider.
- Settings stays responsive during background storage and metadata work. A stalled settings request now offers a retry.
- Provider lookups and TV requests have shorter waits when a dependency stalls. Slow-request logs record the route, status and duration without logging user input.

## 0.1.14

- Optional private IMDb ratings cache, nightly refresh and last-good snapshot recovery. Enabled only from administrator settings.
- Test saved TMDB, OMDb and Common Sense Media credentials.
- Choose household streaming services and regional offers, with supported Android TV Remote app handoffs and manual provider Cast guidance.
- New installations default to Iceland; saved regions and settings are preserved.

## 0.1.13

- Administrators can export household settings, the watchlist, watch progress and authorized local library references in Settings. Preview checks the file and the destination before import.
- A migrated library entry keeps its original media file as a protected read-only reference. Provider connections require separate setup on the destination.

## 0.1.12

- Save a provider homepage in Settings and a page for an individual movie or series in Title Details. Links stay in the current browser and open the chosen website in a new tab.

## 0.1.11

- Administrators can connect, renew and disconnect the credential-free demo provider in Settings.
- Title Details can check a movie or exact episode and queue the bundled two-second test clip for a matching title. Downloads shows transfer progress and the saved clip can be cast from the local library.
- Flixtor remains disabled. Physical Chromecast playback and live Home Assistant admin access have yet to be verified for this experimental release.

## 0.1.10

- Show all supported API providers in Settings with credential status and separate add, replace, test and remove actions.
- List Screenwise as a service that needs no key.

## 0.1.9

- Show regional TMDB content classifications with OMDb fallback.
- Add Screenwise title guidance and Common Sense Media review links, with optional partner API age ratings.

## 0.1.8

- Link Metacritic scores in Discover and title details.

## 0.1.7

- Display available IMDb, Metacritic and Rotten Tomatoes scores as links to their sources.

## 0.1.6

- Refresh one title’s ratings on demand and display the last fetch time in its details.

## 0.1.5

- Reuse each title’s timestamped ratings for seven days before refreshing them on demand. Discover filters and title details share the same cached OMDb scores.

## 0.1.4

- Verify OMDb connections after saving and provide a Test connection button with safe, actionable diagnostics.
- Show why ratings are unavailable instead of silently hiding provider errors.

## 0.1.3

- Use OMDb for IMDb and Rotten Tomatoes critic ratings with a 24-hour per-title cache.
- Retain TMDB for discovery and remove the obsolete local IMDb dataset and refresh UI.
- Simplify provider settings to TMDB and OMDb.


## 0.1.0 — private development

- Added a six-view, admin-only Ingress app with automatic, system, light and dark appearance.
- Added typed movie and TV discovery, episode selection, separate rating sources, a persistent household watchlist and on-demand regional TMDB/JustWatch availability.
- Added authorized manual imports, reserved-space checks, a managed library, durable job reconciliation, and confirmation of exact files before deletion. Remote acquisition has no production source.
- Added conditional completed-file Cast, verified event-based progress, explicit resume, manual watched marks, protection and retention policies.
- Validated the combined flow with offline integration and browser fixtures. Actual HA OS installation, media storage and physical playback await testing. Progressive playback and a Flixtor integration remain unavailable.
