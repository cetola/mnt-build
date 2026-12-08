# shellcheck shell=bash
# Alpine Linux driver for image-gen.sh.
#   distro_prepare_rootfs
#     -> configure the unpacked rootfs before the chroot

DISTRO_LABEL="Alpine Linux"
DISTRO_IMAGE_PREFIX="alpine"
DISTRO_NEEDS_KERNEL_TARBALL=true
if [[ "$TARGET_ARCH" == riscv64 ]]; then
  DISTRO_ARCH="riscv64"
  DISTRO_ROOTFS_SHA256="9f059906a5ce5281062edf56540e5b4cc281e24f173c4a1ce1d7e8b799d4991f"
else
  DISTRO_ARCH="aarch64"
  DISTRO_ROOTFS_SHA256="d5b86450b26f7c28fd3a9384615e5b7054d1fb16addcabd8444478598dfb7672"
fi
DISTRO_ROOTFS_FILE="alpine-minirootfs-3.25.0-$DISTRO_ARCH.tar.gz"
DISTRO_ROOTFS_URL="https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/$DISTRO_ARCH/$DISTRO_ROOTFS_FILE"
DISTRO_CHROOT_INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh"
DISTRO_SUMMARY_NOTE="Kernel and lpc installed from the mnt-build tarballs"

# shellcheck source=../kernel-tarball.sh
source "$(dirname "${BASH_SOURCE[0]}")/../kernel-tarball.sh"

distro_prepare_rootfs() {
  echo "mnt-reform" > "$ROOT_MNT/etc/hostname"
}
