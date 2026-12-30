"""Managed Cloudflare Tunnel runner (zero console window, resilience fallback, DNS verify, zero orphans)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

# Exclude control/apex hosts (api.trycloudflare.com, www.trycloudflare.com) so error logs
# can never be mistaken for an assigned Quick Tunnel URL.
TRYCLOUDFLARE_RE = re.compile(
    r"https://(?!api\.|www\.)[a-z0-9-]+\.trycloudflare\.com\b",
    re.IGNORECASE,
)
PINGGY_URL_RE = re.compile(
    r"https://[a-z0-9.-]+\.(?:pinggy\.net|pinggy-free\.link|pinggy\.link)\b",
    re.IGNORECASE,
)
LHR_URL_RE = re.compile(
    r"https://[a-z0-9.-]+\.lhr\.life\b",
    re.IGNORECASE,
)
TS_NET_URL_RE = re.compile(
    r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net\b",
    re.IGNORECASE,
)
TAILSCALE_ENABLE_RE = re.compile(
    r"https://login\.tailscale\.com/[^\s\"'<>]+",
    re.IGNORECASE,
)
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
METRICS_ADDR_RE = re.compile(r"127\.0\.0\.1:(\d+)")

VALID_TUNNEL_PROVIDERS: tuple[str, ...] = ("auto", "tailscale", "cloudflare", "pinggy", "localhost_run")
TUNNEL_PROTOCOL = "http2"
TUNNEL_EDGE_IP_VERSION = "4"
TUNNEL_METRICS_ADDR = "127.0.0.1:0"
DEFAULT_PID_FILE = Path(__file__).parent.resolve() / "cloudflared.pid"

# Standard Cloudflare transport/address-family fallback sequence (no IP rotation or spoofing).
FALLBACK_PROFILES: tuple[tuple[str, str], ...] = (
    ("http2", "4"),
    ("quic", "4"),
    ("http2", "auto"),
    ("quic", "auto"),
)

# Exponential backoff settings for unexpected exits (never a tight restart loop)
MAX_AUTO_RETRIES = 5
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 60.0
RATE_LIMIT_BACKOFF_BASE_SECONDS = 30.0
RATE_LIMIT_BACKOFF_MAX_SECONDS = 180.0
HEALTHY_UPTIME_RESET_SECONDS = 15.0
CONNECT_TIMEOUT_SECONDS = 35.0
AUTO_FAILOVER_CONNECT_TIMEOUT_SECONDS = 18.0

# DNS verification timing for Cloudflare Quick Tunnel (cloudflared#1835):
# - Wait 8s before first DoH check, then check at 18s, 28s, 38s (covers normal ~26s publication).
# - In explicit cloudflare mode, poll patiently via dns.google DoH for ~10 min without poisoning local DNS.
DNS_INITIAL_DELAY_SECONDS = 8.0
DNS_VERIFY_DELAYS: tuple[float, ...] = (10.0, 10.0, 10.0)
DNS_BG_RECHECK_INTERVALS: tuple[float, ...] = (
    15.0, 15.0, 20.0, 20.0, 25.0, 30.0, 30.0, 30.0,
    45.0, 45.0, 60.0, 60.0, 60.0, 60.0, 60.0, 60.0,
)

# Loopback-only diagnostic DNS probe targets
DIAG_DNS_HOSTS: tuple[str, ...] = (
    "api.trycloudflare.com",
    "region1.v2.argotunnel.com",
    "region2.v2.argotunnel.com",
)
PROXY_ENV_KEYS: tuple[str, ...] = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)

# Win32 constants for Job Object & process inspection
_JOB_OBJECT_EXTENDED_LIMIT_INFO = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000


if sys.platform == "win32":
    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE

    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL

    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.TerminateProcess.restype = wintypes.BOOL

    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.WaitForSingleObject.restype = wintypes.DWORD
else:
    _kernel32 = None


def _create_kill_on_close_job() -> int | None:
    """Create a Windows Job Object configured with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE."""
    if sys.platform != "win32" or _kernel32 is None:
        return None
    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = _kernel32.SetInformationJobObject(
        job,
        _JOB_OBJECT_EXTENDED_LIMIT_INFO,
        ctypes.byref(info),
        ctypes.sizeof(info),
    )
    if not ok:
        _kernel32.CloseHandle(job)
        return None
    return int(job)


def _assign_proc_to_job(job_handle: int | None, proc: subprocess.Popen) -> bool:
    """Assign a launched Popen child process to the Windows Job Object."""
    if sys.platform != "win32" or _kernel32 is None or not job_handle:
        return False
    proc_handle = getattr(proc, "_handle", None)
    if not proc_handle:
        return False
    return bool(
        _kernel32.AssignProcessToJobObject(
            wintypes.HANDLE(job_handle),
            wintypes.HANDLE(int(proc_handle)),
        )
    )


def _close_job_handle(job_handle: int | None) -> None:
    if sys.platform != "win32" or _kernel32 is None or not job_handle:
        return
    try:
        _kernel32.CloseHandle(wintypes.HANDLE(job_handle))
    except Exception:
        pass


def _get_process_image_name(pid: int) -> str | None:
    """Return full executable path for a Windows PID, or None if unavailable."""
    if sys.platform != "win32" or _kernel32 is None or pid <= 0:
        return None
    h_proc = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h_proc:
        return None
    try:
        buf_size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_size.value)
        if _kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_size)):
            return buf.value
        return None
    finally:
        _kernel32.CloseHandle(h_proc)


def _terminate_pid_if_tunnel_proc(
    pid: int,
    allowed_names: tuple[str, ...] = ("cloudflared.exe", "ssh.exe", "tailscale.exe"),
) -> bool:
    """Safely terminate a stale tracked PID ONLY if its image name is in allowed_names."""
    if sys.platform != "win32" or _kernel32 is None or pid <= 0 or pid == os.getpid():
        return False
    image_path = _get_process_image_name(pid)
    if not image_path or Path(image_path).name.lower() not in allowed_names:
        return False
    h_proc = _kernel32.OpenProcess(_PROCESS_TERMINATE | _SYNCHRONIZE, False, pid)
    if not h_proc:
        return False
    try:
        if _kernel32.TerminateProcess(h_proc, 1):
            _kernel32.WaitForSingleObject(h_proc, 3000)
            return True
        return False
    finally:
        _kernel32.CloseHandle(h_proc)


def _terminate_pid_if_cloudflared(pid: int) -> bool:
    """Safely terminate a stale PID ONLY if it is verified to be cloudflared.exe."""
    return _terminate_pid_if_tunnel_proc(pid, allowed_names=("cloudflared.exe",))


def _cmdline_targets_port(cmdline: str, port: int | None) -> bool:
    """Return True if a cloudflared command line specifically proxies loopback `port`."""
    if not cmdline or not port or port <= 0:
        return False
    pattern = re.compile(
        rf"(?:https?://)?(?:127\.0\.0\.1|localhost):{int(port)}(?:/|\s|$)",
        re.IGNORECASE,
    )
    return bool(pattern.search(cmdline))


def _list_cloudflared_processes() -> list[dict]:
    """Enumerate running cloudflared.exe processes via PowerShell CIM (read-only, bounded timeout)."""
    if sys.platform != "win32":
        return []
    ps_cmd = (
        "$items = @(Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" "
        "-ErrorAction SilentlyContinue | Select-Object ProcessId,CommandLine); "
        "$items | ConvertTo-Json -Compress"
    )
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=creationflags,
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            parsed = [parsed]
        out: list[dict] = []
        for item in parsed:
            try:
                pid = int(item.get("ProcessId") or 0)
            except Exception:
                continue
            if pid <= 0:
                continue
            out.append({
                "pid": pid,
                "cmdline": str(item.get("CommandLine") or ""),
            })
        return out
    except Exception:
        return []


def _summarize_cmdline(cmdline: str) -> str:
    """Return a token-redacted short summary of a cloudflared command line."""
    if not cmdline:
        return ""
    redacted = re.sub(r"(--token\s+)\S+", r"\1[REDACTED]", cmdline, flags=re.IGNORECASE)
    return redacted[:180]


def locate_cloudflared(
    app_dir: Path | None = None,
    data_dir: Path | None = None,
) -> tuple[str | None, str]:
    """Locate cloudflared.exe in strict priority order: bundled -> managed -> system.

    Returns ``(path, source)`` where source is ``"bundled" | "managed" | "system" | "missing"``.
    """
    resolved_app = Path(app_dir).resolve() if app_dir is not None else Path(__file__).parent.resolve()
    resolved_data = Path(data_dir).resolve() if data_dir is not None else None

    bundled = resolved_app / "bin" / "cloudflared.exe"
    if bundled.is_file():
        return (str(bundled), "bundled")

    managed_roots: list[Path] = []
    if resolved_data is not None:
        managed_roots.append(resolved_data)
    elif getattr(sys, "frozen", False):
        local_app = os.environ.get("LOCALAPPDATA") or str(Path.home())
        managed_roots.append(Path(local_app) / "RelaySwitcher" / "data")
    else:
        managed_roots.append(resolved_app)

    for root in managed_roots:
        managed = root / "bin" / "cloudflared.exe"
        if managed.is_file():
            return (str(managed), "managed")

    found = shutil.which("cloudflared")
    if found:
        return (found, "system")

    candidates = [
        Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
        Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "cloudflared" / "cloudflared.exe",
        Path(os.environ.get("USERPROFILE", "")) / "scoop" / "shims" / "cloudflared.exe",
    ]
    for path in candidates:
        if path.is_file():
            return (str(path), "system")
    return (None, "missing")


def find_ssh_binary() -> str | None:
    """Locate native OpenSSH client (built into Windows 10/11 and POSIX)."""
    found = shutil.which("ssh")
    if found:
        return found
    if sys.platform == "win32":
        win_ssh = Path(r"C:\Windows\System32\OpenSSH\ssh.exe")
        if win_ssh.is_file():
            return str(win_ssh)
    return None


def find_ssh_keygen() -> str | None:
    found = shutil.which("ssh-keygen")
    if found:
        return found
    if sys.platform == "win32":
        win_kg = Path(r"C:\Windows\System32\OpenSSH\ssh-keygen.exe")
        if win_kg.is_file():
            return str(win_kg)
    return None


def _ensure_tunnel_ssh_key(data_dir: Path) -> str | None:
    """Create or reuse an isolated passwordless Ed25519 key strictly inside data_dir.

    Never touches the user's ~/.ssh keys and prevents interactive passphrase prompts.
    """
    key_path = Path(data_dir).resolve() / "relay_tunnel_ed25519"
    if key_path.is_file():
        return str(key_path)
    keygen = find_ssh_keygen()
    if not keygen:
        return None
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [keygen, "-t", "ed25519", "-N", "", "-f", str(key_path), "-q"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=creationflags,
        )
        if res.returncode == 0 and key_path.is_file():
            return str(key_path)
    except Exception:
        pass
    return None


def pick_preferred_pinggy_url(urls: list[str]) -> str:
    """Prefer *.free.pinggy.net (resolves on WARP and public DNS) over *.pinggy-free.link."""
    for u in urls:
        if ".free.pinggy.net" in u.lower():
            return u
    return urls[0] if urls else ""


def find_tailscale_binary() -> str | None:
    """Locate Tailscale CLI binary on Windows or POSIX."""
    found = shutil.which("tailscale")
    if found:
        return found
    if sys.platform == "win32":
        candidates = [
            Path(r"C:\Program Files\Tailscale\tailscale.exe"),
            Path(r"C:\Program Files (x86)\Tailscale\tailscale.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / "Tailscale" / "tailscale.exe",
        ]
        for p in candidates:
            if p.is_file():
                return str(p)
    return None


def inspect_tailscale_status(binary_path: str | None = None) -> dict[str, object]:
    """Read-only `tailscale status --json` inspection (bounded 4s timeout, never modifies state)."""
    ts_bin = binary_path or find_tailscale_binary()
    if not ts_bin:
        return {"installed": False, "running": False, "backend_state": "NotInstalled", "dns_name": "", "url": ""}
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [ts_bin, "status", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=creationflags,
        )
        raw = (res.stdout or "").strip()
        if not raw:
            return {"installed": True, "running": False, "backend_state": "Unknown", "dns_name": "", "url": ""}
        data = json.loads(raw)
        backend_state = str(data.get("BackendState") or "")
        self_node = data.get("Self") or {}
        dns_name = str(self_node.get("DNSName") or "").strip().rstrip(".")
        url = f"https://{dns_name}" if dns_name.endswith(".ts.net") else ""
        return {
            "installed": True,
            "running": backend_state == "Running",
            "backend_state": backend_state,
            "dns_name": dns_name,
            "url": url,
        }
    except Exception:
        return {"installed": True, "running": False, "backend_state": "Error", "dns_name": "", "url": ""}


def provider_display_label(active_provider: str) -> str:
    labels = {
        "cloudflare_named": "Named Tunnel",
        "tailscale": "Tailscale Funnel",
        "cloudflare": "Cloudflare Quick",
        "pinggy": "Pinggy (Port 443)",
        "localhost_run": "localhost.run (SSH)",
    }
    return labels.get(active_provider, active_provider or "Tunnel")


def find_cloudflared(
    app_dir: Path | None = None,
    data_dir: Path | None = None,
) -> str | None:
    """Locate cloudflared.exe (bundled -> managed -> system PATH/winget locations)."""
    path, _source = locate_cloudflared(app_dir=app_dir, data_dir=data_dir)
    return path


def get_cloudflared_version(binary_path: str | None) -> str:
    """Return cloudflared version string (bounded timeout, empty string on failure)."""
    if not binary_path:
        return ""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            [binary_path, "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=creationflags,
        )
        text = ((res.stdout or "") + " " + (res.stderr or "")).strip()
        first = text.splitlines()[0].strip() if text else ""
        return first[:120]
    except Exception:
        return ""


def _recommended_action_for_category(category: str) -> str:
    actions = {
        "binary_missing": "Install cloudflared lewat: winget install Cloudflare.cloudflared lalu klik Restart Tunnel.",
        "auth_config": "Periksa kembali Cloudflare Tunnel Token dan hostname di menu Pengaturan.",
        "rate_limit": "Tunggu jeda rate limit selesai (jangan klik Restart berulang), atau gunakan Named Tunnel agar URL stabil.",
        "dns": "Antrean DNS Cloudflare sedang propagasi (25 dtk - 5 mnt saat jam sibuk). JANGAN klik Restart Tunnel karena akan mereset antrean ke 0; biarkan berjalan atau pilih Tailscale Funnel / Pinggy.",
        "dns_nxdomain": "Antrean DNS Quick Tunnel Cloudflare tidak terbit setelah beberapa menit (NXDOMAIN). Klik Restart Tunnel sekali, atau gunakan Tailscale Funnel / Named Tunnel agar 0 antrean.",
        "timeout": "Relay otomatis mencoba fallback HTTP/2 dan QUIC. Jika masih gagal, periksa firewall/VPN aktif.",
        "network": "Periksa koneksi internet, firewall outbound TCP/UDP 7844 dan 443, serta status VPN/WARP.",
        "origin": "Pastikan server lokal Relay berjalan dan port mendengarkan di 127.0.0.1.",
        "edge": "Layanan edge Cloudflare sedang bermasalah sementara. Tunggu retry otomatis atau coba lagi nanti.",
        "process": "Klik Restart Tunnel atau jalankan Diagnostik Tunnel untuk memeriksa proses sisa.",
    }
    return actions.get(category, "")


def classify_tunnel_error(message: str) -> tuple[str, str]:
    """Classify a cloudflared error/log message into (category, recommended_action)."""
    lower = (message or "").lower()
    if not lower:
        return ("", "")
    if any(k in lower for k in ("provided tunnel token is not valid", "invalid tunnel token", "unauthorized", "tunnel not found", "failed to get tunnel")):
        return ("auth_config", _recommended_action_for_category("auth_config"))
    if any(k in lower for k in ("cloudflared.exe tidak ditemukan", "no such file or directory", "winerror 2", "executable file not found")):
        return ("binary_missing", _recommended_action_for_category("binary_missing"))
    if any(k in lower for k in ("429", "too many requests", "rate limit", "ratelimit", "throttl")):
        return ("rate_limit", _recommended_action_for_category("rate_limit"))
    if any(k in lower for k in ("unable to reach the origin service", "origin service", "bad gateway")):
        return ("origin", _recommended_action_for_category("origin"))
    if any(k in lower for k in ("no such host", "dnsquery", "dns server failure", "could not resolve", "getaddrinfo failed", "nxdomain", "lookup ")):
        return ("dns", _recommended_action_for_category("dns"))
    if any(k in lower for k in ("context deadline exceeded", "i/o timeout", "timed out", "timeout", "belum mendapat konfirmasi koneksi")):
        return ("timeout", _recommended_action_for_category("timeout"))
    if any(k in lower for k in ("error 1033", "error 530", "status code 5", "status 502", "status 503", "status 530", "failed to request quick tunnel")):
        return ("edge", _recommended_action_for_category("edge"))
    if any(k in lower for k in (
        "connection refused", "connection reset", "network is unreachable",
        "forcibly closed", "broken pipe", "tls handshake", "failed to dial",
        "dial tcp", "dial udp", "serve tunnel error", "lost connection",
        "connection closed", "unregistered tunnel connection",
    )):
        return ("network", _recommended_action_for_category("network"))
    return ("process", _recommended_action_for_category("process"))


def _extract_hostname(url: str) -> str:
    clean = (url or "").strip()
    if clean.startswith("https://"):
        clean = clean[8:]
    elif clean.startswith("http://"):
        clean = clean[7:]
    return clean.split("/", 1)[0].split(":", 1)[0].strip().lower()


def _resolve_hostname_ipv4(hostname: str) -> tuple[bool, list[str], str]:
    """Resolve hostname via IPv4-preferred system DNS, rejecting local sinkholes like 0.0.0.0."""
    host = _extract_hostname(hostname)
    if not host:
        return (False, [], "empty_hostname")
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
        raw_ips = sorted({str(info[4][0]) for info in infos if info and info[4]})
        ips = [ip for ip in raw_ips if ip not in ("0.0.0.0", "127.0.0.1", "127.0.2.2", "127.0.2.3")]
        if ips:
            return (True, ips, "")
        if raw_ips:
            return (False, [], "local_sinkhole")
        return (False, [], "no_ipv4_records")
    except OSError as exc:
        return (False, [], str(exc))


def _check_google_doh(hostname: str) -> tuple[bool | None, str]:
    """Read-only Google DoH lookup (matches Google Gemini's resolver) for WARP sinkhole disambiguation."""
    host = _extract_hostname(hostname)
    if not host:
        return (None, "empty_hostname")
    url = f"https://dns.google/resolve?name={host}&type=A"
    try:
        with urllib.request.urlopen(url, timeout=3.0) as resp:
            data = json.loads(resp.read(8192).decode("utf-8", errors="replace"))
        status = int(data.get("Status", -1))
        if status == 3:
            return (False, "NXDOMAIN")
        answers = data.get("Answer") or []
        ips = [str(a.get("data")) for a in answers if int(a.get("type", 0)) == 1 and a.get("data")]
        if status == 0 and ips:
            return (True, ips[0])
        return (None, f"DOH_STATUS_{status}")
    except Exception as exc:
        return (None, str(exc)[:80])


def _check_authoritative_doh(hostname: str) -> tuple[bool | None, str]:
    """Query Cloudflare DoH (read-only) to distinguish local DNS cache lag from true NXDOMAIN.

    Returns ``(True, ip)`` when A record exists globally, ``(False, "NXDOMAIN")`` when
    authoritative DNS explicitly returns Status 3, or ``(None, reason)`` if offline/unreachable.
    """
    host = _extract_hostname(hostname)
    if not host:
        return (None, "empty_hostname")
    url = f"https://cloudflare-dns.com/dns-query?name={host}&type=A"
    req = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read(8192).decode("utf-8", errors="replace"))
        status = int(data.get("Status", -1))
        if status == 3:
            return (False, "NXDOMAIN")
        answers = data.get("Answer") or []
        ips = [str(a.get("data")) for a in answers if int(a.get("type", 0)) == 1 and a.get("data")]
        if status == 0 and ips:
            return (True, ips[0])
        if status == 0:
            return (False, "NO_A_RECORD")
        return (None, f"DOH_STATUS_{status}")
    except Exception as exc:
        return (None, str(exc)[:80])


