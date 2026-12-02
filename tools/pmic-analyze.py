#!/usr/bin/env python3
"""按 MARK 阶段统计 PMIC 电压/电流，并找出"采样断流"（= 板子断电/复位）。

日志行格式（两种都吃）：
  2026-12-02 16:15:51 M c1 idle           ← 阶段标记
  2026-12-02 16:15:51 S 4680 210 31 123.45 ← mV, mA, 温度原始值, uptime
  2026-12-02 17:28:04.624 S ...            ← TCP 流带毫秒，同样支持

用法:
  python3 pmic-analyze.py [日志] [起始时间 "YYYY-MM-DD HH:MM:SS"]

日志来自哪里都行，但**必须是在另一台机器上落的**：板子上的文件硬断电会回滚/丢失。
"""
import re
import sys
import collections
from datetime import datetime

path = sys.argv[1] if len(sys.argv) > 1 else "pmic-net.log"
since = sys.argv[2] if len(sys.argv) > 2 else None

TS = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?:\.\d+)?"
mk = re.compile(rf"^({TS}) M (.+)$")
sm = re.compile(rf"^({TS}) S (\d+) (-?\d+) (-?\d+) ([\d.]+)$")

phase = "?"
rows = collections.defaultdict(list)
order = []
samples = []          # (datetime, mV) 用于找断流

for line in open(path, encoding="utf-8", errors="replace"):
    line = line.rstrip("\r\n")
    if since and line[:19] < since:
        continue
    m = mk.match(line)
    if m:
        phase = m.group(2).strip()
        if phase not in order:
            order.append(phase)
        continue
    m = sm.match(line)
    if m:
        ts = datetime.strptime(m.group(1)[:19], "%Y-%m-%d %H:%M:%S")
        v, a = int(m.group(2)), int(m.group(3))
        rows[phase].append((v, a))
        samples.append((ts, v))

print(f"{'阶段':<26}{'样本':>6}{'最低mV':>9}{'平均mV':>9}{'最高mV':>9}{'最大mA':>8}{'最低时的mA':>11}")
for ph in order or []:
    d = rows.get(ph) or []
    if not d:
        print(f"{ph:<26}{0:>6}")
        continue
    mv = [x[0] for x in d]
    ma = [x[1] for x in d]
    i = mv.index(min(mv))
    print(f"{ph:<26}{len(d):>6}{min(mv):>9}{sum(mv)//len(mv):>9}{max(mv):>9}{max(ma):>8}{ma[i]:>11}")

if samples:
    lo = min(samples, key=lambda x: x[1])
    hi = max(samples, key=lambda x: x[1])
    print(f"\n总样本 {len(samples)}  全程最低 {lo[1]} mV @ {lo[0]:%H:%M:%S}  最高 {hi[1]} mV")

# 断流 = 采样器停止上报，板子断电/复位的最硬证据（不受文件系统回滚影响）
prev = None
gaps = 0
for ts, v in samples:
    if prev and (ts - prev[0]).total_seconds() > 5:
        print(f"⚠ 断流 {(ts - prev[0]).total_seconds():.0f} s：{prev[0]:%H:%M:%S}"
              f"（最后 {prev[1]} mV）→ {ts:%H:%M:%S}")
        gaps += 1
    prev = (ts, v)
if not gaps:
    print("无断流 → 这段时间板子一次都没死")
