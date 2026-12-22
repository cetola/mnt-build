# SPDX-License-Identifier: MIT
"""Show or change where barebox gets the kernel from on this machine: SD card or NVMe.

barebox tries the first NVMe partition before the SD card when the first partition
of the SD card holds a file named boot-from-nvme (xtra-patches/barebox/local/0028).
This module reads both partitions the way barebox does and manages that file.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import cmp_to_key
from pathlib import Path
from typing import Iterator

import install
from errors import BuildError

SWITCH = "boot-from-nvme"
DEVICES = {"sd": "/dev/mmcblk1p1", "nvme": "/dev/nvme0n1p1"}
NAMES = {"sd": "SD card", "nvme": "NVMe"}
TAGS = {"LABEL": "by-label", "UUID": "by-uuid", "PARTLABEL": "by-partlabel",
        "PARTUUID": "by-partuuid"}


@dataclass
class Entry:
    name: str
    linux: str
    initrd: str | None
    dtb: str | None
    options: str
    keys: dict[str, str] = field(default_factory=dict)


@dataclass
class Disk:
    """What barebox would boot from one partition."""
    entry: Entry | None = None
    release: str | None = None
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    options: list[str] = field(default_factory=list)


def output(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def mountpoint(device: str) -> Path | None:
    """Where the partition is mounted. Wakes an fstab automount."""
    found = output("findmnt", "-rno", "TARGET", "--source", device)
    if not found:
        target = output("findmnt", "--fstab", "--evaluate", "-rno", "TARGET", "--source", device)
        target = target.splitlines()[0] if target else ""
        if target and "autofs" in output("findmnt", "-rno", "FSTYPE", "--mountpoint", target).split():
            try:
                os.listdir(target)
            except OSError:
                return None
            found = output("findmnt", "-rno", "TARGET", "--source", device)
    return Path(found.splitlines()[0]) if found else None


@contextmanager
def mounted(device: str, write: bool = False) -> Iterator[Path]:
    """The partition's mount point. As root, mount it for a moment if it is not mounted."""
    where = mountpoint(device)
    if where:
        yield where
        return
    if os.geteuid() != 0:
        raise BuildError(f"{device} is not mounted. Mount it, or run this command with sudo.")
    temp = tempfile.mkdtemp(prefix="mnt-build-boot.", dir="/run")
    try:
        # noload: a plain read-only mount of ext4 may still replay the journal.
        attempts = [["rw"]] if write else [["ro,noload"], ["ro"]]
        for options in attempts:
            result = subprocess.run(["mount", "-o", *options, device, temp],
                                    capture_output=True, text=True)
            if result.returncode == 0:
                break
        else:
            raise BuildError(f"Cannot mount {device}: {result.stderr.strip()}")
        try:
            yield Path(temp)
        finally:
            subprocess.run(["umount", temp], check=True)
    finally:
        os.rmdir(temp)


def natural(text: str) -> list[tuple[int, int | str]]:
    return [(1, int(part)) if part.isdigit() else (0, part)
            for part in re.split(r"(\d+)", text) if part]


def compare(a: Entry, b: Entry) -> int:
    """The order of blspec_compare() in barebox."""
    def cmp(x, y) -> int:
        return (x > y) - (x < y)

    key_a, key_b = a.keys.get("sort-key"), b.keys.get("sort-key")
    if key_a and key_b:
        order = (cmp(key_a, key_b)
                 or cmp(a.keys.get("machine-id", ""), b.keys.get("machine-id", ""))
                 or -cmp(natural(a.keys.get("version", "")), natural(b.keys.get("version", ""))))
        if order:
            return order
    elif key_a or key_b:
        return -1 if key_a else 1
    return -cmp(natural(a.name), natural(b.name))


