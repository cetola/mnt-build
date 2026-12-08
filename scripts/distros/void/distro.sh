# shellcheck shell=bash

DISTRO_LABEL="Void Linux"
DISTRO_IMAGE_PREFIX="void"
DISTRO_ARCH="aarch64"
DISTRO_NEEDS_KERNEL_TARBALL=true
DISTRO_USES_DRACUT=true
DISTRO_ROOTFS_FILE="void-aarch64-ROOTFS-20250202.tar.xz"
DISTRO_ROOTFS_URL="https://repo-default.voidlinux.org/live/20250202/$DISTRO_ROOTFS_FILE"
DISTRO_ROOTFS_SHA256="01a30f17ae06d4d5b322cd579ca971bc479e02cc284ec1e5a4255bea6bac3ce6"
DISTRO_TAR_ARGS=(--numeric-owner --xattrs --xattrs-include=security.capability)
DISTRO_CHROOT_INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh"
DISTRO_SUMMARY_NOTE="Kernel and lpc installed from the mnt-build tarballs"

# shellcheck source=../kernel-tarball.sh
source "$(dirname "${BASH_SOURCE[0]}")/../kernel-tarball.sh"

distro_prepare_rootfs() {
  echo "mnt-reform" > "$ROOT_MNT/etc/hostname"
}
