#!/bin/bash
# SPDX-License-Identifier: MIT

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ARM_STAGING="${SCRIPT_DIR}/arm-libs-staging"
RISCV_STAGING="${SCRIPT_DIR}/riscv-libs-staging"
TMPWORK=""

# CONTAINER_ENGINE overrides. Otherwise docker wins if both are installed.
if [ -z "${CONTAINER_ENGINE:-}" ]; then
    if command -v docker >/dev/null 2>&1; then
        CONTAINER_ENGINE=docker
    elif command -v podman >/dev/null 2>&1; then
        CONTAINER_ENGINE=podman
    else
        echo "ERROR: neither docker nor podman found in PATH." >&2
        echo "       Install one, or set CONTAINER_ENGINE to point at a docker-compatible CLI." >&2
        exit 1
    fi
fi

# A staging directory is left behind on failure so the caller can inspect it.
cleanup_tmpwork() {
    [ -z "${TMPWORK}" ] || rm -rf "${TMPWORK}"
}
trap cleanup_tmpwork EXIT

ALARM_MIRRORS=(
    "http://mirror.archlinuxarm.org/aarch64"
    "http://de.mirror.archlinuxarm.org/aarch64"
    "http://eu.mirror.archlinuxarm.org/aarch64"
    "http://sg.mirror.archlinuxarm.org/aarch64"
)

RISCV_MIRRORS=(
    "https://riscv.mirror.pkgbuild.com/repo"
    "https://archriscv.felixc.at/repo"
)

# Tries every mirror in the array named <mirrors> for <repo>/<pkg>, writes the
# tarball to <outfile>. <workdir> must be a private scratch directory, it holds
# repo.db. Returns 1 if no mirror has the package.
try_download_pkg() {
    local -n mirrors="$1"
    local repo="$2" pkg="$3" outfile="$4" workdir="$5"
    local mirror
    for mirror in "${mirrors[@]}"; do
        curl -fsSL "${mirror}/${repo}/${repo}.db" -o "${workdir}/repo.db" 2>/dev/null || continue
        local entry file="" desc
        # The entry directory is name-version-release, so a prefix also matches
        # other packages (openssl-3, zlib-static). Compare %NAME% itself.
        while read -r entry; do
            desc="$(bsdtar -xOf "${workdir}/repo.db" "${entry}" || true)"
            [ "$(awk 'found{print;exit} /^%NAME%$/{found=1}' <<<"${desc}")" = "${pkg}" ] || continue
            file="$(awk 'found{print;exit} /^%FILENAME%$/{found=1}' <<<"${desc}")"
            break
        done < <(bsdtar -tf "${workdir}/repo.db" | grep -E "^${pkg}-[^/]+/desc$" || true)
        [ -n "${file}" ] || continue
        curl -fL "${mirror}/${repo}/${file}" -o "${outfile}" 2>/dev/null || continue
        echo "  ${pkg}: ${mirror}/${repo}/${file}"
        return 0
    done
    return 1
}

# Each call gets its own scratch subdir, so calls can run concurrently.
install_libs() {
    local mirror_list="$1" staging="$2" repo="$3" pkg="$4"
    local workdir
    workdir="$(mktemp -d "${TMPWORK}/${pkg}.XXXXXX")"
    try_download_pkg "${mirror_list}" "${repo}" "${pkg}" "${workdir}/pkg.tar" "${workdir}" || return 1
    mkdir "${workdir}/pkg-dir"
    bsdtar --no-same-owner -xf "${workdir}/pkg.tar" -C "${workdir}/pkg-dir"
    find "${workdir}/pkg-dir/usr/lib" -maxdepth 1 -name 'lib*.so*' \
        -exec cp -a {} "${staging}/lib/" \;
}

