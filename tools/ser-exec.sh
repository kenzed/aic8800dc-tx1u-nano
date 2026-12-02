#!/bin/bash
# ser-exec — 通过串口控制台执行一条命令并取回输出（网络挂了也能用）
#   用法: sg dialout ./ser-exec.sh 'iw dev aic0 link'
# 采样器一直在往 /dev/console 写 S 行，所以要用 BEGIN/END 包夹并滤掉采样行。
DEV=${DEV:-/dev/ttyUSB0}
LOG=${LOG:-/home/user/Projects/misc/board-console.log}
CMD="$*"
TAG="SRX$$"
b=$(wc -l < "$LOG")
printf 'echo %s-BEGIN\r' "$TAG" > "$DEV"; sleep 0.5
printf '%s\r' "$CMD" > "$DEV"; sleep 4
printf 'echo %s-END\r' "$TAG" > "$DEV"; sleep 1
tail -n +$((b + 1)) "$LOG" | tr -d '\r' |
	awk -v t="$TAG" '
		index($0, t "-BEGIN") { f = 1; next }
		index($0, t "-END")   { f = 0 }
		f && !/ S [0-9]+ [0-9]+ [0-9]+ [0-9.]+$/ { print }
	'
