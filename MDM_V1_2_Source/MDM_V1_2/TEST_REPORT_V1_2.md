# MDM V1.2 Test Report

## Passed
- Python syntax compilation: `main.py`, `mdm/engine.py`.
- Existing V1.1 engine test suite: **7 passed** (`pytest -q tests`).
- Chrome extension manifest JSON parses and declares Manifest V3.
- JavaScript syntax checked with Node.js when available (see build log/environment).
- Windows ICO header/resource validated.
- `mdm://` URL query round-trip validated for a YouTube watch URL.
- Extension contains direct-download event capture and YouTube watch-page button injection hooks.

## Not verified in this environment
- PySide6 is not installed in this Linux task environment, so the desktop GUI, splash screen, icon rendering, clipboard signal and showbar could not be launched interactively.
- No Windows host is available to verify `.reg` protocol registration, Chrome/Edge extension prompts, EXE packaging or installer behavior.
- yt-dlp/FFmpeg are external runtime dependencies; a real YouTube transfer was not run. Only use this on videos you are authorized to download. DRM/access controls are not bypassed.
- yt-dlp jobs are separate QProcess jobs and do not yet share the HTTP engine's queue, pause/resume, retry, category history or per-download limit controls.

## V1.2 scope
- Clipboard URL detection fills the input field; it deliberately requires the user to click Add Download.
- Browser extension captures direct downloads and hands them to MDM via the custom `mdm://` protocol. The browser may prompt for protocol launch permission.
- YouTube watch-page action delegates to yt-dlp; it is not a native YouTube extractor.
