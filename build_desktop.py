"""Build on each target OS; never include local trading data or credentials."""
from pathlib import Path
import subprocess
import sys
import shutil
import platform
import argparse

from launcher import ROOT, source_revision


def main():
    parser = argparse.ArgumentParser(description="构建桌面版并生成分发 ZIP")
    parser.add_argument("--dist-dir", type=Path, default=ROOT / "dist/desktop")
    distribution = parser.parse_args().dist_dir.resolve()
    build = ROOT / "build/desktop"
    build.mkdir(parents=True, exist_ok=True)
    revision = build / "build-revision.txt"
    revision.write_text(source_revision(), encoding="utf-8")
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--name", "KLineRadar", "--specpath", str(build), "--workpath", str(build / "work"),
        "--distpath", str(distribution), "--exclude-module", "matplotlib",
        "--exclude-module", "IPython", "--exclude-module", "pytest",
        "--add-data", f"{ROOT / 'static'}:static",
        "--add-data", f"{ROOT / 'assets/desktop.ico'}:assets",
        "--add-data", f"{revision}:.", "--collect-submodules", "uvicorn",
        "--copy-metadata", "baostock", str(ROOT / "desktop.py")]
    if sys.platform == "win32":
        command.extend(["--icon", str(ROOT / "assets/desktop.ico")])
    subprocess.run(command, cwd=ROOT, check=True)
    system = {"win32": "Windows", "darwin": "macOS", "linux": "Linux"}[sys.platform]
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}[platform.machine().lower()]
    folder = "KLineRadar.app" if sys.platform == "darwin" else "KLineRadar"
    shutil.make_archive(str(ROOT / "dist" / f"KLineRadar-{system}-{arch}"), "zip", distribution, folder)


if __name__ == "__main__":
    main()
