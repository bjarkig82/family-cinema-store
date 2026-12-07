# Authorized test fixtures

Provider responses are synthetic JSON with fictional identities and scores. They are not evidence of availability or examples of real license entitlements. Never include provider credentials, user sessions, private recordings, captured media URLs, third-party datasets or copyrighted films in this repository.

For storage/acquisition unit tests, generate deterministic bytes directly in pytest's `tmp_path` and use a controlled mock transport that returns only those bytes; exercising interrupted or incomplete data must not require network access. Byte fixtures are not playable media.

For playable-media validation, generate an original 30-second test pattern with an installed FFmpeg that has `libx264` and the AAC encoder. Run in a temporary directory **outside** the repository:

```bash
ffmpeg -f lavfi -i 'testsrc2=size=640x360:rate=25' \
  -f lavfi -i 'sine=frequency=440:sample_rate=48000' \
  -t 30 -c:v libx264 -pix_fmt yuv420p -c:a aac \
  -movflags +faststart family-cinema-fixture.mp4
ffprobe -v error -show_format -show_streams family-cinema-fixture.mp4
```

This creates a synthetic color pattern and tone with no external media source. The proposed target is MP4 with H.264 video and AAC audio; device compatibility must still be tested. Alternatively use a household-owned recording with explicit authorization to store, copy and cast, kept outside Git. Use the Downloads import form on the test HA OS app to register the video and its exact movie or episode and verify playback, pause, partial progress, completion and supported fallback on the actual Chromecast. Do not publish media files or expose them on an unrestricted public server.

FFmpeg is optional for fixture generation on a developer machine; it is not a required runtime dependency. The unit suite must not depend on network access or FFmpeg being available.
