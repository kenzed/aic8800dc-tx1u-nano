#!/bin/sh
# 取 AIC8800DC 固件（本仓库不内置，版权属 Aicsemi），逐个校验 SHA-256。
# 用法: ./fetch-firmware.sh [目标目录=/lib/firmware/aic8800DC]
set -e
UP="https://raw.githubusercontent.com/Kiborgik/aic8800dc-linux-patched/main/fw/aic8800DC"
DEST="${1:-/lib/firmware/aic8800DC}"
SUMS="$(dirname "$0")/../fw/SHA256SUMS"
[ -f "$SUMS" ] || { echo "缺 fw/SHA256SUMS"; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "需要 curl（或把 wget 改一下）"; exit 1; }

mkdir -p "$DEST"
ok=0; bad=0
while read -r want name; do
  [ -n "$name" ] || continue
  out="$DEST/$name"
  if [ -f "$out" ] && [ "$(sha256sum "$out" | cut -d' ' -f1)" = "$want" ]; then
    echo "  = $name (已在，校验通过)"; ok=$((ok+1)); continue
  fi
  curl -fsSL "$UP/$name" -o "$out" || { echo "  ✗ 下载失败 $name"; bad=$((bad+1)); continue; }
  got=$(sha256sum "$out" | cut -d' ' -f1)
  if [ "$got" = "$want" ]; then echo "  ✓ $name"; ok=$((ok+1))
  else echo "  ✗ $name 校验不符: $got ≠ $want"; bad=$((bad+1)); fi
done < "$SUMS"

echo "完成：$ok 个通过，$bad 个失败 → $DEST"
[ $bad -eq 0 ]
