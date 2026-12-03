# FM 直播链路：RTL-SDR → MP3 → Google Home

把 RTL2832U 收到的一段调频广播，在板子上解调、编码，用 Chromecast 推到 Google Home Mini。
链路能跑只是及格线，这篇记的是**让它稳住的那一半**——全是实测和踩坑。

## 链路拓扑（实测，非示意）

```
FM 电波
  └─① RTL2838UHIDIR (0bda:2838)   R820T + RTL2832U，USB HS，bMaxPower 500mA
       └─② EHCI 1c14000.usb → usb1/1-1
            └─③ 板上管道：rtl_fm → ffmpeg(libmp3lame 128k) → fm-http.py :8080 (chunked)
                 └─④ USB WiFi 上联 phy*-sta0（本平台 RTL8188EU 0bda:8176，在 1c1c000.usb/usb4）
                      └─⑤ AP（STA↔STA 桥转发，板子和音箱都挂在它下面）
                           └─⑥ Google Home Mini：HTTP 拉流播放
旁路：板子 pmic-stream.py :8077 ── TCP ──→ 主机 pmic-collect.py（20 Hz 遥测）
旁路：主机 ── Cast :8009 ──→ 音箱（只有控制，**音频不经主机**）
```

监控只读 `GET /health`。**不要顺手 `curl …/fm.mp3`**——见下面"接管"那条。

## 为什么必须转 MP3（不是为了省带宽）

裸 PCM 是 48 kHz × 16 bit = **768 kbps**。Home Mini 在 2.4 GHz 上按 beacon 间歇休眠，
TCP 本身就一阵一阵；768 kbps 时接收缓冲撑不过一个睡眠周期，于是播放器反复
`PLAYING ↔ BUFFERING`，实测 **40 秒墙钟里 `currentTime` 只走 11 秒**。

用排除法定位的，当时的证据：

| 假设 | 证据 | 结论 |
|---|---|---|
| 丢包 | `tx retries: 0`、`tx failed: 0`、主机→音箱 `mdev 5.6 ms` 0% 丢包 | 否 |
| CPU | 当时 77% idle | 否 |
| SDR 掉线 | `silence=0 restarts=0`，无 USB 事件 | 否 |
| 供电 | 同窗口电压 min 5.08 V | 否 |
| **码率 × 射频休眠** | 降到 128 kbps 后 60 s 内 **零次 BUFFERING**，`currentTime` 与墙钟 1:1 | **是** |

> 降码率的真正作用是让缓冲能跨过射频睡眠间隙，不是"省流量"。

## `-compression_level` 的语义陷阱

FFmpeg 的这个参数**直接传给 `lame_set_quality()`**，所以 **0 = 最高音质最慢，9 = 最快音质最低**，
和字面直觉相反。想省 CPU 要的是 **9**，不是 0。

独占实测（54.2 s 真实节目素材，板上单核）：

| `-compression_level` | 编码耗时 | 单核占用 |
|---|---|---|
| 9（本仓库默认） | 13 s | ~24% |
| 6 | 16 s | ~29% |
| 4 | 18 s | ~33% |
| 不传（≈2） | 20.6 s | ~38% |

**这块板只有一个核在线**：`cat /sys/devices/system/cpu/online` → `0`。所以整条链
本来就把单核吃到 ~90%，`idle` 只剩 7%；用 level 9 之后升到 ~20%。
想换回音质：`LAME_LEVEL=2`（见 `/etc/fm-http.conf`）重启即可。

测这个数踩了四个坑，都值得记：

1. **ash 的 `time` 在管道/命令替换里给出的数是假的**（实测报 0.06 s 编完 54 s 素材）。
   改用 `cut -d. -f1 /proc/uptime` 前后相减。
2. **mp3 muxer 不能写 `/dev/null`**（需要可 seek），会直接 `Error opening output file` 退出。
3. **ffmpeg 遇到已存在的输出文件会 `[y/N]` 交互然后退出**，批处理必须 `-y`。
4. **有直播负载在跑时基准数会被污染**（测出 level 9 比 level 2 快）。必须先停服务独占测量。

## OpenWrt 的 `lame` 不认 `--raw` / `--ignore-length`

`apk add lame` 装的 3.100 里这两个选项**根本不存在**（`--help` 查不到），喂裸 PCM 无路可走。
两条可行路：

* 用板上已有的 `ffmpeg 6.1.4 + libmp3lame`（本仓库采用，不用造假头）；
* 或者给 stdin 前面拼一个 44 字节 WAV 头再喂 lame（也验证过可通，1 s 素材 → 16896 B MP3）。

