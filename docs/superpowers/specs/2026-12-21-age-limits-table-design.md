# Age limits table in Settings

## Intent

Administrators want to set different age limits for several Home Assistant
accounts. Limits are already stored and applied per account, but
**Settings → Age limits** edits one account at a time through a dropdown and
shows no overview, so it reads as a single limit.

## Goals

- Show every Home Assistant account with its current age limit at a glance.
- Set or clear each account's limit from its own row, without picking it first.
- Keep **Enter a user ID** for when Home Assistant can't list accounts.

## Non-goals

- Several profiles inside one Home Assistant sign-in.
- Any change to how limits are enforced, the API, or the database.

## Approaches

1. **Table with a row per account (chosen).** Each row has its own
   **Maximum age** select and **Save** button, with the save message on that
   row. Accounts with a limit are listed first. Frontend only.
2. Keep the dropdown and add a summary list above it. Less change, but you still
   pick, then edit, one account at a time.
3. A single form with one select per account and one Save for all. Fewer clicks,
   but one failure blocks every change and needs a bulk endpoint.

## Design

- `AgeLimitSettings` renders a table: account name (with the last six
  characters of the ID when a name is known), a **Maximum age** select
  (**No age limit**, 0–18) and **Save age limit**.
- Each row saves via the existing `PUT settings/age-limits/{id}`, disables only
  that row while saving, shows "Age limit saved." or "Age limit cleared." on
  that row and reloads the list.
- Sort: accounts with a limit first, then by name, as the API already sorts by
  name.
- Below the table, an **Add by user ID** field. A valid 32-character ID shows an
  editor row; if that account is already listed, it edits that row's value.
- Each control has an accessible label that names the account, for example
  "Maximum age for Anna".

## Left to the builder

Layout and styling within existing panel and table styles.
