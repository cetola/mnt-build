#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
MNT Reform Kernel Build Script
Compiles kernel, out-of-tree modules, and creates deployment tarball.
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from builder import KernelBuilder
from kernel_repo import KernelRepo
from config import (
    BuildConfig,
    DEFAULT_CROSS_COMPILE,
    default_cross_compile_for_arch,
    DEFAULT_KERNEL_DIR,
    DEFAULT_KERNEL_ONLY,
    DEFAULT_KERNEL_VERSION,
    DEFAULT_LOCALVERSION_REV,
    REFORM_TOOLS_TAG,
    is_rc_version,
)
from errors import BuildError
from logging_setup import Colors, log_phase, setup_logging
from barebox import BareboxManager, print_barebox_table
from boot_setup import boot_setup
import install
from netbsd import NetBSDManager
from reform_tools import ensure_reform_tools
from uboot import UBootManager, print_sysimage_table

__version__ = "2.3.6"


def run_install(print_removal: bool, version: str, build_dir: Optional[Path],
                localversion_rev: int, kernel: str, dry_run: bool = False,
                keep_sudo: bool = False) -> int:
    if print_removal:
        print("\n".join(install.removal_commands()) or "Nothing is installed.")
        return 0
    logger = setup_logging(None)
    config = BuildConfig.create(
        version=version, build_dir=build_dir or install.default_build_dir(),
        localversion_rev=localversion_rev, kernel=kernel)
    # A build moves its tarballs from the kernel checkout to the build directory.
    headers = config.build_dir / config.output_headers_tar.name
    if not headers.is_file():
        logger.info(f"No {headers.name} (build --with-headers): installing without headers")
        headers = None
    install.install(config, config.build_dir / config.output_tar.name, headers, logger,
                    dry_run=dry_run, keep_sudo=keep_sudo)
    return 0


