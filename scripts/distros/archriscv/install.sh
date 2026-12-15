#!/usr/bin/env bash
# Runs inside the archriscv rootfs (qemu-riscv64 chroot on non-riscv hosts).
set -euo pipefail

# shellcheck source=/dev/null
. /tmp/mnt-kernel.env
: "${DTB_STEM:?}"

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
pacman_retry "${PACMAN[@]}" -S --needed --noconfirm base base-devel git cpio dracut networkmanager sudo openssh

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
  KERNEL /Image-linux-mnt-reform-rc
  INITRD /initramfs-linux-rc
  FDT /mnt-reform-rc.dtb
  APPEND root=LABEL=ROOT rootwait $BOOTARGS
EOF

echo "$KREL" > /tmp/linux-mnt-reform-bin.version

echo "Cleaning pacman package cache..."
rm -rf /var/cache/pacman/pkg/* /var/lib/pacman/sync/*
rm -f /var/lib/pacman/db.lck /tmp/mnt-kernel.env
ls -lh /boot/
