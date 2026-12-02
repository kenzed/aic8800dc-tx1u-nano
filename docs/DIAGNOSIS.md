# Debugging record — AIC8800DC (`2357:0147`) on an Allwinner A10

> **Editorial note.** This is the working debug log from the session that ended with the
> dongle working, kept close to verbatim because *the dead ends are the useful part*.
> It is in Chinese; the summary of findings is in [`README.md`](../README.md).
> All site-specific identifiers (SSID, passphrase, MACs, addresses, hostnames) have been
> replaced with placeholders. Technical values (USB IDs, firmware md5/sha256, kernel
> addresses, error codes, timestamps) are **not** altered.
>
> Five rounds: (1) ID table + `new_id` panic → (2) source patch for chipmatch →
> (3) discovering this host had a known-good reference pairing → (4) the actual
> failure point (`Start app`) and the driver/firmware matrix → (5) shipping it as a
> boot-time interface.

---

# AIC8800DC（TP-Link USB 网卡）在 ImmortalWrt / CubieBoard 上的调试结论
> **2026-12-01 更新**：本文前半部分的「放弃」结论已被推翻。驱动已找到源码、打上补丁、
> 用 ImmortalWrt SDK 编译成功并在板上加载运行，`2357:0147` 现在能被识别、绑定、下载固件。
> 剩余的最后一道坎见文末 **「第二轮」**。

板子：Cubietech CubieBoard 1（Allwinner A10），ImmortalWrt 25.12.2，kernel 6.12.103
网卡：插入时为 `a69c:5721 "Aic MSC"`（零CD，3.73 MiB 只读盘，内含 `TP-LINK.exe`）

## ✅ 已解决：从"光盘模式"切到网卡模式

上游 `usb_modeswitch` 数据里**没有** `a69c:5721`，所以 `/etc/usb-mode.json`（由 `usb-modeswitch`
包转换生成）里查不到，`usbmode -l` 一声不响。手工给一份独立配置即可，`usbmode` 的
`StandardEject` 是**自己用 libusb 往 mass-storage bulk 端点发 CBW**
（`06 1E` START STOP UNIT + LOEJ、`06 1B` ALLOW MEDIUM REMOVAL），不依赖 usb-storage：

```sh
printf '%s' '{"messages":[],"devices":{"a69c:5721":{"*":{"mode":"StandardEject","msg":[]}}}}' > /tmp/aic.json
usbmode -v -c /tmp/aic.json -l     # Found device: a69c:5721 (Manufacturer: "aicsemi", Product: "Aic MSC")
usbmode -v -c /tmp/aic.json -s     # 立刻生效
```

生效证据（一次成功，无需重试）：

```
[ 1541.841] usb 1-1: USB disconnect, device number 3
[ 1542.723] usb 1-1: New USB device found, idVendor=2357, idProduct=0147
[ 1542.739] usb 1-1: Product: AIC8800DC     Manufacturer: AICSemi
```

`2357` = TP-Link，所以这是 **TP-Link 的 AIC8800DC dongle**；切换后以 `2357:0147` 出现。
**注意**：断电/重插会退回 `a69c:5721`，需要重新执行一次切换。

## ❌ 死路：驱动不认这个 ID，硬塞会 panic

`kmod-aic8800-usb`（`6.12.103.2026.03.10~89f865b8`，厂商 OOT 驱动）装了三个模块：

```
aic8800DC_fdrv.ko   aic_load_fw.ko   aic_btusb.ko
固件 /lib/firmware/aic8800/usb/  （fmacfw*.bin、fw_patch*、aic_userconfig_* 等，齐全）
```

1. `aic_load_fw` 对 `a69c:5721` 的 probe **明确拒绝**：`new_id` 加了不报错，但不绑定、dmesg 无输出
   → 说明这个 MSC 态不是它的固件下载口，纯粹是驱动光盘。
2. `aic8800DC_fdrv` 的 ID 表里**没有 `2357:0147`**（自动匹配失败，接口无人认领）。
3. 用 `echo 2357 0147 > /sys/bus/usb/drivers/aic8800DC_fdrv/new_id` 强制绑定 → **内核 panic**：

```
WARNING: CPU: 0 at kernel/workqueue.c:4239 __flush_work+0x38c/0x46c
  cancel_work_sync from aicwf_usb_reset_resume+0xf4/0x144 [aic8800DC_fdrv]
  aicwf_usb_reset_resume [aic8800DC_fdrv] from aicwf_usb_probe+0x9e4/0xe30
Unable to handle kernel NULL pointer dereference at virtual address 00000000
PC is at aicwf_usb_reset_resume+0x30/0x144 [aic8800DC_fdrv]
Kernel panic - not syncing: Fatal exception
```

## panic 的真正原因（已定位，不是随机 bug）

`aicwf_usb_chipmatch()` 对未知 pid **返回 -1，`usb_dev->chipid` 保持未赋值**，probe 于是走进
错误的 else 分支 → `aicwf_usb_reset_resume` 里 NULL 解引用。shenmintao/aic8800d80 issue #24
原话：「**這兩行代碼一定要加，不然會跑到 2163 行的 else branch**」。

这解释了为什么 `new_id` 永远不可能成功：**sysfs 的 `new_id` 只能补 `id_table`，补不了
`chipmatch()` 里的 if/else 分支**。

