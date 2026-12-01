#!/bin/sh
# 在**路由器上**执行：安装 aic-tp（驱动 + 脚本 + 开机自启）
#   用法: ./install-aic-tp.sh <aic8800_fdrv.ko> <aic_load_fw.ko> [SSID]
#   （.ko 由 OpenWrt SDK 编出来，或从别的机器 scp 过来）
set -e
[ "$(id -u)" = "0" ] || { echo "请用 root 运行"; exit 1; }
FDRV="$1"; LFW="$2"; SSID="$3"
SRC=$(cd "$(dirname "$0")" && pwd)
[ -f "$FDRV" ] && [ -f "$LFW" ] || { echo "用法: $0 <aic8800_fdrv.ko> <aic_load_fw.ko> [SSID]"; exit 1; }

echo "1) 驱动 → /usr/lib/aic-tp（刻意不进 /lib/modules，方便整体回滚）"
mkdir -p /usr/lib/aic-tp
cp -f "$FDRV" /usr/lib/aic-tp/aic8800_fdrv.ko
cp -f "$LFW"  /usr/lib/aic-tp/aic_load_fw.ko

echo "2) 脚本"
mkdir -p /usr/share/aic-tp /etc/hotplug.d/usb /etc/aic-tp
cp -f "$SRC/aic-tp-up"        /usr/sbin/aic-tp-up
cp -f "$SRC/dhcp-only.sh"     /usr/share/aic-tp/dhcp-only.sh
cp -f "$SRC/25-aic-tp"        /etc/hotplug.d/usb/25-aic-tp
cp -f "$SRC/aic-tp.init"      /etc/init.d/aic-tp
chmod +x /usr/sbin/aic-tp-up /usr/share/aic-tp/dhcp-only.sh \
         /etc/hotplug.d/usb/25-aic-tp /etc/init.d/aic-tp

echo "3) 配置"
if [ ! -f /etc/aic-tp/config ]; then
  cat > /etc/aic-tp/config <<EOF
AIC_SSID="${SSID:-}"
AIC_IFNAME="aic0"
AIC_KEY_SOURCE="uci"
AIC_KEY_FILE="/etc/aic-tp/psk"
AIC_DRIVER_DIR="/usr/lib/aic-tp"
AIC_SCAN_KICK="1"
EOF
  chmod 600 /etc/aic-tp/config
  echo "   写了 /etc/aic-tp/config（SSID='${SSID:-<空，记得填>}'）"
else
  echo "   已存在，未覆盖"
fi

echo "4) 让厂商 aic8800 模块不再自启"
# blacklist 拦不住 kmodloader 对 /etc/modules.d/* 的显式加载，必须改名
for f in /etc/modules.d/aic8800-usb /etc/modules.d/aic8800-btusb; do
  [ -f "$f" ] && mv "$f" "$f.disabled" && echo "   $f → $f.disabled"
done
mkdir -p /etc/modprobe.d
printf 'blacklist %s\n' aic_btusb aic_load_fw aic8800DC_fdrv aic8800_fdrv > /etc/modprobe.d/aic-blacklist.conf

echo "5) 驱动硬编码固件路径的兜底（Kiborgik 默认 /vendor/etc/firmware）"
if grep -q '/vendor/etc/firmware' /sys/module/ 2>/dev/null || \
   strings /usr/lib/aic-tp/aic8800_fdrv.ko | grep -q '^/vendor/etc/firmware$'; then
  mkdir -p /vendor/etc && ln -sfn /lib/firmware /vendor/etc/firmware
  echo "   /vendor/etc/firmware → /lib/firmware"
fi

echo "6) 自启"
/etc/init.d/aic-tp enable
echo "   已 enable（S98/K10）"

echo
echo "完成。检查：/etc/init.d/aic-tp start ; tail -f /tmp/aic-tp.log"
echo "回滚：/etc/init.d/aic-tp disable && rm -f /etc/init.d/aic-tp /usr/sbin/aic-tp-up \\"
echo "        /etc/hotplug.d/usb/25-aic-tp /etc/modprobe.d/aic-blacklist.conf /vendor/etc/firmware"
echo "      rm -rf /usr/share/aic-tp /usr/lib/aic-tp /etc/aic-tp"
echo "      mv /etc/modules.d/aic8800-usb.disabled /etc/modules.d/aic8800-usb 2>/dev/null; \\"
echo "      mv /etc/modules.d/aic8800-btusb.disabled /etc/modules.d/aic8800-btusb 2>/dev/null; reboot"
