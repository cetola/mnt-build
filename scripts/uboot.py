# SPDX-License-Identifier: MIT
"""U-Boot development workflow helpers."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import bootloader_common as common
from config import REMOTES_FILE, load_bootloader_url


@dataclass
class SysimageUBootInfo:
    sysimage: str
    project: str
    tag: str
    filename: str
    sha1: str
    bootloader_offset: int
    patch_count: int
    has_checkout: bool
    config_source: str
    build_script: str = ""
    defconfig: str = ""
    cross_compile: str = ""
    flashbin_offset: int = 0


class UBootManager:
    def __init__(self, mnt_build_root: Path):
        self.root = mnt_build_root
        self._query_script = mnt_build_root / "scripts" / "uboot-query.sh"
        self._patches_root = mnt_build_root / "xtra-patches" / "u-boot"
        self._uboot_root = mnt_build_root / "uboot"

    def _patch_count(self, project: str) -> int:
        d = self._patches_root / project
        return len(list(d.glob("*.patch"))) if d.is_dir() else 0

    def _has_checkout(self, project: str) -> bool:
        return (self._uboot_root / project).is_dir()

    def get_info(self, sysimage: str) -> SysimageUBootInfo:
        data = common.query_sysimage(self._query_script, sysimage)
        project = data.get("BOOTLOADER_PROJECT", "")
        if not project:
            raise ValueError(f"No BOOTLOADER_PROJECT found for sysimage '{sysimage}'")
        return SysimageUBootInfo(
            sysimage=sysimage,
            project=project,
            tag=data.get("BOOTLOADER_TAG", ""),
            filename=data.get("BOOTLOADER_FILENAME", ""),
            sha1=data.get("BOOTLOADER_SHA1", ""),
            bootloader_offset=int(data.get("BOOTLOADER_OFFSET", "0") or "0"),
            patch_count=self._patch_count(project),
            has_checkout=self._has_checkout(project),
            config_source=common.format_config_source(self.root, data),
            build_script=data.get("BOOTLOADER_BUILD_SCRIPT", ""),
            defconfig=data.get("UBOOT_DEFCONFIG", ""),
            cross_compile=data.get("UBOOT_CROSS_COMPILE", ""),
            flashbin_offset=int(data.get("FLASHBIN_OFFSET", "0") or "0"),
        )

    def prepare(self, sysimage: str) -> int:
        """Clone/fetch U-Boot repo, checkout tag, apply local patches. Stops before building."""
        info = self.get_info(sysimage)
        checkout_dir = self._uboot_root / info.project
        try:
            repo_url = load_bootloader_url(self.root / REMOTES_FILE, info.project)
        except ValueError as e:
            print(f"[uboot] ERROR: {e}", file=sys.stderr)
            return 1
        patches_dir = self._patches_root / info.project

        print(f"[uboot] Preparing {info.project} for {sysimage}")
        print(f"[uboot] Tag:      {info.tag}")
        print(f"[uboot] Checkout: {checkout_dir}")

        if checkout_dir.is_dir():
            print("[uboot] Checkout already exists — skipping clone.")
            print(f"[uboot] To start fresh: mnt-build uboot --sysimage {sysimage} --clean")
            return 0

        print(f"[uboot] Cloning {repo_url} ...")
        subprocess.run(["git", "clone", repo_url, str(checkout_dir)], check=True)

        branch = f"mnt-build/{info.tag}"
        print(f"[uboot] Creating branch {branch} at {info.tag} ...")
        subprocess.run(
            ["git", "-C", str(checkout_dir), "switch", "--no-track", "-c", branch, info.tag],
            check=True,
        )

        patches = sorted(patches_dir.glob("*.patch")) if patches_dir.is_dir() else []
        if not patches:
            print(f"[uboot] No patches to apply (xtra-patches/u-boot/{info.project}/ is empty)")
        else:
            print(f"[uboot] Applying {len(patches)} patch(es) from xtra-patches/u-boot/{info.project}/ ...")
            subprocess.run(
                ["git", "-C", str(checkout_dir), "am", *[str(p) for p in patches]],
                check=True,
            )

        print(f"[uboot] Checkout ready at: uboot/{info.project}/")
        return 0

    def _find_artifact(self, checkout_dir: Path, filename: str) -> Path:
        """Locate the built flash artifact, mirroring fsbl_resolve_source_artifact."""
        candidates = [filename, "flash.bin"] if filename else ["flash.bin"]
        for name in candidates:
            p = checkout_dir / name
            if p.is_file():
                return p
        matches = sorted(checkout_dir.rglob("*-flash.bin"), key=lambda p: p.stat().st_mtime, reverse=True)
        if matches:
            return matches[0]
        raise FileNotFoundError(
            f"Could not find built artifact in {checkout_dir}. "
            "Use a custom build command if the output path differs."
        )

    _BUILD_PREREQS = [
        ("tool",    "make",                    "build-essential",    "build system"),
        ("tool",    "git",                     "git",                "version control"),
        ("tool",    "bison",                   "bison",              "parser generator"),
        ("tool",    "flex",                    "flex",               "lexer generator"),
        ("tool",    "swig",                    "swig",               "Python/C bindings for U-Boot scripts"),
        ("python",  "elftools",                "python3-pyelftools", "ELF parsing for mkimage"),
        ("library", "gnutls",                  "libgnutls28-dev",    "TLS library headers"),
        ("library", "openssl",                 "libssl-dev",         "SSL library headers"),
    ]

    def build(self, sysimage: str, cross_compile: str = "aarch64-linux-gnu-") -> int:
        info = self.get_info(sysimage)
        cross_compile = info.cross_compile or cross_compile
        print("[uboot] Checking build prerequisites ...", flush=True)
        missing = common.missing_prerequisites(self._BUILD_PREREQS, cross_compile)
        if missing:
            common.print_missing_prerequisites("[uboot]", missing)
            return 1

        start_time = time.monotonic()
        checkout_dir = self._uboot_root / info.project

        if not checkout_dir.is_dir():
            print("[uboot] No checkout found — running prepare first ...")
            rc = self.prepare(sysimage)
            if rc != 0:
                return rc

        downloads_dir = self.root / "image-gen" / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        output_path = downloads_dir / info.filename

        timestamp = time.strftime("%Y%m%d-%H%M%S")
        log_path = self.root / f"uboot-build-{sysimage}-{timestamp}.log"
        print(f"[uboot] Log: {log_path.relative_to(self.root)}")

        jobs = str(os.cpu_count() or 4)
        build_env = {**os.environ, "MAKEFLAGS": f"-j{jobs}"}

        print(f"[uboot] Building {info.project} ...")
        print(f"[uboot] CROSS_COMPILE: {cross_compile}")

        build_script = checkout_dir / "build.sh"
        with open(log_path, "w") as log_fh:
            if info.build_script:
                script = self.root / "scripts" / info.build_script
                print(f"[uboot] Running {script.relative_to(self.root)} ...")
                env = {**build_env, "UBOOT_DEFCONFIG": info.defconfig,
                       "CROSS_COMPILE": cross_compile}
                rc = common.run_logged(
                    ["bash", str(script), str(checkout_dir), info.filename],
                    str(checkout_dir), env, log_fh,
                )
            elif build_script.is_file():
                print("[uboot] Running build.sh ...")
                rc = common.run_logged(["bash", "./build.sh"], str(checkout_dir), build_env, log_fh)
            else:
                print("[uboot] Running make ...")
                rc = common.run_logged(
                    ["make", f"-j{jobs}", f"CROSS_COMPILE={cross_compile}"],
                    str(checkout_dir), build_env, log_fh,
                )

        if rc != 0:
            print(f"[uboot] Build failed (exit {rc}). Log: {log_path.relative_to(self.root)}", file=sys.stderr)
            return rc

        artifact = self._find_artifact(checkout_dir, info.filename)
        shutil.copy2(artifact, output_path)

        elapsed = time.monotonic() - start_time
        self._print_build_summary(info, output_path, elapsed, log_path)
        return 0

    def _print_build_summary(
        self, info: SysimageUBootInfo, artifact: Path, elapsed: float, log_path: Path
    ) -> None:
        sha1 = common.file_digest(artifact, "sha1")
        size = artifact.stat().st_size
        elapsed_str = f"{int(elapsed // 60)}m {int(elapsed % 60)}s"

        patches_dir = self._patches_root / info.project
        patch_files = sorted(patches_dir.glob("*.patch")) if patches_dir.is_dir() else []

        seek_blocks = info.bootloader_offset // 512 if info.bootloader_offset else 0

        rel_artifact = artifact.relative_to(self.root) if artifact.is_relative_to(self.root) else artifact
        rel_checkout = (self._uboot_root / info.project).relative_to(self.root)
        rel_log = log_path.relative_to(self.root) if log_path.is_relative_to(self.root) else log_path

        lines = [
            "",
            "=" * 52,
            "U-Boot Build Summary",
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

        lines += [
            "",
            f"Artifact:   {rel_artifact}",
            f"  size:     {size}",
            f"  SHA1:     {sha1}",
            "",
            f"Build time: {elapsed_str}",
            f"Log:        {rel_log}",
            "",
            "To write to SD card:",
        ]
        skip_blocks = info.flashbin_offset // 512
        skip = f" skip={skip_blocks}" if skip_blocks else ""
        with open(artifact, "rb") as fh:
            table_is_free = fh.read(512)[440:] == bytes(72)
        if seek_blocks:
            lines.append(f"  dd if={rel_artifact} of=/dev/<device> bs=512 seek={seek_blocks}{skip} conv=notrunc,fsync")
        elif not skip_blocks and table_is_free:
            lines.append(f"  dd if={rel_artifact} of=/dev/<device> bs=1 count=440 conv=notrunc,fsync")
            lines.append(f"  dd if={rel_artifact} of=/dev/<device> bs=512 skip=1 seek=1 conv=notrunc,fsync")
            lines.append("  (leaves an MBR partition table intact, not for GPT cards)")
        else:
            lines.append(f"  dd if={rel_artifact} of=/dev/<device>{skip} conv=notrunc,fsync")
        lines += [
            "  (replace <device> with your SD card, e.g. sda or mmcblk0)",
            "=" * 52,
        ]

        for line in lines:
            print(line)

        with open(log_path, "a") as log_fh:
            for line in lines:
                log_fh.write(line + "\n")

    def diff_vs_prebuilt(self, sysimage: str, cross_compile: str = "aarch64-linux-gnu-") -> int:
        """Build (if needed) then byte-level diff against the MNT prebuilt artifact.

        Downloads the prebuilt from source.mnt.re (GitLab CI artifacts) for comparison.
        GitLab artifacts expire, so the download is best-effort. A 404 is reported
        clearly rather than treated as an error.
        """
        info = self.get_info(sysimage)
        downloads_dir = self.root / "image-gen" / "downloads"
        built_artifact = downloads_dir / info.filename

        if not built_artifact.is_file():
            print("[uboot] No built artifact found — building first ...")
            rc = self.build(sysimage, cross_compile)
            if rc != 0:
                return rc

        # Not build-fsbl.sh: its SHA1 check would reject any source build that
        # does not match MNT's CI binary.
        url = (
            f"https://source.mnt.re/reform/{info.project}"
            f"/-/jobs/artifacts/{info.tag}/raw/{info.filename}?job=build"
        )
        return common.diff_against_prebuilt(
            "U-Boot Diff Report", built_artifact, info.config_source,
            downloads_dir / "prebuilt-ref" / info.filename, url, with_sha256=True,
        )

    def _find_defconfig(self, checkout_dir: Path, filename: str) -> Path | None:
        """Find the best matching defconfig for a BOOTLOADER_FILENAME.

        The defconfig files live in the checkout root (e.g. rk3588-mnt-pocket-reform_defconfig).
        BOOTLOADER_FILENAME may use a variant prefix (e.g. rk3588s-) that doesn't
        match any defconfig exactly, so fall back to a machine-part match.
        """
        base = filename.removesuffix("-flash.bin") if filename.endswith("-flash.bin") else filename

        exact = checkout_dir / f"{base}_defconfig"
        if exact.is_file():
            return exact

        parts = base.split("-", 1)
        if len(parts) == 2:
            soc_prefix, machine_part = parts
            candidates = sorted(checkout_dir.glob(f"*{machine_part}_defconfig"))
            if candidates:
                # A shared checkout can hold defconfigs for more than one SoC
                # variant of the same machine (e.g. rk3588 and rk3588s both
                # matching "*mnt-pocket-reform_defconfig"). Prefer the one
                # whose SoC prefix matches exactly, so the wrong variant
                # isn't picked just because it sorts first.
                for candidate in candidates:
                    if candidate.name.split("-", 1)[0] == soc_prefix:
                        return candidate
                return candidates[0]

        return None

    def _parse_uboot_subdir_params(self, checkout_dir: Path) -> tuple[str, str] | None:
        """Return (url, sha) for the u-boot sub-repo from build.sh, or None."""
        build_sh = checkout_dir / "build.sh"
        if not build_sh.is_file():
            return None
        m = re.search(
            r'git_shallow_clone\s+(\S+)\s+([0-9a-f]+)\s+u-boot',
            build_sh.read_text(),
        )
        return (m.group(1), m.group(2)) if m else None

    def _init_uboot_subdir(self, checkout_dir: Path, uboot_dir: Path) -> int:
        """Shallow-clone the u-boot sub-repo using the URL and SHA from build.sh."""
        params = self._parse_uboot_subdir_params(checkout_dir)
        if params is None:
            print("[uboot] Could not find u-boot clone parameters in build.sh")
            return 1

        url, sha = params
        print(f"[uboot] Initializing u-boot source ({sha[:12]}) from:")
        print(f"[uboot]   {url}")
        for cmd in [
            ["git", "init", str(uboot_dir)],
            ["git", "-C", str(uboot_dir), "remote", "add", "origin", url],
            ["git", "-C", str(uboot_dir), "fetch", "--depth", "1", "origin", sha],
            ["git", "-C", str(uboot_dir), "checkout", "FETCH_HEAD"],
        ]:
            result = subprocess.run(cmd)
            if result.returncode != 0:
                return result.returncode
        return 0

    def reset(self, sysimage: str) -> int:
        """Reset the inner u-boot/ sub-repo to the SHA expected by build.sh.

        Use this after exporting patches from the development tree to get back
        to a clean state so the next build succeeds.
        """
        info = self.get_info(sysimage)
        checkout_dir = self._uboot_root / info.project
        uboot_dir = checkout_dir / "u-boot"

        if not checkout_dir.is_dir():
            print(f"[uboot] No checkout found at uboot/{info.project}/ — nothing to reset.")
            return 0

        if not uboot_dir.is_dir():
            print("[uboot] u-boot/ sub-repo not present — nothing to reset.")
            return 0

        params = self._parse_uboot_subdir_params(checkout_dir)
        if params is None:
            print("[uboot] Could not read expected SHA from build.sh")
            return 1

        _, sha = params
        print(f"[uboot] Resetting uboot/{info.project}/u-boot/ to {sha[:12]} ...")
        for cmd in [
            ["git", "-C", str(uboot_dir), "reset", "--hard", sha],
            ["git", "-C", str(uboot_dir), "clean", "-fdx"],
        ]:
            result = subprocess.run(cmd)
            if result.returncode != 0:
                return result.returncode
        print("[uboot] Done.")
        return 0

    def menuconfig(self, sysimage: str, cross_compile: str = "aarch64-linux-gnu-") -> int:
        """Run make menuconfig in the U-Boot source tree.

        For MNT's projects the U-Boot source lives in uboot/<project>/u-boot/
        (a sub-repo managed by build.sh). If no .config exists there, the
        matching defconfig is loaded automatically. A sysimage with a
        BOOTLOADER_BUILD_SCRIPT runs that script with --menuconfig instead.
        No prior build required.
        """
        info = self.get_info(sysimage)
        cross_compile = info.cross_compile or cross_compile
        checkout_dir = self._uboot_root / info.project
        uboot_dir = checkout_dir / "u-boot"

        if not checkout_dir.is_dir():
            print("[uboot] No checkout found — running prepare first ...")
            rc = self.prepare(sysimage)
            if rc != 0:
                return rc

        if info.build_script:
            script = self.root / "scripts" / info.build_script
            print(f"[uboot] Running {script.relative_to(self.root)} --menuconfig ...")
            env = {**os.environ, "UBOOT_DEFCONFIG": info.defconfig, "CROSS_COMPILE": cross_compile}
            return subprocess.run(
                ["bash", str(script), "--menuconfig", str(checkout_dir)], env=env,
            ).returncode

        if not uboot_dir.is_dir():
            rc = self._init_uboot_subdir(checkout_dir, uboot_dir)
            if rc != 0:
                return rc

        if not (uboot_dir / ".config").is_file():
            print("[uboot] No .config found — loading defconfig ...")
            defconfig = self._find_defconfig(checkout_dir, info.filename)
            if defconfig is None:
                print(f"[uboot] Could not find a matching defconfig in uboot/{info.project}/")
                available = sorted(checkout_dir.glob("*_defconfig"))
                if available:
                    print("[uboot] Available defconfigs:")
                    for f in available:
                        print(f"[uboot]   {f.name}")
                return 1
            print(f"[uboot] Using defconfig: {defconfig.name}")
            shutil.copy2(defconfig, uboot_dir / "configs" / defconfig.name)
            result = subprocess.run(
                ["make", defconfig.name, f"CROSS_COMPILE={cross_compile}", "ARCH=arm64"],
                cwd=str(uboot_dir),
            )
            if result.returncode != 0:
                return result.returncode

        print(f"[uboot] Running menuconfig for {info.project} ...")
        result = subprocess.run(
            ["make", "menuconfig", f"CROSS_COMPILE={cross_compile}", "ARCH=arm64"],
            cwd=str(uboot_dir),
        )
        return result.returncode

    def clean(self, sysimage: str) -> int:
        info = self.get_info(sysimage)
        checkout_dir = self._uboot_root / info.project

        if not checkout_dir.is_dir():
            print(f"[uboot] No checkout found at uboot/{info.project}/ — nothing to clean.")
            return 0

        print(f"[uboot] Removing uboot/{info.project}/ ...")
        shutil.rmtree(checkout_dir)
        print("[uboot] Done.")
        return 0

    def list_sysimages(self) -> list[SysimageUBootInfo]:
        results = []
        for sysimage in common.query_sysimages(self._query_script):
            try:
                results.append(self.get_info(sysimage))
            except (ValueError, subprocess.CalledProcessError) as e:
                print(f"WARNING: failed to query config for {sysimage}: {e}", file=sys.stderr)
        return results


def print_sysimage_table(infos: list[SysimageUBootInfo]) -> None:
    col_sysimage = max(len("sysimage"),   max((len(i.sysimage) for i in infos), default=0)) + 2
    col_project  = max(len("project"),    max((len(i.project)  for i in infos), default=0)) + 2
    col_tag      = max(len("tag"),        max((len(i.tag)      for i in infos), default=0)) + 2
    col_patches  = max(len("patches"), 3) + 2
    col_checkout = max(len("checkout"), 3) + 2

    header = (
        "sysimage".ljust(col_sysimage)
        + "project".ljust(col_project)
        + "tag".ljust(col_tag)
        + "patches".ljust(col_patches)
        + "checkout".ljust(col_checkout)
        + "config source location"
    )
    print(header)
    print("-" * len(header))

    for i in infos:
        print(
            i.sysimage.ljust(col_sysimage)
            + i.project.ljust(col_project)
            + i.tag.ljust(col_tag)
            + str(i.patch_count).ljust(col_patches)
            + ("yes" if i.has_checkout else "no").ljust(col_checkout)
            + i.config_source
        )
