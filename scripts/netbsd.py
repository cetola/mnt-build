# SPDX-License-Identifier: MIT
"""Build a NetBSD image with barebox on it."""

from __future__ import annotations

import gzip
import json
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

import bootloader_common as common
from barebox import BareboxManager
from config import REMOTES_FILE
from errors import BuildError

SECTOR = 512


def check_bootloader_fits(image: Path, offset: int, size: int) -> None:
    """Raise unless offset..offset+size lies between the GPT and the first partition."""
    with open(image, "rb") as f:
        f.seek(SECTOR)
        header = f.read(92)
        if header[:8] != b"EFI PART":
            raise BuildError(f"{image.name} has no GPT")
        table_lba, count, entry_size = struct.unpack_from("<QII", header, 72)
        f.seek(table_lba * SECTOR)
        table = f.read(count * entry_size)
    entries = [table[i:i + entry_size] for i in range(0, len(table), entry_size)]
    starts = [struct.unpack_from("<Q", e, 32)[0] * SECTOR for e in entries if any(e[:16])]
    if not starts:
        raise BuildError(f"{image.name} has no partitions")
    table_end = table_lba * SECTOR + len(table)
    if offset < table_end or offset + size > min(starts):
        raise BuildError(
            f"barebox needs bytes {offset} to {offset + size}, but only "
            f"{table_end} to {min(starts)} are free in {image.name}")


class NetBSDManager:
    _BUILD_PREREQS = [
        ("tool",    "g++",  "g++",        "host C++ compiler"),
        ("library", "zlib", "zlib1g-dev", "zlib headers"),
    ]

    def __init__(self, mnt_build_root: Path):
        self.root = mnt_build_root
        self.barebox = BareboxManager(mnt_build_root)
        self.work = mnt_build_root / "netbsd"
        self.src = self.work / "src"
        self._patches = sorted((mnt_build_root / "xtra-patches" / "netbsd").glob("*.patch"))
        source = json.loads((mnt_build_root / REMOTES_FILE).read_text())["netbsd"]
        self.url, self.branch = source["url"], source["branch"]

    def _git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.src), *args], check=True)

    def _head(self) -> str:
        return subprocess.run(
            ["git", "-C", str(self.src), "rev-parse", "--short=11", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()

    def _require_checkout(self) -> None:
        if not (self.src / ".git").exists():
            raise BuildError("no checkout at netbsd/src. Run: mnt-build netbsd fetch")

    def fetch(self) -> int:
        """Clone the branch, or move an existing checkout to its newest commit."""
        if (self.src / ".git").exists():
            self._git("fetch", "--depth", "1", "origin",
                      f"+refs/heads/{self.branch}:refs/remotes/origin/{self.branch}")
        else:
            self.work.mkdir(exist_ok=True)
            subprocess.run(["git", "clone", "--depth", "1", "--branch", self.branch,
                            self.url, str(self.src)], check=True)
        return self._prepare()

    def _prepare(self) -> int:
        dirty = subprocess.run(
            ["git", "-C", str(self.src), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, check=True).stdout
        if dirty:
            raise BuildError("netbsd/src has uncommitted changes. Stash them, commit them to a "
                             "branch, or build them with --skip-git-ops")
        self._git("checkout", "--quiet", "--detach", f"origin/{self.branch}")
        self.rev = self._head()
        print(f"[netbsd] {self.branch} at {self.rev}", flush=True)
        if self._patches:
            print(f"[netbsd] Applying {len(self._patches)} patch(es) from xtra-patches/netbsd/")
            self._git("-c", "user.name=mnt-build", "-c", "user.email=mnt-build@localhost",
                      "-c", "commit.gpgSign=false", "am", "--quiet",
                      "--committer-date-is-author-date", *map(str, self._patches))
        return 0

    def _build_release(self, jobs: int, log_path: Path) -> Path:
        cmd = ["./build.sh", "-U", "-u", "-N", "1", "-j", str(jobs),
               "-m", "evbarm", "-a", "aarch64",
               "-O", str(self.work / "obj"), "-T", str(self.work / "tools"),
               "-R", str(self.work / "release"), "release"]
        print(f"[netbsd] {' '.join(cmd)}")
        with open(log_path, "w") as log_fh:
            rc = common.run_logged(cmd, str(self.src), dict(os.environ), log_fh)
        if rc != 0:
            raise BuildError(f"NetBSD build failed (exit {rc}). Log: {log_path.name}")
        images = list((self.work / "release").glob("evbarm*/binary/gzimg/arm64.img.gz"))
        if len(images) != 1:
            raise BuildError("the NetBSD build made no arm64.img.gz")
        return images[0]

    def assemble(self, netbsd_gz: Path, bootloader: Path, offset: int, out: Path) -> None:
        """Unpack the NetBSD image to out and write the bootloader into its free space."""
        partial = out.with_name(out.name + ".part")
        try:
            with gzip.open(netbsd_gz, "rb") as src, open(partial, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            check_bootloader_fits(partial, offset, bootloader.stat().st_size)
            with open(partial, "r+b") as f:
                f.seek(offset)
                f.write(bootloader.read_bytes())
            partial.replace(out)
        finally:
            partial.unlink(missing_ok=True)

    def build(self, sysimage: str, jobs: int | None = None, dry_run: bool = False,
              skip_git_ops: bool = False) -> int:
        info = self.barebox.get_info(sysimage)
        if not info.project:
            raise BuildError(f"no barebox for '{sysimage}'. "
                             "See: mnt-build barebox --list sysimage")
        missing = common.missing_prerequisites(self._BUILD_PREREQS, "aarch64-linux-gnu-")
        if missing:
            common.print_missing_prerequisites("[netbsd]", missing)
            return 1

        if skip_git_ops:
            self._require_checkout()
            self.rev = self._head()
        elif (self.src / ".git").exists():
            self._prepare()
        else:
            self.fetch()
        if dry_run:
            print("[netbsd] Checkout ready at netbsd/src. Dry run, not building.")
            return 0

        start = time.monotonic()
        if self.barebox.build(sysimage) != 0:
            raise BuildError("the barebox build failed")
        log_path = self.root / f"netbsd-build-{time.strftime('%Y%m%d-%H%M%S')}.log"
        netbsd_gz = self._build_release(jobs or os.cpu_count() or 4, log_path)

        out = self.root / "image-gen" / f"netbsd-{sysimage}-{self.rev}.img"
        self.assemble(netbsd_gz, self.root / "image-gen" / "downloads" / info.artifact,
                      info.bootloader_offset, out)

        minutes = int((time.monotonic() - start) // 60)
        print(f"[netbsd] Image: {out.relative_to(self.root)}")
        print(f"[netbsd] Log:   {log_path.name}")
        print(f"[netbsd] Took {minutes} min. Write it to an SD card with:")
        print(f"  sudo dd if={out.relative_to(self.root)} of=/dev/<device> bs=4M conv=fsync")
        return 0
