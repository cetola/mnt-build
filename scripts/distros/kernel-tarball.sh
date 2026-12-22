# shellcheck shell=bash
# The reform2_lpc tarball must sit next to the kernel tarball.

readonly MNT_KERNEL_ENV="/tmp/mnt-kernel.env"

distro_install_kernel_files() {
  local work krel dtb cfg lpc_tarball name moddir image args

  if [[ "$TARGET_ARCH" == riscv64 ]]; then
    image="arch/riscv/boot/Image"
    args="${BOOTARGS:?machine config has no BOOTARGS}"
  else
    image="arch/arm64/boot/Image"
    args='ro no_console_suspend cryptomgr.notests ${bootargs} console=tty1'
  fi

  name="$(basename "$KERNEL_TARBALL")"
  [[ "$name" == kernel-* ]] || die "Expected a kernel-*.tar.gz tarball, got: $name"
  lpc_tarball="$(dirname "$KERNEL_TARBALL")/reform2_lpc-${name#kernel-}"
  [[ -f "$lpc_tarball" ]] || die "LPC module tarball not found: $lpc_tarball"

  log "Installing kernel from $KERNEL_TARBALL..."
  work="$(mktemp -d "$WORK_DIR/kernel.XXXXXX")"
  tar -xzf "$KERNEL_TARBALL" -C "$work"

  [[ -f "$work/$image" ]] || die "Kernel tarball has no $image"
  krel="$(ls "$work/lib/modules")"
  [[ -n "$krel" && $(wc -w <<<"$krel") -eq 1 ]] || die "Expected one kernel release in the tarball, got: '$krel'"
  [[ -f "$work/$KERNEL_DTB_STEM-$krel.dtb" ]] || die "Kernel tarball has no $KERNEL_DTB_STEM-$krel.dtb"

  install -Dm644 "$work/$image" "$BOOT_MNT/Image"
  mkdir -p "$BOOT_MNT/dtbs"
  for dtb in "$work"/*.dtb; do
    install -m644 "$dtb" "$BOOT_MNT/dtbs/"
  done
  for cfg in "$work"/config-*; do
    if [[ -f "$cfg" ]]; then install -m644 "$cfg" "$BOOT_MNT/config-$krel"; fi
  done

  moddir="$ROOT_MNT/lib/modules"
  # Don't follow the rootfs symlink from the host side.
  if [[ -L "$ROOT_MNT/lib" ]]; then moddir="$ROOT_MNT/usr/lib/modules"; fi
  mkdir -p "$moddir"
  rm -rf "${moddir:?}/$krel"
  cp -a "$work/lib/modules/$krel" "$moddir/"
  tar -xzf "$lpc_tarball" -C "$work" reform2_lpc.ko
  install -Dm644 "$work/reform2_lpc.ko" "$moddir/$krel/extra/reform2_lpc.ko"
  chown -R 0:0 "$moddir/$krel"
  rm -rf "$work"

  # The driver list is for the arm boards.
  if [[ "${DISTRO_USES_DRACUT:-false}" == true && "$TARGET_ARCH" == aarch64 ]]; then
    write_dracut_reform_conf "$moddir/$krel"
  fi

  cat > "$ROOT_MNT$MNT_KERNEL_ENV" <<ENV
KREL='$krel'
MNT_ARGS='$args'
ENV
  log "Installed kernel $krel into /boot and /lib/modules"
}

distro_find_extlinux_example() {
  local candidate="$ROOT_MNT/tmp/linux-mnt-reform-bin.extlinux.conf.example"
  if [[ -f "$candidate" ]]; then
    printf '%s\n' "$candidate"
  fi
}

write_dracut_reform_conf() {
  local moddir="$1"
  local list="$SCRIPT_DIR/../reform-tools/initramfs-tools/reform.conf"
  local name pattern drivers=()

  [[ -f "$list" ]] || die "MNT initramfs module list not found: $list"
  while read -r name; do
    [[ -n "$name" && "$name" != \#* ]] || continue
    # dracut fails on a driver the kernel does not have.
    pattern="${name//[-_]/[-_]}"
    if [[ -n "$(find "$moddir" -name "$pattern.ko*" -print -quit)" ]] \
        || grep -q "/$pattern\.ko$" "$moddir/modules.builtin"; then
      drivers+=("$name")
    else
      log "Kernel has no $name driver, leaving it out of the initramfs"
    fi
  done < <(sort -u "$list")

  mkdir -p "$ROOT_MNT/etc/dracut.conf.d"
  echo "add_drivers+=\" ${drivers[*]} \"" > "$ROOT_MNT/etc/dracut.conf.d/20-mnt-reform.conf"
}