def run_build(version: str = DEFAULT_KERNEL_VERSION, build_dir: Optional[Path] = None,
              jobs: Optional[int] = None,
              localversion_rev: int = DEFAULT_LOCALVERSION_REV,
              skip_git_operations: bool = False, dry_run: bool = False,
              run_olddefconfig: bool = False,
              post_clean: bool = False,
              arch: str = "arm64",
              cross_compile: str = DEFAULT_CROSS_COMPILE,
              with_headers: bool = False,
              kernel_only: bool = DEFAULT_KERNEL_ONLY,
              dtbs_only: bool = False,
              modules_only: bool = False,
              kernel: str = DEFAULT_KERNEL_DIR,
              shallow_clone: bool = False) -> int:
    if cross_compile is None:
        cross_compile = default_cross_compile_for_arch(arch)
    normalized_cross_compile = cross_compile.strip()
    if normalized_cross_compile.lower() in {"none", "native", "off", "false"}:
        normalized_cross_compile = ""

    config = BuildConfig.create(
        version=version,
        arch=arch,
        build_dir=build_dir,
        jobs=jobs,
        localversion_rev=localversion_rev,
        kernel=kernel,
    )
    # An rc has new symbols every time, so its config is always regenerated.
    rc_build = is_rc_version(version)
    run_olddefconfig = run_olddefconfig or rc_build

    config.build_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logging(config.log_file)

    builder = KernelBuilder(
        config,
        logger,
        arch=arch,
        cross_compile=normalized_cross_compile,
        kernel_only=kernel_only,
        dtbs_only=dtbs_only,
        modules_only=modules_only,
    )

    try:
        logger.info("=" * 60)
        logger.info("Starting kernel build process")
        logger.info(f"Version: {config.version}")
        if rc_build:
            logger.info("Release candidate: the kernel config is regenerated with olddefconfig")
        logger.info(f"Build version: {config.build_version}")
        logger.info(f"Kernel release: {config.kernel_release}")
        logger.info(f"Kernel localversion: {config.localversion}")
        logger.info(f"Build directory: {config.build_dir}")
        logger.info(f"Kernel directory: {config.linux_dir}")
        logger.info(f"Extra patches directory: {config.xtra_patches_dir}")
        logger.info(f"Log file: {config.log_file}")
        logger.info(f"Parallel jobs: {config.jobs}")
        logger.info(f"Target arch: {arch}")
        logger.info(f"Defconfig file: {config.defconfig_file}")
        logger.info(f"Kernel config file: {config.config_file}")
        logger.info(f"Cross compile prefix: {normalized_cross_compile if normalized_cross_compile else '(native/no prefix)'}")
        logger.info(f"Generate extmod headers tree: {'yes' if with_headers else 'no'}")
        logger.info(f"Kernel only mode: {'yes (skipping modules and tarball)' if kernel_only else 'no'}")
        logger.info("=" * 60)

        start_time = datetime.now()

        builder.log_phase("Preflight")
        if not skip_git_operations:
            builder.repo.ensure_checkout(shallow=shallow_clone)
            if not (kernel_only or dtbs_only or modules_only):
                builder.ensure_reform_tools()
        builder.check_prerequisites(run_olddefconfig=run_olddefconfig)

        if dry_run:
            builder.log_phase("Source Prep")
            builder.prepare_kernel_source(skip_git_operations)

        if dry_run and run_olddefconfig:
            logger.info(
                "Dry run + olddefconfig selected: will update config file, "
                "then exit without building."
            )
            builder.log_phase("Patching")
            builder.apply_patches()
            builder.log_phase("Config Update")
            builder.update_config_with_olddefconfig()
            if post_clean:
                builder.log_phase("Cleanup")
                logger.info("Post-clean selected: removing in-tree kernel artifacts.")
                builder.clean_in_tree_kernel_artifacts()
            logger.info("Dry run mode - config updated via olddefconfig; no build performed")
            return 0

        if dry_run:
            builder.log_phase("Patching")
            builder.apply_patches()
            logger.info("Dry run mode - exiting after prerequisites check and apply patches")
            return 0

        builder.log_phase("Kernel Build")
        builder.build_kernel(skip_git_operations=skip_git_operations, run_olddefconfig=run_olddefconfig)
        if with_headers:
            builder.log_phase("Headers")
            headers_dir = builder.install_extmod_build_tree()
            builder.create_headers_tarball(headers_dir)

        if kernel_only:
            logger.info("Kernel only mode - skipping module builds and tarball creation")
        elif dtbs_only:
            builder.log_phase("Collect DTBs")
            dtbs_dir = builder.collect_dtbs()
        elif modules_only:
            logger.info("Modules only mode - skipping kernel image, DTBs, and tarball creation")
        else:
            builder.log_phase("Out-of-Tree Modules")
            builder.build_lpc_module()
            builder.log_phase("Packaging")
            builder.create_module_tarballs()
            builder.create_tarball()

        elapsed = (datetime.now() - start_time).total_seconds()
        builder.log_phase("Summary")
        logger.info("=" * 60)
        logger.info(f"{Colors.GREEN}✓ Build completed successfully in {elapsed:.0f} seconds!{Colors.RESET}")
        if kernel_only:
            logger.info(f"Kernel image: {builder.kernel_image_path()}")
        elif dtbs_only:
            logger.info(f"DTBs: {dtbs_dir}")
        elif modules_only:
            logger.info(f"Modules: {builder.modules_install_path()}")
        else:
            logger.info(f"Output: {config.output_tar}")
            logger.info(f"LPC module output: {config.build_dir / config.output_lpc_module_tar.name}")
        if with_headers:
            logger.info(f"Headers output: {config.build_dir / config.output_headers_tar.name}")
        if builder.reform_tools_sha:
            logger.info(f"reform-tools: {REFORM_TOOLS_TAG} ({builder.reform_tools_sha})")
        logger.info(f"Log file: {config.log_file}")
        logger.info("=" * 60)

        return 0

    except BuildError as e:
        logger.error(f"Build failed: {e}")
        logger.error(f"Check log file for details: {config.log_file}")
        return 1
    except KeyboardInterrupt:
        logger.warning("Build interrupted by user")
        return 130
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1
    finally:
        try:
            builder.restore_kernel_tree()
        except BuildError as e:
            logger.error(f"Could not restore the kernel tree: {e}")


def run_module(targets: list[str], version: str = DEFAULT_KERNEL_VERSION,
               build_dir: Optional[Path] = None, jobs: Optional[int] = None,
               localversion_rev: int = DEFAULT_LOCALVERSION_REV,
               arch: str = "arm64", cross_compile: Optional[str] = None,
               kernel: str = DEFAULT_KERNEL_DIR) -> int:
    if cross_compile is None:
        cross_compile = default_cross_compile_for_arch(arch)
    cross_compile = cross_compile.strip()
    if cross_compile.lower() in {"none", "native", "off", "false"}:
        cross_compile = ""

    config = BuildConfig.create(version=version, arch=arch, build_dir=build_dir, jobs=jobs,
                                localversion_rev=localversion_rev, kernel=kernel)
    config.build_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logging(config.log_file)
    builder = KernelBuilder(config, logger, arch=arch, cross_compile=cross_compile)

    try:
        logger.info(f"Rebuilding modules for {config.kernel_release} in {config.linux_dir}")
        built = builder.build_selected_modules(targets)
        log_phase(logger, "Summary")
        for module in built:
            logger.info(f"{Colors.GREEN}✓{Colors.RESET} {module}")
        logger.info("These match the last full build only if no built-in code changed since.")
        logger.info(f"Log file: {config.log_file}")
        return 0
    except BuildError as e:
        logger.error(f"Build failed: {e}")
        logger.error(f"Check log file for details: {config.log_file}")
        return 1
    except KeyboardInterrupt:
        logger.warning("Build interrupted by user")
        return 130
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1
    finally:
        try:
            builder.restore_kernel_tree()
        except BuildError as e:
            logger.error(f"Could not restore the kernel tree: {e}")


