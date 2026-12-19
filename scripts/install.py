# SPDX-License-Identifier: MIT
"""Install a built kernel next to the packaged one, as a second barebox entry."""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from config import BuildConfig
from errors import BuildError

# model -> (DTB name in the kernel tarball, compatible string barebox has)
MACHINES = {
    "MNT Pocket Reform with Radxa CM5 RK3588S2 Module":
        ("rk3588s-mnt-pocket-reform", "mntre,pocket-reform-radxa-cm5"),
}
MARK = ".mnt-build-install"

DRACUT_ARGS = [
    "--no-hostonly",
    "--add", "initqueue hwdb",
    "--omit", "lvm network-manager network net-lib crypt dm mdraid nvdimm qemu "
              "qemu-net systemd-cryptsetup fido2 pkcs11 cifs lunmask resume "
              "virtfs virtiofs drm plymouth",
    "--add-drivers", "nvme nvme_core nvme_keyring nvme_auth",
]

REFRESH_SCRIPT = """#!/bin/sh
# Written by mnt-build. barebox ignores a loader entry whose DTB lacks its own
# compatible string.
set -eu
src=$1
dst=$2
cp "$src" "$dst.new"
old=$(fdtget "$dst.new" / compatible)
case " $old " in
*" {compat} "*) ;;
*) fdtput -t s "$dst.new" / compatible $old {compat} ;;
esac
mv "$dst.new" "$dst"
"""

HOOK = """[Trigger]
Operation = Install
Operation = Upgrade
Type = Package
Target = linux-mnt-reform-bin

[Action]
Description = Updating the DTB of the primary barebox entry
When = PostTransaction
Exec = /usr/local/bin/refresh-primary-dtb /boot{fdt} /boot/primary.dtb
"""

ENTRY = """title      {title}
sort-key   {key}
linux      {linux}
{initrd}devicetree {dtb}
options    {options}
"""


class Paths:
    def __init__(self, root: Path):
        self.boot = root / "boot"
        self.entries = self.boot / "loader/entries"
        self.secondary = self.boot / "secondary"
        self.modules = root / "usr/lib/modules"
        self.depmod_base = root / "usr"
        self.helper = root / "usr/local/bin/refresh-primary-dtb"
        self.hook = root / "etc/pacman.d/hooks/zz-primary-dtb.hook"
        self.devicetree = root / "proc/device-tree"
        self.tmp = root / "var/tmp"


def default_build_dir() -> Path:
    """~/mnt-build of the user who ran sudo, not of root."""
    user = os.environ.get("SUDO_USER", "")
    return Path(os.path.expanduser(f"~{user}")) / "mnt-build"


def require_root(root: Path) -> None:
    if root == Path("/") and os.geteuid() != 0:
        raise BuildError("Run this with sudo: it writes to /boot and /usr/lib/modules.")


def default_boot(extlinux: Path) -> dict[str, str]:
    """kernel, initrd, fdt and append of the DEFAULT label, read as barebox does.

    Paths are made absolute within the /boot partition.
    """
    default, label, entry = None, None, {}
    for line in extlinux.read_text().splitlines():
        fields = line.split(None, 1)
        if len(fields) < 2 or fields[0].startswith("#"):
            continue
        key, value = fields[0].lower(), fields[1].rstrip()
        if default is None:
            if key == "default":
                default = value
        elif key == "label":
            label = value
        elif label == default:
            entry["kernel" if key == "linux" else key] = value
    missing = [k.upper() for k in ("kernel", "fdt", "append") if k not in entry]
    if missing:
        raise BuildError(f"The default entry of {extlinux} has no {', '.join(missing)}")
    fdtdir = entry.get("fdtdir", "/extlinux")
    for key, base in (("kernel", "/extlinux"), ("initrd", "/extlinux"), ("fdt", fdtdir)):
        if key in entry:
            entry[key] = os.path.normpath(os.path.join("/", base, entry[key]))
    return entry


def entry_text(title: str, key: int, linux: str, initrd: str | None,
               dtb: str, options: str) -> str:
    initrd_line = f"initrd     {initrd}\n" if initrd else ""
    return ENTRY.format(title=title, key=key, linux=linux, initrd=initrd_line,
                        dtb=dtb, options=options)