## 设备身份与可行路径

`2357:0147` = **TP-Link Archer TX1U Nano / TX20U（AIC8800DC，驱动里按 8800DW 处理）**，
多个第三方驱动已收录：

- `Kiborgik/aic8800dc-linux-patched` — 支持 6.12 LTS / 6.18 / 7.1，表中列出
  `2357:0147 → chip 8800DW, calibration _2357`
- `precomp666/aic8800-driver` — 列出 `2357:0147`（TP-Link Archer TX20U / AX300）
- `shenmintao/aic8800d80` — issue #24 增加 TP-Link 支持，已合并

需要的改动是三处（缺一不可）：

```c
/* 1) id_table（new_id 只能补这一处）*/
{USB_DEVICE(0x2357, 0x0147)},
/* 2) chipmatch：pid == 0x0147 → chipid = PRODUCT_ID_AIC8800DW（注意是 DW，不是 DC）*/
/* 3) 校准/固件：aic_userconfig_8800dc_2357.txt 这类 per-device TX power 表 */
```

厂商自己的 udev 规则也是靠 eject（和我们验证过的 `StandardEject` 等价）：

```
KERNEL=="sd*", ATTRS{idVendor}=="a69c", ATTRS{idProduct}=="5721", RUN+="/usr/bin/eject /dev/%k"
```

**结论：芯片可用，但 ImmortalWrt 现成的 `kmod-aic8800-usb` 不行**，要么换第三方驱动，
要么打补丁后用 ImmortalWrt SDK 重新编译（注意本镜像的 mac80211 来自 backports 6.18.39，
针对发行版内核编译的第三方驱动可能需要适配）。

## ⚠️ 血泪教训：这类"ROM MSC"卡不要运行时解绑 usb-storage

```sh
echo 1-1:1.0 > /sys/bus/usb/drivers/usb-storage/unbind   # ← 千万不要
rmmod usb-storage                                        # ← 千万不要
```
SCSI 拆除要求设备应答，而这块假盘**不应答**，`scsi_remove_device()` 睡死在不可中断状态，
把执行 `echo` 的 ash 一起带走 → 串口彻底无回显（OpenWrt 内核未开 `DETECT_HUNG_TASK`，
连 `task blocked for more than 120 seconds` 都没有）。第一次约 6 分钟自己醒来，第二次只能靠
panic/断电。


---

## 第二轮（2026-12-01）：驱动真的编出来了

### 源码出处（此前不知道，这是关键）

板上现成的 `kmod-aic8800-usb-6.12.103.2026.03.10~89f865b8-r4` 来自 **buildroot 自带包**
（不在 packages feed 里，`apk info -W` 一下就知道）：

```
package/kernel/aic8800/Makefile
  PKG_SOURCE_URL     := https://github.com/radxa-pkg/aic8800.git
  PKG_SOURCE_VERSION := 89f865b80f5f2ba6c0711c560e1d0191e87a1bf0   (2026-03-10)
  patches 010…080，其中 040 把 aic8800_fdrv 改名 aic8800DC_fdrv
```

USB 驱动只在 `src/USB/driver_fw/drivers/aic8800/{aic_load_fw, aic8800_fdrv}`；固件在
`src/USB/driver_fw/fw/aic8800DC/`，装到 `/lib/firmware/aic8800/usb/`（板上 8800DC 的固件本来就齐，
**缺的只有 ID**）。上游 master 里 `0x2357` / `0x0147` / `TP-Link` 全为 0 命中 ⇒ 只能自己打补丁。

### 必须以 SDK 包的形式编译

本镜像 mac80211/cfg80211 来自 **backports 6.18.39**（SDK 内核 `Module.symvers` 里 cfg80211 符号数 = 0），
对着裸内核树 `M=` 编不出来。做法：

```sh
cp -a <buildroot>/package/kernel/mac80211 <SDK>/package/kernel/   # SDK 不带这个包
cp -a <buildroot>/package/kernel/aic8800  <SDK>/package/kernel/
cp 100-tp-link-2357-0147.patch            <SDK>/package/kernel/aic8800/patches/
sed -i 's/^PKG_RELEASE:=4$/PKG_RELEASE:=99/' <SDK>/package/kernel/aic8800/Makefile
make package/kernel/aic8800/compile
```

两个坑：① 补丁路径必须带 `a/ b/` 前缀（OpenWrt 用 `-p1`），否则 `can't find file to patch`；
② `-j>1` 时真正的报错不在 stdout，在 `logs/package/kernel/<pkg>/compile.txt`。

### 补丁本体（3 处）

```c
/* aicwf_usb.h */
#define USB_VENDOR_ID_TP_LINK     0x2357
#define USB_PRODUCT_ID_TP_0147    0x0147

/* aicwf_usb.c: id_table，放在 #ifdef CONFIG_USB_BT 之外，两种编译分支都覆盖 */
{USB_DEVICE_AND_INTERFACE_INFO(USB_VENDOR_ID_TP_LINK, USB_PRODUCT_ID_TP_0147, 0xff, 0xff, 0xff)},

/* aicwf_usb.c: aicwf_usb_chipmatch()，注意映射成 DC，不是 DW */
} else if ((vid == USB_VENDOR_ID_TP_LINK) && (pid == USB_PRODUCT_ID_TP_0147)) {
    usb_dev->chipid = PRODUCT_ID_AIC8800DC;
    return 0;
}
```

