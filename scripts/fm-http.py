#!/usr/bin/env python3
"""fm-http.py — 在板子上把 rtl_fm 的宽带 FM 解调结果以 chunked WAV 发布出去。

为什么不在板子上转 MP3：转码要吃 CPU，而这个板子的瓶颈是供电不是 CPU；
裸 PCM（48k mono 16bit = 768 kbps）对 WiFi 是小意思，Cast 也支持 audio/wav。

不依赖任何第三方库。同一时刻只允许一路（SDR 设备不能被两个进程占用），
第二路会拿到 503。/health 不启动 SDR，可安全轮询。

生产者带看门狗：hub 树掉电重枚举后，SDR 会变成一个新的设备节点，而
rtl_fm 还抱着那个已删除的 fd（实测：`/dev/bus/usb/002/030 (deleted)`），
它会**静默地不产数据且不退**。所以不能靠“读不到就退出”，必须：
  ① select 超时发现 N 秒无样本 → 杀掉重来（USB 正在 -71 风暴时要隔几秒再试）
  ② 重启期间**喂静音**，HTTP 流永不断流 → 音箱不会因为缓冲耗干而卡在 BUFFERING
实测效果：把一次“永久卡死”变成 1–2 s 的掉音。
"""
import os
import queue
import select
import signal
import socketserver
import struct
import subprocess
import sys
import threading
import time

FREQ = sys.argv[1] if len(sys.argv) > 1 else '101.7M'
GAIN = sys.argv[2] if len(sys.argv) > 2 else '32'
PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 8080
# FMT=mp3 时在板子上转 128 kbps CBR MP3（768 kbps 裸 PCM → 16 kbps? 不，128 kbps，字节数降 6 倍）。
# 为什么非要转：音箱在 2.4 GHz 上要 beacon 间隙休眠，TCP 会一阵一阵；裸 PCM 每秒要 96000 B，
# 缓冲撑不过一个睡眠周期 → 反复 PLAYING/BUFFERING（实测 currentTime 40 s 只走 11 s）。
# 降码率不是为省带宽，是为让缓冲能跨过睡眠间隙；Cast 对 audio/mpeg 的直播支持也远好于
# “无限长 chunked WAV”（后者是 progressive file，缓冲一耗干就停在 BUFFERING 不自恢）。
FMT = (sys.argv[4] if len(sys.argv) > 4 else 'wav').lower()
KBP = sys.argv[5] if len(sys.argv) > 5 else '128'
# 单路流最长多少秒。之前这里写死 1800（注释还写着“1 小时”），结果每次到 30 分钟
# 就主动关流，音箱看到 EOF 停在 BUFFERING 不自恢——是自己把自己“断开”的。
# 健康度已经由看门狗（无数据→重启）、写超时（客户端停读）和静音填充盖住了，
# 不需要靠时间副本来探死，所以默认拉到 12 小时。
MAXSEC = int(os.environ.get('FM_MAXSEC', '43200'))
SR = 48000
STALL = 2.0          # 多久没样本就算生产者抱死
MAX_SILENCE = 30.0   # 最多用静音顶多久，超了说明真没救了，主动收工
LOCK = threading.Lock()
STATS = {'bytes': 0, 'sil': 0, 'clients': 0, 'restarts': 0, 'started': 0.0}
# “只允许一路”本身会变成死锁源：音箱卡在 BUFFERING 时那条旧连接会一直持锁，
# 新 LOAD 拉 URL 拿到 503 → 媒体加载失败 → 永久 IDLE。所以采取“后来者接管”。
CUR = {'stop': None}


def rtl_fm():
    # 参数是在 99.8 MHz（弱台）上扫出来的，A 计权噪声/节目比基线好 14.5 dB：
    #   -s 170k   wbfm 预设的采样率，配合 -F 4 抽取滤波器阻带才够
    #   -F 4      low-leakage downsample filter。wbfm 预设是 `-A fast` 重采样，
    #             阻带很差，会把 23–53 kHz 的立体声 DSB **混叠进可听带**，
    #             这是原先“杂音”的主因（实测 A 计权 −2.4 dB → −16.9 dB）
    #   -E dc     隔直。注意 wbfm 已隐含 -E deemp（去加重），不要再加一层
    #   -A short  atan2 近似：short 比 fast 准，比 std 省 CPU（实测 21% vs 41%）
    # 增益给可配：弱台（−17 dB）用 32–38，强台应调低，否则调谐器会过载
    return subprocess.Popen(
        ['rtl_fm', '-f', FREQ, '-M', 'wbfm', '-s', '170k', '-r', str(SR),
         '-g', GAIN, '-F', '4', '-E', 'dc', '-A', 'short', '-'],
        stdout=subprocess.PIPE, bufsize=0,
        stderr=open('/tmp/fm-http.err', 'ab'))


