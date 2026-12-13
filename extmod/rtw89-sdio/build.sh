#!/usr/bin/env bash
set -euo pipefail

die() { echo "ERROR: $*" >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
kdir="${KDIR:-$root/mnt-linux}"
cross="${CROSS_COMPILE-riscv64-linux-gnu-}"
work="$root/extmod-build/rtw89-sdio"

[[ -f "$kdir/include/config/kernel.release" ]] || die "$kdir is not a built kernel tree"
krel="$(<"$kdir/include/config/kernel.release")"

rm -rf "$work"
mkdir -p "$work"
cp "$here"/Makefile "$here"/*.[ch] "$work/"

make -j"$(nproc)" -C "$kdir" M="$work" ARCH=riscv CROSS_COMPILE="$cross" modules

out="$root/module-out/$krel"
mkdir -p "$out"
for m in rtw89_sdio rtw89_8852bs; do
  "${cross}strip" --strip-debug -o "$out/$m.ko" "$work/$m.ko"
  echo "Built $out/$m.ko"
done
