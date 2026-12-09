# SPDX-License-Identifier: MIT
"""Helpers shared by the U-Boot and barebox workflows."""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path


def query_sysimages(query_script: Path) -> list[str]:
    result = subprocess.run(["bash", str(query_script)], capture_output=True, text=True, check=True)
    return [s for s in result.stdout.splitlines() if s.strip()]


def query_sysimage(query_script: Path, sysimage: str) -> dict[str, str]:
    """The KEY=value lines that the query script prints for one sysimage."""
    try:
        result = subprocess.run(
            ["bash", str(query_script), sysimage], capture_output=True, text=True, check=True,
        )
    except subprocess.CalledProcessError as e:
        detail = e.stderr.strip() if e.stderr else str(e)
        raise ValueError(f"Failed to query config for '{sysimage}': {detail}") from e
    data: dict[str, str] = {}
    for line in result.stdout.splitlines():
        key, _, val = line.partition("=")
        if key:
            data[key] = val
    return data


def format_config_source(root: Path, data: dict[str, str]) -> str:
    path_str = data.get("CONFIG_SOURCE_PATH", "")
    is_fallback = data.get("CONFIG_SOURCE_IS_FALLBACK", "0") == "1"
    if not path_str:
        return ""
    try:
        rel = str(Path(path_str).resolve().relative_to(root.resolve()))
    except ValueError:
        rel = path_str
    folder = str(Path(rel).parent)
    return folder + (" (fallback)" if is_fallback else "")


def missing_prerequisites(prereqs: list[tuple[str, str, str, str]],
                          cross_compile: str) -> list[tuple[str, str]]:
    """(apt package, description) for each prerequisite that is missing.

    A prerequisite is (kind, name, apt package, description). kind is "tool"
    (looked up in PATH), "python" (an importable module) or "library"
    (known to pkg-config). The cross compiler is always checked.
    """
    missing = []
    for kind, name, pkg, desc in prereqs:
        if kind == "tool":
            found = shutil.which(name) is not None
        elif kind == "python":
            found = importlib.util.find_spec(name) is not None
        else:
            try:
                found = subprocess.run(["pkg-config", "--exists", name],
                                       capture_output=True).returncode == 0
            except FileNotFoundError:
                found = True
        if not found:
            missing.append((pkg, desc))

    compiler = f"{cross_compile}gcc"
    if not shutil.which(compiler):
        missing.append((f"gcc-{cross_compile.rstrip('-')}", f"cross-compiler ({compiler})"))
    return missing


def print_missing_prerequisites(prefix: str, missing: list[tuple[str, str]]) -> None:
    print(f"{prefix} Missing required packages:", file=sys.stderr)
    for pkg, desc in missing:
        print(f"  {pkg:<30}  # {desc}", file=sys.stderr)
    print(f"{prefix} Install with:", file=sys.stderr)
    print(f"  sudo apt install {' '.join(pkg for pkg, _ in missing)}", file=sys.stderr)


def run_logged(cmd: list[str], cwd: str, env: dict, log_fh) -> int:
    """Run a command, teeing stdout+stderr to the terminal and log_fh."""
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        log_fh.write(line)
    proc.wait()
    return proc.returncode


def file_digest(path: Path, algorithm: str) -> str:
    h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _print_artifact(label: str, path: Path, with_sha256: bool) -> None:
    print(f"{label}: {path}")
    print(f"  size:   {path.stat().st_size}")
    print(f"  SHA1:   {file_digest(path, 'sha1')}")
    if with_sha256:
        print(f"  SHA256: {file_digest(path, 'sha256')}")
    print()


def diff_against_prebuilt(title: str, built: Path, config_source: str,
                          prebuilt: Path, url: str, with_sha256: bool) -> int:
    """Print a report comparing a built bootloader with MNT's prebuilt one.

    The prebuilt is downloaded from url unless it is cached at prebuilt.
    Returns 0 only if the two are identical.
    """
    print()
    print("=" * 50)
    print(title)
    print("=" * 50)
    _print_artifact("Built artifact", built, with_sha256)

    if config_source.startswith("local-machines"):
        print(
            "This is a custom sysimage (local-machines/) — no prebuilt artifact\n"
            "exists on source.mnt.re. Nothing to compare against."
        )
        return 1

    prebuilt.parent.mkdir(parents=True, exist_ok=True)
    if prebuilt.is_file():
        print(f"Using cached prebuilt artifact: {prebuilt}")
    else:
        print("Downloading prebuilt artifact ...")
        print(f"  {url}")
        result = subprocess.run(
            ["curl", "-fL", "--retry", "3", "--retry-delay", "2", "-o", str(prebuilt), url],
        )
        if result.returncode != 0:
            print("Prebuilt artifact not available — CI artifacts may have expired.")
            return 1

    _print_artifact("Prebuilt artifact", prebuilt, with_sha256)

    if file_digest(built, "sha1") == file_digest(prebuilt, "sha1"):
        print("Binary compare: exact match")
        return 0

    print("Binary compare: differ")
    cmp_bin = shutil.which("cmp")
    if cmp_bin:
        cmp_result = subprocess.run(
            [cmp_bin, "-l", str(built), str(prebuilt)], capture_output=True, text=True,
        )
        lines = cmp_result.stdout.splitlines()
        if lines:
            print(f"First differing byte (1-based): {lines[0].split()[0]}")
            print()
            print("First 20 differing bytes (byte  built-octal  prebuilt-octal):")
            for line in lines[:20]:
                print(f"  {line}")
    return 1