def loader_entries(top: Path) -> list[Entry]:
    entries = []
    for path in (top / "loader/entries").glob("*.conf"):
        keys: dict[str, str] = {}
        for line in path.read_text().splitlines():
            key, _, value = line.replace("\t", " ").partition(" ")
            value = value.strip()
            if not key or key.startswith("#"):
                continue
            if key == "options" and keys.get(key):
                value = f"{keys[key]} {value}"
            keys[key] = value
        entries.append(Entry(path.name, keys.get("linux", ""), keys.get("initrd"),
                             keys.get("devicetree"), keys.get("options", ""), keys))
    return sorted(entries, key=cmp_to_key(compare))


def inside(top: Path, name: str) -> Path:
    return top / name.lstrip("/")


def unusable(top: Path, entry: Entry, compat: str | None) -> str | None:
    """Why barebox would pass over this entry, or None."""
    if not entry.linux:
        return "has no kernel line"
    dtb = entry.dtb if entry.dtb != "none" else None
    for name in (entry.linux, entry.initrd, dtb):
        if name and not inside(top, name).is_file():
            return f"{name} is missing"
    if dtb and compat and entry.keys and shutil.which("fdtget"):
        if compat not in output("fdtget", str(inside(top, dtb)), "/", "compatible").split():
            return f"{dtb} is not for this machine ({compat})"
    return None


def kernel_release(image: Path) -> str | None:
    found = re.search(rb"Linux version (\S+)", image.read_bytes())
    return found.group(1).decode(errors="replace") if found else None


def root_device(options: str) -> tuple[str | None, str | None]:
    """The last root= and the block device it names, if that exists."""
    values = [word[5:] for word in options.replace('"', "").split() if word.startswith("root=")]
    if not values:
        return None, None
    tag, _, value = values[-1].partition("=")
    path = Path(f"/dev/disk/{TAGS[tag]}/{value}") if tag in TAGS and value else Path(values[-1])
    return values[-1], str(path.resolve()) if path.is_absolute() and path.exists() else None


def check_modules(disk: Disk, options: str) -> None:
    root, device = root_device(options)
    if not root:
        disk.errors.append("The boot entry has no root= option")
        return
    if not device:
        disk.errors.append(f"root={root} matches no disk in this machine")
        return
    where = output("findmnt", "-rno", "TARGET", "--source", device).splitlines()
    if not disk.release:
        disk.warnings.append("Cannot read the kernel version, so its modules are not checked")
    elif not where:
        disk.warnings.append(f"root={root} ({device}) is not mounted, so the modules for "
                             f"{disk.release} are not checked")
    elif not (Path(where[0]) / "usr/lib/modules" / disk.release / "modules.dep").is_file():
        disk.errors.append(f"root={root} has no modules for its kernel {disk.release}")


def inspect(top: Path, compat: str | None) -> Disk:
    disk = Disk()
    entries = loader_entries(top)
    # barebox reads extlinux.conf after the loader entries, first in boot/.
    for folder in ("/boot/extlinux", "/extlinux"):
        path = inside(top, folder) / "extlinux.conf"
        if path.is_file():
            try:
                boot = install.default_boot(path, folder)
            except BuildError as error:
                disk.skipped.append(str(error))
                continue
            entries.append(Entry(f"{folder}/extlinux.conf"[1:], boot["kernel"],
                                 boot.get("initrd"), boot["fdt"], boot["append"]))
            break
    disk.options = [entry.options for entry in entries]
    for entry in entries:
        reason = unusable(top, entry, compat)
        if reason:
            disk.skipped.append(f"{entry.name}: {reason}")
            continue
        disk.entry = entry
        break
    if not disk.entry:
        disk.errors.append("Nothing bootable here")
        return disk
    disk.release = kernel_release(inside(top, disk.entry.linux))
    check_modules(disk, disk.entry.options)
    if os.path.dirname(disk.entry.linux) not in ("/", "/boot", ""):
        disk.warnings.append(f"{disk.entry.name} is the default and has its own kernel copy, "
                             f"{disk.entry.linux}. Package updates may not change it.")
    return disk


def booted_from(disks: dict[str, Disk], cmdline: str) -> str | None:
    """The disk whose entries match the running command line, if only one does."""
    running = " ".join(cmdline.split())
    matches = [name for name, disk in disks.items()
               if any(o.split() and running.endswith(" ".join(o.split())) for o in disk.options)]
    return matches[0] if len(matches) == 1 else None