### 为什么必须是 DC —— `-19` 的真身

切换后设备自报 `Product: AIC8800DC`，描述符是 **1 接口 + 4 个 bulk 端点**
（`0x01 OUT / 0x81 IN / 0x02 OUT / 0x82 IN`，class `ff:ff:ff`）。而 `aicwf_parse_usb()`：

```c
#ifdef CONFIG_USB_BT
    if (usb->actconfig->desc.bNumInterfaces != 3)     /* BT 编译分支要求 3 个接口 */
#endif
        if (chipid == DC) { "AIC8800DC change to AIC8800DW"; chipid = DW; }  /* 厂商自带兜底 */
        else if (chipid == D80N) ... else { ret = -ENODEV; goto exit; }      /* ← 就是 2163 行 */
```

* 映射成 **DW** → 进不了兜底 → `Number of interfaces: 1 not supported` → `errno -19`
* 映射成 **DC** → 驱动自己打印 `AIC8800DC change to AIC8800DW` 并继续 ✅
  这正是 shenmintao issue #24 那句「不加就会跑到 2163 行的 else branch」的现场
* ImmortalWrt 的 `050-log-level.patch` 把 `aicwf_dbg_level` 压成 `LOGDATA`，所有 `AICWFDBG`
  都被吞掉；调试要 `insmod ... aicwf_dbg_level=3`（它是模块参数）

### 目前进展与最后一道坎

```
aicwf_usb_chipmatch USE AIC8800DC (TP-Link 2357:0147)
chip_id=7, chip_sub_id=1                      ← 从芯片真读到的，cmd 通道是通的
### Upload fmacfw_patch_8800dc_u02.bin    @ 180000   ✅
### Upload fmacfw_patch_tbl_8800dc_u02.bin           ✅
### Upload fmacfw_calib_8800dc_u02.bin    @ 130000   ✅
err_lmac_reqs                                 ← 卡这里
aicwf_rwnx_usb_platform_init err -1 → probe failed -1
```

`err_lmac_reqs` 出自 `rwnx_cfg80211_init()` 里的 `rwnx_ic_rf_init()` / `rwnx_send_get_macaddr_req()`。

交叉验证：又找来两份**官方支持 `2357:0147`** 的第三方驱动

| 仓库 | 处理方式 |
|---|---|
| `Kiborgik/aic8800dc-linux-patched` | 映射 8800DW + `aic_userconfig_8800dc_2357.txt`；**接口数检查改成只打印不报错** |
| `precomp666/aic8800-driver` | 支持 `2357:0147 / 014e / 0114`，自带全套固件 |

把 Kiborgik 那份也塞进 SDK 编出来（只需传 `CFG80211_HDR=$(STAGING_DIR)/usr/include/mac80211/net/cfg80211.h`
让它的 API 自检对着 backports 6.18 头跑，否则 `cfg80211_rx_spurious_frame` 报 too few arguments；
它的 fdrv 还依赖自家 `aic_load_fw` 导出的 `get_fw_path`/`aicwf_prealloc_txq_alloc` 等符号，要整套替换），
**配上它自己那套固件（blob 与 ImmortalWrt 那套完全不同），仍然停在同一个 `err_lmac_reqs`**。

⇒ 两份驱动 + 两套固件同一症状：**ID 表 / chipmatch 这部分已经彻底解决**，剩下的是
**patch 下载完 LMAC/FMAC 起不来**。

### 下一步（按性价比）

1. **换台普通 PC 跑同一份驱动**（决定性二分）：PC 上能起 ⇒ A10/USB 侧问题；PC 上也起不来 ⇒ 固件变体问题
2. 试 `CONFIG_START_FROM_BOOTROM=n`（模块若自带 SPI flash 已烧固件，重复下载会把运行中的镜像打烂）
3. 试 `CONFIG_PMIC_SETTING` / `CONFIG_VRF_DCDC_MODE` 组合（电源/DCDC 配置不对也会让 LMAC 起不来）
4. 试 `_h`(`fw_adid_8800dc_u02h.bin`) 与 `2c4e`/`_2357`/MA14 这类 OEM 校准表的组合
   （`chip_sub_id` 是运行时读的，本芯片报 1，强试 `_u02h` 要改代码）
5. 安全网：本次全程未改 `/lib/modules`，新固件放在独立目录 `/lib/firmware/aic8800dc-tp`
   不污染原有那套；重启即完全恢复原状态

### 本轮产物

| 东西 | 位置 |
|---|---|
| 补丁（可复现生成脚本） | `~/Projects/kbuild/gen-tp-patch.sh` → `tp-patch/100-tp-link-2357-0147.patch` |
| SDK 内包目录 | `<SDK>/package/kernel/{mac80211,aic8800,aic8800tp}` |
| 自研补丁版 `.ko` | `<SDK>/build_dir/target-*/linux-sunxi_cortexa8/aic8800-*/.pkgdir/kmod-aic8800-usb/lib/modules/6.12.103/aic8800DC_fdrv.ko` |
| Kiborgik 版 `.ko` ×2 | `<SDK>/build_dir/target-*/aic8800tp-*/drivers/aic8800/{aic8800_fdrv,aic_load_fw}/*.ko` |
| 板侧测试脚本 | `~/Projects/misc/aic-test.sh` |

