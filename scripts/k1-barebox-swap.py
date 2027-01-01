#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Replace U-Boot proper in a SpacemiT K1 flash.bin with barebox.

The signed SPL, OpenSBI and the device tree stay as they are. Only the data of
the FIT image named "uboot" changes, so SPL loads barebox in its place.

usage: k1-barebox-swap.py <flash.bin> <barebox-dt-2nd.img> <output>
"""
import struct
import sys
from pathlib import Path

ITB_OFFSET = 0x100000
# The boot partition starts here.
MAX_END = 16 * 1024 * 1024
FDT_MAGIC = 0xd00dfeed
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_END = 1, 2, 3, 9


def die(msg: str) -> None:
    sys.exit(f"k1-barebox-swap: ERROR: {msg}")


def find_uboot_data(fit: bytes, off_struct: int, off_strings: int) -> tuple[int, int]:
    """Offset and length of the value of /images/uboot/data."""
    pos, path = off_struct, []
    while True:
        token = struct.unpack_from(">I", fit, pos)[0]
        pos += 4
        if token == FDT_BEGIN_NODE:
            end = fit.index(0, pos)
            path.append(fit[pos:end])
            pos = (end + 4) & ~3
        elif token == FDT_END_NODE:
            path.pop()
        elif token == FDT_PROP:
            length, name_off = struct.unpack_from(">II", fit, pos)
            pos += 8
            name = off_strings + name_off
            if path[1:] == [b"images", b"uboot"] and fit[name:fit.index(0, name)] == b"data":
                return pos, length
            pos = (pos + length + 3) & ~3
        elif token == FDT_END:
            die("no /images/uboot/data in the FIT image")


def replace_uboot(fit: bytes, payload: bytes) -> bytes:
    header = list(struct.unpack_from(">10I", fit))
    off_struct, off_strings, size_struct = header[2], header[3], header[9]
    if off_strings < off_struct + size_struct:
        die("unexpected FIT layout: strings before the structure block")

    pos, length = find_uboot_data(fit, off_struct, off_strings)
    old_size = (length + 3) & ~3
    new = payload + bytes(-len(payload) % 4)
    delta = len(new) - old_size

    out = bytearray(fit)
    out[pos - 8:pos - 4] = struct.pack(">I", len(payload))
    out[pos:pos + old_size] = new
    for field in (1, 3, 9):  # totalsize, off_dt_strings, size_dt_struct
        header[field] += delta
    struct.pack_into(">10I", out, 0, *header)
    return bytes(out)


def main() -> None:
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    flash = Path(sys.argv[1]).read_bytes()
    barebox = Path(sys.argv[2]).read_bytes()

    if barebox[48:55] != b"RISCV\0\0" and barebox[56:60] != b"RSC\x05":
        die(f"{sys.argv[2]} is not a RISC-V image")
    if len(flash) < ITB_OFFSET + 40 or struct.unpack_from(">I", flash, ITB_OFFSET)[0] != FDT_MAGIC:
        die(f"no FIT image at {ITB_OFFSET:#x} in {sys.argv[1]}")
    size = struct.unpack_from(">I", flash, ITB_OFFSET + 4)[0]
    if len(flash) < ITB_OFFSET + size:
        die(f"{sys.argv[1]} is truncated: the FIT image does not fit in it")
    if any(flash[ITB_OFFSET + size:]):
        die("data follows the FIT image and would be lost")

    fit = replace_uboot(flash[ITB_OFFSET:ITB_OFFSET + size], barebox)
    out = flash[:ITB_OFFSET] + fit
    out += bytes(-len(out) % 512)
    if len(out) > MAX_END:
        die(f"result ends at {len(out):#x}, inside the boot partition")

    Path(sys.argv[3]).write_bytes(out)
    print(f"{sys.argv[3]}: {len(out)} bytes")


if __name__ == "__main__":
    main()
