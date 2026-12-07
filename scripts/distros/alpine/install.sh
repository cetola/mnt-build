#!/bin/sh
# Runs inside the Alpine rootfs (qemu-aarch64 chroot on non-arm hosts).
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

# shellcheck source=/dev/null
. /tmp/mnt-kernel.env
: "${KREL:?}"

echo "Installing packages..."
apk update
apk upgrade
apk add alpine-base mkinitfs eudev udev-init-scripts udev-init-scripts-openrc \
  e2fsprogs kmod sudo openssh networkmanager networkmanager-cli \
  networkmanager-tui networkmanager-wifi wpa_supplicant wireless-regdb \
  linux-firmware-arm linux-firmware-ath10k linux-firmware-ath9k_htc \
  linux-firmware-rockchip linux-firmware-amlogic linux-firmware-meson \
  linux-firmware-imx linux-firmware-rtl_nic

[ -f "/lib/modules/$KREL/modules.order" ] || { echo "kernel modules for $KREL missing" >&2; exit 1; }
echo "Running depmod for $KREL..."
depmod -a "$KREL"

# The stock features leave out the phys and other modules that NVMe and the
# internal display need on these boards.
cat > /etc/mkinitfs/features.d/mnt-reform.modules <<'LIST'
kernel/drivers/clk
kernel/drivers/gpio
kernel/drivers/pci
kernel/drivers/phy
kernel/drivers/pinctrl
kernel/drivers/pwm
kernel/drivers/soc
LIST
echo 'features="base ext4 keymap kms mmc nvme usb mnt-reform"' > /etc/mkinitfs/mkinitfs.conf

echo "Building initramfs for $KREL..."
mkinitfs -o /boot/initramfs "$KREL"
[ -s /boot/initramfs ] || { echo "mkinitfs produced no initramfs" >&2; exit 1; }

echo reform2_lpc >> /etc/modules

echo "Setting root password (root)..."
echo 'root:root' | chpasswd
echo '%wheel ALL=(ALL:ALL) ALL' > /etc/sudoers.d/10-wheel
chmod 0440 /etc/sudoers.d/10-wheel

echo "Enabling services..."
for s in devfs dmesg udev udev-trigger udev-settle; do rc-update add "$s" sysinit; done
for s in modules sysctl hostname bootmisc syslog hwclock; do rc-update add "$s" boot; done
for s in mount-ro killprocs savecache; do rc-update add "$s" shutdown; done
for s in dbus networkmanager sshd; do rc-update add "$s" default; done
# image-gen.sh left a static resolv.conf for the chroot. NetworkManager writes its own.
rm -f /etc/resolv.conf

echo "Writing extlinux example..."
cat > /tmp/linux-mnt-reform-bin.extlinux.conf.example <<CONF
default mnt
prompt 1
timeout 30
menu title MNT Reform

label mnt
  menu label Alpine mnt-linux $KREL
  linux /Image
  initrd /initramfs
  fdt /mnt-reform.dtb
  append ro root=LABEL=ROOT rootwait rootfstype=ext4 modules=ext4 no_console_suspend cryptomgr.notests \${bootargs} console=tty1
CONF

echo "$KREL" > /tmp/linux-mnt-reform-bin.version

rm -rf /var/cache/apk/*
rm -f /tmp/mnt-kernel.env
ls -lh /boot/
