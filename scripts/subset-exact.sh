#!/usr/bin/env bash
set -euo pipefail

# 用法：./scripts/subset-exact.sh 字体文件 源码目录 [输出.woff2]
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$SCRIPT_DIR/setup-fonts.sh" subset "$@"