def confirm_override(paths: Paths, primary: str) -> None:
    """Ask before the first loader entry takes over from extlinux.conf."""
    if (paths.entries / "primary.conf").exists():
        return
    print(f"""
WARNING: this changes how this machine boots.

barebox boots loader entries before extlinux.conf. From now on it boots this
copy of your default extlinux.conf entry:

{primary}
Edits to extlinux.conf have no effect until you run 'mnt-build install' again.
""")
    try:
        answer = input("Continue? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise BuildError("Aborted. Nothing was changed.")


def extract(tarball: Path, dest: Path) -> Path:
    dest.mkdir()
    with tarfile.open(tarball) as tar:
        tar.extractall(dest, filter="data")
    return dest


def install(config: BuildConfig, kernel_tar: Path, headers_tar: Path | None,
            logger, root: Path = Path("/"), dry_run: bool = False) -> None:
    paths = Paths(root)
    if not dry_run:
        require_root(root)
    for tool in ("fdtget", "fdtput", "dracut", "depmod"):
        if not shutil.which(tool):
            raise BuildError(f"{tool} not found (fdtget and fdtput are in the dtc package)")

    model_file = paths.devicetree / "model"
    model = model_file.read_text().rstrip("\0") if model_file.exists() else "unknown"
    if model not in MACHINES:
        raise BuildError(f"Not supported on this machine: {model}")
    if not (paths.devicetree / "chosen/barebox-version").exists():
        raise BuildError("This system was not booted by barebox.")
    dtb_name, compat = MACHINES[model]
    if root == Path("/") and not os.path.ismount("/boot"):
        raise BuildError("/boot is not mounted")
    boot = default_boot(paths.boot / "extlinux/extlinux.conf")
    for key in ("kernel", "initrd", "fdt"):
        if key in boot and not (paths.boot / boot[key][1:]).exists():
            raise BuildError(f"{paths.boot / boot[key][1:]} is missing")
    foreign = sorted(p.name for p in paths.entries.glob("*.conf")
                     if p.name not in ("primary.conf", "secondary.conf"))
    if foreign:
        raise BuildError(f"{paths.entries} already has other entries: {', '.join(foreign)}")
    primary = entry_text("primary (packaged kernel)", 1, boot["kernel"],
                         boot.get("initrd"), "/primary.dtb", boot["append"])
    if not kernel_tar.is_file():
        raise BuildError(f"Kernel tarball not found: {kernel_tar}")

    release = config.kernel_release
    modules = paths.modules / release
    if modules.exists() and not (modules / MARK).exists():
        raise BuildError(f"{modules} exists and was not installed by this command")

    with tempfile.TemporaryDirectory(dir=paths.tmp, prefix="secondary.") as tmp:
        work = extract(kernel_tar, Path(tmp) / "kernel")
        image = work / "arch/arm64/boot/Image"
        dtb = work / f"{dtb_name}-{release}.dtb"
        new_modules = work / "lib/modules" / release
        for needed in (image, dtb, new_modules):
            if not needed.exists():
                raise BuildError(f"{kernel_tar.name} has no {needed.relative_to(work)}")

        headers = None
        if headers_tar:
            unpacked = extract(headers_tar, Path(tmp) / "headers")
            headers = next(unpacked.iterdir())
            utsrelease = headers / "include/generated/utsrelease.h"
            if f'"{release}"' not in utsrelease.read_text():
                raise BuildError(f"{headers_tar.name} does not match {release}")

        running = os.uname().release
        previous = [mark.parent for mark in paths.modules.glob(f"*/{MARK}")
                    if mark.parent.name not in (release, running)]
        secondary = entry_text(f"secondary ({release})", 2, "/secondary/Image",
                               "/secondary/initramfs", "/secondary/dtb", boot["append"])
        if dry_run:
            written = [f"{modules}/" + (" (with headers)" if headers else ""),
                       paths.secondary / "Image", paths.secondary / "initramfs",
                       paths.secondary / "dtb", paths.boot / "primary.dtb",
                       paths.helper, paths.hook]
            print("Dry run: nothing is changed.\n\nWould write:")
            print("".join(f"  {path}\n" for path in written))
            if previous:
                print("Would remove the modules of the previous install:")
                print("".join(f"  {path}\n" for path in previous))
            for name, text in (("primary.conf", primary), ("secondary.conf", secondary)):
                print(f"{paths.entries / name}:\n{text}")
            return

        confirm_override(paths, primary)

        for old in previous:
            logger.info(f"Removing the modules of the previous install: {old}")
            shutil.rmtree(old)

        logger.info(f"Installing modules to {modules}")
        shutil.rmtree(modules, ignore_errors=True)
        modules.mkdir(parents=True)
        (modules / MARK).touch()
        shutil.copytree(new_modules, modules, symlinks=True, dirs_exist_ok=True)
        if headers:
            shutil.copytree(headers, modules / "build", symlinks=True)
        subprocess.run(["depmod", "-b", str(paths.depmod_base), release], check=True)

        for directory in (paths.secondary, paths.entries,
                          paths.helper.parent, paths.hook.parent):
            directory.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(image, paths.secondary / "Image")
        logger.info("Building the initramfs")
        subprocess.run(["dracut", "-f", str(paths.secondary / "initramfs"),
                        "--kver", release, *DRACUT_ARGS], check=True)

        paths.helper.write_text(REFRESH_SCRIPT.format(compat=compat))
        paths.helper.chmod(0o755)
        for source, target in ((paths.boot / boot["fdt"][1:], paths.boot / "primary.dtb"),
                               (dtb, paths.secondary / "dtb")):
            subprocess.run([str(paths.helper), str(source), str(target)], check=True)
        paths.hook.write_text(HOOK.format(fdt=boot["fdt"]))

    # The secondary entry goes last: without a primary it would be the default.
    (paths.entries / "primary.conf").write_text(primary)
    (paths.entries / "secondary.conf").write_text(secondary)
    os.sync()
    logger.info(f"Installed {release} as the secondary entry. Primary stays the default.")
    logger.info("To remove it, run these in order:")
    print("\n".join(removal_commands(root)))


def removal_commands(root: Path = Path("/")) -> list[str]:
    """Commands that undo install(). Empty if nothing is installed."""
    paths = Paths(root)
    modules = sorted(mark.parent for mark in paths.modules.glob(f"*/{MARK}"))
    if not modules and not (paths.entries / "secondary.conf").exists():
        return []
    # secondary.conf goes first: without primary.conf it would be the default.
    return [
        f"sudo rm {paths.entries / 'secondary.conf'}",
        f"sudo rm -r {' '.join(map(str, [paths.secondary, *modules]))}",
        f"sudo rm {paths.entries / 'primary.conf'} {paths.boot / 'primary.dtb'}",
        f"sudo rm {paths.hook} {paths.helper}",
    ]
