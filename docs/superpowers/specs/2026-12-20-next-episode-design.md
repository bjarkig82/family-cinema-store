# Next episode on the remote, and auto-play

## Why

When a series is cast from Flixtor or Plex, moving on to the next episode means going back to the title page, choosing the episode and casting again. The viewer wants:

1. A quick **Play next episode** menu on the remote (**Now Playing**) when the current episode is close to the end.
2. An **Auto-play next episode** checkbox that starts the next episode by itself when one finishes.

## Decisions by the user

- The checkbox **stays ticked for the Home Assistant profile**, for every series and TV, until it is unticked.
- Scope is **Flixtor and Plex casts**. Local library files are out of scope.

## Goals, non-goals, anti-goals

- Goal: binge a series from the phone with one tap, or with no taps at all.
- Goal: auto-play works while Now Playing is closed or the phone is locked.
- Non-goal: local library episodes; an on-TV countdown or overlay (Cast receivers cannot show one).
- Anti-goal: starting an episode after the viewer pressed Stop, turned the TV off or switched it to something else.
- Anti-goal: casting the wrong episode, or an episode the profile's age limit does not allow.

## Approaches

1. **Server-driven (chosen).** The backend already follows Flixtor and Plex casts in the background to save progress. It also works out the next episode, starts it on request, and starts it by itself after a natural finish. Works with the phone asleep and keeps the setting per profile.
2. **Browser-driven.** Now Playing works out the next episode and calls the existing cast routes. Auto-play would only work while the page is open and awake, and the setting could not follow the profile. Rejected.
3. **Mixed.** Menu in the browser, auto-play on the server. Puts the same logic in two places. Rejected.

## Design

**Now Playing, episode casts only**

- An **Auto-play next episode** checkbox is always shown. It saves to the profile at once.
- An **Up next** card appears when 3 minutes or less remain, or after 95% (whichever comes first), and after the episode ends while the ended cast is still listed. It shows `S1 E4 · Episode name` and **Play next episode**.
- The button stops the current episode, casts the next one to the same TV from the same service and opens the new cast's remote.
- When there is no playable next episode (finale, not aired yet, service lacks it), the card says why.

**Choosing the next episode**

- Following episode in the same season; after the season's last episode, episode 1 of the next season with episodes. Specials (season 0) do not roll into season 1.
- Episodes without an air date, or with a future one, are not offered.
- Data comes from TMDB through the cached catalogue.
- Flixtor uses its exact-episode lookup. Plex uses its episode lookup on the same server as the current cast and needs exactly one match there.

**Auto-play**

- Runs only when the cast is an episode, the owner has auto-play on, the last reported position was within 60 seconds of the end, and the same registered TV went idle.
- Stop from the remote marks the cast as stopped by the viewer; auto-play never follows it.
- Each cast advances at most once; the new cast can chain again.
- Starts immediately. A failure is shown on the ended cast.
- The owner's current age limit is checked again before an automatic start.

**Progress (builder's call):** pressing **Play next episode** marks the current episode watched, so it leaves Continue watching. Auto-play follows a real finish, which normal progress already records.

## Left to the builder

- Module layout, route names and how media resolution is shared between the cast routes and the background start.
- No limit on episodes in a row ("still watching?") in this version.
