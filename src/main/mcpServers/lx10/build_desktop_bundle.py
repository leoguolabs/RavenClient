#!/usr/bin/env python3
"""Build the LX10 MCP catalog ZIP on a native desktop build machine."""

import argparse
import json
import platform
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")


def desktop_target() -> str:
    architecture = platform.machine().lower()
    if architecture in ("aarch64", "arm64"):
        architecture = "arm64"
    elif architecture in ("x86_64", "amd64"):
        architecture = "x64"
    else:
        raise ValueError(f"Unsupported desktop architecture {architecture}")
    if sys.platform not in ("darwin", "win32", "linux"):
        raise ValueError(f"Unsupported desktop platform {sys.platform}")
    return f"{sys.platform}-{architecture}"


def build(version: str, output: Path, notes: str) -> Path:
    target = desktop_target()
    executable = "server.exe" if target.startswith("win32-") else "server"
    manifest = {
        "format": 1,
        "id": "lx10-satellite",
        "version": version,
        "target": target,
        "name": "LX10 Satellite OAM",
        "description": "Direct LX10 UDP, FTP, configuration, and board diagnostics from RavenClient.",
        "release_notes": notes,
    }
    output = output.resolve()
    with tempfile.TemporaryDirectory(prefix="lx10-mcp-build-") as directory:
        stage = Path(directory)
        subprocess.run(
            [
                sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--name", "server",
                "--distpath", str(stage / "dist"),
                "--workpath", str(stage / "build"),
                "--specpath", str(stage),
                "--paths", str(ROOT),
                "--hidden-import", "rpds.rpds",
                "--collect-data", "jsonschema_specifications",
                "--add-data", f"{ROOT / 'config' / 'mcp_config.json'}:config",
                "--add-data", f"{ROOT / 'resources'}:resources",
                "--add-data", f"{ROOT / 'docs' / 'ephemeris'}:docs/ephemeris",
                str(ROOT / "main.py"),
            ],
            cwd=ROOT,
            check=True,
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
            bundle.write(stage / "dist" / executable, executable)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--notes", default="")
    args = parser.parse_args()
    if not VERSION.fullmatch(args.version):
        parser.error("--version must use MAJOR.MINOR.PATCH")
    if len(args.notes) > 4000:
        parser.error("--notes must be at most 4,000 characters")
    print(build(args.version, args.output, args.notes))


if __name__ == "__main__":
    main()
