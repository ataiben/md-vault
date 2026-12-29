"""
Cross-platform PyInstaller build script for MD-Vault.

Usage:
    pip install -r requirements-dev.txt
    python build_app.py
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    project_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Build MD-Vault without clearing existing portable data.")
    parser.add_argument("--distpath", type=Path, default=project_root / "dist", help="Output directory")
    args = parser.parse_args()
    dist_dir = args.distpath.resolve()
    ui_dir = project_root / "ui"
    if not (ui_dir / "index.html").exists():
        print("Error: ui/index.html not found.", file=sys.stderr)
        return 1

    # The portable executable can have a user's live vault beside it.
    products = ("MD-Vault.exe",) if sys.platform == "win32" else ("MD-Vault", "MD-Vault.app")
    for product in products:
        if (dist_dir / product).exists():
            parser.error(f"{dist_dir / product} already exists. Choose a new --distpath.")
    build_root = project_root / "build"
    build_root.mkdir(exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="mdvault-", dir=build_root))

    data_sep = ";" if sys.platform == "win32" else ":"
    add_data_arg = f"{ui_dir}{data_sep}ui"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--distpath", str(dist_dir),
        "--specpath", str(work_dir),
        "--workpath", str(work_dir / "work"),
        "--windowed",
        "--collect-data", "pypinyin",
        "--name",
        "MD-Vault",
        "--add-data",
        add_data_arg,
        "--add-data",
        f"{project_root / 'browser_extension'}{data_sep}browser_extension",
    ]

    if sys.platform == "win32":
        ico_file = ui_dir / "assets" / "icon.ico"
        if ico_file.exists():
            cmd.extend(["--icon", str(ico_file)])
        # Single portable executable on Windows
        cmd.append("--onefile")
    elif sys.platform == "darwin":
        icns_file = ui_dir / "assets" / "icon.icns"
        if icns_file.exists():
            cmd.extend(["--icon", str(icns_file)])
        helper = work_dir / "mdvault-auth"
        subprocess.run([
            "/usr/bin/xcrun", "swiftc", "-O", str(project_root / "core" / "Auth.swift"),
            "-o", str(helper),
        ], check=True)
        cmd.extend(["--add-binary", f"{helper}:."])
        # Native macOS .app bundle
        cmd.extend(["--osx-bundle-identifier", "io.github.ataiben.mdvault"])

    cmd.append(str(project_root / "app.py"))

    print("Running PyInstaller:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(project_root))
    if res.returncode != 0:
        return res.returncode

    print(f"\nBuild succeeded! Artifacts are located in: {dist_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
