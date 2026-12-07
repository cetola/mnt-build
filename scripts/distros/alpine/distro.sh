# shellcheck shell=bash
# Alpine Linux driver for image-gen.sh.
#   distro_prepare_rootfs
#     -> configure the unpacked rootfs before the chroot
#   distro_install_kernel_files
#     -> unpack the mnt-build kernel and lpc tarballs into /boot and the rootfs
#   distro_find_extlinux_example
#     -> print the path of extlinux.conf.example, or nothing
#
# The kernel comes from the tarball that "mnt-build build" produced
# (image-gen.sh --kernel-tarball). The matching reform2_lpc tarball must sit
# next to it. The chroot installer builds the initramfs and writes
# extlinux.conf.example and /tmp/linux-mnt-reform-bin.version.

DISTRO_LABEL="Alpine Linux"
DISTRO_IMAGE_PREFIX="alpine"
DISTRO_ARCH="aarch64"
DISTRO_NEEDS_KERNEL_TARBALL=true
DISTRO_ROOTFS_URL="https://dl-cdn.alpinelinux.org/alpine/v3.25/releases/aarch64/alpine-minirootfs-3.25.0-aarch64.tar.gz"
DISTRO_ROOTFS_FILE="alpine-minirootfs-3.25.0-aarch64.tar.gz"
DISTRO_ROOTFS_SHA256="d5b86450b26f7c28fd3a9384615e5b7054d1fb16addcabd8444478598dfb7672"
DISTRO_CHROOT_INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh"
DISTRO_SUMMARY_NOTE="Kernel and lpc installed from the mnt-build tarballs"

readonly ALPINE_KERNEL_ENV="/tmp/mnt-kernel.env"

distro_prepare_rootfs() {
  echo "mnt-reform" > "$ROOT_MNT/etc/hostname"
}

distro_install_kernel_files() {
  local work krel dtb lpc_tarball name

  name="$(basename "$KERNEL_TARBALL")"
  [[ "$name" == kernel-* ]] || die "Expected a kernel-*.tar.gz tarball, got: $name"
  lpc_tarball="$(dirname "$KERNEL_TARBALL")/reform2_lpc-${name#kernel-}"
  [[ -f "$lpc_tarball" ]] || die "LPC module tarball not found: $lpc_tarball"

  log "Installing kernel from $KERNEL_TARBALL..."
  work="$(mktemp -d)"
  tar -xzf "$KERNEL_TARBALL" -C "$work"

  [[ -f "$work/arch/arm64/boot/Image" ]] || die "Kernel tarball has no arch/arm64/boot/Image"
  krel="$(ls "$work/lib/modules")"
  [[ -n "$krel" && $(wc -w <<<"$krel") -eq 1 ]] || die "Expected one kernel release in the tarball, got: '$krel'"
  [[ -f "$work/$KERNEL_DTB_STEM-$krel.dtb" ]] || die "Kernel tarball has no $KERNEL_DTB_STEM-$krel.dtb"

  install -Dm644 "$work/arch/arm64/boot/Image" "$BOOT_MNT/Image"
  mkdir -p "$BOOT_MNT/dtbs"
  for dtb in "$work"/*.dtb; do
    install -m644 "$dtb" "$BOOT_MNT/dtbs/"
  done
  for cfg in "$work"/config-*; do
    if [[ -f "$cfg" ]]; then install -m644 "$cfg" "$BOOT_MNT/config-$krel"; fi
  done

  mkdir -p "$ROOT_MNT/lib/modules"
  rm -rf "$ROOT_MNT/lib/modules/$krel"
  cp -a "$work/lib/modules/$krel" "$ROOT_MNT/lib/modules/"
  tar -xzf "$lpc_tarball" -C "$work" reform2_lpc.ko
  install -Dm644 "$work/reform2_lpc.ko" "$ROOT_MNT/lib/modules/$krel/extra/reform2_lpc.ko"
  chown -R 0:0 "$ROOT_MNT/lib/modules/$krel"
  rm -rf "$work"

  cat > "$ROOT_MNT$ALPINE_KERNEL_ENV" <<ENV
KREL='$krel'
ENV
  log "Installed kernel $krel into /boot and /lib/modules"
}

distro_find_extlinux_example() {
  local candidate="$ROOT_MNT/tmp/linux-mnt-reform-bin.extlinux.conf.example"
  if [[ -f "$candidate" ]]; then
    printf '%s\n' "$candidate"
  fi
}
