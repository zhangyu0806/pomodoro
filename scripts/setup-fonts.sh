#!/usr/bin/env bash
set -euo pipefail

# Existing macOS/Linux entry point. Windows can run python scripts/fonts.py.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for python in "$SCRIPT_DIR/../.venv/bin/python" "$SCRIPT_DIR/../.venv/Scripts/python.exe" python python3; do
  if "$python" -c 'import sys; sys.exit(sys.version_info.major != 3)' 2>/dev/null; then
    exec "$python" "$SCRIPT_DIR/fonts.py" "$@"
  fi
done
echo '需要 Python 3 才能安装可选字体。' >&2
exit 1
