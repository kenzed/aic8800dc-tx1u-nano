# TP-Link Archer TX1U Nano (AIC8800DC, `2357:0147`) on OpenWrt / ImmortalWrt

**Status: works.** A `$2` USB Wi-Fi dongle that upstream OpenWrt does not support at all,
running as a persistent client interface on a 2012-era Allwinner A10 board (1 GB RAM,
kernel 6.12, no DMA USB).

```
$ iw dev aic0 link
Connected to aa:bb:bb:bb:bb:bb (on aic0)
        SSID: myssid
        freq: 2437.0
$ iw dev aic0 station dump | grep bitrate
        tx bitrate:     229.4 MBit/s 40MHz HE-MCS 9 HE-NSS 1 HE-GI 0 HE-DCM 0
```

This repo contains **no driver source and no firmware binaries**. It contains:

| | |
|---|---|
| `patches/` | the ID-table / chipmatch patch that makes the in-tree packaging accept `2357:0147` |
| `package/` | an OpenWrt package recipe that builds the working (GPL-3.0) driver for any target |
| `scripts/` | boot-time bring-up: USB mode switch → module load → rename → WPA supplicant → DHCP |
| `docs/DIAGNOSIS.md` | the full debugging record, incl. **which driver/firmware combinations fail and why** |

---

## TL;DR

```sh
# 0. The dongle enumerates as a USB Mass Storage device first (a69c:5721). Switch it:
usbmode -c <(printf '%s' '{"messages":[],"devices":{"a69c:5721":{"*":{"mode":"StandardEject","msg":[]}}}}') -s
#    → now 2357:0147 ("AIC8800DC", single interface, 4 bulk endpoints)

# 1. Firmware (not redistributed here; fetched from upstream + checksum verified)
./scripts/fetch-firmware.sh /lib/firmware/aic8800DC

# 2. Driver — two options, see the matrix below
#    a) Kiborgik 6.4.3.0-patched.21   → WORKS   (package/kernel/aic8800tp)
#    b) radxa-pkg / ImmortalWrt 2026.03 + patches/100-tp-link-2357-0147.patch
#       → module loads, chip identified, firmware uploaded, then LMAC/FMAC never boots

# 3. Bring-up at boot
./scripts/install-aic-tp.sh   # installs to /usr/lib/aic-tp, /etc/init.d/aic-tp, hotplug hook
```

---

## The compatibility matrix (this is the actual finding)

Tested on ImmortalWrt 25.12.2 / kernel 6.12.103 / `arm_cortex-a8_vfpv3`, with the same
dongle on an x86_64 Ubuntu host as the control.

| driver | firmware set | result | where it dies |
|---|---|---|---|
| Kiborgik `6.4.3.0-patched.21` | 2022-08-08 build (upstream `fw/aic8800DC`) | **works** | — |
| ImmortalWrt `aic8800 2026.03.10` + our ID patch | 2025-12-05 build | fails | `Upload fmacfw_calib_*` → `Start app: 00130009` → `-110` (forced DPD calib) |
| same, `CONFIG_DPD=n CONFIG_FORCE_DPD_CALIB=n` | 2025-12-05 build | fails | `Start app: 00150000, 5` → **4 s of silence, no URB error**, then `err_lmac_reqs` |
| same, `CONFIG_DPD=n` | 2022-08-08 build | fails | `misc ram init` reads a garbage address (`0x2c01b100`) → `-EPIPE` — new driver vs old firmware |

So: **the ID table was never the hard part.** The 2026 BSP + 2025 firmware pairing is.
Same driver version string (`rwx v6.4.3.0`) on both hosts; x86 works with the old pairing,
A10 works with the old pairing too — i.e. it is *not* a USB-host problem.

---

## Why `2357:0147` needs a source patch

`aicwf_usb_chipmatch()` is a hard-coded `if/else` chain over vendor/product IDs. The usual
"just add it to the table" trick (`new_id`) **kernel-panics** this driver, and mapping the ID
to `PRODUCT_ID_AIC8800DW` returns `-ENODEV`, because `aicwf_parse_usb()` contains the only
code path that tolerates a *single*-interface device:

