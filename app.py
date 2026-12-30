"""Relay Desktop + Windows System Tray Application.

Starts the local MCP Hub server + Cloudflare Tunnel automatically with zero console windows,
shows a native Windows desktop window (Edge WebView2) that minimizes cleanly to the system tray,
activates the existing window cleanly on single-instance relaunch, and logs any startup errors
to `relay-app.log` so `pythonw.exe` never fails silently.
"""

from __future__ import annotations

import asyncio
import atexit
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pystray
import uvicorn
import webview

from assets.generate_icons import generate_all_assets, render_relay_image
from cloudflared_manager import CloudflaredManager
from hub_core import (
    APP_DIR,
    ASSETS_DIR,
    DATA_DIR,
    HubRuntime,
    UntrustedTunnelGatewayASGI,
    build_app,
    load_config,
)

WINDOW_TITLE = "RelaySwitcher"
LOG_PATH = DATA_DIR / "relay-app.log"
NAVY_ICO_PATH = ASSETS_DIR / "relay-navy.ico"
SERVER_WAIT_TIMEOUT = 4.0

logger = logging.getLogger("relay.app")

# Direct loopback opener that bypasses any Windows/VPN system proxy settings
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_DEVNULL_STREAM = None


def _configure_logging() -> None:
    """Configure rotating file logging and guard None stdio streams under pythonw.exe."""
    global _DEVNULL_STREAM

    if sys.stdout is None or sys.stderr is None:
        try:
            _DEVNULL_STREAM = open(os.devnull, "w", encoding="utf-8")
            if sys.stdout is None:
                sys.stdout = _DEVNULL_STREAM
            if sys.stderr is None:
                sys.stderr = _DEVNULL_STREAM
        except Exception:
            pass

    if not logger.handlers:
        logger.setLevel(logging.INFO)
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                LOG_PATH,
                maxBytes=512 * 1024,
                backupCount=2,
                encoding="utf-8",
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
            )
            logger.addHandler(handler)
        except Exception:
            pass

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        logger.error(
            "Uncaught exception in thread %s",
            getattr(args.thread, "name", "unknown"),
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook


def _ensure_icons() -> Path:
    """Return `assets/relay-navy.ico`, generating icon assets only if missing."""
    if (
        NAVY_ICO_PATH.is_file()
        and (ASSETS_DIR / "relay.ico").is_file()
        and (ASSETS_DIR / "relay.svg").is_file()
    ):
        return NAVY_ICO_PATH
    ico_path, _ = generate_all_assets(ASSETS_DIR)
    return ico_path


def _copy_to_windows_clipboard(text: str) -> bool:
    """Copy UTF-16 text to Windows clipboard using native Win32 API (no console flicker)."""
    if not text:
        return False
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    if not user32.OpenClipboard(None):
        return False
    try:
        user32.EmptyClipboard()
        encoded = text.encode("utf-16-le") + b"\x00\x00"
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not h_mem:
            return False
        ptr = kernel32.GlobalLock(h_mem)
        ctypes.memmove(ptr, encoded, len(encoded))
        kernel32.GlobalUnlock(h_mem)
        user32.SetClipboardData(CF_UNICODETEXT, h_mem)
        return True
    finally:
        user32.CloseClipboard()


def _set_app_user_model_id() -> None:
    """Ensure Windows taskbar groups Relay under its own icon instead of Python."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Relay.MCPHub.Desktop.1")
    except Exception:
        pass


def _allow_set_foreground_any() -> None:
    """Grant foreground activation permission from a newly launched instance to the running one."""
    try:
        ASFW_ANY = 0xFFFFFFFF
        user32 = ctypes.windll.user32
        user32.AllowSetForegroundWindow.argtypes = [ctypes.c_uint]
        user32.AllowSetForegroundWindow.restype = ctypes.c_bool
        user32.AllowSetForegroundWindow(ASFW_ANY)
    except Exception:
        pass


def _find_process_window_hwnd(window_title: str, window_obj: webview.Window | None = None) -> int | None:
    """Find the native Win32 HWND belonging to our Relay window (even if currently hidden)."""
    user32 = ctypes.windll.user32
    user32.IsWindow.argtypes = [ctypes.c_void_p]
    user32.IsWindow.restype = ctypes.c_bool

    # 1. Direct handle from pywebview's WinForms BrowserForm (exact & works when hidden)
    if window_obj is not None:
        try:
            native = getattr(window_obj, "native", None)
            if native is not None and hasattr(native, "Handle"):
                hwnd = int(native.Handle.ToInt64())
                if hwnd and user32.IsWindow(hwnd):
                    return hwnd
        except Exception:
            pass

    # 2. EnumWindows strictly scoped to our own PID + window title
    try:
        my_pid = os.getpid()
        found: list[int] = []
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
        user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        def _enum_cb(hwnd_val, _lparam) -> bool:
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd_val, ctypes.byref(pid))
            if pid.value == my_pid:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd_val, buf, 256)
                if buf.value == window_title:
                    found.append(int(hwnd_val))
                    return False
            return True

        user32.EnumWindows(EnumWindowsProc(_enum_cb), 0)
        if found:
            return found[0]
    except Exception:
        pass

    # 3. Fallback by window title
    try:
        user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        user32.FindWindowW.restype = ctypes.c_void_p
        hwnd = user32.FindWindowW(None, window_title)
        if hwnd:
            return int(hwnd)
    except Exception:
        pass
    return None


def _apply_win32_icon_to_hwnd(hwnd: int, ico_path: Path) -> list[int]:
    """Apply multi-size Bright Navy `.ico` to a Win32 HWND via WM_SETICON."""
    handles: list[int] = []
    if not hwnd or not ico_path.is_file():
        return handles
    try:
        user32 = ctypes.windll.user32
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        user32.LoadImageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
        user32.SendMessageW.restype = ctypes.c_ssize_t

        hicon_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 48, 48, LR_LOADFROMFILE)
        hicon_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        if hicon_big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_big)
            handles.append(int(hicon_big))
        if hicon_small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_small)
            handles.append(int(hicon_small))
    except Exception:
        logger.exception("Failed applying Win32 window icon")
    return handles


def _force_foreground_hwnd(hwnd: int) -> bool:
    """Reliably restore and raise a Win32 window to the foreground on Windows 10/11."""
    if not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        SW_SHOW = 5
        SW_RESTORE = 9
        HWND_TOPMOST = ctypes.c_void_p(-1)
        HWND_NOTOPMOST = ctypes.c_void_p(-2)
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_SHOWWINDOW = 0x0040

        user32.IsWindow.argtypes = [ctypes.c_void_p]
        user32.IsWindow.restype = ctypes.c_bool
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.IsWindowVisible.restype = ctypes.c_bool
        user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.IsIconic.restype = ctypes.c_bool
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.ShowWindow.restype = ctypes.c_bool
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = ctypes.c_bool
        user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        user32.BringWindowToTop.restype = ctypes.c_bool
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_bool
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
        user32.AttachThreadInput.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool]
        user32.AttachThreadInput.restype = ctypes.c_bool
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = ctypes.c_ulong

        if not user32.IsWindow(hwnd):
            return False

        # Restore from minimized or hidden state
        if user32.IsIconic(hwnd) or not user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.ShowWindow(hwnd, SW_SHOW)

        # Brief HWND_TOPMOST -> HWND_NOTOPMOST pulse to break through Z-order locks cleanly
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)
        user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, flags)

        # Attach input briefly to foreground thread so SetForegroundWindow succeeds reliably
        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        win_tid = user32.GetWindowThreadProcessId(hwnd, None)

        attached_fg = False
        attached_win = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if win_tid and win_tid != cur_tid:
                attached_win = bool(user32.AttachThreadInput(cur_tid, win_tid, True))

            user32.BringWindowToTop(hwnd)
            ok = bool(user32.SetForegroundWindow(hwnd))
        finally:
            if attached_win:
                user32.AttachThreadInput(cur_tid, win_tid, False)
            if attached_fg:
                user32.AttachThreadInput(cur_tid, fg_tid, False)

        return ok
    except Exception:
        logger.exception("Failed forcing window to foreground (hwnd=%s)", hwnd)
        return False


def _is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.35)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _wait_for_server(port: int, timeout: float = SERVER_WAIT_TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    url = f"http://127.0.0.1:{port}/api/state"
    while time.monotonic() < deadline:
        try:
            with _NO_PROXY_OPENER.open(url, timeout=0.4) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.05)
    return False


def _request_existing_window_show(port: int, timeout: float = 2.5) -> bool:
    """Ask an already-running Relay instance to restore and focus its window."""
    _allow_set_foreground_any()
    url = f"http://127.0.0.1:{port}/api/window/show"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                logger.warning("POST %s returned HTTP %s", url, resp.status)
                return False
            raw = resp.read().decode("utf-8", errors="ignore").strip()
            if raw:
                payload = json.loads(raw)
                if isinstance(payload, dict) and payload.get("ok") is False:
                    logger.warning("POST %s returned ok=False: %s", url, payload)
                    return False
            logger.info("Activated existing Relay instance via POST %s", url)
            return True
    except Exception as exc:
        logger.warning("Single-instance activation failed (%s): %s", url, exc)
        return False


def _open_fallback_viewer_window(port: int, theme: str, ico_path: Path) -> None:
    """Fallback viewer window if port is serving Relay without a working `/api/window/show`."""
    logger.info("Opening fallback Relay viewer window for 127.0.0.1:%d", port)
    bg = "#111214" if theme == "dark" else "#F7F7F8"
    win = webview.create_window(
        WINDOW_TITLE,
        f"http://127.0.0.1:{port}/",
        width=1020,
        height=680,
        min_size=(540, 520),
        background_color=bg,
    )
    icon_handles: list[int] = []

    def _apply_and_focus() -> None:
        for _ in range(40):
            hwnd = _find_process_window_hwnd(WINDOW_TITLE, win)
            if hwnd:
                icon_handles.extend(_apply_win32_icon_to_hwnd(hwnd, ico_path))
                _force_foreground_hwnd(hwnd)
                return
            time.sleep(0.08)

    win.events.shown += lambda: threading.Thread(target=_apply_and_focus, daemon=True).start()
    threading.Thread(target=_apply_and_focus, daemon=True).start()
    webview.start(gui="edgechromium", icon=str(ico_path))


class RelayDesktopApp:
    def __init__(self) -> None:
        self.ico_path = _ensure_icons()
        self.tray_icon: pystray.Icon | None = None
        self.window: webview.Window | None = None
        self._quitting = False
        self._first_hide_notified = False
        self._uvicorn_server: uvicorn.Server | None = None
        self._tunnel_uvicorn_server: uvicorn.Server | None = None
        self._icon_handles: list[int] = []
        self._icon_applied = False
        self._show_lock = threading.Lock()

        self.tunnel = CloudflaredManager(
            on_state_change=self._on_tunnel_state_change,
            app_dir=APP_DIR,
            data_dir=DATA_DIR,
        )
        self.runtime = HubRuntime(tunnel=self.tunnel, on_show_window=self.show_window)

    def _tray_tooltip(self, state: str) -> str:
        prov_label = ""
        try:
            prov_label = str(self.tunnel.snapshot().get("provider_label") or "")
        except Exception:
            prov_label = ""
        conn_detail = f" ({prov_label})" if prov_label else " (Gemini & Antigravity siap)"
        labels = {
            "connected": f"RelaySwitcher: Terhubung{conn_detail}",
            "dns_pending": "RelaySwitcher: Tunnel terdaftar, menunggu propagasi DNS...",
            "dns_error": "RelaySwitcher: DNS tunnel belum siap (NXDOMAIN)",
            "connecting": "RelaySwitcher: Menghubungkan tunnel HTTPS...",
            "error": "RelaySwitcher: Tunnel bermasalah (klik untuk periksa)",
            "stopped": "RelaySwitcher: Tunnel nonaktif (hanya lokal)",
        }
        return labels.get(state, "RelaySwitcher MCP Hub")

    def _on_tunnel_state_change(self, state: str) -> None:
        try:
            if self.runtime is not None:
                self.runtime.event_bus.broadcast_raw({"type": "tunnel_status", "effective_state": state})
        except Exception:
            pass
        if self.tray_icon is not None:
            try:
                icon_map = {
                    "connected": "connected",
                    "connecting": "connecting",
                    "dns_pending": "connecting",
                    "dns_error": "error",
                    "error": "error",
                    "stopped": "stopped",
                }
                icon_state = icon_map.get(state, "stopped")
                self.tray_icon.icon = render_relay_image(64, tray_state=icon_state)
                self.tray_icon.title = self._tray_tooltip(state)
            except Exception:
                logger.exception("Failed updating tray icon for state=%s", state)

    def _start_backend_thread(self) -> None:
        asgi_app = build_app(self.runtime)
        tunnel_port = self.runtime.allocate_tunnel_port()
        uv_cfg = uvicorn.Config(
            asgi_app,
            host="127.0.0.1",
            port=self.runtime.port,
            log_level="warning",
            use_colors=False,
            log_config=None,
        )
        uv_tunnel_cfg = uvicorn.Config(
            UntrustedTunnelGatewayASGI(asgi_app),
            host="127.0.0.1",
            port=tunnel_port,
            lifespan="off",
            log_level="warning",
            use_colors=False,
            log_config=None,
        )
        self._uvicorn_server = uvicorn.Server(uv_cfg)
        self._tunnel_uvicorn_server = uvicorn.Server(uv_tunnel_cfg)
        self._tunnel_uvicorn_server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        def _serve() -> None:
            try:
                assert self._uvicorn_server is not None
                assert self._tunnel_uvicorn_server is not None

                async def _serve_both() -> None:
                    await asyncio.gather(
                        self._uvicorn_server.serve(),
                        self._tunnel_uvicorn_server.serve(),
                    )

                asyncio.run(_serve_both())
            except Exception:
                logger.exception("Uvicorn backend thread crashed")

        thread = threading.Thread(target=_serve, name="relay-uvicorn", daemon=True)
        thread.start()

    def _start_tunnel_async(self) -> None:
        try:
            self.runtime.start_tunnel()
        except Exception:
            logger.exception("Failed starting Cloudflare tunnel asynchronously")

    def _apply_icon_if_needed(self, hwnd: int | None) -> None:
        if hwnd and not self._icon_applied:
            handles = _apply_win32_icon_to_hwnd(hwnd, self.ico_path)
            if handles:
                self._icon_handles.extend(handles)
                self._icon_applied = True

    def _activate_window_impl(self) -> None:
        with self._show_lock:
            if self.window is not None:
                try:
                    self.window.show()
                except Exception:
                    logger.debug("window.show() raised during activation", exc_info=True)
                try:
                    self.window.restore()
                except Exception:
                    logger.debug("window.restore() raised during activation", exc_info=True)

            hwnd = _find_process_window_hwnd(WINDOW_TITLE, self.window)
            if hwnd:
                self._apply_icon_if_needed(hwnd)
                _force_foreground_hwnd(hwnd)
            else:
                logger.warning("show_window could not resolve HWND yet")

    def show_window(self, *_args) -> None:
        """Restore and bring the Relay desktop window cleanly to the foreground."""
        worker = threading.Thread(
            target=self._activate_window_impl,
            name="relay-show-window",
            daemon=True,
        )
        worker.start()
        # Wait briefly so caller foreground rights remain valid while never stalling uvicorn
        worker.join(timeout=1.0)

    def _on_window_shown(self) -> None:
        """Ensure initial cold-start window gets Bright Navy icon and clean foreground focus."""
        def _init_focus() -> None:
            hwnd = None
            for _ in range(25):
                hwnd = _find_process_window_hwnd(WINDOW_TITLE, self.window)
                if hwnd:
                    break
                time.sleep(0.05)
            if hwnd:
                self._apply_icon_if_needed(hwnd)
                _force_foreground_hwnd(hwnd)

        threading.Thread(target=_init_focus, name="relay-init-focus", daemon=True).start()

    def _cold_start_icon_and_focus_watcher(self) -> None:
        """Belt-and-suspenders Win32 icon + foreground activator on cold start."""
        for _ in range(50):
            if self._quitting:
                return
            hwnd = _find_process_window_hwnd(WINDOW_TITLE, self.window)
            if hwnd:
                self._apply_icon_if_needed(hwnd)
                _force_foreground_hwnd(hwnd)
                return
            time.sleep(0.08)

    def copy_gemini_url(self, *_args) -> None:
        url = self.runtime.get_gemini_urls()["with_token"]
        if url:
            _copy_to_windows_clipboard(url)
            self._notify("URL Gemini disalin", "Tempel langsung di menu Konektor Kustom Gemini.")
        else:
            self._notify("Tunnel belum siap", "Tunggu beberapa detik hingga URL HTTPS muncul.")

    def copy_antigravity_url(self, *_args) -> None:
        _copy_to_windows_clipboard(self.runtime.local_mcp_url)
        self._notify("URL Antigravity disalin", self.runtime.local_mcp_url)

    def restart_tunnel(self, *_args) -> None:
        threading.Thread(target=self._start_tunnel_async, name="relay-tunnel-restart", daemon=True).start()

    def _notify(self, title: str, message: str) -> None:
        if self.tray_icon is not None:
            try:
                self.tray_icon.notify(message, title)
            except Exception:
                pass

    def quit_app(self, *_args) -> None:
        if self._quitting:
            return
        self._quitting = True
        logger.info("Shutting down Relay Desktop App")
        try:
            self.tunnel.stop()
        except Exception:
            logger.exception("Error stopping tunnel")
        if self._uvicorn_server is not None:
            self._uvicorn_server.should_exit = True
        if self._tunnel_uvicorn_server is not None:
            self._tunnel_uvicorn_server.should_exit = True
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        if self.window is not None:
            try:
                self.window.destroy()
            except Exception:
                pass

    def _on_window_closing(self) -> bool:
        if self._quitting:
            return True
        # Minimize cleanly to Windows System Tray instead of killing MCP & Tunnel
        if self.window is not None:
            try:
                self.window.hide()
            except Exception:
                logger.exception("Failed hiding window to tray")
        if not self._first_hide_notified:
            self._first_hide_notified = True
            self._notify(
                "Relay berjalan di System Tray",
                "MCP Hub dan Tunnel tetap aktif di latar belakang. Klik ikon tray untuk membuka lagi.",
            )
        return False

    def _open_update_settings(self, *_: object) -> None:
        self.show_window()
        if self.window is not None:
            def _focus_tab() -> None:
                try:
                    self.window.evaluate_js(
                        "window.location.hash='#settings';"
                        "const t=document.getElementById('tab-settings');if(t)t.click();"
                        "const c=document.getElementById('card-app-update');if(c)c.scrollIntoView({behavior:'smooth',block:'center'});"
                    )
                except Exception:
                    pass
            threading.Timer(0.25, _focus_tab).start()

    def _start_tray_thread(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Buka RelaySwitcher", self.show_window, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Salin URL Gemini", self.copy_gemini_url),
            pystray.MenuItem("Salin URL Antigravity", self.copy_antigravity_url),
            pystray.MenuItem("Restart Tunnel", self.restart_tunnel),
            pystray.MenuItem("Cek Pembaruan...", self._open_update_settings),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Keluar", self.quit_app),
        )
        self.tray_icon = pystray.Icon(
            "RelayMCPHub",
            render_relay_image(64, tray_state="connecting"),
            self._tray_tooltip("connecting"),
            menu,
        )
        threading.Thread(target=self.tray_icon.run, name="relay-tray", daemon=True).start()

    def run(self) -> None:
        _set_app_user_model_id()

        # Single-instance guard: raise existing window immediately if Relay is already running
        if _is_port_open(self.runtime.port):
            if _request_existing_window_show(self.runtime.port):
                return
            _open_fallback_viewer_window(
                self.runtime.port,
                str(self.runtime.config.get("theme", "light")),
                self.ico_path,
            )
            return

        logger.info("Cold-starting Relay on 127.0.0.1:%d", self.runtime.port)
        atexit.register(self.tunnel.stop)
        self._start_backend_thread()
        if not _wait_for_server(self.runtime.port, timeout=SERVER_WAIT_TIMEOUT):
            logger.warning(
                "Local backend on port %d did not respond within %.1fs; opening window anyway",
                self.runtime.port,
                SERVER_WAIT_TIMEOUT,
            )
        _wait_for_server(self.runtime.tunnel_port, timeout=SERVER_WAIT_TIMEOUT)

        self._start_tray_thread()
        # Connect Cloudflare Tunnel asynchronously so the desktop window appears immediately
        threading.Thread(target=self._start_tunnel_async, name="relay-tunnel-start", daemon=True).start()

        bg = "#111214" if self.runtime.config.get("theme") == "dark" else "#F7F7F8"
        self.window = webview.create_window(
            WINDOW_TITLE,
            f"http://127.0.0.1:{self.runtime.port}/",
            width=1020,
            height=680,
            min_size=(540, 520),
            background_color=bg,
        )
        self.window.events.closing += self._on_window_closing
        self.window.events.shown += self._on_window_shown

        threading.Thread(
            target=self._cold_start_icon_and_focus_watcher,
            name="relay-focus-watcher",
            daemon=True,
        ).start()

        try:
            webview.start(gui="edgechromium", icon=str(self.ico_path))
        finally:
            self.quit_app()


def main() -> None:
    _configure_logging()
    try:
        if "--headless" in sys.argv:
            # Optional headless run with the same isolated tunnel gateway port
            rt = HubRuntime()
            tunnel_port = rt.allocate_tunnel_port()
            asgi_app = build_app(rt)
            atexit.register(rt.tunnel.stop)
            uv_main = uvicorn.Server(uvicorn.Config(asgi_app, host="127.0.0.1", port=rt.port, log_level="info"))
            uv_tun = uvicorn.Server(
                uvicorn.Config(
                    UntrustedTunnelGatewayASGI(asgi_app),
                    host="127.0.0.1",
                    port=tunnel_port,
                    lifespan="off",
                    log_level="warning",
                )
            )
            uv_tun.install_signal_handlers = lambda: None  # type: ignore[method-assign]
            threading.Timer(1.0, rt.start_tunnel).start()
            try:
                async def _serve_headless() -> None:
                    await asyncio.gather(uv_main.serve(), uv_tun.serve())
                asyncio.run(_serve_headless())
            finally:
                rt.tunnel.stop()
            return

        _set_app_user_model_id()

        # Fast single-instance check before heavy cold-start initialization
        cfg = load_config()
        port = int(cfg.get("port", 8765))
        if _is_port_open(port):
            if _request_existing_window_show(port):
                return
            _open_fallback_viewer_window(
                port,
                str(cfg.get("theme", "light")),
                _ensure_icons(),
            )
            return

        RelayDesktopApp().run()
    except Exception:
        logger.exception("Fatal error in Relay startup/runtime")
        raise


if __name__ == "__main__":
    main()
