# Discover as a browse dashboard (rows)

## Intent

Make Discover feel like the Netflix home screen: a place to browse and stumble on something for family movie night, not a search form over one paged grid.

## Goals

- A hero banner for one featured popular title (backdrop, title, year, short overview, Details and Add to watchlist).
- A Movies / TV switch under the banner; every row follows it.
- Horizontally scrolling rows: Continue watching, Popular now, New this year (popular titles released this year), Top rated, then genre rows (movies: Family, Animation, Comedy, Adventure, Documentary; TV: Kids, Animation, Comedy, Action & adventure, Documentary).
- Rows load lazily as they scroll into view. Row strips have arrow buttons and are keyboard reachable.
- Household content-rating and Common Sense age limits apply to every row and the banner.
- Each row has "See all", which opens today's grid with that row's sort or genre preset.
- Search stays at the top; filters move behind a "Filters" toggle. Typing a search or setting any filter switches to the existing results grid; clearing returns to the rows.
- Row posters show artwork and title only. Scores appear in a hover/focus preview, fetched only then.

## Non-goals

- No new backend feeds (trending, "because you watched", top 10). Rows use the existing `/catalogue` endpoint. The one backend change: the TMDB score sort requires at least 200 votes, so Top rated isn't filled with barely-voted titles.
- No change to the results grid, availability filter, or pagination behavior.

## Anti-goals

- A rows page that fires hundreds of rating requests on load.
- Losing any filter or search ability that exists today.
- Rows that ignore the household's rating or age limits.

## Approaches

1. **Rows built client-side from existing `/catalogue` queries (picked).** One request per row, made when the row nears the viewport. No backend change; reuses the browse state and title links.
2. A new backend `/discover/home` endpoint returning all rows at once. Fewer round trips, but new API, tests and caching for little gain on a home LAN.
3. Restyle the existing grid only (banner + dark cards). Cheap, but not the browse experience asked for.

## Decisions

- Browse state (`useBrowseState`) keeps the mode: rows when there is no search text and filters equal the defaults; otherwise grid. "See all" writes the row's preset into the filters.
- Banner uses the first Popular now title that has a backdrop.
- Rating and age limits chosen in the Filters panel also scope the rows (they're in the filter state); only those two do not switch to grid mode.

## Left to the builder

Card sizes, arrow styling, how the hover preview is positioned, exact row size (one catalogue page, 20 titles).