如果确实需要 usb-storage 让路，用**加载时 quirk**（内核文档：`i = IGNORE_DEVICE`）：

```sh
echo "options usb-storage quirks=a69c:5721:i" > /etc/modprobe.d/usb-storage.conf
```

## 建议

三张卡里优先用 **MT7601U（`148f:760b`）**：主线驱动 `mt7601u`，同一块板子上已经验证过
`ASIC revision: 76010001 / Firmware Version: 0.1.00 / EEPROM ver:` 完整加载。
RTL8188CUS（`0bda:8176`）驱动 `rtl8192cu` 也已注册，但该卡此前在枚举后 0.18 s 掉线，
优先怀疑供电（换 5V/2A 以上电源、去掉无源 hub、两张卡不要同时插）。
AIC8800DC 这张：除非愿意改驱动 + 上 SDK，否则放弃。

---

## 第三轮（2026-12-01 晚）：本机就是「已知可用」的参照系

在主机（Ubuntu 26.04，内核 7.0.0-44，`workstation`）上翻到这块卡**跑起来过的原始日志**：

```
2026-11-15 16:33:51  usb 1-2: a69c:5721  Product: Aic MSC          ← 插入，MSC 态
2026-11-15 16:33:55  usb 1-2: USB disconnect                       ← /etc/udev/rules.d/aic.rules 自动 eject
2026-11-15 16:33:56  usb 1-2: 2357:0147  Product: AIC8800DC
2026-11-15 16:38:48  aic_bluetooth_mod_init / registered aic_load_fw / ieee80211 phy1 / registered aic8800_fdrv
2026-11-15 16:38:48  usb 1-2 wlx245a5f59b630: renamed from wlan0   ← 无线接口建起来了 ✅
2026-11-15 16:39:05  重插 → 2357:0147 → 16:39:06 ieee80211 phy2 → wlan0 ✅（1 秒，全自动）
```

设备真实 MAC（efuse 读出）：**<MAC>**。

### 用的是哪一套？—— 和板上失败的完全是同一套

* `/usr/src/aic8800dc-6.4.3.0-patched.21`（目录时间 **Nov 15 16:38**，与成功时刻吻合）
* 与今天从 `github.com/Kiborgik/aic8800dc-linux-patched` main 分支下载的版本 **逐字节相同**
  （`diff -rq` 只差一个 `.git`）
* 固件 `/lib/firmware/aic8800DC/`（19 个文件）= Kiborgik 自带那套，也正是板上 `/lib/firmware/aic8800dc-tp` 那套
* Debian 的 `aic8800-usb-dkms 4.0+git20250410.b99ca8b6` 源码也还在 `/usr/src/aic8800-usb-…`

⇒ **同一驱动 + 同一固件：x86 上成功建网口，A10 上 `err_lmac_reqs`。**
⇒ ID 表 / chipmatch / 固件配套都不是问题，**剩下的是主机侧（A10 USB 或 OpenWrt backports）差异**。

### ⚠️ 更正一个错误推断

我先前说「x86 那次没下载固件」——**错了**。`/sys/module/aic8800_fdrv/parameters/aicwf_dbg_level = 1`
（只有 LOGERROR），`Upload …` 都是 LOGINFO，本来就不会打印。成功的证据只有"没有 LOGERROR + 网口建成"。

### 下一步（决定性对照实验）

1. 把卡从 CubieBoard 拔下来插到本机（有 `aic.rules` 自动 eject，无需手工切换）
2. 先开满日志：`echo 127 | sudo tee /sys/module/aic8800_fdrv/parameters/aicwf_dbg_level`
3. 插上，抓参考日志：`journalctl -k --since "-3 min"`（无需 sudo 即可读）
4. 与板上日志**逐步 diff**：看 x86 成功时 `aicwf_plat_*` 的调用序列，板上少/多了哪一步
   —— 这能直接区分"固件下载差异"与"USB 传输差异"

---

## 第四轮（2026-12-01 20:36）：**板子上跑起来了** 🎉

### 成功组合（CubieBoard / kernel 6.12.103 / ImmortalWrt 25.12.2）

| 组成 | 取值 |
|---|---|
| 驱动 | Kiborgik `aic8800dc-linux-patched` `6.4.3.0-patched.21`（= 本机 DKMS 那份），模块 `aic_load_fw.ko` + `aic8800_fdrv.ko` |
| 固件 | `/lib/firmware/aic8800DC/`（**x86 那 19 个文件原样**，`fmacfw_patch_8800dc_u02.bin` md5 `9c4d910f…`，2022-08-08 build） |
| 固件路径 | 该驱动编译时写死 `/vendor/etc/firmware` → `ln -sfn /lib/firmware /vendor/etc/firmware` |
| 用户校准表 | `aic_userconfig_8800dc_2357.txt`（`xtal_cap=24 xtal_cap_fine=31`），驱动按 `2357:0147` 自动选 |
| 前置 | 厂商 `aic8800DC_fdrv / aic_load_fw / aic_btusb` 拉黑；**芯片必须全新上电后首次探测** |

