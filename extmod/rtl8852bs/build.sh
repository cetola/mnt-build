#!/usr/bin/env bash
set -euo pipefail

REPO="https://github.com/armbian/wifi-rtl8852bs.git"
COMMIT="c895ffa95355bbe38b5be00ff59314eb1fc69100"

die() { echo "ERROR: $*" >&2; exit 1; }

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
kdir="${KDIR:-$root/mnt-linux}"
cross="${CROSS_COMPILE-riscv64-linux-gnu-}"
src="$root/extmod-build/rtl8852bs/src"
work="$root/extmod-build/rtl8852bs/work"

[[ -f "$kdir/include/config/kernel.release" ]] || die "$kdir is not a built kernel tree"
grep -qw cfg80211_scan_done "$kdir/Module.symvers" 2>/dev/null ||
  die "$kdir/Module.symvers has no cfg80211 symbols; do a full kernel build first"
krel="$(<"$kdir/include/config/kernel.release")"

if [[ ! -d "$src/.git" ]]; then
  git init -q "$src"
  git -C "$src" remote add origin "$REPO"
fi
git -C "$src" cat-file -e "$COMMIT^{commit}" 2>/dev/null ||
  git -C "$src" fetch -q --depth 1 origin "$COMMIT"

rm -rf "$work"
mkdir -p "$work"
git -C "$src" archive "$COMMIT" | tar x -C "$work"

sed -i -e 's/^CONFIG_PLATFORM_I386_PC = y/CONFIG_PLATFORM_I386_PC = n/' \
       -e 's/^CONFIG_PLATFORM_SPACEMIT = n/CONFIG_PLATFORM_SPACEMIT = y/' \
       -e 's/^CONFIG_RTW_DEBUG.*/CONFIG_RTW_DEBUG = n/' "$work/Makefile"
# Kbuild ignores EXTRA_CFLAGS since Linux 6.15.
sed -i '/^EXTRA_CFLAGS := \$(_EXTRA_CFLAGS) \$(_INC_CFLAGS)/{n;a ccflags-y += $(EXTRA_CFLAGS)
}' "$work/Makefile"
for line in 'CONFIG_PLATFORM_I386_PC = n' 'CONFIG_PLATFORM_SPACEMIT = y' \
            'CONFIG_RTW_DEBUG = n' 'ccflags-y += $(EXTRA_CFLAGS)'; do
  grep -qxF "$line" "$work/Makefile" || die "Makefile edit did not apply: $line"
done
cp "$here/platform_stub.c" "$work/platform/platform_spacemit_sdio.c"

make -j"${JOBS:-$(nproc)}" -C "$kdir" M="$work" ARCH=riscv CROSS_COMPILE="$cross" \
  CONFIG_RTL8852BS=m modules

out="$root/module-out/$krel"
mkdir -p "$out"
"${cross}strip" --strip-debug -o "$out/8852bs.ko" "$work/8852bs.ko"
grep -a -q "vermagic=$krel " "$out/8852bs.ko" || die "module vermagic does not match $krel"
echo "Built $out/8852bs.ko"