def wav_header():
    # RIFF/data 长度字段填 0xFFFFFFFF：告诉解码头"这是无限流"
    return (b'RIFF' + struct.pack('<I', 0xFFFFFFFF) + b'WAVEfmt ' +
            struct.pack('<IHHIIHH', 16, 1, 1, SR, SR * 2, 2, 16) +
            b'data' + struct.pack('<I', 0xFFFFFFFF))


def stop_fm(p):
    """先 SIGTERM，没退再 SIGKILL。
    为什么不能直接 kill -9：实测硬杀 rtl_fm 后 dmesg 立即
    `usb 1-1: USB disconnect`，设备 20 s 才重新枚举——把一次正常重启
    放大成一次“掉线”。 graceful 关闭能让 dongle 自己把接口收干净。
    """
    try:
        p.terminate()
        for _ in range(6):
            if p.poll() is not None:
                return
            time.sleep(0.2)
        p.kill()
    except Exception:
        pass
    try:
        p.wait(timeout=2)
    except Exception:
        pass


# 编码器复杂度。⚠ 语义陷阱：FFmpeg 的 -compression_level 是直接传给
# lame_set_quality()，**0 = 最高质量最慢，9 = 最快质量最低**，跟直觉相反。
# 板上只有**一个核在线**（/sys/devices/system/cpu/online = 0），整条链已经
# 吃到 ~90%，所以默认取 9。独占实测（54.2 s 素材、单核）：
#   level 9 → 13 s (24%) | 6 → 16 s | 4 → 18 s | 不传（≈2）→ 20.6 s (38%)
# 128 kbps 单声道 FM 语音/音乐用 9 听感差别很小，要换音质用 LAME_LEVEL=2 重启即可
LAME_LEVEL = os.environ.get('LAME_LEVEL', '9')

ENC = ['ffmpeg', '-hide_banner', '-loglevel', 'error',
       '-f', 's16le', '-ar', str(SR), '-ac', '1', '-i', 'pipe:',
       '-c:a', 'libmp3lame', '-b:a', f'{KBP}k', '-compression_level', LAME_LEVEL,
       # 不写 Xing/ID3v2：直播流长度未知，写了反而让某些解码器去 seek
       '-write_xing', '0', '-id3v2_version', '0', '-f', 'mp3', 'pipe:1']


def make_silence():
    """静音填充用的字节。

    wav 模式就是零 PCM；mp3 模式**绝不能灌 0x00**（那不是静音，是噪声/非法帧），
    必须真编一段，得到合法帧后反复复用。
    """
    raw = b'\0' * int(SR * 2 * 0.5)
    if FMT != 'mp3':
        return raw
    try:
        r = subprocess.run(ENC, input=raw, capture_output=True, timeout=25)
        if len(r.stdout) > 200:
            return r.stdout
        print(f'lame 静音编码结果只有 {len(r.stdout)} B: {r.stderr[:120]!r}', flush=True)
    except Exception as e:
        print(f'静音编码失败({type(e).__name__})，不填静音', flush=True)
    return b''


SIL = make_silence()


class Source:
    """rtl_fm，可选再串一个 lame。

    重点：看门狗重启时必须**整条管道一起换**。如果只换 rtl_fm 而留着 lame，
    旧 lame 会卡在已关闭的 stdin 上变成孤儿（这个坑今天踩过一次，两个 rtl_fm
    抢设备导致 No supported devices found 刷屏）。
    """

    def __init__(self):
        self.p1 = rtl_fm()
        self.p2 = None
        if FMT == 'mp3':
            self.p2 = subprocess.Popen(ENC,
                                       stdin=self.p1.stdout, stdout=subprocess.PIPE, bufsize=0,
                                       stderr=open('/tmp/fm-enc.err', 'ab'))
            # 关掉父进程手里这份，管道才能在 p2 退出后真正 EOF
            self.p1.stdout.close()
            self.out = self.p2.stdout
        else:
            self.out = self.p1.stdout

    def stop(self):
        # 先杀上游 rtl_fm（断流）再杀 lame， lame 收到 EOF 会自己收干净
        for p in (self.p1, self.p2):
            if p is not None:
                stop_fm(p)


