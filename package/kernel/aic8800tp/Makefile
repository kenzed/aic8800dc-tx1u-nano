# Aicsemi AIC8800DC Wi-Fi USB — Kiborgik patched driver, packaged for OpenWrt/ImmortalWrt
#
# 为什么单独做一个包：官方 package/kernel/aic8800（radxa-pkg 那份）在这块
# TP-Link Archer TX1U Nano (USB ID 2357:0147) 上起不来 —— 见 ../docs/DIAGNOSIS.md。
# 这份用 Kiborgik/aic8800dc-linux-patched，实测可用。
#
# 本包只编译驱动，**不打固件**（固件版权属 Aicsemi，请用 fetch-firmware.sh 取）。
#
# 用法：
#   cp -r package/kernel/aic8800tp <SDK>/package/kernel/
#   make package/kernel/aic8800tp/{download,compile}
#
# 注意：这里故意不设 AUTOLOAD —— 开机加载顺序由 /etc/init.d/aic-tp 控制，
# 它需要先卸掉厂商 aic_load_fw（重名会抢符号）。

include $(TOPDIR)/rules.mk
include $(INCLUDE_DIR)/kernel.mk

PKG_NAME:=aic8800tp
PKG_VERSION:=6.4.3.0-patched.21
PKG_RELEASE:=1

PKG_SOURCE_PROTO:=git
PKG_SOURCE_URL:=https://github.com/Kiborgik/aic8800dc-linux-patched
# 实测通过的 commit（上游 main，2026-11-13）
PKG_SOURCE_VERSION:=6ef22608cfb3a765783718926c08e28bde32c87f
PKG_SOURCE_DATE:=2026-11-13
PKG_SOURCE_SUBDIR:=$(PKG_NAME)-$(PKG_VERSION)
PKG_SOURCE:=$(PKG_NAME)-$(PKG_VERSION)-$(PKG_SOURCE_DATE).tar.gz
PKG_BUILD_DIR:=$(BUILD_DIR)/$(PKG_SOURCE_SUBDIR)

PKG_LICENSE:=GPL-3.0-or-later
PKG_LICENSE_FILES:=LICENSE
PKG_MAINTAINER:=$(shell git config user.name 2>/dev/null || echo unknown)

PKG_BUILD_DEPENDS:=mac80211

include $(INCLUDE_DIR)/package.mk

define KernelPackage/aic8800tp-usb
  SUBMENU:=Wireless Drivers
  TITLE:=Aicsemi aic8800DC Wi-Fi USB (TP-Link 2357:0147 patched)
  DEPENDS:=+kmod-cfg80211 +@DRIVER_11N_SUPPORT +@DRIVER_11AC_SUPPORT +@DRIVER_11AX_SUPPORT
  FILES:= \
	$(PKG_BUILD_DIR)/drivers/aic8800/aic_load_fw/aic_load_fw.ko \
	$(PKG_BUILD_DIR)/drivers/aic8800/aic8800_fdrv/aic8800_fdrv.ko
endef

# OpenWrt 的 mac80211 来自 backports，外部驱动必须用 backports 的头文件，
# 否则 cfg80211 符号一个都解析不到（SDK 内核树里没有 cfg80211）。
NOSTDINC_FLAGS:= \
	$(KERNEL_NOSTDINC_FLAGS) \
	-I$(PKG_BUILD_DIR) \
	-I$(PKG_BUILD_DIR)/drivers/aic8800 \
	-I$(STAGING_DIR)/usr/include/mac80211-backport \
	-I$(STAGING_DIR)/usr/include/mac80211-backport/uapi \
	-I$(STAGING_DIR)/usr/include/mac80211 \
	-I$(STAGING_DIR)/usr/include/mac80211/uapi \
	-include backport/autoconf.h \
	-include backport/backport.h \
	-DBUILD_OPENWRT

define Build/Compile
	+$(KERNEL_MAKE) M="$(PKG_BUILD_DIR)/drivers/aic8800" \
		NOSTDINC_FLAGS="$(NOSTDINC_FLAGS)" \
		CONFIG_AIC_FW_PATH="/lib/firmware" \
		CONFIG_PLATFORM_UBUNTU=n \
		CFG80211_HDR="$(STAGING_DIR)/usr/include/mac80211/net/cfg80211.h" \
		modules
endef

$(eval $(call KernelPackage,aic8800tp-usb))
