# Anime discovery in Family Cinema

Make it easier for Sólfríður to find anime she wants to watch in Family Cinema.

## In scope

- Browse for new anime and search for a specific anime title.
- Cover both anime series and anime films in the first version.
- Show where a title can be watched through the family's configured sources.

## Current behavior

- [Discover](../family_cinema/frontend/src/pages/Discover.tsx) has separate Movies and TV Shows views, title search, an Animation genre, and an original-language filter. It has no dedicated Anime entry point.
- [Watch on TV](../family_cinema/frontend/src/components/AvailabilityPanel.tsx) looks up availability from title details. For series, the panel can check the selected episode. [Discover cards](../family_cinema/frontend/src/components/DiscoverGrid.tsx) currently show artwork, year, and ratings.

## Proposed approach

- Add an Anime shortcut to Discover with Series and Films views. Reuse the existing catalogue, title pages, and age controls. Start with Japanese-language animation as the catalogue rule and check which expected titles it misses.
- Use the existing title search and verify English, Japanese, and romanized queries. Check whether common alternate names need additional support.
- If availability appears on cards, show a source only when Family Cinema has a current, positive match. Use the existing detail panel to confirm viewing options for a film or specific episode.

## Open questions

- Should availability appear in title details, on Discover cards, or also as a filter for titles available through the family's sources?
