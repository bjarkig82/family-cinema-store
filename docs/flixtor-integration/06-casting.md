# Phase 7: TV selection and authorized casting

> **Later change:** a separate movie-only experimental remote-HLS prototype now exists. It uses backend-resolved provider URLs, returns requested rather than verified playback, and does not create managed sessions or progress. See [Direct Cast prototype](08-direct-cast-prototype.md). The managed local-file and provider-handoff behavior below remains the baseline for those paths.

## Architecture and protocols

- The existing Watch panel and managed-library player use the same provider-independent receiver selector. It renders the name, platform context when available, current state, and saved household preference; it will not offer cached receivers after a discovery error or let an offline device be selected. Selecting a device never starts playback.
- Managed MP4/WebM uses the existing Home Assistant Google Cast path. The backend verifies the local file and exact receiver identity before sending the managed media reference. Playback state is based on matching Home Assistant events, not successful HTTP responses. The session remains protected when playback continuity is unknown.
- Streaming selections use the existing provider allowlist, current regional offers, and Home Assistant Android TV Remote app/title launch behind administrator authorization. A title launch is available only for the supported saved Netflix title link; other supported targets open the provider app. A response of requested does not confirm launch completion, account access, title match, or playback. For Google Cast targets without an approved app launch, select the receiver again in the provider's own Cast UI.
- Flixtor is a normal browser handoff only. Phase 2 did not establish an authorized external playback contract. Any browser or native Cast option must be initiated in the provider's own player, if it offers one. Family Cinema never acquires provider media or credentials, tries to verify a Flixtor login, or sends provider credentials to any receiver.

## API contracts

| Endpoint | Contract |
| --- | --- |
| GET /api/receivers | Registry-backed managed Cast receivers: entity ID, stable registry ID, friendly name, state and feature bits. |
| GET /api/streaming/receivers | Admin-only registered TV/Cast choices, including platform and whether the TV can currently launch directly. |
| POST /api/streaming/launch | Existing admin-only, server-validated title/app launch with a provider selection and exact receiver/registry pair. No client-supplied playback URL or service. Returns requested, not playing. |
| POST /api/playback/start; POST /api/playback/jobs/{id}/start | Existing managed-media start with exact receiver identity; returns a tracked session. |
| GET /api/playback; GET /api/playback/{id} | Session status, active protection pin, receiver IDs and last verified position/duration when known. |
| POST /api/playback/{id}/control | Existing pause, play (resume a paused session), stop, seek (position in seconds); adds volume with volume_level between 0 and 1 inclusive. Fields not applicable to the action are rejected. |

Home Assistant's volume_set action uses a normalized volume level. See the [Home Assistant Media Player integration](https://www.home-assistant.io/integrations/media_player/).

## State and errors

The UI polls for state rather than treating a request as proof. The last observation is labeled when polling fails, and stale state cannot dispatch commands. Managed controls are constrained by the receiver feature bits and session state; volume additionally requires the verified registry and media identity. Home Assistant is rechecked at dispatch. A lost/uncertain command response does not imply success; check the TV before retrying.

Disconnect controls only detaches the controls in that browser view, without sending a device command or releasing the session's storage protection. Reconnect controls restores the view. Use Stop, when supported, to request that the managed playback end. Use the provider's player or TV remote to stop/disconnect an externally managed cast. Family Cinema does not expose transport controls for an external provider launch that it cannot verify and own.

## Physical-device smoke check (not performed by this run)

1. In a test Home Assistant instance, register one Google Cast video receiver and, if available, an Android TV Remote TV. Open Family Cinema's Watch panel and check that both selection flows show accurate names and availability. Save a preferred receiver and reopen the panel.
2. Play a short local clip you own on the Cast receiver. Confirm physical playback before interpreting the UI status. Test Pause, Play/resume, Seek, Volume, and Stop only when the receiver reports support. Disconnect controls and confirm that the TV does not stop.
3. Disconnect the receiver or leave the managed media on the TV and confirm Family Cinema does not claim continued playback or keep stale controls enabled.
4. For a configured streaming service, explicitly request a supported title/app launch. Confirm any resulting behavior on the TV manually. For a provider browser handoff, use the website's own supported controls; there should be no in-app playback confirmation.

## Changed files and verification

- Backend: api/watchlist.py restores watchlist reads and removes the redundant receiver route. api/playback.py, playback.py, models.py and ha.py add managed-session volume and identity handling. tests/test_ha.py covers limits, capability and receiver/media matching with a mocked receiver.
- Frontend: CastSelector, ReceiverPicker, StreamingChoices, AvailabilityPanel, ProviderWebsite and TitleDetails share selection and clarify playback ownership. types.ts reflects receiver registry identity. useResource removes the unused Phase 6 test hook. The Cast selector/control tests use mocks; details tests retain coverage.
- Windows: npm run test -- --run: 147 passed. npm run build: passed. Python byte-compilation passed; native Windows pytest cannot import the project's Linux-only storage implementation. Isolated Linux copy of the exact backend diff: python -m pytest -q, 434 passed (one existing Starlette deprecation warning). No physical receiver or real provider was contacted.
- Prior phase documents 03-availability.md, 04-provider-ui.md and 05-tv-discovery.md were not present in the starting checkout; the implementation used the available Phase 2 capability notes and existing code. Those missing documents were not reconstructed as evidence.
