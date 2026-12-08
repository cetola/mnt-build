#!/bin/sh
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

# shellcheck source=/dev/null
. /tmp/mnt-kernel.env
: "${KREL:?}" "${MNT_ARGS:?}"

echo "Upgrading base system..."
xbps-install -Syu xbps
xbps-install -yu

echo "Installing packages..."
xbps-install -y base-system dracut dbus NetworkManager \
  wireless-regdb linux-firmware linux-firmware-network \
  linux-firmware-qualcomm linux-firmware-broadcom
xbps-remove -y base-container-full

[ -f "/usr/lib/modules/$KREL/modules.order" ] || { echo "kernel modules for $KREL missing" >&2; exit 1; }
echo "Running depmod for $KREL..."
depmod -a "$KREL"
xbps-reconfigure -fa

echo "Building initramfs for $KREL..."
dracut --force --no-hostonly --kver "$KREL" /boot/initramfs
[ -s /boot/initramfs ] || { echo "dracut produced no initramfs" >&2; exit 1; }

mkdir -p /etc/modules-load.d
echo reform2_lpc > /etc/modules-load.d/reform2_lpc.conf

echo "Setting root password (root)..."
echo 'root:root' | chpasswd
echo '%wheel ALL=(ALL:ALL) ALL' > /etc/sudoers.d/10-wheel
chmod 0440 /etc/sudoers.d/10-wheel

echo "Enabling services..."
for s in dbus NetworkManager sshd; do
  ln -sfn "/etc/sv/$s" "/etc/runit/runsvdir/default/$s"
done
# image-gen.sh left a static resolv.conf for the chroot. NetworkManager writes its own.
rm -f /etc/resolv.conf

echo "Writing extlinux example..."
cat > /tmp/linux-mnt-reform-bin.extlinux.conf.example <<CONF
default mnt
prompt 1
timeout 30
menu title MNT Reform

label mnt
  menu label Void mnt-linux $KREL
  linux /Image
  initrd /initramfs
  fdt /mnt-reform.dtb
  append root=LABEL=ROOT rootwait $MNT_ARGS
CONF

echo "$KREL" > /tmp/linux-mnt-reform-bin.version

rm -rf /var/cache/xbps/*
rm -f /tmp/mnt-kernel.env
ls -lh /boot/
