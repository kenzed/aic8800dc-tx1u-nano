#!/bin/sh
# 单发探测台 —— 这条流程救过这场调试：
#   等一次「全新上电」的卡 → 切模式 → 只探测一次 → 记录完整序列
#
# 为什么需要：AIC8800DC 只要探测失败一次就进入半死状态，之后
#   chip_id 读不出来（chip_sub_id 掉回 0 → 下错固件代次）、
#   bin upload fail: -32、can't set config #1 -110 …
# 观测到的全是上一轮的尸体。想清楚这点之前，我得出过
# 「驱动 A 和驱动 B 都不行 / A10 的 USB 有问题」两个错误结论。
#
# 用法（板上）：sh aic-probe-watch.sh /path/to/fdrv.ko [load_fw.ko]
#   然后拔卡 → 等 3 秒 → 插回；脚本抓事件并只探测一次。
LOG=/tmp/aic-probe.log; : > "$LOG"
KO="$1"; LFW="$2"
say() { echo "$@" | tee -a "$LOG"; }

find_dev() {
  # *-* 而不是 ?-? ：卡过 hub 时设备名是 1-1.2，?-? 匹配不到
  for d in /sys/bus/usb/devices/*-*; do
    [ -f "$d/idVendor" ] || continue
    vp="$(cat "$d/idVendor" 2>/dev/null):$(cat "$d/idProduct" 2>/dev/null)"
    case "$vp" in a69c:*|2357:*) echo "$d"; return ;; esac
  done
}
cur() { echo "$(cat "$1/idVendor" 2>/dev/null):$(cat "$1/idProduct" 2>/dev/null)"; }

say "════ $(date '+%F %T') 等待全新插入（最多 240 s）════"
i=0; OK=0
while [ $i -lt 240 ]; do
  D=$(find_dev)
  if [ -n "$D" ]; then
    case "$(cur "$D")" in
      *5721) OK=1; break ;;
      *) D="" ;;
    esac
  fi
  i=$((i+1)); sleep 1
done
if [ $OK -eq 0 ]; then
  say "  没等到 MSC 态（可能没有断电重插）"
  exit 1
fi
say "  抓到 MSC $(basename "$D") @ $(date +%T)，uptime $(cut -d' ' -f1 /proc/uptime)"

sleep 2
printf '%s' '{"messages":[],"devices":{"a69c:5721":{"*":{"mode":"StandardEject","msg":[]}}}}' > /tmp/aic-probe.json
usbmode -c /tmp/aic-probe.json -s >/dev/null 2>&1
i=0
while [ $i -lt 20 ]; do D=$(find_dev); case "$(cur "$D")" in *0147) break ;; esac; i=$((i+1)); sleep 1; done
say "  切换后: $(cur "$D")"
case "$(cur "$D")" in
  *0147) : ;;
  *)
    say "  切换失败"
    exit 1
    ;;
esac
sleep 2

say "════ 首次探测 ════"
for m in aic8800DC_fdrv aic_btusb aic_load_fw; do lsmod | grep -q "^$m " && rmmod "$m" 2>/dev/null; done
[ -n "$LFW" ] && insmod "$LFW" aicwf_dbg_level=127 2>&1 | sed 's/^/    /' >> "$LOG"
insmod "$KO" aicwf_dbg_level=127 2>&1 | sed 's/^/    /' >> "$LOG"
sleep 10

say "  —— 初始化序列（去掉 patch_tbl 噪声）——"
dmesg | grep -aE "LOGINFO|LOGERROR|usb_err|probe with|can't set config" \
  | grep -avE "patch_tbl:|get_userconfig_txpwr|txpwr|power_limit|Fw_version|RELEASE DATE|cmd_queue|rwnx_init_cmd|thread|deinit|rx_complete|stio" \
  | tail -26 | cut -c1-112 | sed 's/^/    /' >> "$LOG"
say "  —— 网口 ——"
iw dev | grep -E "^phy|Interface|addr" | tr -d '\t' | sed 's/^/    /' >> "$LOG"
say "════ 完成 $(date '+%T') ════"
say "  提示：若失败，请**拔插断电**后再跑，不要直接重试"
