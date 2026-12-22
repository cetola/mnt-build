# SPDX-License-Identifier: MIT
"""Install a built kernel next to the packaged one, as a second barebox entry."""

from __future__ import annotations

import os
import shlex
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

# The display and its panel come up from the initramfs, not after the root
# filesystem is mounted (about 7 s later). dracut adds their dependencies.
DISPLAY_DRIVERS = ["rockchipdrm", "panel-mnt-pocket-reform", "mnt-sc",
                   "phy-rockchip-samsung-hdptx"]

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
    """Where things go. With rooted, /boot is a plain directory of the root filesystem.

    barebox then reads the entries from loader/entries at the top of that filesystem,
    so the entries sit there and their paths start with /boot.
    """

    def __init__(self, root: Path, rooted: bool = False):
        self.boot = root / "boot"
        self.prefix = "/boot" if rooted else ""
        self.entries = (root if rooted else self.boot) / "loader/entries"
        self.secondary = self.boot / "secondary"
        self.modules = root / "usr/lib/modules"
        self.depmod_base = root / "usr"
        self.helper = root / "usr/local/bin/refresh-primary-dtb"
        self.hook = root / "etc/pacman.d/hooks/zz-primary-dtb.hook"
        self.devicetree = root / "proc/device-tree"
        self.tmp = root / "var/tmp"


def layout(root: Path) -> Paths:
    return Paths(root, rooted=root == Path("/") and not os.path.ismount("/boot"))


def owner(modules: Path) -> str | None:
    """The package that owns this modules directory, if pacman is here and knows it."""
    if not shutil.which("pacman"):
        return None
    result = subprocess.run(["pacman", "-Qqo", str(modules / "modules.dep")],
                            capture_output=True, text=True)
    return result.stdout.strip() or None


def default_build_dir() -> Path:
    """~/mnt-build of the user who ran this, or of the user who ran sudo."""
    user = os.environ.get("SUDO_USER", "")
    return Path(os.path.expanduser(f"~{user}")) / "mnt-build"


class Privileged:
    """Runs the commands that need root.

    Everything else in this module runs as the calling user. By default the
    root steps are collected, shown as one script and run with a single
    'sudo -k sh -eu -c': one password, nothing cached, stop at the first
    failure. The script is passed as an argument, not as a file, so what runs
    is what was shown. With keep (-F, unsafe), each step is a separate sudo
    command, sudo asks once, and the credentials are dropped at the end.
    Without sudo (already root) each step runs as it is called.
    """

    def __init__(self, use_sudo: bool, keep: bool = False):
        self.use_sudo = use_sudo
        self.keep = keep
        self.grouped = use_sudo and not keep
        self.lines: list[str] = []

    def _run(self, cmd: list[str], shown: str | None = None) -> None:
        shown = shown or shlex.join(cmd)
        if self.grouped:
            print("\nThese steps run as root, in one sudo call:", flush=True)
            print("".join(f"  {line}\n" for line in self.lines), flush=True)
        else:
            print(f"  $ {shown}", flush=True)
        try:
            subprocess.run(cmd, check=True)
        except FileNotFoundError:
            raise BuildError(f"{cmd[0]} not found") from None
        except subprocess.CalledProcessError as error:
            raise BuildError(f"Failed with exit status {error.returncode}: {shown}") from None

    def start(self) -> None:
        if self.use_sudo and self.keep:
            self._run(["sudo", "-v"])

    def note(self, text: str) -> None:
        if self.grouped:
            self.lines.append(f"# {text}")
        else:
            print(f"  # {text}", flush=True)

    def run(self, *argv: str | Path) -> None:
        cmd = [str(arg) for arg in argv]
        if self.grouped:
            self.lines.append(shlex.join(cmd))
            return
        if self.use_sudo:
            cmd = ["sudo", *cmd]
        self._run(cmd)

    def execute(self) -> None:
        """Run the collected steps. Does nothing unless they were grouped."""
        if self.grouped and self.lines:
            script = "\n".join(self.lines)
            self._run(["sudo", "-k", "sh", "-eu", "-c", script], "the steps above")

    def finish(self) -> None:
        if self.use_sudo and self.keep:
            subprocess.run(["sudo", "-k"], check=False)


def default_boot(extlinux: Path, folder: str = "/extlinux") -> dict[str, str]:
    """kernel, initrd, fdt and append of the DEFAULT label, read as barebox does.

    Paths are made absolute within the partition. folder is where extlinux.conf
    sits in it.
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
    fdtdir = entry.get("fdtdir", folder)
    for key, base in (("kernel", folder), ("initrd", folder), ("fdt", fdtdir)):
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


def confirm_cache() -> None:
    """Warn that cached sudo rights can be used by anything running as this user."""
    print("""
WARNING: -F caches your sudo rights. This is unsafe.