```c
if (chipid == PRODUCT_ID_AIC8800DC && nInterfaces != 3) {
        /* AIC8800DC change to AIC8800DW */
        chipid = PRODUCT_ID_AIC8800DW;
        continue;
}
```

Therefore `patches/100-tp-link-2357-0147.patch` maps the device to **`PRODUCT_ID_AIC8800DC`**
and lets that existing fallback run. See the patch header for the reasoning.

---

## Runtime scripts (`aic-tp`)

`aic0` is deliberately a **second interface only**: it gets an IP address and nothing else.
No default route, no DNS — so it can never take your primary uplink with it.

```sh
ping -I aic0 10.0.0.1     # works
ping -I aic0 223.5.5.5    # fails by design
# borrow it for a WAN test instead:
ip route add default via 10.0.0.1 dev aic0 table 100
ip rule add from <aic0-ip> table 100
```

Files installed:

| path | role |
|---|---|
| `/usr/lib/aic-tp/{aic_load_fw,aic8800_fdrv}.ko` | driver, kept out of `/lib/modules` |
| `/usr/sbin/aic-tp-up` | mode switch → unload vendor modules → insmod → rename → wpa → dhcp → self-check |
| `/usr/share/aic-tp/dhcp-only.sh` | udhcpc hook that only does `ip addr add` |
| `/etc/hotplug.d/usb/25-aic-tp` | plug-in trigger |
| `/etc/init.d/aic-tp` (S98) | boot fallback trigger + clean stop |
| `/etc/aic-tp/config` | SSID / interface name / key source (see `etc/aic-tp.conf`) |

The Wi-Fi key is **never stored in this repo or in the scripts**: at run time it is read from
`uci get wireless.@wifi-iface[N].key` matching your SSID, or from `/etc/aic-tp/psk`
(mode `0600`) if you set `AIC_KEY_SOURCE=file`.

---

## Gotchas that cost hours (all encoded in the scripts)

1. **A failed probe leaves the chip half-dead.** After any probe error, `chip_id` reads come
   back wrong (`chip_sub_id` silently falls back to `0`, so the driver downloads the *wrong*
   firmware generation), followed by `-EPIPE` / `can't set config #1, error -110`.
   **You must unplug/replug between experiments** — otherwise you are observing a corpse.
   `scripts/aic-probe-watch.sh` implements the "wait for a fresh insertion, probe exactly once"
   discipline that made this diagnosable. A quick re-seat is *not* enough: what recovered the
   card in practice was leaving it out of the port for ~30 s. A reboot never recovers it either,
   because VBUS stays on.
2. **No WPA3-SAE.** This driver uses `cfg80211_connect` (the 4-way handshake happens in
   firmware), so user-space SAE is impossible. The symptom is misleading:
   `CTRL-EVENT-ASSOC-REJECT bssid=00:00:00:00:00:00 status_code=1` — a *local* rejection,
   not one from the AP, and not a single SAE frame is transmitted.
   On a WPA2/WPA3-mixed AP, `key_mgmt=WPA-PSK` joins fine.
3. **`wpa_supplicant.conf` value parsing strips surrounding double quotes and does NOT
   process backslash escapes.** For a passphrase that ends in `\` (1097-byte userconfig,
   `xtal_cap` …):
   | written | supplicant sees | result |
   |---|---|---|
   | `psk="pw\\"` | `pw\\` | ❌ 4-way handshake fails |
   | `psk=pw\` | config parse dies, process exits | ❌ |
   | `psk="pw\"` | `pw\` after quote stripping | ✅ |
4. **Uninstall the vendor kmods — renaming `/etc/modules.d/` entries is not enough.**
   `kmodloader` coldplug matches `/lib/modules/*/modules.alias`, so as long as
   `kmod-aic8800-usb` is *installed*, its `aic_load_fw` loads the moment the ROM-MSC device
   appears, squats the module name, and our driver dies with `Unknown symbol get_fw_path`.
   `apk del kmod-aic8800-usb kmod-aic8800-btusb` (that also purges `aic8800-usb-firmware`;
   `rtl8192cu` survived the collateral `kmod-regmap-core` removal here, but check your own
   primary driver afterwards). Then `grep aic8800 /lib/modules/*/modules.alias` must be empty.
