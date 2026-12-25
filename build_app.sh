#!/usr/bin/env bash
# 打包脚本：将本地媒体查重工具打包为 macOS 独立 .app
# 用法：bash build_app.sh
#
# 会自动处理两个坑（详见 README「打包三个坑」）：
#   1. 源码位于含中文/空格的目录时，自动迁移到 /tmp/md_build 打包再回传产物
#      （PyInstaller 解析 Qt 插件目录按 C locale 处理路径，非 ASCII 会变乱码）；
#   2. 复制过来的 venv 里 bin/pyinstaller 等脚本的 shebang 仍指向旧路径，
#      因此始终用 `python -m PyInstaller` 调用，不直接执行 bin/pyinstaller。
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
VENV="$SRC/.venv"

if [ ! -x "$VENV/bin/python" ]; then
  echo "缺少虚拟环境：$VENV" >&2
  echo "请先执行：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

# 判定路径是否「纯 ASCII 且无空格」
if printf '%s' "$SRC" | LC_ALL=C grep -q '[^!-~]'; then
  RELOCATE=1
else
  RELOCATE=0
fi

if [ "$RELOCATE" = "1" ]; then
  BUILD=/tmp/md_build
  echo "==> 源码路径含中文或空格，迁移到 $BUILD 打包"
  rm -rf "$BUILD"
  mkdir -p "$BUILD"
  rsync -a --exclude '.venv' --exclude 'build' --exclude 'dist' \
           --exclude '.pyi-build-cache' "$SRC/" "$BUILD/"
  rsync -a "$VENV/" "$BUILD/.venv/"
  cd "$BUILD"
else
  cd "$SRC"
fi

PY=".venv/bin/python"

echo "==> 清理旧的构建产物"
rm -rf build dist "媒体查重工具.spec"

# PyInstaller 缓存放在项目内，避免触碰 ~/Library/Application Support 下的共享缓存
export PYINSTALLER_CONFIG_DIR="$PWD/.pyi-build-cache"

echo "==> 开始 PyInstaller 打包"
ICON_ARGS=()
if [ -f "assets/MediaDedup.icns" ]; then
  ICON_ARGS=(--icon "assets/MediaDedup.icns")
fi
"$PY" -m PyInstaller --noconfirm --windowed \
  --name "MediaDedup" \
  "${ICON_ARGS[@]}" \
  --osx-bundle-identifier com.local.mediadedup \
  --collect-submodules core \
  --collect-submodules ui \
  --collect-submodules ocrmac \
  --collect-data ocrmac \
  --runtime-hook rthook_cv2_native.py \
  --hidden-import ocrmac \
  --hidden-import ocrmac.ocrmac \
  --hidden-import PyQt5.QtCore \
  --hidden-import PyQt5.QtGui \
  --hidden-import PyQt5.QtWidgets \
  --hidden-import PyQt5.QtMultimedia \
  --hidden-import PyQt5.QtMultimediaWidgets \
  --hidden-import objc \
  --hidden-import Vision \
  --hidden-import Quartz \
  --hidden-import CoreML \
  --hidden-import Cocoa \
  --hidden-import send2trash \
  --exclude-module tkinter \
  --exclude-module PyQt6 \
  --exclude-module PySide6 \
  main.py

echo "==> 打包完成，产物位于 dist/"

if [ "$RELOCATE" = "1" ]; then
  echo "==> 回传产物到源码目录"
  mkdir -p "$SRC/dist"
  # 不直接 rm -rf 旧产物：先挪到 /tmp（可追溯、可回退），再 ditto 新产物
  if [ -e "$SRC/dist/MediaDedup.app" ]; then
    PREV="/tmp/md_dist_prev_$(date +%H%M%S)"
    mv "$SRC/dist/MediaDedup.app" "$PREV" 2>/dev/null && echo "    旧产物已挪至 $PREV"
  fi
  ditto "$BUILD/dist/MediaDedup.app" "$SRC/dist/MediaDedup.app"
  echo "    $SRC/dist/MediaDedup.app"
fi

ls -la dist/

cat <<EOF

==> 建议紧接着跑一次自检：
    MEDIADEDUP_SELFTEST=1 MEDIADEDUP_SELFTEST_VIDEO=/path/to/任何视频.mp4 \\
      dist/MediaDedup.app/Contents/MacOS/MediaDedup

    期望看到 CV2=4.x、DECODE=ffmpeg 快速解码通道已启用、SIG_POINTS 大于 0。
EOF
