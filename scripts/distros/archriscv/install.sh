#!/usr/bin/env bash
# Runs inside the archriscv rootfs (qemu-riscv64 chroot on non-riscv hosts).
set -euo pipefail

# shellcheck source=/dev/null
. /tmp/mnt-kernel.env
: "${KREL:?}" "${DTB:?}"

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
echo "Installing essential packages..."
pacman_retry "${PACMAN[@]}" -S --needed --noconfirm base dracut networkmanager sudo openssh wireless-regdb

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

[[ -f "/usr/lib/modules/$KREL/modules.order" ]] || { echo "kernel modules for $KREL missing" >&2; exit 1; }
echo "Running depmod for $KREL..."
depmod -a "$KREL"

echo "Building initramfs for $KREL..."
dracut --force --no-hostonly --kver "$KREL" "/boot/initramfs-$KREL.img"
[[ -s "/boot/initramfs-$KREL.img" ]] || { echo "dracut produced no initramfs" >&2; exit 1; }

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
  KERNEL /Image-$KREL
  INITRD /initramfs-$KREL.img
  FDT /dtbs/$DTB
  APPEND root=LABEL=ROOT rootwait $BOOTARGS
EOF

echo "$KREL" > /tmp/linux-mnt-reform-bin.version

echo "Cleaning pacman package cache..."
rm -rf /var/cache/pacman/pkg/* /var/lib/pacman/sync/*
rm -f /var/lib/pacman/db.lck /tmp/mnt-kernel.env
ls -lh /boot/
