#!/bin/sh
# udhcpc 脚本：只配地址。**故意不装默认路由、不写 DNS** ——
# aic0 是第二张网卡，不能把主链路抢走。
LOGF=/tmp/aic-tp-dhcp.log
echo "$(date '+%T') $1 on $interface ip=$ip subnet=$subnet" >> "$LOGF"
case "$1" in
  bound|renew|arping)
    [ -n "$ip" ] || exit 0
    ip addr flush dev "$interface" 2>/dev/null
    ip addr add "$ip/${subnet:-255.255.255.0}" dev "$interface" 2>>"$LOGF"
    ip link set "$interface" up
    ;;
  deconfig|release|fail)
    ip addr flush dev "$interface" 2>/dev/null
    ;;
esac
exit 0