5. **This driver is compiled with `CONFIG_DPD=y CONFIG_FORCE_DPD_CALIB=y`** — forced on-device
   DPD calibration whose failure aborts `probe()`. If a firmware build cannot serve the
   calibration app, no combination of userconfig will save you.
6. **The firmware path knob is a module parameter, not a build flag.** `aic8800_fdrv`'s
   `CONFIG_AIC_FW_PATH` is hard-assigned to `/vendor/etc/firmware` inside its own Makefile and
   never reaches `ccflags`, so passing it on the command line silently does nothing. The path
   actually used comes from `get_fw_path()`, exported by **`aic_load_fw`**, whose `aic_fw_path`
   is a `module_param_string`:
   ```sh
   insmod aic_load_fw.ko aic_fw_path=/lib/firmware    # driver then reads /lib/firmware/aic8800DC/
   ```
   Only pre-built modules without that parameter need the `/vendor/etc/firmware` symlink
   (`aic-tp-up` detects this and falls back automatically).
7. **Never rename "the first interface that is not `aic0`".** When the probe fails, that
   heuristic picks your *primary* uplink and renames it — killing the session you are debugging
   from. Resolve the interface from sysfs via the card's own USB interface
   (`/sys/class/ieee80211/phyN/device → …/1-1:1.0`) and refuse anything carrying the default
   route. `aic-tp-up` does both.
8. **After a hard reset the dongle may stop enumerating at all** (not even as ROM-MSC). A warm
   reboot does not recover it — `reboot` leaves VBUS on; pull power.
9. **netifd will steal the radio.** A default image carries a `wifi-device` with no `path`
   plus a `mode=ap` interface (`default_radio0`, SSID `ImmortalWrt`). netifd binds that to any
   unclaimed phy — including this dongle — so the card turns into an AP bridged into `br-lan`
   and the bring-up script waits forever for an interface that netifd already renamed
   (`phy1-ap0`). Symptom: works sometimes, depending on who wins the race at boot.
   Fix: give the card its own path-matched `wifi-device` with `disabled=1` and delete the AP
   interface hanging off it (`install-aic-tp.sh` step 5 does this).

10. **Interrupted bring-up can take the whole board down, silently.** Repeatedly aborting the
    firmware download (reboot mid-transfer, unplug mid-probe) ended several times in a hard reset
    with **no oops and no panic on the console** — `bootlog` classifies it as `BOOT DIRTY`, and
    `ubus call system watchdog` shows procd holding the hardware watchdog
    (`timeout 30, frequency 5, magicclose false`), which is what fires. The upstream driver README
    warns that ARMv7 32-bit boards may hang during firmware download; this matches. So: keep a
    serial console attached, keep a reboot forensics tool that distinguishes clean from dirty
    boots, and do not debug this driver over a link that dies every time you touch it — run it as
    a *secondary* interface.

11. **A device glob that survives a USB hub.** `for d in /sys/bus/usb/devices/?-?` matches `1-1`
    but **not** `1-1.2`, so the moment the card sits behind a hub — which is precisely what you do
    when you suspect the port cannot feed it — the script reports "card not on the bus". Use `*-*`
    and keep the `[ -f "$d/idVendor" ]` filter (it drops interface dirs such as `1-1:1.0`). The
    `eject` fallback had `1-1*` hard-coded for the same reason.

12. **`flock` is the only thing standing between three concurrent instances.** The hotplug fires
    once for the ROM-MSC id and once for the WiFi id, and the init script adds a boot trigger. If
    `flock` is missing, `flock -n 9` returns 127 and the `||` branch reads that as "lock held" — the
    script exits **before it touches the driver**: no module, no phy, and the log claims another
    instance is running. `aic-tp-up` now checks `command -v flock` and falls back to a `mkdir` lock.