## 让流"停下来"的四个真 bug（一个都不是供电）

症状都是"声音没了"，全都出在我们自己代码里：

1. **`BufferedReader.read(n)` 阻塞** —— `p.stdout.read(4096)` 会一直等到凑满 4096 字节。
   `rtl_fm` 一旦停写，生产者线程就卡在 `read` 里，`select` 的超时和整个看门狗**全部失效**
   （现象：流死了 24 s 而 `restarts` 一动不动）。改 `os.read(fd, 65536)`。
2. **`q.put()` 没有超时** —— 客户端卡在 BUFFERING 停止读取时，64 格队列填满，生产者永久阻塞在
   `put`，看不见 `stop`、走不到 `finally`，它那份 `rtl_fm` 就成了**抱着设备的孤儿**，
   后来者一律 `No supported devices found` / `usb_claim_interface error -6`。
   改成 `q.put(d, timeout=0.5)` 循环并检查 `stop`。
3. **写空 chunk = chunked 的"流结束"** —— 静音块生成为空时写出 `0\r\n\r\n`，音箱把它当成
   零长度内容，直接 `Load failed`。现在静音**必须是合法编码帧**，写侧再加 `if not d: continue` 兜底。
4. **时间副本自杀** —— 写循环里写死 `while time.time() - t0 < 1800`（注释还写着"上限 1 小时"），
   于是**每 30 分钟主动关流一次**，音箱看到 EOF 就停在 BUFFERING 不再自愈。
   现在 `FM_MAXSEC`，默认 43200 s。健康度由看门狗 + 写超时 + 静音填充负责，不需要靠时间副本探死。

另外两处防御：

* **优雅停进程**：`stop_fm()` 先 TERM、轮询、再 KILL。实测对 `rtl_fm` 发 SIGTERM 也可能把
  RTL2838 锁死在总线上（`dmesg` 立刻 `USB disconnect`，20~50 s 才回来，有时不回来）。
* **`reap_strays()`**：起管道前按 `/proc/<pid>/cmdline` 的 `argv[0]` basename 精确清理
  （`rtl_fm` 直接清；`ffmpeg` 只清 `PPid==1` 的孤儿）。**绝不用 `pkill -f`**——
  子串匹配会误伤（本环境里父 shell 的 cmdline 包含命令全文，会杀掉祖先）。
* **默认拒绝接管**：`GET /fm.mp3` 在已有客户端时返回 `503`，必须显式 `?takeover=1` 才抢流。
  起因就是一次顺手 `curl` 拉素材，把在播的音箱流抢走后生产者又抢不到设备，音频当场死掉。

## Cast / Google Home 侧的语义

| 事实 | 后果 / 对策 |
|---|---|
| `LOAD` 不带 `{autoplay: true}` | 停在 `IDLE` 且一个 SYN 都不发，看起来像网络故障 |
| chunked 是 "progressive file" | 缓冲抽干后**永远停在 BUFFERING，不自愈**，必须外部重新 LOAD |
| **唯一可信的判据是 `currentTime` 有没有推进** | 只看状态名两次都错：把 BUFFERING 当错 → LOAD 风暴；把它当对 → 冻死的 BUFFERING 没人救 |
| **LOAD 不保留音量** | 每次重新 LOAD 音量都可能回 100% → `cast-play.js --vol` / `vol.conf` |
| media status 里的 `volume` 恒为 1 | 音量要读/写 receiver controller（`cast-vol.js`），别拿 status 里的核对 |
| 两个 keeper 同时跑 | 必然互相打断会话（LOAD 会重置会话）。单实例锁要覆盖**跨会话残留进程**，不只是自己的 pidfile——一台残留的 keeper 反复 LOAD 死地址，足以让人得出"音箱坏了"的错误结论 |
| 参数按位置解析 | 曾把轮询间隔 `"15"` 当成 URL，每 10 s LOAD 一次空气，把会话反复摧毁。**按内容形状解析**（`^http` / `^audio/` / IP / 纯数字 / `LIVE`） |

## 常驻（这套的正解）

手起的进程撑不过"没人看着"这一关。现在：

* **板子**：procd init —— `scripts/fm-http.init`（`S98`）、`scripts/pmic-stream.init`（`S97`），
  `respawn 3600 5 0`。配置在 `/etc/fm-http.conf`、`/etc/pmic-stream.conf`。
  procd 的 `stdout/stderr` 参数**只支持 syslog（布尔）**，要落文件就
  `procd_set_param command /bin/sh -c "… exec python3 … >> $LOG 2>&1"`（`exec` 让 python 顶替
  sh 的 pid，procd 追的仍是真进程）。
