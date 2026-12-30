#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# Configure and build a barebox checkout.
#
# usage: barebox-build.sh <barebox checkout> [artifact file name]
#        barebox-build.sh --config-only <barebox checkout>
#
# A checkout with the MNT board, added by xtra-patches/barebox, gets
# configs/barebox/mnt-reform-defconfig. Plain upstream barebox gets its own
# rockchip_v8_defconfig.
set -euo pipefail

config_only=false
if [[ "${1:-}" == --config-only ]]; then
  config_only=true
  shift
fi
[[ $# -ge 1 ]] || { echo "usage: $0 [--config-only] <barebox checkout>" >&2; exit 1; }
SRC="$(cd "$1" && pwd)"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

export ARCH=arm64
export CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"

# The same commit gives the same images.
if [[ -z "${SOURCE_DATE_EPOCH:-}" ]] && git -C "$SRC" rev-parse --git-dir >/dev/null 2>&1; then
  SOURCE_DATE_EPOCH="$(git -C "$SRC" log -1 --format=%ct)"
  export SOURCE_DATE_EPOCH
fi
if [[ -n "${SOURCE_DATE_EPOCH:-}" ]]; then
  export KBUILD_BUILD_TIMESTAMP="@${SOURCE_DATE_EPOCH}"
fi
export KBUILD_BUILD_USER=builduser KBUILD_BUILD_HOST=buildhost

if [[ -f "$SRC/arch/arm/boards/mnt-reform2-rk3588/Makefile" ]]; then
  cp "$ROOT/configs/barebox/mnt-reform-defconfig" "$SRC/.config"
else
  make -C "$SRC" rockchip_v8_defconfig
fi
[[ "$config_only" == false ]] || exit 0

make -C "$SRC" -j"$(nproc)"