13. **Before you blame the driver for a silent reset, weigh the power supply.** A reset with no oops,
    no panic and no console output at all — including one observed at `uptime 0.0`, i.e. inside early
    kernel init where neither a module nor any userspace could possibly be involved — is electrical,
    not software. On a single-5V-rail board (Cubieboard A10) the deaths clustered at 20–40 s of
    uptime: the window where both attached dongles download firmware and switch their radios on.
    Cheap discriminators, in order: boot with the dongle out; boot with it behind a **powered** hub;
    count how many times per boot the interface is actually created (`renamed from wlan0`) — a count
    of 1 means your own script is not hammering the device. Every brownout is also an unclean
    unmount (`FAT-fs: Volume was not properly unmounted`), so move the log off `/tmp` while hunting
    (`AIC_LOG=/root/aic-tp.log`) — a reset otherwise erases exactly what you needed to read.

14. **BusyBox `sed` does not accept `\{0,1\}`** — it fails with `Invalid contents of {}` and
    returns nothing, so a config reader written as
    `sed -n 's/^OPT="\{0,1\}\(...\)"\{0,1}/\1/p'` silently yields an empty string and the script
    quietly falls back to its built-in default (this sat in the hotplug handler for a long time,
    which is why `AIC_IFNAME` never had any effect there). Read values as
    `grep '^OPT=' f | head -1 | sed 's/^[^=]*=//; s/^"//; s/"$//'`.

15. **A wedged chip does not come back when you re-load the driver — reset the USB port.**
    After a hung scan or a failed probe the netdev disappears and `rmmod`+`insmod` will *not*
    recreate it; a warm reboot does not help either, because `reboot` leaves VBUS on. What works
    (4/4 on this board) is a real port reset:

    ```sh
    rmmod aic8800_fdrv aic_load_fw
    echo 0 > /sys/bus/usb/devices/1-1/authorized; sleep 3
    echo 1 > /sys/bus/usb/devices/1-1/authorized; sleep 8
    ```

    The chip re-enumerates (`Product: AIC8800DC`) and the probe runs from scratch. **Skip the
    `rmmod` and you reproduce the famous failure on the next probe**:
    `bin upload fail: 180000, err:-32` → `err_lmac_reqs` → `probe failed with error -1`. If even
    the port reset fails, the chip needs a genuine power-off (tens of seconds), not a reboot.
    `aic-tp-up` does this itself as a fallback before giving up.

16. **Do not trust `iw dev` on this driver.** The nl80211 wiphy dump can return *nothing* while
    the netdev is alive and associated, so interface discovery built on `iw dev` reports "no
    interface was created" for an interface that is sitting right there. Discovery order that is
    immune to this: `$IF` already exists → diff a `/sys/class/net` snapshot taken before we
    `insmod` → only then `iw dev`.