* **主机**：systemd **user** unit（`tools/systemd/`）+ `loginctl enable-linger $USER`，
  这样**不登录也会开机起**。`pmic-collect` 直接跑 `.py`（内部已有重连循环），
  不要再套 shell 监督循环——双层监督会造成两个采集端抢同一个日志文件。

实测结果：

| 手法 | 恢复 |
|---|---|
| `kill -9` fm-http | procd **6 s** 复活；管道子进程因断裂自己收 SIGPIPE，无孤儿 |
| `kill -9` pmic-stream | 6 s 复活 |
| `kill -9` keeper | systemd **6 s** 复活 |
| 会话冻死（源被杀） | keeper 按进度 4 轮判死 → 自动 LOAD → 音量自动回到 20% |
| **真断电 240 s** | 上电约 45 s 后遥测自动重连，**约 5 分钟全链路自愈，零人工** |

## 别信这些（都会把你带偏）

* **接口名会变**：`phy0-sta0` / `phy1-sta0` 取决于冷启动时的枚举顺序。脚本别写死；
  `iw dev phy1-sta0 link` 输出为空，很可能只是**名字不对**，不是掉线。
* **冷启动后时钟未同步**：AXP209 没有 RTC 后备电池，断电重来后时间从默认值开始，
  开机头几十秒的日志时间戳不可信。
* **`grep -c pattern` 会把 grep 自己算进去**（曾据此误报"有个孤儿 ffmpeg"）。
* **稳态 ≠ 扰动期**：遥测稳态 60 s 零缺口，扰动期（重启/重连）出现 2~6 s 缺口是正常的，别当成硬件问题。
* **`S93phy-leds` 之类的出厂脚本**会按机型匹配去动 LED；同理，任何"关灯"操作都要检查
  `/etc/led-off` 这类抑制标记，否则自动化会把用户的设置悄悄改回来。
* **单一 ADC 读数不能当死亡阈值**（本项目历史结论，仍然有效）。

## 部署

```sh
# 板子
scp scripts/fm-http.py      board:/root/fm-http.py
scp scripts/pmic-stream.py  board:/root/pmic-stream.py
scp scripts/fm-http.init    board:/etc/init.d/fm-http
scp scripts/pmic-stream.init board:/etc/init.d/pmic-stream
ssh board 'chmod +x /etc/init.d/fm-http /etc/init.d/pmic-stream; \
  printf "FREQ=99.8M\nGAIN=38\nPORT=8080\nFMT=mp3\nKBPS=128\nMAXSEC=43200\nLAME_LEVEL=9\nLOG=/root/fm-http.log\nSCRIPT=/root/fm-http.py\n" > /etc/fm-http.conf; \
  /etc/init.d/fm-http enable && /etc/init.d/fm-http start; \
  /etc/init.d/pmic-stream enable && /etc/init.d/pmic-stream start'

# 主机（Node 侧 Cast 工具 + 遥测采集）
cp tools/systemd/cast-keep.service tools/systemd/pmic-collect.service ~/.config/systemd/user/
cp tools/cast/vol.conf.example ~/Projects/misc/cast/vol.conf   # 0..1，LOAD 后自动恢复音量
systemctl --user daemon-reload
loginctl enable-linger "$USER"
systemctl --user enable --now cast-keep.service pmic-collect.service

# 手工播一次（参数按内容形状识别，顺序随意）
node tools/cast/cast-play.js http://<board>:8080/fm.mp3 audio/mpeg <speaker-ip> --vol 0.2
```

`known-good` 的 `rtl_fm` 参数（别再改）：
`-f 99.8M -M wbfm -s 170k -r 48000 -g 38 -F 4 -E dc -A short -`
——`wbfm` 已含去加重，**不要再加 `-E deemp`**；`-A short` 是为了不把立体声 DSB 混进可听带；
`-F 4` 是整数比重采样，修的是立体声导频混叠的根。

## 音箱重启 / 换了 IP 会怎样（实测）

先说结论：**音箱自己不会重连**——Cast 会话在接收端进程里，重启即消失，Google 不会恢复上次播放。
恢复完全靠 keeper。实测时间线（手动拔电重启 Home Mini）：