While they are cached (sudo's timeout, often 5 minutes), anything running as
you can use sudo without a password: a modified mnt-build, a script in the
build directory, another program. The default asks for the password once, for
one script that is shown first, and caches nothing.

Review scripts/install.py before you continue.
""")
    try:
        answer = input("Cache sudo anyway? [y/N] ")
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
            logger, root: Path = Path("/"), dry_run: bool = False,
            keep_sudo: bool = False, use_sudo: bool | None = None) -> None:
    """Install a build as the secondary entry. Runs as the user; only the writes use sudo."""
    if use_sudo is None:
        use_sudo = root == Path("/") and os.geteuid() != 0
    if use_sudo and not dry_run and not shutil.which("sudo"):
        raise BuildError("sudo not found. Run this as root instead.")
    try:
        _install(config, kernel_tar, headers_tar, logger, layout(root), root,
                 dry_run, Privileged(use_sudo, keep_sudo))
    except PermissionError as error:
        raise BuildError(f"Cannot access {error.filename}: {error.strerror}") from None


def _install(config: BuildConfig, kernel_tar: Path, headers_tar: Path | None,
             logger, paths: Paths, root: Path, dry_run: bool, sudo: Privileged) -> None:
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
    boot = default_boot(paths.boot / "extlinux/extlinux.conf")
    for key in ("kernel", "initrd", "fdt"):
        if key in boot and not (paths.boot / boot[key][1:]).exists():
            raise BuildError(f"{paths.boot / boot[key][1:]} is missing")
    foreign = sorted(p.name for p in paths.entries.glob("*.conf")
                     if p.name not in ("primary.conf", "secondary.conf"))
    if foreign:
        raise BuildError(f"{paths.entries} already has other entries: {', '.join(foreign)}")
    pre = paths.prefix
    primary = entry_text("primary (packaged kernel)", 1, pre + boot["kernel"],
                         pre + boot["initrd"] if "initrd" in boot else None,
                         pre + "/primary.dtb", boot["append"])
    if not kernel_tar.is_file():
        raise BuildError(f"Kernel tarball not found: {kernel_tar}")

    release = config.kernel_release
    modules = paths.modules / release
    if modules.exists() and not (modules / MARK).exists():
        raise BuildError(f"{modules} exists and was not installed by this command")
    package = owner(modules) if modules.exists() else None
    if package:
        raise BuildError(f"{modules} belongs to the package {package}. Build another "
                         f"release (a different localversion) or remove the package first.")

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

        absent = [name for name in DISPLAY_DRIVERS
                  if not any(new_modules.rglob(f"{name}.ko*")) and
                  not any(new_modules.rglob(f"{name.replace('-', '_')}.ko*"))]
        if absent:
            logger.warning(f"Not in this build, so not in the initramfs: {', '.join(absent)}")

        running = os.uname().release
        previous = []
        for mark in paths.modules.glob(f"*/{MARK}"):
            if mark.parent.name in (release, running):
                continue
            package = owner(mark.parent)
            if package:
                logger.warning(f"Keeping {mark.parent}: it belongs to the package {package}")
            else:
                previous.append(mark.parent)
        secondary = entry_text(f"secondary ({release})", 2, pre + "/secondary/Image",
                               pre + "/secondary/initramfs", pre + "/secondary/dtb",
                               boot["append"])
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

        stage = Path(tmp)
        for name, text in {"helper": REFRESH_SCRIPT.format(compat=compat),
                           "hook": HOOK.format(fdt=boot["fdt"]),
                           "primary.conf": primary, "secondary.conf": secondary}.items():
            (stage / name).write_text(text)
        # Built here, as the user, so that one copy installs it all.
        (new_modules / MARK).touch()
        if headers:
            shutil.move(headers, new_modules / "build")

        if sudo.use_sudo and sudo.keep:
            confirm_cache()
        sudo.start()
        try:
            for old in previous:
                sudo.note(f"remove the modules of the previous install: {old}")
            sudo.note(f"install the modules to {modules}")
            sudo.run("rm", "-rf", *previous, modules)
            sudo.run("cp", "-a", "--no-preserve=ownership", new_modules, modules)
            sudo.run("depmod", "-b", paths.depmod_base, release)

            sudo.run("install", "-D", "-m", "0644", image, paths.secondary / "Image")
            sudo.note("build the initramfs")
            sudo.run("dracut", "-f", paths.secondary / "initramfs", "--kver", release,
                     *DRACUT_ARGS, "--add-drivers", " ".join(DISPLAY_DRIVERS))

            sudo.run("install", "-D", "-m", "0755", stage / "helper", paths.helper)
            sudo.run(paths.helper, paths.boot / boot["fdt"][1:], paths.boot / "primary.dtb")
            sudo.run(paths.helper, dtb, paths.secondary / "dtb")
            sudo.run("install", "-D", "-m", "0644", stage / "hook", paths.hook)

            # The secondary entry goes last: without a primary it would be the default.
            sudo.run("install", "-D", "-m", "0644", stage / "primary.conf", paths.entries / "primary.conf")
            sudo.run("install", "-D", "-m", "0644", stage / "secondary.conf", paths.entries / "secondary.conf")
            sudo.execute()
        finally:
            sudo.finish()
    os.sync()

    logger.info(f"Installed {release} as the secondary entry. Primary stays the default.")
    logger.info("To remove it, run these in order. Run them before installing the same "
                "release from a package:")
    print("\n".join(removal_commands(root)))


def removal_commands(root: Path = Path("/")) -> list[str]:
    """Commands that undo install(). Empty if nothing is installed."""
    paths = layout(root)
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
