# Third-party notices

## Frontend

The bundled Latin variable font is Inter, distributed under the SIL Open Font License 1.1. The font matches the Google Fonts Inter v20 Latin file, SHA-256 `3100e775e8616cd2611beecfa23a4263d7037586789b43f035236a2e6fbd4c62`. The build copies the copyright and license notice to `licenses/Inter-OFL.txt`. [Font file](https://fonts.gstatic.com/s/inter/v20/UcC73FwrK3iLTeHuS_nVMrMxCp50SjIa1ZL7.woff2) · [Bundled notice](../family_cinema/frontend/public/licenses/Inter-OFL.txt)

The production build writes the notices for bundled JavaScript dependencies to `licenses/frontend.md` alongside the application. The npm lockfile records the resolved dependency versions and integrity hashes. The Vite and Rolldown notices for the injected browser helpers are included in `licenses/build-helpers.txt`. Refresh this file from the installed packages when upgrading the build tools. [Dependency lockfile](../family_cinema/frontend/package-lock.json) · [Build helper notices](../family_cinema/frontend/public/licenses/build-helpers.txt)

## Backend and image

The backend installs the pinned Python distributions and their package metadata, including upstream license files where provided. The runtime image includes Python and Debian components with their own notices. Inspect the installed distributions’ `.dist-info` directories, the Python standard library license, and `/usr/share/doc` in the exact image being distributed. The Node image is used at build time. [Runtime dependencies](../family_cinema/backend/requirements.lock) · [Image build](../family_cinema/Dockerfile)

## Media and provider data

The two-second demo video contains a synthetic FFmpeg test pattern. The developer-generated provider response fixtures use fictional metadata. FFmpeg is a development tool for generating test media. The app obtains actual catalog metadata and artwork at runtime under the applicable provider terms. [Demo source](../family_cinema/backend/family_cinema/providers/mock_acquisition.py) · [Fixture documentation](../family_cinema/backend/tests/fixtures/README.md)
