# Family Cinema

Family Cinema is an experimental Home Assistant OS app for browsing movies and series, checking regional availability, and managing a household watchlist and local media library on 64-bit Intel, AMD and ARM systems. Administrators can import authorized video files or try the bundled demo. Cast playback requires a compatible receiver with access to Home Assistant. The automated tests use a simulated receiver.

## Install Family Cinema

You’ll need **Home Assistant OS** on a **64-bit Intel or AMD system (`amd64`)** or a **64-bit ARM system (`aarch64`)** such as a Raspberry Pi 4 or 5, **Supervisor 2026.11.0 or newer**, and a Home Assistant administrator account. You can check your architecture and Supervisor version under **Settings → System → Repairs → ⋮ → System information**.

1. Use the quick link to open Home Assistant and confirm **Add**. [Add Family Cinema to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fbjarkig82%2Ffamily-cinema-store)

   To add it manually, go to **Settings → Apps → Install app → ⋮ → Repositories**, paste `https://github.com/bjarkig82/family-cinema-store`, and select **Add**.
2. In the app store, select **Family Cinema**, then **Install**. The first installation can take a few minutes while Home Assistant builds the app, and longer on a Raspberry Pi.
3. Once it’s installed, select **Start**, then **Open Web UI**. Turn on **Show in sidebar** if you want a shortcut and **Start on boot** if you want the app to start with Home Assistant.

### Try it out

1. Create or sign in to your own The Movie Database (TMDB) account. Request API access in your account settings and copy the **API Read Access Token**. [TMDB API settings](https://www.themoviedb.org/settings/api)
2. In Family Cinema, open **Settings → TMDB**, paste the token, select **Add key**, then **Test connection**.
3. In **Appearance & discovery**, set **Availability region** to your two-letter country code (for example, `IS`, `GB`, or `US`) and select **Save settings**. New installations default to Iceland (`IS`).
4. Open **Discover**, search for a movie or series, and use **Add to Watchlist** or **Check availability** on its details page. You can do this from your browser before setting up a TV.

To try Cast playback, follow the included demo walkthrough with a compatible receiver connected through Home Assistant’s Google Cast integration. For more help with TV setup, optional providers, updates, and storage, see the operator guide. [Demo walkthrough](family_cinema/DOCS.md#demo-provider-workflow) · [Operator guide](family_cinema/DOCS.md)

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

From the repository root, build an image with `docker build --platform linux/amd64 -t family-cinema:dev family_cinema`, or use `--platform linux/arm64` for `aarch64`. The CI workflow runs these checks and builds both images on pushes and pull requests.

## Flixtor status

With an enabled Flixtor account, **Watch on TV** includes Flixtor when the backend finds a matching movie or series by IMDb ID. The title link opens in the browser. For a selected episode, it opens the series page. Credentials stay in the backend. See the [operator guide](family_cinema/DOCS.md) for setup.

## Third-party notices

The frontend build includes license notices for its JavaScript dependencies and the bundled Inter font. The source and image use components with their own licenses. [Third-party notices](docs/third-party-notices.md)
