# Flixtor account settings

Phase 3 adds local account settings for the Home Assistant administrator. The [provider investigation](01-provider-capabilities.md) identified interactive browser sign-in. A supported authentication interface for Family Cinema remains unconfirmed. Settings therefore show `unverified` for an enabled account and `disabled` otherwise. The last successful connection stays empty until a supported integration records a successful connection. There is no Test Connection action in this phase. Title availability and casting are outside its scope.

## Changed files

| Files | Purpose |
| --- | --- |
| [flixtor_account.py](../../family_cinema/backend/family_cinema/flixtor_account.py) | Account model, validation, encryption, transaction operations, and backend credential reader |
| [api/flixtor_settings.py](../../family_cinema/backend/family_cinema/api/flixtor_settings.py) and [main.py](../../family_cinema/backend/family_cinema/main.py) | Settings routes, Supervisor administrator check, and sanitized responses |
| [0013_flixtor_account.py](../../family_cinema/backend/alembic/versions/0013_flixtor_account.py) and [alembic/env.py](../../family_cinema/backend/alembic/env.py) | Additive SQLite migration and ORM registration |
| [state_transfer.py](../../family_cinema/backend/family_cinema/state_transfer.py) | Allow household transfers on the new SQLite revision while keeping Flixtor account data local |
| [pyproject.toml](../../family_cinema/backend/pyproject.toml), [requirements.lock](../../family_cinema/backend/requirements.lock), and [requirements-test.lock](../../family_cinema/backend/requirements-test.lock) | Pin `cryptography` and `email-validator` with their dependencies |
| [.gitignore](../../.gitignore) | Exclude the key file and temporary key files |
| [FlixtorSettings.tsx](../../family_cinema/frontend/src/components/FlixtorSettings.tsx), [Settings.tsx](../../family_cinema/frontend/src/pages/Settings.tsx), [ProviderConnections.tsx](../../family_cinema/frontend/src/components/ProviderConnections.tsx), and [api/client.ts](../../family_cinema/frontend/src/api/client.ts) | Account panel, Settings placement, replacement of obsolete account copy, and sanitized client errors |
| [test_flixtor_settings.py](../../family_cinema/backend/tests/test_flixtor_settings.py), [flixtor-settings.test.tsx](../../family_cinema/frontend/src/__tests__/flixtor-settings.test.tsx), [fixture.tsx](../../family_cinema/frontend/src/__tests__/fixture.tsx), and [flixtor-settings.spec.ts](../../family_cinema/frontend/e2e/flixtor-settings.spec.ts) | Synthetic backend, frontend, and simulated Ingress coverage |

## Database schema

Alembic revision `0013_flixtor_account` follows `0012_media_references`. It adds an initially empty `flixtor_account` table. Existing database rows require no conversion or backfill. Downgrade refuses to drop a saved account. Remove the account explicitly before downgrading.

| Column | Purpose |
| --- | --- |
| `id` | Integer primary key constrained to `1`. An absent row represents no account. |
| `enabled` | Required Boolean. A disabled account may retain its credentials. |
| `email` | Required, normalized address stored as ordinary text. |
| `password_ciphertext` | Required binary value containing a 12-byte nonce followed by AES-256-GCM ciphertext and its authentication tag. |
| `last_successful_connection_at` | Nullable UTC datetime. New and replaced credentials start with `NULL`. |

Account updates and removals use SQLite write transactions. An email change with a blank password re-encrypts the saved password for the new address. Disabling and re-enabling with the same credentials preserves the ciphertext and any historical timestamp. Removal deletes the account row and disables the integration. Older backups retain the state they captured.

## API contracts

All three methods use `/api/settings/flixtor` under the current Ingress session. The response contains `enabled`, `email`, `password_saved`, `status`, `last_successful_connection_at`, and `can_manage`. The response includes no password or ciphertext and uses `Cache-Control: no-store`.

| Method | Contract |
| --- | --- |
| `GET` | Return the saved account view. A request without administrator context receives the default disabled view and `can_manage: false`, with no account details. Production accepts requests only from Supervisor Ingress. |
| `PUT` | Send `enabled` as a JSON Boolean, `email` as a valid address or `null`, and optionally `password` as a string up to 1,024 characters. The initial save requires a complete pair. `null` email is valid for an empty, disabled configuration. An omitted or exactly empty password keeps a saved password. Other password characters, including leading and trailing spaces, are preserved. Use `DELETE` to clear a saved pair. |
| `DELETE` | Remove credentials and return the default disabled view. Repeated requests return the same view. |

Writes require a Supervisor administrator context and `X-Family-Cinema-Flixtor: 1`. Invalid input returns `422`, unauthorized writes return `403`, and storage, key, or authentication-tag failures on operations that need those resources return `503`. Validation errors omit submitted values. The frontend uses fixed error copy and clears the password field when submitting. General settings and state-transfer exports omit Flixtor credentials.

## Encryption key management

The app generates a random 32-byte key at the first credential save. Production stores it in `/data/flixtor.key`, alongside and separate from `/data/family_cinema.sqlite3`. The Linux key file is created with mode `0600`, flushed, and published atomically before the database commit. It persists across restarts and stays in place after account removal. Encryption uses a fresh nonce per write and authenticates the normalized email and a versioned Flixtor context as associated data. See the [AES-GCM API documentation](https://cryptography.io/en/stable/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.AESGCM).

Protect the database and key together in an encrypted, access-restricted Home Assistant backup. Anyone who has both files can decrypt the password. To recover an existing account, restore the key that matches the database. A missing key is never regenerated over an existing account. If the matching key is lost, remove the account and enter the credentials again. If the key file itself is malformed, also move it out of the app's data directory while the app is stopped before saving again. Automatic key rotation is unsupported.

## Backend access for later phases

Use `load_flixtor_credentials(session, settings.data_dir)` from `family_cinema.flixtor_account` in trusted backend code. The function returns `None` for a missing or disabled account, or `(email, SecretStr)` for an enabled account. It raises `FlixtorCredentialError` when the key or ciphertext cannot be used. Handle that error as a local credential failure. Use public settings for status displays. They inspect stored metadata without decrypting the password.

Call `get_secret_value()` only where a future supported authentication interface requires the password. Keep the value out of logs, URLs, browser state, API models, transfers, and caches. Resolve the provider origin and authentication contract before making any outbound request with a saved account. Future checks should bind their results to the current credential identity so a delayed response cannot verify replaced or removed credentials.

## Verification

- Full backend suite on Ubuntu with Python 3.12 and the locked dependencies. **433 passed.**
- Fresh SQLite `alembic upgrade head`, `current`, and `check`. The database reached `0013_flixtor_account` and Alembic detected no schema drift. The backend suite also verified an upgrade from `0012_media_references` with saved settings and the downgrade guard.
- Full frontend unit suite on Node 22. **138 passed.** TypeScript checking and the Vite production build passed.
- Chromium through the simulated Home Assistant Ingress. **2 passed** for `flixtor-settings.spec.ts` and the existing `provider.spec.ts`.
- `git diff --check` passed.

## Remaining limitations

Saving an account confirms local storage. Provider sign-in, VIP entitlement, and the requested `.vip` origin's authorization for credential use remain unverified. Losing the matching key makes the stored password unrecoverable. Logical removal applies to the live database, while older snapshots can still contain the encrypted record.