def _probe_dns_non_poisoning(hostname: str, *, prefer_doh: bool = False) -> tuple[bool, list[str], str]:
    """Resolve tunnel hostname without poisoning local Windows/WARP negative DNS cache.

    When ``prefer_doh`` is True (e.g. ``*.trycloudflare.com``), queries ``dns.google``
    (matching Google Gemini's resolver) first so early NXDOMAIN responses never enter
    the local OS/WARP negative cache (SOA TTL 60s). Falls back to local OS DNS only
    if DoH is unreachable (e.g. offline/air-gapped environments).
    """
    host = _extract_hostname(hostname)
    if not host:
        return (False, [], "empty_hostname")
    if prefer_doh:
        g_ok, g_detail = _check_google_doh(host)
        if g_ok is True:
            return (True, [g_detail], "")
        if g_ok is False:
            return (False, [], g_detail or "NXDOMAIN")
    return _resolve_hostname_ipv4(host)


def compute_effective_tunnel_state(state: str, dns_ready: bool, dns_status: str) -> str:
    """Return single truthful tunnel reachability state for UI, tray, and API consumers.

    Values: ``stopped | connecting | dns_pending | dns_error | connected | error``.
    """
    if state != "connected":
        return state or "stopped"
    if dns_ready or dns_status == "ready":
        return "connected"
    if dns_status in ("nxdomain", "error"):
        return "dns_error"
    return "dns_pending"