```
chip_id=7, chip_sub_id=1 → Upload fmacfw_patch_8800dc_u02.bin → patch_tbl_u02
→ userconfig(2357) → Read FW mem 00150000 → Start app: 00150000, 5  ✅
→ Firmware Version: zh Aug 08 2022 14:54:51 - gcf79227
→ get macaddr:<2 字节> → HT/VHT/HE supp 1 → channel 1-13
→ New interface create wlan0 → phy#6 wlan0 <MAC> → iw scan = 8 个 AP
```

### 失败组合（已排除，别再试）

| 驱动 | 固件 | 卡点 |
|---|---|---|
| ImmortalWrt `aic8800 2026.03.10` (DPD on) | 自带 2025-12-05 | `Start app: 00130009`(DPD calib app) → `-110` |
| ImmortalWrt 同上 (`CONFIG_DPD=n`) | 自带 2025-12-05 | `Start app: 00150000, 5` 后 **4 s 静默**，无 URB 错误，纯无响应 |
| ImmortalWrt 同上 (`CONFIG_DPD=n`) | x86 2022 套 | `misc ram init` 读到垃圾地址 `0x2c01b100` → EPIPE（新驱动↔老固件不匹配） |

### 方法论教训（重要，浪费了两轮）

**探测失败一次，芯片就进入半死状态**：后续 `chip_id` 读不出来（`chip_sub_id` 掉回 0 → 误下非 `_u02` 固件）、`bin upload fail err:-32`、`can't set config #1 -110`。
⇒ **每次实验前必须拔插断电**，否则观测到的全是上一轮的尸体。已改成"守候式单发"脚本：等全新 MSC 插入 → 切模式 → 只探测一次 → 记录。
⇒ 回头看，"Kiborgik 在板上失败"正是这个原因造成的**无效实验**——它其实一直是对的。

### 板上当前改动（可回滚）

| 改动 | 回滚 |
|---|---|
| `/etc/modprobe.d/aic-blacklist.conf`（拉黑厂商 aic 模块） | `rm /etc/modprobe.d/aic-blacklist.conf` |
| `/vendor/etc/firmware` → `/lib/firmware` 软链接 | `rm /vendor/etc/firmware` |
| `/lib/firmware/aic8800/usb/*` 被 2022 套覆盖，2 个 `fmacfw_calib*` 移到 `/root/calib-keep/` | `tar xzf /root/aic-usb-fw.orig.tgz -C /lib/firmware/aic8800 && mv /root/calib-keep/* /lib/firmware/aic8800/usb/` |
| 新增 `/lib/firmware/aic8800DC`（x86 套）、`/lib/firmware/aic8800dc-tp` | 直接 `rm -rf` |
| `/tmp/*.ko`、`/tmp/aic-test*.sh` | 重启即清 |

RTL8188CUS（`phy0-sta0`，myssid，10.0.0.227）**全程未受影响**，所有操作走 SSH 完成。

---

## 第五轮（2026-12-01 21:06）：固化成开机自启的第二张网卡 `aic0`

### 最终形态

冷启动 **106 秒**全自动完成，全程无人干预：

```
a69c:5721(MSC) → StandardEject → 2357:0147 → 卸厂商模块 → insmod Kiborgik 驱动
→ wlan0 改名 aic0 → WPA2-PSK 关联 myssid → DHCP 10.0.0.236
→ 经 aic0 ping 网关 0% 丢包 → 链路 signal -32 dBm, HE-MCS 9, 229.4 MBit/s
主链路 phy0-sta0（RTL8188CUS）与默认路由完全未受影响
```

**设计取向**：`aic0` 是"第二张网卡"，**只拿地址、不抢默认路由、不写 DNS**（`/usr/share/aic-tp/dhcp-only.sh` 只 `ip addr add`）。
所以 `ping -I aic0 <网关>` 通，`ping -I aic0 223.5.5.5` 不通——这是刻意的，避免把 SSH 主链路带走。
要临时走它出网：
```sh
ip route add default via 10.0.0.2 dev aic0 table 100
ip rule add from 10.0.0.236 table 100
```

### 落地的文件（都在 overlay，重启保留）

| 文件 | 作用 |
|---|---|
| `/usr/lib/aic-tp/aic_load_fw.ko`、`aic8800_fdrv.ko` | Kiborgik 6.4.3.0-patched.21 驱动，**独立目录，不碰 `/lib/modules`** |
| `/usr/sbin/aic-tp-up` | 主流程：eject → 卸厂商模块 → insmod → 改名 aic0 → wpa → dhcp → 自检 |
| `/usr/share/aic-tp/dhcp-only.sh` | 只配 IP 的 udhcpc 脚本（不碰路由/DNS） |
| `/etc/hotplug.d/usb/25-aic-tp` | 插入即触发（匹配 `a69c/5721`、`2357/147`） |
| `/etc/init.d/aic-tp`（S98/K10，已 enable） | 开机兜底触发 + 干净停止 |
| `/etc/modprobe.d/aic-blacklist.conf` | 拉黑厂商 aic 模块（**不够**，见坑 3） |
| `/etc/modules.d/aic8800-usb.disabled`、`aic8800-btusb.disabled` | 真正解：厂商模块是这里被**显式加载**的 |
| `/lib/firmware/aic8800DC/`（x86 那 19 个文件）、`/vendor/etc/firmware` → `/lib/firmware` 软链接 | 驱动编译时写死 `/vendor/etc/firmware`，故用软链接指过去 |

