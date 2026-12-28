#!/bin/sh
# Install the desktop and tools. This runs this in an emulator, on the
# image it is making. The argument is "pocket" for the Pocket Reform.
set -e
model=$1
here=$(cd "$(dirname "$0")" && pwd)
sets=https://nycdn.netbsd.org/pub/NetBSD-daily/HEAD/latest/evbarm-aarch64/binary/sets
PATH=$PATH:/usr/pkg/bin:/usr/pkg/sbin
export PKG_PATH=https://cdn.netbsd.org/pub/pkgsrc/packages/NetBSD/aarch64/11.0/All

cd "$here"

echo "== X11"
ftp -V -o SHA512 $sets/SHA512
for s in xbase xetc xfont xserver; do
	ftp -V $sets/$s.tar.xz
	want=$(sed -n "s/^SHA512 ($s.tar.xz) = //p" SHA512)
	[ -n "$want" ]
	[ "$(cksum -n -a sha512 $s.tar.xz | cut -d' ' -f1)" = "$want" ]
	tar -xpzf $s.tar.xz -C /
	rm $s.tar.xz
done
if [ "$model" = pocket ]; then
	cp xorg.conf /etc/X11/xorg.conf
else
	sed -e '/Rotate/d' -e '/DisplaySize/d' xorg.conf > /etc/X11/xorg.conf
fi

echo "== Packages"
pkg_add pkgin
pkgin -y update
pkgin -y install xfce4
pkgin clean
pkgin -y install bash bash-completion coreutils vim nano git-base curl wget \
	rsync tree ripgrep fd-find fzf bat eza jq ncdu pciutils watch unzip \
	sudo htop fastfetch
pkgin clean

echo "== Settings"
cp /usr/pkg/share/examples/rc.d/dbus /etc/rc.d/
echo 'dbus=YES' >> /etc/rc.conf
mkdir -p /usr/pkg/etc/sudoers.d
echo '%wheel ALL=(ALL:ALL) ALL' > /usr/pkg/etc/sudoers.d/wheel
chmod 440 /usr/pkg/etc/sudoers.d/wheel
visudo -c
useradd -D -s /usr/pkg/bin/bash

conf=/etc/skel/.config/xfce4/xfconf/xfce-perchannel-xml
mkdir -p $conf
echo 'exec startxfce4' > /etc/skel/.xinitrc
if [ "$model" = pocket ]; then
	cat > $conf/xsettings.xml <<'END'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xsettings" version="1.0">
  <property name="Xft" type="empty">
    <property name="DPI" type="int" value="168"/>
  </property>
  <property name="Gtk" type="empty">
    <property name="CursorThemeSize" type="int" value="36"/>
  </property>
</channel>
END
	theme=Default-hdpi
	sed -E 's/(name="size" type="uint" value=)"[0-9]+"/\1"44"/' \
	    /usr/pkg/etc/xdg/xfce4/panel/default.xml > $conf/xfce4-panel.xml
else
	theme=Default
fi
cat > $conf/xfwm4.xml <<END
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfwm4" version="1.0">
  <property name="general" type="empty">
    <property name="theme" type="string" value="$theme"/>
    <property name="use_compositing" type="bool" value="false"/>
  </property>
</channel>
END

mkdir -p /usr/local/bin /usr/local/sbin
cat > /usr/local/bin/lsusb <<'END'
#!/bin/sh
exec /usr/sbin/usbdevs -v "$@"
END
cat > /usr/local/bin/ip <<'END'
#!/bin/sh
case $1 in
a|addr|address) shift; [ "$1" = show ] && shift; exec /sbin/ifconfig "${1:--a}" ;;
l|link) exec /sbin/ifconfig -a ;;
r|ro|route) exec /usr/bin/netstat -rn -f inet ;;
n|neigh) exec /usr/sbin/arp -an ;;
*) echo "This is a small stand-in. It knows: ip addr, ip link, ip route, ip neigh"; exit 1 ;;
esac
END
chmod 755 /usr/local/bin/lsusb /usr/local/bin/ip

cc -O2 -Wall -o /usr/local/sbin/cpuspeed cpuspeed.c -lprop -lutil
install -m 555 cpuspeed.rc /etc/rc.d/cpuspeed
install -m 555 rootlog.rc /etc/rc.d/rootlog
dtc -@ -q -I dts -O dtb -o /pocket-cm5.dtbo pocket-cm5.dtso
printf 'cpuspeed=YES\nrootlog=YES\n' >> /etc/rc.conf

cat >> /etc/motd <<'END'

Make a user (as root):  useradd -m -G wheel NAME && passwd NAME
Set a root password:    passwd
Start the desktop:      log in as that user and type startx

END

echo "== Clean up"
# Every card gets a copy of this system, so remove what must be unique.
rm -f /etc/ssh/ssh_host_* /var/db/entropy-file /etc/resolv.conf
rm -rf /var/db/dhcpcd/* /var/lib/dbus/machine-id /usr/pkg/var/lib/dbus/machine-id
for f in messages authlog wtmp wtmpx lastlog lastlogx; do
	[ ! -f /var/log/$f ] || : > /var/log/$f
done
cd /
rm -rf "$here"
df -h /
echo "setup is complete"
