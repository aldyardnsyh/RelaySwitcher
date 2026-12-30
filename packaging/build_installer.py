"""Reproducible Windows build script for RelaySwitcher.

Builds:
  1. PyInstaller onedir bundle in dist/RelaySwitcher/
  2. Portable archive dist/RelaySwitcher-<version>-win64-portable.zip
  3. Inno Setup installer dist/RelaySwitcher-Setup-<version>-win64.exe (when ISCC.exe is found)
  4. Checksum manifest dist/SHA256SUMS.txt
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "packaging" / "RelaySwitcher.spec"
ISS_PATH = ROOT / "packaging" / "RelaySwitcher.iss"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"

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
        str(ISS_PATH),
    ]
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