# <arch> <name of the mirror array> <staging directory>
prepare_cross_libs() {
    local arch="$1" mirror_list="$2" staging="$3"
    echo "Preparing ${arch} sysroot libs in ${staging} ..."
    rm -rf "${TMPWORK}"
    TMPWORK="$(mktemp -d)"
    rm -rf "${staging}"
    mkdir -p "${staging}/lib" "${staging}/include"

    # All four packages are independent. Fetch them in parallel.
    local pids=()

    {
        local workdir
        workdir="$(mktemp -d "${TMPWORK}/openssl.XXXXXX")"
        try_download_pkg "${mirror_list}" "core" "openssl" "${workdir}/pkg.tar" "${workdir}" \
            || { echo "ERROR: openssl not resolved from any mirror" >&2; exit 1; }
        mkdir "${workdir}/pkg-dir"
        bsdtar --no-same-owner -xf "${workdir}/pkg.tar" -C "${workdir}/pkg-dir"
        cp -a "${workdir}/pkg-dir/usr/include/openssl" "${staging}/include/"
        find "${workdir}/pkg-dir/usr/lib" -maxdepth 1 \
            \( -name 'libssl*' -o -name 'libcrypto*' \) -exec cp -a {} "${staging}/lib/" \;
    } &
    pids+=($!)

    {
        install_libs "${mirror_list}" "${staging}" "core" "zlib" \
            || { echo "ERROR: zlib not resolved from any mirror" >&2; exit 1; }
    } &
    pids+=($!)

    {
        install_libs "${mirror_list}" "${staging}" "core" "zstd" \
            || { echo "ERROR: zstd not resolved from any mirror" >&2; exit 1; }
    } &
    pids+=($!)

    {
        install_libs "${mirror_list}" "${staging}" "core" "brotli" \
            || { echo "ERROR: brotli not resolved from any mirror" >&2; exit 1; }
    } &
    pids+=($!)

    local failed=0
    for pid in "${pids[@]}"; do
        wait "${pid}" || failed=1
    done
    [ "${failed}" -eq 0 ] || return 1

    local missing=0
    for lib in libssl.so libcrypto.so libz.so libzstd.so libbrotlidec.so; do
        ls "${staging}/lib/${lib}"* >/dev/null 2>&1 \
            || { echo "ERROR: ${lib} missing from staging" >&2; missing=1; }
    done
    [ "${missing}" -eq 0 ] || return 1

    echo "${arch} sysroot libs ready."
}

# ── argument parsing ──────────────────────────────────────────────────────────

WITH_ARM_LIBS=false
WITH_RISCV_LIBS=false
NO_CACHE=false
BUILD_ARGS=()

while [[ $# -gt 0 ]]; do
    case $1 in
        --uid)
            BUILD_ARGS+=("--build-arg" "UID=$2")
            shift 2
            ;;
        --username)
            BUILD_ARGS+=("--build-arg" "USERNAME=$2")
            shift 2
            ;;
        --with-arm-libs)
            WITH_ARM_LIBS=true
            shift
            ;;
        --with-riscv-libs)
            WITH_RISCV_LIBS=true
            shift
            ;;
        --no-cache)
            NO_CACHE=true
            shift
            ;;
        *)
            echo "Unknown option: $1"
            echo "Usage: $0 [--uid UID] [--username USERNAME] [--with-arm-libs] [--with-riscv-libs] [--no-cache]"
            exit 1
            ;;
    esac
done

# ── main ──────────────────────────────────────────────────────────────────────

# The Dockerfile copies both directories, so each must exist even when empty.
if [ "${WITH_ARM_LIBS}" = true ]; then
    prepare_cross_libs aarch64 ALARM_MIRRORS "${ARM_STAGING}"
else
    mkdir -p "${ARM_STAGING}/lib" "${ARM_STAGING}/include"
fi

if [ "${WITH_RISCV_LIBS}" = true ]; then
    prepare_cross_libs riscv64 RISCV_MIRRORS "${RISCV_STAGING}"
else
    mkdir -p "${RISCV_STAGING}/lib" "${RISCV_STAGING}/include"
fi

if [ "${NO_CACHE}" = false ]; then
    echo "WARNING: building with ${CONTAINER_ENGINE} layer cache enabled -- packages may be stale." >&2
    echo "         Pass --no-cache to force a full rebuild from scratch." >&2
fi

BUILD_FLAGS=()
[ "${NO_CACHE}" = true ] && BUILD_FLAGS+=("--no-cache")

cd "${SCRIPT_DIR}"
"${CONTAINER_ENGINE}" build "${BUILD_FLAGS[@]}" -t arch-kernel-builder "${BUILD_ARGS[@]}" . 2>&1 | tee container-build.log

rm -rf "${ARM_STAGING}" "${RISCV_STAGING}"
