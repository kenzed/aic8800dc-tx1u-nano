#!/usr/bin/env python3
"""mdns-cast.py — 不依赖任何库，直接组一个 mDNS 查询找局域网里的 Cast 设备。

为什么不用 ping 猜地址：Google 音箱的 DHCP 地址会变，而且它在睡眠时可能不回 ICMP。
mDNS 查询 _googlecast._tcp.local 会拿到**当前**地址 + TXT 里的型号名（md=、fn=）。
"""
import socket, struct, sys, time

MCAST = '224.0.0.251'
PORT = 5353
NAME = b'\x0b_googlecast\x04_tcp\x05local'


def build_query():
    hdr = struct.pack('>HHHHHH', 0x0000, 0, 1, 0, 0, 0)   # id=0, QDCOUNT=1
    q = NAME + struct.pack('>HH', 12, 1)                  # PTR, IN
    return hdr + q


def parse_name(data, off):
    """解析 DNS 名（含压缩指针）"""
    labels, jumped, end = [], False, off
    steps = 0
    while steps < 30:
        steps += 1
        if off >= len(data):
            break
        ln = data[off]
        if ln == 0:
            off += 1
            if not jumped:
                end = off
            break
        if ln & 0xC0 == 0xC0:
            ptr = struct.unpack('>H', data[off:off + 2])[0] & 0x3FFF
            if not jumped:
                end = off + 2
            off = ptr
            jumped = True
            continue
        labels.append(data[off + 1:off + 1 + ln].decode('utf-8', 'replace'))
        off += 1 + ln
    return '.'.join(labels), (end or off)


def main(wait=4.0):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('', PORT))
    grp = socket.inet_aton(MCAST)
    try:                                   # 多网卡时指定出口，否则组播可能发不到 WiFi
        s.bind((('0.0.0.0', PORT)))
    except OSError:
        pass
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, grp + socket.inet_aton('0.0.0.0'))
    s.settimeout(0.5)
    q = build_query()
    t0 = time.time()
    found = {}
    while time.time() - t0 < wait:
        s.sendto(q, (MCAST, PORT))
        try:
            data, addr = s.recvfrom(9000)
        except socket.timeout:
            continue
        if len(data) < 12:
            continue
        ancount = struct.unpack('>H', data[6:8])[0]
        off = 12
        _, off = parse_name(data, off)     # question
        off += 4
        txt = {}
        ip = None
        for _ in range(ancount):
            try:
                name, off = parse_name(data, off)
                rtype, rclass, ttl, rdlen = struct.unpack('>HHIH', data[off:off + 10])
                off += 10
                rd = data[off:off + rdlen]
                if rtype == 1 and len(rd) == 4:
                    ip = socket.inet_ntoa(rd)
                elif rtype == 16:
                    p = 0
                    while p < len(rd):
                        l = rd[p]
                        kv = rd[p + 1:p + 1 + l].decode('utf-8', 'replace')
                        if '=' in kv:
                            k, v = kv.split('=', 1)
                            txt[k] = v
                        p += 1 + l
                off += rdlen
            except Exception:
                break
        key = ip or addr[0]
        if txt or ip:
            e = found.setdefault(key, {'txt': {}, 'src': addr[0]})
            e['txt'].update(txt)
            if ip:
                e['ip'] = ip

    if not found:
        print('  4 秒内没有任何 Cast 设备应答。可能：音箱在别的 SSID/网段、或路由器开了 mDNS 隔离')
        return 1
    print(f'  发现 {len(found)} 台应答：')
    for k, e in found.items():
        t = e['txt']
        print(f"    IP {e.get('ip', '?'):<16} 型号={t.get('md', '?'):<22} 名称={t.get('fn', '?')}"
              f"  id={t.get('id', '')[:16]}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
