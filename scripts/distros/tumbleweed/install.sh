#!/usr/bin/env bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

# shellcheck source=/dev/null
. /tmp/mnt-kernel.env
: "${KREL:?}" "${MNT_ARGS:?}"

echo "Removing the openSUSE kernel and the first-boot wizard..."
# --noscripts because its /boot files are already gone.
rpm -e --noscripts kernel-default
rpm -e jeos-firstboot
zypper --non-interactive addlock kernel-default

echo "Installing packages..."
zypper --non-interactive refresh
zypper --non-interactive install NetworkManager-tui wireless-regdb

[[ -f "/usr/lib/modules/$KREL/modules.order" ]] || { echo "kernel modules for $KREL missing" >&2; exit 1; }
echo "Running depmod for $KREL..."
depmod -a "$KREL"

echo "Building initramfs for $KREL..."
dracut --force --no-hostonly --kver "$KREL" /boot/initramfs
[[ -s /boot/initramfs ]] || { echo "dracut produced no initramfs" >&2; exit 1; }

mkdir -p /etc/modules-load.d
echo reform2_lpc > /etc/modules-load.d/reform2_lpc.conf

# Stops first-boot prompts.
echo 'LANG=C.UTF-8' > /etc/locale.conf
echo 'KEYMAP=us' > /etc/vconsole.conf
ln -sfn ../usr/share/zoneinfo/UTC /etc/localtime

echo "Setting root password (root)..."
echo 'root:root' | chpasswd
getent group wheel >/dev/null || groupadd -r wheel
echo '%wheel ALL=(ALL:ALL) ALL' > /etc/sudoers.d/10-wheel
chmod 0440 /etc/sudoers.d/10-wheel

echo "Enabling services..."
systemctl enable NetworkManager.service sshd.service
# image-gen.sh left a static resolv.conf for the chroot. NetworkManager writes its own.
rm -f /etc/resolv.conf

echo "Writing extlinux example..."
cat > /tmp/linux-mnt-reform-bin.extlinux.conf.example <<CONF
default mnt
prompt 1
timeout 30
menu title MNT Reform

label mnt
  menu label Tumbleweed mnt-linux $KREL
  linux /Image
  initrd /initramfs
  fdt /mnt-reform.dtb
  append root=LABEL=ROOT rootwait $MNT_ARGS
CONF

echo "$KREL" > /tmp/linux-mnt-reform-bin.version

zypper clean --all
rm -f /tmp/mnt-kernel.env
ls -lh /boot/