def reap_strays():
    """清掉抱着设备不放的残留管道进程。

    为什么需要：实测过一次“生产者放弃”后仍有 rtl_fm 活着，之后任何尝试都是
    `usb_claim_interface error -6`，谁都起不来，只能到控制器 unbind/rebind。
    为什么不用 pkill -f：子串匹配会误伤（本环境里父 shell 的 cmdline 包含命令全文）。
    这里只按 /proc/<pid>/cmdline 的 argv[0] basename 精确匹配：
      rtl_fm —— 只我们这条链用，直接清；
      ffmpeg —— 通用名字，只清 ppid==1 的孤儿（本服务的子进程 ppid 是自己）。
    """
    me, parent = os.getpid(), os.getppid()
    n = 0
    for d in os.listdir('/proc'):
        if not d.isdigit():
            continue
        pid = int(d)
        if pid in (me, parent):
            continue
        try:
            raw = open(f'/proc/{d}/cmdline', 'rb').read().split(b'\0')
            if not raw or not raw[0]:
                continue
            base = os.path.basename(raw[0].decode('utf-8', 'replace'))
            ppid = -1
            for ln in open(f'/proc/{d}/status', errors='replace'):
                if ln.startswith('PPid:'):
                    ppid = int(ln.split()[1])
                    break
        except (OSError, ValueError):
            continue
        if base == 'rtl_fm' or (base == 'ffmpeg' and ppid == 1):
            try:
                os.kill(pid, signal.SIGKILL)
                n += 1
            except OSError:
                pass
    if n:
        STATS['reaped'] = STATS.get('reaped', 0) + n
        print(f'清理残留管道进程 {n} 个（它们会抱着 RTL2838 不放）', flush=True)


def producer(q, stop):
    """把 rtl_fm 的样本送进队列；抱死就换进程，空档用静音顶住。"""
    reap_strays()          # 起管道前先确保设备没人抱着
    src = Source()
    last = time.time()
    try:
        while not stop.is_set():
            r, _, _ = select.select([src.out], [], [], 1.0)
            if r:
                try:
                    # 必须是 os.read！p.stdout 是 BufferedReader，read(4096) 会阻塞到
                    # 凑满 4096 才返回：rtl_fm 一旦停写，线程就卡在 read 里，
                    # select 的 1 s 超时和下面的看门狗全部失效（实测：流停 24 s
                    # 而 restarts 不涨）。os.read 有多少返多少，select 才真正有用。
                    d = os.read(src.out.fileno(), 65536)
                except (OSError, ValueError):
                    d = b''
                if d:
                    # 必须带超时：客户端（音箱卡在 BUFFERING）停读时队列 64 格会满，
                    # 无超时 put 会让本线程永久卡在这里 → 看不见 stop、走不到 finally，
                    # 它那份 rtl_fm 就变成孤儿一直占着设备（实测过：两个 rtl_fm 共存）。
                    while not stop.is_set():
                        try:
                            q.put(d, timeout=0.5)
                            break
                        except queue.Full:
                            continue
                    if stop.is_set():
                        break
                    last = time.time()
                    continue
            elif time.time() - last < STALL:
                continue                      # 只是一下子没读满，别急着判死
            # 到这儿就是真死了：进程退出，或抱着已删除的 USB 节点静默
            src.stop()
            gap = time.time() - last
            if gap > MAX_SILENCE:
                print(f'生产者 {gap:.0s}s 无数据，放弃本级重试', flush=True)
                reap_strays()                 # 放弃时更不能留孤儿，否则下次永远起不来
                # ⚠ 这里原本只是 return —— 生产者线程一死，服务就**永久只发静音**：
                # 端口还开着、health 还回 ok、clients 还在、served 还在涨，从外面
                # 看一切正常，音箱却永远 BUFFERING。实测被自己的 keeper 打中过：
                # 连续 LOAD → 每个新连接各起一份管道 → 抢不到 tuner → 逐个放弃 →
                # restarts 一路涨到 95，而进程表里一个 rtl_fm 都没有。
                # 正解是让**进程**整体退出，交给 procd 拉一个干净实例：线程状态、
                # 管道、各种标志全部归零，比在原地抢救可靠得多。
                time.sleep(2)                 # 别变成 tight loop 白吃 CPU
                os._exit(3)
            STATS['restarts'] += 1
            print(f'生产者无数据 {gap:.1f}s，重启管道，先用静音顶住', flush=True)
            d = SIL                                   # 约 0.5 s（mp3 时为合法 MP3 帧）
            STATS['sil'] += len(d)
            try:
                q.put(d, timeout=2.0)
            except queue.Full:
                pass                          # 客户端已经不读了，静音丢就丢
            stop.wait(1.0)                     # -71 风暴里重试太快只会白吃电流
            reap_strays()                      # 上一份没死透的话新 Source 永远 claim 不到
            src = Source()
    finally:
        src.stop()