def run_clean(build_dir: Optional[Path] = None, kernel: str = DEFAULT_KERNEL_DIR) -> int:
    config = BuildConfig.create(version=DEFAULT_KERNEL_VERSION, build_dir=build_dir, kernel=kernel)
    config.build_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logging(config.log_file)
    repo = KernelRepo(config, logger)

    try:
        logger.info("=" * 60)
        logger.info("Starting repository clean")
        logger.info(f"Build directory: {config.build_dir}")
        logger.info(f"Kernel directory: {config.linux_dir}")
        logger.info(f"Log file: {config.log_file}")
        logger.info("=" * 60)

        log_phase(logger, "Clean")
        repo.clean()

        log_phase(logger, "Summary")
        logger.info("=" * 60)
        logger.info(f"{Colors.GREEN}✓ Clean completed successfully{Colors.RESET}")
        logger.info("=" * 60)
        return 0
    except BuildError as e:
        logger.error(f"Clean failed: {e}")
        logger.error(f"Check log file for details: {config.log_file}")
        return 1
    except KeyboardInterrupt:
        logger.warning("Clean interrupted by user")
        return 130
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1


def run_setup(version: str = DEFAULT_KERNEL_VERSION, build_dir: Optional[Path] = None,
              localversion_rev: int = DEFAULT_LOCALVERSION_REV,
              kernel: str = DEFAULT_KERNEL_DIR, shallow_clone: bool = False) -> int:
    config = BuildConfig.create(version=version, build_dir=build_dir,
                                localversion_rev=localversion_rev, kernel=kernel)
    config.build_dir.mkdir(parents=True, exist_ok=True)
    logger = setup_logging(config.log_file)
    repo = KernelRepo(config, logger)

    try:
        logger.info("=" * 60)
        logger.info("Setting up the build environment")
        logger.info(f"Build directory: {config.build_dir}")
        logger.info(f"Kernel directory: {config.linux_dir}")
        logger.info(f"Kernel tag: {config.tag}")
        logger.info(f"Log file: {config.log_file}")
        logger.info("=" * 60)

        log_phase(logger, "Kernel")
        repo.ensure_checkout(shallow=shallow_clone)
        repo.require_clean()
        repo.checkout_tag()

        log_phase(logger, "reform-tools")
        sha = ensure_reform_tools(config.build_dir, logger.info)

        log_phase(logger, "Summary")
        logger.info("=" * 60)
        logger.info(f"{Colors.GREEN}✓ Build environment ready{Colors.RESET}")
        logger.info(f"Kernel: {config.tag}")
        logger.info(f"reform-tools: {REFORM_TOOLS_TAG} ({sha})")
        logger.info("=" * 60)
        return 0
    except BuildError as e:
        logger.error(f"Setup failed: {e}")
        logger.error(f"Check log file for details: {config.log_file}")
        return 1
    except KeyboardInterrupt:
        logger.warning("Setup interrupted by user")
        return 130
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1


def run_dev_kernel(build_dir: Optional[Path] = None, kernel: str = DEFAULT_KERNEL_DIR,
                   action: Optional[str] = None, offline: bool = False,
                   log: bool = False, version: str = DEFAULT_KERNEL_VERSION,
                   source: Optional[str] = None,
                   localversion_rev: int = DEFAULT_LOCALVERSION_REV,
                   mnt_base: Optional[str] = None) -> int:
    config = BuildConfig.create(version=version, build_dir=build_dir, kernel=kernel,
                                localversion_rev=localversion_rev)
    if log:
        config.build_dir.mkdir(parents=True, exist_ok=True)
    else:
        config.log_file = None
    logger = setup_logging(config.log_file)
    repo = KernelRepo(config, logger)

    try:
        logger.info("=" * 60)
        logger.info("Kernel development checkout")
        logger.info(f"Build directory: {config.build_dir}")
        logger.info(f"Kernel directory: {config.linux_dir}")
        if log:
            logger.info(f"Log file: {config.log_file}")
        logger.info("=" * 60)

        repo.check_origin_remote()

        if action == 'rebase':
            log_phase(logger, "Rebase")
            repo.rebase(source=source)
            return 0
        if action == 'tag':
            log_phase(logger, "Tag")
            repo.tag(mnt_base=mnt_base)
            return 0

        log_phase(logger, "Remotes")
        if action == 'add-remotes':
            repo.ensure_remotes()
        elif action == 'fetch':
            repo.fetch_remotes()
        else:
            repo.show_remotes(offline=offline)
            log_phase(logger, "Versions")
            repo.show_versions(offline=offline)
        return 0
    except BuildError as e:
        logger.error(f"dev-kernel failed: {e}")
        if log:
            logger.error(f"Check log file for details: {config.log_file}")
        else:
            logger.error("Re-run with --log to capture details in a log file.")
        return 1
    except KeyboardInterrupt:
        logger.warning("dev-kernel interrupted by user")
        return 130
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1


