#!/bin/bash
# 把 serial_tool.py 打包成单个可执行文件（目标机器无需安装 Python）
#
# 用法：
#   ./build.sh
# 产物：
#   dist/CharlesToolBox   （约 46 MB，glibc >= 2.14，CentOS 7 / Ubuntu 16.04 及以上可直接运行）
#   二进制名和 Windows 版（CharlesToolBox.exe）保持一致
#
# 为什么要用 python-build-standalone：
#   用发行版自带的 Python 打包会把二进制绑死到构建机的 glibc（例如 Debian 13 = 2.41），
#   放到老系统上会报 GLIBC_2.xx not found。portable Python 是 manylinux2014 构建，
#   只需要 glibc 2.17，再叠加 PyInstaller 的静态引导，实际要求降到 2.14。
set -e

cd "$(dirname "$0")"

PY_DIR="${PY_DIR:-$HOME/pbs}"
PY_URL="https://github.com/astral-sh/python-build-standalone/releases/download/20261210/cpython-3.12.16%2B20261210-x86_64-unknown-linux-gnu-install_only.tar.gz"
PY="$PY_DIR/python/bin/python3"

# 1. 准备带 tkinter 的 portable Python
if [ ! -x "$PY" ]; then
  echo "==> 下载 portable Python"
  mkdir -p "$PY_DIR"
  curl -L --fail -o "$PY_DIR/py.tar.gz" "$PY_URL"
  tar xzf "$PY_DIR/py.tar.gz" -C "$PY_DIR"
fi
"$PY" -V

if ! "$PY" -c "import tkinter" >/dev/null 2>&1; then
  echo "错误：portable Python 缺少 tkinter" >&2
  exit 1
fi

# 2. 中文字体：思源黑体等宽版 Noto Sans Mono CJK SC（SIL OFL 1.1，约 16 MB）
#    目标机器一个中文字体都没装时也不会出现方块；覆盖 GBK 全部汉字 + 制表符/箭头等终端符号
FONT_DIR="fonts"
FONT_FILE="$FONT_DIR/NotoSansMonoCJKsc-Regular.otf"
FONT_URL="https://github.com/notofonts/noto-cjk/raw/main"
mkdir -p "$FONT_DIR"
if [ ! -f "$FONT_FILE" ]; then
  echo "==> 下载 Noto Sans Mono CJK SC"
  curl -L --fail -o "$FONT_FILE" "$FONT_URL/Sans/Mono/NotoSansMonoCJKsc-Regular.otf"
fi
# OFL 要求随字体分发时附带许可文本
if [ ! -f "$FONT_DIR/LICENSE-OFL.txt" ]; then
  curl -L --fail -o "$FONT_DIR/LICENSE-OFL.txt" "$FONT_URL/Sans/LICENSE" || true
fi

# 2b. emoji 兜底字体：Noto Emoji（单色，可变字重，SIL OFL 1.1，约 2 MB）
#     只有目标机器一个 emoji 字体都没装时才会被选中（系统彩色版优先），保证不出现方块；
#     不内置彩色版是因为 Noto Color Emoji 有 25 MB，单文件会从 44 MB 涨到 69 MB
EMOJI_FILE="$FONT_DIR/NotoEmoji-wght.ttf"
EMOJI_URL="https://github.com/google/fonts/raw/main/ofl/notoemoji"
if [ ! -f "$EMOJI_FILE" ]; then
  echo "==> 下载 Noto Emoji"
  curl -L --fail -o "$EMOJI_FILE" "$EMOJI_URL/NotoEmoji%5Bwght%5D.ttf"
fi
if [ ! -f "$FONT_DIR/LICENSE-OFL-emoji.txt" ]; then
  curl -L --fail -o "$FONT_DIR/LICENSE-OFL-emoji.txt" "$EMOJI_URL/OFL.txt" || true
fi

# 3. PyInstaller
echo "==> 安装 PyInstaller"
"$PY" -m pip install -q --disable-pip-version-check pyinstaller

# 4. 打包
echo "==> 打包"
rm -rf build dist CharlesToolBox.spec
"$PY" -m PyInstaller -F -y --clean --name CharlesToolBox \
  --add-data "$FONT_DIR:fonts" serial_tool.py

echo
echo "==> 完成"
ls -lh dist/CharlesToolBox
echo "glibc 需求："
objdump -T dist/CharlesToolBox 2>/dev/null | grep -o 'GLIBC_[0-9.]*' | sort -uV | tail -3