def show(disks: dict[str, Disk], switched: bool, booted: str | None) -> None:
    first = "nvme" if switched else "sd"
    second = "sd" if switched else "nvme"
    print(f"Kernel source:  {NAMES[first]}, then {NAMES[second]}"
          f"  ({SWITCH} {'exists' if switched else 'does not exist'} on the SD card)")
    print(f"This boot:      {NAMES[booted] if booted else 'unknown'}")
    if booted and booted != first:
        print("  WARNING: that is not the source above. Either it changed after this boot, the\n"
              f"  first source failed, or this barebox is too old to read {SWITCH}.")
    for name, disk in disks.items():
        print(f"\n{NAMES[name]} ({DEVICES[name]})")
        if disk.entry:
            print(f"  default:  {disk.entry.name}")
            print(f"  kernel:   {disk.entry.linux} ({disk.release or 'unknown version'})")
            print(f"  dtb:      {disk.entry.dtb or 'none'}")
            print(f"  root:     {root_device(disk.entry.options)[0] or 'none'}")
        for line in disk.skipped:
            print(f"  skipped:  {line}")
        for line in disk.errors:
            print(f"  PROBLEM:  {line}")
        for line in disk.warnings:
            print(f"  WARNING:  {line}")


def check_boot_mount(target: str) -> None:
    """Warn if package updates would go to the disk that barebox does not use."""
    source = output("findmnt", "-no", "SOURCE", "--target", "/boot").splitlines()
    if source and source[-1].split("[")[0] != DEVICES[target]:
        print(f"\nWARNING: /boot is on {source[-1]}. Kernel updates go there, not to "
              f"{DEVICES[target]}.\nChange /boot in /etc/fstab, or this kernel gets old and "
              "loses its modules.")


def boot_setup(target: str | None = None, dry_run: bool = False) -> int:
    tree = Path("/proc/device-tree")
    if not (tree / "chosen/barebox-version").exists():
        raise BuildError("This system was not booted by barebox.")
    if "rockchip,rk3588" not in (tree / "compatible").read_text().replace("rk3588s", "rk3588").split("\0"):
        raise BuildError("boot-setup only supports RK3588 and RK3588S machines.")
    model = (tree / "model").read_text().rstrip("\0")
    compat = install.MACHINES[model][1] if model in install.MACHINES else None

    if not Path(DEVICES["sd"]).exists():
        raise BuildError(f"No SD card partition at {DEVICES['sd']}. The switch file goes there.")

    disks = {}
    for name, device in DEVICES.items():
        if not Path(device).exists():
            disks[name] = Disk(errors=["No such partition"])
            continue
        with mounted(device) as top:
            disks[name] = inspect(top, compat)
            if name == "sd":
                switched = (top / SWITCH).exists()

    show(disks, switched, booted_from(disks, Path("/proc/cmdline").read_text()))
    if not target:
        return 0

    print()
    if switched == (target == "nvme"):
        print(f"Already set: barebox tries the {NAMES[target]} first. Nothing to change.")
        check_boot_mount(target)
        return 0
    if disks[target].errors:
        raise BuildError(f"Not changed. Fix this on the {NAMES[target]} first: "
                         + "; ".join(disks[target].errors))
    check_boot_mount(target)

    command = ["touch"] if target == "nvme" else ["rm"]
    if dry_run:
        print(f"Dry run: nothing is changed. Would run: {command[0]} {SWITCH} on {DEVICES['sd']}")
        return 0
    sudo = install.Privileged(use_sudo=os.geteuid() != 0)
    with mounted(DEVICES["sd"], write=True) as top:
        sudo.run(*command, top / SWITCH)
        sudo.run("sync", "-f", top)
        sudo.execute()
        if (top / SWITCH).exists() != (target == "nvme"):
            raise BuildError(f"{top / SWITCH} did not change")
    print(f"\nDone. From the next boot, barebox tries the {NAMES[target]} first.")
    return 0
