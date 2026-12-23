#!/usr/bin/env python3
"""Build the LX10 MCP catalog ZIP on a native desktop build machine."""

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BUILTIN_VERSION = "1.0.4"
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


def prepare_builtin(destination: Path, target: str) -> None:
    """Stage the immutable catalog archive as an app resource."""
    executable = "server.exe" if target.startswith("win32-") else "server"
    native_packages = os.environ.get("RAVEN_LX10_BUNDLE_DIR")
    supplied = Path(native_packages) / f"{target}.zip" if native_packages else None
    inputs = [Path(__file__), ROOT / "requirements_desktop.txt", ROOT / "main.py", ROOT / "tool_service.py"]
    for directory in ("tools", "config", "docs", "resources"):
        inputs.extend(p for p in (ROOT / directory).rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    fingerprint = hashlib.sha256()
    for source in sorted(inputs):
        fingerprint.update(source.relative_to(ROOT).as_posix().encode())
        fingerprint.update(source.read_bytes())
    if supplied and supplied.is_file():
        fingerprint.update(supplied.read_bytes())
    stamp = destination / ".source-digest"
    if (stamp.is_file() and stamp.read_text() == fingerprint.hexdigest()
            and (destination / "release.json").is_file() and (destination / "bundle.zip").is_file()):
        return

    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        stage = Path(directory)
        archive = stage / "bundle.zip"
        if supplied and supplied.is_file():
            shutil.copyfile(supplied, archive)
        elif target != desktop_target():
            raise SystemExit(f"Provide {target}.zip from its native build in RAVEN_LX10_BUNDLE_DIR")
        elif all(importlib.util.find_spec(module) for module in ("PyInstaller", "mcp", "pandas", "pyftpdlib", "paramiko", "openpyxl")):
            build(BUILTIN_VERSION, archive, "")
        else:
            subprocess.run([
                "uv", "run", "--no-project", "--python", "3.11", "--with-requirements", str(ROOT / "requirements_desktop.txt"),
                "python", str(Path(__file__).resolve()), "--version", BUILTIN_VERSION, "--output", str(archive),
            ], check=True)
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            if (manifest["id"], manifest["target"], manifest["version"]) != ("lx10-satellite", target, BUILTIN_VERSION):
                raise ValueError("Native LX10 package does not match the bundled version and architecture")
            if set(bundle.namelist()) != {"manifest.json", executable} or not bundle.getinfo(executable).file_size:
                raise ValueError("Native LX10 package must contain the manifest and executable")
        (stage / "release.json").write_text(json.dumps({
            **manifest, "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(), "size": archive.stat().st_size,
            "published_at": datetime.fromtimestamp(archive.stat().st_mtime, timezone.utc).isoformat(),
        }))
        archive.replace(destination / "bundle.zip")
        (stage / "release.json").replace(destination / "release.json")
        stamp.write_text(fingerprint.hexdigest())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-builtin", type=Path)
    parser.add_argument("--target", default=desktop_target())
    parser.add_argument("--version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--notes", default="")
    args = parser.parse_args()
    if args.prepare_builtin:
        prepare_builtin(args.prepare_builtin.resolve(), args.target)
        return
    if not args.output or not args.version or not VERSION.fullmatch(args.version):
        parser.error("--version must use MAJOR.MINOR.PATCH")
    if len(args.notes) > 4000:
        parser.error("--notes must be at most 4,000 characters")
    print(build(args.version, args.output, args.notes))


if __name__ == "__main__":
    main()
