#!/bin/sh
# udhcpc 脚本（-s 指到这里）。两种角色由 /etc/aic-tp/config 的 AIC_UPLINK 决定：
#
#   AIC_UPLINK=0（默认，历史行为）
#       只配地址，**故意不装默认路由、不写 DNS** —— aic0 当第二张网卡时不能抢主链路。
#   AIC_UPLINK=1
#       配地址 + 装默认路由（metric=$AIC_METRIC）+ 把下发的 DNS 交给 dnsmasq。
#
# 为什么直接 source 配置文件而不是靠环境变量继承：后台那个 udhcpc 是 aic-tp-up 很久以前
# fork 的，几天后续租时环境未必带得过来；续租事件也必须能正确装路由。
#
# AIC_ASSERT=1（由 aic-tp-up 在"已经连上、只是补路由"时传入）：
#   BusyBox udhcpc 启动时总会先例行广播一个 deconfig 事件，如果照字面执行就会
#   `ip addr flush` 把地址拆掉 —— 实测过，链路会瞬断。assert 模式下 deconfig 直接忽略，
#   地址已存在就不再动它。
CONF=/etc/aic-tp/config
AIC_UPLINK=0
AIC_METRIC=100
[ -f "$CONF" ] && . "$CONF" 2>/dev/null

LOGF=/tmp/aic-tp-dhcp.log
echo "$(date '+%T') $1 on $interface ip=$ip router=$router dns=$dns uplink=$AIC_UPLINK assert=${AIC_ASSERT:-0}" >>"$LOGF"

drop_uplink() {
	for g in $(ip -4 route show default dev "$interface" 2>/dev/null |
			sed -n 's|^default via \([0-9][0-9.]*\).*|\1|p'); do
		ip route del default via "$g" dev "$interface" 2>>"$LOGF"
	done
}

setup_uplink() {
	if [ -z "$router" ]; then
		echo "  ⚠ 租约没下发 router，默认路由跳过" >>"$LOGF"
	else
		# 多个 router 只能有一个 default，取第一个；replace 保证幂等
		first=$(echo "$router" | awk '{print $1}')
		ip route replace default via "$first" dev "$interface" metric "$AIC_METRIC" 2>>"$LOGF"
		echo "  默认路由 → via $first dev $interface metric $AIC_METRIC" >>"$LOGF"
	fi

	# dnsmasq 的 resolv-file 就是这个（OpenWrt: resolv-file=/tmp/resolv.conf.d/resolv.conf.auto）。
	# 注意这是 netifd 的文件：若哪天又把 aic0 交给 netifd 做 dhcp wan，请改回 AIC_UPLINK=0，
	# 否则两边会互相覆盖。目前 aic0 不在 netifd 手里，netifd 只会在 network reload 时重写它，
	# 重跑一次 aic-tp-up 即可夺回。
	if [ -n "$dns" ]; then
		mkdir -p /tmp/resolv.conf.d
		D=/tmp/resolv.conf.d/resolv.conf.auto
		: >"$D.tmp"
		for s in $dns; do echo "nameserver $s" >>"$D.tmp"; done
		[ -n "$domain" ] && echo "search $domain" >>"$D.tmp"
		mv "$D.tmp" "$D"
		p=$(pidof dnsmasq 2>/dev/null)
		[ -n "$p" ] && kill -HUP $p 2>/dev/null
		echo "  DNS → $dns（已 SIGHUP dnsmasq）" >>"$LOGF"
	else
		echo "  ⚠ 租约没下发 dns，保留现有 resolv.conf.auto" >>"$LOGF"
	fi
	return 0
}

case "$1" in
bound | renew | arping)
	[ -n "$ip" ] || exit 0
	mask=${subnet:-255.255.255.0}
	if [ "$AIC_ASSERT" = 1 ]; then
		ip addr show dev "$interface" 2>/dev/null | grep -q "inet $ip/" || {
			ip addr flush dev "$interface" 2>>"$LOGF"
			ip addr add "$ip/$mask" dev "$interface" 2>>"$LOGF"
		}
	else
		ip addr flush dev "$interface" 2>>"$LOGF"
		ip addr add "$ip/$mask" dev "$interface" 2>>"$LOGF"
	fi
	ip link set "$interface" up
	[ "$AIC_UPLINK" = 1 ] && setup_uplink
	;;
deconfig | release | fail)
	# udhcpc 启动时的 deconfig 是例行事件，不是真要拆链路
	[ "$AIC_ASSERT" = 1 ] && exit 0
	[ "$AIC_UPLINK" = 1 ] && drop_uplink
	ip addr flush dev "$interface" 2>>"$LOGF"
	;;
esac
exit 0
