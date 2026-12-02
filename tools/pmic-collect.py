#!/usr/bin/env python3
"""连着板子的 pmic-stream，按到达时间写日志；断线/重连都写成 MARK 行。
串口断了以后，这份日志就是我们的"串口"。"""
import socket, sys, time, datetime, urllib.parse

HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.5.226"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8077
OUT = sys.argv[3] if len(sys.argv) > 3 else "/home/user/Projects/misc/pmic-net.log"

f = open(OUT, "a", buffering=1)


def w(line):
    f.write(datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " " + line + "\n")


down = False
while True:
    try:
        s = socket.create_connection((HOST, PORT), timeout=3)
        s.settimeout(5)
        if down:
            w("M LINK-UP 流恢复了")
            down = False
        buf = b""
        while True:
            d = s.recv(4096)
            if not d:
                raise ConnectionError("对端关闭")
            for ln in (buf + d).splitlines():
                ln = ln.decode(errors="replace").strip()
                if ln.startswith("S ") or ln.startswith("M "):
                    w(ln)
            buf = b""
    except Exception as e:
        if not down:
            w(f"M LINK-DOWN {type(e).__name__}: {e}")
            down = True
        time.sleep(0.5)
        try:
            s.close()
        except Exception:
            pass