def run_uboot_list() -> int:
    mnt_build_root = Path(__file__).parent.parent
    manager = UBootManager(mnt_build_root)
    try:
        infos = manager.list_sysimages()
    except Exception as e:
        print(f"Error: failed to enumerate sysimage configs: {e}", file=sys.stderr)
        return 1
    if not infos:
        print("No supported sysimages found.", file=sys.stderr)
        print("  Looked for machine configs in:", file=sys.stderr)
        print(f"    {mnt_build_root / 'local-machines'}", file=sys.stderr)
        print(f"    {mnt_build_root / 'reform-tools' / 'machines'}", file=sys.stderr)
        print("  Looked for sysimage list in:", file=sys.stderr)
        print(f"    {mnt_build_root / 'scripts' / 'sysimage-config.sh'}", file=sys.stderr)
        return 1
    print_sysimage_table(infos)
    return 0


def run_barebox_list() -> int:
    mnt_build_root = Path(__file__).parent.parent
    manager = BareboxManager(mnt_build_root)
    try:
        infos = manager.list_sysimages()
    except Exception as e:
        print(f"Error: failed to enumerate sysimage configs: {e}", file=sys.stderr)
        return 1
    if not infos:
        print("No supported sysimages found.", file=sys.stderr)
        return 1
    print_barebox_table(infos)
    return 0