17. **This image has no `timeout` applet** (`command -v timeout` → not found). Anything that can
    hang — above all the warm-up `iw dev <if> scan` this driver needs — must be backgrounded with
    a hand-rolled killer subshell, **and** launched with `9>&-`, otherwise it also inherits the
    lock fd (see next item's neighbour).

18. **A `flock` fd is inherited by every child, including daemons.** The script guards against
    three concurrent triggers with `exec 9>/tmp/aic-tp.lock; flock -n 9`, but `wpa_supplicant -B`
    and `udhcpc -b` happily inherited fd 9 and kept the lock forever: after one successful
    bring-up, every later trigger logged "another instance running" until reboot. Verified with a
    `/proc/*/fd/9` scan (holders were `wpa_supplicant` and `udhcpc`), fixed with `9>&-`, re-verified
    empty. Check inherited fds whenever a script "thinks" another instance is running.

19. **Verify your deploys, and keep a path to the board that does not depend on the card under
    test.** The single biggest time sink in this whole exercise was a `scp` whose output was sent
    to `/dev/null`: the helper resolved the board over an interface that had already been
    unplugged, so every push for hours had been silently failing while I "tested the new script".
    md5 both sides. For the AIC8800DC specifically, debug it over a *second* radio (any cheap
    8188CUS as a netifd-managed `sta` on a separate `wwan` network) or over the serial console —
    restarting its bring-up necessarily tears down the channel you are logged in through, and an
    ssh session that dies mid-script leaves the interface half-configured.

## CI

`.github/workflows/ci.yml` has two jobs:

* **`sanity`** (must pass) — parses every script under `dash` *and* `busybox sh`, and enforces
  the rules this board taught us so they cannot silently regress: no BusyBox-invalid `\{0,1\}`
  regexes, no `timeout` (the image has no such applet), every long-lived daemon launched with
  `9>&-` so it cannot inherit the `flock` fd, USB enumeration globs wide enough for hub paths,
  the `2357 0147` id present in both the patch and the Makefile table, no firmware or `.ko`
  binaries committed, and the upstream PR link alive.
* **`kmod-sdk`** (`continue-on-error`) — tries to build the package against released
  ImmortalWrt SDKs. It currently **cannot succeed, for a structural reason**: an official SDK
  ships neither `package/kernel/mac80211` (its package scan does not even know `kmod-cfg80211`:
  `WARNING: ... has a dependency on 'kmod-cfg80211', which does not exist`) nor the staged
  `mac80211-backport/{autoconf.h,backport.h}` headers. An external mac80211 driver therefore
  needs a full source tree (or a tree that first produces the backport headers) — which is how
  this package is actually built and on-target verified. The job is kept so that a future SDK
  that does ship them is noticed immediately.

20. **`aic0` is not a netifd interface, so it belongs to no firewall zone — and the global
    default is REJECT.** `dropbear` listens on `0.0.0.0:22` and `uhttpd` on `0.0.0.0:443`, yet
    from the `aic0` side everything (SSH, HTTPS, even ICMP echo) is refused, because
    `nft list chain inet fw4 input` only jumps for interfaces fw4 knows:

    ```
    iifname "br-lan"    jump input_lan
    iifname "phy0-sta0" jump input_wan     # ← no aic0 line at all
    ```

    with `firewall.@defaults[0].input='REJECT'`. Do not blame AP client isolation for an
    unreachable IP on `aic0`; check for the missing `iifname` line first. Opening only the
    management ports is done with `etc/firewall.user` (kept out of the zone model on purpose —
    a zone would mean handing `aic0` to netifd, which this project deliberately does not).

21. **fw4 does not run `/etc/firewall.user` unless you ask three times.** Not since fw4: the
    file needs a `config include` section in `/etc/config/firewall`, *and* `option type
    'script'`, *and* `option fw4_compatible '1'`. Missing any one of them the include is
    silently skipped, with only a one-line note in fw4's output:

    ```
    [!] Section @include[0] is not marked as compatible with fw4, ignoring section
    [!] Section @include[0] requires 'option fw4_compatible 1' to be considered compatible
    [!] Section @include[0] option 'reload' is not supported by fw4
    ```

    `option reload` is *not* supported in this fw4 — drop it. Make the script idempotent,
    because it runs on every firewall start/reload/restart; verify by counting the rules after
    two restarts rather than after one.

22. **Three `nft` CLI traps on this image.** (a) `comment` must come *after* the verdict —
    `... comment "x" accept` is a syntax error. (b) The CLI re-parses its argv joined by
    spaces, so shell quotes vanish: write `comment '"text"'` (or use `nft -f -`). (c) A rule
    whose `iifname` names an interface that does not exist yet loads fine (`rc=0`) and starts
    matching as soon as the interface appears — so a boot-time firewall snippet does *not* need
    to wait for the interface, which is the only reason this ordering question was worth testing.

23. **LuCI answers HTTP 403 *with a fully rendered login page* when you are not authenticated.**
    That is normal. `curl -o /dev/null -w '%{http_code}'` therefore reports 403 for a perfectly
    healthy LuCI; look at the body (`name="luci_password"`) before concluding anything is broken.
    (A `lua_prefix` pointing at a nonexistent `/usr/lib/lua/luci/sgi/uhttpd.lua` next to the real
    `ucode_prefix` is untidy and worth deleting, but it is not what causes the 403.)

24. **"Accessing LuCI shuts the board down" was the power supply, and the AXP209 ADC proves it.**
    The board dies *powered off* (needs a replug) with no oops, no `Call Trace`, no watchdog
    reset and no `Power down` message. The MFD had already created the ADC sub-device
    (`ls /sys/bus/i2c/devices/0-0034/` shows `axp20x-adc`), and the shipped kernel has
    `CONFIG_IIO=y`, so one `insmod` of a self-built `axp20x_adc.ko` turns the PMIC into a
    voltmeter (`scripts/build-axp20x-adc-kmod.sh`, `scripts/pmic-poll.sh`). Measured: **idle
    ACIN = 4.41–4.49 V at ~200 mA** (≈2.8 Ω of source+path resistance; USB's floor is 4.75 V),
    TLS + both cores + an 11 MB download together only reach 4115 mV and do *not* kill it —
    and then a radio survey drops the rail 454 mV in 100 ms and the log stops dead:

    ```
    16:03:09 P 4445 226 2.39
    16:03:09 P 3991 239 2.39      ← then silence, board powered off
    ```

    Current did not spike, the *rail* collapsed → PMIC shut down. General-purpose stress tests
    will not convict a weak supply; the absolute voltage will. See
    `docs/DIAGNOSIS.md`（判别"关机"是电源还是软件）for the full method.

---

## Limitations

* 2.4 GHz only (`is 5g support = 0`), 802.11ax-capable rates on a good AP.
* Third-party-maintained driver (`6.4.3.0-patched`); do not make it your only uplink until it
  has survived a week of your real traffic.
* `iw dev aic0 get power_save` → `Not supported` (driver does not implement it).
* WPA3-SAE: no (see above).

## Upstream

* `patches/100-tp-link-2357-0147.patch` is written against the OpenWrt/ImmortalWrt
  `package/kernel/aic8800` layout and is meant to be upstreamed there — those packages
  currently have zero hits for `2357`, `0147` or `TP-Link`.
* The `err_lmac_reqs` result for the 2026 BSP is reproducible; the useful bug report is
  "forced DPD calib + `Start app: 00150000` never answered on a single-interface DC variant".

## Attribution & license

* Driver sources: [xtp-Kiborgik/aic8800dc-linux-patched](https://github.com/xtp-Kiborgik/aic8800dc-linux-patched)
  and [radxa-pkg/aic8800](https://github.com/radxa-pkg/aic8800), both GPL-3.0 (see `NOTICE`).
* Our patches, recipes and shell scripts: GPL-3.0-or-later (`LICENSE`).
* **Firmware is not included and not redistributed.** It is fetched by
  `scripts/fetch-firmware.sh` from the upstream repository and checksum-verified;
  its own redistribution terms are Aicsemi's.

25. **射频发射功率能直接杀板子**：AP 允许 RTL 用到 30 dBm、驱动按 20 dBm 发。浏览器经 WiFi 打开 LuCI
    （射频突发 + TLS 握手的 CPU 突发）实测 **17 秒后整机掉电**；`iw phy phy0 set txpower fixed 1000` 钉到
    10 dBm 后，同样的点击（峰值电流反而更高，511 vs 344 mA、电压跌到 3.74 V）连点十几次不死。
    **决定生死的是 di/dt，不是电流幅值。** 已固化为 `/etc/hotplug.d/net/26-txlimit`。
26. **别把某个 ADC 读数当"死亡阈值"**：曾记录死前 3991 mV，后来在 3740 mV 存活。15 Hz 采样 + AXP209 ADC
    积分看不到真实谷底，只能用趋势和"是否断流"。
27. **仪表自己会改变被测系统**：本次同时跑了 3 个采样器实例（其中一个是 `sleep 0.04` 不生效造成的空转循环），
    串口叠加 103 Hz、loadavg 2.5，把空闲电压从 4.68 V 拖到 4.38 V —— 深跌落里混着我自己的贡献。
    采样器必须**单实例**（pidfile 守卫）、且**用内建 `read` 代替 fork `cat`**。
    同理，"空闲时段"要先确认没人操作：我曾把"用户正在点 LuCI"误记成 `idle`，差点得出反了的结论。
28. **不能用"没开 ICMP 的接口"判生死**：aic0 默认只放 22/443，`ping .226` 必然 100% 丢包 ——
    本次因此两次把活得好好的板子判成"死了"（串口采样明明还在走）。判活只有两条可靠通道：
    **串口采样是否还在刷新**，或 `nc -z <ip> 22`。现在 aic0 已放开 echo-request（`etc/firewall.user`），
    因为人一定会顺手 ping，别留陷阱。
29. **串口取输出的两个坑**：(a) BusyBox 控制台输出会和采样行拼在同一行，过滤正则**必须锚定**
    （`grep -v " S [0-9]+ …"` 不锚定会把带提示符的输出一起吞掉，看着像"命令没反应"）；
    可靠做法是让输出自带标记：`cmd 2>&1 | sed "s/^/>>/"`，再 `grep ">>"`。
    (b) 控制台可能被 getty 登出，喂命令前要先确认在 shell 里（`tools/ser-exec.sh` 已处理）。

## 让 AIC 当唯一上联（拔掉另一张无线网卡之前先做这个）

默认 `AIC_UPLINK=0`：aic0 只拿地址，绝不装默认路由、不写 DNS —— 它是"第二张网卡"。
要让它当家，跑 `scripts/migrate-to-uplink.sh`（幂等），它会：

1. 打开 `AIC_UPLINK=1`（`/etc/aic-tp/config`）；
2. `dhcp-only.sh` 改为**同时读配置文件**，在 bound/renew 时装默认路由（`AIC_METRIC`）
   并把 DHCP 下发的 DNS 写进 `/tmp/resolv.conf.d/resolv.conf.auto` 后 SIGHUP dnsmasq；
3. `etc/firewall.user` 补 3 条：lan→aic0 转发、**aic0→lan 回程 established**、`masquerade`
   （aic0 不在任何 fw4 zone，回程那条缺了就"能出去回不来"，表现为全网不通）；
4. 清掉与旧上联绑定的历史项：`network.lan.gateway`（metric 0 会踢掉 aic0 的默认路由）、
   `network.lan.dns`（否则 netifd 一有事件就把我们写的上游覆盖掉）、RTL 的 radio/wifi-iface。

**判活要分层，别只用一个探针。** 今天连续三次判错：
`ping` 打不到没开 ICMP 的接口（≠ 死机）；`ping 114.114.114.114` 不通是因为这网络里 DNS 回
fake-IP（198.18.0.0/15）说明有透明代理，它普遍**不响应外网 ICMP**，而 TCP 一切正常。
可靠的判据是 `uclient-fetch http://captive.apple.com/hotspot-detect.txt`（68 字节）
+ `https://api.github.com`。整机生死只能看**串口采样还在不在刷新**。
30. **判断一次复位是不是掉电，看 AIC 卡开机枚举的 USB ID**：`a69c:5721`=掉过电（ROM 出厂态），
    直接 `2357:0147`=只是 SoC 复位。这是本方案自带的免费掉电记录仪，比看电压读数可靠得多
    ——实测有一次 ADC 只读到 4.48 V 却整机断电，因为塌陷快于 50 ms 采样间隔。
31. `aic8800_fdrv.ko` **没有任何模块参数**（`modinfo | grep -c ^parm` = 0），所以 AIC 侧没有功率旋钮；
    `iw phy set txpower` 能执行但读不回来。`iw phy X get txpower` 这条命令根本不存在（会打整页 usage）。
32. **遥测通道要选断电也不丢数据的方向**：写板上文件（硬断电页缓存全没）、UDP 推主机（工作站防火墙挡外部入站）
    都不行。最终方案：**板子起一个 TCP 服务把样本当流吐出来，主机连上去收**（出站不受限），
    而且"连接断开"本身就是最硬的黑屏标记。见 `tools/pmic-stream.py` + `tools/pmic-collect.py`。
    注意 TCP 要开 `TCP_NODELAY`，否则攒包就把时间分辨率攒没了。
33. **pkill -f 会反噬**：`pkill -f xxx.py` 匹配的是整条 cmdline，而我这一整串命令本身就是父 shell 的
    cmdline、里面就带着 `xxx.py` —— 自杀（rc=143）。要么用 pidfile，要么按 `ps` 字段精确挑。

## 板载 line-in（Allwinner A10 codec）

```sh
apk add kmod-sound-soc-sunxi alsa-utils      # 版本必须等于 uname -r
/etc/init.d/sun4ilinein enable && /etc/init.d/sun4ilinein start
arecord -D hw:0,0 -f S16_LE -r 48000 -c 2 -d 5 /tmp/x.wav
```

- **不用改设备树**：`/proc/device-tree/soc/codec@1c22c00` 本来就是 `status="okay"`，只是驱动没装。
- **模块会自启，混音器不会**：`/etc/modules.d/65-sound-soc-sunxi` 由 kmod 包写入，
  但 `Line Playback Switch` 每次开机都是 `off` —— 表现是"声卡在、录出来全零"。
  所以有 `scripts/sun4ilinein.init` + `etc/linein.conf`（boost 0–7 = −12…+9 dB）。
- 找声卡用 **id**（`amixer -c sun4icodec`），别写 `-c0`；注意 `/proc/asound` 下目录名是 `card0`
  而不是 `0`（上一版 `find` 用 `[0-9]*` 因此"声卡不存在"，实测踩到）。
- 用 `find -L /proc/device-tree` —— `/proc/device-tree` 是符号链接，`find` 默认不跟随，
  否则会得出"设备树里没有 codec"的错误结论。

## FM 直播链路（RTL-SDR → MP3 → Google Home）

同一块板子顺手干的另一件事：把 RTL2832U 收到的一段调频广播解调、编码，用 Chromecast
推到 Google Home Mini。完整说明与全部踩坑见 **[`docs/fm-streaming.md`](docs/fm-streaming.md)**，
这里只留最值钱的三条：

* **768 kbps 裸 PCM 推不动，不是带宽问题。** Home Mini 在 2.4 GHz 按 beacon 休眠，
  裸 PCM 时接收缓冲撑不过一个睡眠周期（实测 40 s 墙钟里 `currentTime` 只走 11 s，
  反复 `PLAYING↔BUFFERING`）。板上转成 128 kbps CBR MP3 后 60 s 内零次 BUFFERING。
  排除法证据（`tx retries=0`、CPU、电压、USB 事件）都在文档里。
* **`-compression_level` 语义是反的。** FFmpeg 把它直接传给 `lame_set_quality()`：
  **0 = 最慢最高质，9 = 最快最低质**。这块板**只有一个核在线**
  （`/sys/devices/system/cpu/online` = `0`），整条链本来把单核吃到 ~90%；
  独占实测 level 9 → 编码占 24%（不传 ≈ 38%），`idle` 从 7% 回到 20%。
* **"流停了"几乎全是自家代码。** 四个真 bug：`BufferedReader.read()` 阻塞把看门狗整条打死、
  `q.put()` 无超时留下抱设备的孤儿、**写空 chunk 等于宣告 chunked 流结束**、
  以及一个写死 1800 s 的"时间副本"（每 30 分钟自杀一次）。都不是供电。

> ⚠ **全网只能有一个 Cast sender**：`LOAD` 会重置会话，两个 sender 必然互相打断。
> 用板上的 `cast-push` 之前，先 `systemctl --user disable --now cast-keep.service`。

新增文件：

| 文件 | 作用 |
|---|---|
| `scripts/fm-http.py` | `rtl_fm → ffmpeg(libmp3lame) → chunked HTTP`，带看门狗、静音顶替、`/health`、`reap_strays()` 设备独占、默认拒绝被 `curl` 接管 |
| `scripts/fm-http.init`、`scripts/pmic-stream.init` | 板上 procd 常驻（`respawn 3600 5 0`；配置 `/etc/fm-http.conf`、`/etc/pmic-stream.conf`）|
| `tools/cast/*.js` | Cast 侧：`cast-play`（LOAD + 恢复音量）、`cast-keep`（**按 `currentTime` 进度判死活** + 换 IP 后自动发现）、`cast-vol`、`cast-cmd`、`cast-poll`、`cast-reboot` |
| `tools/systemd/*.service` | 主机侧 user unit；配 `loginctl enable-linger` 后**不登录也开机起** |
| `scripts/castpush.py`、`scripts/cast-push.init` | **板上纯 Python sender**：主机可以完全下线（协议手写，见 `docs/fm-streaming.md`）|

验收（都是实测）：`kill -9` 任一进程 → 6 s 复活；**真断电 240 s → 约 5 分钟全链路自愈，零人工**。
