"""Reproducible Windows build script for RelaySwitcher.

Builds:
  1. Generates Windows VSVersionInfo resource (build/file_version_info.txt)
  2. Stages official cloudflared.exe into build/vendor/bin/cloudflared.exe (gitignored)
  3. Runs PyInstaller onedir bundle into dist/RelaySwitcher/
  4. Packages portable archive dist/RelaySwitcher-<version>-win64-portable.zip
  5. Compiles Inno Setup installer dist/RelaySwitcher-Setup-<version>-win64.exe (when ISCC.exe is found)
  6. Generates checksum manifest dist/SHA256SUMS.txt
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tomllib
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "packaging" / "RelaySwitcher.spec"
ISS_PATH = ROOT / "packaging" / "RelaySwitcher.iss"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"
VENDOR_CLOUDFLARED = BUILD_DIR / "vendor" / "bin" / "cloudflared.exe"

CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
)
ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
MIN_CLOUDFLARED_BYTES = 1_000_000

EXCLUDED_NAMES = {
    "hub.db",
    "hub.db-wal",
    "hub.db-shm",
    "hub.db-journal",
    "config.json",
    "bridge_state.json",
    "cloudflared.pid",
    "relay-app.log",
}


class _AllowlistedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in ALLOWED_DOWNLOAD_HOSTS:
            raise RuntimeError(f"Blocked redirect to disallowed host: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_version() -> str:
    pyproject = ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    version = str(data.get("project", {}).get("version", "")).strip()
    if not version:
        raise RuntimeError("Could not read [project].version from pyproject.toml")
    return version


def find_iscc() -> Path | None:
    on_path = shutil.which("ISCC.exe") or shutil.which("iscc")
    if on_path:
        return Path(on_path)
    candidates = [
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def find_local_cloudflared(explicit: str = "") -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    on_path = shutil.which("cloudflared.exe") or shutil.which("cloudflared")
    if on_path:
        return Path(on_path)
    candidates = [
        Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
        Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "cloudflared" / "cloudflared.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "cloudflared" / "cloudflared.exe",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def verify_cloudflared_binary(exe_path: Path) -> str:
    if not exe_path.is_file():
        raise RuntimeError(f"cloudflared binary not found: {exe_path}")
    size = exe_path.stat().st_size
    if size < MIN_CLOUDFLARED_BYTES:
        raise RuntimeError(f"cloudflared binary unexpectedly small ({size} bytes): {exe_path}")
    with exe_path.open("rb") as fh:
        magic = fh.read(2)
    if magic != b"MZ":
        raise RuntimeError(f"cloudflared binary missing Windows PE MZ header: {exe_path}")
    proc = subprocess.run(
        [str(exe_path), "--version"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"cloudflared --version failed (exit {proc.returncode}): {proc.stderr.strip()}")
    return (proc.stdout or proc.stderr).strip()


def download_official_cloudflared(dest: Path) -> None:
    parsed = urllib.parse.urlparse(CLOUDFLARED_URL)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in ALLOWED_DOWNLOAD_HOSTS:
        raise RuntimeError(f"Invalid cloudflared download URL: {CLOUDFLARED_URL}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".exe.tmp")
    opener = urllib.request.build_opener(_AllowlistedRedirectHandler())
    req = urllib.request.Request(CLOUDFLARED_URL, headers={"User-Agent": "RelaySwitcher-Builder/1.0"})
    print(f"Downloading official cloudflared from {CLOUDFLARED_URL} ...")
    with opener.open(req, timeout=120) as resp, tmp.open("wb") as fh:
        shutil.copyfileobj(resp, fh)
    ver = verify_cloudflared_binary(tmp)
    os.replace(tmp, dest)
    print(f"Staged downloaded cloudflared: {ver}")


def stage_cloudflared(*, explicit_path: str = "", allow_download: bool = False, skip: bool = False) -> Path | None:
    if skip:
        print("Skipping cloudflared bundling (--skip-cloudflared).")
        return None
    if VENDOR_CLOUDFLARED.is_file() and not explicit_path:
        try:
            ver = verify_cloudflared_binary(VENDOR_CLOUDFLARED)
            print(f"Using already-staged cloudflared: {ver}")
            return VENDOR_CLOUDFLARED
        except RuntimeError:
            VENDOR_CLOUDFLARED.unlink(missing_ok=True)
    local = find_local_cloudflared(explicit_path)
    if local is not None:
        VENDOR_CLOUDFLARED.parent.mkdir(parents=True, exist_ok=True)
        tmp = VENDOR_CLOUDFLARED.with_suffix(".exe.tmp")
        shutil.copy2(local, tmp)
        ver = verify_cloudflared_binary(tmp)
        os.replace(tmp, VENDOR_CLOUDFLARED)
        print(f"Staged local cloudflared from {local}: {ver}")
        return VENDOR_CLOUDFLARED
    if allow_download:
        download_official_cloudflared(VENDOR_CLOUDFLARED)
        return VENDOR_CLOUDFLARED
    print("WARNING: cloudflared.exe not found locally; pass --download-cloudflared or --cloudflared-path to bundle it.")
    return None


def generate_version_info(version: str) -> Path:
    packaging_dir = str(ROOT / "packaging")
    if packaging_dir not in sys.path:
        sys.path.insert(0, packaging_dir)
    from version_info import write_version_info

    out = write_version_info(BUILD_DIR / "file_version_info.txt", version=version)
    print(f"Generated Windows version info: {out}")
    return out


def run_pyinstaller(clean: bool = False) -> Path:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm"]
    if clean:
        cmd.append("--clean")
    cmd += [
        "--distpath",
        str(DIST_DIR),
        "--workpath",
        str(BUILD_DIR / "pyinstaller"),
        str(SPEC_PATH),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT), check=True)
    bundle_dir = DIST_DIR / "RelaySwitcher"
    exe_path = bundle_dir / "RelaySwitcher.exe"
    if not exe_path.is_file():
        raise RuntimeError(f"Expected executable not found: {exe_path}")
    return bundle_dir


def create_portable_zip(bundle_dir: Path, version: str) -> Path:
    zip_path = DIST_DIR / f"RelaySwitcher-{version}-win64-portable.zip"
    if zip_path.exists():
        zip_path.unlink()
    prefix = f"RelaySwitcher-{version}"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(bundle_dir.rglob("*")):
            if not file_path.is_file():
                continue
            if file_path.name in EXCLUDED_NAMES or file_path.suffix.lower() in {".log", ".pid"}:
                continue
            rel = file_path.relative_to(bundle_dir).as_posix()
            zf.write(file_path, arcname=f"{prefix}/{rel}")
    print(f"Created portable zip: {zip_path} ({zip_path.stat().st_size:,} bytes)")
    return zip_path


def run_inno_setup(iscc: Path, bundle_dir: Path, version: str) -> Path:
    cmd = [
        str(iscc),
        f"/DAppVersion={version}",
        f"/DDistDir={bundle_dir}",
        f"/DOutputDir={DIST_DIR}",
    ]
    sign_cmd = os.environ.get("INNO_SIGNTOOL_CMD", "").strip()
    if sign_cmd:
        cmd.append(f"/DSignToolCmd={sign_cmd}")
    cmd.append(str(ISS_PATH))
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(ROOT / "packaging"), check=True)
    installer = DIST_DIR / f"RelaySwitcher-Setup-{version}-win64.exe"
    if not installer.is_file():
        raise RuntimeError(f"Expected installer not found: {installer}")
    print(f"Created installer: {installer} ({installer.stat().st_size:,} bytes)")
    return installer


def write_checksums(artifacts: list[Path]) -> Path:
    sums_path = DIST_DIR / "SHA256SUMS.txt"
    lines: list[str] = []
    for artifact in artifacts:
        if not artifact.is_file():
            continue
        digest = hashlib.sha256()
        with artifact.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        lines.append(f"{digest.hexdigest()}  {artifact.name}")
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote checksums: {sums_path}")
    return sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build RelaySwitcher Windows artifacts.")
    parser.add_argument("--clean", action="store_true", help="Clean PyInstaller cache before building.")
    parser.add_argument("--skip-installer", action="store_true", help="Build portable zip only; skip Inno Setup.")
    parser.add_argument("--require-installer", action="store_true", help="Fail if Inno Setup ISCC.exe is missing.")
    parser.add_argument("--skip-cloudflared", action="store_true", help="Do not stage or bundle cloudflared.exe.")
    parser.add_argument("--cloudflared-path", default="", help="Explicit path to a verified cloudflared.exe to bundle.")
    parser.add_argument("--download-cloudflared", action="store_true", help="Download official cloudflared.exe if not present locally.")
    parser.add_argument("--require-cloudflared", action="store_true", help="Fail if cloudflared.exe cannot be staged.")
    parser.add_argument("--checksums-only", action="store_true", help="Only regenerate SHA256SUMS.txt for existing dist artifacts.")
    args = parser.parse_args()

    version = read_version()
    print(f"RelaySwitcher build version: {version}")
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    if args.checksums_only:
        artifacts = sorted(
            p for p in DIST_DIR.iterdir()
            if p.is_file() and (p.suffix.lower() in {".exe", ".zip", ".gz"})
        )
        write_checksums(artifacts)
        return 0

    generate_version_info(version)
    staged_cf = stage_cloudflared(
        explicit_path=args.cloudflared_path,
        allow_download=args.download_cloudflared,
        skip=args.skip_cloudflared,
    )
    if args.require_cloudflared and staged_cf is None:
        print("ERROR: cloudflared.exe staging is required but unavailable.", file=sys.stderr)
        return 3

    bundle_dir = run_pyinstaller(clean=args.clean)
    artifacts: list[Path] = [create_portable_zip(bundle_dir, version)]

    if not args.skip_installer:
        iscc = find_iscc()
        if iscc is None:
            msg = "Inno Setup 6 (ISCC.exe) not found; skipping .exe installer."
            if args.require_installer:
                print(f"ERROR: {msg}", file=sys.stderr)
                return 2
            print(f"WARNING: {msg}")
        else:
            artifacts.append(run_inno_setup(iscc, bundle_dir, version))

    write_checksums(artifacts)
    print("Build complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
