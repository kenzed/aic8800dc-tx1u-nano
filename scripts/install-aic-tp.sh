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
AIC_FW_DIR="/lib/firmware"
AIC_SCAN_KICK="1"
EOF
  chmod 600 /etc/aic-tp/config
  echo "   写了 /etc/aic-tp/config（SSID='${SSID:-<空，记得填>}'）"
else
  echo "   已存在，未覆盖"
fi

echo "4) 让厂商 aic8800 驱动彻底让位"
# blacklist 拦不住 kmodloader 对 /etc/modules.d/* 的显式加载；
# 而**只要包还装着**，冷插时按 modules.alias 也会自动加它。
# 所以必须真卸：apk del 后 grep modules.alias 应为空。
VEND=$(apk info 2>/dev/null | grep -E '^(kmod-aic8800|aic8800-usb-firmware)' | tr '\n' ' ')
if [ -n "$VEND" ]; then
  echo "   卸载: $VEND"
  # 先存一份它带的固件，万一跟我们的同名目录被误删
  tar czf /root/aic-fw.vendor-prev.tgz -C /lib/firmware aic8800DC 2>/dev/null
  apk del $VEND >/dev/null 2>&1
  n=$(grep -ac aic8800 /lib/modules/*/modules.alias 2>/dev/null | awk -F: '{s+=$1} END{print s+0}')
  echo "   modules.alias 里 aic8800 条目: $n（应为 0）"
  if [ ! -d /lib/firmware/aic8800DC ]; then
    echo "   ⚠ 固件目录被连带删了，从备份恢复"
    tar xzf /root/aic-fw.vendor-prev.tgz -C /lib/firmware 2>/dev/null
  fi
fi
# 重命名单作双保险
for f in /etc/modules.d/aic8800-usb /etc/modules.d/aic8800-btusb; do
  [ -f "$f" ] && mv "$f" "$f.disabled" && echo "   $f → $f.disabled"
done
mkdir -p /etc/modprobe.d
printf 'blacklist %s\n' aic_btusb aic_load_fw aic8800DC_fdrv aic8800_fdrv > /etc/modprobe.d/aic-blacklist.conf

echo "5) 把这块卡从 netifd 手里拿回来"
# 默认镜像里通常有一个**不带 path** 的 wifi-device + 一个 mode=ap 的
# wifi-iface（ImmortalWrt/OpenWrt 的 default_radio0）。netifd 会把它绑到
# 任何没被认领的 phy 上——包括我们这块卡，于是它变成 br-lan 里的一个 AP，
# 而 aic-tp 永远等不到自己的网口（症状：“150s 内没建出网口”，而且时好时坏）。
AICPHY=""
for p in /sys/class/ieee80211/phy*; do
  [ -d "$p" ] || continue
  case "$(readlink -f "$p/device" 2>/dev/null)" in
    *1c14000*|*/1-1|*/1-1:1.*) AICPHY=$(basename "$p");;
  esac
done
if [ -n "$AICPHY" ]; then
  P=$(readlink -f "/sys/class/ieee80211/$AICPHY/device" | sed 's|^/sys/devices/||')
  AUI=$(echo "$P" | sed 's|.*/\(usb[0-9]/.*\)|\1|')
  SEC=""
  for s in $(uci -q show wireless | grep -a '=wifi-device' | cut -d. -f2); do
    case "$(uci -q get wireless.$s.path 2>/dev/null)" in *"$AUI"*) SEC=$s; break;; esac
  done
  [ -z "$SEC" ] && { SEC=aicradio; uci -q set wireless.$SEC=wifi-device
    uci -q set wireless.$SEC.type=mac80211
    uci -q set wireless.$SEC.band=2g
    uci -q set wireless.$SEC.path="$P"; }
  echo "   phy=$AICPHY  path=$P  uci radio=${SEC:-新建}"
  for i in $(uci -q show wireless | grep -a "device='$SEC'" | cut -d. -f2); do
    echo "   删除挂在该 radio 上的接口: $i ($(uci -q get wireless.$i.mode))"
    uci -q delete wireless.$i
  done
  uci -q set wireless.$SEC.disabled=1; uci -q commit wireless
  echo "   已置 disabled=1；wifi reload 后生效"
