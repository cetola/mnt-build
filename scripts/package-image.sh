#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# Package an image-gen image into dist/ for upload. Run from the top of the
# checkout.
#
# usage: package-image.sh <os> [manifest line]...
#
# The manifest lines go into MANIFEST.txt after the build date.
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "usage: $0 <os> [manifest line]..." >&2
  exit 1
fi
image_os="$1"
shift

mkdir -p dist
OUTPUT_DIR="image-gen/downloads"

IMG="$(find "${OUTPUT_DIR}" -maxdepth 1 -type f -name "${image_os}-sys-mnt-*.img" | sort | head -n 1)"
if [[ -z "$IMG" ]]; then
  echo "No ${image_os}-sys-mnt-*.img in ${OUTPUT_DIR}" >&2
  exit 1
fi
BMAP="${IMG}.bmap"

zstd -T0 -19 --rm "$IMG"
IMG_ZST="${IMG}.zst"

cp -v "$IMG_ZST" dist/
if [[ -f "$BMAP" ]]; then
  cp -v "$BMAP" dist/
else
  echo "WARNING: ${BMAP} not found." | tee dist/WARNING-no-bmap.txt
fi

if ls -1 "${OUTPUT_DIR}"/image-gen-*.log >/dev/null 2>&1; then
  cp -v "${OUTPUT_DIR}"/image-gen-*.log dist/
fi

cd dist
sha256sum "$(basename "$IMG_ZST")" > "$(basename "$IMG_ZST").sha256"
{
  echo "Build date (UTC): $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if [[ $# -gt 0 ]]; then
    printf '%s\n' "$@"
  fi
  echo
  echo "Files:"
  ls -lh
  echo
  echo "SHA256:"
  cat ./*.sha256
} > MANIFEST.txt