def _query_loopback_metrics_ready(metrics_url: str) -> tuple[bool | None, int]:
    """Query cloudflared loopback /ready endpoint strictly on 127.0.0.1."""
    if not metrics_url or not metrics_url.startswith("http://127.0.0.1:"):
        return (None, 0)
    try:
        with urllib.request.urlopen(f"{metrics_url.rstrip('/')}/ready", timeout=2.0) as resp:
            raw = resp.read(2048).decode("utf-8", errors="replace")
            data = json.loads(raw)
            conns = int(data.get("readyConnections") or 0)
            ok = resp.status == 200 and conns > 0
            return (ok, conns)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(2048).decode("utf-8", errors="replace")
            data = json.loads(body)
            conns = int(data.get("readyConnections") or 0)
        except Exception:
            conns = 0
        return (False, conns)
    except Exception:
        return (None, 0)


def _check_port_listening(port: int | None) -> bool:
    """Return True if 127.0.0.1:port accepts TCP connections."""
    if not port or port <= 0:
        return False
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1.0)
    try:
        return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False
    finally:
        sock.close()


def _detect_local_network_traits() -> dict[str, object]:
    """Inspect proxy env variable NAMES (never values), WARP local DNS, and global IPv6."""
    proxy_vars = [name for name in PROXY_ENV_KEYS if os.environ.get(name)]
    warp_dns = False
    ipv6_global = False
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        ps_cmd = (
            "$dns = @(Get-DnsClientServerAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue "
            "| ForEach-Object { $_.ServerAddresses }); "
            "$v6 = @(Get-NetIPAddress -AddressFamily IPv6 -ErrorAction SilentlyContinue "
            "| Where-Object { $_.PrefixOrigin -ne 'WellKnown' -and $_.IPAddress -notmatch '^fe80' } "
            "| Select-Object -ExpandProperty IPAddress); "
            "@{ dns = $dns; v6_count = $v6.Count } | ConvertTo-Json -Compress"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=creationflags,
            )
            raw = (res.stdout or "").strip()
            if raw:
                data = json.loads(raw)
                dns_list = data.get("dns") or []
                if isinstance(dns_list, str):
                    dns_list = [dns_list]
                warp_dns = any(ip in ("127.0.2.2", "127.0.2.3") for ip in dns_list)
                ipv6_global = int(data.get("v6_count") or 0) > 0
        except Exception:
            pass
    return {
        "proxy_env_detected": bool(proxy_vars),
        "proxy_env_vars": proxy_vars,
        "warp_dns_detected": warp_dns,
        "ipv6_global_available": ipv6_global,
    }


def _select_fallback_profile(attempt_index: int) -> tuple[str, str]:
    """Select (protocol, edge_ip_version) deterministically for attempt_index (0-based)."""
    return FALLBACK_PROFILES[attempt_index % len(FALLBACK_PROFILES)]


def _compute_backoff_seconds(attempt: int, error_category: str) -> float:
    """Compute bounded retry delay; rate-limit errors receive a longer cooldown."""
    safe_attempt = max(1, int(attempt))
    if error_category == "rate_limit":
        return min(
            RATE_LIMIT_BACKOFF_MAX_SECONDS,
            RATE_LIMIT_BACKOFF_BASE_SECONDS * (2 ** (safe_attempt - 1)),
        )
    return min(
        BACKOFF_MAX_SECONDS,
        BACKOFF_BASE_SECONDS * (2 ** (safe_attempt - 1)),
    )


