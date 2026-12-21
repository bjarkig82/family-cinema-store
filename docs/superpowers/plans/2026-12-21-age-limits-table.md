# Age Limits Table Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the one-account-at-a-time age limit editor in Settings with a table that lists every Home Assistant account and saves each row's limit on its own.

**Architecture:** Frontend only. `AgeLimitSettings.tsx` keeps using `GET settings/age-limits` and `PUT settings/age-limits/{id}`; the single dropdown + `LimitEditor` becomes a table of per-row editors plus an **Add by user ID** field.

**Tech Stack:** React + TypeScript, Vitest + React Testing Library, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-21-age-limits-table-design.md`

## Global Constraints

- No backend, API or migration changes.
- Copy kept from today: "No age limit", ages 0–18, "Save age limit", "Age limit saved.", "Age limit cleared.", region name "Age limits".
- Per-row labels name the account: `Maximum age for <name>`, `Save age limit for <name>`.
- Use the existing `.table-wrap` / `table` styles (`frontend/src/styles.css`).
- No version bump or CHANGELOG entry here; the release commit adds it.

## Review Focus

- Saving one row while another row has an unsaved choice: the other row keeps its choice (rows keyed by account ID, reload must not reset them).
- A save failure shows its error on that row only and leaves other rows usable.
- Two accounts with the same name: labels stay distinct (`<name> · <last 6 of id>`).
- Roster unavailable with no stored limits: table is empty, hint and **Add by user ID** still work.
- Manual ID for an account already in the table: no duplicate row; the existing row is edited.

---

### Task 1: Per-account table in Settings → Age limits

**Files:**
- Modify: `family_cinema/frontend/src/components/AgeLimitSettings.tsx`
- Test: `family_cinema/frontend/src/__tests__/age-limits.test.tsx`
- Modify: `family_cinema/frontend/e2e/profiles.spec.ts`

**Interfaces:**
- Consumes: `GET settings/age-limits` → `{ roster_available: boolean; accounts: { id: string; name: string; age_limit: number | null }[] }`; `PUT settings/age-limits/{id}` with `{ age_limit: number | null }`.
- Produces: `accountLabel(account: Account): string` — `name` when `name === id`, else `` `${name} · ${id.slice(-6)}` `` (used for every row label).

- [ ] **Step 1: Write the failing tests** in `age-limits.test.tsx` (rewrite the first test; keep the non-admin test):
  - `"lists every account with its limit and saves each row on its own"`: roster `[{id: a, name: "Anna", age_limit: 12}, {id: b, name: "Siggi", age_limit: null}, {id: c, name: "Parent", age_limit: null}]`. Assert `getByLabelText("Maximum age for Anna · aaaaaa")` has value `"12"`. Set Siggi to `"7"` and click `Save age limit for Siggi · bbbbbb`; expect PUT body `{age_limit: 7}` to `settings/age-limits/b` and "Age limit saved." inside Siggi's row. Then clear Anna to `""`, save, expect `{age_limit: null}` to `.../a` and "Age limit cleared." in Anna's row.
  - `"lists limited accounts first"`: roster in name order Anna (12), Parent (null), Siggi (5); row names read `["Anna · aaaaaa", "Siggi · bbbbbb", "Parent · cccccc"]`.
  - `"keeps another row's unsaved choice after a save"`: change Parent to `"10"` without saving, save Siggi; after reload Parent's select still shows `"10"`.
  - `"shows a save error on that row only"`: PUT for `b` rejects; error text appears in Siggi's row, Anna's save button stays enabled.
  - `"adds a limit by user ID when the roster is unavailable"`: `{roster_available: false, accounts: []}`; hint text visible; type a 32-char ID into `Home Assistant user ID`; a row with `Maximum age for <id>` appears; save sends PUT to that ID.
  - `"edits the existing row when a pasted ID is already listed"`: pasting `a` adds no second `Maximum age for Anna · aaaaaa` control (count stays 1).
- [ ] **Step 2: Run** `npm run test -- --run src/__tests__/age-limits.test.tsx` in `family_cinema/frontend`. Expected: new tests FAIL.
- [ ] **Step 3: Implement.** Table columns `Account | Maximum age | (save)`; each row is a `LimitRow` component (`key={account.id}`) holding its own `limit`, `busy`, `message`, `error` state, initialised from `account.age_limit` — so reloads don't reset other rows. Sort a copy of `accounts`: `age_limit !== null` first, stable otherwise (API already sorts by name). Below the table: `Home Assistant user ID` input; a valid ID not in `accounts` renders one extra `LimitRow` for `{id, name: id, age_limit: null}`; a listed ID renders nothing extra. Keep the intro paragraph, loading, notice and unavailable-roster hint. Remove the account dropdown and "Enter a user ID" option.
- [ ] **Step 4: Run** the Vitest file again. Expected: PASS. Then `npm run build` (tsc + bundle). Expected: success.
- [ ] **Step 5: Update e2e** `profiles.spec.ts` age-limit test: replace the dropdown steps with `panel.getByLabel(/^Maximum age for Fixture child/).selectOption("12")` and `panel.getByRole("button", { name: /^Save age limit for Fixture child/ }).click()`; rest unchanged. Run `npm run e2e -- profiles` (needs the backend env; per memory, run in Docker if pytest fixture can't import on Windows). Expected: PASS.
- [ ] **Step 6: Commit** `feat(settings): show every account's age limit in one table`.

### Task 2: Operator guide

**Files:**
- Modify: `family_cinema/DOCS.md` (section `## Age limits`)

- [ ] **Step 1:** Rewrite the first paragraph: administrators open **Settings → Age limits**, which lists every Home Assistant account with its current maximum age; choose an age on the account's row and select **Save age limit**. Each account has its own limit. If the list is unavailable, paste the user ID from **Home Assistant Settings → People → Users** into **Home Assistant user ID**. Keep "set the limit before the first visit" and "separate sign-ins for different limits".
- [ ] **Step 2: Commit** `docs: describe the age limits table`.
