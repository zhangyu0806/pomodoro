#!/usr/bin/env bash
set -euo pipefail

# 下载并配齐番茄钟所需字体（英文 woff2 + 中文 subset），字体不进仓库。
# clone 后跑一次即可。中文 subset 需要 fonttools（脚本会提示安装方式）。
#
# 用法：./scripts/setup-fonts.sh

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$SCRIPT_DIR/.."
PUB="$ROOT/public/fonts"
RAW="$(mktemp -d)"
mkdir -p "$PUB"
trap 'rm -rf "$RAW"' EXIT

GEIST="https://github.com/vercel/geist-font/raw/main/packages/next/dist/fonts"

dl() {
  local url="$1" out="$2"
  [[ -f "$out" ]] && { echo "  已存在: $(basename "$out")"; return; }
  echo "  下载: $(basename "$out")"
  curl -sL --max-time 120 -o "$out" "$url"
}

echo "[fonts] 英文字体 -> $PUB"
dl "$GEIST/geist-sans/Geist-Regular.woff2"  "$PUB/Geist-Regular.woff2"
dl "$GEIST/geist-sans/Geist-Medium.woff2"   "$PUB/Geist-Medium.woff2"
dl "$GEIST/geist-sans/Geist-SemiBold.woff2" "$PUB/Geist-SemiBold.woff2"
dl "$GEIST/geist-mono/GeistMono-Regular.woff2" "$PUB/GeistMono-Regular.woff2"

if [[ ! -f "$PUB/Satoshi-Variable.woff2" ]]; then
  echo "[fonts] Satoshi (Fontshare)"
  curl -sL --max-time 120 -o "$RAW/satoshi.zip" "https://api.fontshare.com/v2/fonts/download/satoshi"
  unzip -o -q "$RAW/satoshi.zip" -d "$RAW"
  found="$(find "$RAW" -iname '*Variable.woff2' | head -1 || true)"
  [[ -n "$found" ]] && cp "$found" "$PUB/Satoshi-Variable.woff2" && echo "  Satoshi-Variable.woff2 ok"
fi

if [[ ! -f "$PUB/SmileySans-Oblique.woff2" ]]; then
  echo "[fonts] 得意黑 Smiley Sans (brutalist preset)"
  curl -sL --max-time 120 -o "$RAW/smiley.zip" \
    "https://github.com/atelier-anchor/smiley-sans/releases/download/v2.0.1/smiley-sans-v2.0.1.zip"
  unzip -o -q "$RAW/smiley.zip" -d "$RAW"
  cp "$RAW/SmileySans-Oblique.ttf.woff2" "$PUB/SmileySans-Oblique.woff2" && echo "  SmileySans-Oblique.woff2 ok"
fi

echo "[fonts] 中文原始字体（下载后 subset）"
dl "https://github.com/lxgw/LxgwWenKai/releases/download/v1.520/LXGWWenKai-Regular.ttf" \
   "$RAW/LXGWWenKai-Regular.ttf"
dl "https://github.com/notofonts/noto-cjk/raw/main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf" \
   "$RAW/NotoSansSC-Regular.otf"
dl "https://github.com/notofonts/noto-cjk/raw/main/Serif/SubsetOTF/SC/NotoSerifSC-Regular.otf" \
   "$RAW/NotoSerifSC-Regular.otf"
dl "https://github.com/woods-marshes/chat-multiplatform/raw/main/core/ui/src/commonMain/composeResources/font/MiSans-Regular.ttf" \
   "$RAW/MiSans-Regular.ttf"

echo "[fonts] subset 中文（扫 src 实际用字）"
"$SCRIPT_DIR/subset-exact.sh" "$RAW/LXGWWenKai-Regular.ttf" "$ROOT/src" "$PUB/LXGWWenKai.subset.woff2"
"$SCRIPT_DIR/subset-exact.sh" "$RAW/NotoSansSC-Regular.otf" "$ROOT/src" "$PUB/NotoSansSC-Regular.subset.woff2"
"$SCRIPT_DIR/subset-exact.sh" "$RAW/NotoSerifSC-Regular.otf" "$ROOT/src" "$PUB/NotoSerifSC-Regular.subset.woff2"
"$SCRIPT_DIR/subset-exact.sh" "$RAW/MiSans-Regular.ttf" "$ROOT/src" "$PUB/MiSans-Regular.subset.woff2"

echo "[fonts] 完成。字体在 $PUB。改了中文文案后请重跑本脚本，否则新增字会回退系统字体。"
