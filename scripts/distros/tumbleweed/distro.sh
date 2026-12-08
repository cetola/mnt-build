# shellcheck shell=bash

DISTRO_LABEL="openSUSE Tumbleweed"
DISTRO_IMAGE_PREFIX="tumbleweed"
DISTRO_NEEDS_KERNEL_TARBALL=true
DISTRO_USES_DRACUT=true
if [[ "$TARGET_ARCH" == riscv64 ]]; then
  DISTRO_ARCH="riscv64"
  DISTRO_ROOTFS_FILE="openSUSE-Tumbleweed-RISC-V-JeOS.riscv64-rootfs.riscv64.tar.xz"
  DISTRO_ROOTFS_URL="https://download.opensuse.org/ports/riscv/tumbleweed/appliances/$DISTRO_ROOTFS_FILE"
else
  DISTRO_ARCH="aarch64"
  DISTRO_ROOTFS_FILE="openSUSE-Tumbleweed-ARM-JeOS.aarch64-rootfs.aarch64.tar.xz"
  DISTRO_ROOTFS_URL="https://download.opensuse.org/ports/aarch64/tumbleweed/appliances/$DISTRO_ROOTFS_FILE"
fi
DISTRO_ROOTFS_SHA256_URL="$DISTRO_ROOTFS_URL.sha256"
# Skips SELinux labels. Some hosts refuse to set them.
DISTRO_TAR_ARGS=(--numeric-owner --xattrs --xattrs-include=security.capability)
DISTRO_CHROOT_INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh"
DISTRO_SUMMARY_NOTE="Kernel and lpc installed from the mnt-build tarballs"

# shellcheck source=../kernel-tarball.sh
source "$(dirname "${BASH_SOURCE[0]}")/../kernel-tarball.sh"

distro_prepare_rootfs() {
  # The openSUSE kernel files would sit hidden under the boot partition.
  find "${ROOT_MNT:?}/boot" -mindepth 1 -delete
  echo "mnt-reform" > "$ROOT_MNT/etc/hostname"
}
