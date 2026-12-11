# Repository Guidelines

## Project Structure

Family Cinema is an amd64 Home Assistant OS app. `repository.yaml` registers the app repository. `family_cinema/` contains the app manifest (`config.yaml`), Dockerfile, changelog, and operator guide (`DOCS.md`). The FastAPI backend lives in `family_cinema/backend/family_cinema/`, with API routes in `api/`, provider adapters in `providers/`, and database migrations in `backend/alembic/`. The React and TypeScript frontend lives in `family_cinema/frontend/src/`, with views in `pages/`, shared components in `components/`, and bundled assets in `assets/`. Static license notices live in `frontend/public/licenses/`.

## Build, Test, and Run Locally

Use Python 3.12 and Node.js 22.

- In `family_cinema/backend/`, create and activate a virtual environment, run `python -m pip install -r requirements-test.lock`, then run `python -m pytest -q`.
- In `family_cinema/frontend/`, run `npm ci`, `npm run test -- --run`, and `npm run build` to install locked dependencies, run unit tests, and type-check and bundle the app.
- After building the frontend, run `npx playwright install chromium` and `npm run e2e` from the frontend directory with the backend environment active. To run the app manually, start `python tests/ingress_fixture.py` from the backend and open `http://127.0.0.1:8177/api/hassio_ingress/fake-session/`.
- From the repository root, run `docker build --platform linux/amd64 -t family-cinema:dev family_cinema` to build the app image.

## Coding Style

Use four spaces and `snake_case` for Python modules and functions. Use two spaces in TypeScript, `PascalCase` for React components, and `camelCase` for hooks and functions. Match nearby formatting. The frontend build runs `tsc --noEmit`.

## Testing

Put pytest cases in `backend/tests/test_*.py`, Vitest and React Testing Library cases in `frontend/src/__tests__/*.test.ts(x)`, and Playwright flows in `frontend/e2e/*.spec.ts`. Cover changed behavior with synthetic data. Use the browser fixture for Ingress and simulated receiver flows. CI also verifies fresh Alembic migrations and schema consistency. CI sets no numeric coverage threshold.

## Commits and Pull Requests

Follow recent scoped commit subjects such as `fix(playback): handle a missing receiver`. Summarize behavior changes and checks run in the PR, link relevant issues, and include screenshots for visible changes. Call out migration or Home Assistant setup changes that reviewers need to verify.