def report_errors(action: Callable[..., int], *args) -> int:
    """Call a UBootManager or BareboxManager method. Report an exception as exit 1."""
    try:
        return action(*args)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def run_bootloader_action(parser: argparse.ArgumentParser, args: argparse.Namespace,
                          actions: list[tuple[str, Callable[[str], int]]],
                          build: Callable[[str], int], usage: str) -> int:
    """Run the method for the one action flag set in args, else build."""
    for dest, method in actions:
        if getattr(args, dest):
            if not args.sysimage:
                flag = "--" + dest.replace("_", "-")
                parser.error(f"mnt-build {args.command} {flag} requires --sysimage <name>")
            return report_errors(method, args.sysimage)
    if args.sysimage:
        return report_errors(build, args.sysimage)
    parser.error(f"mnt-build {args.command} requires an action ({usage})")
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='mnt-build',
        description='MNT Reform kernel tooling.',
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    subparsers = parser.add_subparsers(dest='command', required=True)

    build_parser = subparsers.add_parser('build', help='Build kernel and artifacts')
    build_parser.add_argument(
        '--kversion',
        dest='kernel_version',
        default=DEFAULT_KERNEL_VERSION,
        help=f'Kernel version to build (default: {DEFAULT_KERNEL_VERSION}). '
             'A release candidate is written 7.4-rc1 and always regenerates its config '
             'with olddefconfig.'
    )
    build_parser.add_argument(
        '--build-dir',
        type=Path,
        help='Build directory (default: ~/mnt-build)'
    )
    build_parser.add_argument(
        '--kernel',
        default=DEFAULT_KERNEL_DIR,
        help='Kernel checkout to use, as a directory name under build_dir '
             f'(default: {DEFAULT_KERNEL_DIR}). The build checks out tag '
             'mnt-v{kversion}-reform{localversion-rev}, fetching it from origin if it '
             'is not here yet.'
    )
    build_parser.add_argument(
        '-j', '--jobs',
        type=int,
        help='Number of parallel jobs (default: number of CPUs)'
    )
    build_parser.add_argument(
        '--localversion-rev',
        type=int,
        default=DEFAULT_LOCALVERSION_REV,
        help=f'Kernel localversion revision (default: {DEFAULT_LOCALVERSION_REV})'
    )
    build_parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Check prerequisites, check out the kernel tag and apply '
             'xtra-patches, do not build. The patches are taken back out afterwards. '
             'If combined with --olddefconfig, updates config and exits without building.'
    )
    build_parser.add_argument(
        '--olddefconfig',
        action='store_true',
        help='Update kernel config using olddefconfig before building. '
             'Copies configs/defconfig_[arch] to .config, runs olddefconfig, '
             'then saves the updated config back to configs/config-[VERSION]-mnt-reform-[arch]'
    )
    build_parser.add_argument(
        '--defconfig',
        dest='olddefconfig',
        action='store_true',
        help='Alias for --olddefconfig'
    )
    build_parser.add_argument(
        '--post-clean',
        action='store_true',
        help='After --olddefconfig --dry-run, run make mrproper to remove in-tree '
             'Kbuild artifacts.'
    )
    build_parser.add_argument(
        '--skip-git-ops',
        action='store_true',
        default=False,
        help='Do not check out the kernel tag or fetch. Build the kernel checkout as it '
             'stands. Useful for testing a rebased branch before tagging it, or when you '
             'have checked out something by hand. Never clones a missing checkout. '
             'The checkout must still be free of '
             'uncommitted changes and match --kversion.'
    )
    build_parser.add_argument(
        '--arch',
        default='arm64',
        help='Kernel ARCH to build for: arm64 (default), riscv or x86_64.'
    )
    build_parser.add_argument(
        '--cross-compile',
        default=None,
        help=f'CROSS_COMPILE prefix (default: {DEFAULT_CROSS_COMPILE} for arm64, '
             'riscv64-linux-gnu- for riscv, none for x86_64). '
             'Use "" or "none" for native build with no prefix. '
             'This does not change ARCH; use --arch to override that.'
    )
    build_parser.add_argument(
        '--with-headers',
        action='store_true',
        help='Also generate an external-module headers tree using '
             'scripts/package/install-extmod-build.'
    )
    mode_group = build_parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        '--kernel-only',
        action='store_true',
        default=DEFAULT_KERNEL_ONLY,
        help='Build kernel image only; skip DTBs, modules, and tarballs.'
    )
    mode_group.add_argument(
        '--dtbs-only',
        action='store_true',
        help='Build DTBs only; skip kernel image, modules, and tarballs. Not for x86_64.'
    )
    mode_group.add_argument(
        '--modules-only',
        action='store_true',
        help='Build and install in-tree kernel modules only; skip kernel image, DTBs, and tarballs.'
    )

    module_parser = subparsers.add_parser(
        'module',
        help='Rebuild only some kernel modules against the last build'
    )
    module_parser.add_argument(
        'targets', nargs='+',
        help='Module name from the last build, path to a .ko, or a directory in the '
             'kernel tree (all its modules). Results go to '
             '<build-dir>/module-out/<kernel release>/.'
    )
    module_parser.add_argument(
        '--kversion', dest='kernel_version', default=DEFAULT_KERNEL_VERSION,
        help=f'Kernel version of the last build (default: {DEFAULT_KERNEL_VERSION}).'
    )
    module_parser.add_argument('--build-dir', type=Path,
                               help='Build directory (default: ~/mnt-build)')
    module_parser.add_argument(
        '--kernel', default=DEFAULT_KERNEL_DIR,
        help=f'Kernel checkout dir under build_dir (default: {DEFAULT_KERNEL_DIR}). '
             'It is used as checked out, like build --skip-git-ops.'
    )
    module_parser.add_argument('-j', '--jobs', type=int,
                               help='Number of parallel jobs (default: number of CPUs)')
    module_parser.add_argument(
        '--localversion-rev', type=int, default=DEFAULT_LOCALVERSION_REV,
        help=f'Kernel localversion revision (default: {DEFAULT_LOCALVERSION_REV})'
    )
    module_parser.add_argument('--arch', default='arm64',
                               help='Kernel ARCH: arm64 (default), riscv or x86_64.')
    module_parser.add_argument('--cross-compile', default=None,
                               help='CROSS_COMPILE prefix, as for build.')

    setup_parser = subparsers.add_parser(
        'setup',
        help='Fetch what a build needs (the kernel tag and reform-tools) without building'
    )
    setup_parser.add_argument(
        '--kversion',
        dest='kernel_version',
        default=DEFAULT_KERNEL_VERSION,
        help=f'Kernel version to check out (default: {DEFAULT_KERNEL_VERSION}).'
    )
    setup_parser.add_argument(
        '--build-dir',
        type=Path,
        help='Build directory (default: ~/mnt-build)'
    )
    setup_parser.add_argument(
        '--kernel',
        default=DEFAULT_KERNEL_DIR,
        help=f'Kernel checkout dir under build_dir (default: {DEFAULT_KERNEL_DIR}).'
    )
    setup_parser.add_argument(
        '--localversion-rev',
        type=int,
        default=DEFAULT_LOCALVERSION_REV,
        help=f'Kernel localversion revision (default: {DEFAULT_LOCALVERSION_REV})'
    )
    setup_parser.add_argument(
        '--shallow-clone',
        action='store_true',
        help='If the kernel is not cloned yet, clone only the tag. Such a clone cannot dev-kernel rebase.'
    )

    clean_parser = subparsers.add_parser(
        'clean',
        help='Discard uncommitted changes and untracked files in the kernel checkout'
    )
    clean_parser.add_argument(
        '--build-dir',
        type=Path,
        help='Build directory (default: ~/mnt-build)'
    )
    clean_parser.add_argument(
        '--kernel',
        default=DEFAULT_KERNEL_DIR,
        help=f'Kernel checkout dir under build_dir to clean (default: {DEFAULT_KERNEL_DIR}). '
             'Commits, branches and tags are left alone.'
    )

    dev_kernel_parser = subparsers.add_parser(
        'dev-kernel',
        help='Show the git remotes of a kernel checkout and their status'
    )
    dev_kernel_parser.add_argument(
        'action',
        nargs='?',
        choices=['add-remotes', 'fetch', 'rebase', 'tag'],
        help='With no action, list the remotes in the checkout and whether each '
             'is fetched and up to date, then report whether the latest stable kernel '
             'is tagged and whether MNT has a branch the newest tag does not carry. '
             'add-remotes: add any remote listed in '
             'remotes.json that the checkout lacks (nothing is fetched). The '
             'one marked is-origin is added as "origin". '
             'fetch: fetch the latest from every remote in the checkout, and the tags from origin. '
             'rebase: create local branch mnt-v{kversion} by rebasing the newest '
             'kernel tag (or mnt-v branch) of the same series onto stable tag v{kversion}, or for an -rc ({kversion} like 7.4-rc1) onto the '
             'mainline tag, from the previous rc tag or the newest tag of the previous series. '
             'Stops if MNT has a branch the newest tag does not carry, unless --from is given. '
             'Works from what is already fetched, pushes nothing, and leaves the rebase '
             'in progress on a conflict. '
             'tag: tag the checked-out commit as mnt-v{kversion}-reform{localversion-rev}, '
             'recording the MNT branch it carries. Never moves a tag and pushes nothing.'
    )
    dev_kernel_parser.add_argument(
        '--kversion',
        default=DEFAULT_KERNEL_VERSION,
        help='Kernel version. Picks the series (X.Y) the status report covers, '
             f'and is the version rebase and tag target (default: {DEFAULT_KERNEL_VERSION})'
    )
    dev_kernel_parser.add_argument(
        '--from',
        dest='source',
        metavar='BRANCH',
        help='With rebase: the tag or branch to rebase from, e.g. mnt/mnt-v7.2.6 '
             'or mnt-v7.2.9-reform1 (default: the newest tag or mnt-v branch of the same series).'
    )
    dev_kernel_parser.add_argument(
        '--localversion-rev',
        type=int,
        default=DEFAULT_LOCALVERSION_REV,
        help=f'With tag: the revision in the tag name (default: {DEFAULT_LOCALVERSION_REV}). '
             'Use the next one when the patches change on a release that is already tagged.'
    )
    dev_kernel_parser.add_argument(
        '--mnt-base',
        metavar='BRANCH',
        help='With tag: the MNT branch whose patches the stack carries, e.g. '
             'mnt/mnt-v7.2.6 (default: what rebase recorded for the checked-out branch).'
    )
    dev_kernel_parser.add_argument(
        '--build-dir',
        type=Path,
        help='Build directory (default: ~/mnt-build)'
    )
    dev_kernel_parser.add_argument(
        '--kernel',
        default=DEFAULT_KERNEL_DIR,
        help=f'Kernel checkout dir under build_dir (default: {DEFAULT_KERNEL_DIR}).'
    )
    dev_kernel_parser.add_argument(
        '--offline',
        action='store_true',
        help='Do not contact the remotes. Reports only whether each one has '
             'been fetched, not whether it is up to date.'
    )
    dev_kernel_parser.add_argument(
        '--log',
        action='store_true',
        help='Also write the output to a log file in the build directory '
             '(default: console only).'
    )

    install_parser = subparsers.add_parser(
        'install',
        help='Install the last arm64 build as a second barebox boot entry on this machine. '
             'The packaged kernel stays the default.'
    )
    install_parser.add_argument(
        '--remove', action='store_true',
        help='Print the commands that remove the installed build. Changes nothing.'
    )
    install_parser.add_argument(
        '--dry-run', action='store_true',
        help='Run the checks and show what would be written. Changes nothing.'
    )
    install_parser.add_argument(
        '-F', '--keep-sudo', action='store_true',
        help='UNSAFE: run each root step as its own sudo command with the sudo '
             'password cached, instead of one sudo call for a script shown first. '
             'Anything running as you can use the cached rights, so review the code '
             'first. The cache is dropped when the install ends.'
    )
    install_parser.add_argument(
        '--kversion', dest='kernel_version', default=DEFAULT_KERNEL_VERSION,
        help=f'Kernel version of the build (default: {DEFAULT_KERNEL_VERSION}).'
    )
    install_parser.add_argument(
        '--build-dir', type=Path,
        help="Build directory (default: ~/mnt-build)"
    )
    install_parser.add_argument(
        '--kernel', default=DEFAULT_KERNEL_DIR,
        help=f'Kernel checkout dir under build_dir (default: {DEFAULT_KERNEL_DIR}).'
    )
    install_parser.add_argument(
        '--localversion-rev', type=int, default=DEFAULT_LOCALVERSION_REV,
        help=f'Kernel localversion revision (default: {DEFAULT_LOCALVERSION_REV})'
    )

    uboot_parser = subparsers.add_parser('uboot', help='U-Boot development workflow')
    uboot_parser.add_argument(
        '--list',
        choices=['sysimage'],
        metavar='sysimage',
        help='List all supported sysimages and their U-Boot configuration'
    )
    uboot_parser.add_argument(
        '--sysimage',
        metavar='name',
        help='Target sysimage (required for --dry-run and other build actions)'
    )
    uboot_parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Clone/fetch U-Boot repo, checkout tag, apply patches — stop before building'
    )
    uboot_parser.add_argument(
        '--diff',
        action='store_true',
        help='Build (if needed) then byte-compare against the MNT prebuilt artifact'
    )
    uboot_parser.add_argument(
        '--menuconfig',
        action='store_true',
        help='Run make menuconfig in the U-Boot checkout (builds first if no .config exists)'
    )
    uboot_parser.add_argument(
        '--clean',
        action='store_true',
        help='Remove the U-Boot checkout entirely (uboot/<project>/)'
    )
    uboot_parser.add_argument(
        '--reset',
        action='store_true',
        help='Reset the inner u-boot/ sub-repo to the SHA expected by build.sh'
    )

    barebox_parser = subparsers.add_parser('barebox', help='Barebox development workflow')
    barebox_parser.add_argument(
        'action',
        nargs='?',
        choices=['add-remotes', 'fetch', 'status', 'boot-setup'],
        help='add-remotes: add any remote listed under "barebox" in remotes.json '
             'that the checkout lacks (nothing is fetched). '
             'fetch: fetch the latest from every remote in the checkout, and the '
             'tags from origin. '
             'status: how far the pinned release is behind upstream and which '
             'xtra-patches upstream lacks (--verbose lists each one). '
             'These need the checkout that --dry-run creates. '
             'boot-setup: show where barebox gets the kernel from on this machine, '
             'or change it with --kernel-loc.'
    )
    barebox_parser.add_argument(
        '--kernel-loc',
        choices=['sd', 'nvme'],
        help='With boot-setup, the disk barebox tries first. The other one is the fallback.'
    )
    barebox_parser.add_argument(
        '--list',
        choices=['sysimage'],
        metavar='sysimage',
        help='List all supported sysimages and their barebox configuration'
    )
    barebox_parser.add_argument(
        '--sysimage',
        metavar='name',
        help='Target sysimage (required for --dry-run and other build actions)'
    )
    barebox_parser.add_argument(
        '--verbose',
        action='store_true',
        help='With status, list every patch with its category and upstream state'
    )
    barebox_parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Clone barebox repo, checkout tag, apply patches — stop before building. '
             'With boot-setup, run the checks and change nothing.'
    )
    barebox_parser.add_argument(
        '--menuconfig',
        action='store_true',
        help='Run make menuconfig in the barebox checkout'
    )
    barebox_parser.add_argument(
        '--clean',
        action='store_true',
        help='Remove the barebox checkout entirely (barebox/<project>/)'
    )

    netbsd_parser = subparsers.add_parser(
        'netbsd', help='Build a NetBSD image with barebox (experimental, RK3588 only)')
    netbsd_parser.add_argument(
        'action',
        choices=['build', 'fetch'],
        help='build: build barebox and NetBSD and put both in one SD card image. '
             'Clones the source on the first run. '
             'fetch: move the checkout to the newest commit of the branch set in '
             'remotes.json, or clone it.'
    )
    netbsd_parser.add_argument(
        '--sysimage',
        metavar='name',
        help='Target sysimage (required for build). It must have barebox support.'
    )
    netbsd_parser.add_argument(
        '-j', '--jobs',
        type=int,
        help='Number of parallel jobs (default: number of CPUs)'
    )
    netbsd_parser.add_argument(
        '--dry-run',
        action='store_true',
        help='With build, get the source and apply xtra-patches/netbsd, then stop'
    )
    netbsd_parser.add_argument(
        '--skip-git-ops',
        action='store_true',
        help='With build, use netbsd/src exactly as it is, for testing your own changes'
    )
    netbsd_parser.add_argument(
        '--no-desktop',
        action='store_true',
        help='With build, leave out Xfce and the extra tools'
    )

    parser.add_argument(
        '--version',
        action='version',
        help='Prints the version of the build script.',
        version=f"%(prog)s {__version__}"
    )

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == 'build':
        return run_build(
            version=args.kernel_version,
            build_dir=args.build_dir,
            jobs=args.jobs,
            localversion_rev=args.localversion_rev,
            skip_git_operations=args.skip_git_ops,
            dry_run=args.dry_run,
            run_olddefconfig=args.olddefconfig,
            post_clean=args.post_clean,
            arch=args.arch,
            cross_compile=args.cross_compile,
            with_headers=args.with_headers,
            kernel_only=args.kernel_only,
            dtbs_only=args.dtbs_only,
            modules_only=args.modules_only,
            kernel=args.kernel,
        )

    if args.command == 'module':
        return run_module(targets=args.targets, version=args.kernel_version,
                          build_dir=args.build_dir, jobs=args.jobs,
                          localversion_rev=args.localversion_rev, arch=args.arch,
                          cross_compile=args.cross_compile, kernel=args.kernel)

    if args.command == 'setup':
        return run_setup(version=args.kernel_version, build_dir=args.build_dir,
                         localversion_rev=args.localversion_rev, kernel=args.kernel,
                         shallow_clone=args.shallow_clone)

    if args.command == 'clean':
        return run_clean(build_dir=args.build_dir, kernel=args.kernel)

    if args.command == 'dev-kernel':
        return run_dev_kernel(build_dir=args.build_dir, kernel=args.kernel,
                              action=args.action, offline=args.offline, log=args.log,
                              version=args.kversion, source=args.source,
                              localversion_rev=args.localversion_rev, mnt_base=args.mnt_base)

    if args.command == 'install':
        return report_errors(run_install, args.remove, args.kernel_version,
                             args.build_dir, args.localversion_rev, args.kernel, args.dry_run, args.keep_sudo)

    if args.command == 'uboot':
        if args.list == 'sysimage':
            return run_uboot_list()
        uboot = UBootManager(Path(__file__).parent.parent)
        return run_bootloader_action(parser, args, [
            ('dry_run', uboot.prepare),
            ('diff', uboot.diff_vs_prebuilt),
            ('menuconfig', uboot.menuconfig),
            ('clean', uboot.clean),
            ('reset', uboot.reset),
        ], uboot.build, "e.g. --list sysimage or --sysimage <name> --dry-run")

    if args.command == 'barebox':
        if args.kernel_loc and args.action != 'boot-setup':
            parser.error("--kernel-loc only works with mnt-build barebox boot-setup")
        if args.action == 'boot-setup':
            return report_errors(boot_setup, args.kernel_loc, args.dry_run)
        barebox = BareboxManager(Path(__file__).parent.parent)
        if args.action == 'status':
            return report_errors(barebox.status, args.sysimage, args.verbose)
        if args.action:
            return report_errors(barebox.add_remotes if args.action == 'add-remotes' else barebox.fetch)
        if args.list == 'sysimage':
            return run_barebox_list()
        return run_bootloader_action(parser, args, [
            ('dry_run', barebox.prepare),
            ('menuconfig', barebox.menuconfig),
            ('clean', barebox.clean),
        ], barebox.build, "e.g. add-remotes, fetch, --list sysimage or --sysimage <name> --dry-run")

    if args.command == 'netbsd':
        netbsd = NetBSDManager(Path(__file__).parent.parent)
        if args.action == 'fetch':
            return report_errors(netbsd.fetch)
        if not args.sysimage:
            parser.error("mnt-build netbsd build requires --sysimage <name>")
        return report_errors(netbsd.build, args.sysimage, args.jobs, args.dry_run,
                             args.skip_git_ops, not args.no_desktop)

    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == '__main__':
    sys.exit(main())
