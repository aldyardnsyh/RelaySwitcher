"""Create Windows Desktop, Start Menu, and Startup shortcuts for Relay using relay-navy.ico.

Points shortcuts to the fresh versioned `assets/relay-navy.ico,0`, touches shortcut timestamps,
and triggers `SHChangeNotify(SHCNE_ASSOCCHANGED)` so Windows Explorer displays the Bright Navy
icon immediately without rebooting or manually clearing IconCache.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
from pathlib import Path

from assets.generate_icons import generate_all_assets

APP_DIR = Path(__file__).parent.resolve()
ASSETS_DIR = APP_DIR / "assets"
VBS_PATH = APP_DIR / "Launch-Relay.vbs"

# Matches hub_core.STARTUP_SHORTCUT_PATH plus legacy/alternate name if present
STARTUP_SHORTCUT_NAMES = ("RelaySwitcher.lnk", "Relay MCP Hub.lnk", "Relay.lnk")
LEGACY_SHORTCUT_NAMES = ("Relay.lnk", "Relay MCP Hub.lnk")


def _ps_quote(value: str) -> str:
    return value.replace("'", "''")


def _get_desktop_dir() -> Path:
    """Resolve the active Windows Desktop folder (handles OneDrive redirection safely)."""
    try:
        CSIDL_DESKTOPDIRECTORY = 0x0010
        buf = ctypes.create_unicode_buffer(260)
        res = ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_DESKTOPDIRECTORY, None, 0, buf)
        if res == 0 and buf.value:
            path = Path(buf.value)
            if path.is_dir():
                return path
    except Exception:
        pass
    return Path(os.environ.get("USERPROFILE", "")) / "Desktop"


def _create_shortcut(shortcut_path: Path, ico_path: Path, description: str) -> None:
    shortcut_path.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$sh = New-Object -ComObject WScript.Shell; "
        f"$s = $sh.CreateShortcut('{_ps_quote(str(shortcut_path))}'); "
        "$s.TargetPath = 'wscript.exe'; "
        f"$s.Arguments = '\"{_ps_quote(str(VBS_PATH))}\"'; "
        f"$s.WorkingDirectory = '{_ps_quote(str(APP_DIR))}'; "
        f"$s.IconLocation = '{_ps_quote(str(ico_path))},0'; "
        "$s.WindowStyle = 1; "
        f"$s.Description = '{_ps_quote(description)}'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    # Touch timestamps so Explorer detects the updated shortcut immediately
    if shortcut_path.is_file():
        os.utime(shortcut_path, None)


def _refresh_shell_icons(shortcut_paths: list[Path]) -> None:
    """Force Windows Explorer to refresh cached shortcut icons immediately."""
    try:
        shell32 = ctypes.windll.shell32
        SHCNE_UPDATEDIR = 0x00001000
        SHCNE_UPDATEITEM = 0x00002000
        SHCNE_ASSOCCHANGED = 0x08000000
        SHCNF_IDLIST = 0x0000
        SHCNF_PATHW = 0x0005

        shell32.SHChangeNotify.argtypes = [
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        shell32.SHChangeNotify.restype = None

        seen_dirs: set[Path] = set()
        for path in shortcut_paths:
            path_buf = ctypes.create_unicode_buffer(str(path))
            shell32.SHChangeNotify(SHCNE_UPDATEITEM, SHCNF_PATHW, ctypes.cast(path_buf, ctypes.c_void_p), None)
            if path.parent not in seen_dirs:
                seen_dirs.add(path.parent)
                dir_buf = ctypes.create_unicode_buffer(str(path.parent))
                shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, ctypes.cast(dir_buf, ctypes.c_void_p), None)

        shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
    except Exception:
        pass


def install_shortcuts() -> list[Path]:
    navy_ico_path, _ = generate_all_assets(ASSETS_DIR)

    desktop_dir = _get_desktop_dir()
    programs_dir = (
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
    )
    startup_dir = programs_dir / "Startup"

    targets: list[tuple[Path, str]] = [
        (desktop_dir / "RelaySwitcher.lnk", "RelaySwitcher: Multi-Agent MCP Hub"),
        (programs_dir / "RelaySwitcher.lnk", "RelaySwitcher: Multi-Agent MCP Hub"),
    ]

    # Remove legacy Relay.lnk shortcuts so users see only the crisp RelaySwitcher brand
    for legacy_dir in (desktop_dir, programs_dir, Path(os.environ.get("USERPROFILE", "")) / "Desktop"):
        for legacy_name in LEGACY_SHORTCUT_NAMES:
            legacy_lnk = legacy_dir / legacy_name
            if legacy_lnk.is_file():
                legacy_lnk.unlink(missing_ok=True)

    # Also refresh USERPROFILE\Desktop if Desktop is redirected
    default_desktop = Path(os.environ.get("USERPROFILE", "")) / "Desktop" / "RelaySwitcher.lnk"
    if default_desktop.parent.is_dir() and default_desktop.resolve() != (desktop_dir / "RelaySwitcher.lnk").resolve():
        if default_desktop.is_file():
            targets.append((default_desktop, "RelaySwitcher: Multi-Agent MCP Hub"))

    # Migrate any existing Startup shortcut to RelaySwitcher.lnk
    had_startup = any((startup_dir / name).is_file() for name in STARTUP_SHORTCUT_NAMES)
    if had_startup:
        for legacy_name in LEGACY_SHORTCUT_NAMES:
            legacy_s = startup_dir / legacy_name
            if legacy_s.is_file():
                legacy_s.unlink(missing_ok=True)
        targets.append((startup_dir / "RelaySwitcher.lnk", "RelaySwitcher MCP Hub"))

    updated: list[Path] = []
    for target, desc in targets:
        _create_shortcut(target, navy_ico_path, desc)
        updated.append(target)

    _refresh_shell_icons(updated)
    return updated


if __name__ == "__main__":
    paths = install_shortcuts()
    for p in paths:
        print("Created/updated shortcut:", p)
