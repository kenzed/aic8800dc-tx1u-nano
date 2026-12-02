#!/bin/sh
# 给 AXP209 造一个"电压表"。
#
# 为什么要它：板子会"关机"（整机断电、必须重插电源），串口没有任何 oops/Call Trace/
# watchdog/"Power down"/thermal 输出。要区分"软件搞死了自己"和"输入电压塌了"，
# 唯一办法是在死的那一刻还在量输入电压。AXP209 自带 ADC（ACIN 电压/电流、VBUS 电压/电流、
# 电池电压/电流、PMIC 温度），但官方镜像里没有 axp20x-adc 驱动 —— 有意思的是 MFD 早就把
# 子设备建好了：
#
#   $ ls /sys/bus/i2c/devices/0-0034/
#   axp20x-ac-power-supply  axp20x-adc  axp20x-gpio  axp20x-pek  axp20x-regulator
#
# 也就是"只差一个驱动"。而内核里 IIO 核心是编译进去的（SDK 内核 .config: CONFIG_IIO=y，
# 板上 /proc/kallsyms 里能看到 iio_device_register 等符号），所以只要编 axp20x_adc.ko
# 这一个模块，不用重编内核、不用 kernel_menuconfig、不用 iio-core 包。
#
# 用法：
#   SDK=/path/immortalwrt-sdk-25.12.2-sunxi-cortexa8_... ./build-axp20x-adc-kmod.sh [同版本内核源码树]
#
# 装到板上：
#   scp axp20x_adc.ko root@board:/root/ && ssh root@board insmod /root/axp20x_adc.ko
#
# 通道（驱动源码里写死了：acin_i 是 in_current0_raw，acin_v 是 in_voltage0_raw）：
#   ACIN 电压 1.7 mV/LSB、VBUS 电压 1.7 mV/LSB、电池电压 1.1 mV/LSB、GPIO 0.5 mV/LSB
#   ACIN 电流 0.625 mA/LSB、VBUS 电流 0.375 mA/LSB、电池充/放电 0.5 mA/LSB
set -e

SDK=${SDK:?请设 SDK=<ImmortalWrt SDK 路径>}
SUBTARGET=${SUBTARGET:-linux-sunxi_cortexa8}
KERNEL_SRC=${1:-}

KDIR=$(ls -d "$SDK"/build_dir/target-*/"$SUBTARGET"/linux-* 2>/dev/null | head -1)
[ -n "$KDIR" ] && [ -d "$KDIR" ] || { echo "找不到 SDK 内核构建树（SUBTARGET=$SUBTARGET）"; exit 1; }
KV=$(basename "$KDIR")
TC=$(ls -d "$SDK"/staging_dir/toolchain-*/bin 2>/dev/null | head -1)
[ -n "$TC" ] || { echo "找不到 toolchain，先在 SDK 里 make 一次"; exit 1; }
CROSS=$(ls "$TC" | grep -E -- '-gcc$' | head -1 | sed 's/-gcc$//')

if [ -f "$KDIR/drivers/iio/adc/axp20x_adc.c" ]; then
	F="$KDIR/drivers/iio/adc/axp20x_adc.c"
elif [ -n "$KERNEL_SRC" ] && [ -f "$KERNEL_SRC/drivers/iio/adc/axp20x_adc.c" ]; then
	F="$KERNEL_SRC/drivers/iio/adc/axp20x_adc.c"
else
	echo "没有 axp20x_adc.c：SDK 树里没有，也没给同版本内核源码路径"
	echo "（本板内核是 $KV，源码版本必须一致）"
	exit 1
fi

OUT=$(pwd)/axpmod-$$
mkdir -p "$OUT"
cp "$F" "$OUT/axp20x_adc.c"
printf 'obj-m := axp20x_adc.o\n' > "$OUT/Makefile"

echo "内核构建树: $KDIR ($KV)"
echo "源文件:     $F"
echo "交叉编译:   $CROSS-"
STAGING_DIR="$SDK/staging_dir" PATH="$TC:$PATH" \
	make -C "$KDIR" ARCH=arm CROSS_COMPILE="$CROSS-" M="$OUT" modules

ls -l "$OUT/axp20x_adc.ko"
echo
echo "✓ 产物: $OUT/axp20x_adc.ko"
echo "  板子内核必须是 $KV（uname -r 核对），然后："
echo "    scp $OUT/axp20x_adc.ko root@board:/root/"
echo "    ssh root@board 'insmod /root/axp20x_adc.ko; ls /sys/bus/iio/devices/'"
echo "  读数与采样见 scripts/pmic-poll.sh"