class CloudflaredManager:
    def __init__(
        self,
        on_state_change: Callable[[str], None] | None = None,
        pid_file: Path | None = None,
        app_dir: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._app_dir: Path = Path(app_dir).resolve() if app_dir is not None else Path(__file__).parent.resolve()
        self._data_dir: Path = Path(data_dir).resolve() if data_dir is not None else self._app_dir
        self._proc: subprocess.Popen | None = None
        self._job_handle: int | None = None
        self._reader_thread: threading.Thread | None = None
        self._retry_timer: threading.Timer | None = None
        self._watchdog_cancel: threading.Event | None = None
        self._dns_cancel: threading.Event | None = None
        self._state: str = "stopped"  # stopped | connecting | connected | error
        self._public_url: str = ""
        self._pending_url: str = ""
        self._error: str = ""
        self._error_category: str = ""
        self._protocol: str = TUNNEL_PROTOCOL
        self._edge_ip_version: str = TUNNEL_EDGE_IP_VERSION
        self._profile_index: int = 0
        bin_path, bin_source = locate_cloudflared(app_dir=self._app_dir, data_dir=self._data_dir)
        self._binary_path: str | None = bin_path
        self._binary_source: str = bin_source
        self._ssh_path: str | None = find_ssh_binary()
        self._tailscale_path: str | None = find_tailscale_binary()
        self._tailscale_enable_url: str = ""
        self._configured_provider: str = "auto"
        self._active_provider: str = "cloudflare"
        self._provider_queue: list[str] = ["cloudflare"]
        self._provider_idx: int = 0
        self._failover_triggered: bool = False
        self._logs: deque[dict[str, str]] = deque(maxlen=150)
        self._on_state_change = on_state_change
        self._pid_file: Path = Path(pid_file) if pid_file is not None else (self._data_dir / "cloudflared.pid")
        self._stop_requested = False
        self._generation = 0
        self._consecutive_failures = 0
        self._next_retry_seconds = 0
        self._last_launch: tuple[int, str, str, str] | None = None
        self._started_monotonic: float | None = None
        self._registered: bool = False
        self._metrics_url: str = ""
        self._ready_connections: int = 0
        self._dns_ready: bool = False
        self._dns_status: str = "idle"  # idle | propagating | ready | pending | error
        self._dns_error: str = ""
        self._dns_checked_at: str = ""
        self._cached_version: str = ""
        self._timeout_triggered_gen: int = -1
        self._last_emitted_effective: str = "stopped"

    def _emit_effective_state(self, force: bool = False) -> None:
        with self._lock:
            eff = compute_effective_tunnel_state(self._state, self._dns_ready, self._dns_status)
            changed = force or (eff != self._last_emitted_effective)
            if changed:
                self._last_emitted_effective = eff
        if changed and self._on_state_change:
            try:
                self._on_state_change(eff)
            except Exception:
                pass

    def refresh_binary(self) -> tuple[str | None, str]:
        """Re-scan cloudflared binary location (e.g. after 1-click download) and clear cached version."""
        bin_path, bin_source = locate_cloudflared(app_dir=self._app_dir, data_dir=self._data_dir)
        with self._lock:
            if bin_path != self._binary_path:
                self._cached_version = ""
            self._binary_path = bin_path
            self._binary_source = bin_source
        return (bin_path, bin_source)

    def _log(self, level: str, message: str) -> None:
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message.strip(),
        }
        with self._lock:
            self._logs.append(entry)

    def _set_state(
        self,
        state: str,
        error: str = "",
        url: str | None = None,
        error_category: str | None = None,
    ) -> None:
        with self._lock:
            self._state = state
            self._error = error
            if error_category is not None:
                self._error_category = error_category
            elif not error:
                self._error_category = ""
            if url is not None:
                self._public_url = url
        self._emit_effective_state()

    def _cancel_retry_timer_locked(self) -> None:
        if self._retry_timer is not None:
            try:
                self._retry_timer.cancel()
            except Exception:
                pass
            self._retry_timer = None
        self._next_retry_seconds = 0

    def _cancel_events_locked(self) -> None:
        for attr in ("_watchdog_cancel", "_dns_cancel"):
            ev = getattr(self, attr)
            if ev is not None:
                ev.set()
                setattr(self, attr, None)

    def _read_pid_file(self) -> int | None:
        if not self._pid_file.is_file():
            return None
        try:
            raw = self._pid_file.read_text(encoding="utf-8").strip()
            if not raw:
                return None
            if raw.startswith("{"):
                data = json.loads(raw)
                return int(data.get("pid", 0)) or None
            return int(raw) or None
        except Exception:
            return None

    def _write_pid_file(self, pid: int) -> None:
        try:
            self._pid_file.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "pid": pid,
                "exe": "cloudflared.exe",
                "started_at": datetime.now().isoformat(timespec="seconds"),
            }
            self._pid_file.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:
            pass

    def _remove_pid_file(self, expected_pid: int | None = None) -> None:
        if not self._pid_file.is_file():
            return
        try:
            if expected_pid is not None:
                stored = self._read_pid_file()
                if stored is not None and stored != expected_pid:
                    return
            self._pid_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _cleanup_stale_pid_file(self, port: int | None = None) -> None:
        with self._lock:
            active_pid = self._proc.pid if self._proc is not None else None
        stale_pid = self._read_pid_file()
        if stale_pid is None:
            self._remove_pid_file()
        elif active_pid is None or stale_pid != active_pid:
            if _terminate_pid_if_tunnel_proc(stale_pid):
                self._log("info", f"Membersihkan proses tunnel sisa (PID {stale_pid}).")
            self._remove_pid_file(expected_pid=stale_pid)

        # Also clean orphan cloudflared.exe processes specifically targeting our loopback port
        # (never terminate unrelated user tunnels).
        if port:
            for proc_info in _list_cloudflared_processes():
                pid = proc_info["pid"]
                if pid == active_pid or pid == os.getpid():
                    continue
                if _cmdline_targets_port(proc_info["cmdline"], port):
                    if _terminate_pid_if_cloudflared(pid):
                        self._log("info", f"Membersihkan orphan cloudflared pada port {port} (PID {pid}).")

    def _pop_job_if_current(self, proc: subprocess.Popen, generation: int) -> int | None:
        """Atomically take ownership of self._job_handle so CloseHandle is never called twice."""
        with self._lock:
            if self._generation == generation and self._proc is proc:
                job = self._job_handle
                self._job_handle = None
                return job
        return None

    def snapshot(self) -> dict:
        with self._lock:
            pid = self._proc.pid if self._proc is not None else None
            uptime = 0
            if self._started_monotonic is not None and self._state in ("connecting", "connected"):
                uptime = max(0, int(time.monotonic() - self._started_monotonic))
            recommended = _recommended_action_for_category(self._error_category)
            eff_state = compute_effective_tunnel_state(self._state, self._dns_ready, self._dns_status)
            if not recommended and eff_state == "dns_error":
                recommended = _recommended_action_for_category("dns_nxdomain")
            elif not recommended and eff_state == "dns_pending":
                recommended = _recommended_action_for_category("dns")
            return {
                "state": self._state,
                "effective_state": eff_state,
                "provider": self._configured_provider,
                "active_provider": self._active_provider,
                "provider_label": provider_display_label(self._active_provider),
                "failover_active": self._failover_triggered,
                "ssh_available": bool(self._ssh_path),
                "tailscale_available": bool(self._tailscale_path),
                "action_url": self._tailscale_enable_url if self._active_provider == "tailscale" else "",
                "needs_action": bool(
                    self._active_provider == "tailscale"
                    and self._tailscale_enable_url
                    and not self._registered
                ),
                "public_url": self._public_url,
                "pending_url": self._pending_url,
                "error": self._error,
                "error_category": self._error_category,
                "protocol": self._protocol,
                "edge_ip_version": self._edge_ip_version,
                "binary_path": self._binary_path or "",
                "binary_source": self._binary_source,
                "binary_found": bool(self._binary_path),
                "dns_ready": self._dns_ready,
                "dns_status": self._dns_status,
                "dns_error": self._dns_error,
                "dns_checked_at": self._dns_checked_at,
                "retry_count": self._consecutive_failures,
                "max_retries": MAX_AUTO_RETRIES,
                "next_retry_seconds": self._next_retry_seconds,
                "metrics_url": self._metrics_url,
                "ready_connections": self._ready_connections,
                "diagnostics": {
                    "pid": pid,
                    "uptime_seconds": uptime,
                    "registered": self._registered,
                    "effective_state": eff_state,
                    "active_provider": self._active_provider,
                    "failover_active": self._failover_triggered,
                    "dns_ready": self._dns_ready,
                    "dns_status": self._dns_status,
                    "error_category": self._error_category,
                    "last_protocol": self._protocol,
                    "edge_ip_version": self._edge_ip_version,
                    "fallback_active": self._profile_index > 0 or self._failover_triggered,
                    "recommended_action": recommended,
                },
                "logs": list(self._logs),
            }

    def diagnose(self, port: int | None = None) -> dict:
        """Run factual local tunnel diagnostics (read-only, bounded timeouts, no secret leakage)."""
        binary, binary_source = locate_cloudflared(app_dir=self._app_dir, data_dir=self._data_dir)
        with self._lock:
            if binary != self._binary_path:
                self._cached_version = ""
            self._binary_path = binary
            self._binary_source = binary_source
            if binary and not self._cached_version:
                self._cached_version = get_cloudflared_version(binary)
            version = self._cached_version if binary else ""
            state = self._state
            protocol = self._protocol
            edge_ip_version = self._edge_ip_version
            public_url = self._public_url
            pending_url = self._pending_url
            active_pid = self._proc.pid if self._proc is not None else None
            metrics_url = self._metrics_url
            last_error_category = self._error_category
            last_error = self._error
            dns_ready = self._dns_ready
            dns_status = self._dns_status
            if port is None and self._last_launch is not None:
                port = self._last_launch[0]

        pid_file_pid = self._read_pid_file()
        procs = _list_cloudflared_processes()
        running_pids: list[dict] = []
        zombie_pids: list[int] = []

        live_pid_set = {p["pid"] for p in procs}
        if pid_file_pid is not None and pid_file_pid != active_pid and pid_file_pid in live_pid_set:
            zombie_pids.append(pid_file_pid)

        for p in procs:
            pid = p["pid"]
            is_managed = active_pid is not None and pid == active_pid
            targets_port = _cmdline_targets_port(p["cmdline"], port)
            if not is_managed and targets_port and pid not in zombie_pids:
                zombie_pids.append(pid)
            running_pids.append({
                "pid": pid,
                "is_managed": is_managed,
                "targets_port": targets_port,
                "cmd_summary": _summarize_cmdline(p["cmdline"]),
            })

        target_hosts = list(DIAG_DNS_HOSTS)
        active_url = public_url or pending_url
        active_host = _extract_hostname(active_url)
        if active_host and active_host not in target_hosts:
            target_hosts.append(active_host)

        dns_checks: dict[str, dict] = {}
        for host in target_hosts:
            ok, ips, err = _resolve_hostname_ipv4(host)
            dns_checks[host] = {"ok": ok, "ipv4": ips, "error": err}

        if active_host:
            dns_ready = bool(dns_checks[active_host]["ok"])
            dns_status = "ready" if dns_ready else "pending"

        port_listening = _check_port_listening(port)
        metrics_ready, ready_conns = _query_loopback_metrics_ready(metrics_url)
        net_traits = _detect_local_network_traits()

        if not binary:
            rec = _recommended_action_for_category("binary_missing")
        elif last_error_category:
            rec = _recommended_action_for_category(last_error_category)
        elif zombie_pids:
            rec = f"Terdeteksi proses cloudflared sisa (PID {zombie_pids}). Klik Restart Tunnel untuk membersihkan."
        elif port and not port_listening:
            rec = f"Server lokal di 127.0.0.1:{port} belum mendengarkan. Pastikan Relay aktif."
        elif not dns_checks["api.trycloudflare.com"]["ok"]:
            rec = "DNS api.trycloudflare.com gagal. Periksa koneksi internet, DNS lokal, atau Cloudflare WARP."
        elif active_host and not dns_ready:
            rec = (
                "Tunnel terdaftar, tetapi hostname trycloudflare.com belum teresolusi di DNS lokal. "
                "Tunggu propagasi 15-60 detik sebelum Restart (menghindari rate limit 429)."
            )
        elif net_traits["warp_dns_detected"] and not net_traits["ipv6_global_available"] and state != "connected":
            rec = "WARP DoH lokal terdeteksi tanpa IPv6 global. Relay akan mencoba fallback HTTP/2 IPv4 dan QUIC otomatis."
        elif state == "connected" and dns_ready:
            rec = "Tunnel sehat dan DNS publik teresolusi."
        else:
            rec = "Klik Restart Tunnel untuk memulai koneksi baru."

        ok = bool(
            binary
            and dns_checks["api.trycloudflare.com"]["ok"]
            and (not port or port_listening)
            and (state != "error")
        )

        return {
            "ok": ok,
            "checked_at": datetime.now().isoformat(timespec="seconds"),
            "state": state,
            "binary_found": bool(binary),
            "binary_path": binary or "",
            "binary_source": binary_source,
            "version": version,
            "protocol": protocol,
            "edge_ip_version": edge_ip_version,
            "public_url": public_url,
            "pending_url": pending_url,
            "dns_ready": dns_ready,
            "dns_status": dns_status,
            "pid_file_path": str(self._pid_file),
            "pid_file_pid": pid_file_pid,
            "active_pid": active_pid,
            "zombie_pids": zombie_pids,
            "running_pids": running_pids,
            "port": port,
            "port_listening": port_listening,
            "metrics_ready": metrics_ready,
            "ready_connections": ready_conns,
            "dns_checks": dns_checks,
            "proxy_env_detected": bool(net_traits["proxy_env_detected"]),
            "proxy_env_vars": list(net_traits["proxy_env_vars"]),
            "warp_dns_detected": bool(net_traits["warp_dns_detected"]),
            "ipv6_global_available": bool(net_traits["ipv6_global_available"]),
            "last_error_category": last_error_category,
            "last_error": last_error,
            "recommended_action": rec,
        }

    def start(
        self,
        port: int,
        named_tunnel_token: str = "",
        named_tunnel_hostname: str = "",
        provider: str = "auto",
    ) -> None:
        self.stop()
        clean_provider = (provider or "auto").strip().lower()
        if clean_provider not in VALID_TUNNEL_PROVIDERS:
            clean_provider = "auto"

        cf_bin, cf_src = locate_cloudflared(app_dir=self._app_dir, data_dir=self._data_dir)
        ssh_bin = find_ssh_binary()
        ts_bin = find_tailscale_binary()

        if named_tunnel_token.strip() and named_tunnel_hostname.strip():
            queue = ["cloudflare_named"]
        elif clean_provider == "auto":
            queue = []
            if cf_bin:
                queue.append("cloudflare")
            if ssh_bin:
                queue.extend(["pinggy", "localhost_run"])
            if not queue:
                queue = ["cloudflare"]
        else:
            queue = [clean_provider]

        with self._lock:
            self._stop_requested = False
            self._binary_path = cf_bin
            self._binary_source = cf_src
            self._ssh_path = ssh_bin
            self._tailscale_path = ts_bin
            self._tailscale_enable_url = ""
            self._configured_provider = clean_provider
            self._provider_queue = queue
            self._provider_idx = 0
            self._active_provider = queue[0]
            self._failover_triggered = False
            self._consecutive_failures = 0
            self._profile_index = 0
            self._next_retry_seconds = 0
            self._last_launch = (port, named_tunnel_token, named_tunnel_hostname, clean_provider)
        self._start_process(port, named_tunnel_token, named_tunnel_hostname)

    def _has_next_provider_locked(self) -> bool:
        return (self._provider_idx + 1) < len(self._provider_queue)

    def _failover_to_next_provider(self, generation: int, reason: str) -> bool:
        """Cleanly switch from a failing tunnel provider to the next provider in _provider_queue."""
        with self._lock:
            if (
                self._stop_requested
                or self._generation != generation
                or self._last_launch is None
                or not self._has_next_provider_locked()
            ):
                return False
            prev_provider = self._active_provider
            self._provider_idx += 1
            next_provider = self._provider_queue[self._provider_idx]
            self._active_provider = next_provider
            self._failover_triggered = True
            self._consecutive_failures = 0
            self._profile_index = 0
            self._cancel_retry_timer_locked()
            self._cancel_events_locked()
            # Bump generation so exiting old proc never schedules a duplicate retry.
            self._generation += 1
            proc = self._proc
            job_handle = self._job_handle
            self._proc = None
            self._job_handle = None
            port, token, hostname, _ = self._last_launch

        self._log(
            "info",
            f"{provider_display_label(prev_provider)} tidak tersedia ({reason}). "
            f"Beralih otomatis ke {provider_display_label(next_provider)}...",
        )
        self._terminate_proc_and_job(proc, job_handle)
        threading.Thread(
            target=self._start_process,
            args=(port, token, hostname),
            daemon=True,
        ).start()
        return True

    def _start_process(
        self,
        port: int,
        named_tunnel_token: str = "",
        named_tunnel_hostname: str = "",
    ) -> None:
        self._cleanup_stale_pid_file(port=port)

        binary, binary_source = locate_cloudflared(app_dir=self._app_dir, data_dir=self._data_dir)
        ssh_bin = find_ssh_binary()
        with self._lock:
            self._binary_path = binary
            self._binary_source = binary_source
            self._ssh_path = ssh_bin
            self._stop_requested = False
            self._cancel_retry_timer_locked()
            self._cancel_events_locked()
            self._generation += 1
            generation = self._generation
            active_provider = self._active_provider
            has_fallback = self._has_next_provider_locked()
            protocol, edge_ip_version = _select_fallback_profile(self._profile_index)
            self._protocol = protocol
            self._edge_ip_version = edge_ip_version
            self._pending_url = ""
            self._registered = False
            self._metrics_url = ""
            self._ready_connections = 0
            self._dns_ready = False
            self._dns_status = "idle"
            self._dns_error = ""
            self._dns_checked_at = ""
            self._started_monotonic = time.monotonic()
            self._timeout_triggered_gen = -1
            watchdog_cancel = threading.Event()
            dns_cancel = threading.Event()
            self._watchdog_cancel = watchdog_cancel
            self._dns_cancel = dns_cancel

        if active_provider == "tailscale":
            self._start_tailscale_process(port, generation, watchdog_cancel, dns_cancel)
            return

        if active_provider in ("pinggy", "localhost_run"):
            self._start_ssh_process(active_provider, port, generation, watchdog_cancel, dns_cancel)
            return

        if not binary:
            if has_fallback and self._failover_to_next_provider(generation, "cloudflared belum terpasang"):
                return
            msg = "cloudflared.exe tidak ditemukan. Pilih penyedia Pinggy/Otomatis atau install cloudflared."
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="binary_missing")
            return

        token = named_tunnel_token.strip()
        hostname = named_tunnel_hostname.strip().rstrip("/")
        # Standard cloudflared flags with loopback-only metrics; protocol/edge-ip-version
        # rotate safely across FALLBACK_PROFILES on retry.
        base_flags = [
            binary,
            "tunnel",
            "--no-autoupdate",
            "--no-prechecks",
            "--protocol",
            protocol,
            "--edge-ip-version",
            edge_ip_version,
            "--metrics",
            TUNNEL_METRICS_ADDR,
        ]
        proto_label = f"{protocol.upper()} IPv{edge_ip_version}" if edge_ip_version != "auto" else f"{protocol.upper()} auto"
        if token and hostname:
            if not hostname.startswith("https://"):
                hostname = f"https://{hostname}"
            cmd = [*base_flags, "run", "--token", token]
            mode_label = f"Named Tunnel ({hostname}, {proto_label})"
        else:
            cmd = [*base_flags, "--url", f"http://127.0.0.1:{port}"]
            mode_label = f"Quick Tunnel -> http://127.0.0.1:{port} ({proto_label})"

        self._set_state("connecting", error="", url="", error_category="")
        self._log("info", f"Memulai Cloudflare {mode_label}")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        job_handle = _create_kill_on_close_job()
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except Exception as exc:
            _close_job_handle(job_handle)
            msg = f"Gagal menjalankan cloudflared: {exc}"
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="binary_missing")
            return

        if job_handle and not _assign_proc_to_job(job_handle, proc):
            _close_job_handle(job_handle)
            job_handle = None

        self._write_pid_file(proc.pid)

        with self._lock:
            if self._stop_requested or self._generation != generation:
                should_abort = True
            else:
                self._proc = proc
                self._job_handle = job_handle
                should_abort = False

        if should_abort:
            self._terminate_proc_and_job(proc, job_handle)
            return

        self._reader_thread = threading.Thread(
            target=self._read_output,
            args=(proc, hostname if (token and hostname) else "", generation, watchdog_cancel, dns_cancel),
            daemon=True,
        )
        self._reader_thread.start()

        # Cancellable watchdog: fail over quickly in auto mode if primary provider stalls.
        timeout_sec = AUTO_FAILOVER_CONNECT_TIMEOUT_SECONDS if has_fallback else CONNECT_TIMEOUT_SECONDS

        def _connect_watchdog() -> None:
            woken = watchdog_cancel.wait(timeout_sec)
            if woken:
                return
            with self._lock:
                still_stuck = (
                    self._generation == generation
                    and self._proc is proc
                    and self._state == "connecting"
                    and not self._registered
                    and not self._stop_requested
                )
                if still_stuck:
                    self._timeout_triggered_gen = generation
                    self._error_category = "timeout"
            if still_stuck:
                if has_fallback and self._failover_to_next_provider(generation, f"timeout {int(timeout_sec)} dtk"):
                    return
                msg = (
                    f"Tunnel belum mendapat konfirmasi koneksi dalam {int(timeout_sec)} detik "
                    f"({proto_label}). Mencoba fallback otomatis..."
                )
                self._log("error", msg)
                job_to_close = self._pop_job_if_current(proc, generation)
                self._terminate_proc_and_job(proc, job_to_close)

        threading.Thread(target=_connect_watchdog, daemon=True).start()

    def _start_tailscale_process(
        self,
        port: int,
        generation: int,
        watchdog_cancel: threading.Event,
        dns_cancel: threading.Event,
    ) -> None:
        ts_bin = find_tailscale_binary()
        with self._lock:
            self._tailscale_path = ts_bin
            self._tailscale_enable_url = ""

        if not ts_bin:
            msg = (
                "Tailscale belum terpasang. Install gratis dari tailscale.com/download (atau winget install Tailscale.Tailscale), "
                "login 1x (Google/GitHub), lalu klik Restart Tunnel."
            )
            with self._lock:
                self._tailscale_enable_url = "https://tailscale.com/download/windows"
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="binary_missing")
            return

        status = inspect_tailscale_status(ts_bin)
        if not status.get("running"):
            bstate = str(status.get("backend_state") or "Stopped")
            msg = (
                f"Tailscale terpasang tetapi belum aktif/login (status: {bstate}). "
                "Buka aplikasi Tailscale di System Tray, login dengan akun Anda, lalu klik Restart Tunnel."
            )
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="auth_config")
            return

        ts_url = str(status.get("url") or "").strip().rstrip("/")
        if not ts_url:
            msg = (
                "MagicDNS / hostname .ts.net belum aktif pada akun Tailscale Anda. "
                "Aktifkan MagicDNS & HTTPS di Tailscale Admin Console, lalu klik Restart Tunnel."
            )
            with self._lock:
                self._tailscale_enable_url = "https://login.tailscale.com/admin/dns"
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="auth_config")
            return

        # Foreground mode (no --bg) so quitting/switching RelaySwitcher cleanly tears down the Funnel rule
        # without ever wiping unrelated user tailscale serve/funnel configs.
        cmd = [ts_bin, "funnel", "--https=443", "--yes", f"http://127.0.0.1:{port}"]
        with self._lock:
            if self._stop_requested or self._generation != generation:
                return
            self._protocol = "tailscale"
            self._edge_ip_version = "4"

        self._set_state("connecting", error="", url="", error_category="")
        self._log("info", f"Memulai Tailscale Funnel ({ts_url} -> http://127.0.0.1:{port})")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        job_handle = _create_kill_on_close_job()
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except Exception as exc:
            _close_job_handle(job_handle)
            msg = f"Gagal menjalankan tailscale funnel: {exc}"
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="process")
            return

        if job_handle and not _assign_proc_to_job(job_handle, proc):
            _close_job_handle(job_handle)
            job_handle = None

        self._write_pid_file(proc.pid)

        with self._lock:
            if self._stop_requested or self._generation != generation:
                should_abort = True
            else:
                self._proc = proc
                self._job_handle = job_handle
                should_abort = False

        if should_abort:
            self._terminate_proc_and_job(proc, job_handle)
            return

        self._reader_thread = threading.Thread(
            target=self._read_tailscale_output,
            args=(proc, ts_url, generation, watchdog_cancel, dns_cancel),
            daemon=True,
        )
        self._reader_thread.start()

        def _ts_watchdog() -> None:
            # Initial 25s check; if Tailscale printed a 1-click Funnel activation URL,
            # keep the process alive up to 180s total while the user approves in browser.
            waited = 0.0
            first_limit = 25.0
            extended_limit = 180.0
            while waited < extended_limit:
                step = 5.0 if waited >= first_limit else min(5.0, first_limit - waited)
                if watchdog_cancel.wait(step):
                    return
                waited += step
                with self._lock:
                    still_waiting = (
                        self._generation == generation
                        and self._proc is proc
                        and self._state == "connecting"
                        and not self._registered
                        and not self._stop_requested
                    )
                    has_enable_url = bool(self._tailscale_enable_url)
                if not still_waiting:
                    return
                if waited >= first_limit and not has_enable_url:
                    break
                if waited >= extended_limit:
                    break

            with self._lock:
                still_stuck = (
                    self._generation == generation
                    and self._proc is proc
                    and self._state == "connecting"
                    and not self._registered
                    and not self._stop_requested
                )
                has_enable_url = bool(self._tailscale_enable_url)
            if still_stuck:
                if has_enable_url:
                    msg = (
                        "Tailscale Funnel belum diaktifkan dalam 180 detik. "
                        "Klik tombol aktivasi di samping untuk menyetujui di browser, lalu klik Restart Tunnel."
                    )
                else:
                    msg = (
                        "Tailscale Funnel belum aktif dalam 25 detik. "
                        "Pastikan Funnel sudah diizinkan di Tailscale Admin Console lalu klik Restart Tunnel."
                    )
                    with self._lock:
                        if not self._tailscale_enable_url:
                            self._tailscale_enable_url = "https://login.tailscale.com/admin/dns"
                self._log("error", msg)
                job_to_close = self._pop_job_if_current(proc, generation)
                self._terminate_proc_and_job(proc, job_to_close)

        threading.Thread(target=_ts_watchdog, daemon=True).start()

    def _read_tailscale_output(
        self,
        proc: subprocess.Popen,
        expected_url: str,
        generation: int,
        watchdog_cancel: threading.Event,
        dns_cancel: threading.Event,
    ) -> None:
        assert proc.stdout is not None
        ready_seen = False
        connected_at: float | None = None
        enable_url = ""
        fatal_msg = ""

        def _mark_ready(url: str) -> None:
            nonlocal ready_seen, connected_at
            if ready_seen:
                return
            ready_seen = True
            connected_at = time.monotonic()
            watchdog_cancel.set()
            with self._lock:
                if self._stop_requested or self._generation != generation or self._proc is not proc:
                    return
                self._registered = True
                self._ready_connections = 1
                self._tailscale_enable_url = ""
                self._error = ""
            self._emit_effective_state(force=True)
            threading.Thread(
                target=self._verify_dns_and_mark_connected,
                args=(url, generation, dns_cancel),
                daemon=True,
            ).start()

        try:
            for raw_line in proc.stdout:
                line = ANSI_ESCAPE_RE.sub("", raw_line).strip()
                if not line:
                    continue
                lower = line.lower()
                is_err = any(k in lower for k in ("error", "failed", "not enabled", "denied", "access is denied"))
                self._log("error" if is_err else "info", line[:220])

                en_match = TAILSCALE_ENABLE_RE.search(line)
                if en_match:
                    enable_url = en_match.group(0).rstrip(".,])")
                    should_emit = False
                    with self._lock:
                        if self._generation == generation:
                            self._tailscale_enable_url = enable_url
                            if not ready_seen:
                                self._error = (
                                    "Klik tombol di samping untuk mengaktifkan Tailscale Funnel di browser (1x saja). "
                                    "Relay otomatis terhubung begitu Anda menyetujui."
                                )
                                should_emit = True
                    if should_emit:
                        self._emit_effective_state(force=True)

                if any(k in lower for k in ("funnel is not enabled", "enable funnel", "to allow funnel", "not enabled on your tailnet")):
                    fatal_msg = (
                        "Tailscale Funnel belum diaktifkan di akun Tailscale Anda. "
                        "Buka tautan aktivasi 1-klik di samping, aktifkan Funnel, lalu klik Restart Tunnel."
                    )
                elif "access is denied" in lower or "requires administrator" in lower:
                    fatal_msg = (
                        "Tailscale CLI memerlukan izin administrator di Windows untuk mengubah Funnel. "
                        "Jalankan 1x `tailscale set --operator=$env:USERNAME` di PowerShell Admin agar Relay bisa mengontrol Funnel tanpa Admin."
                    )

                if not ready_seen:
                    m_ts = TS_NET_URL_RE.search(line)
                    if m_ts or "available on the internet" in lower or "press ctrl+c to exit" in lower:
                        live_url = m_ts.group(0).rstrip("/") if m_ts else expected_url
                        _mark_ready(live_url)
        finally:
            watchdog_cancel.set()
            dns_cancel.set()
            try:
                if proc.poll() is None:
                    proc.wait(timeout=2)
            except Exception:
                pass
            code = proc.poll()
            job_to_close: int | None = None
            with self._lock:
                was_stopped = self._stop_requested
                is_current = self._generation == generation and self._proc is proc
                if is_current:
                    self._proc = None
                    job_to_close = self._job_handle
                    self._job_handle = None
                    self._ready_connections = 0
                    self._registered = False
                    if (
                        ready_seen
                        and connected_at is not None
                        and (time.monotonic() - connected_at) >= HEALTHY_UPTIME_RESET_SECONDS
                    ):
                        self._consecutive_failures = 0
            _close_job_handle(job_to_close)
            self._remove_pid_file(expected_pid=proc.pid)

            if is_current and not was_stopped:
                if fatal_msg or enable_url:
                    final_err = fatal_msg or (
                        "Aktifkan Tailscale Funnel pada tautan konfirmasi Tailscale, lalu klik Restart Tunnel."
                    )
                    self._log("error", final_err)
                    self._set_state("error", error=final_err, url="", error_category="auth_config")
                else:
                    self._schedule_retry(generation, code, "process", f"tailscale exit {code}")

    def _start_ssh_process(
        self,
        active_provider: str,
        port: int,
        generation: int,
        watchdog_cancel: threading.Event,
        dns_cancel: threading.Event,
    ) -> None:
        ssh_bin = self._ssh_path or find_ssh_binary()
        with self._lock:
            has_fallback = self._has_next_provider_locked()
        if not ssh_bin:
            if has_fallback and self._failover_to_next_provider(generation, "OpenSSH tidak ditemukan"):
                return
            msg = "OpenSSH (ssh.exe) tidak ditemukan di sistem. Pilih penyedia Cloudflare atau aktifkan OpenSSH Windows."
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="binary_missing")
            return

        known_hosts_path = Path(self._data_dir).resolve() / "tunnel_known_hosts"
        try:
            known_hosts_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        base_ssh = [
            ssh_bin,
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={known_hosts_path}",
            "-o", "BatchMode=yes",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=30",
            "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=10",
            "-T",
        ]

        if active_provider == "pinggy":
            key_path = _ensure_tunnel_ssh_key(self._data_dir)
            if not key_path:
                if has_fallback and self._failover_to_next_provider(generation, "gagal membuat kunci SSH lokal"):
                    return
                msg = "Gagal menyiapkan kunci SSH lokal untuk Pinggy."
                self._log("error", msg)
                self._set_state("error", error=msg, url="", error_category="process")
                return
            cmd = [
                *base_ssh,
                "-o", "IdentitiesOnly=yes",
                "-i", key_path,
                "-p", "443",
                f"-R0:127.0.0.1:{port}",
                "a.pinggy.io",
            ]
            proto_name = "ssh-443"
            mode_label = f"Pinggy HTTPS (Port 443) -> http://127.0.0.1:{port}"
        else:
            cmd = [
                *base_ssh,
                "-o", "PubkeyAuthentication=no",
                "-R", f"80:127.0.0.1:{port}",
                "nokey@localhost.run",
            ]
            proto_name = "ssh-22"
            mode_label = f"localhost.run HTTPS (SSH) -> http://127.0.0.1:{port}"

        with self._lock:
            if self._stop_requested or self._generation != generation:
                return
            self._protocol = proto_name
            self._edge_ip_version = "4"

        self._set_state("connecting", error="", url="", error_category="")
        self._log("info", f"Memulai {mode_label}")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        job_handle = _create_kill_on_close_job()
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except Exception as exc:
            _close_job_handle(job_handle)
            if has_fallback and self._failover_to_next_provider(generation, str(exc)[:60]):
                return
            msg = f"Gagal menjalankan OpenSSH untuk {provider_display_label(active_provider)}: {exc}"
            self._log("error", msg)
            self._set_state("error", error=msg, url="", error_category="process")
            return

        if job_handle and not _assign_proc_to_job(job_handle, proc):
            _close_job_handle(job_handle)
            job_handle = None

        self._write_pid_file(proc.pid)

        with self._lock:
            if self._stop_requested or self._generation != generation:
                should_abort = True
            else:
                self._proc = proc
                self._job_handle = job_handle
                should_abort = False

        if should_abort:
            self._terminate_proc_and_job(proc, job_handle)
            return

        self._reader_thread = threading.Thread(
            target=self._read_ssh_output,
            args=(proc, active_provider, generation, watchdog_cancel, dns_cancel),
            daemon=True,
        )
        self._reader_thread.start()

        timeout_sec = AUTO_FAILOVER_CONNECT_TIMEOUT_SECONDS if has_fallback else 22.0

        def _ssh_watchdog() -> None:
            if watchdog_cancel.wait(timeout_sec):
                return
            with self._lock:
                still_stuck = (
                    self._generation == generation
                    and self._proc is proc
                    and self._state == "connecting"
                    and not self._registered
                    and not self._stop_requested
                )
                if still_stuck:
                    self._timeout_triggered_gen = generation
                    self._error_category = "timeout"
            if still_stuck:
                if has_fallback and self._failover_to_next_provider(generation, f"timeout {int(timeout_sec)} dtk"):
                    return
                self._log("error", f"{provider_display_label(active_provider)} timeout setelah {int(timeout_sec)} detik.")
                job_to_close = self._pop_job_if_current(proc, generation)
                self._terminate_proc_and_job(proc, job_to_close)

        threading.Thread(target=_ssh_watchdog, daemon=True).start()

    def _read_ssh_output(
        self,
        proc: subprocess.Popen,
        active_provider: str,
        generation: int,
        watchdog_cancel: threading.Event,
        dns_cancel: threading.Event,
    ) -> None:
        assert proc.stdout is not None
        url_re = PINGGY_URL_RE if active_provider == "pinggy" else LHR_URL_RE
        seen_urls: list[str] = []
        url_selected = False
        connected_at: float | None = None
        last_err_snippet = ""
        fallback_timer: threading.Timer | None = None

        def _commit_ssh_url(chosen: str) -> None:
            nonlocal url_selected, connected_at
            if url_selected or not chosen:
                return
            url_selected = True
            connected_at = time.monotonic()
            watchdog_cancel.set()
            host = _extract_hostname(chosen)
            with self._lock:
                if self._stop_requested or self._generation != generation or self._proc is not proc or self._registered:
                    return
                self._registered = True
                self._ready_connections = 1
                self._pending_url = chosen
                self._dns_status = "propagating"
            ok, ips, err = _resolve_hostname_ipv4(host)
            checked_at = datetime.now().isoformat(timespec="seconds")
            if not ok and active_provider == "localhost_run" and err == "local_sinkhole":
                doh_ok, doh_ip = _check_google_doh(host)
                if doh_ok:
                    ok = True
                    ips = [doh_ip]
                    self._log(
                        "info",
                        f"DNS global {host} aktif ({doh_ip}); resolver lokal WARP menyaring .lhr.life tetapi Gemini tetap dapat mengaksesnya.",
                    )
            with self._lock:
                if self._stop_requested or self._generation != generation:
                    return
                self._dns_checked_at = checked_at
                if ok:
                    self._dns_ready = True
                    self._dns_status = "ready"
                    self._dns_error = ""
                    self._pending_url = ""
                else:
                    self._dns_ready = False
                    self._dns_status = "pending"
                    self._dns_error = err or "DNS belum teresolusi"
            if ok:
                self._log("info", f"{provider_display_label(active_provider)} aktif: {chosen} ({ips[0]}).")
                self._set_state("connected", error="", url=chosen, error_category="")
            else:
                if self._failover_to_next_provider(generation, f"DNS {host} tidak teresolusi ({err})"):
                    return
                self._log("info", f"{provider_display_label(active_provider)} aktif namun DNS {host} belum siap ({err}).")
                self._set_state("connected", error="", url=chosen, error_category="")

        try:
            for raw_line in proc.stdout:
                line = ANSI_ESCAPE_RE.sub("", raw_line).strip()
                if not line:
                    continue
                lower = line.lower()
                # Skip noisy ASCII QR / banner lines and Pinggy byte-counter telemetry
                if len(line) > 40 and all(ch in " #█▀▄▌▐░▒▓─│┌┐└┘" for ch in line):
                    continue
                if re.match(r"^RB:\s*\d+,\s*SB:\s*\d+", line):
                    continue
                is_err = any(k in lower for k in ("permission denied", "connection refused", "timed out", "failed", "error"))
                if "permanently added" not in lower:
                    self._log("error" if is_err else "info", line[:220])
                if is_err:
                    last_err_snippet = line[:140]

                if not url_selected:
                    for m in url_re.finditer(line):
                        cand = m.group(0).rstrip(".,])")
                        if cand not in seen_urls:
                            seen_urls.append(cand)
                    if seen_urls:
                        if active_provider == "pinggy":
                            # Prefer *.free.pinggy.net immediately; if only *.pinggy-free.link seen, wait 2.5s
                            pref = next((u for u in seen_urls if ".free.pinggy.net" in u.lower()), "")
                            if pref:
                                if fallback_timer is not None:
                                    fallback_timer.cancel()
                                threading.Thread(target=_commit_ssh_url, args=(pref,), daemon=True).start()
                            elif fallback_timer is None:
                                fallback_timer = threading.Timer(
                                    2.5,
                                    lambda: _commit_ssh_url(pick_preferred_pinggy_url(seen_urls)),
                                )
                                fallback_timer.daemon = True
                                fallback_timer.start()
                        else:
                            threading.Thread(target=_commit_ssh_url, args=(seen_urls[0],), daemon=True).start()
        finally:
            if fallback_timer is not None:
                fallback_timer.cancel()
            watchdog_cancel.set()
            dns_cancel.set()
            try:
                if proc.poll() is None:
                    proc.wait(timeout=2)
            except Exception:
                pass
            code = proc.poll()
            job_to_close: int | None = None
            timeout_triggered = False
            with self._lock:
                was_stopped = self._stop_requested
                is_current = self._generation == generation and self._proc is proc
                if is_current:
                    self._proc = None
                    job_to_close = self._job_handle
                    self._job_handle = None
                    self._ready_connections = 0
                    self._registered = False
                    timeout_triggered = self._timeout_triggered_gen == generation
                    if (
                        url_selected
                        and connected_at is not None
                        and (time.monotonic() - connected_at) >= HEALTHY_UPTIME_RESET_SECONDS
                    ):
                        self._consecutive_failures = 0
            _close_job_handle(job_to_close)
            self._remove_pid_file(expected_pid=proc.pid)

            if is_current and not was_stopped:
                if not url_selected and self._failover_to_next_provider(generation, last_err_snippet or f"exit {code}"):
                    return
                cat = "timeout" if timeout_triggered else "network"
                self._schedule_retry(generation, code, cat, last_err_snippet[:90])

    def _terminate_proc_and_job(self, proc: subprocess.Popen | None, job_handle: int | None) -> None:
        pid = proc.pid if proc is not None else None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=4)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
        _close_job_handle(job_handle)
        if pid is not None:
            self._remove_pid_file(expected_pid=pid)

    def _verify_dns_and_mark_connected(
        self,
        target_url: str,
        generation: int,
        dns_cancel: threading.Event,
    ) -> None:
        """Verify DNS propagation via non-poisoning DoH (for trycloudflare.com) before reporting ready."""
        host = _extract_hostname(target_url)
        is_quick_cf = host.endswith(".trycloudflare.com")
        with self._lock:
            if self._stop_requested or self._generation != generation:
                return
            self._pending_url = target_url
            self._dns_status = "propagating"
            self._dns_ready = False
            self._dns_error = ""
        # Surface honest dns_pending immediately while Cloudflare's queue publishes the record.
        self._set_state("connected", error="", url=target_url, error_category="")

        # Give Cloudflare a clean head start before the first DoH check (zero local DNS poisoning).
        if dns_cancel.wait(DNS_INITIAL_DELAY_SECONDS):
            return

        resolved = False
        last_err = ""
        for _idx, wait_next in enumerate((*DNS_VERIFY_DELAYS, 0.0)):
            if dns_cancel.is_set():
                return
            ok, ips, err = _probe_dns_non_poisoning(host, prefer_doh=is_quick_cf)
            checked_at = datetime.now().isoformat(timespec="seconds")
            with self._lock:
                if self._stop_requested or self._generation != generation:
                    return
                self._dns_checked_at = checked_at
                if ok:
                    self._dns_ready = True
                    self._dns_status = "ready"
                    self._dns_error = ""
                    self._pending_url = ""
                    resolved = True
                else:
                    last_err = err
                    self._dns_error = err
            if resolved:
                src_note = "dns.google" if is_quick_cf else "DNS"
                self._log("info", f"DNS terverifikasi ({src_note}) untuk {host} ({ips[0]}).")
                self._set_state("connected", error="", url=target_url, error_category="")
                return
            if wait_next > 0 and dns_cancel.wait(wait_next):
                return

        # Still unresolved after ~38s grace window: in Auto mode with a fallback provider available,
        # fail over cleanly so the user is not stuck waiting minutes during Cloudflare peak hours.
        with self._lock:
            if self._stop_requested or self._generation != generation:
                return
            can_failover = self._has_next_provider_locked() and self._active_provider == "cloudflare"
        if can_failover:
            reason = (
                "antrean DNS Cloudflare >38 dtk (NXDOMAIN)"
                if last_err == "NXDOMAIN"
                else f"DNS belum propagasi >38 dtk ({last_err})"
            )
            if self._failover_to_next_provider(generation, reason):
                return

        # Explicit Cloudflare / last provider: NEVER kill or restart (would reset DNS queue to 0).
        # Stay in calm amber dns_pending and poll dns.google patiently up to ~10 minutes.
        with self._lock:
            if self._stop_requested or self._generation != generation:
                return
            self._dns_ready = False
            self._dns_status = "pending"
            self._dns_error = (
                "Antrean DNS Cloudflare masih berlangsung (jangan klik Restart agar antrean tidak reset)."
                if is_quick_cf
                else (last_err or "DNS belum teresolusi")
            )
            metrics_url = self._metrics_url
        _, conns = _query_loopback_metrics_ready(metrics_url)
        if conns:
            with self._lock:
                self._ready_connections = conns
        warn_msg = (
            f"Tunnel terdaftar, tetapi antrean DNS {host} di Cloudflare masih menunggu ({last_err}). "
            "JANGAN klik Restart Tunnel; Relay terus mengecek lewat dns.google tanpa meracuni cache lokal."
            if is_quick_cf
            else f"Tunnel terdaftar, tetapi DNS {host} belum propagasi ({last_err}). Mengecek ulang di latar belakang."
        )
        self._log("info", warn_msg)
        self._emit_effective_state()

        # Patient non-poisoning DoH background re-checks (up to ~10 min for Cloudflare Quick peak hours).
        for delay in DNS_BG_RECHECK_INTERVALS:
            if dns_cancel.wait(delay):
                return
            ok, ips, err = _probe_dns_non_poisoning(host, prefer_doh=is_quick_cf)
            checked_at = datetime.now().isoformat(timespec="seconds")
            with self._lock:
                if self._stop_requested or self._generation != generation:
                    return
                self._dns_checked_at = checked_at
                if ok:
                    self._dns_ready = True
                    self._dns_status = "ready"
                    self._dns_error = ""
                    self._pending_url = ""
                    src_note = "dns.google" if is_quick_cf else "DNS"
                    self._log("info", f"DNS akhirnya terbit ({src_note}) untuk {host} ({ips[0]}).")
                    self._emit_effective_state()
                    return
                self._dns_error = (
                    "Antrean DNS Cloudflare masih menunggu (jangan restart)..."
                    if is_quick_cf
                    else err
                )

        # Only after exhausting the full ~10 minute patient window, flag dns_error.
        with self._lock:
            if self._stop_requested or self._generation != generation or self._dns_ready:
                return
            self._dns_status = "nxdomain"
            self._dns_error = "Antrean DNS Cloudflare tidak terbit setelah ~10 menit (NXDOMAIN)."
            self._log(
                "error",
                f"DNS {host} tidak terbit setelah ~10 menit. Klik Restart Tunnel atau pilih Tailscale Funnel / Pinggy.",
            )
        self._emit_effective_state()

    def _schedule_retry(
        self,
        generation: int,
        exit_code: int | None,
        error_category: str,
        error_detail: str = "",
    ) -> None:
        with self._lock:
            if self._stop_requested or self._generation != generation or self._last_launch is None:
                return
            can_failover = self._has_next_provider_locked()
            self._consecutive_failures += 1
            attempt = self._consecutive_failures
            launch_args = self._last_launch
            category = error_category or "process"
            # Rotate transport/edge-ip-version on transport-related failures.
            if category in ("timeout", "network", "edge", "process"):
                self._profile_index = (self._profile_index + 1) % len(FALLBACK_PROFILES)
            next_proto, next_v = _select_fallback_profile(self._profile_index)

        if can_failover and (category in ("rate_limit", "binary_missing", "timeout") or attempt >= 2):
            if self._failover_to_next_provider(generation, f"{category} (exit {exit_code})"):
                return

        if attempt > MAX_AUTO_RETRIES:
            hint = _recommended_action_for_category(category)
            msg = (
                f"Cloudflare Tunnel berhenti [{category}] (exit code {exit_code}) "
                f"setelah {MAX_AUTO_RETRIES} percobaan ulang. {hint}"
            ).strip()
            self._log("error", msg)
            with self._lock:
                self._next_retry_seconds = 0
            self._set_state("error", error=msg, url="", error_category=category)
            return

        delay = _compute_backoff_seconds(attempt, category)
        delay_int = int(round(delay))
        proto_hint = f"{next_proto.upper()}/IPv{next_v}" if next_v != "auto" else f"{next_proto.upper()}/auto"
        detail_suffix = f" ({error_detail})" if error_detail else ""
        msg = (
            f"Cloudflare Tunnel terputus [{category}]{detail_suffix} (exit code {exit_code}). "
            f"Retry otomatis ke {proto_hint} dalam {delay_int} detik ({attempt}/{MAX_AUTO_RETRIES})..."
        )
        self._log("error", msg)
        with self._lock:
            self._next_retry_seconds = delay_int
        self._set_state("error", error=msg, url="", error_category=category)

        def _do_retry() -> None:
            with self._lock:
                if self._stop_requested or self._generation != generation:
                    return
                self._retry_timer = None
                self._next_retry_seconds = 0
            port, token, hostname = launch_args[0], launch_args[1], launch_args[2]
            self._start_process(port, token, hostname)

        timer = threading.Timer(delay, _do_retry)
        timer.daemon = True
        with self._lock:
            if self._stop_requested or self._generation != generation:
                return
            self._cancel_retry_timer_locked()
            self._next_retry_seconds = delay_int
            self._retry_timer = timer
        timer.start()

    def _read_output(
        self,
        proc: subprocess.Popen,
        fixed_hostname: str,
        generation: int,
        watchdog_cancel: threading.Event,
        dns_cancel: threading.Event,
    ) -> None:
        assert proc.stdout is not None
        registered_seen = False
        dns_started = False
        pending_url = ""
        connected_at: float | None = None
        fatal_config_error = ""
        last_err_category = ""
        last_err_snippet = ""

        def _begin_dns_verify(url: str) -> None:
            nonlocal dns_started, connected_at
            if dns_started:
                return
            dns_started = True
            connected_at = time.monotonic()
            watchdog_cancel.set()
            threading.Thread(
                target=self._verify_dns_and_mark_connected,
                args=(url, generation, dns_cancel),
                daemon=True,
            ).start()

        try:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line:
                    continue
                if set(line) <= set("+|- "):
                    continue
                lower = line.lower()
                is_err = " err " in lower or "error" in lower or "failed" in lower
                self._log("error" if is_err else "info", line)

                if "metrics server" in lower:
                    mm = METRICS_ADDR_RE.search(line)
                    if mm:
                        metrics_url = f"http://127.0.0.1:{mm.group(1)}"
                        with self._lock:
                            if self._generation == generation and self._proc is proc:
                                self._metrics_url = metrics_url

                if is_err:
                    cat, _ = classify_tunnel_error(line)
                    if cat == "auth_config":
                        fatal_config_error = "Cloudflare Tunnel Token tidak valid. Periksa kembali di menu Pengaturan."
                    if cat:
                        # Preserve high-signal categories (auth_config/rate_limit beat all others;
                        # dns/timeout/edge/origin/network beat generic process).
                        if cat in ("auth_config", "rate_limit") or not last_err_category or (
                            last_err_category == "process" and cat != "process"
                        ):
                            last_err_category = cat
                            last_err_snippet = line[:140]

                if not fixed_hostname and not pending_url:
                    match = TRYCLOUDFLARE_RE.search(line)
                    if match:
                        pending_url = match.group(0).rstrip("/")
                        with self._lock:
                            if self._generation == generation and self._proc is proc:
                                self._pending_url = pending_url
                        if registered_seen:
                            _begin_dns_verify(pending_url)

                if "registered tunnel connection" in lower:
                    registered_seen = True
                    with self._lock:
                        if self._generation == generation and self._proc is proc:
                            self._registered = True
                            self._ready_connections = max(1, self._ready_connections + 1)
                            if self._error_category in ("network", "timeout", "dns"):
                                self._error_category = ""
                    target_url = fixed_hostname or pending_url
                    if target_url:
                        _begin_dns_verify(target_url)

                elif registered_seen and any(
                    k in lower for k in ("unregistered tunnel connection", "lost connection", "serve tunnel error")
                ):
                    with self._lock:
                        metrics_url = self._metrics_url
                    _, conns = _query_loopback_metrics_ready(metrics_url)
                    with self._lock:
                        if self._generation == generation and self._proc is proc:
                            self._ready_connections = conns
                            if conns == 0:
                                self._error_category = "network"
        finally:
            watchdog_cancel.set()
            dns_cancel.set()
            try:
                if proc.poll() is None:
                    proc.wait(timeout=2)
            except Exception:
                pass
            code = proc.poll()

            job_to_close: int | None = None
            timeout_triggered = False
            with self._lock:
                was_stopped = self._stop_requested
                is_current = self._generation == generation and self._proc is proc
                if is_current:
                    self._proc = None
                    job_to_close = self._job_handle
                    self._job_handle = None
                    self._ready_connections = 0
                    self._registered = False
                    timeout_triggered = self._timeout_triggered_gen == generation
                    if (
                        registered_seen
                        and connected_at is not None
                        and (time.monotonic() - connected_at) >= HEALTHY_UPTIME_RESET_SECONDS
                    ):
                        self._consecutive_failures = 0

            _close_job_handle(job_to_close)
            self._remove_pid_file(expected_pid=proc.pid)

            if is_current and not was_stopped:
                if fatal_config_error:
                    self._log("error", fatal_config_error)
                    self._set_state("error", error=fatal_config_error, url="", error_category="auth_config")
                else:
                    cat = "timeout" if timeout_triggered else (last_err_category or "process")
                    detail = "connect timeout" if timeout_triggered else ""
                    if not detail and last_err_snippet:
                        detail = last_err_snippet[:90]
                    self._schedule_retry(generation, code, cat, detail)

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
            self._generation += 1
            self._cancel_retry_timer_locked()
            self._cancel_events_locked()
            proc = self._proc
            job_handle = self._job_handle
            self._proc = None
            self._job_handle = None
            self._pending_url = ""
            self._registered = False
            self._metrics_url = ""
            self._ready_connections = 0
            self._dns_ready = False
            self._dns_status = "idle"
            self._dns_error = ""
            self._dns_checked_at = ""
            self._started_monotonic = None

        if proc is not None or job_handle is not None:
            self._terminate_proc_and_job(proc, job_handle)
            if proc is not None:
                self._log("info", "Cloudflare Tunnel dihentikan.")
        self._set_state("stopped", error="", url="", error_category="")
