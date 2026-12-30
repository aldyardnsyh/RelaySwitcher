# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for RelaySwitcher (Windows onedir build)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ICON_PATH = ROOT / "assets" / "relay-navy.ico"

datas = [
    (str(ROOT / "ui"), "ui"),
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "hooks"), "hooks"),
    (str(ROOT / "pyproject.toml"), "."),
]

# Include package data needed by pywebview, pystray, and mcp runtime.
for pkg in ("webview", "mcp", "certifi"):
    try:
        datas += collect_data_files(pkg)
    except Exception:
        pass

hiddenimports = [
    "agy_capabilities",
    "agy_dispatcher",
    "cloudflared_manager",
    "context_envelope",
    "gemini_quota",
    "hub_core",
    "kanban_store",
    "opencode_dispatcher",
    "roles_registry",
    "skill_catalog",
    "update_checker",
    "workspace_fs",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "pystray._win32",
    "PIL._tkinter_finder",
]

for pkg in ("mcp", "starlette", "uvicorn", "webview"):
    try:
        hiddenimports += collect_submodules(pkg)
    except Exception:
        pass

# Strictly exclude dev/test/user-runtime modules and artifacts.
excludes = [
    "pytest",
    "unittest",
    "test",
    "tests",
    "tkinter",
]

a = Analysis(
    [str(ROOT / "app.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=sorted(set(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="RelaySwitcher",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON_PATH) if ICON_PATH.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="RelaySwitcher",
)
