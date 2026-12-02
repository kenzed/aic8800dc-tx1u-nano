#!/usr/bin/env python3
"""实时看板：从主机串口日志读 PMIC 采样，按窗口打印最低电压，并检测死机（断流）。

窗口设计成 10 秒一行，方便人对着做动作；断流 >8 s 判定为死机，看到 PMICMON up 判定恢复。
"""
import re, sys, time, subprocess
from collections import deque
from datetime import datetime

LOG = "board-console.log"
WIN = 10.0
sm = re.compile(r"^\d{4}-\d\d-\d\d (\d\d:\d\d:\d\d) S (\d+) (\d+) ")
gap_flag = False

def tail_from(fh):
    fh.seek(0, 2)
    return fh

f = open(LOG, encoding="utf-8", errors="replace")
f.seek(0, 2)

buf = deque()
win_start = time.time()
print(f"开始监视（窗口 {WIN:.0f}s）— {datetime.now():%H:%M:%S}")
last_seen = time.time()
while True:
    line = f.readline()
    if line:
        m = sm.match(line.rstrip("\r\n"))
        if m:
            buf.append((int(m.group(2)), int(m.group(3))))
            last_seen = time.time()
            if gap_flag:
                print(f"  ↑ 板子回来了 {datetime.now():%H:%M:%S}")
                gap_flag = False
    else:
        time.sleep(0.15)
        if not gap_flag and time.time() - last_seen > 8:
            gap_flag = True
            print(f"  ⚠⚠ 断流：采样停止，板子已死 {datetime.now():%H:%M:%S}（窗口内最后 "
                  f"{'最低%d mV' % min(x[0] for x in buf) if buf else '无数据'}）")
    now = time.time()
    if now - win_start >= WIN:
        if buf:
            mv = [x[0] for x in buf]
            ma = [x[1] for x in buf]
            i = mv.index(min(mv))
            print(f"  {datetime.now():%H:%M:%S}  n={len(buf):>3}  最低={min(mv)}mV"
                  f"  平均={sum(mv)//len(mv)}mV  最高={max(mv)}mV  最大={max(ma)}mA")
        else:
            print(f"  {datetime.now():%H:%M:%S}  （无采样）")
        buf.clear()
        win_start = now
