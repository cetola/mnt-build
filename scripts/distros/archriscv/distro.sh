# shellcheck shell=bash
# Arch Linux RISC-V (archriscv, https://archriscv.felixc.at/) driver for image-gen.sh.
#   distro_prepare_rootfs
#     -> configure the unpacked rootfs before the chroot
#   distro_find_extlinux_example
#     -> print the path of extlinux.conf.example, or nothing
#
# The kernel comes from the AUR package linux-mnt-reform-rc-bin. RISC-V moves
# too fast for the stable kernel. The chroot installer builds the package and
# writes extlinux.conf.example and /tmp/linux-mnt-reform-bin.version.

DISTRO_LABEL="Arch Linux RISC-V"
DISTRO_IMAGE_PREFIX="archriscv"
DISTRO_ARCH="riscv64"
# Pinned: the project publishes no checksums, so this one was recorded on download.
DISTRO_ROOTFS_URL="https://archriscv.felixc.at/images/archriscv-2026-08-27.tar.zst"
DISTRO_ROOTFS_FILE="archriscv-2026-08-27.tar.zst"
DISTRO_ROOTFS_SHA256="a2045c8b62232db2f60d8e4db610dbb5d9e12856dab0ba08634ad3d7cb7ad498"
DISTRO_CHROOT_INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install.sh"
DISTRO_SUMMARY_NOTE="Kernel installed from the AUR package linux-mnt-reform-rc-bin"

readonly ARCHRISCV_KERNEL_ENV="/tmp/mnt-kernel.env"

distro_prepare_rootfs() {
  local mirrorlist="$ROOT_MNT/etc/pacman.d/mirrorlist"

  log "Configuring archriscv pacman mirrors..."
  mkdir -p "$(dirname "$mirrorlist")"
  cat > "$mirrorlist" <<'EOF'
Server = https://riscv.mirror.pkgbuild.com/repo/$repo
Server = https://archriscv.felixc.at/repo/$repo
EOF

  cat > "$ROOT_MNT$ARCHRISCV_KERNEL_ENV" <<EOF
DTB_STEM='$KERNEL_DTB_STEM'
BOOTARGS='${BOOTARGS:-}'
EOF
}

distro_find_extlinux_example() {
  local candidate="$ROOT_MNT/tmp/linux-mnt-reform-bin.extlinux.conf.example"
  if [[ -f "$candidate" ]]; then
    printf '%s\n' "$candidate"
  fi
}
