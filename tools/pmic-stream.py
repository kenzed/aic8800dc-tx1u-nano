#!/usr/bin/env python3
"""把 AXP209 采样当成 TCP 流吐出去：主机连上来就一直发，一行一个样本。

为什么不是 UDP：这台工作站的防火墙挡外部入站 UDP（sendto 成功但包到不了）。
为什么不是写板上文件：硬断电时 /tmp 和页缓存全没了，尾部正好是最想看的几秒。
TCP 流的好处：主机侧"连接断了"这件事本身就是死机标记，恢复即是开机，
      等价于我们失去的串口，还顺带带上时间戳。
"""
import socket, sys, time

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8077
HZ = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0
D = "/sys/bus/iio/devices/iio:device0"
VS, IS_, TS = f"{D}/in_voltage0_raw", f"{D}/in_current0_raw", f"{D}/temp1_input"


def rd(p, num, den):
    try:
        with open(p) as f:
            return int(f.read().strip()) * num // den
    except Exception:
        return -1


srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("0.0.0.0", PORT))
srv.listen(4)
period = 1.0 / HZ

while True:
    c, addr = srv.accept()
    c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # 别攒包，攒了就没有时间分辨率
    c.sendall(f"M stream-up from {addr[0]}\n".encode())
    next_t = time.monotonic()
    try:
        while True:
            v = rd(VS, 17, 10)
            a = rd(IS_, 625, 1000)
            t = rd(TS, 1, 100)
            up = open("/proc/uptime").read().split()[0]
            c.sendall(f"S {v} {a} {t} {up}\n".encode())
            next_t += period
            r = next_t - time.monotonic()
            if r > 0:
                time.sleep(r)
            else:
                next_t = time.monotonic()
    except Exception:
        pass          # 主机断开：回到 accept 等下一次
    finally:
        try:
            c.close()
        except Exception:
            pass
