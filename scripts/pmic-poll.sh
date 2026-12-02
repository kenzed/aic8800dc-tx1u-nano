#!/bin/sh
# AXP209 PMIC 采样器：抓输入电压/电流曲线，用来判别"关机"是不是掉电。
#   通道（驱动注释：acin_v 是 in_voltage0_raw，acin_i 是 in_current0_raw）
#     ACIN 电压 1.7 mV/LSB → mv = raw*17/10
#     ACIN 电流 0.625 mA/LSB → ma = raw*625/1000
# 输出两份：
#   /root/pmic.log      —— overlay，定期 sync，能留下大部分历史
#   /dev/console        —— 瞬时掉电时唯一还来得及出去的通道，主机侧串口记录会抓到
D=/sys/bus/iio/devices/iio:device0
OUT=/root/pmic.log
[ -f "$D/in_voltage0_raw" ] || { echo "没有 $D，先 insmod axp20x_adc.ko"; exit 1; }
i=0
while :; do
	av=$(cat $D/in_voltage0_raw 2>/dev/null)
	ai=$(cat $D/in_current0_raw 2>/dev/null)
	tt=$(cut -d' ' -f1 /proc/uptime)
	ld=$(cut -d' ' -f1 /proc/loadavg)
	[ -n "$av" ] || av=0
	[ -n "$ai" ] || ai=0
	mv=$(( av * 17 / 10 ))
	ma=$(( ai * 625 / 1000 ))
	echo "P up=$tt acin=${mv}mV i=${ma}mA load=$ld" >> "$OUT"
	# 串口这份保持短，10Hz 也才不会挤占控制台
	echo "P $mv $ma $ld" > /dev/console 2>/dev/null
	i=$(( i + 1 ))
	[ $(( i % 10 )) -eq 0 ] && sync
	sleep 0.1
done
