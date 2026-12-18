#!/usr/bin/env python3
"""Build portable distributions of spen-remote (zero-dependency .pyz and .deb)."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import stat
import subprocess
import sys
import tempfile
import zipapp
from pathlib import Path
from typing import List, Optional

from spen_remote import __version__

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
PKG_SRC = ROOT / "spen_remote"

UDEV_RULE = (
    '# Allow logged-in desktop users to access /dev/uinput for spen-remote\n'
    'KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"\n'
)

DEB_POSTINST = """#!/bin/sh
set -e
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
    udevadm trigger --sysname-match=uinput || true
fi
"""


def _copy_package(dest_pkg: Path) -> None:
    def ignore(_dir: str, names: list) -> set:
        return {n for n in names if n == "__pycache__" or n.endswith(".pyc")}

    shutil.copytree(PKG_SRC, dest_pkg, ignore=ignore)


def build_pyz() -> Path:
    """Create a self-contained executable Python zipapp (dist/spen-remote.pyz)."""
    DIST.mkdir(parents=True, exist_ok=True)
    out_path = DIST / "spen-remote.pyz"

    with tempfile.TemporaryDirectory(prefix="spen-pyz-") as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        _copy_package(stage / "spen_remote")

        zipapp.create_archive(
            stage,
            target=out_path,
            interpreter="/usr/bin/env python3",
            main="spen_remote.main:main",
            compressed=True,
        )

    out_path.chmod(out_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    size_kb = out_path.stat().st_size / 1024
    print(f"Built zipapp : {out_path} ({size_kb:.1f} KB)")
    return out_path


def build_deb(pyz_path: Path, version: str) -> Path:
    """Create a Debian/Ubuntu/Mint .deb package including a /dev/uinput udev rule."""
    if not shutil.which("dpkg-deb"):
        raise RuntimeError("dpkg-deb not found; cannot build .deb package")

    DIST.mkdir(parents=True, exist_ok=True)
    out_path = DIST / f"spen-remote_{version}_all.deb"

    with tempfile.TemporaryDirectory(prefix="spen-deb-") as tmp:
        root = Path(tmp) / "pkg"
        (root / "DEBIAN").mkdir(parents=True)
        (root / "usr" / "bin").mkdir(parents=True)
        (root / "etc" / "udev" / "rules.d").mkdir(parents=True)

        # Install the self-contained zipapp directly as /usr/bin/spen-remote
        bin_dest = root / "usr" / "bin" / "spen-remote"
        shutil.copy2(pyz_path, bin_dest)
        bin_dest.chmod(0o755)

        # Install udev rule granting desktop session access to /dev/uinput
        rule_dest = root / "etc" / "udev" / "rules.d" / "99-spen-remote.rules"
        rule_dest.write_text(UDEV_RULE, encoding="utf-8")
        rule_dest.chmod(0o644)

        installed_kb = max(1, (pyz_path.stat().st_size + 1023) // 1024)
        control = (
            "Package: spen-remote\n"
            f"Version: {version}\n"
            "Section: utils\n"
            "Priority: optional\n"
            "Architecture: all\n"
            f"Installed-Size: {installed_kb}\n"
            "Depends: python3 (>= 3.8)\n"
            "Recommends: x11-xserver-utils, xinput\n"
            "Maintainer: Kanishka Ganguly\n"
            "Description: Use a Samsung S-Pen over local WiFi as a Linux graphics tablet\n"
            " Creates a virtual Wacom-compatible stylus and eraser via /dev/uinput and\n"
            " serves a fullscreen OLED-dark web drawing pad (PWA) over local WiFi.\n"
        )
        (root / "DEBIAN" / "control").write_text(control, encoding="utf-8")

        postinst = root / "DEBIAN" / "postinst"
        postinst.write_text(DEB_POSTINST, encoding="utf-8")
        postinst.chmod(0o755)

        subprocess.run(
            ["dpkg-deb", "--build", "--root-owner-group", str(root), str(out_path)],
            check=True,
            capture_output=True,
            text=True,
        )

    size_kb = out_path.stat().st_size / 1024
    print(f"Built .deb   : {out_path} ({size_kb:.1f} KB)")
    return out_path


def write_checksums(artifacts: List[Path]) -> Path:
    """Write SHA256SUMS.txt for release verification."""
    out_path = DIST / "SHA256SUMS.txt"
    lines = []
    for path in artifacts:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.name}")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Checksums    : {out_path}")
    return out_path


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build portable spen-remote packages.")
    parser.add_argument("--pyz-only", action="store_true", help="Only build dist/spen-remote.pyz")
    parser.add_argument(
        "--version",
        default=__version__,
        help=f"Override package version (default: {__version__})",
    )
    args = parser.parse_args(argv)

    # Clean stale artifacts so dist/ only contains this build's outputs
    if DIST.exists():
        shutil.rmtree(DIST)

    artifacts: List[Path] = []
    pyz = build_pyz()
    artifacts.append(pyz)
    if not args.pyz_only and shutil.which("dpkg-deb"):
        artifacts.append(build_deb(pyz, version=args.version))
    write_checksums(artifacts)
    return 0


if __name__ == "__main__":
    sys.exit(main())
