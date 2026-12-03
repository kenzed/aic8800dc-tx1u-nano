#!/usr/bin/env python3
"""castpush.py — 板上的 Cast sender：让音箱自己拉本机的 FM 流，不依赖任何主机。

为什么要自己写协议：板上没有 node，仓库里也没有 nodejs 包（apk 搜不到）。
而"发起串流"这件事必须有 sender 去做 LAUNCH + LOAD —— 音箱不会自己想起 URL。
控制面只有 JSON 往来，Python 够用，CPU 几乎为零。

线上格式取自 castv2 的 cast_channel.proto（权威定义，不是猜的）：

    CastMessage {
      1 protocol_version : varint (CASTV2_1_0 = 0)
      2 source_id        : string
      3 destination_id   : string   // 'receiver-0'，媒体通道用 app 的 transportId
      4 namespace        : string
      5 payload_type     : varint   // 0 = STRING
      6 payload_utf8     : string   // JSON
    }
    帧 = 4 字节大端长度 + protobuf        （TLS，自签证书 → 不校验）

存活判据**照搬主机 keeper 的教训**：状态名不可信，只看 currentTime 有没有推进。
把 BUFFERING 当错 → LOAD 风暴；把它当对 → 冻死的 BUFFERING 没人救。两次都错过。
"""
import json
import os
import queue
import random
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time

CAST_HOST = os.environ.get('CAST_HOST', '')            # 空 = 自动发现
CAST_MAC = os.environ.get('CAST_MAC', '30:fd:38:67:d3:52').strip().lower()
CAST_URL = os.environ.get('CAST_URL', '')              # 空 = 用本机 LAN 地址拼
PORT_HTTP = os.environ.get('CAST_HTTP_PORT', '8080')
PATH_HTTP = os.environ.get('CAST_HTTP_PATH', '/fm.mp3')
CTYPE = os.environ.get('CAST_CTYPE', 'audio/mpeg')
VOL = float(os.environ.get('CAST_VOL', '0.3'))
APP = 'CC1AD845'                                        # DefaultMediaReceiver
PORT = 8009
POLL = int(os.environ.get('CAST_POLL', '20'))           # 秒
STUCK_N = int(os.environ.get('CAST_STUCK_N', '2'))      # 连续几轮不推进算死
STUCK_MIN = 5.0                                         # 一轮里至少涨 5 s 才算活
# “从没播起来”和“播过之后冻住”必须分开处理。音箱**冷启动后**首次缓冲一段
# 直播 MP3 可以要 100 s 以上，用固定宽限判死就会变成 LOAD 循环：每次 LOAD 都把
# currentTime 归零，于是永远等不到它涨起来（实测 Mini 重启后正是如此，连打 3 次）。
# 规则：只要**从来没涨过**，就给它 START_MAX 这么久；一旦涨过（说明真播起来了），
# 再用短的卡死判据快速抢救。
START_MAX = float(os.environ.get('CAST_START_MAX', '300'))


NS_CONN = 'urn:x-cast:com.google.cast.tp.connection'
NS_RECV = 'urn:x-cast:com.google.cast.receiver'
NS_MEDIA = 'urn:x-cast:com.google.cast.media'
NS_PING = 'urn:x-cast:com.google.cast.tp.heartbeat'


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