密码**不落盘**：运行时从 `uci get wireless.@wifi-iface[N].key` 现取，所以以后在 LuCI 改密码，`aic0` 下次运行自动跟上。

### 这一轮踩的三个坑（都已在脚本里注释掉坑源）

1. **这颗卡不能 WPA3-SAE**。AIC 驱动是 `cfg80211_connect` 全卸载型（握手在固件里），用户态 SAE 走不了。
   症状极具误导性：`CTRL-EVENT-ASSOC-REJECT bssid=<MAC> status_code=1`（本地拒绝，SAE 帧一个都不发）。
   测试路由是 WPA2/WPA3 混跑，所以 `key_mgmt=WPA-PSK` 直接入网 ✅。
2. **wpa_supplicant 配置取值 = 剥掉首尾双引号，不处理 `\` 转义**。密码 `s3cret\`（以反斜杠结尾）三种写法：
   | 写法 | wpa 得到 | 结果 |
   |---|---|---|
   | `psk="s3cret\\"` | `s3cret\\` | ❌ 4-way 握手失败（我"聪明地" sed 转义后的写法） |
   | `psk=s3cret\` | 配置解析崩掉，进程直接退出 | ❌ |
   | `psk="s3cret\"` | 剥引号 → `s3cret\` | ✅ |
3. **`blacklist` 拦不住 `/etc/modules.d/` 的显式加载**。厂商 `aic_load_fw` 一占名字，Kiborgik 的 fdrv 就
   `Unknown symbol get_fw_path / aicwf_prealloc_txq_alloc / aic_fw_filp_open`。
   解法：`/etc/modules.d/aic8800-{usb,btusb}` 改名 `.disabled` **并且** 脚本里仍先 `rmmod`（防 hotplug 再拉起来）。

### 回滚（全部）

```sh
/etc/init.d/aic-tp disable
rm -f /etc/init.d/aic-tp /usr/sbin/aic-tp-up /etc/hotplug.d/usb/25-aic-tp       /etc/modprobe.d/aic-blacklist.conf /vendor/etc/firmware
rm -rf /usr/share/aic-tp /usr/lib/aic-tp /lib/firmware/aic8800DC /lib/firmware/aic8800dc-tp
mv /etc/modules.d/aic8800-usb.disabled /etc/modules.d/aic8800-usb
mv /etc/modules.d/aic8800-btusb.disabled /etc/modules.d/aic8800-btusb
tar xzf /root/aic-usb-fw.orig.tgz -C /lib/firmware/aic8800 && mv /root/calib-keep/* /lib/firmware/aic8800/usb/
reboot
```

### 建议

- 路由器上给 `<MAC>` 做 DHCP 静态绑定（当前 `.236`），给 `<MAC>` 绑 `.227`。
- 这颗卡支持 11ax（HE-MCS9 / 229.4 M），主链路 RTL8188CUS 只是 11n；要提速可以以后把 WAN 换到 `aic0`——
  但**先确认 AIC 驱动长期稳定性**（毕竟它是第三方维护的 6.4.3.0-patched）。

---

## 补充：端口复位的正确顺序，以及"复位不打 rmmod"如何精确复现 `err_lmac_reqs`

在板子上反复做恢复实验时发现一条很实在的因果关系：

```
rmmod aic8800_fdrv aic_load_fw          # ← 必须先卸
echo 0 > /sys/bus/usb/devices/1-1/authorized
sleep 3
echo 1 > /sys/bus/usb/devices/1-1/authorized
```

* **按上面顺序做**：芯片重新枚举为 `2357:0147 / Product: AIC8800DC`，probe 从头跑，`wlan0` 重新
  建出来。实测 4 次全部恢复。
* **不 rmmod 直接拨 authorized**：驱动在一条已经死掉的 bus 上继续发消息，重新枚举后 probe 走到
  lmac 初始化就撞墙，日志顺序非常固定：

  ```
  AICWFDBG(LOGERROR) rwnx_send_msg bus is down
  cmd_mgr_queue cmd timed-out cmd_mgr->queue_sz:1
  AICWFDBG(LOGERROR) 40200024 rd fail: -110
  cmd queue crashed
  AICWFDBG(LOGERROR) bin upload fail: 180000, err:-32
  AICWFDBG(LOGERROR) err_lmac_reqs
  AICWFDBG(LOGERROR) aicwf_rwnx_usb_platform_init err -1
  aic8800_fdrv 1-1:1.0: probe failed with error -1
  ```

  也就是说 `err_lmac_reqs` 不一定是"固件与本芯片不兼容"，**也可能只是复位时序不对**。排查时请先
  确认自己是按"先卸模块再复位端口"的顺序做的，再下固件兼容性的结论。

## 补充：一个 `flock` fd 引发的"脚本再也不干活"

拉起脚本用 `exec 9>/tmp/aic-tp.lock; flock -n 9` 防止三个触发源（ROM-MSC 的 add、切模式后的
add、init 兜底）并发。但 **`wpa_supplicant -B` 与 `udhcpc -b` 继承了 fd 9**，于是锁被常驻进程永久
持有：一次成功拉起之后，直到重启之前，任何触发都只会得到一句"另一实例在跑，跳过"。