| 时刻 | 事件 |
|---|---|
| +0 s | 拔电 |
| +12 s | keeper「无响应 #1」 |
| +35 s | 音箱 TCP 8009 重新 OPEN（开机完成）|
| +56 s | keeper「判定死亡 → 重新 LOAD」 |
| +59 s | `✓ LOAD 成功` + `✓ 音量 = 30%`（`vol.conf` 自动生效）|
| +100 s | `PLAYING +13.0s/20s`，之后稳定 `+20.1 s/20 s` |

**约 60~100 秒自愈。**

### 三个附带发现

1. **`REBOOT` 走不通**：`urn:x-cast:com.google.cast.device` 这条通道在这台 Home Mini 上
   **一条消息都不回**（`GET_STATUS`、带 `CONNECT` 的正规姿势都试过，收到消息数 0），
   发 `{"type":"REBOOT"}` 是空操作，播放全程不受影响。要重启只能拔电。
   （`cast-reboot.js` 留着：它会先把这个事实打出来。）
2. **组播 mDNS 在这个网络上收不到应答** —— `mdns-cast.py` 返回 rc=1，**音箱醒着也一样**
   （典型原因：AP 组播隔离 / IGMP snooping 没放行 5353）。
   可靠原语是**扫 /24 的 TCP 8009**：本机实测 **2 s** 定位到设备。
   所以 keeper 的发现兜底是「mDNS 先试 → 失败就扫 8009」，并且**用网卡地址确认是同一台**，
   绝不"局域网里随便一台 Chromecast 就往上 LOAD"。
   实测（把 keeper 故意指向死地址 `192.168.5.199`）：30 s 后
   `⚠ 音箱地址变了 …→ 192.168.5.246（MAC 30:fd:38:67:d3:52，经 扫描 TCP 8009），切过去`。
3. **`ip -neigh show <ip>` 会被 iproute2 6.19 拒**（`Option "-neigh" is unknown`）。
   这个 bug 让 MAC 校验静默拿到 `null`，于是**把正确的那台也判掉**，兜底看似存在实则空转。
   用空格式 `ip neigh show <ip>`，再拿 `arp -n <ip>` 兜底。

> 仍然建议在路由器上给音箱做 **DHCP 保留**（本机 MAC `30:fd:38:67:d3:52`）。
> 发现兜底是保险，不是替代品——本次重启后 DHCP 恰好还回同一个地址，
> 那是运气好，不是机制保证。

## 没有主机也能开播：板上的 Cast sender（`castpush.py`）

主机版 keeper 有个结构性缺陷：**发起串流那一步在主机上**。主机一关，板子能自起、
音频链路也通（音箱是直连板子 `:8080` 拉流的），但**没人发 LAUNCH/LOAD**，音箱就闲着。
板子上又装不了 Node（无 node、仓库里也没有 nodejs 包），所以用 Python 直接实现 sender。

### 线上协议（权威来源：castv2 的 `cast_channel.proto`，不是猜的）

```
CastMessage { 1 protocol_version:varint=0, 2 source_id:str, 3 destination_id:str,
              4 namespace:str, 5 payload_type:varint(0=STRING), 6 payload_utf8:str }
帧 = 4 字节大端长度 + protobuf        （TLS，自签证书不校验）
```

握手序列：`CONNECT`(tp.connection → `receiver-0`) → `GET_STATUS`/`LAUNCH`(receiver → `CC1AD845`)
→ **`CONNECT`(tp.connection → app 的 `transportId`)** → `LOAD`(media → `transportId`,
`autoplay:true`) → `SET_VOLUME`(receiver)。

### 三个只有实测才能发现的坑

1. **心跳必须当场回。** 接收端在 `urn:x-cast:com.google.cast.tp.heartbeat` 上随时发 PING，
   不回就在 **~10~30 s** 内单方面关掉 TLS。最初"只在轮询空里读一下"的实现，
   症状是 CONNECT 后 11 s `ConnectionError`、或 LOAD 后 30 s `BrokenPipeError`，
   看起来都像 protobuf 编码写错（逐字节对过才排除）。正解是**后台读线程**，
   读到 PING 立刻回 PONG，上层只从队列取消息。
2. **媒体通道要单独 CONNECT。** 只对 `receiver-0` 发过 CONNECT 就往 `transportId` 发 LOAD，
   接收端回 `{"type":"CLOSE"}` 然后不办事。
