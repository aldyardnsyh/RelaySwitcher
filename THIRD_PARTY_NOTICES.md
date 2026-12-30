# Third-Party Notices

RelaySwitcher is developed and published by **PogungSoftwareHouseTeam (PSHT)** under the MIT License (see [LICENSE](LICENSE)).

Official Windows installer and portable archive releases may bundle or use the third-party components listed below. Each component remains subject to its own license terms.

## Bundled Runtime Binary

### Cloudflare `cloudflared`
- **Project**: https://github.com/cloudflare/cloudflared
- **License**: Apache License, Version 2.0 (https://www.apache.org/licenses/LICENSE-2.0)
- **Usage**: Official unmodified `cloudflared-windows-amd64.exe` staged at build time into `bin/cloudflared.exe` to provide local Cloudflare Quick Tunnel support without requiring a separate CLI install. No binary blob is stored in this source repository.

## Key Python & Runtime Dependencies

- **Python** (PSF License Agreement): https://www.python.org/
- **PyInstaller** (GPLv2 with bootloader exception permitting commercial and closed-source distribution of bundled programs): https://pyinstaller.org/
- **Model Context Protocol Python SDK (`mcp`)** (MIT License): https://github.com/modelcontextprotocol/python-sdk
- **Starlette** (BSD-3-Clause License): https://github.com/encode/starlette
- **Uvicorn** (BSD-3-Clause License): https://github.com/encode/uvicorn
- **pywebview** (BSD-3-Clause License): https://github.com/r0x0r/pywebview
- **Microsoft Edge WebView2 Loader** (Microsoft WebView2 Runtime redistributable terms): https://developer.microsoft.com/en-us/microsoft-edge/webview2/
- **Pillow** (HPND / MIT-CMU License): https://github.com/python-pillow/Pillow
- **pystray** (LGPL-3.0-or-later): https://github.com/moses-palmer/pystray
- **httpx** (BSD-3-Clause License): https://github.com/encode/httpx
- **websockets** (BSD-3-Clause License): https://github.com/python-websockets/websockets

## Self-Hosted Fonts

- **Plus Jakarta Sans** (SIL Open Font License 1.1): https://github.com/tokotype/PlusJakartaSans
- **IBM Plex Mono** (SIL Open Font License 1.1): https://github.com/IBM/plex