class H(socketserver.StreamRequestHandler):
    def handle(self):
        # 关键：客户端悄悄断开（Chromecast 缓冲够了会停读）时，写操作必须会超时，
        # 否则 rtl_fm 会一直挂着白吃电流 —— 实测踩过一次，残留进程活了好几分钟
        self.request.settimeout(10)
        req = self.rfile.readline().decode(errors='replace').strip()
        path = req.split(' ')[1] if len(req.split(' ')) > 1 else '/'
        if path.startswith('/health'):
            body = (f'ok fmt={FMT} kb={KBP} freq={FREQ} gain={GAIN} busy={LOCK.locked()} '
                    f'served={STATS["bytes"]} silence={STATS["sil"]} '
                    f'restarts={STATS["restarts"]} clients={STATS["clients"]}\n').encode()
            self.wfile.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n'
                             b'Content-Length: %d\r\nConnection: close\r\n\r\n' % len(body) + body)
            return
        # 默认**不接管**。实测：一个顺手 `curl …/fm.mp3`（拉素材做基准）就把音箱的流抢走，
        # 新生产者又争不到设备 → 音箱冻在 BUFFERING，音频被一个监控请求杀死。
        # 监控请读 /health；真要抢流必须显式 ?takeover=1。
        if LOCK.locked():
            if 'takeover=1' not in path:
                self.wfile.write(b'HTTP/1.1 503 Service Busy (another client is being '
                                 b'served; append ?takeover=1 to steal it)\r\n'
                                 b'Connection: close\r\n\r\n')
                return
            print('新客户端带 takeover=1，通知旧流让位', flush=True)
        if CUR['stop'] is not None:
            CUR['stop'].set()
        if not LOCK.acquire(timeout=15):
            self.wfile.write(b'HTTP/1.1 503 Busy\r\nConnection: close\r\n\r\n')
            return
        q = queue.Queue(maxsize=64)
        stop = threading.Event()
        CUR['stop'] = stop
        STATS['clients'] += 1
        STATS['started'] = time.time()
        try:
            self.wfile.write(b'HTTP/1.1 200 OK\r\n'
                             b'Content-Type: ' + (b'audio/mpeg' if FMT == 'mp3' else b'audio/wav') + b'\r\n'
                             b'Cache-Control: no-store\r\n'
                             b'Transfer-Encoding: chunked\r\n'
                             b'Connection: close\r\n\r\n')
            if FMT != 'mp3':
                chunk = wav_header()
                self.wfile.write(b'%X\r\n' % len(chunk) + chunk + b'\r\n')
            self.wfile.flush()
            threading.Thread(target=producer, args=(q, stop), daemon=True).start()
            t0 = time.time()
            while not stop.is_set() and time.time() - t0 < MAXSEC:   # 见 MAXSEC 注释
                try:
                    d = q.get(timeout=1.0)
                except queue.Empty:
                    continue
                if d is None:
                    break
                STATS['bytes'] += len(d)
                # 绝不写空 chunk：chunked 编码里 `0\r\n\r\n` 就是“流结束”，
                # 之前 SIL 为空时写过一次，音箱看到的就是“0 字节内容”→ Load failed
                if not d:
                    continue
                self.wfile.write(b'%X\r\n' % len(d) + d + b'\r\n')
                if STATS['bytes'] % 65536 < len(d):
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError) as e:
            print(f'客户端结束: {type(e).__name__}', flush=True)
        except Exception as e:
            print(f'stream error: {type(e).__name__}: {e}', flush=True)
        finally:
            stop.set()
            if CUR['stop'] is stop:
                CUR['stop'] = None
            STATS['clients'] -= 1
            LOCK.release()


class S(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == '__main__':
    def _bye(signum, frame):
        # 收到 TERM 时先通知生产者走 finally（stop_fm 会 graceful 关掉 rtl_fm），
        # 否则主进程退而子进程留着 → 孤儿 rtl_fm 占住设备（今天踩过）
        print('收到信号，收尾退出', flush=True)
        if CUR['stop'] is not None:
            CUR['stop'].set()
            time.sleep(1.2)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)
    print(f'fm-http: {FREQ} 增益{GAIN} → :{PORT} 格式{FMT}({KBP}kbps) 静音填充{len(SIL)}B', flush=True)
    S(('0.0.0.0', PORT), H).serve_forever()
