#!/bin/sh
# 采样器 v2：目标 ~25 Hz。
#
# 两个坑，都是踩过之后写进来的：
#   1) 这份镜像**没有 usleep applet** —— 用 usleep 的循环会退化成满核空转，
#      一边测量一边给板子加压，测到的东西就不再可信。这里用 sleep + 内建 read。
#   2) 硬断电后 overlay 会被 f2fs 回滚吃掉，所以采样与 MARK **都要打到 /dev/console**
#      （主机侧串口日志是唯一不会被回滚带走的记录）。
#
# 读 IIO 一律用 `read < 文件`（内建，不 fork）：每次 fork 一个 cat 在 25 Hz 下
# 就是 100 次进程创建/秒，同样是自加负载。
# 串口行格式：S <acin_mV> <acin_mA> <pmic_temp_raw> <uptime_s>
# 单实例守卫：今天真实踩过 —— 手工起 + init 起 + 重启残留，同时跑 4~5 个采样器，
# 串口速率叠成 100 Hz、loadavg 2.5，测到的"电压/负载"全是自己的干扰。
# 用 pidfile + /proc 检查：BusyBox 的 pgrep 没有 -c，镜像里也不一定有 flock，
# 这两个都靠不住。
PIDF=/var/run/pmic-poll.pid
if [ -f "$PIDF" ]; then
	old=$(cat "$PIDF" 2>/dev/null)
	[ -n "$old" ] && [ -d "/proc/$old" ] && exit 0
fi
echo $$ > "$PIDF"

D=/sys/bus/iio/devices/iio:device0
OUT=/root/pmic.log
[ -f "$D/in_voltage0_raw" ] || { echo "缺 $D，先 insmod axp20x_adc.ko"; exit 1; }

n=0
while :; do
	read v0 < $D/in_voltage0_raw 2>/dev/null
	read c0 < $D/in_current0_raw 2>/dev/null
	read tm < $D/in_temp_raw 2>/dev/null
	read up _ < /proc/uptime
	[ -n "$v0" ] || v0=0
	[ -n "$c0" ] || c0=0
	[ -n "$tm" ] || tm=0
	echo "S $(( v0 * 17 / 10 )) $(( c0 * 625 / 1000 )) $tm $up" > /dev/console 2>/dev/null
	n=$(( n + 1 ))
	if [ $(( n % 50 )) -eq 0 ]; then
		echo "S $(( v0 * 17 / 10 )) $(( c0 * 625 / 1000 )) $tm $up" >> "$OUT"
		sync
	fi
	sleep 0.04
done
