# SPDX-License-Identifier: MIT
"""Barebox development workflow helpers."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import bootloader_common as common
from config import REMOTES_FILE, load_bootloader_url
from barebox_status import BareboxStatus
from errors import BuildError
from git_remotes import GitRemotes
from logging_setup import setup_logging
from runner import CommandRunner


@dataclass
class SysimageBareboxInfo:
    sysimage: str
    project: str   # empty string = barebox not supported for this sysimage
    tag: str
    artifact: str  # expected image filename, e.g. barebox-mnt-pocket-reform-rk3588.img
    bootloader_offset: int
    flashbin_offset: int
    patch_count: int
    has_checkout: bool
    config_source: str


class BareboxManager:
    def __init__(self, mnt_build_root: Path):
        self.root = mnt_build_root
        self._query_script = mnt_build_root / "scripts" / "barebox-query.sh"
        self._patches_root = mnt_build_root / "xtra-patches" / "barebox"
        self._barebox_root = mnt_build_root / "barebox"

    def _patch_count(self) -> int:
        return len(list(self._patches_root.glob("*.patch"))) \
            if self._patches_root.is_dir() else 0

    def _has_checkout(self) -> bool:
        return self._barebox_root.is_dir()

    def get_info(self, sysimage: str) -> SysimageBareboxInfo:
        data = common.query_sysimage(self._query_script, sysimage)
        project = data.get("BAREBOX_PROJECT", "")
        return SysimageBareboxInfo(
            sysimage=sysimage,
            project=project,
            tag=data.get("BAREBOX_TAG", ""),
            artifact=data.get("BAREBOX_ARTIFACT", ""),
            bootloader_offset=int(data.get("BOOTLOADER_OFFSET", "0") or "0"),
            flashbin_offset=int(data.get("FLASHBIN_OFFSET", "0") or "0"),
            patch_count=self._patch_count() if project else 0,
            has_checkout=self._has_checkout() if project else False,
            config_source=common.format_config_source(self.root, data),
        )

    def list_sysimages(self) -> list[SysimageBareboxInfo]:
        results = []
        for sysimage in common.query_sysimages(self._query_script):
            try:
                results.append(self.get_info(sysimage))
            except (ValueError, subprocess.CalledProcessError) as e:
                print(f"WARNING: failed to query config for {sysimage}: {e}", file=sys.stderr)
        return results

    def _resolve_ref(self, checkout_dir: Path, ref: str) -> str | None:
        """Resolve a git ref to a full SHA. Returns None if not found locally."""
        result = subprocess.run(
            ["git", "-C", str(checkout_dir), "rev-parse", "--verify",
             f"{ref}^{{commit}}"],
            capture_output=True, text=True,
        )
        return result.stdout.strip() if result.returncode == 0 else None

    def _apply_patches(self, checkout_dir: Path) -> int:
        patches = sorted(self._patches_root.glob("*.patch")) \
            if self._patches_root.is_dir() else []
        if not patches:
            print("[barebox] No patches to apply (xtra-patches/barebox/ is empty)")
        else:
            print(f"[barebox] Applying {len(patches)} patch(es) from "
                  "xtra-patches/barebox/ ...")
            subprocess.run(
                ["git", "-C", str(checkout_dir), "am",
                 *[str(p) for p in patches]],
                check=True,
            )
        print("[barebox] Checkout ready at: barebox/")
        return 0

    def _remotes(self) -> GitRemotes:
        logger = setup_logging(None)
        runner = CommandRunner(SimpleNamespace(log_file=None), logger)
        return GitRemotes(self._barebox_root, self.root / REMOTES_FILE,
                          "mnt-reform-barebox",
                          runner.run, logger)

    def _ensure_remotes(self) -> bool:
        try:
            self._remotes().ensure()
        except BuildError as e:
            print(f"[barebox] ERROR: {e}", file=sys.stderr)
            return False
        return True

    def _require_checkout(self) -> bool:
        if (self._barebox_root / ".git").exists():
            return True
        print(f"[barebox] ERROR: no checkout at {self._barebox_root}. "
              "Run: mnt-build barebox --sysimage <name> --dry-run", file=sys.stderr)
        return False

    def add_remotes(self) -> int:
        return 0 if self._require_checkout() and self._ensure_remotes() else 1

    def fetch(self) -> int:
        if not self._require_checkout():
            return 1
        remotes = self._remotes()
        try:
            origin = remotes.origin()
            remotes.fetch(lambda name: [*(['--tags'] if name == origin else []), name])
        except BuildError as e:
            print(f"[barebox] ERROR: {e}", file=sys.stderr)
            return 1
        return 0

    def status(self, sysimage: str | None = None, verbose: bool = False) -> int:
        if not self._require_checkout():
            return 1
        try:
            remotes = self._remotes()
            origin, upstream = remotes.origin(), remotes.resolve("upstream")
        except BuildError as e:
            print(f"[barebox] ERROR: {e}", file=sys.stderr)
            return 1
        if not origin or not upstream:
            print("[barebox] ERROR: origin or upstream remote missing. "
                  "Run: mnt-build barebox add-remotes", file=sys.stderr)
            return 1
        pin = self._resolve_ref(self._barebox_root, self.get_info(sysimage).tag) if sysimage else None
        return BareboxStatus(self._barebox_root, self._patches_root, origin, upstream).show(pin, verbose)

    def prepare(self, sysimage: str) -> int:
        """Clone barebox repo, checkout tag, apply local patches. Stops before building."""
        info = self.get_info(sysimage)
        if not info.project:
            print(f"[barebox] barebox is not supported for sysimage '{sysimage}'",
                  file=sys.stderr)
            return 1

        checkout_dir = self._barebox_root
        try:
            repo_url = load_bootloader_url(self.root / REMOTES_FILE, info.project)
        except ValueError as e:
            print(f"[barebox] ERROR: {e}", file=sys.stderr)
            return 1

        print(f"[barebox] Preparing {info.project} for {sysimage}")
        print(f"[barebox] Ref:      {info.tag}")
        print(f"[barebox] Checkout: {checkout_dir}")

        if checkout_dir.is_dir():
            current = subprocess.run(
                ["git", "-C", str(checkout_dir), "rev-parse", "HEAD"],
                capture_output=True, text=True, check=True,
            ).stdout.strip()

            if not self._ensure_remotes():
                return 1

            expected = self._resolve_ref(checkout_dir, info.tag)
            if expected is None:
                print(f"[barebox] Ref {info.tag!r} not found locally — fetching ...")
                subprocess.run(
                    ["git", "-C", str(checkout_dir), "fetch", "--tags", "origin"],
                    check=True,
                )
                expected = self._resolve_ref(checkout_dir, info.tag)
                if expected is None:
                    print(f"[barebox] ERROR: ref {info.tag!r} not found even after fetch",
                          file=sys.stderr)
                    return 1

            if current != expected:
                print(f"[barebox] Resetting checkout to {info.tag} ...")
                subprocess.run(
                    ["git", "-C", str(checkout_dir), "checkout", "--detach", info.tag],
                    check=True,
                )
            return self._apply_patches(checkout_dir)

        print(f"[barebox] Cloning {repo_url} ...")
        subprocess.run(["git", "clone", repo_url, str(checkout_dir)], check=True)
        if not self._ensure_remotes():
            return 1

        print(f"[barebox] Checking out {info.tag} ...")
        subprocess.run(
            ["git", "-C", str(checkout_dir), "checkout", "--detach", info.tag],
            check=True,
        )
        return self._apply_patches(checkout_dir)

    _BUILD_PREREQS = [
        ("tool",    "make",  "build-essential", "build system"),
        ("tool",    "git",   "git",             "version control"),
        ("tool",    "bison", "bison",            "parser generator"),
        ("tool",    "flex",  "flex",             "lexer generator"),
        ("library", "openssl", "libssl-dev",     "SSL library headers"),
    ]

    def _find_artifact(self, checkout_dir: Path, artifact_name: str) -> Path:
        """Locate the built barebox image inside the checkout."""
        images_dir = checkout_dir / "images"
        if artifact_name:
            candidate = images_dir / artifact_name
            if candidate.is_file():
                return candidate
            raise FileNotFoundError(
                f"Expected artifact '{artifact_name}' not found in {images_dir}. "
                "Has the build completed successfully?"
            )
        if images_dir.is_dir():
            matches = sorted(images_dir.glob("barebox-*.img"),
                             key=lambda p: p.stat().st_mtime, reverse=True)
            if matches:
                return matches[0]
        matches = sorted(checkout_dir.rglob("barebox-*.img"),
                         key=lambda p: p.stat().st_mtime, reverse=True)
        if matches:
            return matches[0]
        raise FileNotFoundError(
            f"Could not find barebox-*.img in {checkout_dir}. "
            "Has the build completed successfully?"
        )

    def build(self, sysimage: str) -> int:
        print("[barebox] Checking build prerequisites ...", flush=True)
        missing = common.missing_prerequisites(self._BUILD_PREREQS, "aarch64-linux-gnu-")
        if missing:
            common.print_missing_prerequisites("[barebox]", missing)
            return 1

        info = self.get_info(sysimage)
        if not info.project:
            print(f"[barebox] barebox is not supported for sysimage '{sysimage}'",
                  file=sys.stderr)
            return 1

        start_time = time.monotonic()
        checkout_dir = self._barebox_root

        rc = self.prepare(sysimage)
        if rc != 0:
            return rc

        downloads_dir = self.root / "image-gen" / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)

        timestamp = time.strftime("%Y%m%d-%H%M%S")
        log_path = self.root / f"barebox-build-{sysimage}-{timestamp}.log"
        print(f"[barebox] Log: {log_path.relative_to(self.root)}")

        jobs = str(os.cpu_count() or 4)
        build_env = {**os.environ, "MAKEFLAGS": f"-j{jobs}"}

        print(f"[barebox] Building {info.project} ...")
        print("[barebox] Running build.sh (CROSS_COMPILE set internally by build.sh)")

        with open(log_path, "w") as log_fh:
            rc = common.run_logged(
                ["bash", "./build.sh"], str(checkout_dir), build_env, log_fh
            )

        if rc != 0:
            print(f"[barebox] Build failed (exit {rc}). "
                  f"Log: {log_path.relative_to(self.root)}", file=sys.stderr)
            return rc

        artifact = self._find_artifact(checkout_dir, info.artifact)
        output_path = downloads_dir / artifact.name
        shutil.copy2(artifact, output_path)

        elapsed = time.monotonic() - start_time
        self._print_build_summary(info, artifact, output_path, elapsed, log_path)
        return 0

    def _print_build_summary(
        self,
        info: SysimageBareboxInfo,
        artifact: Path,
        output_path: Path,
        elapsed: float,
        log_path: Path,
    ) -> None:
        sha1 = common.file_digest(output_path, "sha1")
        size = output_path.stat().st_size
        elapsed_str = f"{int(elapsed // 60)}m {int(elapsed % 60)}s"

        patch_files = sorted(self._patches_root.glob("*.patch")) \
            if self._patches_root.is_dir() else []

        rel_artifact = output_path.relative_to(self.root) \
            if output_path.is_relative_to(self.root) else output_path
        rel_checkout = self._barebox_root.relative_to(self.root)
        rel_log = log_path.relative_to(self.root) \
            if log_path.is_relative_to(self.root) else log_path

        lines = [
            "",
            "=" * 52,
            "Barebox Build Summary",
            "=" * 52,
            f"Sysimage:   {info.sysimage}",
            f"Project:    {info.project}",
            f"Tag:        {info.tag}",
            f"Checkout:   {rel_checkout}/",
            "",
        ]

        if patch_files:
            lines.append(f"Xtra patches: {len(patch_files)} applied")
            for p in patch_files:
                lines.append(f"  {p.name}")
        else:
            lines.append("Xtra patches: none")

        seek_blocks = info.bootloader_offset // 512 if info.bootloader_offset else 0
        skip_blocks = info.flashbin_offset // 512 if info.flashbin_offset else 0

        dd_args = f"seek={seek_blocks}"
        if skip_blocks:
            dd_args += f" skip={skip_blocks}"
        dd_args += " conv=notrunc,fsync"

        lines += [
            "",
            f"Artifact:   {rel_artifact}",
            f"  size:     {size}",
            f"  SHA1:     {sha1}",
            "",
            f"Build time: {elapsed_str}",
            f"Log:        {rel_log}",
        ]

        if seek_blocks:
            lines += [
                "",
                f"To write to SD card (seek={seek_blocks} → offset {info.bootloader_offset}):",
                f"  dd if={rel_artifact} of=/dev/<device> bs=512 {dd_args}",
                "  (replace <device> with your SD card, e.g. mmcblk1 or sda)",
                "",
                "To test from SD before flashing eMMC, erase eMMC bootloader first:",
                f"  dd if=/dev/zero bs=512 seek={seek_blocks} of=/dev/mmcblk0 count=2",
            ]

        lines.append("=" * 52)

        for line in lines:
            print(line)

        with open(log_path, "a") as log_fh:
            for line in lines:
                log_fh.write(line + "\n")

    @staticmethod
    def _built_artifact(downloads_dir: Path, artifact_name: str) -> Path | None:
        """The image that build() copied to downloads_dir, or None."""
        if artifact_name:
            path = downloads_dir / artifact_name
            return path if path.is_file() else None
        images = list(downloads_dir.glob("barebox-*.img")) if downloads_dir.is_dir() else []
        return max(images, key=lambda p: p.stat().st_mtime) if images else None

    def diff_vs_prebuilt(self, sysimage: str) -> int:
        """Build (if needed) then byte-level diff against the MNT CI artifact."""
        info = self.get_info(sysimage)
        if not info.project:
            print(f"[barebox] barebox is not supported for sysimage '{sysimage}'",
                  file=sys.stderr)
            return 1

        downloads_dir = self.root / "image-gen" / "downloads"
        built_artifact = self._built_artifact(downloads_dir, info.artifact)

        if built_artifact is None:
            print("[barebox] No built artifact found — building first ...")
            rc = self.build(sysimage)
            if rc != 0:
                return rc
            built_artifact = self._built_artifact(downloads_dir, info.artifact)
            if built_artifact is None:
                print(f"[barebox] ERROR: the build left no image in {downloads_dir}", file=sys.stderr)
                return 1

        url = (
            f"https://source.mnt.re/reform/{info.project}"
            f"/-/jobs/artifacts/{info.tag}/raw/images/{built_artifact.name}?job=build"
        )
        return common.diff_against_prebuilt(
            "Barebox Diff Report", built_artifact, info.config_source,
            downloads_dir / "prebuilt-ref" / built_artifact.name, url, with_sha256=False,
        )

    def menuconfig(self, sysimage: str,
                   cross_compile: str = "aarch64-linux-gnu-") -> int:
        info = self.get_info(sysimage)
        if not info.project:
            print(f"[barebox] barebox is not supported for sysimage '{sysimage}'",
                  file=sys.stderr)
            return 1

        checkout_dir = self._barebox_root

        rc = self.prepare(sysimage)
        if rc != 0:
            return rc

        if not (checkout_dir / ".config").is_file():
            defconfig = checkout_dir / "mnt-reform-defconfig"
            if not defconfig.is_file():
                print("[barebox] mnt-reform-defconfig not found in checkout",
                      file=sys.stderr)
                return 1
            print("[barebox] No .config found — copying mnt-reform-defconfig ...")
            shutil.copy2(defconfig, checkout_dir / ".config")

        print(f"[barebox] Running menuconfig for {info.project} ...")
        result = subprocess.run(
            ["make", "menuconfig", "ARCH=arm64",
             f"CROSS_COMPILE={cross_compile}"],
            cwd=str(checkout_dir),
        )
        return result.returncode

    def clean(self, sysimage: str) -> int:
        info = self.get_info(sysimage)
        if not info.project:
            print(f"[barebox] barebox is not supported for sysimage '{sysimage}'",
                  file=sys.stderr)
            return 1

        checkout_dir = self._barebox_root

        if not checkout_dir.is_dir():
            print("[barebox] No checkout found at barebox/ — nothing to clean.")
            return 0

        print("[barebox] Removing barebox/ ...")
        shutil.rmtree(checkout_dir)
        print("[barebox] Done.")
        return 0



def print_barebox_table(infos: list[SysimageBareboxInfo]) -> None:
    col_sysimage = max(len("sysimage"),
                       max((len(i.sysimage) for i in infos), default=0)) + 2
    col_project  = max(len("project"),
                       max((len(i.project) for i in infos), default=0)) + 2
    col_tag      = max(len("tag"),
                       max((len(i.tag) for i in infos), default=0)) + 2
    col_patches  = max(len("patches"), 3) + 2
    col_checkout = max(len("checkout"), 3) + 2
    col_support  = max(len("barebox"), 3) + 2

    header = (
        "sysimage".ljust(col_sysimage)
        + "project".ljust(col_project)
        + "tag".ljust(col_tag)
        + "patches".ljust(col_patches)
        + "checkout".ljust(col_checkout)
        + "barebox".ljust(col_support)
        + "config source location"
    )
    print(header)
    print("-" * len(header))

    for i in infos:
        supported = "yes" if i.project else "no"
        print(
            i.sysimage.ljust(col_sysimage)
            + i.project.ljust(col_project)
            + i.tag.ljust(col_tag)
            + str(i.patch_count).ljust(col_patches)
            + ("yes" if i.has_checkout else "no").ljust(col_checkout)
            + supported.ljust(col_support)
            + i.config_source
        )
