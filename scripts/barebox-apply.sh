#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# Turn an upstream barebox checkout into the tree that mnt-build builds.
#
# usage: barebox-apply.sh <barebox checkout, at the pinned release>
#
# Applies xtra-patches/barebox/mnt, then xtra-patches/barebox/local, and copies
# in the files from configs/barebox. After that ./build.sh in the checkout, which
# one of the MNT patches adds, builds every image.
set -euo pipefail

[[ $# -eq 1 ]] || { echo "usage: $0 <barebox checkout>" >&2; exit 1; }
SRC="$(cd "$1" && pwd)"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIGS="$ROOT/configs/barebox"
BOARD="$SRC/arch/arm/boards/mnt-reform2-rk3588"

# A fixed committer and date give the same commit IDs, and so the same
# SOURCE_DATE_EPOCH, on every machine.
export GIT_COMMITTER_NAME="mnt-build" GIT_COMMITTER_EMAIL="mnt-build@localhost"

if [[ -d "$(git -C "$SRC" rev-parse --absolute-git-dir)/rebase-apply" ]]; then
  git -C "$SRC" am --abort
fi

for set in mnt local; do
  patches=("$ROOT/xtra-patches/barebox/$set"/*.patch)
  [[ -e "${patches[0]}" ]] || continue
  echo "Applying ${#patches[@]} patch(es) from xtra-patches/barebox/$set/"
  git -C "$SRC" -c commit.gpgSign=false am --quiet --committer-date-is-author-date "${patches[@]}"
done

install -m 0644 "$CONFIGS/mnt-reform-defconfig" "$SRC/mnt-reform-defconfig"
install -m 0644 "$CONFIGS/rk3588-bl31.bin" "$SRC/firmware/rk3588-bl31.bin"
install -m 0644 "$CONFIGS/sdram-init.bin" "$BOARD/sdram-init.bin"
install -m 0644 "$CONFIGS/logo.png" "$BOARD/defaultenv-mnt-reform2-rk3588/logo.png"
