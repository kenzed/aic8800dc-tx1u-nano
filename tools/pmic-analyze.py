#!/usr/bin/env python3
"""从主机侧串口日志里，按 MARK 阶段统计 PMIC 电压/电流。
用串口而不是板上文件：硬断电后 f2fs 回滚会把 /root/pmic.log 吃掉。
用法: python3 pmic-analyze.py [board-console.log] [起始时间 "YYYY-MM-DD HH:MM:SS"]
"""
import re, sys, collections

path = sys.argv[1] if len(sys.argv) > 1 else "board-console.log"
since = sys.argv[2] if len(sys.argv) > 2 else None

mk = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) M (.+)$")
sm = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) S (\d+) (\d+) (\d+) ([\d.]+)$")
boot = re.compile(r"PMICMON up|U-Boot SPL|Linux version")

phase = "?"
rows = collections.defaultdict(list)
events = []
order = []

for line in open(path, encoding="utf-8", errors="replace"):
    line = line.rstrip("\r\n")
    if since and re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", line) and line[:19] < since:
        continue
    m = mk.match(line)
    if m:
        phase = m.group(2).strip()
        if phase not in order:
            order.append(phase)
        events.append((m.group(1), "MARK " + phase))
        continue
    m = sm.match(line)
    if m:
        rows[phase].append((int(m.group(2)), int(m.group(3))))
        continue
    if boot.search(line):
        events.append((line[:19], "BOOT? " + line[20:70].strip()))

print(f"{'阶段':<14}{'样本':>6}{'最低mV':>9}{'平均mV':>9}{'最高mV':>9}{'最大mA':>8}{'最低时的mA':>11}")
for ph in order:
    v = rows.get(ph) or []
    if not v:
        print(f"{ph:<14}{0:>6}")
        continue
    mv = [x[0] for x in v]
    ma = [x[1] for x in v]
    i = mv.index(min(mv))
    print(f"{ph:<14}{len(v):>6}{min(mv):>9}{sum(mv)//len(mv):>9}{max(mv):>9}{max(ma):>8}{ma[i]:>11}")

print("\n事件：")
for t, e in events:
    print(f"  {t}  {e}")

# 采样断流 = 板子断电/死掉的最硬证据
allsamples = [(t, int(m.group(2))) for t, m in
              ((l[:19], sm.match(l.rstrip("\r\n"))) for l in open(path, encoding="utf-8", errors="replace"))
              if m and (not since or t >= since)]
from datetime import datetime
prev = None
for t, v in allsamples:
    ts = datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
    if prev and (ts - prev[0]).total_seconds() > 8:
        print(f"\n⚠ 采样断流 {(ts-prev[0]).total_seconds():.0f} s：{prev[0]}（最后 {prev[1]}mV）→ {ts}")
    prev = (ts, v)
