#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Tag a kernel release for aarch64, x86_64 and riscv64, and push the tags.

Every check runs first. Nothing is tagged unless all of them pass.
"""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from config import (  # noqa: E402
    DEFAULT_KERNEL_VERSION,
    DEFAULT_LOCALVERSION_REV,
    REMOTES_FILE,
    defconfig_name_for_arch,
    is_rc_version,
    kernel_tag_name,
    load_kernel_remotes,
)
from mnt_build import __version__  # noqa: E402

# tag suffix -> kernel ARCH
ARCHES = {"aarch64": "arm64", "x86_64": "x86_64", "riscv64": "riscv"}


def git(*args: str, check: bool = True) -> str:
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and result.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed:\n{result.stderr.strip()}")
    return result.stdout.strip()


def find_problems(version: str, tags: list[str]) -> list[str]:
    problems = []

    if version != DEFAULT_KERNEL_VERSION:
        problems.append(f"scripts/config.py says {DEFAULT_KERNEL_VERSION}, not {version}.")

    if git("status", "--porcelain", "--untracked-files=no"):
        problems.append("There are uncommitted changes.")

    # CI builds the tagged commit, so it has to be the one on the remote.
    git("fetch", "--quiet", "--tags", "origin")
    upstream = git("rev-parse", "--verify", "--quiet", "@{upstream}", check=False)
    if not upstream:
        problems.append("This branch has no upstream. Push it first.")
    elif upstream != git("rev-parse", "HEAD"):
        problems.append("HEAD differs from its upstream. Pull or push first.")

    # An rc regenerates its config from the defconfig. A release needs its own.
    for arch in ARCHES.values():
        if is_rc_version(version):
            config = f"configs/{defconfig_name_for_arch(arch)}"
        else:
            config = f"configs/config-{version}-mnt-reform-{arch}"
        if not git("ls-files", "--", config):
            problems.append(f"{config} is not committed.")

    local = set(git("tag", "--list").split())
    remote = {line.split("refs/tags/")[1]
              for line in git("ls-remote", "--tags", "--refs", "origin").splitlines()}
    for tag in tags:
        if tag in local or tag in remote:
            problems.append(f"Tag {tag} already exists.")

    kernel_tag = kernel_tag_name(version, DEFAULT_LOCALVERSION_REV)
    kernel = next((r for r in load_kernel_remotes(ROOT / REMOTES_FILE) if r.is_origin), None)
    if kernel is None:
        problems.append(f"{REMOTES_FILE} has no kernel origin.")
    elif not git("ls-remote", "--tags", kernel.url, f"refs/tags/{kernel_tag}"):
        problems.append(f"{kernel.url} has no tag {kernel_tag}. Push it first.")

    return problems


def confirm(tags: list[str]) -> bool:
    """Show what is about to be pushed and where. Only a typed yes goes ahead."""
    print("About to tag and push:")
    for tag in tags:
        print(f"  {tag}")
    print(f"Commit: {git('log', '-1', '--format=%h %s')}")
    print(f"Repo:   {git('remote', 'get-url', '--push', 'origin')}")
    print("This starts the release builds.")
    try:
        return input("Okay? [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", help="kernel version, such as 7.3.9 or v7.4-rc7")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="run the checks and print the commands only")
    args = parser.parse_args()

    version = args.version.removeprefix("v")
    if not re.fullmatch(r"\d+\.\d+(\.\d+)?(-rc\d+)?", version):
        parser.error(f"{args.version} is not a version like 7.3.9 or v7.4-rc7")

    # release-config.sh marks a pre- tag as a GitHub prerelease.
    prefix = "pre-" if is_rc_version(version) else ""
    release = f"{prefix}{version}.reform{DEFAULT_LOCALVERSION_REV}"
    tags = [f"{release}-{suffix}" for suffix in ARCHES]

    problems = find_problems(version, tags)
    if problems:
        print(f"Not ready to release {version}:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1

    commands = [["tag", "-a", "-m", f"{__version__} - Kernel {tag}", tag] for tag in tags]
    push = ["push", "--atomic", "origin", *(f"refs/tags/{tag}" for tag in tags)]

    if args.dry_run:
        for command in [*commands, push]:
            print(shlex.join(["git", *command]))
        return 0

    if not confirm(tags):
        print("Aborted. Nothing was tagged or pushed.")
        return 1

    made = []
    try:
        for command in commands:
            git(*command)
            made.append(command[-1])
        git(*push)
    except SystemExit:
        # Leave no half-made release behind, so the script can be run again.
        if made:
            git("tag", "--delete", *made, check=False)
        raise

    print("Pushed " + ", ".join(tags))
    return 0


if __name__ == "__main__":
    sys.exit(main())
