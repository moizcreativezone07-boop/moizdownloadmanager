# V1.1 Verification Report

**Run date:** 2026-11-30  
**Environment:** Linux build/test container, Python 3.13.5, Requests 2.32.5, pytest 9.0.2.

## Results

- `python -m compileall -q .` — passed.
- `python -m pytest -q` — **7 passed**.

## Practical local-server tests

1. Multi-connection download: exact output bytes and SHA-256 matched a generated 2 MiB+ payload; multiple range requests were observed.
2. No-range server: the server ignored Range; MDM completed via single-stream fallback and the output matched the source bytes.
3. Pause/resume: a throttled local range server was paused mid-transfer, resumed, and the final 5 MiB file matched byte-for-byte.
4. Queue: with one simultaneous-download slot, the second job remained queued while the first ran; both subsequently completed.
5. Retry: a local endpoint returned HTTP 503 once and then succeeded; automatic retry completed the file.
6. Rate limits: per-download and global caps delayed the local test transfer as expected.
7. Database migration: an old V1.0-shaped SQLite table was opened and migrated in place; new columns were present and the original row remained available.

## Not verified in this environment

- PySide6 is not installed in this Linux test container, so the desktop GUI was syntax-compiled but not launched interactively here.
- A native Windows EXE/installer was not built or run. Build it on the user's Windows machine using `build_windows.bat`.
- Real-world servers vary in their Range, throttling, authentication and redirect behavior; the tests validate local controlled servers, not every host.
