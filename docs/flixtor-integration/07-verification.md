# Final Family Cinema verification

> **Later change:** a subsequent release adds opt-in authenticated title-page lookup. When an enabled Flixtor account is saved, the backend signs in with it, searches by TMDB's IMDb ID and returns only a validated flixtor.vip watch page. The report below describes the earlier browser-only verification baseline; its statements that automated matching and sign-in are unsupported no longer describe the current title-link behavior.

**Reviewed:** branch flixtor, base 578ba43, plus the targeted browser-fixture fix. No provider account, live Home Assistant instance, or physical TV was used. Prior docs present: 00-codebase, 01-provider-capabilities, 02-credentials and 06-casting. Phases 03–05 have no separate committed documents on this branch; their behavior was checked against source and tests.

| Item | Result | Evidence or limitation |
| --- | --- | --- |
| Settings and credential persistence | Verified, local | Save, reload, disable and delete tested through Ingress; SQLite restart coverage. |
| Flixtor password encryption at rest | Verified, local | AES-256-GCM ciphertext with a fresh nonce and account-bound associated data; password is write-only. Other provider API keys follow separate private SQLite storage. |
| Encryption key management | Verified, local | Installation-generated separate key and failure handling for missing or invalid material; no hosted vault or automatic rotation. Cold-backup restore still needs acceptance. |
| API response safety | Verified with fixtures | Tests cover validation redaction, admin-only writes, safe failure messages and responses that omit secret material. |
| Authentication and connection testing | Partial, by design | Supported provider and demo tests use fixtures. Flixtor has no supported external authentication or Test connection action and stays unverified. |
| Title availability and matching | Supported providers only | Region and exact episode scope are covered; stale or ambiguous results do not imply title/episode availability. No automated Flixtor matching. |
| Cache expiration and refresh | Supported providers only | Configured TTL, manual refresh, coalescing, throttling and stale/error behavior covered. No Flixtor cache. |
| Streaming provider rendering | Verified with fixtures | Current regional offers, separate offer types, app launch eligibility and safe website handoff. |
| TV discovery and selection | Verified with fixtures | Registry identity, state, preferred device, unavailable and stale selections. Real discovery remains manual. |
| Casting and playback controls | Simulated only | Managed media capability checks, including volume, and launch-request status. Disconnect controls does not stop the TV. Direct Flixtor casting unsupported. |
| Error handling | Verified with fixtures | Invalid credentials, timeouts, unsupported controls and lost state are covered without false success. |
| Mobile responsiveness | Verified in browser fixtures | Six-view navigation tested at desktop, tablet and phone viewport sizes; real phones and HA theme remain manual. |
| Existing Family Cinema functionality | Automated suites passed | Watchlist, library, imports, ratings, settings and state-transfer suites rerun. |
| Home Assistant app build/deploy | Partial | Manifest, fresh schema and production dependencies verified. The production Docker image built successfully and was inspected as linux/amd64. No deployment, upgrade or rollback run. |
| Secrets in files, logs and fixtures | Bounded check passed | No known key/token patterns detected in tracked text including fixtures, or the fresh verification logs. Fixture credentials are synthetic. Private settings, unrelated logs and Git history were not searched. Pattern checks are not proof of absence. |

## Verification results

- Linux Python 3.12: 434 backend tests passed; one existing Starlette deprecation warning. Alembic upgrade on a fresh database and schema drift check passed.
- Windows and isolated Linux: 147 frontend unit tests passed; production Vite build passed. The isolated Linux environment used Node 24; GitHub CI on Node 22 also passed the unit tests and production build at the review base.
- Isolated Linux Chromium 158: all 23 Playwright tests passed with the fix. Used a temporary runner configuration pointing to a packaged Chromium binary because Playwright's normal browser download was unavailable in this environment. No test config or dependency change is needed in the project.
- Linux production requirements installed into a separate environment, pip dependency check passed, and the production ASGI entry point imported successfully. This does not prove Supervisor image installation.
- [GitHub run before the fix](https://github.com/bjarkig82/family-cinema-store/actions/runs/48853217441): backend, schema, frontend and web build passed; three browser viewport cases failed on the unmocked settings/flixtor request, so it skipped the image build. The regression is in the browser fixture, not the live settings endpoint.

## Changed files

- family_cinema/frontend/e2e/views.spec.ts: added the redacted, disabled settings/flixtor fixture for the viewport tests while retaining the fail-on-unmocked-path guard.
- README.md and family_cinema/DOCS.md: clarified setup, credential handling, supported playback, limitations, and troubleshooting.
- docs/flixtor-integration/07-verification.md: final evidence and acceptance checklist.

## Remaining manual acceptance

1. Build or install on a lab amd64 Home Assistant OS host with Supervisor 2026.10.2 or newer. Verify admin Ingress access, direct/non-admin denial, restart, encrypted cold backup and restore/rollback. Do not use the live household installation for the first install.
2. Check supported TMDB/provider credentials and regional availability with accounts you control. For Flixtor, confirm local save/delete and the browser handoff only. Do not interpret saved credentials or link navigation as a connection.
3. Play an owned test clip on a physical Cast receiver and confirm selection, playback state, pause/resume, volume, seek, stop, and local disconnect semantics where supported. Check an Android TV app launch separately; inspect the actual TV before claiming playback.
4. Confirm a real phone in nested Home Assistant Ingress can use the Watch panel, selectors and provider bookmark controls. Capture failures without credentials or session links.
