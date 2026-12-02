#!/bin/sh
# migrate-to-uplink.sh —— 把 aic0 从"第二张网卡"切成"唯一上联"
#
# 会做四件事：
#   1) 把 /tmp 下暂存的 4 个新脚本落位（install-aic-tp.sh 也可以，但这个专门给"中途换角色"用）
#   2) 打开 AIC_UPLINK=1
#   3) 清掉与"另一个上联"绑定的历史配置：lan 的静态 gateway/dns、RTL 的 radio 与 wifi-iface
#   4) 重跑 aic-tp-up 装默认路由/DNS，重启防火墙装 NAT/转发，然后自检
#
# 为什么必须清 lan.dns：resolv.conf.auto 只能有一个主人。留着 lan 的静态 dns，
# netifd 一有事件就会把我们写的上游覆盖掉（表现是"过一会儿 DNS 又坏了"）。
# 为什么必须清 lan.gateway：lan 的静态网关也是默认路由，metric 0，会一脚踢掉 aic0 的。
set -e

echo "════ 1) 脚本落位 ════"
for pair in /tmp/dhcp-only.sh:/usr/share/aic-tp/dhcp-only.sh \
	/tmp/aic-tp-up:/usr/sbin/aic-tp-up \
	/tmp/firewall.user:/etc/firewall.user \
	/tmp/26-txlimit:/etc/hotplug.d/net/26-txlimit; do
	src=${pair%%:*}
	dst=${pair##*:}
	if [ ! -f "$src" ]; then
		echo "  跳过（没有 $src）"
		continue
	fi
	cp "$src" "$dst"
	chmod 755 "$dst"
	echo "  $dst ← $(md5sum "$src" | cut -c1-8)"
done

echo "════ 2) 打开 uplink ════"
if ! grep -q '^AIC_UPLINK' /etc/aic-tp/config; then
	printf '\n# AIC 是唯一上联（别的无线网卡已拔除）\nAIC_UPLINK="1"\nAIC_METRIC="100"\n' \
		>>/etc/aic-tp/config
fi
grep -E '^(AIC_UPLINK|AIC_METRIC)' /etc/aic-tp/config | sed 's/^/  /'

echo "════ 3) 清历史配置 ════"
uci -q delete network.lan.gateway && echo "  删 network.lan.gateway"
uci -q delete network.lan.dns && echo "  删 network.lan.dns"
uci -q delete wireless.rtl_sta && echo "  删 wireless.rtl_sta"
uci -q delete wireless.radio1 && echo "  删 wireless.radio1"
uci commit network
uci commit wireless
echo "  committed"

echo "════ 4) 重跑 aic-tp-up ════"
/usr/sbin/aic-tp-up || true
tail -8 /root/aic-tp.log 2>/dev/null | sed 's/^/  /'

echo "════ 5) 防火墙 ════"
/etc/init.d/firewall restart >/dev/null 2>&1
sleep 2
echo "  forward 里的 uplink 规则: $(nft list chain inet fw4 forward 2>/dev/null | grep -ac 'aic-tp: aic0 uplink')"
echo "  srcnat  里的 uplink 规则: $(nft list chain inet fw4 srcnat 2>/dev/null | grep -ac 'aic-tp: aic0 uplink')"
echo "  input   里的 mgmt  规则: $(nft list chain inet fw4 input 2>/dev/null | grep -ac 'aic-tp: aic0 mgmt')"

echo "════ 6) 自检 ════"
echo "  默认路由: $(ip route show default | head -1)"
echo "  DNS 上游: $(tr '\n' ' ' </tmp/resolv.conf.d/resolv.conf.auto 2>/dev/null)"
ping -c 2 -W 3 114.114.114.114 2>&1 | tail -1 | sed 's/^/  外网 IP: /'
nslookup openwrt.org 2>&1 | grep -a "^Address" | head -2 | sed 's/^/  DNS 解析: /'
exit 0
