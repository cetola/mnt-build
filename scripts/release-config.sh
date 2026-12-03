#!/bin/bash
# SPDX-License-Identifier: MIT
#
# Work out what a release workflow should build, and refuse a tag that does not
# describe it. Prints key=value lines for $GITHUB_OUTPUT:
#   arch, cross_compile, build_version, release_tag, prerelease
#
# Reads GITHUB_REF and GITHUB_REF_NAME, which GitHub Actions sets, and
# ARCH_INPUT, the arch chosen for a manual run on main.
#
# A tag must read [pre-]<version>.reform<rev>-<arch>, with the version that
# scripts/config.py has at the tagged commit. The suffix picks the arch.

set -euo pipefail

usage() {
    cat >&2 <<USAGE
Usage: $0 [--arm64-tags-only] [--any-branch]

  --arm64-tags-only  Refuse any tag that is not an -aarch64 tag.
  --any-branch       Allow a run on any branch. Without it, only main and tags.
USAGE
}

# GitHub shows ::error:: lines on the run's summary page. stdout is the output.
die() {
    echo "::error::$*" >&2
    exit 1
}

arm64_tags_only=false
any_branch=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --arm64-tags-only) arm64_tags_only=true ;;
        --any-branch) any_branch=true ;;
        *) usage; exit 2 ;;
    esac
    shift
done

: "${GITHUB_REF:?GITHUB_REF is not set}"
: "${GITHUB_REF_NAME:?GITHUB_REF_NAME is not set}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
build_version="$(python3 - "$SCRIPT_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
from config import DEFAULT_KERNEL_VERSION, DEFAULT_LOCALVERSION_REV
print(f"{DEFAULT_KERNEL_VERSION}.reform{DEFAULT_LOCALVERSION_REV}")
PY
)"

prerelease=false
if [[ "$GITHUB_REF" == refs/tags/* ]]; then
    tag="${GITHUB_REF_NAME#pre-}"
    [[ "$tag" != "$GITHUB_REF_NAME" ]] && prerelease=true
    expected="[pre-]${build_version}-<arch>"
    [[ "$tag" == "${build_version}-"* ]] ||
        die "Tag ${GITHUB_REF_NAME} does not match ${build_version}, the version in scripts/config.py at this commit. Expected ${expected}."
    case "${tag#"${build_version}-"}" in
        aarch64) arch=arm64 ;;
        x86_64 | x86) arch=x86_64 ;;
        riscv64) arch=riscv ;;
        *) die "Tag ${GITHUB_REF_NAME} does not end in a known arch. Expected ${expected}." ;;
    esac
    if [[ "$arm64_tags_only" == true && "$arch" != arm64 ]]; then
        die "Tag ${GITHUB_REF_NAME} is not an aarch64 tag. This run builds arm64 only. Expected [pre-]${build_version}-aarch64."
    fi
elif [[ "$GITHUB_REF" == refs/heads/main || "$any_branch" == true ]]; then
    arch="${ARCH_INPUT:-arm64}"
else
    die "A manual run must target main or a tag."
fi

case "$arch" in
    arm64) tag_arch=aarch64 cross_compile=aarch64-linux-gnu- ;;
    x86_64) tag_arch=x86_64 cross_compile=none ;;
    riscv) tag_arch=riscv64 cross_compile=riscv64-linux-gnu- ;;
    *) die "Unknown arch: ${arch}" ;;
esac

if [[ "$GITHUB_REF" == refs/tags/* ]]; then
    release_tag="$GITHUB_REF_NAME"
else
    release_tag="${build_version}-${tag_arch}"
fi

echo "arch=${arch}"
echo "cross_compile=${cross_compile}"
echo "build_version=${build_version}"
echo "release_tag=${release_tag}"
echo "prerelease=${prerelease}"