```
$ for p in $(ls /proc | grep -E '^[0-9]+$'); do
>   ls -l /proc/$p/fd/9 2>/dev/null | grep -q aic-tp.lock && echo "HOLDER $p $(cat /proc/$p/comm)"
> done
HOLDER 2639 wpa_supplicant
HOLDER 3308 udhcpc
```

修法是给这两个 daemon 的启动命令加 `9>&-`（ash 下实测有效）。修完再扫 `/proc` 就是空的。
顺带两条同样阴间的约束：这份镜像里**没有 `timeout` applet**，所以"踢一次 scan"必须自己
后台 + 定时 kill（否则脚本被 scan 永久挂住）；以及 `iw dev` 在这颗驱动上可能**返回空 dump**
（接口活着），所以接口识别不能只靠 netlink。

---

## 判别"关机"是电源还是软件：把 AXP209 的 ADC 用起来（结论：是电源）

### 症状

板子会**整机断电**（不是重启）：必须重插电源才活。串口上没有任何 oops、`Call Trace`、
watchdog 复位、`reboot: Power down`、thermal 提示 —— 也就是说内核连"我要死了"都没来得及说。
之前一次抓到的最硬证据是采样写在**半行中间**被截断：

```
23:38:38 up=279.74 load=0.76 0.62 0.29 mem_free=943704 uh<截断>
```

用户报告"访问 uhttpd 就会关机"。听起来像是 LuCI 触发了驱动 bug。

### 为什么之前量不到电压

AXP209 挂在 i2c-0 上，`axp20x-i2c` 早就绑上了，但 `/sys/class/power_supply/` 和
`/sys/bus/iio/devices/` 都是空的，看着像"没仪表"。关键线索在 MFD 目录下：

```
$ ls /sys/bus/i2c/devices/0-0034/
axp20x-ac-power-supply  axp20x-adc  axp20x-gpio  axp20x-pek  axp20x-regulator
```

**子设备 `axp20x-adc` 已经建好了，只差驱动**。而 SDK 内核 `.config` 里 `CONFIG_IIO=y`
（IIO 核心编译进内核，板上 `/proc/kallsyms` 能查到 `iio_device_register`），
所以**只需编 `axp20x_adc.ko` 一个模块**，不用重编内核。步骤见
`scripts/build-axp20x-adc-kmod.sh`（在官方 SDK 里用 `M=` 外部构建，注意别用
`make M=drivers/iio`，那会把一堆不相干的 IIO 驱动拖进来编不过）。

装好后：

```
$ insmod /root/axp20x_adc.ko
$ ls /sys/bus/iio/devices/
iio:device0
```

通道映射驱动源码里写死了（"acin_i is in_current0_raw and acin_v is in_voltage0_raw"），
换算系数在 `axp20x_adc_scale_voltage()/axp20x_adc_scale_current()`：

| 通道 | IIO 节点 | 系数 |
|---|---|---|
| ACIN 电压 | `in_voltage0_raw` | 1.7 mV/LSB |
| ACIN 电流 | `in_current0_raw` | 0.625 mA/LSB |
| VBUS 电压 | `in_voltage1_raw` | 1.7 mV/LSB |
| VBUS 电流 | — | 0.375 mA/LSB |
| 电池电压 | `in_voltage6_raw` | 1.1 mV/LSB |

### 量到的东西

`scripts/pmic-poll.sh` 以约 10 Hz 同时写 `/root/pmic.log`（overlay，定期 sync）和
`/dev/console`（**瞬时掉电时唯一还来得及出去的通道**，主机侧串口日志会抓到）。

空闲态：**ACIN 只有 4.41–4.49 V，约 200 mA**。5 V 供电、USB 规范下限是 4.75 V，
200 mA 就掉 0.55 V 意味着**供电路径等效内阻约 2.8 Ω**（正常适配器+短线应 <0.2 Ω）。

分级压力阶梯（每档 4–15 s）：

| 阶段 | 最低 ACIN | 最大 ACIN 电流 |
|---|---|---|
| idle | 4263 mV | 401 mA |
| TLS 握手 ×25（本地回环） | 4183 mV | 438 mA |
| 两进程压满双核 | 4159 mV | 384 mA |
| 经 RTL 从公网拉 ~11 MB | 4165 mV | 380 mA |
| 三者同时 | **4115 mV** | 402 mA |

**这一整轮都没死。** 也就是说"CPU+TLS+射频吞吐"这种一般性负载压不跨它 —— 触发条件不是
"访问量"，而是**电流边沿**。改成逐条发 LuCI 会发的调用（每条一个 MARK，落盘后 sync），
死在这里：

```
MARK q:iwinfo-rtl-info     rc=0     ← 最后落盘的成功记录
（下一条正在跑：iwinfo phy0-sta0 survey —— 让射频去做扫描）
```

串口尾部（`docs/evidence/pmic-2026-12-02-death.txt`）：

```
16:03:09 P 4445 226 2.39
16:03:09 P 3991 239 2.39      ← 100 ms 内塌 454 mV，之后串口静默
```

