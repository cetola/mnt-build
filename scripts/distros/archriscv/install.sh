#!/usr/bin/env bash
# Runs inside the archriscv rootfs (qemu-riscv64 chroot on non-riscv hosts).
set -euo pipefail

# shellcheck source=/dev/null
. /tmp/mnt-kernel.env
: "${DTB_STEM:?}" "${KERNEL_FROM_TARBALL:?}"

PACMAN=(pacman --disable-sandbox)
EXTLINUX_EXAMPLE="/tmp/linux-mnt-reform-bin.extlinux.conf.example"

pacman_retry() {
  local attempt
  for attempt in 1 2; do
    if "$@"; then
      return 0
    fi
    echo "pacman failed (attempt $attempt/2); refreshing databases..."
    rm -rf /var/lib/pacman/sync/*
    "${PACMAN[@]}" -Syy --noconfirm || true
    sleep 2
  done
  return 1
}

echo "Initializing pacman keyring..."
pacman-key --init
pacman-key --populate archlinux

"${PACMAN[@]}" -Syy --noconfirm
echo "Upgrading base system..."
pacman_retry "${PACMAN[@]}" -Syu --noconfirm

# Without these in the initramfs the screen stays dark until the root
# filesystem is up.
mkdir -p /etc/dracut.conf.d
echo 'add_drivers+=" spi-spacemit-k1 mnt-sc pwm-pxa panel-mnt-pocket-reform spacemit-k1-dsi spacemit-k1-dpu "' \
  > /etc/dracut.conf.d/20-mnt-reform.conf

if [[ "$KERNEL_FROM_TARBALL" == 1 ]]; then
  : "${KREL:?}" "${DTB:?}"
  echo "Installing essential packages..."
  pacman_retry "${PACMAN[@]}" -S --needed --noconfirm base dracut networkmanager sudo openssh wireless-regdb linux-firmware-realtek

  [[ -f "/usr/lib/modules/$KREL/modules.order" ]] || { echo "kernel modules for $KREL missing" >&2; exit 1; }
  echo "Running depmod for $KREL..."
  depmod -a "$KREL"

  echo "Building initramfs for $KREL..."
  dracut --force --no-hostonly --kver "$KREL" "/boot/initramfs-$KREL.img"
  [[ -s "/boot/initramfs-$KREL.img" ]] || { echo "dracut produced no initramfs" >&2; exit 1; }
  KERNEL_IMAGE="/Image-$KREL"
  KERNEL_INITRD="/initramfs-$KREL.img"
  KERNEL_FDT="/dtbs/$DTB"
else
  echo "Installing essential packages..."
  pacman_retry "${PACMAN[@]}" -S --needed --noconfirm base base-devel git cpio dracut networkmanager sudo openssh wireless-regdb linux-firmware-realtek

  KERNEL_PKG="linux-mnt-reform-rc-bin"
  AUR_DIR="/tmp/$KERNEL_PKG-aur"

  echo "Building AUR package $KERNEL_PKG..."
  git clone --depth 1 "https://aur.archlinux.org/$KERNEL_PKG.git" "$AUR_DIR"
  chown -R nobody:nobody "$AUR_DIR"
  # makepkg refuses to run as root.
  (cd "$AUR_DIR" && runuser -u nobody -- makepkg --noconfirm)
  package="$(cd "$AUR_DIR" && runuser -u nobody -- makepkg --packagelist | grep -v -- '-headers-')"
  # The package's pacman hook builds /boot/initramfs-linux-rc.
  "${PACMAN[@]}" -U --noconfirm "$package"
  rm -rf "$AUR_DIR"

  KREL="$(pacman -Qlq "$KERNEL_PKG" | sed -n 's|^/usr/lib/modules/\([^/]*\)/modules\.order$|\1|p')"
  [[ -n "$KREL" ]] || { echo "$KERNEL_PKG installed no kernel modules" >&2; exit 1; }
  [[ -s /boot/initramfs-linux-rc ]] || { echo "the $KERNEL_PKG hook produced no initramfs" >&2; exit 1; }

  # The package links the DTB by the model of the machine it runs on, which here
  # is the build host. Make the same links for the target board.
  dtb="$DTB_STEM-$KREL.dtb"
  [[ -f "/boot/dtbs/$dtb" ]] || { echo "$KERNEL_PKG has no $dtb" >&2; exit 1; }
  ln -sfn "dtbs/$dtb" "/boot/mnt-reform-rc-$KREL.dtb"
  ln -sfn "mnt-reform-rc-$KREL.dtb" /boot/mnt-reform-rc.dtb

  KERNEL_IMAGE="/Image-linux-mnt-reform-rc"
  KERNEL_INITRD="/initramfs-linux-rc"
  KERNEL_FDT="/mnt-reform-rc.dtb"
fi

echo "Installing RTL8852BS Bluetooth firmware..."
# Not in upstream linux-firmware.
FW_URL="https://raw.githubusercontent.com/armbian/firmware/46c7dd05853051a0ad6b6703fbbf788791acc8c2/rtl_bt"
FW_LOCAL="/tmp/mnt-firmware/rtl_bt"
FW_TMP="$(mktemp -d)"
(
  cd "$FW_TMP"
  if ! { curl -fL --retry 2 -O "$FW_URL/rtl8852bs_fw.bin" -O "$FW_URL/rtl8852bs_config.bin" &&
         sha256sum --check --status "$FW_LOCAL/SHA256SUMS"; }; then
    echo "WARNING: firmware download failed, using the copy from mnt-build" >&2
    cp "$FW_LOCAL"/*.bin .
  fi
  sha256sum --check --strict "$FW_LOCAL/SHA256SUMS"
  install -Dm644 -t /usr/lib/firmware/rtl_bt rtl8852bs_fw.bin rtl8852bs_config.bin
)
rm -rf "$FW_TMP" /tmp/mnt-firmware

echo "Setting root password (root)..."
echo 'root:root' | chpasswd
echo '%wheel ALL=(ALL:ALL) ALL' > /etc/sudoers.d/10-wheel
chmod 0440 /etc/sudoers.d/10-wheel

echo "Configuring network services (NetworkManager only)..."
systemctl disable systemd-networkd.service systemd-networkd.socket \
  systemd-networkd-wait-online.service systemd-resolved.service 2>/dev/null || true
systemctl enable NetworkManager.service sshd.service
rm -f /etc/resolv.conf
ln -s /run/NetworkManager/resolv.conf /etc/resolv.conf

echo "Writing extlinux example..."
cat > "$EXTLINUX_EXAMPLE" <<EOF
DEFAULT mnt
TIMEOUT 30
PROMPT 1
MENU TITLE MNT Reform

LABEL mnt
  MENU LABEL mnt-linux $KREL
  KERNEL $KERNEL_IMAGE
  INITRD $KERNEL_INITRD
  FDT $KERNEL_FDT
  APPEND root=LABEL=ROOT rootwait $BOOTARGS
EOF

echo "$KREL" > /tmp/linux-mnt-reform-bin.version

echo "Cleaning pacman package cache..."
rm -rf /var/cache/pacman/pkg/* /var/lib/pacman/sync/*
rm -f /var/lib/pacman/db.lck /tmp/mnt-kernel.env
ls -lh /boot/
