# SPDX-License-Identifier: MIT
import logging
import os
import shutil
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from config import (
    BuildConfig, DEFAULT_CROSS_COMPILE, DEFAULT_KERNEL_ONLY,
    EXTRA_DTB_PATHS_BY_ARCH, REFORM_TOOLS_TAG, VENDOR_CONFIG_MAP_BY_ARCH,
    arch_uses_dtbs,
)
from errors import BuildError, PatchStats
from kernel_repo import KernelRepo
from logging_setup import Colors, log_phase
from reform_tools import ensure_reform_tools
from runner import CommandRunner

class KernelBuilder:
    def __init__(self, config: BuildConfig, logger: logging.Logger,
                 arch: str = "arm64",
                 cross_compile: str = DEFAULT_CROSS_COMPILE,
                 kernel_only: bool = DEFAULT_KERNEL_ONLY,
                 dtbs_only: bool = False,
                 modules_only: bool = False):
        self.config = config
        self.logger = logger
        self.arch = arch
        self.cross_compile = cross_compile.strip() if cross_compile else ""
        self.kernel_only = kernel_only
        self.dtbs_only = dtbs_only
        self.modules_only = modules_only
        self.patch_dirs_used: List[Path] = []
        self.patch_stats: Optional[PatchStats] = None
        self.reform_tools_sha: Optional[str] = None
        # Untracked files in the kernel tree before source prep. None until the
        # tree has been verified clean, so restore_kernel_tree() never runs on
        # a tree that held someone's uncommitted work.
        self._untracked_before: Optional[set] = None
        self._created_files: set = set()
        self.runner = CommandRunner(config, logger)
        self.run_command = self.runner.run
        self.repo = KernelRepo(config, logger, self.runner)

    def log_phase(self, name: str):
        log_phase(self.logger, name)

    def ensure_reform_tools(self):
        self.reform_tools_sha = ensure_reform_tools(self.config.build_dir, self.logger.info)
        self.logger.info(f"reform-tools {REFORM_TOOLS_TAG} at {self.reform_tools_sha}")

    def _make_kernel_vars(self) -> List[str]:
        args = [f"ARCH={self.arch}", f"LOCALVERSION={self.config.localversion}"]
        if self.cross_compile:
            args.append(f"CROSS_COMPILE={self.cross_compile}")
        return args

    def _uses_dtbs(self) -> bool:
        return arch_uses_dtbs(self.arch)

    def kernel_image_path(self) -> Path:
        return self.config.linux_dir / self._kernel_image_relative_path()

    def modules_install_path(self) -> Path:
        return self.config.linux_dir / "modules" / "lib" / "modules" / self.config.kernel_release

    def _kernel_image_make_target(self) -> str:
        if self.arch == "x86_64":
            return "bzImage"
        return "Image"

    def _kernel_image_relative_path(self) -> Path:
        if self.arch == "x86_64":
            return Path("arch/x86/boot/bzImage")
        return Path(f"arch/{self.arch}/boot/{self._kernel_image_make_target()}")

    def _kernel_srcarch(self) -> str:
        if self.arch == "x86_64":
            return "x86"
        return self.arch

    # ------------------------------------------------------------------
    # Prerequisites
    # ------------------------------------------------------------------

    def check_prerequisites(self, run_olddefconfig: bool = False):
        self.logger.info("Checking prerequisites...")

        if not (self.config.linux_dir / "Makefile").exists():
            raise BuildError(f"Kernel source not found at: {self.config.linux_dir}")

        if run_olddefconfig:
            if not self.config.defconfig_file.exists():
                raise BuildError(f"defconfig file not found: {self.config.defconfig_file}")
        else:
            if not self.config.config_file.exists():
                raise BuildError(f"Config file not found: {self.config.config_file}")

        self.logger.info("Verifying build toolchain via 'make kernelversion'...")
        make_cmd = ['make', *self._make_kernel_vars(), 'kernelversion']

        result = self.run_command(make_cmd, cwd=self.config.linux_dir, check=False)
        if result.returncode != 0:
            raise BuildError(
                "Toolchain check failed ('make kernelversion' did not succeed). "
                "Ensure build tools are installed and CROSS_COMPILE is set correctly."
            )

        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} Toolchain check passed "
                         f"(kernel version: {result.stdout.strip()})")

    # ------------------------------------------------------------------
    # Patching
    # ------------------------------------------------------------------

    def apply_patches(self) -> PatchStats:
        stats = PatchStats()

        self.logger.info("Applying extra kernel patches...")
        stats.set_found(self._apply_xtra_patch_sets(stats))

        self.patch_stats = stats
        self._record_created_files()

        if not stats.found:
            self.logger.info("No patches to apply. Building the kernel as committed.")
            return stats

        self.logger.info("Patch application complete!")
        self.logger.info(f"Succeeded: {stats.success}")
        self.logger.info(f"Failed:    {stats.failed}")
        self.logger.info(f"Total:     {stats.total}")

        return stats

    def _apply_xtra_patch_sets(self, stats: PatchStats) -> int:
        """Apply versioned extra patches to linux or supported sibling trees."""
        xtra_dir = self.config.xtra_patches_dir
        if not xtra_dir.exists():
            self.logger.info(f"No patches found in {xtra_dir} (directory does not exist)")
            return 0

        target_map = {
            "reform-tools": self.config.reform_tools_dir,
        }
        # (patches_dir, target_dir, failed_log_path, label, patch_files)
        target_specs: list[tuple[Path, Path, Path, str, list[Path]]] = []
        linux_patch_files: list[Path] = []

        for patch_file in sorted(xtra_dir.rglob("*.patch")):
            relative_patch = patch_file.relative_to(xtra_dir)
            top_level = relative_patch.parts[0]

            if top_level in target_map:
                continue

            linux_patch_files.append(patch_file)

        target_specs.append((
            xtra_dir,
            self.config.linux_dir,
            self.config.failed_patch_log("-xtra"),
            "extra",
            linux_patch_files,
        ))

        for bucket_name, target_dir in target_map.items():
            bucket_dir = xtra_dir / bucket_name
            bucket_patch_files = sorted(bucket_dir.rglob("*.patch")) if bucket_dir.exists() else []
            target_specs.append((
                bucket_dir,
                target_dir,
                self.config.failed_patch_log(f"-xtra-{bucket_name}"),
                f"extra:{bucket_name}",
                bucket_patch_files,
            ))

        total_patch_count = 0
        for patches_dir, target_dir, failed_log_path, label, patch_files in target_specs:
            total_patch_count += self._apply_patch_set(
                patches_dir,
                target_dir,
                failed_log_path,
                label,
                on_success=stats.add_success,
                on_failure=stats.add_failure,
                patch_files=patch_files,
            )

        return total_patch_count

    def _apply_patch_set(
        self,
        patches_dir: Path,
        target_dir: Path,
        failed_log_path: Path,
        label: str,
        on_success,
        on_failure,
        patch_files: List[Path],
    ) -> int:
        """Apply patch_files, recording results via callbacks.

        Args:
            patches_dir:      Directory the patches come from, for log messages.
            target_dir:       Repository root to apply patches against.
            failed_log_path:  File to write failure details to (cleared before use).
            label:            Qualifier for log messages (e.g. "extra").
            on_success:       Callable invoked (no args) for each successful patch.
            on_failure:       Callable invoked (patch_name) for each failed patch.
            patch_files:      The .patch files to apply, in order.
        """
        qualifier = f" ({label})"
        if not target_dir.exists():
            self.logger.warning(f"Skipping{qualifier} patches from {patches_dir}; target does not exist: {target_dir}")
            return 0

        if not patch_files:
            self.logger.warning(f"No patches found in {patches_dir}")
            return 0

        if patches_dir not in self.patch_dirs_used:
            self.patch_dirs_used.append(patches_dir)

        self.logger.info(f"Found {len(patch_files)}{qualifier} patches to apply to {target_dir}")

        if failed_log_path.exists():
            failed_log_path.unlink()

        failed_log_entries = []

        for patch_file in patch_files:
            patch_name = str(patch_file.relative_to(patches_dir))
            self.logger.debug(f"Processing{qualifier} patch: {patch_name}")

            with open(patch_file, 'r') as f:
                patch_content = f.read()

            dry_run_result = self.run_command(
                ['patch', '-p1', '--no-backup-if-mismatch', '--dry-run'],
                cwd=target_dir,
                input_data=patch_content,
                check=False,
                log_cmd=False
            )

            if dry_run_result.returncode == 0:
                apply_result = self.run_command(
                    ['patch', '-p1', '--no-backup-if-mismatch'],
                    cwd=target_dir,
                    input_data=patch_content,
                    check=False,
                    log_cmd=False
                )
                if apply_result.returncode == 0:
                    self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} Applied{qualifier}: {patch_name}")
                    on_success()
                else:
                    self.logger.warning(f"{Colors.RED}✗{Colors.RESET} Failed to apply{qualifier}: {patch_name}")
                    on_failure(patch_name)
                    failed_log_entries.append(self._format_failed_patch(patch_name, apply_result))
            else:
                self.logger.warning(f"{Colors.RED}✗{Colors.RESET} Failed{qualifier} (dry-run): {patch_name}")
                on_failure(patch_name)
                failed_log_entries.append(self._format_failed_patch(patch_name, dry_run_result))

        if failed_log_entries:
            with open(failed_log_path, 'w') as f:
                f.write('\n'.join(failed_log_entries))
            self.logger.warning(f"Failed{qualifier} patches logged to: {failed_log_path}")

        return len(patch_files)

    def _format_failed_patch(self, patch_name: str, result: subprocess.CompletedProcess) -> str:
        return (
            f"{'=' * 60}\n"
            f"Failed patch: {patch_name}\n"
            f"{'-' * 60}\n"
            f"{result.stdout}\n"
            f"{result.stderr}\n"
        )

    # ------------------------------------------------------------------
    # Kernel source
    # ------------------------------------------------------------------

    def require_clean_kernel_tree(self):
        """Refuse a dirty checkout, then note its untracked files for restore_kernel_tree()."""
        self.repo.require_clean()
        self._untracked_before = self.repo.untracked_files()

    def _record_created_files(self):
        """Note files that patching or DTS setup added to a persistent kernel checkout."""
        if self._untracked_before is None:
            return
        self._created_files |= self.repo.untracked_files() - self._untracked_before

    def restore_kernel_tree(self):
        """Take xtra-patches and custom DTS files back out of a persistent kernel checkout."""
        if self._untracked_before is None:
            return
        self._untracked_before = None

        self.logger.info(f"Restoring {self.config.linux_dir} to its committed state...")
        self.run_command(['git', 'checkout', 'HEAD', '--', '.'], cwd=self.config.linux_dir)
        for name in sorted(self._created_files):
            (self.config.linux_dir / name).unlink(missing_ok=True)
        self.logger.info(
            f"{Colors.GREEN}✓{Colors.RESET} Kernel tree restored "
            f"({len(self._created_files)} added file(s) removed)"
        )
        self._created_files = set()

    def prepare_kernel_source(self, skip_git_operations: bool = False):
        if skip_git_operations:
            if not (self.config.linux_dir / ".git").exists():
                raise BuildError(f"Not a git repository: {self.config.linux_dir}")
            self.require_clean_kernel_tree()
            head = self.run_command(
                ['git', 'log', '-1', '--format=%h %s'], cwd=self.config.linux_dir, log_cmd=False
            ).stdout.strip()
            self.logger.info(f"Skipping git checkout. Building what is checked out: {head}")
        else:
            self.require_clean_kernel_tree()
            self.repo.checkout_tag()
        self._check_kernel_version()

    def _check_kernel_version(self):
        self.repo.check_kernel_version(self._make_kernel_vars())

    def setup_custom_dts_files(self):
        """Copy not-yet-committed DTS files from xtra-dtbs/ and update vendor Makefiles.

        Board DTS files that MNT ships are commits in the kernel branch already.
        """
        if not self._uses_dtbs():
            self.logger.info(f"Skipping custom DTS setup for ARCH={self.arch}")
            return

        # List of (source_path, name, vendor, config_sym)
        all_dts: list[tuple] = []

        vendor_map = VENDOR_CONFIG_MAP_BY_ARCH[self.arch]
        other_arch_vendors = {
            vendor for arch, vendors in VENDOR_CONFIG_MAP_BY_ARCH.items()
            if arch != self.arch for vendor in vendors
        }
        xtra_dir = self.config.xtra_dtbs_dir
        if xtra_dir.exists():
            for vendor_dir in sorted(xtra_dir.iterdir()):
                if not vendor_dir.is_dir():
                    continue
                vendor = vendor_dir.name
                config_sym = vendor_map.get(vendor)
                if config_sym is None:
                    if vendor not in other_arch_vendors:
                        self.logger.warning(f"Unknown vendor '{vendor}' in xtra-dtbs, skipping")
                    continue
                for dts_file in sorted(vendor_dir.glob("*.dts")):
                    all_dts.append((dts_file, dts_file.name, vendor, config_sym))
            if all_dts:
                self.logger.info(f"Found {len(all_dts)} extra DTS file(s) in {xtra_dir}")

        self.logger.info(f"Adding {len(all_dts)} custom DTS files...")

        for source, name, vendor, _ in all_dts:
            if not source.exists():
                raise BuildError(f"Custom DTS file not found: {source}")
            dts_dest = self.config.linux_dir / f"arch/{self._kernel_srcarch()}/boot/dts/{vendor}/{name}"
            shutil.copy2(source, dts_dest)
            self.logger.info(f"  Copied {name} to {vendor}/")

        # Group by vendor to avoid processing the same Makefile multiple times
        vendors_to_update: dict = {}
        for _, name, vendor, config_sym in all_dts:
            if vendor not in vendors_to_update:
                vendors_to_update[vendor] = []
            vendors_to_update[vendor].append((name.replace('.dts', '.dtb'), config_sym))

        for vendor, dtb_entries in vendors_to_update.items():
            self.logger.info(f"Modifying {vendor} dts Makefile...")
            makefile = self.config.linux_dir / f"arch/{self._kernel_srcarch()}/boot/dts/{vendor}/Makefile"
            makefile_content = makefile.read_text() if makefile.exists() else ""

            entries_to_add = []
            for dtb_name, config in dtb_entries:
                if dtb_name not in makefile_content:
                    entries_to_add.append(f"dtb-$({config}) += {dtb_name}\n")
                    self.logger.info(f"  Adding {dtb_name} to {vendor} Makefile")

            if entries_to_add:
                with open(makefile, "a") as f:
                    f.write("\n" + "".join(entries_to_add))

        extra_dtb_paths = EXTRA_DTB_PATHS_BY_ARCH.get(self.arch, [])
        if extra_dtb_paths:
            self.logger.info(f"Also shipping {len(extra_dtb_paths)} upstream DTB(s) (built by kernel, not copied):")
            for path in extra_dtb_paths:
                self.logger.info(f"  {Path(path).name}")

        self._record_created_files()

    # ------------------------------------------------------------------
    # Config management
    # ------------------------------------------------------------------

    def update_config_with_olddefconfig(self):
        """Prepare the kernel like a normal build, run olddefconfig, then save
        the result back to the configs directory."""
        self.logger.info("Updating kernel config with olddefconfig...")
        self.logger.info("Preparing kernel to build state before running olddefconfig...")

        if not self.config.defconfig_file.exists():
            raise BuildError(f"defconfig not found: {self.config.defconfig_file}")
        self.logger.info(f"Copying {self.config.defconfig_file} to .config...")
        shutil.copy2(self.config.defconfig_file, self.config.linux_dir / '.config')

        self.logger.info("Running olddefconfig to update config defaults...")
        self.run_command([
            'make',
            *self._make_kernel_vars(),
            'olddefconfig'
        ], cwd=self.config.linux_dir)

        self.logger.info(f"Saving updated config to {self.config.config_file}...")
        self.config.config_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.config.linux_dir / '.config', self.config.config_file)

        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} Config updated successfully")

    def clean_in_tree_kernel_artifacts(self):
        """Remove in-tree Kbuild outputs while preserving the patched checkout."""
        self.logger.info("Cleaning in-tree kernel build artifacts...")
        self.run_command([
            'make',
            *self._make_kernel_vars(),
            'mrproper'
        ], cwd=self.config.linux_dir)
        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} In-tree kernel artifacts removed")

    # ------------------------------------------------------------------
    # Kernel build
    # ------------------------------------------------------------------

    def build_kernel(self, skip_git_operations: bool = False, run_olddefconfig: bool = False):
        """Build the Linux kernel.

        Args:
            skip_git_operations: If True, do not switch branches. Build the
                                  kernel checkout as it stands.
            run_olddefconfig: If True, update config using olddefconfig before building.
        """
        self.logger.info(f"Building kernel {self.config.version}...")
        start_time = datetime.now()

        self.log_phase("Source Prep")
        self.prepare_kernel_source(skip_git_operations)

        self.log_phase("Patching")
        patch_stats = self.apply_patches()
        if patch_stats.failed > 0:
            self.logger.warning(
                f"{patch_stats.failed} patches failed to apply. "
                "Build will continue, but may fail or produce unexpected results."
            )

        if self._uses_dtbs():
            self.log_phase("DTS Setup")
            self.setup_custom_dts_files()
        else:
            self.logger.info(f"Skipping DTS setup for ARCH={self.arch}")

        if run_olddefconfig:
            self.log_phase("Config Update")
            self.update_config_with_olddefconfig()
        else:
            self.logger.info("Copying kernel config...")
            shutil.copy2(self.config.config_file, self.config.linux_dir / '.config')

        if self.kernel_only:
            self.logger.info(
                f"Compiling kernel image only with {self.config.jobs} jobs "
                "(skipping dtbs and modules)..."
            )
            make_targets = [self._kernel_image_make_target()]
        elif self.dtbs_only:
            if not self._uses_dtbs():
                raise BuildError(f"--dtbs-only is not supported for ARCH={self.arch}")
            self.logger.info(f"Compiling DTBs only with {self.config.jobs} jobs...")
            make_targets = ['dtbs']
        elif self.modules_only:
            self.logger.info(f"Compiling modules only with {self.config.jobs} jobs...")
            make_targets = ['modules']
        else:
            self.logger.info(f"Compiling kernel with {self.config.jobs} jobs (this may take a while)...")
            make_targets = [self._kernel_image_make_target(), 'modules']
            if self._uses_dtbs():
                make_targets.insert(1, 'dtbs')

        self.log_phase("Compile")
        self.run_command(
            [
                'make',
                f'-j{self.config.jobs}',
                *self._make_kernel_vars(),
                *make_targets,
            ],
            cwd=self.config.linux_dir,
            stream_output=True
        )

        if not self.kernel_only and not self.dtbs_only:
            modules_dir = self.config.linux_dir / "modules"
            self.logger.info(f"Installing modules to {modules_dir}...")
            if modules_dir.exists():
                shutil.rmtree(modules_dir)
            self.log_phase("Module Install")
            self.run_command(
                [
                    'make',
                    *self._make_kernel_vars(),
                    f'INSTALL_MOD_PATH={modules_dir}',
                    'modules_install'
                ],
                stream_output=True,
                cwd=self.config.linux_dir
            )

        elapsed = (datetime.now() - start_time).total_seconds()
        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} Kernel built in {elapsed:.0f} seconds")

    # ------------------------------------------------------------------
    # Out-of-tree module builds
    # ------------------------------------------------------------------

    def build_lpc_module(self):
        self.logger.info("Building LPC module...")
        lpc_dir = self.config.build_dir / "reform-tools" / "lpc"

        if not lpc_dir.exists():
            raise BuildError(f"LPC module directory not found: {lpc_dir}")

        self.run_command([
            'make',
            *self._make_kernel_vars(),
            f'-C{self.config.linux_dir}',
            f'M={lpc_dir}',
            f'-j{self.config.jobs}'
        ], cwd=lpc_dir)

        if not (lpc_dir / "reform2_lpc.ko").exists():
            raise BuildError("LPC module build failed - reform2_lpc.ko not found")

        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} LPC module built")

    def build_rtl8852bs_module(self):
        if self.arch != "riscv":
            return

        self.logger.info("Building RTL8852BS module...")
        root = self.config.build_dir
        self.run_command([
            'env',
            f'KDIR={self.config.linux_dir}',
            f'CROSS_COMPILE={self.cross_compile or ""}',
            f'JOBS={self.config.jobs}',
            'bash', str(root / "extmod/rtl8852bs/build.sh"),
        ], cwd=root, stream_output=True)

        self.run_command([
            'make',
            *self._make_kernel_vars(),
            f'-C{self.config.linux_dir}',
            f'M={root / "extmod-build/rtl8852bs/work"}',
            f'INSTALL_MOD_PATH={self.config.linux_dir / "modules"}',
            'INSTALL_MOD_STRIP=1',
            'modules_install'
        ], cwd=root, stream_output=True)

        if not any((self.modules_install_path() / "updates").glob("8852bs.ko*")):
            raise BuildError("RTL8852BS module was not installed into the modules tree")

        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} RTL8852BS module built")

    # ------------------------------------------------------------------
    # Rebuilding a few modules against an existing build
    # ------------------------------------------------------------------

    def resolve_module_targets(self, targets: List[str]) -> dict:
        """Map module directories to the module names wanted from each.

        A target is a directory in the kernel tree (all its modules), a path
        to one .ko, or the name of a module installed by the last full build.
        An empty set of names means every module in the directory.
        """
        order = self.modules_install_path() / "modules.order"
        installed = order.read_text().split() if order.exists() else []
        wanted: dict = {}
        for target in targets:
            path = Path(target.rstrip('/'))
            if path.suffix == '.ko' and len(path.parts) > 1:
                directory, name = path.parent, path.stem
            elif len(path.parts) > 1:
                directory, name = path, None
            else:
                stem = path.stem if path.suffix == '.ko' else path.name
                matches = [Path(line) for line in installed if Path(line).stem == stem]
                if len(matches) != 1:
                    raise BuildError(
                        f"'{target}' matches {len(matches)} modules in {order}. "
                        "Give the module's directory or .ko path in the kernel tree instead."
                    )
                relative = matches[0].parts
                if relative[0] == "kernel":
                    relative = relative[1:]
                directory, name = Path(*relative).parent, stem
            names = wanted.setdefault(directory, set())
            if name is None:
                names.add('*')
            else:
                names.add(name)
        return {d: (set() if '*' in n else n) for d, n in wanted.items()}

    def _require_previous_build(self):
        linux_dir = self.config.linux_dir
        release_file = linux_dir / "include" / "config" / "kernel.release"
        symvers = linux_dir / "Module.symvers"
        if not ((linux_dir / ".config").exists() and release_file.exists() and symvers.exists()):
            raise BuildError(
                f"{linux_dir} has no finished kernel build to build modules against. "
                "Run 'mnt-build build' first."
            )
        release = release_file.read_text().strip()
        if release != self.config.kernel_release:
            raise BuildError(
                f"{linux_dir} was last built as {release}, not {self.config.kernel_release}. "
                "Run 'mnt-build build' first."
            )
        with open(symvers) as f:
            exporters = (line.split('\t')[2] for line in f if line.count('\t') >= 2)
            if not any(exporter != "vmlinux" for exporter in exporters):
                raise BuildError(
                    f"{symvers} lists no symbols exported by modules. "
                    "Run 'mnt-build build' or 'mnt-build build --modules-only' first."
                )

    def _require_unchanged_config(self):
        """The modules must match the built kernel, so the config may not move."""
        linux_dir = self.config.linux_dir
        trial = linux_dir / ".config.mnt-module"
        shutil.copy2(linux_dir / ".config", trial)
        try:
            self.run_command(
                ['make', *self._make_kernel_vars(), f'KCONFIG_CONFIG={trial.name}',
                 'olddefconfig'],
                cwd=linux_dir
            )

            def settings(path: Path) -> set:
                return {line for line in path.read_text().splitlines()
                        if line.startswith('CONFIG_') or line.endswith('is not set')}

            changed = settings(linux_dir / ".config") ^ settings(trial)
        finally:
            trial.unlink(missing_ok=True)
            (linux_dir / (trial.name + ".old")).unlink(missing_ok=True)
        if changed:
            shown = '\n'.join(f"  {line}" for line in sorted(changed)[:10])
            raise BuildError(
                "The patches change the kernel config since the last build:\n"
                f"{shown}\nRun 'mnt-build build' instead."
            )

    def _package_module(self, ko: Path, output_dir: Path) -> Path:
        """Copy a built module to output_dir, signed and compressed as installed."""
        linux_dir = self.config.linux_dir
        release = self.config.kernel_release
        if f"vermagic={release} ".encode() not in ko.read_bytes():
            raise BuildError(f"{ko} was not built for {release}.")

        dest = output_dir / ko.name
        shutil.copy2(ko, dest)

        settings = dict(
            line.split('=', 1)
            for line in (linux_dir / ".config").read_text().splitlines()
            if line.startswith('CONFIG_') and '=' in line
        )
        if settings.get('CONFIG_MODULE_SIG_ALL') == 'y':
            key = linux_dir / "certs" / "signing_key.pem"
            cert = linux_dir / "certs" / "signing_key.x509"
            digest = settings.get('CONFIG_MODULE_SIG_HASH', '').strip('"')
            self.run_command(
                [str(linux_dir / "scripts" / "sign-file"), digest, str(key), str(cert),
                 str(dest)],
                cwd=linux_dir
            )

        if settings.get('CONFIG_MODULE_COMPRESS_ALL') != 'y':
            return dest
        for option, command, suffix in (
            ('CONFIG_MODULE_COMPRESS_XZ', ['xz', '--check=crc32', '--lzma2=dict=1MiB', '-f'], '.xz'),
            ('CONFIG_MODULE_COMPRESS_ZSTD', ['zstd', '-T0', '--rm', '-f', '-q'], '.zst'),
            ('CONFIG_MODULE_COMPRESS_GZIP', ['gzip', '-n', '-f'], '.gz'),
        ):
            if settings.get(option) == 'y':
                self.run_command([*command, str(dest)], cwd=output_dir)
                return dest.with_name(dest.name + suffix)
        raise BuildError("Module compression is enabled but its format is not recognized.")

    def build_selected_modules(self, targets: List[str]) -> List[Path]:
        """Rebuild some modules against the last build, without touching it.

        Uses 'make M=<directory>', which reads the symbol table of the whole
        build and leaves it alone. A plain 'make path/to/module.ko' would
        overwrite it.
        """
        self._require_previous_build()
        self.prepare_kernel_source(skip_git_operations=True)
        self.log_phase("Patching")
        if self.apply_patches().failed:
            raise BuildError("Not building modules from a partly patched tree.")
        self._require_unchanged_config()
        wanted = self.resolve_module_targets(targets)

        output_dir = self.config.build_dir / "module-out" / self.config.kernel_release
        output_dir.mkdir(parents=True, exist_ok=True)
        built: List[Path] = []
        self.log_phase("Compile")
        for directory, names in wanted.items():
            source = self.config.linux_dir / directory
            if not (source / "Makefile").exists():
                raise BuildError(f"No Makefile in {source}")
            self.run_command(
                ['make', f'-j{self.config.jobs}', *self._make_kernel_vars(),
                 f'M={directory}', 'modules'],
                cwd=self.config.linux_dir, stream_output=True
            )
            produced = [Path(line).stem for line in (source / "modules.order").read_text().split()]
            missing = names - set(produced)
            if missing:
                raise BuildError(
                    f"{directory} built no module named {', '.join(sorted(missing))}. "
                    f"It built: {', '.join(produced) or 'nothing'}"
                )
            for name in produced:
                if not names or name in names:
                    built.append(self._package_module(source / f"{name}.ko", output_dir))
        if not built:
            raise BuildError("No modules were built.")
        return built

    # ------------------------------------------------------------------
    # Headers tree
    # ------------------------------------------------------------------

    def install_extmod_build_tree(self, dest_dir: Optional[Path] = None) -> Path:
        """Install a kernel header tree suitable for out-of-tree module builds.

        Wraps scripts/package/install-extmod-build and runs prepare/modules_prepare
        first to ensure generated headers are up to date.
        """
        self.logger.info("Installing external-module build tree...")

        if dest_dir is None:
            dest_dir = self.config.build_dir / "headers-extmod"

        install_script = self.config.linux_dir / "scripts" / "package" / "install-extmod-build"
        if not install_script.exists():
            raise BuildError(f"install-extmod-build script not found: {install_script}")

        config_path = self.config.linux_dir / ".config"
        if not config_path.exists():
            raise BuildError(f"Kernel config not found: {config_path}")

        original_config = config_path.read_bytes()

        cc = f'{self.cross_compile}gcc' if self.cross_compile else 'gcc'
        hostcc = os.environ.get('HOSTCC', 'gcc')
        try:
            self.run_command(
                ['make', f'-j{self.config.jobs}', *self._make_kernel_vars(), 'prepare'],
                stream_output=True,
                cwd=self.config.linux_dir
            )
            self.run_command(
                ['make', f'-j{self.config.jobs}', *self._make_kernel_vars(), 'modules_prepare'],
                stream_output=True,
                cwd=self.config.linux_dir
            )

            if dest_dir.exists():
                shutil.rmtree(dest_dir)
            dest_dir.parent.mkdir(parents=True, exist_ok=True)

            env_cmd = [
                'env',
                f'ARCH={self.arch}',
                f'SRCARCH={self._kernel_srcarch()}',
                f'srctree={self.config.linux_dir}',
                'MAKE=make',
                f'CC={cc}',
                f'HOSTCC={hostcc}',
            ]
            if self.cross_compile:
                env_cmd.append(f'CROSS_COMPILE={self.cross_compile}')

            self.run_command(
                [
                    *env_cmd,
                    str(install_script),
                    str(dest_dir),
                ],
                stream_output=True,
                cwd=self.config.linux_dir
            )

            required_paths = [
                dest_dir / 'Makefile',
                dest_dir / 'include',
                dest_dir / 'scripts',
                dest_dir / 'Module.symvers',
            ]
            missing = [p for p in required_paths if not p.exists()]
            if missing:
                missing_str = ', '.join(str(p) for p in missing)
                raise BuildError(f"install-extmod-build output incomplete, missing: {missing_str}")
        finally:
            current_config = config_path.read_bytes()
            if current_config != original_config:
                config_path.write_bytes(original_config)
                self.logger.warning("Header preparation modified .config; restored original build config.")

        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} Installed extmod build tree: {dest_dir}")
        return dest_dir

    # ------------------------------------------------------------------
    # Tarball creation
    # ------------------------------------------------------------------

    def collect_dtbs(self) -> Path:
        """Copy built DTBs into <build_dir>/dtbs/, named with the kernel release suffix."""
        dtbs_dir = self.config.build_dir / "dtbs"
        if dtbs_dir.exists():
            shutil.rmtree(dtbs_dir)
        dtbs_dir.mkdir(parents=True)

        for dtb_path in self.config.dtb_files:
            if not dtb_path.exists():
                raise BuildError(f"DTB not found: {dtb_path}")
            dest_name = dtb_path.name.replace('.dtb', f'-{self.config.kernel_release}.dtb')
            shutil.copy2(dtb_path, dtbs_dir / dest_name)
            self.logger.info(f"  {dest_name}")

        self.logger.info(f"{Colors.GREEN}✓{Colors.RESET} DTBs collected: {dtbs_dir}")
        return dtbs_dir

    def _finalize_tarball(self, output_path: Path, label: str) -> Path:
        dest_path = self.config.build_dir / output_path.name
        if dest_path.exists():
            dest_path.unlink()
        output_path.rename(dest_path)
        size_mb = dest_path.stat().st_size / (1024 * 1024)
        self.logger.info(
            f"{Colors.GREEN}✓{Colors.RESET} {label} tarball created: "
            f"{dest_path.name} ({size_mb:.1f} MB)"
        )
        return dest_path

    def create_headers_tarball(self, headers_dir: Optional[Path] = None):
        self.logger.info("Creating headers tarball...")

        if headers_dir is None:
            headers_dir = self.config.build_dir / "headers-extmod"

        if not headers_dir.exists():
            raise BuildError(f"Headers directory not found: {headers_dir}")

        if self.config.output_headers_tar.exists():
            self.config.output_headers_tar.unlink()

        with tarfile.open(self.config.output_headers_tar, 'w:gz') as tar:
            tar.add(headers_dir, arcname=f"linux-{self.config.build_version}")

        self._finalize_tarball(self.config.output_headers_tar, "Headers")

    def create_module_tarballs(self):
        """Create separate tarballs for out-of-tree modules."""
        self.logger.info("Creating module tarballs...")

        module_specs = [
            (
                "LPC module",
                self.config.output_lpc_module_tar,
                [
                    (
                        self.config.build_dir / "reform-tools/lpc/reform2_lpc.ko",
                        "reform2_lpc.ko",
                    ),
                ],
            ),
        ]

        for module_name, output_path, tar_members in module_specs:
            for source_path, _ in tar_members:
                if not source_path.exists():
                    raise BuildError(f"Required file missing ({module_name}): {source_path}")

            if output_path.exists():
                output_path.unlink()

            with tarfile.open(output_path, 'w:gz') as tar:
                for source_path, arcname in tar_members:
                    tar.add(source_path, arcname=arcname)

            self._finalize_tarball(output_path, module_name)

    def create_tarball(self):
        """Create the main deployment tarball (kernel image + DTBs + modules + config)."""
        self.logger.info("Creating deployment tarball...")

        def exclude_build(tarinfo):
            if tarinfo.issym() and tarinfo.name.endswith("/build"):
                return None
            return tarinfo

        kernel_image = self.config.linux_dir / self._kernel_image_relative_path()
        required_files = {
            'kernel': kernel_image,
            'config': self.config.config_file,
            'modules': self.config.linux_dir / "modules/lib/modules"
        }

        for name, path in required_files.items():
            if not path.exists():
                raise BuildError(f"Required file missing ({name}): {path}")

        dtbs_dir = None
        if self._uses_dtbs():
            self.log_phase("Collect DTBs")
            dtbs_dir = self.collect_dtbs()

        if self.config.output_tar.exists():
            self.config.output_tar.unlink()

        with tarfile.open(self.config.output_tar, 'w:gz') as tar:
            tar.add(
                kernel_image,
                arcname=str(self._kernel_image_relative_path())
            )

            if dtbs_dir is not None:
                for dtb_file in sorted(dtbs_dir.iterdir()):
                    tar.add(dtb_file, arcname=dtb_file.name)
                    self.logger.info(f"  Added DTB: {dtb_file.name}")

            tar.add(
                self.config.linux_dir / "modules/lib/modules",
                arcname="lib/modules",
                filter=exclude_build
            )

            tar.add(
                self.config.config_file,
                arcname=f"config-{self.config.version}-mnt-reform-{self.config.arch}"
            )

            for patch_dir in self.patch_dirs_used:
                patches_arcname = f"patches/{patch_dir.name}"
                tar.add(patch_dir, arcname=patches_arcname)
                self.logger.info(f"  Added patch directory: {patches_arcname}")

        self._finalize_tarball(self.config.output_tar, "Deployment")