# ───────────────────────── protobuf（手写，只用这几个字段）─────────────────────────
def vi(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _s(f, s):
    b = s.encode('utf-8')
    return bytes([(f << 3) | 2]) + vi(len(b)) + b


def _v(f, v):
    return bytes([(f << 3) | 0]) + vi(v)


def enc(source, dest, ns, payload):
    m = _v(1, 0) + _s(2, source) + _s(3, dest) + _s(4, ns) + _v(5, 0) + _s(6, payload)
    return struct.pack('>I', len(m)) + m


def dec(buf):
    """解 CastMessage。只需要 3/4/6，其余按类型跳过。"""
    out, i = {}, 0
    while i < len(buf):
        tag = buf[i]
        i += 1
        f, wt = tag >> 3, tag & 7
        if wt == 0:
            v = sh = 0
            while True:
                b = buf[i]
                i += 1
                v |= (b & 0x7F) << sh
                if not (b & 0x80):
                    break
                sh += 7
            out[f] = v
        elif wt == 2:
            ln = sh = 0
            while True:
                b = buf[i]
                i += 1
                ln |= (b & 0x7F) << sh
                if not (b & 0x80):
                    break
                sh += 7
            val = buf[i:i + ln]
            i += ln
            out[f] = val.decode('utf-8', 'replace') if f in (2, 3, 4, 6) else val
        else:
            raise ValueError('protobuf wiretype %d' % wt)
    return out


# ───────────────────────── 网络位置 ─────────────────────────
def local_ip():
    """本机在 LAN 上的地址。UDP connect 不发包，只是让内核选出口。
    URL 必须是这个地址：音箱要从 LAN 拉流，写 127.0.0.1 它拉不到。"""
    gw = None
    try:
        o = subprocess.run(['ip', '-4', '-o', 'route', 'show', 'default'],
                           capture_output=True, text=True, timeout=5).stdout
        for w in o.split():
            if w[:1].isdigit() and '.' in w:
                gw = w
                break
    except Exception:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((gw or '8.8.8.8', 1))
        return s.getsockname()[0]
    except Exception:
        return None
    finally:
        s.close()


def mac_of(ip):
    """⚠ 别写 `ip -neigh show`：BusyBox 和 iproute2 6.19 都不认对象简写，
    会静默失败 → MAC 校验把正确那台也判掉。用空格式；板上没有 arp 命令。"""
    try:
        subprocess.run(['ping', '-c', '1', '-W', '1', ip], capture_output=True, timeout=3)
    except Exception:
        pass
    try:
        o = subprocess.run(['ip', 'neigh', 'show', ip],
                           capture_output=True, text=True, timeout=5).stdout
        import re
        m = re.search(r'((?:[0-9a-f]{2}:){5}[0-9a-f]{2})', o.lower())
        return m.group(1) if m else None
    except Exception:
        return None


def probe8009(ip):
    try:
        s = socket.create_connection((ip, PORT), 0.6)
        s.close()
        return True
    except Exception:
        return False


def discover(base):
    """扫 /24 找 Cast 设备，并用 MAC 确认是同一台。
    组播 mDNS 在这个网络拿不到应答，所以扇描才是可靠原语（本机实测 2 s）。"""
    if not base:
        return None
    cands, hits = [], []
    for i in range(1, 255):
        ip = f'{base}.{i}'
        cands.append(ip)

    def one(ip):
        if probe8009(ip):
            hits.append(ip)

    # 分批发，别一次 254 个线程把板子的 fd 打满
    for i in range(0, len(cands), 64):
        ths = [threading.Thread(target=one, args=(ip,)) for ip in cands[i:i + 64]]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        if hits:
            break
    for ip in hits:
        m = mac_of(ip)
        if CAST_MAC and m != CAST_MAC:
            log(f'  候选 {ip} 的 MAC={m or "未知"} 不是目标音箱，忽略')
            continue
        return ip
    return hits[0] if hits and not CAST_MAC else None


# ───────────────────────── sender ─────────────────────────
class Cast:
    """一条长命 Cast 连接。

    ⚠ **必须有后台读线程**：接收端的心跳 PING 随时可能来，只在轮询空里才读的话
    PING 没人回，约 30 s 后接收端单方面关掉 TLS（实测 BrokenPipeError 于 LOAD 后 30 s）。
    读线程顺手把 PING 回掉，上层只从队列取消息。
    """

    def __init__(self, host):
        ctx = ssl._create_unverified_context()
        self.s = ctx.wrap_socket(socket.create_connection((host, PORT), 8),
                                 server_hostname=host)
        self.buf = b''
        self.req = 0
        self.q = queue.Queue()
        self.alive = True
        self.rt = threading.Thread(target=self._reader, daemon=True)
        self.rt.start()

    def msg(self, dest, ns, obj):
        self.req += 1
        obj = dict(obj)
        obj.setdefault('requestId', self.req)
        try:
            self.s.sendall(enc('sender-0', dest, ns, json.dumps(obj)))
        except OSError as e:
            raise ConnectionError(f'发送失败：{e}')
        return obj['requestId']

    def _read_frame(self):
        n = struct.unpack('>I', self.buf[:4])[0]
        while len(self.buf) < 4 + n:
            d = self.s.recv(65536)
            if not d:
                raise ConnectionError('receiver closed')
            self.buf += d
        pkt, self.buf = self.buf[4:4 + n], self.buf[4 + n:]
        m = dec(pkt)
        ns = m.get(4)
        try:
            pl = json.loads(m.get(6) or '{}')
        except Exception:
            pl = {}
        if ns == NS_PING and pl.get('type') == 'PING':
            # 心跳当场回，不交给上层（交给上层就等于“想起来才回”）
            self.req += 1
            self.s.sendall(enc('sender-0', 'receiver-0', NS_PING,
                               json.dumps({'type': 'PONG'})))
        return m.get(3), ns, pl

    def _reader(self):
        while self.alive:
            try:
                while len(self.buf) < 4:
                    d = self.s.recv(4096)
                    if not d:
                        raise ConnectionError('receiver closed')
                    self.buf += d
                self.q.put(self._read_frame())
            except Exception as e:
                self.alive = False
                self.q.put(('__err__', type(e).__name__, str(e)))
                return

    def wait_reply(self, rid, ns=None, deadline=8.0):
        """从队列里等到目标回复（按时间窗，不是按条数）。

        按条数会误判：链路上杂着状态广播，想要的那条常常排在后面，
        于是报“会话无响应”→ 误杀一个本来好好的会话。"""
        end = time.time() + deadline
        while time.time() < end:
            try:
                dest, nsp, pl = self.q.get(timeout=max(0.1, end - time.time()))
            except queue.Empty:
                continue
            if dest == '__err__':
                raise ConnectionError(f'{nsp}: {pl}')
            if pl.get('requestId') == rid:
                return pl
            if ns and nsp == ns and pl.get('type') in ('MEDIA_STATUS', 'MEDIA_SESSION_STATUS'):
                return pl
        return None

    def close(self):
        self.alive = False
        try:
            self.s.close()
        except Exception:
            pass


def start_stream(host, url):
    """连上 → CONNECT → 确保 app 在跑 → LOAD → 设音量。返回 (cast, mediaSessionId)。"""
    c = Cast(host)
    c.msg('receiver-0', 'urn:x-cast:com.google.cast.tp.connection',
          {'type': 'CONNECT', 'userAgent': 'board-castpush', 'capability': 'RECEIVER'})
    time.sleep(0.4)
    # 先看 app 在不在跑；不在就 LAUNCH
    rid = c.msg('receiver-0', 'urn:x-cast:com.google.cast.receiver',
                {'type': 'GET_STATUS'})
    st = c.wait_reply(rid) or {}
    transport, sess = None, None
    for a in (st.get('status') or {}).get('applications', []) or []:
        if a.get('appId') == APP:
            transport, sess = a.get('transportId'), a.get('sessionId')
    if not transport:
        rid = c.msg('receiver-0', 'urn:x-cast:com.google.cast.receiver',
                    {'type': 'LAUNCH', 'appId': APP})
        st = c.wait_reply(rid) or {}
        for a in (st.get('status') or {}).get('applications', []) or []:
            if a.get('appId') == APP:
                transport, sess = a.get('transportId'), a.get('sessionId')
    if not transport:
        raise RuntimeError(f'LAUNCH 没拿到 transportId: {str(st)[:160]}')
    # ⚠ **媒体通道要单独 CONNECT**。Cast V2 里每个 (namespace, destination) 都是
    # 一个通道，只对 receiver-0 发过 CONNECT 就直接往 transport 发 LOAD，
    # 接收端会回 `{"type":"CLOSE"}` 然然后不办事（实测踩到）。
    c.msg(transport, NS_CONN,
          {'type': 'CONNECT', 'userAgent': 'board-castpush', 'capability': 'RECEIVER'})
    time.sleep(0.4)
    st = {}
    for attempt in (1, 2):
        rid = c.msg(transport, NS_MEDIA, {
            'type': 'LOAD',
            'media': {'contentId': url, 'contentType': CTYPE, 'streamType': 'LIVE'},
            'autoplay': True,                  # 少了这个 → playerState=IDLE、源端 0 个 SYN
            'currentTime': 0,
            'activeTrackIds': [],
            'repeatMode': 'REPEAT_OFF',
            'customCommands': ['buffered'],
        })
        st = c.wait_reply(rid) or {}
        if st.get('type') != 'LOAD_FAILED':
            break
        # 上一个会话还没彻底收尾时 LOAD 会被拒（LOAD_FAILED / itemId），等几秒再试；
        # 直接放弃会把音箱留在 IDLE 不动
        log(f'LOAD 被拒（第 {attempt} 次）：{str(st)[:120]}')
        time.sleep(4)
    if st.get('type') == 'LOAD_FAILED':
        raise RuntimeError(f'LOAD_FAILED: {str(st)[:160]}')
    msid = first_session(st).get('mediaSessionId')
    if msid is None:
        log(f'⚠ 没从 LOAD 回复里拿到 mediaSessionId：{str(st)[:200]}')
    # LOAD 不保留音量，必须显式设（主机版踩过：自动 LOAD 后音量回到 100%）
    c.msg('receiver-0', 'urn:x-cast:com.google.cast.receiver',
          {'type': 'SET_VOLUME', 'volume': {'level': VOL, 'muted': False}})
    log(f'LOAD ok transport={transport} mediaSessionId={msid} 音量={VOL:.0%} url={url}')
    return c, transport, msid


def first_session(st):
    """媒体回复的形状不统一：`MEDIA_STATUS` 的 status 是**数组**，
    `MEDIA_SESSION_STATUS` 的是对象。统一取第一个会话。"""
    s = st.get('status')
    if isinstance(s, list):
        return s[0] if s else {}
    return s or {}


def poll_media(c, transport, msid):
    obj = {'type': 'GET_STATUS'}
    if msid is not None:
        obj['mediaSessionId'] = msid
    for _ in range(2):
        # 重试要重新发请求，不能对着同一个 rid 干等
        rid = c.msg(transport, NS_MEDIA, obj)
        try:
            st = c.wait_reply(rid, ns=NS_MEDIA, deadline=7)
        except Exception:
            return None, None, msid
        if not st:
            continue
        if st.get('type') in ('INVALID_REQUEST', 'CLOSE'):
            log(f'media 通道拒了：{str(st)[:120]}')
            return None, None, msid
        s = first_session(st)
        if s.get('playerState'):
            if msid is None and s.get('mediaSessionId') is not None:
                return s.get('playerState'), s.get('currentTime'), s.get('mediaSessionId')
            return s.get('playerState'), s.get('currentTime'), msid
    return None, None, msid


def resolve_url():
    """开机时 WiFi/DHCP 常常还没起来（本服务在 S9x 阶段），所以**必须重试，不能退出**。
    之前写成 `return 1` 还自称"30 s 后重试"，等于靠 procd respawn 兜底——
    一旦 respawn 配额用完就真的没人发 LOAD 了。"""
    while True:
        if CAST_URL:
            return CAST_URL
        ip = local_ip()
        if ip:
            return f'http://{ip}:{PORT_HTTP}{PATH_HTTP}'
        log('还没有 LAN 地址（网络没起来？），15 s 后重试')
        time.sleep(15)


def main():
    url = resolve_url()
    host = CAST_HOST
    log(f'castpush 启动：url={url} 目标={"自动发现" if not host else host} '
        f'音量={VOL:.0%} 轮询={POLL}s 卡死阈值={STUCK_N} 轮')
    c, transport, msid = None, None, None
    last_ct, last_at, stuck = None, 0.0, 0
    loaded_at, ever_played = 0.0, False
    while True:
        try:
            if c is None:
                if not host:
                    base = (local_ip() or '').rsplit('.', 1)[0]
                    host = discover(base)
                    if not host:
                        log('发现失败：/24 里没有可连的 8009（音箱没上电？不同网段？）')
                        time.sleep(20)
                        continue
                    log(f'发现音箱 {host}（MAC 已核对）')
                c, transport, msid = start_stream(host, url)
                last_ct, last_at, stuck = None, time.time(), 0
                loaded_at, ever_played = time.time(), False
                continue

            now = time.time()
            state, ct, msid = poll_media(c, transport, msid)
            if state is None:
                # 媒体会话没了（音箱被抢、播完、或重启过）
                raise ConnectionError('media 会话无响应')
            adv = (ct - last_ct) if (last_ct is not None and ct is not None) else None
            dt = now - last_at
            last_ct, last_at = ct, now
            extra = ''
            if adv is not None and adv >= STUCK_MIN:
                ever_played, stuck = True, 0
            elif adv is not None:
                if ever_played:
                    stuck += 1                       # 播过之后冻住 → 快速抢救
                    extra = f'卡住 {stuck}'
                elif (now - loaded_at) > START_MAX:
                    stuck = STUCK_N                  # 从来没播起来，且超过启动上限
                    extra = f'{START_MAX:.0f}s 内从未播起来'
                else:
                    extra = f'首播等待 {now - loaded_at:.0f}/{START_MAX:.0f}s'
            else:
                extra = f'首播等待 {now - loaded_at:.0f}/{START_MAX:.0f}s'
            log(f'{state} t={ct if ct is not None else 0:.1f}s'
                + (f' (+{adv:.1f}s/{dt:.0f}s)' if adv is not None else '')
                + (f'  ← {extra}' if extra else ''))
            if stuck >= STUCK_N:
                log('判定卡死 → 重连并重新 LOAD')
                c.close()
                c = None
                host = CAST_HOST          # 重连时允许重新发现（音箱可能换了地址）
                stuck = 0
        except KeyboardInterrupt:
            break
        except Exception as e:
            log(f'链路异常 {type(e).__name__}: {e} → 重连')
            if c:
                c.close()
            c, host, stuck = None, CAST_HOST, 0
            url = resolve_url()      # 接口重连可能换了地址，URL 要跟着重算
            time.sleep(5)
        time.sleep(POLL)
    return 0


if __name__ == '__main__':
    sys.exit(main())
