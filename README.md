# Family Cinema

Family Cinema is an experimental amd64 Home Assistant OS app for browsing movies and series, checking regional availability, and managing a household watchlist and local media library. Administrators can import authorized video files or try the bundled demo. Cast playback requires a compatible receiver with access to Home Assistant. The automated tests use a simulated receiver.

## Run the development checks

Use Python 3.12 and Node 22. From the repository root, the following commands install the locked dependencies, test the backend and migrations, compile the frontend and run Chromium against a local fixture.

```sh
cd family_cinema/backend
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-test.lock
python -m pytest -q
cd ../frontend
npm ci
npm run test -- --run
npm run build
npx playwright install chromium
npm run e2e
```

On a Linux CI runner, use `npx playwright install --with-deps chromium`. The browser fixture uses temporary databases and a nested Ingress prefix. To explore the built app on loopback, run `python tests/ingress_fixture.py` from the backend with the virtual environment active and open [the local fixture](http://127.0.0.1:8177/api/hassio_ingress/fake-session/). Use synthetic inputs in this development server. The production entry point reads `FLIXTOR_URL`, `FLIXTOR_EMAIL` and `FLIXTOR_PASSWORD` from the process environment when no Home Assistant account is saved. Export them from a private `.env` for local testing and never commit that file.

From the repository root, build the declared architecture with `docker build --platform linux/amd64 -t family-cinema:dev family_cinema`. The CI workflow runs these checks and builds the image on pushes and pull requests.

## Installation

Family Cinema requires Home Assistant Supervisor 2026.10.2 or newer for admin-only Ingress. The operator guide covers local installation, repository installation after publication, provider credentials, media storage, backups and updates. [Operator guide](family_cinema/DOCS.md)

## Flixtor status

When a Flixtor account is enabled in Settings, the backend signs in to search by the title's IMDb ID from TMDB and fills the exact title-page link; credentials never reach the browser. A movie-only **experimental direct Cast** prototype can also request a compatible provider HLS stream on a registered Chromecast without leaving Home Assistant. It returns requested rather than verified playback, has no remote progress/controls, and remains unverified with a live account and physical receiver. Episodes and unsupported/encrypted/ambiguous sources stay on Flixtor's own player. See [configuration, exposure limits and troubleshooting](family_cinema/DOCS.md) and the [prototype evidence and acceptance checklist](docs/flixtor-integration/08-direct-cast-prototype.md).

## Third-party notices

The frontend build includes license notices for its JavaScript dependencies and the bundled Inter font. The source and image use components with their own licenses. [Third-party notices](docs/third-party-notices.md)
