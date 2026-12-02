# MOIZ DOWNLOAD MANAGER V1.2

Windows desktop download manager built with Python, PySide6 and Requests.

## V1.2 additions
- Clipboard URL detection (fills the URL field; user confirms before starting).
- Chrome/Edge Manifest V3 extension for direct download handoff and context-menu sending.
- YouTube watch-page button and yt-dlp handoff for videos the user is authorized to download.
- Custom `mdm://` URL protocol integration for browser-to-desktop communication.
- Branded crimson app icon, startup splash screen, and persistent compact download showbar.
- Existing V1.1 HTTP range engine, queue, categories, speed limits, pause/resume and retries retained.

## Setup (Windows 10/11)
1. Install Python 3.11+ and ensure `py` is on PATH.
2. Extract this ZIP to a normal writable folder.
3. Run `run_mdm.bat`; it creates a venv and installs dependencies.
4. Install FFmpeg and add it to PATH for best YouTube audio/video merging support.
5. For browser integration, keep the extracted project in a stable folder and run `install_protocol.bat`. The PowerShell helper registers that exact `run_mdm.bat` path for the current Windows user.
6. In Chrome/Edge open Extensions, enable Developer mode, choose **Load unpacked**, and select the `browser_extension` folder.

## YouTube support and limits
MDM delegates YouTube URL handling to `yt-dlp`. It supports publicly accessible videos where downloading is permitted and technically available. It does not bypass DRM, paywalls, private access controls, or age/account restrictions. Respect copyright and the platform's terms. YouTube site changes can temporarily break extraction; update yt-dlp with `py -m pip install -U yt-dlp`.

## Browser extension behavior
- The extension adds a button on YouTube watch pages.
- Toolbar action and context menus can send the current page/link to MDM.
- Direct browser downloads are intercepted and handed to MDM. If MDM is not installed or the protocol is not registered, the browser may show a protocol prompt or the transfer may remain cancelled; test with a safe direct test file first.
- Clipboard detection only populates the input field. It does not silently start downloads.

## Run and build
- Run: `run_mdm.bat`
- Build folder: `build_windows.bat` (PyInstaller output in `dist`).
- Register browser protocol: `install_protocol.bat` (registers the current project folder; keep it in place afterwards).

## Known limitations
- GUI startup and rendering require Windows with PySide6; this Linux build environment does not have PySide6 installed, so GUI visual verification was not possible here.
- The extension's download interception depends on Chrome/Edge permissions and custom-protocol confirmation. Browser vendors may restrict interception for some schemes.
- YouTube downloads run as an external yt-dlp process, not as entries in the HTTP engine's SQLite task table; pause/resume/retry controls for yt-dlp are not yet integrated.
- YouTube percentage/speed parsing depends on yt-dlp console output and may vary by version.