**电流没 spike（239 mA），是输入轨自己塌了**，AXP209 输入超出工作范围就整体关机 —— 这正好
解释"是关机而不是重启""必须重插电源""串口什么都没有了"。

### 结论与教训

* **不是 uhttpd/LuCI/驱动的错**。uhttpd 只是排到最后的那个加压者：空闲只剩 4.44 V，
  余量 200–400 mV，任何更陡的边沿（射频扫描、固件下载、Radio 上电）都会推过临界点。
  之前"死亡集中在开机 17–40 s"也是同一件事——那正是 USB 网卡下固件/射频上电的窗口。
* **判别看"最后有没有话说"**：内核死了会有 oops 或 watchdog；PMIC 关机会让日志停在半行、
  或停在最后一个电压采样上。
* **别用"一般性压力测试"给电源脱罪**。TLS+CPU+吞吐全跑一遍没死，不代表供电没问题；
  要看的是**电压绝对值**——空闲 4.44 V 本身就是病，压不压得死只取决于边沿有多陡。
* **免费仪表值得先找**：PMIC、GPU、网卡常有 ADC，只是缺一个 `insmod`。有数字在手，
  一晚上就能把"软件 vs 电气"钉死，而不是继续怀疑脚本。

### 免费的掉电记录仪：AIC 卡开机第一次枚举的 USB ID

AIC8800DC 上电默认是 **ROM-MSC 态 `a69c:5721 "Aic MSC"`**，被我们切成 WiFi 态 `2357:0147` 后才干活。
于是"这次复位到底掉没掉电"可以事后判定，不需要示波器：

| 开机第一次枚举 | 含义 |
|---|---|
| `a69c:5721` → 14 s 后 `2357:0147` | **卡掉过电**（输入轨塌到芯片复位） |
| 直接 `2357:0147` | 卡没掉电，只是 SoC 侧复位（USB 主控制器复位不影响卡的模式） |

实测：16:18、16:37、17:03 三次"神秘死机"的下次开机全是 `a69c:5721` → **确定是断电**，
不是内核 oops、不是看门狗（`sunxi-wdt timeout=16s` 根本没启）、不是 uhttpd。
而 00:36/00:43/00:51/00:57/00:59 与 16:36:12 那几次 `reboot` 都是直接 `2357` —— 对照组成立。

推论：17:03 那次 ADC 最后只读到 4481 mV 却整机断电，说明**塌陷发生在一次采样间隔（50 ms）以内**，
20 Hz 的 ADC 只抓到尾巴；随后输入自行恢复、PMIC 自动上电（恢复时间 15 s / 106 s 不等，
像电源进保护打嗝或接触不良）。所以"看电压读数判断有没有断电"是错的方法，
**要么看串口断流，要么看这张卡的枚举 ID**。

### 把输入抬到 5.49 V 之后：同一套攻击全部存活

| 阶段 | 最低 | 平均 | 最大电流 |
|---|---|---|---|
| 空载 | 4909 | 5227 | 271 mA |
| 12× 全新 HTTPS 连接 | 4906 | 5200 | 290 mA |
| 4 路并发 ×5 轮 | 4800 | 5013 | 330 mA |
| 射频扫描 ×5 | 4765 | 5178 | 281 mA |
| 30 MB HTTPS 下载 | 4634 | 5060 | 380 mA |

3644 个样本、零断流。**但线路电阻没被修好**：空载 5.22 V → 380 mA 时 4.63 V，
增量压降 0.59 V / 0.35 A ≈ **1.7 Ω 仍然在供电路径上**。5.49 V 只是把起点抬高 0.45 V，
让它跌不到悬崖。结论：**要么把输入长期固定在 5.4–5.5 V，要么把那段 1.7 Ω 换掉（线材/接插件/板上输入元件）**。

### PMIC 侧的限流嫌疑：排除

`REG 0x30 (AXP20X_VBUS_IPSOUT_MGMT) = 0x60` → VBUS 硬限流**使能**、档位 **700 mA**、ACIN 优先位 = 0。
排除理由有两条，都不需要动硬件：

1. 全程实测最大 ACIN 电流 **511 mA**，从未接近 700 mA，而塌方远早于此；
2. 这个限流是 **VBUS 侧**的，`REG 0x8b (VBUS_MON) = 0` 说明 VBUS 无电，我们从 ACIN 进。

读法（只读，绝对安全）：`cat /sys/kernel/debug/regmap/0-0034/registers`。
注意 debugfs 的 `registers` 是 **只读**（`-r--------`），要改寄存器得走 i2c-dev 或在自己的模块里
加一个用 `regmap_update_bits()` 的属性（别绕锁裸写 PMIC）。

### 为什么"输入 5.4–5.5 V"是正解而不是将就

CubieBoard 的 DC 座与 USB VBUS 是**经二极管**汇合到 AXP209 的 ACIN 的，实测固定压降 ~0.3 V；
ACIN 量程 4.1–6.75 V。所以插 5.0 V 时 PMIC 只看到 ~4.7 V，正好压在悬崖边。
经验工作点：**输入 5.50 V**（PMIC 空载 5.19–5.27 V，380 mA 满载 4.63 V，余量 ~0.65 V）。
**上限建议 5.7 V**——不是 PMIC 怕，是板上 5 V 轨的电解常用 6.3 V 耐压。