3. **回复形状不统一**：`MEDIA_STATUS` 的 `status` 是**数组**，`MEDIA_SESSION_STATUS` 的是对象；
   而且 `wait_reply` 必须**按时间窗**等，不能按消息条数——链路上杂着状态广播，
   按条数会把"本来正常的会话"误判成"无响应"从而自杀。

存活判据与主机版一致：**只看 `currentTime` 有没有推进**，并且 LOAD 后给 **90 s 宽限**
（从零开始缓冲一段直播 MP3 实测要 20~75 s，把这段当卡死就会自己打断自己）。

### 部署与约束

```sh
scp scripts/castpush.py board:/root/
scp scripts/cast-push.init board:/etc/init.d/cast-push
ssh board '/etc/init.d/cast-push enable && /etc/init.d/cast-push start'
```

* **全网只能有一个 sender**（LOAD 会重置会话）。启用板上的之前，
  务必 `systemctl --user disable --now cast-keep.service`。
* URL 不能用 `127.0.0.1`：音箱要从 LAN 拉，所以 sender 会用 `local_ip()` 动态拼
  `http://<本机>:8080/fm.mp3`。
* 音箱地址留空即自动发现（扫 /24 的 TCP 8009 + 核对 MAC），本机实测 **4 s**。
* 实测：`kill -9` → procd **6 s** 复活 → 4 s 发现 → LOAD → 播放；CPU 占用 **≈ 0%**。

## 过度积极的自愈会烧到硬件：一次 LOAD 循环的完整因果链

音箱冷启动后**首次**缓冲一段直播 MP3，实测要 **123 s**（`currentTime` 长时间停在 0）。
keeper 的判据是"每轮 `currentTime` 至少涨 5 s"，配一个 90 s 固定宽限 —— 于是第 90 s
必然误判为卡死，重新 LOAD；而 **LOAD 会把 `currentTime` 归零**，等于把刚攒的缓冲倒掉，
于是永远等不到它涨起来。实测连打 3 次 LOAD。

更糟的是连带后果：每次 LOAD 都是一个新的 HTTP 连接，每次接管都重建一份管道，
`rtl_fm` 被反复快速起停 ——**把 RTL2838 打进锁死**。

### 修了两处（缺一不可）

1. **首播和"播过之后冻住"必须分开判**：
   `currentTime` 从来没涨过 → 给 `CAST_START_MAX`（默认 300 s）；一旦涨过（说明真播起来了）
   → 才用短的卡死判据快速抢救。固定宽限的做法在这条链上不成立。
2. **`fm-http` 的"放弃"路径不能只是 `return`**：生产者线程一死，服务进入
   **永久只发静音的假活**——端口开着、`/health` 回 `ok`、`clients=1`、`served` 还在涨，
   从外面看一切正常，音箱却永远 BUFFERING（实测 `restarts` 涨到 95，而进程表里
   一个 `rtl_fm` 都没有）。改成 `os._exit(3)`，交给 procd 拉一个干净实例。

### RTL2838 锁死的恢复阶梯（实测排序，和直觉相反）

| 手段 | 结果 |
|---|---|
| `1-1/reset`、`1-1/authorized` | 本内核上**属性不存在/不可写**，用不了 |
| `ehci-platform` unbind/rebind | **反而更糟**：做完之后设备**彻底不枚举**（`No supported devices found`，`1-1` 从设备树消失） |
| **重启板子** | **成功**：EHCI 在启动时整体重新初始化，设备回来、管道自己起 |
| 物理重新插拔 / 断电 ≥10 s | 兜底，重启无效时再用 |

> 结论反直觉：**先重启，别急着做控制器 rebind**。rebind 只重绑驱动、不做端口电源循环，
> 对这个锁死状态是有害的。

### USB 控制器归属（重新实测更正）

```
usb1 ← 1c14000.usb   ← 0bda:2838 RTL2838UHIDIR（调谐器）
usb2 ← 1c1c000.usb
usb3 ← 1c14400.usb
usb4 ← 1c1c400.usb   ← 0bda:8176 802.11n WLAN（上行，绝不能碰）
```

上行在 **`1c1c400.usb`**（不是 `1c1c000`）。做任何 USB 复位前都要像上面这样
**重新推导归属**，脚本里要带"归属不符就拒绝执行"的护栏——实测这个护栏拦住过一次误操作。

### 一次成功的冷启动时间线（主机全程不参与）

```
+59 s   网络可达
+71 s   发现音箱（扫 /24 的 8009 + 核对 MAC）→ LOAD
+3.5 min 首次实时播放（+20.0s/20s）
源侧：silence=0 restarts=0 clients=1
```