else
  echo "   没插卡，跳过。插卡后请确认："
  echo "     uci show wireless | grep -E \"path=|mode='ap'\""
  echo "   若本卡的 radio 上挂着 AP，就 uci set wireless.<radio>.disabled=1 并删那个接口"
fi

echo "6) 固件目录（不需要 /vendor 软链）"
# 驱动读 $AIC_FW_DIR/aic8800DC/，路径由 aic_load_fw 的 aic_fw_path 模块参数决定；
# 只有预编译、不带该参数的驱动才需要 /vendor/etc/firmware 软链兼容。
if [ -d /lib/firmware/aic8800DC ]; then
  echo "   已有 /lib/firmware/aic8800DC（$(ls /lib/firmware/aic8800DC | wc -l) 个文件）"
else
  echo "   ⚠ 缺 /lib/firmware/aic8800DC —— 先跑 scripts/fetch-firmware.sh"
fi

echo "7) 自启"
/etc/init.d/aic-tp enable
echo "   已 enable（S98/K10）"

echo "8) aic0 上的管理入口（可选；AIC_SKIP_MGMT_FW=1 跳过）"
# aic0 不是 netifd 接口 → 不属于任何 fw4 zone（nft 的 input 里只有 br-lan 与 phy0-sta0
# 两条 jump）→ input 落到全局默认 firewall.@defaults[0].input='REJECT'，于是
# dropbear(0.0.0.0:22) 与 uhttpd(0.0.0.0:443) 虽然在所有接口上监听，从 aic0 一侧却完全不可达（连 ICMP 也是）。
# fw4 要三个条件才会执行 /etc/firewall.user：存在 config include、
# option type 'script'、option fw4_compatible '1'。缺任一个就静默忽略（只留一句 [!]）。
if [ "${AIC_SKIP_MGMT_FW:-0}" = "1" ]; then
  echo "   跳过（aic0 只走数据面）"
else
  if [ -f "$SRC/../etc/firewall.user" ]; then
    cp -f "$SRC/../etc/firewall.user" /etc/firewall.user
    chmod +x /etc/firewall.user
    echo "   写了 /etc/firewall.user"
  elif [ -f /etc/firewall.user ]; then
    echo "   仓库里的 etc/firewall.user 不在，沿用板上现有"
  else
    echo "   ⚠ 缺 etc/firewall.user，跳过"
  fi
  if ! uci show firewall 2>/dev/null | grep -q "firewall.user"; then
    uci -q add firewall include >/dev/null
    uci -q set firewall.@include[-1].path='/etc/firewall.user'
    uci -q set firewall.@include[-1].type='script'
    uci -q set firewall.@include[-1].fw4_compatible='1'
    uci -q commit firewall
    echo "   加了 config include（type=script, fw4_compatible=1）"
  else
    echo "   include 段已存在，不重复添加"
  fi
  /etc/init.d/firewall restart >/dev/null 2>&1 || true
  n=$(nft list chain inet fw4 input 2>/dev/null | grep -c 'aic-tp: aic0 mgmt' || true)
  echo "   规则数=$n（应为 2：22 与 443；重复 reload 不应增长）"
fi

echo
echo "完成。检查：/etc/init.d/aic-tp start ; tail -f /tmp/aic-tp.log"
echo "回滚：/etc/init.d/aic-tp disable && rm -f /etc/init.d/aic-tp /usr/sbin/aic-tp-up \\"
echo "        /etc/hotplug.d/usb/25-aic-tp /etc/modprobe.d/aic-blacklist.conf /vendor/etc/firmware"
echo "      rm -rf /usr/share/aic-tp /usr/lib/aic-tp /etc/aic-tp"
echo "      uci show firewall | grep -a include   # 删掉那个 config include 后 restart firewall"
echo "      mv /etc/modules.d/aic8800-usb.disabled /etc/modules.d/aic8800-usb 2>/dev/null; \\"
echo "      mv /etc/modules.d/aic8800-btusb.disabled /etc/modules.d/aic8800-btusb 2>/dev/null; reboot"
