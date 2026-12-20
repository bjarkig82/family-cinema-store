# Discover rows Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn Discover's default view into a Netflix-style dashboard (hero + horizontal rows), keeping the existing filtered grid behind search, filters and "See all".

**Architecture:** Rows are built client-side from the existing `/catalogue` endpoint, one request per row, loaded when the row nears the viewport. `Discover.tsx` picks rows or grid from browse state. One backend tweak gives the score sort a vote floor.

**Tech Stack:** React 19 + TypeScript, Vitest + RTL, Playwright; FastAPI + pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-discover-rows-design.md`

## Global Constraints

- Rows: Popular now (`popularity.desc`), New this year (`popularity.desc`, `from_year` = current year), Top rated (`vote_average.desc`), then genres — movie: Family 10751, Animation 16, Comedy 35, Adventure 12, Documentary 99; TV: Kids 10762, Animation 16, Comedy 35, Action & adventure 10759, Documentary 99.
- Rows and hero pass `max_certification` / `max_age` when set; those two filters do not leave rows mode.
- Row cards never fetch ratings until hovered or focused. IMDb dataset credit must show wherever an IMDb dataset score shows.
- Without `IntersectionObserver` (jsdom), rows load immediately.

## Review Focus

- A row whose request fails or returns no titles: empty rows are hidden; failed rows show a retry notice.
- No title in Popular now has a backdrop: the hero is omitted, rows still render.
- Back from a title opened from a row returns to rows mode with that card focused (unique `item` per row).
- Switching Movies/TV in rows mode refetches every row with the new kind.
- "See all" then "Back to browse" returns to rows with filters reset to defaults.

---

### Task 1: Vote floor for score sort (backend)

**Files:** Modify `backend/family_cinema/providers/tmdb.py`; Test `backend/tests/test_catalogue.py`

- [ ] Test `test_discover_score_sort_requires_vote_floor`: GET `/api/catalogue?kind=movie&sort=vote_average.desc` → TMDB params `sort_by == "vote_average.desc"` and `vote_count.gte == "200"`; popularity sort has no `vote_count.gte`.
- [ ] In `search()` discover branch, set `params["vote_count.gte"] = "200"` when sort starts with `vote_average`.
- [ ] `python -m pytest -q tests/test_catalogue.py` passes.

### Task 2: Rows components

**Files:** Create `frontend/src/components/DiscoverRows.tsx`, `frontend/src/components/discover-rows.css`; Modify `frontend/src/components/DiscoverGrid.tsx` (export `RatingScores({ title }: { title: Title })` that renders scores + its own IMDb credit); Test `frontend/src/__tests__/discover-rows.test.tsx`

**Produces:**
- `export type RowPreset = { label: string; sort: string; genres: number[]; fromYear: string }`
- `export function rowPresets(kind: Kind, year: number): RowPreset[]`
- `export default function DiscoverRows(props: { kind: Kind; limits: { certification: string; age: string }; onSeeAll: (preset: RowPreset) => void; preferred?: ReceiverSelection | null })`

- [ ] Tests: rows render "Popular now", "New this year", "Top rated", "Family" headings for movies; each row's catalogue call carries its sort/genre; hero shows the first backdrop title with a Details link and "Add to watchlist" (PUT `watchlist/movie/42`); no `/ratings` call until a card is focused, then scores appear; "See all" on a genre row calls `onSeeAll` with its preset; an empty row is hidden.
- [ ] Implement; run `npx vitest --run src/__tests__/discover-rows.test.tsx`.

### Task 3: Discover switches between rows and grid

**Files:** Modify `frontend/src/pages/Discover.tsx`, `frontend/src/pages/discover.css`; Tests `frontend/src/__tests__/discover.test.tsx`, `discover-cards.test.tsx`, other unit tests that assume the grid on `/`, `frontend/e2e/discover-layout.spec.ts`

- [ ] Browse state gains `seeAll: ""` (label of the row opened) and `filtersOpen: false`.
- [ ] Grid when search text, `seeAll`, or any filter other than certification/age differs from `initial`; else rows. In rows mode the filter toolbar sits behind a "Filters" toggle; grid mode shows it as today plus a "Back to browse" button that resets search, filters and `seeAll`.
- [ ] Update existing tests to enter the grid via "See all" on Popular now where they relied on the grid at load; add a test that search switches to grid and Clear all returns to rows.
- [ ] `npx vitest --run`, `npm run build`, `npm run e2e` pass.
