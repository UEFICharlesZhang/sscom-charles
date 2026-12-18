#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Charles 的串口调试小助手 —— Linux 版（单文件，零第三方依赖）

依赖：
    Python 3.6+ 与 tkinter
    Debian/Ubuntu : sudo apt install python3-tk
    Fedora/RHEL   : sudo dnf install python3-tkinter
    Arch          : sudo pacman -S tk

实现：
    串口 : 纯标准库 termios + select（不依赖 pyserial）
    SSH  : 系统 ssh 命令（密钥 / ssh-agent / 硬件密钥 sk- / ProxyJump / ~/.ssh/config 别名）
    终端 : 网格模型（颜色 / 光标定位 / ANSI / OSC），渲染到 tkinter Text

用法：
    python3 serial_tool.py
"""

import array
import base64
import codecs
import fcntl
import glob
import os
import queue
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import zlib
from datetime import datetime

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog, font as tkfont
except ImportError:
    sys.stderr.write("未找到 tkinter，请安装 python3-tk（Debian/Ubuntu）或 python3-tkinter（Fedora/RHEL）\n")
    raise SystemExit(1)

try:
    import termios
except ImportError:
    sys.stderr.write("此程序需要 Linux/Unix 环境（termios 模块）\n")
    raise SystemExit(1)


# 标题里带版本号，方便同时开多个窗口时区分；发版时记得同步改这里。
# 标题由窗口管理器绘制，必须保持纯 ASCII（缺中文字体的环境会显示成方块）
APP_VERSION = "1.1.8"
APP_TITLE = "Charles Serial Tool v" + APP_VERSION

# 弹窗标题同样由窗口管理器绘制（不共享本进程的 fontconfig），统一用纯 ASCII
DLG_NOTICE = "Notice"
DLG_ERROR = "Error"
DLG_PICK_KEY = "Select Private Key File"
DLG_PICK_DIR = "Select Log Directory"

BAUD_RATES = [300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 38400, 56000,
              57600, 115200, 128000, 230400, 256000, 460800, 921600, 2000000]

DATA_BITS = [5, 6, 7, 8]
STOP_BITS = ["1", "1.5", "2"]
PARITIES = ["无", "奇校验", "偶校验", "标记", "空格"]
FLOW_CTRL = ["无", "硬件", "Xon/Xoff", "硬件+Xon/Xoff"]
TS_FORMATS = ["绝对时间 [HH:mm:ss.fff]", "高精度 [mm:ss.ffffff]"]

# Linux 串口设备扫描模式
PORT_PATTERNS = [
    "/dev/ttyS*", "/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyAMA*", "/dev/ttyTHS*",
    "/dev/ttyXRUSB*", "/dev/ttyCH341*", "/dev/ttyGS*", "/dev/rfcomm*",
    "/dev/serial/by-id/*",
]

# 终端 16 色（与 Windows 版 RTF 颜色表一致）；索引 0 = 默认色
PAL = [""] + ["#%06X" % c for c in (
    0x000000, 0xAA0000, 0x00AA00, 0xAA5500, 0x0000AA, 0xAA00AA, 0x00AAAA, 0xAAAAAA,
    0x555555, 0xFF0000, 0x00FF00, 0xFFFF00, 0x0000FF, 0xFF00FF, 0x00FFFF, 0xFFFFFF)]

# DTR / RTS 调制解调器控制位（Linux ioctl）
TIOCMGET = getattr(termios, "TIOCMGET", 0x5415)
TIOCMSET = getattr(termios, "TIOCMSET", 0x5416)
TIOCM_DTR = getattr(termios, "TIOCM_DTR", 0x002)
TIOCM_RTS = getattr(termios, "TIOCM_RTS", 0x004)

EOF = object()          # 队列哨兵：SSH 流结束

# 界面字体候选（按优先级）；第一个在系统里存在的就会被采用。
# 打包后的单文件版会把思源黑体等宽版一起带进去，所以即使系统一个中文字体都没有也能正常显示。
UI_FAMILIES = [
    "Noto Sans CJK SC", "Source Han Sans SC", "Noto Sans SC", "WenQuanYi Micro Hei",
    "Sarasa Gothic SC", "Microsoft YaHei", "PingFang SC", "WenQuanYi Zen Hei", "SimHei",
    "Noto Sans Mono CJK SC",   # 打包内置：系统没有中文字体时的兜底
    "Sans",
]
MONO_FAMILIES = [
    "Noto Sans Mono CJK SC", "WenQuanYi Micro Hei Mono", "Source Han Mono SC",
    "Sarasa Mono SC", "DejaVu Sans Mono", "Monospace",
]
# emoji 字体候选：终端字体里没有 emoji 字形，走 fontconfig 回退时宽度也不保证是 2 格，
# 所以单独挑一个符号字体，字号按实测宽度换算（不内置，打包体积不变）
EMOJI_FAMILIES = [
    "Noto Color Emoji", "Segoe UI Emoji", "Twitter Color Emoji", "Apple Color Emoji",
    "Noto Emoji", "Symbola",
]

_FONTCONFIG_TPL = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
  <dir>%(dir)s</dir>
  <cachedir>%(cache)s</cachedir>
</fontconfig>
"""

# 内置字体的持久化位置：让窗口管理器（标题栏）和其它程序也能用上中文字体
FONT_STORE = os.path.join(os.path.expanduser("~"), ".local", "share", "serial-tool", "fonts")
FONT_CONF_D = os.path.join(os.path.expanduser("~"), ".config", "fontconfig", "conf.d")
FONT_CONF = os.path.join(FONT_CONF_D, "50-serial-tool.conf")


def _install_bundled_fonts(src_dir):
    """把内置字体复制到用户目录，并写一份用户级 fontconfig 配置。

    只影响当前用户，不碰系统目录；删除这两个位置即可完全撤销。
    设置 SERIALTOOL_NO_FONT_INSTALL=1 可跳过。
    """
    if os.environ.get("SERIALTOOL_NO_FONT_INSTALL"):
        return False
    try:
        os.makedirs(FONT_STORE, exist_ok=True)
        copied = 0
        for name in sorted(os.listdir(src_dir)):
            if not name.lower().endswith((".otf", ".ttf", ".ttc")):
                continue
            src = os.path.join(src_dir, name)
            dst = os.path.join(FONT_STORE, name)
            if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(src):
                shutil.copyfile(src, dst)
            copied += 1
        if not copied:
            return False
        os.makedirs(FONT_CONF_D, exist_ok=True)
        if not os.path.exists(FONT_CONF):
            with open(FONT_CONF, "w", encoding="utf-8") as f:
                f.write('<?xml version="1.0"?>\n'
                        '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n'
                        '<fontconfig>\n  <dir>%s</dir>\n</fontconfig>\n' % FONT_STORE)
            sys.stderr.write("已安装内置中文字体到 %s\n"
                             "（撤销：删除该目录与 %s）\n" % (FONT_STORE, FONT_CONF))
        return True
    except Exception:
        return False


def _setup_bundled_fonts():
    """把打包进可执行文件的中文字体注册到 fontconfig。

    必须在创建 Tk 窗口之前调用（Xft 在初始化显示时就加载了 fontconfig 配置）。
    """
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return False
    fdir = os.path.join(base, "fonts")
    if not os.path.isdir(fdir) or not os.listdir(fdir):
        return False
    # 1) 持久化安装：窗口管理器标题栏 / 其它程序也能用
    _install_bundled_fonts(fdir)
    # 2) 进程内强制注册：保证本程序一定能用（即使上一步失败）
    try:
        cache = tempfile.mkdtemp(prefix="serialtool-fc-")
        conf = os.path.join(cache, "fonts.conf")
        with open(conf, "w", encoding="utf-8") as f:
            f.write(_FONTCONFIG_TPL % {"dir": fdir, "cache": cache})
        os.environ["FONTCONFIG_FILE"] = conf
        return True
    except Exception:
        return False

# 特殊键序列
KEY_SEQ = {
    "Home": "\x1b[H", "End": "\x1b[F", "Insert": "\x1b[2~", "Delete": "\x1b[3~",
    "Prior": "\x1b[5~", "Next": "\x1b[6~", "Escape": "\x1b", "Tab": "\t",
}
FKEY_SEQ = {
    "F1": "\x1bOP", "F2": "\x1bOQ", "F3": "\x1bOR", "F4": "\x1bOS",
    "F5": "\x1b[15~", "F6": "\x1b[17~", "F7": "\x1b[18~", "F8": "\x1b[19~",
    "F9": "\x1b[20~", "F10": "\x1b[21~", "F11": "\x1b[23~", "F12": "\x1b[24~",
}

# 像素马里奥图标（16x16），与 Windows 版 app.ico 一致
MARIO = [
    "....RRRRRRR.....",
    "...RRRRRRRRRRR..",
    "...BBBSSSKS.....",
    "..BSBSSSSKSS....",
    "..BSBBSSSSKS....",
    "..BBSSSSSSKK....",
    "...SSKKKKKK.....",
    "..RRRRRUURRR....",
    ".RRRRRRUURRRR...",
    ".SSRRRUUUURRSS..",
    ".SSSUUUUUUUSSS..",
    ".SSUUUUUUUUUSS..",
    "..UUUU...UUUU...",
    "..UUU.....UUU...",
    ".BBBBB...BBBBB..",
    ".BBBBB...BBBBB..",
]
MARIO_COLORS = {
    "R": (229, 37, 33),     # 红
    "U": (21, 96, 173),     # 蓝
    "B": (107, 62, 30),     # 棕
    "S": (251, 199, 155),   # 肤色
    "K": (26, 26, 26),      # 黑
}


def _png_bytes(width, height, rows):
    """用标准库 zlib/struct 生成 PNG（支持 alpha），用于窗口图标。"""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + r for r in rows)
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    return png


def _char_width(c):
    """一个字符在终端里占几列：0 = 零宽/组合字符，1 = 半角，2 = 东亚双宽。"""
    o = ord(c)
    if o < 32 or 0x7F <= o < 0xA0:
        return 0
    if unicodedata.combining(c):
        return 0
    if unicodedata.category(c) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(c) in ("W", "F"):
        return 2
    return 1


class TermScreen(object):
    """网格终端模型（行 x 列 + 光标 + 属性），支持绝对定位与 SGR 颜色。

    单元格是 (文本, 属性)。双宽字符（汉字/全角/emoji）占两格：前一格存字符，
    后一格存 "" 作为占位，渲染时跳过占位格，这样列数与真实终端一致。
    """

    FG = 0x0F
    BG = 0xF0
    BOLD = 0x100
    REV = 0x200

    _ANSI = re.compile(r"^\[([?]*)([\d;]*)([A-Za-z~])")

    # 屏幕窗口高度：缓冲区只增不减，但 CUP/CUU/CUD 的行号是相对"屏幕"的，
    # 也就是最后 ScreenRows 行；更早的行属于回滚区
    ScreenRows = 50

    def __init__(self):
        self.rows = []
        self.cur = []
        self.Row = 0
        self.Col = 0
        self.attr = 0
        self.Clear()

    def Clear(self):
        self.rows = [[]]
        self.cur = self.rows[0]
        self.Row = 0
        self.Col = 0
        self.attr = 0

    def _base(self):
        return max(0, len(self.rows) - self.ScreenRows)

    def ClearScreen(self):
        """ED2：只清屏幕窗口，保留回滚区，光标不动（SGR 属性也不动）。"""
        b = self._base()
        for r in range(b, len(self.rows)):
            self.rows[r] = []
        while len(self.rows) > self.Row + 1:
            self.rows.pop()
        self._ensure_row()

    def _ensure_row(self):
        while len(self.rows) <= self.Row:
            self.rows.append([])
        if len(self.rows) > 1000:
            del self.rows[0:500]
            self.Row -= 500
        self.cur = self.rows[self.Row]

    def _pad(self):
        while len(self.cur) < self.Col:
            self.cur.append((" ", 0))

    def _break_wide(self, col):
        """覆盖 col 之前，把被切开的双宽字符的另一半补成空格。"""
        if col >= len(self.cur):
            return
        ch, a = self.cur[col]
        if ch == "":                       # 后半格：前半格补空格
            if col > 0:
                pch, pa = self.cur[col - 1]
                self.cur[col - 1] = (" ", pa)
        elif col + 1 < len(self.cur) and self.cur[col + 1][0] == "":
            nch, na = self.cur[col + 1]    # 前半格：后半格补空格
            self.cur[col + 1] = (" ", na)

    def _fix_orphans(self):
        """擦除/截断之后清理孤儿占位格：占位格的前一格必须是双宽字符。"""
        row = self.cur
        for i in range(len(row)):
            if row[i][0] == "":
                prev = row[i - 1][0] if i > 0 else ""
                if not prev or _char_width(prev[0]) != 2:
                    row[i] = (" ", row[i][1])

    def Put(self, c):
        self._ensure_row()
        w = _char_width(c)
        if w == 0:
            # 组合/零宽字符：附着到前一个真实单元格，不占列
            i = min(self.Col, len(self.cur)) - 1
            while i >= 0 and self.cur[i][0] == "":
                i -= 1
            if i >= 0:
                ch, a = self.cur[i]
                self.cur[i] = (ch + c, a)
            return
        self._pad()
        self._break_wide(self.Col)
        if w == 2:
            self._break_wide(self.Col + 1)
            if self.Col < len(self.cur):
                self.cur[self.Col] = (c, self.attr)
            else:
                self.cur.append((c, self.attr))
            if self.Col + 1 < len(self.cur):
                self.cur[self.Col + 1] = ("", self.attr)
            else:
                self.cur.append(("", self.attr))
            self.Col += 2
        else:
            if self.Col < len(self.cur):
                self.cur[self.Col] = (c, self.attr)
            else:
                self.cur.append((c, self.attr))
            self.Col += 1

    def LineFeed(self):
        self.Row += 1
        self.Col = 0
        self._ensure_row()

    def Backspace(self):
        self._ensure_row()
        if self.Col > 0:
            self.Col -= 1
        # 落在双宽字符的后半格：退到前半格，整格擦除
        if self.Col < len(self.cur) and self.cur[self.Col][0] == "" and self.Col > 0:
            self.Col -= 1
        if self.Col < len(self.cur):
            self._break_wide(self.Col)
            self.cur[self.Col] = (" ", 0)

    @staticmethod
    def _p(s, default):
        try:
            v = int(s)
        except (TypeError, ValueError):
            return default
        return v if v != 0 else default

    def HandleAnsi(self, seq):
        m = self._ANSI.match(seq)
        if not m:
            return
        if m.group(1) == "?":
            return  # DEC 私有模式由调用方处理
        params = m.group(2)
        ps = params.split(";") if params else []
        cmd = m.group(3)[0]

        if cmd == "H":
            hr = self._p(ps[0], 1) if len(ps) > 0 else 1
            hc = self._p(ps[1], 1) if len(ps) > 1 else 1
            hr = max(1, hr)
            hc = max(1, hc)
            self.Row = self._base() + min(hr - 1, self.ScreenRows - 1)
            self.Col = hc - 1
            self._ensure_row()
        elif cmd == "f":                     # HVP：与 CUP 同义
            hr = self._p(ps[0], 1) if len(ps) > 0 else 1
            hc = self._p(ps[1], 1) if len(ps) > 1 else 1
            hr = max(1, hr)
            hc = max(1, hc)
            self.Row = self._base() + min(hr - 1, self.ScreenRows - 1)
            self.Col = hc - 1
            self._ensure_row()
        elif cmd == "G":                     # CHA：只改列
            gc = self._p(ps[0], 1) if ps else 1
            self.Col = max(0, gc - 1)
        elif cmd == "d":                     # VPA：只改行（相对屏幕窗口）
            dr = max(1, self._p(ps[0], 1) if ps else 1)
            self.Row = self._base() + min(dr - 1, self.ScreenRows - 1)
            self._ensure_row()
        elif cmd == "A":
            self.Row = max(self._base(), self.Row - (self._p(ps[0], 1) if ps else 1))
            self._ensure_row()
        elif cmd == "B":
            self.Row = min(self.Row + (self._p(ps[0], 1) if ps else 1),
                            self._base() + self.ScreenRows - 1)
            self._ensure_row()
        elif cmd == "C":
            self.Col += (self._p(ps[0], 1) if ps else 1)
        elif cmd == "D":
            self.Col = max(0, self.Col - (self._p(ps[0], 1) if ps else 1))
        elif cmd == "J":
            j = self._p(ps[0], 0) if ps else 0
            if j == 3:
                self.Clear()
            elif j == 2:
                self.ClearScreen()
            elif j == 0:
                self._ensure_row()
                self._break_wide(self.Col)      # 光标落在双宽字符后半格时，先补空格
                if len(self.cur) > self.Col:
                    del self.cur[self.Col:]
                while len(self.rows) > self.Row + 1:
                    self.rows.pop()
        elif cmd == "K":
            k = self._p(ps[0], 0) if ps else 0
            self._ensure_row()
            if k == 0:
                self._break_wide(self.Col)
                if len(self.cur) > self.Col:
                    del self.cur[self.Col:]
            elif k == 1:
                for i in range(min(self.Col, len(self.cur))):
                    self.cur[i] = (" ", 0)
                self._fix_orphans()
            else:
                self.cur[:] = []
        elif cmd == "m":
            if not ps:
                self.ApplySgr(0)
            else:
                for pv in ps:
                    self.ApplySgr(self._p(pv, 0))

    def ApplySgr(self, v):
        if v == 0:
            self.attr = 0
        elif v == 1:
            self.attr |= self.BOLD
        elif v == 7:
            self.attr |= self.REV
        elif v == 27:
            self.attr &= ~self.REV
        elif 30 <= v <= 37:
            self.attr = (self.attr & ~self.FG) | (v - 29)
        elif 40 <= v <= 47:
            self.attr = (self.attr & ~self.BG) | ((v - 39) << 4)
        elif v == 39:
            self.attr &= ~self.FG
        elif v == 49:
            self.attr &= ~self.BG
        elif 90 <= v <= 97:
            self.attr = (self.attr & ~self.FG) | (v - 89 + 8)
        elif 100 <= v <= 107:
            self.attr = (self.attr & ~self.BG) | ((v - 99 + 8) << 4)


# -*- coding: utf-8 -*-
"""程序员计算器内核（参考 Windows 计算器的程序员页）。

数值按当前位宽存成无符号整数；DEC 显示按位宽做二补码有符号解释。
与 Windows 版 ProgCalc.cs 行为保持一致（用 calc_script.txt 逐条比对）。
"""

OP_TEXT = {
    "+": "+", "-": "-", "*": "×", "/": "÷", "%": "%",
    "and": "AND", "or": "OR", "xor": "XOR", "nand": "NAND", "nor": "NOR",
    "lsh": "<<", "rsh": ">>",
}

DIGITS = "0123456789ABCDEF"


class ProgCalc(object):
    WIDTHS = (64, 32, 16, 8)
    RADIXES = (16, 10, 8, 2)
    SHIFT_MODES = ("arith", "logical", "rotate", "rotate_carry")

    def __init__(self):
        self.width = 64
        self.radix = 10
        self.shift_mode = "arith"
        self.carry = 0
        self.clear_all()

    # ---------------------------------------------------------- 基础
    def mask(self):
        return (1 << self.width) - 1

    def clear_all(self):
        self.value = 0
        self.typing = False
        self.pending = None
        self.left = 0
        self.expr = ""
        self.error = None

    def clear_entry(self):
        self.error = None
        self.value = 0
        self.typing = True

    def _fail(self, msg):
        self.error = msg
        self.pending = None
        self.left = 0
        self.typing = False
        self.expr = ""

    # ---------------------------------------------------------- 输入
    def digit_value(self, ch):
        ch = ch.upper()
        if len(ch) != 1 or ch not in DIGITS:
            return -1
        d = DIGITS.index(ch)
        return d if d < self.radix else -1

    def input_digit(self, ch):
        if self.error:
            self.clear_all()
        d = self.digit_value(ch)
        if d < 0:
            return False
        if not self.typing:
            self.value = 0
            self.typing = True
        nv = self.value * self.radix + d
        if nv > self.mask():
            return False            # 溢出：拒绝，和 Windows 计算器一样
        self.value = nv
        return True

    def backspace(self):
        if self.error:
            self.clear_all()
            return
        if not self.typing:
            return
        self.value = (self.value // self.radix) & self.mask()

    # ---------------------------------------------------------- 粘贴
    def paste(self, text, radix):
        """把文本按指定进制解析成数值，替换当前输入。

        非法字符、非十进制的正负号、超出当前位宽时整体拒绝，状态不变。
        """
        if text is None or radix not in self.RADIXES:
            return False
        s = text.strip()
        if not s:
            return False
        neg = False
        if s[0] in "+-":
            if radix != 10:            # 正负号只在十进制下有意义
                return False
            neg = s[0] == "-"
            s = s[1:]
        if not s:
            return False

        m = self.mask()
        v = 0
        for ch in s:
            d = DIGITS.find(ch.upper())
            if d < 0 or d >= radix:
                return False
            nv = v * radix + d
            if nv > m:                 # 溢出整体拒绝
                return False
            v = nv
        if neg:
            v = (-v) & m

        if self.error:
            self.clear_all()
        self.value = v & m
        self.typing = False
        return True

    # ---------------------------------------------------------- 运算
    def set_op(self, op):
        if self.error:
            self.clear_all()
            return
        if op not in OP_TEXT:
            return
        if self.pending is not None and self.typing:
            r = self._apply(self.left, self.pending, self.value)
            if r is None:
                return
            self.value = r
            self.left = r
        elif self.pending is None:
            self.left = self.value
        self.pending = op
        self.typing = False
        self.expr = "%s %s" % (self.format_in(self.left, self.radix), OP_TEXT[op])

    def equals(self):
        if self.error:
            return
        if self.pending is None:
            return
        right = self.value
        expr = "%s %s %s =" % (self.format_in(self.left, self.radix),
                               OP_TEXT[self.pending],
                               self.format_in(right, self.radix))
        r = self._apply(self.left, self.pending, right)
        if r is None:
            return
        self.value = r
        self.expr = expr
        self.pending = None
        self.left = 0
        self.typing = False

    def unary(self, op):
        if self.error:
            self.clear_all()
            return
        m = self.mask()
        if op == "not":
            self.value = (~self.value) & m
        elif op == "neg":
            self.value = (-self.value) & m
        else:
            return
        self.typing = False

    def flip_bit(self, i):
        if self.error:
            return
        if 0 <= i < self.width:
            self.value ^= (1 << i)

    # ---------------------------------------------------------- 模式
    def set_width(self, w):
        if w not in self.WIDTHS:
            return
        self.width = w
        m = self.mask()
        self.value &= m
        self.left &= m
        self.carry = 0

    def set_radix(self, r):
        if r in self.RADIXES:
            self.radix = r

    def set_shift_mode(self, mode):
        if mode in self.SHIFT_MODES:
            self.shift_mode = mode

    # ---------------------------------------------------------- 内部
    def signed(self, v):
        w = self.width
        if v & (1 << (w - 1)):
            return v - (1 << w)
        return v

    def _apply(self, a, op, b):
        m = self.mask()
        if op == "+":
            return (a + b) & m
        if op == "-":
            return (a - b) & m
        if op == "*":
            return (a * b) & m
        if op in ("/", "%"):
            sa, sb = self.signed(a), self.signed(b)
            if sb == 0:
                self._fail("除数不能为零")
                return None
            q = abs(sa) // abs(sb)
            if (sa < 0) != (sb < 0):
                q = -q
            r = abs(sa) % abs(sb)
            if sa < 0:
                r = -r
            return (q if op == "/" else r) & m
        if op == "and":
            return a & b
        if op == "or":
            return a | b
        if op == "xor":
            return a ^ b
        if op == "nand":
            return (~(a & b)) & m
        if op == "nor":
            return (~(a | b)) & m
        if op == "lsh":
            return self._shift(a, b, True)
        if op == "rsh":
            return self._shift(a, b, False)
        return None

    def _shift(self, v, n, is_left):
        w = self.width
        m = self.mask()
        mode = self.shift_mode
        if n < 0:
            n = 0
        if mode == "rotate":
            n %= w
            return ((v << n) | (v >> (w - n))) & m
        if mode == "rotate_carry":
            carry = self.carry
            x = v
            for _ in range(n % (w + 1)):
                if is_left:
                    nc = (x >> (w - 1)) & 1
                    x = ((x << 1) | carry) & m
                else:
                    nc = x & 1
                    x = ((x >> 1) | (carry << (w - 1))) & m
                carry = nc
            self.carry = carry
            return x
        if is_left:
            return (v << n) & m if n < w else 0
        if mode == "logical":
            return (v >> n) & m if n < w else 0
        # 算术右移：符号位填充
        s = self.signed(v)
        if n >= w:
            return m if s < 0 else 0
        return (s >> n) & m

    # ---------------------------------------------------------- 显示
    def format_in(self, v, radix):
        if radix == 16:
            return "%X" % v
        if radix == 10:
            return "%d" % self.signed(v)
        if radix == 8:
            return "%o" % v
        return "%s" % format(v, "b")

    def display(self):
        if self.error:
            return self.error
        return self.format_in(self.value, self.radix)

    def radix_text(self, radix):
        if self.error:
            return self.error
        return self.format_in(self.value, radix)

    def radix_lines(self, radix):
        """界面用：把某个进制下的文本拆成两行显示。

        64 位二进制有 64 个字符，挤在一行字号太小，所以按高 32 位 / 低 32 位均分成两行
        （补足到 64 位再均分，保证两行一样长）。其它情况只有第一行有内容。
        注意：radix_text / 复制仍然是不带前导零的原文，这里只影响界面排版。
        """
        t = self.radix_text(radix)
        if radix != 2 or self.width != 64 or self.error:
            return (t, "")
        b = t.rjust(64, "0")
        return (b[:32], b[32:])

CALC_ACCENT = "#0078D4"
CALC_SEL_BG = "#E8F0FC"
CALC_DIVIDER = "#B4B4B4"


class CalcFrame(tk.Frame):
    """程序员计算器面板（参考 Windows 计算器的程序员页布局）。

    结构（自上而下）：
      算式 + 主显示 → HEX/DEC/OCT/BIN 四行 → QWORD/DWORD/WORD/BYTE（点击切换）
      → 「位运算 ▼」「移位 ▼」两个下拉（原版是带 Flyout 的 OperatorPanelButton）
      → 5 列 × 6 行键盘（左列 A-F，右列运算符，"=" 跨 3 列）
      → [底部停靠] 分隔线 + 64 位位图。
    位图钉在面板最下面，位按钮无边框，组号标在它对应的那一位的正下方。
    各区块之间的纵向间距统一（BLOCK_GAP），键盘上边缘也和上面各区块一样。
    """

    RADIX_NAMES = ("HEX", "DEC", "OCT", "BIN")
    RADIX_VALS = (16, 10, 8, 2)
    # 每行最长可能的字符数：HEX 16 位、DEC 有符号 20 位、OCT 22 位、
    # BIN 在 64 位下拆成两行，每行 32 位
    RADIX_MAX_CHARS = (16, 20, 22, 32)
    WIDTH_NAMES = ("QWORD", "DWORD", "WORD", "BYTE")
    WIDTH_VALS = (64, 32, 16, 8)
    SHIFT_NAMES = ("算术移位", "逻辑移位", "循环移位", "带进位循环移位")
    SHIFT_VALS = ("arith", "logical", "rotate", "rotate_carry")
    BIT_OPS = (("and", "AND"), ("or", "OR"), ("not", "NOT"),
               ("nand", "NAND"), ("nor", "NOR"), ("xor", "XOR"))
    KEY_TEXT = {"lsh": "<<", "rsh": ">>", "clear": "C", "ce": "CE", "back": "←",
                "/": "÷", "*": "×", "-": "−", "neg": "±"}
    KEYS = (
        ("A", "lsh", "rsh", "clear", "ce"),
        ("B", "7", "8", "9", "/"),
        ("C", "4", "5", "6", "*"),
        ("D", "1", "2", "3", "-"),
        ("E", "neg", "0", "%", "+"),
        ("F", "back", "=", "=", "="),
    )

    PAD = 6            # 面板左右内边距
    BLOCK_GAP = 8      # 各区块之间的纵向间距：四进制行 → 位宽 → 位运算/移位 → 键盘
    VAL_W = 280        # 四进制数值区固定宽度：BIN 每行 32 位要能完整放下
    ROW_H = 20
    BIT_GAP = 8        # 位图里每 4 位一组的间隔
    KEY_H = 40         # 键盘按钮高度
    DISP_SIZES = (16, 14, 12, 11, 10, 9, 8, 7, 6)

    def __init__(self, master, mono_family, ui_family):
        tk.Frame.__init__(self, master)          # 不带外框
        self.c = ProgCalc()
        self.mono_family = mono_family
        self.font_expr = tkfont.Font(family=ui_family, size=9)
        self.font_disp = tkfont.Font(family=mono_family, size=16, weight="bold")
        self.font_lbl = tkfont.Font(family=ui_family, size=9)
        self.font_key = tkfont.Font(family=ui_family, size=11)
        self.font_bit = tkfont.Font(family=mono_family, size=12, weight="bold")
        self._shift_var = tk.StringVar(self, value="arith")
        self._radix_row = []
        self._radix_bar = []
        self._radix_nm = []
        self._radix_val = []
        self._radix_val2 = None        # BIN 行的第二行（低 32 位）
        self._width_btn = []
        self._bit_btn = {}
        self._digit_btn = {}
        self._btn_clear = None
        self._btn_ce = None
        self.btn_bitwise = None
        self.btn_shift = None
        self._cp_menu = None
        self._cp_radix = 10
        self._build()
        self.refresh()
        self.bind("<KeyPress>", self._on_key)

    # ---------------------------------------------------------- 构建
    def _fit_val_font(self, max_chars):
        """数值区字号：挑能放下该行最长内容的最大字号（放不下就缩小，保证不截断）。"""
        avail = self.VAL_W - 4
        for size in (11, 10, 9, 8, 7, 6):
            f = tkfont.Font(family=self.mono_family, size=size)
            if f.measure("0" * max_chars) <= avail:
                return f
        return f

    def _fit_disp_font(self, text):
        """主显示字号：默认 16，内容太长（比如 64 位二进制）时逐级缩小，保证不截断。"""
        avail = self.VAL_W
        f = self.font_disp
        for size in self.DISP_SIZES:
            f = tkfont.Font(family=self.mono_family, size=size, weight="bold")
            if not text or f.measure(text) <= avail:
                return f
        return f

    def _measure_bit_btn(self):
        b = tk.Button(self, text="0", width=2, font=self.font_bit, relief="flat", bd=0,
                      highlightthickness=0, padx=0, pady=0)
        b.update_idletasks()
        w, h = b.winfo_reqwidth(), b.winfo_reqheight()
        b.destroy()
        return w, h

    def _build(self):
        pad = self.PAD
        base = self.cget("bg")

        # 复制 / 粘贴：主显示和四进制行都有右键菜单
        self._cp_menu = tk.Menu(self, tearoff=0, font=self.font_lbl)
        self._cp_menu.add_command(label="复制", command=self._cp_copy)
        self._cp_menu.add_command(label="粘贴", command=self._cp_paste)

        self.lbl_expr = ttk.Label(self, anchor="e", foreground="gray", font=self.font_expr)
        self.lbl_expr.pack(fill="x", padx=pad, pady=(pad, 0))
        self.lbl_disp = ttk.Label(self, anchor="e", font=self.font_disp)
        self.lbl_disp.pack(fill="x", padx=pad, pady=(0, 4))
        self.lbl_disp.bind("<Button-3>", lambda e: self._popup_cp(e, None))

        # 四进制显示：点哪行就按哪行输入
        # 数值区套一个固定宽度的盒子并关掉几何传播：再长的文本也不会把面板撑宽
        # BIN 在 64 位下有两行（高 32 位 / 低 32 位），每行 32 个字符，字号能放大一倍
        f = tk.Frame(self)
        f.pack(fill="x", padx=pad)
        for i in range(4):
            two = (i == 3)
            row_h = self.ROW_H * 2 if two else self.ROW_H
            row = tk.Frame(f)
            # 行与行之间留 1 px，最后一行下面不留：和位宽行之间的间距由 BLOCK_GAP 统一给
            row.pack(fill="x", pady=(0, 1) if i < 3 else 0)
            bar = tk.Frame(row, width=3, height=row_h - 2, bg=CALC_ACCENT)
            bar.pack(side="left", padx=(0, 4))
            nm = tk.Label(row, text=self.RADIX_NAMES[i], width=4, anchor="w",
                          font=self.font_lbl)
            nm.pack(side="left", anchor="n")
            box = tk.Frame(row, width=self.VAL_W, height=row_h)
            box.pack(side="left", fill="x", expand=True)
            box.pack_propagate(False)
            val_font = self._fit_val_font(self.RADIX_MAX_CHARS[i])
            val = tk.Label(box, text="0", anchor="w", font=val_font)
            val.pack(fill="both", expand=True)
            widgets = [row, bar, nm, box, val]
            if two:
                val2 = tk.Label(box, text="", anchor="w", font=val_font)
                val2.pack(fill="both", expand=True)
                self._radix_val2 = val2
                widgets.append(val2)
            for w in widgets:
                w.bind("<Button-1>", lambda e, idx=i: self._pick_radix(idx))
                w.bind("<Button-3>", lambda e, r=self.RADIX_VALS[i]: self._popup_cp(e, r))
            self._radix_row.append(row)
            self._radix_bar.append(bar)
            self._radix_nm.append(nm)
            self._radix_val.append(val)

        # 四进制下面一条分隔线：上面是显示区，下面是操作区（位宽 / 位运算 / 键盘）
        tk.Frame(self, height=1, bg=CALC_DIVIDER).pack(fill="x", padx=pad,
                                                       pady=(self.BLOCK_GAP, 0))

        # 操作区三栏（位宽 / 位运算 / 键盘）作为一个整体，在分隔线和位图之间垂直居中
        grp = tk.Frame(self)
        grp.pack(fill="both", expand=True, padx=pad, pady=(self.BLOCK_GAP, 0))
        inner = tk.Frame(grp)
        # expand=True + fill="x"：横向撑满（左右边缘和上面各区块对齐），
        # 纵向在剩余空间里居中 —— 上下留白最多差 1 px
        inner.pack(fill="x", expand=True)

        # 位宽：点击切换（和原版的 ProgWordSizeButton 一样）
        f = tk.Frame(inner)
        f.pack(fill="x")
        for i in range(4):
            b = tk.Button(f, text=self.WIDTH_NAMES[i], font=self.font_lbl, relief="flat",
                          bd=1, takefocus=0, command=lambda idx=i: self._pick_width(idx))
            # 按钮之间留 1 px 缝，最外侧不留：整行左右边缘和四进制行对齐
            b.pack(side="left", fill="x", expand=True,
                   padx=(0 if i == 0 else 1, 0 if i == 3 else 1))
            self._width_btn.append(b)

        # 位运算 / 移位：原版是两个带 Flyout 的按钮，这里做成下拉菜单
        f = tk.Frame(inner)
        f.pack(fill="x", pady=(self.BLOCK_GAP, 0))

        self.btn_bitwise = tk.Menubutton(f, text="位运算 ▼", font=self.font_lbl,
                                         relief="flat", bd=1, indicatoron=False,
                                         takefocus=0)
        m = tk.Menu(self.btn_bitwise, tearoff=0, font=self.font_lbl)
        for op, txt in self.BIT_OPS:
            m.add_command(label=txt, command=lambda o=op: self._press_bitwise(o))
        self.btn_bitwise.configure(menu=m)
        self.btn_bitwise.pack(side="left", fill="x", expand=True, padx=(0, 1))

        self.btn_shift = tk.Menubutton(f, text="移位 ▼", font=self.font_lbl,
                                       relief="flat", bd=1, indicatoron=False,
                                       takefocus=0)
        m = tk.Menu(self.btn_shift, tearoff=0, font=self.font_lbl)
        for name, mode in zip(self.SHIFT_NAMES, self.SHIFT_VALS):
            m.add_radiobutton(label=name, variable=self._shift_var, value=mode,
                              command=self._on_shift)
        self.btn_shift.configure(menu=m)
        self.btn_shift.pack(side="left", fill="x", expand=True, padx=(1, 0))

        # 键盘：5 列 × 6 行，和上面两栏保持同样的间距（按钮自身有 1 px 网格内边距，要减掉）
        f = tk.Frame(inner)
        f.pack(fill="x", pady=(self.BLOCK_GAP - 1, 0))
        for c in range(5):
            f.columnconfigure(c, weight=1)
        for r in range(6):
            f.rowconfigure(r, minsize=self.KEY_H)
        for r, row in enumerate(self.KEYS):
            for c, kid in enumerate(row):
                if kid == "=" and c > 2:
                    continue          # 跨 3 列，只建一个
                span = 3 if kid == "=" else 1
                b = tk.Button(f, text=self.KEY_TEXT.get(kid, kid), font=self.font_key,
                              relief="flat", bd=1, takefocus=0,
                              command=lambda k=kid: self.press(k))
                # 最后一行下面不留 1 px：否则键盘的「视觉下边缘」比框架低 1 px，
                # 三栏整体垂直居中时会差出 2 px
                b.grid(row=r, column=c, columnspan=span, sticky="nsew",
                       padx=(0 if c == 0 else 1, 0 if c + span == 5 else 1),
                       pady=(1, 0 if r == 5 else 1))
                if kid == "clear":
                    self._btn_clear = b
                elif kid == "ce":
                    self._btn_ce = b
                if len(kid) == 1 and kid in DIGITS:
                    self._digit_btn[DIGITS.index(kid)] = b

        self._build_bit_area(base)

    # 底部停靠：分隔线 + 64 位位图（4 行 × 16 位，按半字节分组）
    # 位按钮无边框（原版也是），只靠间距和颜色区分；整块和上面各区块左右对齐
    def _build_bit_area(self, base):
        pad = self.PAD
        host = tk.Frame(self)
        host.pack(side="bottom", fill="x", padx=pad, pady=(0, pad))
        tk.Frame(host, height=1, bg=CALC_DIVIDER).pack(fill="x", pady=(10, 8))

        self.update_idletasks()
        inner = self._radix_row[0].winfo_reqwidth()      # 与四进制行同宽
        # 字号自适应：16 个位按钮 + 3 个组间隔要放得下
        for size in (12, 11, 10, 9):
            self.font_bit.configure(size=size)
            bw, bh = self._measure_bit_btn()
            if 16 * bw + 3 * self.BIT_GAP <= inner:
                break

        grid = tk.Frame(host)
        grid.pack(fill="x")
        for g in range(5):                      # 0/5/10/15/20 是间隔列
            col = g * 5
            grid.columnconfigure(col, minsize=0 if g in (0, 4) else self.BIT_GAP)
        for c in range(16):                     # 位按钮列平分剩余宽度，左右和上面各区块对齐
            grid.columnconfigure(1 + (c // 4) * 5 + (c % 4), weight=1)
        for r in range(4):
            for p in range(16):
                bit = 63 - (r * 16 + p)
                g = p // 4
                b = tk.Button(grid, text="0", width=2, font=self.font_bit, relief="flat",
                              bd=0, highlightthickness=0, padx=0, pady=0, bg=base,
                              takefocus=0, command=lambda i=bit: self._flip(i))
                b.grid(row=r * 2, column=1 + g * 5 + (p % 4), padx=0, pady=0, sticky="we")
                self._bit_btn[bit] = b
            for g in range(4):
                # 组号标在它对应的那一位（该组最低位）的正下方，和 Windows 计算器一样
                low = 60 - r * 16 - g * 4
                tk.Label(grid, text=str(low), font=self.font_lbl, fg="gray", bg=base,
                         anchor="center", padx=0, pady=0).grid(
                    row=r * 2 + 1, column=1 + g * 5 + 3, sticky="we")

    # ---------------------------------------------------------- 复制 / 粘贴
    def _popup_cp(self, event, radix):
        self._cp_radix = self.c.radix if radix is None else radix
        try:
            self._cp_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._cp_menu.grab_release()
        return "break"

    def _cp_copy(self):
        self.copy_text(self._cp_radix)
        self.focus_set()

    def _cp_paste(self):
        self.paste_text(self._cp_radix)
        self.focus_set()

    def copy_text(self, radix):
        """复制指定进制下的数值（主显示用当前进制）。"""
        t = self.c.radix_text(radix)
        if not t:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(t)
        except tk.TclError:
            pass

    def paste_text(self, radix):
        """把剪贴板里的文本按指定进制粘贴进来；解析失败则什么都不做。"""
        try:
            t = self.clipboard_get()
        except tk.TclError:
            return False
        if not self.c.paste(t, radix):
            return False
        self.refresh()
        return True

    def copy_current(self):
        self.copy_text(self.c.radix)

    def paste_current(self):
        return self.paste_text(self.c.radix)

    # ---------------------------------------------------------- 操作
    def _pick_radix(self, i):
        self.c.set_radix(self.RADIX_VALS[i])
        self.refresh()
        self.focus_set()

    def _pick_width(self, i):
        self.c.set_width(self.WIDTH_VALS[i])
        self.refresh()
        self.focus_set()

    def _flip(self, i):
        self.c.flip_bit(i)
        self.refresh()
        self.focus_set()

    def _press_bitwise(self, op):
        if op == "not":
            self.c.unary("not")
        else:
            self.c.set_op(op)
        self.refresh()
        self.focus_set()

    def _on_shift(self, event=None):
        mode = self._shift_var.get()
        if mode:
            self.c.set_shift_mode(mode)
            self.refresh()
        self.focus_set()

    def press(self, kid):
        c = self.c
        if kid == "clear":
            c.clear_all()
        elif kid == "ce":
            c.clear_entry()
        elif kid == "back":
            c.backspace()
        elif kid == "neg":
            c.unary("neg")
        elif kid == "=":
            c.equals()
        elif kid in ("lsh", "rsh", "and", "or", "%", "/", "*", "-", "+"):
            c.set_op(kid)
        elif len(kid) == 1:
            c.input_digit(kid)
        self.refresh()
        self.focus_set()

    # ---------------------------------------------------------- 键盘
    def char(self, ch):
        u = ch.upper()
        if "0" <= u <= "9" or "A" <= u <= "F":
            self.c.input_digit(u)
            self.refresh()
            return True
        op = {"+": "+", "-": "-", "*": "*", "/": "/", "%": "%",
              "&": "and", "|": "or", "^": "xor", "<": "lsh", ">": "rsh"}.get(ch)
        if op:
            self.c.set_op(op)
            self.refresh()
            return True
        if ch == "~":
            self.c.unary("not")
            self.refresh()
            return True
        if ch == "=":
            self.c.equals()
            self.refresh()
            return True
        return False

    def key(self, keysym):
        if keysym == "BackSpace":
            self.c.backspace()
        elif keysym in ("Return", "KP_Enter"):
            self.c.equals()
        elif keysym == "Delete":
            self.c.clear_entry()
        elif keysym == "Escape":
            self.c.clear_all()
        else:
            return False
        self.refresh()
        return True

    # 符号键的 keysym → 字符（event.char 为空时兜底，小键盘和自动测试都会走到）
    KS_CHAR = {"plus": "+", "minus": "-", "asterisk": "*", "slash": "/",
               "percent": "%", "ampersand": "&", "bar": "|", "asciicircum": "^",
               "asciitilde": "~", "less": "<", "greater": ">", "equal": "="}

    def _on_key(self, event):
        # Ctrl+C / Ctrl+V：复制当前显示 / 按当前进制粘贴
        if event.state & 0x4:
            ks = event.keysym.lower()
            if ks == "c":
                self.copy_current()
                return "break"
            if ks == "v":
                self.paste_current()
                return "break"
            return None
        if self.key(event.keysym):
            return "break"
        ch = event.char
        if not ch:
            ch = self.KS_CHAR.get(event.keysym, "")
            if not ch and len(event.keysym) == 1:
                ch = event.keysym
        if ch and len(ch) == 1 and ord(ch) >= 32:
            self.char(ch)
            return "break"
        return None

    # ---------------------------------------------------------- 刷新
    def refresh(self):
        c = self.c
        base = self.cget("bg")
        self.lbl_expr.configure(text=c.expr)
        disp = c.display()
        self.lbl_disp.configure(text=disp, font=self._fit_disp_font(disp))

        for i in range(4):
            sel = (c.radix == self.RADIX_VALS[i])
            bg = CALC_SEL_BG if sel else base
            self._radix_row[i].configure(bg=bg)
            self._radix_bar[i].configure(bg=CALC_ACCENT if sel else bg)
            self._radix_nm[i].configure(bg=bg)
            lines = c.radix_lines(self.RADIX_VALS[i])
            self._radix_val[i].configure(text=lines[0], bg=bg)
            if i == 3 and self._radix_val2 is not None:
                self._radix_val2.configure(text=lines[1], bg=bg)

        for i in range(4):
            sel = (c.width == self.WIDTH_VALS[i])
            self._width_btn[i].configure(bg=CALC_ACCENT if sel else base,
                                         fg="white" if sel else "black")

        for bit, b in self._bit_btn.items():
            on = (c.value >> bit) & 1
            b.configure(text="1" if on else "0",
                        fg=CALC_ACCENT if on else "black",
                        state="normal" if bit < c.width else "disabled")

        for d, b in self._digit_btn.items():
            b.configure(state="normal" if d < c.radix else "disabled")

        if self._shift_var.get() != c.shift_mode:
            self._shift_var.set(c.shift_mode)




# ==================================================================
# NES 模拟器内核（纯标准库）
# ==================================================================
NES_W, NES_H = 256, 240

# 2C02 调色板（64 色）
NES_PALETTE = [
    (84, 84, 84), (0, 30, 116), (8, 16, 144), (48, 0, 136),
    (68, 0, 100), (92, 0, 48), (84, 4, 0), (60, 24, 0),
    (32, 42, 0), (8, 58, 0), (0, 64, 0), (0, 60, 0),
    (0, 50, 60), (0, 0, 0), (0, 0, 0), (0, 0, 0),
    (152, 150, 152), (8, 76, 196), (48, 50, 236), (92, 30, 228),
    (136, 20, 176), (160, 20, 100), (152, 34, 32), (120, 60, 0),
    (84, 90, 0), (40, 114, 0), (8, 124, 0), (0, 118, 40),
    (0, 102, 120), (0, 0, 0), (0, 0, 0), (0, 0, 0),
    (236, 238, 236), (76, 154, 236), (120, 124, 236), (176, 98, 236),
    (228, 84, 236), (236, 88, 180), (236, 106, 100), (212, 136, 32),
    (160, 170, 0), (116, 196, 0), (76, 208, 32), (56, 204, 108),
    (56, 180, 204), (60, 60, 60), (0, 0, 0), (0, 0, 0),
    (236, 238, 236), (168, 204, 236), (188, 188, 236), (212, 178, 236),
    (236, 174, 236), (236, 174, 212), (236, 180, 176), (228, 196, 144),
    (204, 210, 120), (180, 222, 120), (168, 226, 144), (152, 226, 180),
    (160, 214, 228), (160, 162, 160), (0, 0, 0), (0, 0, 0),
]


class Cart(object):
    """iNES 卡带 + mapper。"""

    def __init__(self, data):
        if len(data) < 16 or data[0:4] != b"NES\x1a":
            raise ValueError("不是 iNES 格式的 ROM（文件头不是 NES\\x1a）")
        prg_banks = data[4]
        chr_banks = data[5]
        flags6 = data[6]
        flags7 = data[7]
        self.mapper = (flags6 >> 4) | (flags7 & 0xF0)
        self.mirror = 1 if (flags6 & 1) else 0      # 1 = 垂直镜像，0 = 水平镜像
        off = 16 + (512 if (flags6 & 4) else 0)     # 跳过 trainer
        prg_size = prg_banks * 16384
        self.prg = bytearray(data[off:off + prg_size])
        if len(self.prg) < prg_size:
            self.prg.extend(b"\x00" * (prg_size - len(self.prg)))
        off += prg_size
        self.chr_rom = chr_banks > 0
        if self.chr_rom:
            self.chr = bytearray(data[off:off + chr_banks * 8192])
            if len(self.chr) < chr_banks * 8192:
                self.chr.extend(b"\x00" * (chr_banks * 8192 - len(self.chr)))
        else:
            self.chr = bytearray(8192)              # CHR RAM
        self.prg_ram = bytearray(8192)
        self.prg_banks = max(1, prg_banks)
        self.irq = False

        # MMC1
        self._sr = 0
        self._cnt = 0
        self._m1_ctrl = 0x0C
        self._m1_chr0 = 0
        self._m1_chr1 = 0
        self._m1_prg = 0
        # UxROM / CNROM
        self._bank = 0
        # MMC3
        self._m3_sel = 0
        self._m3_regs = [0, 1, 2, 3, 4, 5, 6, 7]
        self._m3_irq_latch = 0
        self._m3_irq_cnt = 0
        self._m3_irq_en = False
        self._m3_irq_pend = False

    # ---- 镜像 ----
    def nt(self, addr):
        a = addr & 0x0FFF
        if self.mirror == 1:
            return (a >> 10) & 1
        return (a >> 11) & 1

    # ---- CPU 侧 ----
    def cpu_read(self, a):
        m = self.mapper
        if a < 0x6000:
            return 0
        if a < 0x8000:
            return self.prg_ram[a - 0x6000]
        if m == 1:
            return self.prg[self._m1_prg_off(a)]
        if m == 2:
            if a < 0xC000:
                return self.prg[(self._bank & 0x0F) * 16384 + (a & 0x3FFF)]
            return self.prg[(self.prg_banks - 1) * 16384 + (a & 0x3FFF)]
        if m == 4:
            return self.prg[self._m3_prg_off(a)]
        # NROM / CNROM
        if self.prg_banks == 1:
            return self.prg[a & 0x3FFF]
        return self.prg[a & 0x7FFF]

    def cpu_write(self, a, v):
        m = self.mapper
        if a < 0x6000:
            return
        if a < 0x8000:
            self.prg_ram[a - 0x6000] = v
            return
        if m == 1:
            if v & 0x80:
                self._sr = 0
                self._cnt = 0
                self._m1_ctrl |= 0x0C
                return
            self._sr |= (v & 1) << self._cnt
            self._cnt += 1
            if self._cnt < 5:
                return
            t = (a >> 13) & 3
            val = self._sr
            self._sr = 0
            self._cnt = 0
            if t == 0:
                self._m1_ctrl = val
                self.mirror = 1 if (val & 3) == 2 else 0
            elif t == 1:
                self._m1_chr0 = val
            elif t == 2:
                self._m1_chr1 = val
            else:
                self._m1_prg = val
        elif m == 2:
            self._bank = v & 0x0F
        elif m == 3:
            self._bank = v & 0x03
        elif m == 4:
            if a < 0xA000:
                if a & 1:
                    self._m3_regs[self._m3_sel & 7] = v
                else:
                    self._m3_sel = v
            elif a < 0xC000:
                if a & 1:
                    pass
                else:
                    self.mirror = 0 if (v & 1) else 1
            elif a < 0xE000:
                if a & 1:
                    self._m3_irq_cnt = 0
                else:
                    self._m3_irq_latch = v
            else:
                if a & 1:
                    self._m3_irq_en = True
                else:
                    self._m3_irq_en = False
                    self._m3_irq_pend = False

    # MMC1：返回 PRG 偏移
    def _m1_prg_off(self, a):
        mode = (self._m1_ctrl >> 2) & 3
        bank = self._m1_prg & 0x0F
        n = self.prg_banks
        if mode in (0, 1):                      # 32 KB 切换
            b = (bank >> 1) % max(1, n // 2)
            return (b * 32768 + (a & 0x7FFF)) % len(self.prg)
        if mode == 2:                           # 第一块固定在 0
            if a < 0xC000:
                return a & 0x3FFF
            return ((bank % n) * 16384 + (a & 0x3FFF)) % len(self.prg)
        # mode 3：最后一块固定
        if a >= 0xC000:
            return ((n - 1) * 16384 + (a & 0x3FFF)) % len(self.prg)
        return ((bank % n) * 16384 + (a & 0x3FFF)) % len(self.prg)

    # MMC3：返回 PRG 偏移
    def _m3_prg_off(self, a):
        r = self._m3_regs
        last = self.prg_banks * 2 - 1
        if a < 0xA000:
            b = r[6] if not (self._m3_sel & 0x40) else last - 1
        elif a < 0xC000:
            b = r[7]
        elif a < 0xE000:
            b = last - 1 if not (self._m3_sel & 0x40) else r[6]
        else:
            b = last
        return (b & (self.prg_banks * 2 - 1)) * 8192 + (a & 0x1FFF)

    # MMC3：返回 CHR 偏移
    def _m3_chr_off(self, a):
        r = self._m3_regs
        a &= 0x1FFF
        if not (self._m3_sel & 0x80):
            if a < 0x0800:
                return (r[0] & 0xFE) * 1024 + a
            if a < 0x1000:
                return (r[1] & 0xFE) * 1024 + (a & 0x07FF)
            if a < 0x1400:
                return r[2] * 1024 + (a & 0x03FF)
            if a < 0x1800:
                return r[3] * 1024 + (a & 0x03FF)
            if a < 0x1C00:
                return r[4] * 1024 + (a & 0x03FF)
            return r[5] * 1024 + (a & 0x03FF)
        if a < 0x0400:
            return r[2] * 1024 + a
        if a < 0x0800:
            return r[3] * 1024 + (a & 0x03FF)
        if a < 0x0C00:
            return r[4] * 1024 + (a & 0x03FF)
        if a < 0x1000:
            return r[5] * 1024 + (a & 0x03FF)
        if a < 0x1800:
            return (r[0] & 0xFE) * 1024 + (a & 0x07FF)
        return (r[1] & 0xFE) * 1024 + (a & 0x07FF)

    # ---- PPU 侧 ----
    def ppu_read(self, a):
        a &= 0x3FFF
        if a < 0x2000:
            if self.mapper == 1:
                return self.chr[self._m1_chr_off(a)]
            if self.mapper == 3:
                return self.chr[(self._bank * 8192 + a) % len(self.chr)]
            if self.mapper == 4:
                return self.chr[self._m3_chr_off(a) % len(self.chr)]
            return self.chr[a % len(self.chr)]
        return 0

    def ppu_write(self, a, v):
        a &= 0x3FFF
        if a < 0x2000:
            if not self.chr_rom:
                self.chr[a % len(self.chr)] = v
        return

    # MMC1：返回 CHR 偏移
    def _m1_chr_off(self, a):
        a &= 0x1FFF
        n = len(self.chr) // 1024
        if not (self._m1_ctrl & 0x10):          # 8 KB 切换
            b = (self._m1_chr0 >> 1) % max(1, n // 8)
            return (b * 8192 + a) % len(self.chr)
        if a < 0x1000:
            return (self._m1_chr0 % max(1, n // 4)) * 4096 + a
        return (self._m1_chr1 % max(1, n // 4)) * 4096 + (a & 0x0FFF)

    # ---- 每条可见扫描线结束时调用（MMC3 的 IRQ 计数）----
    def scanline_tick(self):
        if self.mapper != 4:
            return
        if self._m3_irq_cnt == 0:
            self._m3_irq_cnt = self._m3_irq_latch
            if self._m3_irq_en and not self._m3_irq_pend:
                self._m3_irq_pend = True
                self.irq = True
        else:
            self._m3_irq_cnt -= 1

    def irq_ack(self):
        self.irq = False


# ---------------------------------------------------------------- 6502
IMP, ACC, IMM, ZP, ZPX, ZPY, ABS, ABX, ABY, IND, IZX, IZY, REL = range(13)
_MODES = {"IMP": IMP, "ACC": ACC, "IMM": IMM, "ZP": ZP, "ZPX": ZPX, "ZPY": ZPY,
          "ABS": ABS, "ABX": ABX, "ABY": ABY, "IND": IND, "IZX": IZX,
          "IZY": IZY, "REL": REL}

# 助记符 / 寻址模式 / 基础周期数。表里同时包含常用非官方指令，
# 周期数与 nestest 逐条一致。
_OPDATA = """
00 BRK IMP 7
01 ORA IZX 6
05 ORA ZP 3
06 ASL ZP 5
08 PHP IMP 3
09 ORA IMM 2
0A ASL ACC 2
0D ORA ABS 4
0E ASL ABS 6
10 BPL REL 2
11 ORA IZY 5
15 ORA ZPX 4
16 ASL ZPX 6
18 CLC IMP 2
19 ORA ABY 4
1D ORA ABX 4
1E ASL ABX 7
20 JSR ABS 6
21 AND IZX 6
24 BIT ZP 3
25 AND ZP 3
26 ROL ZP 5
28 PLP IMP 4
29 AND IMM 2
2A ROL ACC 2
2C BIT ABS 4
2D AND ABS 4
2E ROL ABS 6
30 BMI REL 2
31 AND IZY 5
35 AND ZPX 4
36 ROL ZPX 6
38 SEC IMP 2
39 AND ABY 4
3D AND ABX 4
3E ROL ABX 7
40 RTI IMP 6
41 EOR IZX 6
45 EOR ZP 3
46 LSR ZP 5
48 PHA IMP 3
49 EOR IMM 2
4A LSR ACC 2
4C JMP ABS 3
4D EOR ABS 4
4E LSR ABS 6
50 BVC REL 2
51 EOR IZY 5
55 EOR ZPX 4
56 LSR ZPX 6
58 CLI IMP 2
59 EOR ABY 4
5D EOR ABX 4
5E LSR ABX 7
60 RTS IMP 6
61 ADC IZX 6
65 ADC ZP 3
66 ROR ZP 5
68 PLA IMP 4
69 ADC IMM 2
6A ROR ACC 2
6C JMP IND 5
6D ADC ABS 4
6E ROR ABS 6
70 BVS REL 2
71 ADC IZY 5
75 ADC ZPX 4
76 ROR ZPX 6
78 SEI IMP 2
79 ADC ABY 4
7D ADC ABX 4
7E ROR ABX 7
81 STA IZX 6
84 STY ZP 3
85 STA ZP 3
86 STX ZP 3
88 DEY IMP 2
8A TXA IMP 2
8C STY ABS 4
8D STA ABS 4
8E STX ABS 4
90 BCC REL 2
91 STA IZY 6
94 STY ZPX 4
95 STA ZPX 4
96 STX ZPY 4
98 TYA IMP 2
99 STA ABY 5
9A TXS IMP 2
9D STA ABX 5
A0 LDY IMM 2
A1 LDA IZX 6
A2 LDX IMM 2
A4 LDY ZP 3
A5 LDA ZP 3
A6 LDX ZP 3
A8 TAY IMP 2
A9 LDA IMM 2
AA TAX IMP 2
BA TSX IMP 2
AC LDY ABS 4
AD LDA ABS 4
AE LDX ABS 4
B0 BCS REL 2
B1 LDA IZY 5
B4 LDY ZPX 4
B5 LDA ZPX 4
B6 LDX ZPY 4
B8 CLV IMP 2
B9 LDA ABY 4
BC LDY ABX 4
BD LDA ABX 4
BE LDX ABY 4
C0 CPY IMM 2
C1 CMP IZX 6
C4 CPY ZP 3
C5 CMP ZP 3
C6 DEC ZP 5
C8 INY IMP 2
C9 CMP IMM 2
CA DEX IMP 2
CC CPY ABS 4
CD CMP ABS 4
CE DEC ABS 6
D0 BNE REL 2
D1 CMP IZY 5
D5 CMP ZPX 4
D6 DEC ZPX 6
D8 CLD IMP 2
D9 CMP ABY 4
DD CMP ABX 4
DE DEC ABX 7
E0 CPX IMM 2
E1 SBC IZX 6
E4 CPX ZP 3
E5 SBC ZP 3
E6 INC ZP 5
E8 INX IMP 2
E9 SBC IMM 2
EA NOP IMP 2
EC CPX ABS 4
ED SBC ABS 4
EE INC ABS 6
F0 BEQ REL 2
F1 SBC IZY 5
F5 SBC ZPX 4
F6 INC ZPX 6
F8 SED IMP 2
F9 SBC ABY 4
FD SBC ABX 4
FE INC ABX 7
"""

_OPDATA_UNOFFICIAL = """
03 SLO IZX 8
04 NOP ZP 3
07 SLO ZP 5
0B ANC IMM 2
0C NOP ABS 4
0F SLO ABS 6
13 SLO IZY 8
14 NOP ZPX 4
17 SLO ZPX 6
1A NOP IMP 2
1B SLO ABY 7
1C NOP ABX 4
1F SLO ABX 7
23 RLA IZX 8
27 RLA ZP 5
2B ANC IMM 2
2F RLA ABS 6
33 RLA IZY 8
34 NOP ZPX 4
37 RLA ZPX 6
3A NOP IMP 2
3B RLA ABY 7
3C NOP ABX 4
3F RLA ABX 7
43 SRE IZX 8
44 NOP ZP 3
47 SRE ZP 5
4B ALR IMM 2
4F SRE ABS 6
53 SRE IZY 8
54 NOP ZPX 4
57 SRE ZPX 6
5A NOP IMP 2
5B SRE ABY 7
5C NOP ABX 4
5F SRE ABX 7
63 RRA IZX 8
64 NOP ZP 3
67 RRA ZP 5
6B ARR IMM 2
6F RRA ABS 6
73 RRA IZY 8
74 NOP ZPX 4
77 RRA ZPX 6
7A NOP IMP 2
7B RRA ABY 7
7C NOP ABX 4
7F RRA ABX 7
80 NOP IMM 2
82 NOP IMM 2
83 SAX IZX 6
87 SAX ZP 3
89 NOP IMM 2
8F SAX ABS 4
97 SAX ZPY 4
A3 LAX IZX 6
A7 LAX ZP 3
AB LAX IMM 2
AF LAX ABS 4
B3 LAX IZY 5
B7 LAX ZPY 4
BF LAX ABY 4
C3 DCP IZX 8
C7 DCP ZP 5
CB AXS IMM 2
CF DCP ABS 6
C2 NOP IMM 2
D3 DCP IZY 8
D4 NOP ZPX 4
D7 DCP ZPX 6
DA NOP IMP 2
DB DCP ABY 7
DC NOP ABX 4
DF DCP ABX 7
E3 ISC IZX 8
E2 NOP IMM 2
E7 ISC ZP 5
EB SBC IMM 2
EF ISC ABS 6
F3 ISC IZY 8
F4 NOP ZPX 4
F7 ISC ZPX 6
FA NOP IMP 2
FB ISC ABY 7
FC NOP ABX 4
FF ISC ABX 7
"""

OPTAB = [None] * 256
for _line in (_OPDATA + _OPDATA_UNOFFICIAL).splitlines():
    _p = _line.split()
    if len(_p) == 4:
        OPTAB[int(_p[0], 16)] = (_p[1], _MODES[_p[2]], int(_p[3]))

# 只读 / 只写 / 读改写，用于决定是否加跨页周期
_READ_OPS = set("LDA LDX LDY EOR AND ORA ADC SBC CMP CPX CPY BIT LAX NOP".split())
_WRITE_OPS = set("STA STX STY SAX".split())
_RMW_OPS = set("ASL LSR ROL ROR INC DEC SLO RLA SRE RRA DCP ISC".split())

FLAG_C, FLAG_Z, FLAG_I, FLAG_D, FLAG_B, FLAG_U, FLAG_V, FLAG_N = (
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80)


class Cpu(object):
    """6502（不含十进制模式，2A03 没有 BCD）。"""

    def __init__(self, bus):
        self.bus = bus
        self.a = 0
        self.x = 0
        self.y = 0
        self.sp = 0xFD
        self.p = 0x24
        self.pc = 0
        self.cycles = 0
        self.nmi_pending = False
        self.irq_line = False

    # ---- 总线 ----
    def read(self, a):
        return self.bus.cpu_read(a & 0xFFFF)

    def write(self, a, v):
        self.bus.cpu_write(a & 0xFFFF, v & 0xFF)

    # ---- 标志 ----
    def _set(self, flag, on):
        if on:
            self.p |= flag
        else:
            self.p &= ~flag

    def _nz(self, v):
        v &= 0xFF
        self._set(FLAG_Z, v == 0)
        self._set(FLAG_N, v & 0x80)
        return v

    def _setc(self, on):
        self._set(FLAG_C, on)

    def _c(self):
        return self.p & 1

    def _push(self, v):
        self.write(0x100 | self.sp, v)
        self.sp = (self.sp - 1) & 0xFF

    def _pull(self):
        self.sp = (self.sp + 1) & 0xFF
        return self.read(0x100 | self.sp)

    # ---- 运算 ----
    def _adc(self, v):
        a = self.a
        c = self.p & 1
        r = a + v + c
        self._setc(r > 0xFF)
        self._set(FLAG_V, (~(a ^ v) & (a ^ r) & 0x80) != 0)
        self.a = self._nz(r)

    def _sbc(self, v):
        self._adc(v ^ 0xFF)

    def _cmp(self, reg, v):
        self._setc(reg >= v)
        self._nz(reg - v)

    def _asl(self, v):
        self._setc(v & 0x80)
        return (v << 1) & 0xFF

    def _lsr(self, v):
        self._setc(v & 1)
        return (v >> 1) & 0xFF

    def _rol(self, v):
        c = self.p & 1
        self._setc(v & 0x80)
        return ((v << 1) | c) & 0xFF

    def _ror(self, v):
        c = (self.p & 1) << 7
        self._setc(v & 1)
        return ((v >> 1) | c) & 0xFF

    # ---- 取操作数地址 ----
    def _operand(self, mode):
        pc = self.pc
        if mode == IMM:
            self.pc = (pc + 1) & 0xFFFF
            return pc, False
        if mode == REL:
            v = self.read(pc)
            self.pc = (pc + 1) & 0xFFFF
            return v, False
        if mode == ZP:
            v = self.read(pc)
            self.pc = (pc + 1) & 0xFFFF
            return v, False
        if mode == ZPX or mode == ZPY:
            v = self.read(pc)
            self.pc = (pc + 1) & 0xFFFF
            r = v + (self.x if mode == ZPX else self.y)
            return r & 0xFF, False
        if mode == ABS:
            lo = self.read(pc)
            hi = self.read(pc + 1)
            self.pc = (pc + 2) & 0xFFFF
            return lo | (hi << 8), False
        if mode == ABX or mode == ABY:
            lo = self.read(pc)
            hi = self.read(pc + 1)
            self.pc = (pc + 2) & 0xFFFF
            base = lo | (hi << 8)
            r = (base + (self.x if mode == ABX else self.y)) & 0xFFFF
            return r, (base & 0xFF00) != (r & 0xFF00)
        if mode == IND:
            lo = self.read(pc)
            hi = self.read(pc + 1)
            self.pc = (pc + 2) & 0xFFFF
            p = lo | (hi << 8)
            pl = self.read(p)
            ph = self.read((p & 0xFF00) | ((p + 1) & 0xFF))
            return pl | (ph << 8), False
        if mode == IZX:
            z = (self.read(pc) + self.x) & 0xFF
            self.pc = (pc + 1) & 0xFFFF
            lo = self.read(z)
            hi = self.read((z + 1) & 0xFF)
            return lo | (hi << 8), False
        # IZY
        z = self.read(pc)
        self.pc = (pc + 1) & 0xFFFF
        lo = self.read(z)
        hi = self.read((z + 1) & 0xFF)
        base = lo | (hi << 8)
        r = (base + self.y) & 0xFFFF
        return r, (base & 0xFF00) != (r & 0xFF00)

    # ---- 中断 ----
    def _interrupt(self, vec, brk):
        self._push(self.pc >> 8)
        self._push(self.pc & 0xFF)
        self._push((self.p | FLAG_U | (FLAG_B if brk else 0)) & 0xFF)
        self.p |= FLAG_I
        lo = self.read(vec)
        hi = self.read(vec + 1)
        self.pc = lo | (hi << 8)
        return 7

    # ---- 执行一条指令 ----
    def step(self):
        if self.nmi_pending:
            self.nmi_pending = False
            self.cycles += 7
            return self._interrupt(0xFFFA, False)
        if self.irq_line and not (self.p & FLAG_I):
            self.cycles += 7
            return self._interrupt(0xFFFE, False)

        pc = self.pc
        op = self.read(pc)
        self.pc = (pc + 1) & 0xFFFF
        ent = OPTAB[op]
        if ent is None:
            ent = ("NOP", IMP, 2)
        name, mode, cyc = ent

        addr = 0
        crossed = False
        if mode != IMP and mode != ACC:
            addr, crossed = self._operand(mode)
            if crossed and mode in (ABX, ABY, IZY):
                if name in _READ_OPS or (mode == IZY and name in _WRITE_OPS):
                    cyc += 1

        self.cycles += cyc

        if name in _READ_OPS and mode != IMP and mode != ACC:
            v = self.read(addr)
        elif name in _RMW_OPS and mode != ACC:
            v = self.read(addr)
        else:
            v = 0

        # ---- 传送 ----
        if name == "LDA":
            self.a = self._nz(v)
        elif name == "LDX":
            self.x = self._nz(v)
        elif name == "LDY":
            self.y = self._nz(v)
        elif name == "STA":
            self.write(addr, self.a)
        elif name == "STX":
            self.write(addr, self.x)
        elif name == "STY":
            self.write(addr, self.y)
        elif name == "TAX":
            self.x = self._nz(self.a)
        elif name == "TAY":
            self.y = self._nz(self.a)
        elif name == "TXA":
            self.a = self._nz(self.x)
        elif name == "TYA":
            self.a = self._nz(self.y)
        elif name == "TSX":
            self.x = self._nz(self.sp)
        elif name == "TXS":
            self.sp = self.x
        elif name == "PHA":
            self._push(self.a)
        elif name == "PHP":
            self._push(self.p | FLAG_B | FLAG_U)
        elif name == "PLA":
            self.a = self._nz(self._pull())
        elif name == "PLP":
            self.p = (self._pull() & ~FLAG_B) | FLAG_U

        # ---- 逻辑 / 算术 ----
        elif name == "AND":
            self.a = self._nz(self.a & v)
        elif name == "ORA":
            self.a = self._nz(self.a | v)
        elif name == "EOR":
            self.a = self._nz(self.a ^ v)
        elif name == "BIT":
            self._set(FLAG_Z, (self.a & v) == 0)
            self._set(FLAG_N, v & 0x80)
            self._set(FLAG_V, v & 0x40)
        elif name == "ADC":
            self._adc(v)
        elif name == "SBC":
            self._sbc(v)
        elif name == "CMP":
            self._cmp(self.a, v)
        elif name == "CPX":
            self._cmp(self.x, v)
        elif name == "CPY":
            self._cmp(self.y, v)

        # ---- 增减 ----
        elif name == "INC":
            self.write(addr, self._nz(v + 1))
        elif name == "DEC":
            self.write(addr, self._nz(v - 1))
        elif name == "INX":
            self.x = self._nz(self.x + 1)
        elif name == "INY":
            self.y = self._nz(self.y + 1)
        elif name == "DEX":
            self.x = self._nz(self.x - 1)
        elif name == "DEY":
            self.y = self._nz(self.y - 1)

        # ---- 移位 ----
        elif name == "ASL":
            if mode == ACC:
                self.a = self._nz(self._asl(self.a))
            else:
                self.write(addr, self._nz(self._asl(v)))
        elif name == "LSR":
            if mode == ACC:
                self.a = self._nz(self._lsr(self.a))
            else:
                self.write(addr, self._nz(self._lsr(v)))
        elif name == "ROL":
            if mode == ACC:
                self.a = self._nz(self._rol(self.a))
            else:
                self.write(addr, self._nz(self._rol(v)))
        elif name == "ROR":
            if mode == ACC:
                self.a = self._nz(self._ror(self.a))
            else:
                self.write(addr, self._nz(self._ror(v)))

        # ---- 标志 ----
        elif name == "CLC":
            self._setc(0)
        elif name == "SEC":
            self._setc(1)
        elif name == "CLI":
            self._set(FLAG_I, 0)
        elif name == "SEI":
            self._set(FLAG_I, 1)
        elif name == "CLV":
            self._set(FLAG_V, 0)
        elif name == "CLD":
            self._set(FLAG_D, 0)
        elif name == "SED":
            self._set(FLAG_D, 1)

        # ---- 跳转 / 栈 ----
        elif name == "JMP":
            self.pc = addr
        elif name == "JSR":
            ret = (self.pc - 1) & 0xFFFF
            self._push(ret >> 8)
            self._push(ret & 0xFF)
            self.pc = addr
        elif name == "RTS":
            lo = self._pull()
            hi = self._pull()
            self.pc = ((lo | (hi << 8)) + 1) & 0xFFFF
        elif name == "RTI":
            self.p = (self._pull() & ~FLAG_B) | FLAG_U
            lo = self._pull()
            hi = self._pull()
            self.pc = lo | (hi << 8)
        elif name == "BRK":
            self.pc = (self.pc + 1) & 0xFFFF
            self._interrupt(0xFFFE, True)

        # ---- 条件跳转 ----
        elif name in _BRANCHES:
            p = self.p
            if name == "BPL":
                ok = not (p & FLAG_N)
            elif name == "BMI":
                ok = bool(p & FLAG_N)
            elif name == "BVC":
                ok = not (p & FLAG_V)
            elif name == "BVS":
                ok = bool(p & FLAG_V)
            elif name == "BCC":
                ok = not (p & FLAG_C)
            elif name == "BCS":
                ok = bool(p & FLAG_C)
            elif name == "BNE":
                ok = not (p & FLAG_Z)
            else:
                ok = bool(p & FLAG_Z)
            if ok:
                self.cycles += 1
                old = self.pc
                off = addr - 256 if addr > 127 else addr
                self.pc = (old + off) & 0xFFFF
                if (old & 0xFF00) != (self.pc & 0xFF00):
                    self.cycles += 1

        # ---- 非官方指令 ----
        elif name == "LAX":
            self.a = self.x = self._nz(v)
        elif name == "SAX":
            self.write(addr, self.a & self.x)
        elif name == "SLO":
            r = self._asl(v)
            self.write(addr, r)
            self.a = self._nz(self.a | r)
        elif name == "RLA":
            r = self._rol(v)
            self.write(addr, r)
            self.a = self._nz(self.a & r)
        elif name == "SRE":
            r = self._lsr(v)
            self.write(addr, r)
            self.a = self._nz(self.a ^ r)
        elif name == "RRA":
            r = self._ror(v)
            self.write(addr, r)
            self._adc(r)
        elif name == "DCP":
            r = (v - 1) & 0xFF
            self.write(addr, r)
            self._cmp(self.a, r)
        elif name == "ISC":
            r = (v + 1) & 0xFF
            self.write(addr, r)
            self._sbc(r)
        elif name == "ANC":
            self.a = self._nz(self.a & v)
            self._setc(self.a & 0x80)
        elif name == "ALR":
            t = self.a & v
            self._setc(t & 1)
            self.a = self._nz(t >> 1)
        elif name == "ARR":
            t = self.a & v
            r = ((t >> 1) | (self._c() << 7)) & 0xFF
            self.a = self._nz(r)
            self._setc(r & 0x40)
            self._set(FLAG_V, ((r >> 6) ^ (r >> 5)) & 1)
        elif name == "AXS":
            t = self.a & self.x
            self._setc(t >= v)
            self.x = self._nz(t - v)
        # NOP：什么都不做

        return cyc

    def reset(self, pc):
        self.a = 0
        self.x = 0
        self.y = 0
        self.sp = 0xFD
        self.p = 0x24
        self.pc = pc
        self.cycles = 0
        self.nmi_pending = False
        self.irq_line = False


_BRANCHES = set("BPL BMI BVC BVS BCC BCS BNE BEQ".split())


class Ppu(object):
    """2C02，按扫描线渲染（256x240）。"""

    def __init__(self, nes):
        self.nes = nes
        self.cart = nes.cart
        self.vram = bytearray(2048)
        self.pal = bytearray(32)
        self.oam = bytearray(256)
        self.frame = bytearray(NES_W * NES_H)
        self.ctrl = 0
        self.mask = 0
        self.status = 0
        self.oamaddr = 0
        self.v = 0
        self.t = 0
        self.fine_x = 0
        self.w = 0
        self.read_buf = 0
        self.bg_idx = bytearray(NES_W)
        self.sp_idx = bytearray(NES_W)
        self.sp_pri = bytearray(NES_W)
        self.sp_zero = bytearray(NES_W)

    # ---- 显存 ----
    def nt_read(self, a):
        return self.vram[self.cart.nt(a) * 1024 + (a & 0x3FF)]

    def nt_write(self, a, v):
        self.vram[self.cart.nt(a) * 1024 + (a & 0x3FF)] = v

    @staticmethod
    def pal_index(a):
        a &= 0x1F
        if a in (0x10, 0x14, 0x18, 0x1C):
            a -= 0x10
        return a

    def pal_read(self, a):
        return self.pal[self.pal_index(a)]

    def pal_write(self, a, v):
        self.pal[self.pal_index(a)] = v & 0x3F

    def chr_read(self, a):
        return self.cart.ppu_read(a & 0x1FFF)

    # ---- CPU 可见寄存器 ----
    def reg_read(self, a):
        r = a & 7
        if r == 2:
            v = (self.status & 0xE0) | (self.read_buf & 0x1F)
            self.status &= ~0x80
            self.w = 0
            return v
        if r == 4:
            return self.oam[self.oamaddr]
        if r == 7:
            a2 = self.v & 0x3FFF
            if a2 >= 0x3F00:
                v = self.pal_read(a2)
                self.read_buf = self.nt_read(a2 - 0x1000)
            else:
                v = self.read_buf
                self.read_buf = self.nt_read(a2)
            self.v = (self.v + (32 if (self.ctrl & 4) else 1)) & 0x7FFF
            return v
        return 0

    def reg_write(self, a, v):
        r = a & 7
        v &= 0xFF
        if r == 0:
            self.ctrl = v
            self.t = (self.t & ~0x0C00) | ((v & 3) << 10)
            if (v & 0x80) and (self.status & 0x80):
                self.nes.cpu.nmi_pending = True
        elif r == 1:
            self.mask = v
        elif r == 3:
            self.oamaddr = v
        elif r == 4:
            self.oam[self.oamaddr] = v
            self.oamaddr = (self.oamaddr + 1) & 0xFF
        elif r == 5:
            if not self.w:
                self.t = (self.t & ~0x001F) | (v >> 3)
                self.fine_x = v & 7
                self.w = 1
            else:
                self.t = (self.t & ~0x73E0) | ((v & 7) << 12) | ((v & 0xF8) << 2)
                self.w = 0
        elif r == 6:
            if not self.w:
                self.t = (self.t & 0x00FF) | ((v & 0x3F) << 8)
                self.w = 1
            else:
                self.t = (self.t & 0xFF00) | v
                self.v = self.t
                self.w = 0
        elif r == 7:
            a2 = self.v & 0x3FFF
            if a2 >= 0x3F00:
                self.pal_write(a2, v)
            elif a2 >= 0x2000:
                self.nt_write(a2, v)
            else:
                self.cart.ppu_write(a2, v)
            self.v = (self.v + (32 if (self.ctrl & 4) else 1)) & 0x7FFF

    # ---- 一条扫描线 ----
    def render_line(self, y):
        mask = self.mask
        bg_on = (mask & 0x08) != 0
        sp_on = (mask & 0x10) != 0
        bg = self.bg_idx
        if bg_on:
            self._render_bg()
        else:
            bg[:] = b"\x00" * NES_W

        sp = self.sp_idx
        prio = self.sp_pri
        zero = self.sp_zero
        if sp_on:
            self._render_sprites(y)
        else:
            sp[:] = b"\x00" * NES_W
            zero[:] = b"\x00" * NES_W

        frame = self.frame
        base = y * NES_W
        pal = self.pal
        hit = False
        left_bg = (mask & 0x02) != 0
        left_sp = (mask & 0x04) != 0
        for x in range(NES_W):
            b = bg[x]
            s = sp[x]
            if x < 8:
                if not left_bg:
                    b = 0
                if not left_sp:
                    s = 0
            if s and (not b or not prio[x]):
                c = 0x10 | s
            elif b:
                c = b
            else:
                c = 0
            if hit is False and b and zero[x] and x != 255:
                self.status |= 0x40
                hit = True
            frame[base + x] = pal[self.pal_index(c)]

    def _render_bg(self):
        bg = self.bg_idx
        table = 0x1000 if (self.ctrl & 0x10) else 0x0000
        fine_x = self.fine_x
        v = self.v
        x = 0
        first = True
        while x < NES_W:
            tile = self.nt_read(0x2000 | (v & 0x0FFF))
            attr = self.nt_read(0x23C0 | (v & 0x0C00) |
                                ((v >> 4) & 0x38) | ((v >> 2) & 0x07))
            shift = ((v >> 4) & 4) | (v & 2)
            p = (attr >> shift) & 3
            fy = (v >> 12) & 7
            a = table + tile * 16 + fy
            lo = self.chr_read(a)
            hi = self.chr_read(a + 8)
            i = fine_x if first else 0
            first = False
            while i < 8 and x < NES_W:
                bit = 7 - i
                px = ((lo >> bit) & 1) | (((hi >> bit) & 1) << 1)
                bg[x] = (p << 2) | px if px else 0
                x += 1
                i += 1
            v = _inc_x(v)

    def _render_sprites(self, y):
        oam = self.oam
        ctrl = self.ctrl
        big = (ctrl & 0x20) != 0
        h = 16 if big else 8
        table = 0x1000 if (ctrl & 0x08) else 0x0000
        sp = self.sp_idx
        prio = self.sp_pri
        zero = self.sp_zero
        sp[:] = b"\x00" * NES_W
        zero[:] = b"\x00" * NES_W
        count = 0
        for i in range(64):
            sy = oam[i * 4]
            row = y - 1 - sy
            if row < 0 or row >= h:
                continue
            count += 1
            if count > 8:
                self.status |= 0x20
                break
            tile = oam[i * 4 + 1]
            attr = oam[i * 4 + 2]
            sx = oam[i * 4 + 3]
            flip_h = (attr & 0x40) != 0
            flip_v = (attr & 0x80) != 0
            p = attr & 3
            behind = (attr & 0x20) != 0
            if flip_v:
                row = h - 1 - row
            if big:
                t = tile & 0xFE
                tb = (tile & 1) * 0x1000
                if row >= 8:
                    t += 1
                    row -= 8
                a = tb + t * 16 + row
            else:
                a = table + tile * 16 + row
            lo = self.chr_read(a)
            hi = self.chr_read(a + 8)
            for k in range(8):
                px_x = sx + k
                if px_x >= NES_W:
                    break
                bit = k if flip_h else 7 - k
                px = ((lo >> bit) & 1) | (((hi >> bit) & 1) << 1)
                if not px or sp[px_x]:
                    continue
                sp[px_x] = (p << 2) | px
                prio[px_x] = 1 if behind else 0
                if i == 0:
                    zero[px_x] = 1

    def end_line(self):
        """扫描线结束：MMC3 计数 + 垂直滚动推进。"""
        if self.mask & 0x18:
            self.v = _inc_y(self.v)
            self.v = (self.v & ~0x041F) | (self.t & 0x041F)
            self.cart.scanline_tick()

    def pre_render(self):
        """预渲染行：把 t 的垂直位拷回 v，否则画面会逐帧往下漂。"""
        if self.mask & 0x18:
            self.v = (self.v & ~0x7BE0) | (self.t & 0x7BE0)

    def set_vblank(self, on):
        if on:
            self.status |= 0x80
            if self.ctrl & 0x80:
                self.nes.cpu.nmi_pending = True
        else:
            self.status &= ~0x80
            self.sprite0_hit = False
            self.status &= ~0x40
            self.status &= ~0x20


def _inc_x(v):
    if (v & 0x001F) == 31:
        v = (v & ~0x001F) ^ 0x0400
    else:
        v += 1
    return v & 0x7FFF


def _inc_y(v):
    if (v & 0x7000) != 0x7000:
        v += 0x1000
    else:
        v &= ~0x7000
        y = (v & 0x03E0) >> 5
        if y == 29:
            y = 0
            v ^= 0x0800
        elif y == 31:
            y = 0
        else:
            y += 1
        v = (v & ~0x03E0) | (y << 5)
    return v & 0x7FFF


_LEN_TABLE = [10, 254, 20, 2, 40, 4, 80, 6, 160, 8, 60, 10, 14, 12, 26, 14,
              12, 16, 24, 18, 48, 20, 96, 22, 192, 24, 72, 26, 16, 28, 32, 30]
_DUTY = [(0, 0, 0, 0, 0, 0, 0, 1), (0, 0, 0, 0, 0, 0, 1, 1),
         (0, 0, 0, 0, 1, 1, 1, 1), (1, 1, 1, 1, 1, 1, 0, 0)]
_TRI_SEQ = [15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0,
            0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
_NOISE_PERIOD = [4, 8, 16, 32, 64, 96, 128, 160, 202, 254, 380, 508, 762,
                 1016, 2034, 4068]
_DMC_RATE = [428, 380, 340, 320, 286, 254, 226, 214, 190, 160, 142, 128,
             106, 84, 72, 54]
CPU_HZ = 1789773.0
SAMPLE_RATE = 44100


class _Pulse(object):
    def __init__(self, neg_ones):
        self.neg_ones = neg_ones
        self.enabled = False
        self.duty = 0
        self.seq = 0
        self.timer = 0
        self.phase = 0
        self.halt = False
        self.const = False
        self.vol = 0
        self.decay = 0
        self.divider = 0
        self.start = False
        self.sw_enable = False
        self.sw_period = 0
        self.sw_negate = False
        self.sw_shift = 0
        self.sw_div = 0
        self.sw_reload = False
        self.length = 0
        self.out = 0

    def write(self, r, v):
        if r == 0:
            self.duty = (v >> 6) & 3
            self.halt = (v & 0x20) != 0
            self.const = (v & 0x10) != 0
            self.vol = v & 0x0F
        elif r == 1:
            self.sw_enable = (v & 0x80) != 0
            self.sw_period = (v >> 4) & 7
            self.sw_negate = (v & 8) != 0
            self.sw_shift = v & 7
            self.sw_reload = True
        elif r == 2:
            self.timer = (self.timer & 0x700) | v
        else:
            self.timer = (self.timer & 0x0FF) | ((v & 7) << 8)
            if self.enabled:
                self.length = _LEN_TABLE[(v >> 3) & 0x1F]
            self.seq = 0
            self.start = True

    def target(self):
        t = self.timer >> self.sw_shift
        if self.sw_negate:
            t = -t - (1 if self.neg_ones else 0)
        return self.timer + t

    def muted(self):
        return self.timer < 8 or self.target() > 0x7FF

    def quarter(self):
        if self.start:
            self.start = False
            self.decay = 15
            self.divider = self.vol
        elif self.divider == 0:
            self.divider = self.vol
            if self.decay > 0:
                self.decay -= 1
            elif self.halt:
                self.decay = 15
        else:
            self.divider -= 1

    def half(self):
        if not self.halt and self.length > 0:
            self.length -= 1
        if self.sw_reload:
            self.sw_div = self.sw_period + 1
            self.sw_reload = False
        elif self.sw_div == 0:
            self.sw_div = self.sw_period + 1
            if self.sw_enable and self.sw_shift > 0 and not self.muted():
                t = self.target()
                if 0 <= t <= 0x7FF:
                    self.timer = t
        else:
            self.sw_div -= 1

    def sample(self, step):
        period = self.timer + 1
        self.phase += step
        while self.phase >= period:
            self.phase -= period
            self.seq = (self.seq + 1) & 7
        if self.length == 0 or self.muted():
            self.out = 0
        elif _DUTY[self.duty][self.seq]:
            self.out = self.vol if self.const else self.decay
        else:
            self.out = 0


class _Triangle(object):
    def __init__(self):
        self.enabled = False
        self.timer = 0
        self.phase = 0
        self.seq = 0
        self.control = False
        self.linear_reload = 0
        self.linear = 0
        self.reload_flag = False
        self.length = 0
        self.out = 0

    def write(self, r, v):
        if r == 0:
            self.control = (v & 0x80) != 0
            self.linear_reload = v & 0x7F
        elif r == 2:
            self.timer = (self.timer & 0x700) | v
        elif r == 3:
            self.timer = (self.timer & 0x0FF) | ((v & 7) << 8)
            if self.enabled:
                self.length = _LEN_TABLE[(v >> 3) & 0x1F]
            self.reload_flag = True

    def quarter(self):
        if self.reload_flag:
            self.linear = self.linear_reload
            self.reload_flag = False
        elif self.linear > 0:
            self.linear -= 1
        if self.control:
            self.reload_flag = True

    def half(self):
        if not self.control and self.length > 0:
            self.length -= 1

    def sample(self, step):
        period = self.timer + 1
        self.phase += step
        while self.phase >= period:
            self.phase -= period
            self.seq = (self.seq + 1) & 31
        if self.length == 0 or self.linear == 0 or self.timer < 2:
            self.out = 0
        else:
            self.out = _TRI_SEQ[self.seq]


class _Noise(object):
    def __init__(self):
        self.enabled = False
        self.period = _NOISE_PERIOD[0]
        self.phase = 0
        self.lfsr = 1
        self.mode = False
        self.halt = False
        self.const = False
        self.vol = 0
        self.decay = 0
        self.divider = 0
        self.start = False
        self.length = 0
        self.out = 0

    def write(self, r, v):
        if r == 0:
            self.halt = (v & 0x20) != 0
            self.const = (v & 0x10) != 0
            self.vol = v & 0x0F
        elif r == 2:
            self.mode = (v & 0x80) != 0
            self.period = _NOISE_PERIOD[v & 0x0F]
        elif r == 3:
            if self.enabled:
                self.length = _LEN_TABLE[(v >> 3) & 0x1F]
            self.start = True

    def quarter(self):
        if self.start:
            self.start = False
            self.decay = 15
            self.divider = self.vol
        elif self.divider == 0:
            self.divider = self.vol
            if self.decay > 0:
                self.decay -= 1
            elif self.halt:
                self.decay = 15
        else:
            self.divider -= 1

    def half(self):
        if not self.halt and self.length > 0:
            self.length -= 1

    def sample(self, step):
        self.phase += step
        while self.phase >= self.period:
            self.phase -= self.period
            bit = (self.lfsr ^ (self.lfsr >> (6 if self.mode else 1))) & 1
            self.lfsr = (self.lfsr >> 1) | (bit << 14)
        if self.length == 0:
            self.out = 0
        elif (self.lfsr & 1) == 0:
            self.out = self.vol if self.const else self.decay
        else:
            self.out = 0


class _Dmc(object):
    def __init__(self, nes):
        self.nes = nes
        self.irq_en = False
        self.loop = False
        self.rate = _DMC_RATE[0]
        self.level = 0
        self.addr = 0xC000
        self.len = 0
        self.bytes = 0
        self.bits = 0
        self.shift = 0
        self.acc = 0.0
        self.irq = False
        self.out = 0
        self.cur = 0xC000

    def write(self, r, v):
        if r == 0:
            self.irq_en = (v & 0x80) != 0
            self.loop = (v & 0x40) != 0
            self.rate = _DMC_RATE[v & 0x0F]
        elif r == 1:
            self.level = v & 0x7F
        elif r == 2:
            self.addr = 0xC000 + (v << 6)
        elif r == 3:
            self.len = (v << 4) + 1

    def restart(self):
        self.bytes = self.len
        self.cur = self.addr

    def sample(self, step):
        self.acc += step
        while self.acc >= self.rate:
            self.acc -= self.rate
            if self.bits == 0:
                if self.bytes == 0:
                    if self.loop:
                        self.restart()
                    else:
                        if self.irq_en:
                            self.irq = True
                        self.rate = 1 << 30
                        continue
                self.shift = self.nes.cpu_read(self.cur)
                self.cur = self.cur + 1 if self.cur < 0xFFFF else 0x8000
                self.bytes -= 1
                self.bits = 8
            bit = self.shift & 1
            self.shift >>= 1
            self.bits -= 1
            if bit:
                if self.level <= 125:
                    self.level += 2
            else:
                if self.level >= 2:
                    self.level -= 2
        self.out = self.level


class Apu(object):
    """2A03。波形按采样点生成（不是每个 CPU 周期），保证 Python 也能跑。"""

    def __init__(self, nes):
        self.nes = nes
        self.p1 = _Pulse(True)
        self.p2 = _Pulse(False)
        self.tri = _Triangle()
        self.noi = _Noise()
        self.dmc = _Dmc(nes)
        self.fc_pos = 0
        self.fc_idx = 0
        self.mode5 = False
        self.irq_inhibit = False
        self.frame_irq = False
        self.buf = []
        self.step = CPU_HZ / SAMPLE_RATE
        self.acc = 0.0
        self.enabled = True

    # ---- 寄存器 ----
    def write(self, a, v):
        r = a & 0x1F
        if 0x00 <= r <= 0x03:
            self.p1.write(r, v)
        elif 0x04 <= r <= 0x07:
            self.p2.write(r - 4, v)
        elif 0x08 <= r <= 0x0B:
            self.tri.write(r - 8, v)
        elif 0x0C <= r <= 0x0F:
            self.noi.write(r - 12, v)
        elif 0x10 <= r <= 0x13:
            self.dmc.write(r - 0x10, v)
        elif r == 0x15:
            self.p1.enabled = (v & 1) != 0
            self.p2.enabled = (v & 2) != 0
            self.tri.enabled = (v & 4) != 0
            self.noi.enabled = (v & 8) != 0
            if not self.p1.enabled:
                self.p1.length = 0
            if not self.p2.enabled:
                self.p2.length = 0
            if not self.tri.enabled:
                self.tri.length = 0
            if not self.noi.enabled:
                self.noi.length = 0
            self.dmc.irq = False
            if (v & 0x10) and self.dmc.bytes == 0:
                self.dmc.restart()
        elif r == 0x17:
            self.mode5 = (v & 0x80) != 0
            self.irq_inhibit = (v & 0x40) != 0
            if self.irq_inhibit:
                self.frame_irq = False
            self.fc_pos = 0
            self.fc_idx = 0

    def read(self, a):
        if (a & 0x1F) != 0x15:
            return 0
        v = 0
        if self.p1.length > 0:
            v |= 1
        if self.p2.length > 0:
            v |= 2
        if self.tri.length > 0:
            v |= 4
        if self.noi.length > 0:
            v |= 8
        if self.dmc.bytes > 0:
            v |= 0x10
        if self.frame_irq:
            v |= 0x40
        if self.dmc.irq:
            v |= 0x80
        self.frame_irq = False
        return v

    # ---- 推进 ----
    def advance(self, cycles):
        self.fc_pos += cycles
        while True:
            th = _frame_thresholds(self.mode5)
            if self.fc_idx < len(th) and self.fc_pos >= th[self.fc_idx]:
                half = self.fc_idx in (1, len(th) - 1)
                self._frame_event(half)
                if (not self.mode5) and self.fc_idx == len(th) - 1 \
                        and not self.irq_inhibit:
                    self.frame_irq = True
                self.fc_idx += 1
            else:
                break
        if self.fc_idx >= len(_frame_thresholds(self.mode5)):
            self.fc_pos -= _frame_thresholds(self.mode5)[-1]
            self.fc_idx = 0

        if not self.enabled:
            return
        self.acc += cycles
        step = self.step
        while self.acc >= step:
            self.acc -= step
            self._sample(step)

    def _frame_event(self, half):
        self.p1.quarter()
        self.p2.quarter()
        self.tri.quarter()
        self.noi.quarter()
        if half:
            self.p1.half()
            self.p2.half()
            self.tri.half()
            self.noi.half()

    def _sample(self, step):
        self.p1.sample(step)
        self.p2.sample(step)
        self.tri.sample(step)
        self.noi.sample(step)
        self.dmc.sample(step)
        p = self.p1.out + self.p2.out
        if p:
            pulse = 95.88 / (8128.0 / p + 100.0)
        else:
            pulse = 0.0
        t = self.tri.out / 8227.0 + self.noi.out / 12241.0 + self.dmc.out / 22638.0
        tnd = 159.79 / (1.0 / t + 100.0) if t else 0.0
        v = int((pulse + tnd) * 32000.0)
        if v > 32767:
            v = 32767
        elif v < -32768:
            v = -32768
        if len(self.buf) < 400000:
            self.buf.append(v)


def _frame_thresholds(mode5):
    if mode5:
        return _THRESH_5
    return _THRESH_4


_THRESH_4 = [7457, 14913, 22371, 29829]
_THRESH_5 = [7457, 14913, 37281, 44781]


class Nes(object):
    """把 CPU / PPU / APU / 卡带接起来。"""

    def __init__(self, rom):
        self.cart = Cart(rom)
        self.ram = bytearray(0x800)
        self.cpu = Cpu(self)
        self.ppu = Ppu(self)
        self.apu = Apu(self)
        self.joy = [0, 0]
        self.joy_shift = [0, 0]
        self.dma_pending = 0
        self.frame_count = 0
        lo = self.cpu_read(0xFFFC)
        hi = self.cpu_read(0xFFFD)
        self.cpu.reset(lo | (hi << 8))
        self.cpu.sp = 0xFD

    # ---- 总线 ----
    def cpu_read(self, a):
        a &= 0xFFFF
        if a < 0x2000:
            return self.ram[a & 0x7FF]
        if a < 0x4000:
            return self.ppu.reg_read(a)
        if a == 0x4015:
            v = self.apu.read(a)
            self.cart.irq_ack()
            return v
        if a == 0x4016:
            return self._joy_read(0)
        if a == 0x4017:
            return self._joy_read(1)
        if a < 0x4020:
            return 0
        if a < 0x6000:
            return 0
        return self.cart.cpu_read(a)

    def cpu_write(self, a, v):
        a &= 0xFFFF
        v &= 0xFF
        if a < 0x2000:
            self.ram[a & 0x7FF] = v
        elif a < 0x4000:
            self.ppu.reg_write(a, v)
        elif a == 0x4014:
            self._oam_dma(v)
        elif a == 0x4016:
            if v & 1:
                self.joy_shift[0] = 0
                self.joy_shift[1] = 0
        elif a < 0x4020:
            self.apu.write(a, v)
        elif a < 0x6000:
            pass
        else:
            self.cart.cpu_write(a, v)

    def _joy_read(self, i):
        v = 0
        if self.joy_shift[i] < 8:
            v = (self.joy[i] >> self.joy_shift[i]) & 1
        self.joy_shift[i] += 1
        return v | 0x40

    def _oam_dma(self, page):
        base = page << 8
        oam = self.ppu.oam
        start = self.ppu.oamaddr
        for i in range(256):
            oam[(start + i) & 0xFF] = self.cpu_read(base + i)
        self.dma_pending = 513 + (self.cpu.cycles & 1)

    # ---- 跑一帧 ----
    def run_frame(self):
        ppu = self.ppu
        cpu = self.cpu
        base = cpu.cycles
        for y in range(262):
            if y < 240:
                ppu.render_line(y)
                ppu.end_line()
            elif y == 241:
                ppu.set_vblank(True)
            if y == 261:
                ppu.set_vblank(False)
                ppu.pre_render()
            target = (y + 1) * 341
            start = cpu.cycles
            while (cpu.cycles - base) * 3 < target:
                cpu.step()
                if self.dma_pending:
                    cpu.cycles += self.dma_pending
                    self.dma_pending = 0
                cpu.irq_line = (self.cart.irq or self.apu.frame_irq
                                or self.apu.dmc.irq)
            self.apu.advance(cpu.cycles - start)
        self.frame_count += 1

    def take_audio(self):
        b = self.apu.buf
        self.apu.buf = []
        return b

    def frame_rgb(self, pal=NES_PALETTE):
        f = self.ppu.frame
        out = bytearray(NES_W * NES_H * 3)
        i = 0
        for v in f:
            r, g, b = pal[v & 0x3F]
            out[i] = r
            out[i + 1] = g
            out[i + 2] = b
            i += 3
        return bytes(out)

    def set_pad(self, i, buttons):
        self.joy[i] = buttons & 0xFF


# 手柄位（与 $4016 读出顺序一致）
BTN_A, BTN_B, BTN_SELECT, BTN_START = 1, 2, 4, 8
BTN_UP, BTN_DOWN, BTN_LEFT, BTN_RIGHT = 16, 32, 64, 128


# ------------------------------------------------------------------ NES 区域
# 内置演示 ROM：raw deflate + base64（由 make_demo_rom.py 生成，NROM + 程序生成的 CHR）
NES_DEMO_ROM_B64 = (
    "7c+/axNhGMDx595r2gzCxdqmNYTylvqDSBFFVCwB30UIQRyqQUfH/Al1EWfhxbUVAiVT3pTb7SBc"
    "tthBbhFcBMdMoUvV1CG+16QVXJwchO/n7rnnfZ/nfe/ee/TgcSkI5MzW5/b47brS/i78PHk4saJt"
    "oN19O6v9ZFa35f2znp3Tg686PXL6tLwr2/V6JbQibR2L+AUH6fd+spIO3Fq2Jpls3ZpsNelRW9y4"
    "JWqQHrvnVpSbsYHyb1LKvbKhcm+sGJe3gXGBXTTO2CXjG6Ldij/Nw05Se13brvle0fhNRdPO+1SQ"
    "uGjq1wtykH6LC1IJDsNhqLKROgw/TkYzviYno7yvidoN2jOxKH+SOFTLL971Wv7juVZ2lpZSA6+f"
    "5NMvTtkFE8+LzWW/m9PDeRlqibV8WEhLvqJluCrxqlTmOvtJzyqz3+/Z0DQ7zW7TmOj86s2oeOVO"
    "dLFyL7qwditavHw7Kl3biMrr1Wjp6l1pdMdZTJNMU2Oaun/tn1u+dKNae7K3Wf5U3tzbGI1GP3wc"
    "CwAAAAAAAAAAAAAAAAAAAAAAAAAAAADgP7OXSPK0N576s3tab3Qn1zQ1fq+fxssTMt7ZGWch1Wxa"
    "lbMMAAAAAAAAAAAAAAD+uV8="
)

NES_MAPPER_NAMES = {
    0: "NROM", 1: "MMC1", 2: "UxROM", 3: "CNROM", 4: "MMC3",
}

# 手柄动作：顺序和 BTN_* 的位一一对应，界面上的「按键设置」按这个顺序列出来
NES_ACTIONS = (
    ("a", "A", BTN_A),
    ("b", "B", BTN_B),
    ("select", "Select", BTN_SELECT),
    ("start", "Start", BTN_START),
    ("up", "上", BTN_UP),
    ("down", "下", BTN_DOWN),
    ("left", "左", BTN_LEFT),
    ("right", "右", BTN_RIGHT),
)

# 默认按键（keysym）
NES_DEFAULT_KEYS = ("x", "z", "Shift_L", "Return", "Up", "Down", "Left", "Right")

# 同一个键的左右 / 小键盘版本：直接查不到时再按这张表退一步
NES_KEY_ALIASES = {
    "Shift_R": "Shift_L",
    "Control_R": "Control_L",
    "Alt_R": "Alt_L",
    "KP_Enter": "Return",
}

# keysym -> 界面上显示的名字
NES_KEY_NAMES = {
    "Shift_L": "Shift", "Shift_R": "Shift",
    "Control_L": "Ctrl", "Control_R": "Ctrl",
    "Alt_L": "Alt", "Alt_R": "Alt",
    "Return": "Enter", "KP_Enter": "小键盘Enter",
    "space": "空格",
    "Up": "↑", "Down": "↓", "Left": "←", "Right": "→",
    "BackSpace": "Backspace", "Delete": "Delete", "Tab": "Tab", "Escape": "Esc",
    "minus": "-", "equal": "=", "comma": ",", "period": ".", "slash": "/",
    "grave": "`", "bracketleft": "[", "bracketright": "]", "backslash": "\\",
    "apostrophe": "'", "semicolon": ";",
}


def nes_key_name(keysym):
    """keysym 在界面上的显示名。"""
    if not keysym:
        return "无"
    name = NES_KEY_NAMES.get(keysym)
    if name:
        return name
    if len(keysym) == 1:
        return keysym.upper()
    if keysym.startswith("KP_") and keysym[3:].isdigit():
        return "小键盘" + keysym[3:]
    return keysym

# 预缩放调色板：每个调色板下标 -> 已经横向放大 scale 倍的 RGB 字节串
_NES_PAL_SCALED = {}


def _nes_scaled_palette(scale):
    tbl = _NES_PAL_SCALED.get(scale)
    if tbl is None:
        tbl = [bytes(NES_PALETTE[i & 0x3F]) * scale for i in range(256)]
        _NES_PAL_SCALED[scale] = tbl
    return tbl


class NesPanel(tk.Frame):
    """NES 模拟器区域。

    内核是上面的纯标准库实现；画面用 PhotoImage（PPM），声音走系统自带的
    aplay / paplay / ffplay（都没有就静音运行）。
    """

    # 内核按 44100 Hz 生成采样。纯 Python 跑不到 60 fps（大约 30 fps），
    # 每帧产生的采样比真实时间少，所以这里按「实际流逝的墙上时间」把每帧的采样
    # 线性重采样到 44100 Hz 再送出去：声音和画面一起慢，但不会断断续续，
    # 机器快一点慢一点都不用改这个值。
    AUDIO_RATE = 44100

    def __init__(self, master, scale=2):
        tk.Frame.__init__(self, master)
        self.scale = scale
        self.nes = None
        self.rom_name = ""
        self.running = False
        self.paused = False
        self.muted = False
        self._btn = 0
        self._fps = "-- FPS"
        self._fps_frames = 0
        self._fps_t0 = 0.0
        self._photo = None
        self._frame_q = queue.Queue(maxsize=2)
        self._audio_q = queue.Queue(maxsize=48)
        self._thread = None
        self._audio_thread = None
        self._audio_proc = None
        self._error = None
        self._rom_data = b""
        self._audio_t0 = None
        self._audio_sent = 0
        self._gen = 0
        self._keys = list(NES_DEFAULT_KEYS)

        bar = tk.Frame(self)
        bar.pack(fill="x")
        self.btn_open = ttk.Button(bar, text="打开 ROM", command=self._open_rom)
        self.btn_demo = ttk.Button(bar, text="演示 ROM", command=self._load_demo_click)
        self.btn_reset = ttk.Button(bar, text="重置", command=self._reset_click)
        self.btn_pause = ttk.Button(bar, text="暂停", command=self._pause_click)
        self.btn_mute = ttk.Button(bar, text="静音", command=self._mute_click)
        self.btn_keys = ttk.Button(bar, text="按键设置", command=self._open_key_map)
        for b in (self.btn_open, self.btn_demo, self.btn_reset,
                  self.btn_pause, self.btn_mute, self.btn_keys):
            b.pack(side="left", expand=True, fill="x", padx=1)

        self.canvas = tk.Canvas(self, width=NES_W * scale, height=NES_H * scale,
                                bd=0, highlightthickness=0, bg="black", takefocus=1)
        # expand=True：外框被拉高时画面居中，空白均分到上下两边
        self.canvas.pack(expand=True, pady=6)
        self._item = self.canvas.create_image(0, 0, anchor="nw")

        self.lbl = ttk.Label(self, anchor="center", justify="center")
        self.lbl.pack(fill="x")

        self.canvas.bind("<KeyPress>", self._on_key)
        self.canvas.bind("<KeyRelease>", self._on_key_up)
        self.canvas.bind("<Button-1>", lambda e: self.canvas.focus_set())

        self.load_default()

    # ---------------- ROM ----------------
    def load_rom(self, data, name):
        try:
            nes = Nes(data)
        except Exception as ex:
            self._error = "ROM 加载失败: %s" % ex
            self._update_info()
            return False
        self._rom_data = data
        self.nes = nes
        self.rom_name = name
        self._btn = 0
        self._error = None
        self._fps = "-- FPS"
        self._fps_frames = 0
        self._fps_t0 = time.time()
        self._audio_t0 = None
        self._update_info()
        return True

    def load_demo(self):
        raw = zlib.decompressobj(-15).decompress(base64.b64decode(NES_DEMO_ROM_B64))
        self.load_rom(raw, "演示 ROM")

    # 打开面板时优先找的本地 ROM（放在程序目录或当前目录即可，不内嵌、不分发）
    NES_LOCAL_ROMS = ("mario.nes",)

    def find_local_rom(self):
        dirs = []
        try:
            if getattr(sys, "frozen", False):
                dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
            else:
                dirs.append(os.path.dirname(os.path.abspath(__file__)))
        except Exception:
            pass
        try:
            dirs.append(os.getcwd())
        except Exception:
            pass
        for d in dirs:
            for name in self.NES_LOCAL_ROMS:
                try:
                    p = os.path.join(d, name)
                    if os.path.isfile(p):
                        return p
                except Exception:
                    pass
        return None

    def load_default(self):
        """先找本地 ROM，找不到（或加载失败）才用内置演示 ROM。"""
        path = self.find_local_rom()
        if path:
            try:
                with open(path, "rb") as f:
                    if self.load_rom(f.read(), os.path.basename(path)):
                        return
            except Exception:
                pass
        self.load_demo()

    def _load_demo_click(self):
        self.load_demo()
        self.canvas.focus_set()

    def _open_rom(self):
        path = filedialog.askopenfilename(
            title="Open NES ROM",
            filetypes=[("NES ROM", "*.nes"), ("All files", "*.*")])
        if path:
            try:
                with open(path, "rb") as f:
                    self.load_rom(f.read(), os.path.basename(path))
            except Exception as ex:
                self._error = "ROM 读取失败: %s" % ex
                self._update_info()
        self.canvas.focus_set()

    def _reset_click(self):
        if self._rom_data:
            try:
                self.nes = Nes(self._rom_data)
                self._btn = 0
                self._error = None
                self._update_info()
            except Exception as ex:
                self._error = "重置失败: %s" % ex
                self._update_info()
        self.canvas.focus_set()

    def _pause_click(self):
        self.paused = not self.paused
        self.btn_pause.configure(text="继续" if self.paused else "暂停")
        self.canvas.focus_set()

    def _mute_click(self):
        self.muted = not self.muted
        self.btn_mute.configure(text="取消静音" if self.muted else "静音")
        self.canvas.focus_set()

    # ---------------- 运行 ----------------
    def start(self):
        if self.running:
            return
        self.running = True
        self._gen += 1
        gen = self._gen
        self._open_audio()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._audio_thread = threading.Thread(target=self._audio_loop, daemon=True)
        self._audio_thread.start()
        self.canvas.focus_set()
        self.after(16, lambda: self._pump(gen))

    def stop(self):
        if not self.running:
            return
        self.running = False
        # 等两个线程收尾再关音频：不然快速连点「Try it !」会留下两套线程同时跑
        for t in (self._thread, self._audio_thread):
            if t is not None and t.is_alive():
                t.join(timeout=1.0)
        self._thread = None
        self._audio_thread = None
        self._close_audio()
        while True:
            try:
                self._frame_q.get_nowait()
            except queue.Empty:
                break
        while True:
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                break

    def _run_loop(self):
        while self.running:
            nes = self.nes
            if nes is None or self.paused:
                self._resync_audio()
                time.sleep(0.02)
                continue
            try:
                nes.run_frame()
            except Exception as ex:
                self._error = "运行出错: %s" % ex
                self.running = False
                break
            self._push_frame(nes)
            buf = nes.take_audio()
            if not self.muted and buf:
                self._push_audio(buf)

            self._fps_frames += 1
            now = time.time()
            if now - self._fps_t0 >= 0.5:
                self._fps = "%d FPS" % int(round(self._fps_frames / (now - self._fps_t0)))
                self._fps_frames = 0
                self._fps_t0 = now

    def _push_frame(self, nes):
        frame = nes.ppu.frame
        tbl = _nes_scaled_palette(self.scale)
        w = NES_W
        rows = []
        for y in range(NES_H):
            rows.append(b"".join(map(tbl.__getitem__, frame[y * w:(y + 1) * w]))
                        * self.scale)
        ppm = b"P6\n%d %d\n255\n" % (NES_W * self.scale, NES_H * self.scale)
        ppm += b"".join(rows)
        try:
            self._frame_q.put_nowait(ppm)
        except queue.Full:
            try:
                self._frame_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._frame_q.put_nowait(ppm)
            except queue.Full:
                pass

    # 暂停 / 换 ROM 之后重新对齐，避免攒出一大段要一口气补的采样
    def _resync_audio(self):
        self._audio_t0 = None
        self._audio_sent = 0

    # 把这一帧内核产生的采样线性重采样到「这段时间里该有的采样数」。
    # 这样无论模拟器跑多快多慢，声音都和画面同步，音调也不会忽高忽低。
    def _push_audio(self, buf):
        now = time.time()
        if self._audio_t0 is None:
            self._audio_t0 = now
            self._audio_sent = 0
        target = int((now - self._audio_t0) * self.AUDIO_RATE)
        n_out = target - self._audio_sent
        if n_out <= 0:
            return
        if n_out > self.AUDIO_RATE:          # 落后超过 1 秒：直接重新对齐
            self._audio_t0 = now
            self._audio_sent = 0
            return
        self._audio_sent = target

        n_in = len(buf)
        if n_in == n_out:
            data = array.array("h", buf).tobytes()
        else:
            out = array.array("h", bytes(2 * n_out))
            last = n_in - 1
            ratio = last / float(n_out - 1) if n_out > 1 else 0.0
            for i in range(n_out):
                pos = i * ratio
                j = int(pos)
                if j >= last:
                    out[i] = buf[last]
                else:
                    f = pos - j
                    a = buf[j]
                    out[i] = a + int((buf[j + 1] - a) * f)
            data = out.tobytes()
        try:
            self._audio_q.put_nowait(data)
        except queue.Full:
            try:
                self._audio_q.get_nowait()
            except queue.Empty:
                pass
            try:
                self._audio_q.put_nowait(data)
            except queue.Full:
                pass

    # gen：每次 start() 递增。上一轮遗留的 after 回调带着旧 gen，一进来就退出，
    # 不会和这一轮的回调链并排跑
    def _pump(self, gen):
        if not self.running or gen != self._gen:
            return
        try:
            ppm = self._frame_q.get_nowait()
        except queue.Empty:
            ppm = None
        if ppm is not None:
            try:
                self._photo = tk.PhotoImage(data=ppm)
                self.canvas.itemconfigure(self._item, image=self._photo)
            except tk.TclError:
                pass
        self._update_info()
        self.after(16, lambda: self._pump(gen))

    # ---------------- 声音 ----------------
    def _open_audio(self):
        rate = str(self.AUDIO_RATE)
        cmds = [
            ["aplay", "-q", "-f", "S16_LE", "-r", rate, "-c", "1", "-"],
            ["paplay", "--raw", "--format=s16le", "--rate=" + rate, "--channels=1"],
            ["ffplay", "-f", "s16le", "-ar", rate, "-ac", "1",
             "-nodisp", "-autoexit", "-loglevel", "quiet", "-"],
        ]
        for cmd in cmds:
            if not shutil.which(cmd[0]):
                continue
            try:
                self._audio_proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except Exception:
                continue
        self._audio_proc = None

    def _close_audio(self):
        proc = self._audio_proc
        self._audio_proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass

    def _audio_loop(self):
        while self.running:
            proc = self._audio_proc
            if proc is None or proc.stdin is None:
                time.sleep(0.1)
                continue
            try:
                chunk = self._audio_q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                proc.stdin.write(chunk)
            except Exception:
                self._audio_proc = None

    # ---------------- 按键 ----------------
    def _index_of(self, keysym):
        try:
            return self._keys.index(keysym)
        except ValueError:
            return -1

    def _action_of(self, keysym):
        """keysym -> 动作下标；直接查不到再按别名表 / 大小写退一步。"""
        index = self._index_of(keysym)
        if index >= 0:
            return index
        alias = NES_KEY_ALIASES.get(keysym)
        if alias is not None:
            index = self._index_of(alias)
            if index >= 0:
                return index
        # 字母键：按住 Shift 时 Tk 给的 keysym 会变成大写
        if len(keysym) == 1 and keysym.isalpha():
            other = keysym.lower() if keysym.isupper() else keysym.upper()
            return self._index_of(other)
        return -1

    def _on_key(self, event):
        index = self._action_of(event.keysym)
        if index < 0:
            return None
        self._btn |= NES_ACTIONS[index][2]
        if self.nes is not None:
            self.nes.set_pad(0, self._btn)
        return "break"

    def _on_key_up(self, event):
        index = self._action_of(event.keysym)
        if index < 0:
            return None
        self._btn &= ~NES_ACTIONS[index][2]
        if self.nes is not None:
            self.nes.set_pad(0, self._btn)
        return "break"

    # ---------------- 按键映射 ----------------
    def mapping_text(self):
        """当前映射，两行（信息行第二、三行用）。"""
        row1 = "  ".join("%s=%s" % (NES_ACTIONS[i][1], nes_key_name(self._keys[i]))
                         for i in range(4))
        row2 = "  ".join("%s=%s" % (NES_ACTIONS[i][1], nes_key_name(self._keys[i]))
                         for i in range(4, 8))
        return row1 + "\n" + row2

    def set_key(self, action, keysym):
        """把某个动作改成另一个键；这个键如果已经被别的动作占着，两边对调。"""
        if action < 0 or action >= len(self._keys) or not keysym:
            return
        if len(keysym) == 1 and keysym.isalpha():
            keysym = keysym.lower()
        for i, cur in enumerate(self._keys):
            if i != action and cur == keysym:
                self._keys[i] = self._keys[action]
                break
        self._keys[action] = keysym
        self._update_info()

    def reset_keys(self):
        self._keys = list(NES_DEFAULT_KEYS)
        self._update_info()

    def _open_key_map(self):
        dlg = tk.Toplevel(self)
        dlg.title("NES Key Mapping")          # 窗口标题由窗口管理器绘制，固定用 ASCII
        dlg.transient(self.winfo_toplevel())
        dlg.resizable(False, False)
        state = {"capturing": -1}

        body = ttk.Frame(dlg, padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="点「修改」后按下手柄要用的键（Esc 取消）",
                  foreground="gray").grid(row=0, column=0, columnspan=3,
                                          sticky="w", pady=(0, 8))

        value_lbl = []
        edit_btn = []
        for i, (_key, name, _bit) in enumerate(NES_ACTIONS):
            ttk.Label(body, text=name, width=8).grid(row=i + 1, column=0, sticky="w")
            v = ttk.Label(body, width=16, relief="solid", borderwidth=1, anchor="w")
            v.grid(row=i + 1, column=1, sticky="we", padx=(6, 6), pady=2)
            b = ttk.Button(body, text="修改", width=10,
                           command=lambda idx=i: _begin(idx))
            b.grid(row=i + 1, column=2, pady=2)
            value_lbl.append(v)
            edit_btn.append(b)

        def refresh():
            for i in range(len(NES_ACTIONS)):
                value_lbl[i].configure(text=nes_key_name(self._keys[i]))

        def _begin(index):
            state["capturing"] = index
            for i, b in enumerate(edit_btn):
                b.configure(text="请按键…" if i == index else "修改")
            # 焦点移到对话框本身：否则按回车 / 空格会先触发当前聚焦的按钮
            dlg.focus_set()

        def _cancel():
            state["capturing"] = -1
            for b in edit_btn:
                b.configure(text="修改")

        def _on_key(event):
            if state["capturing"] < 0:
                return None
            if event.keysym == "Escape":
                _cancel()
                return "break"
            keysym = event.keysym
            # 字母键统一存小写：按住 Shift 时 Tk 给的是大写
            if len(keysym) == 1 and keysym.isalpha():
                keysym = keysym.lower()
            self.set_key(state["capturing"], keysym)
            _cancel()
            refresh()
            return "break"

        dlg.bind("<KeyPress>", _on_key)

        foot = ttk.Frame(body)
        foot.grid(row=len(NES_ACTIONS) + 1, column=0, columnspan=3,
                  sticky="we", pady=(10, 0))
        ttk.Button(foot, text="恢复默认",
                   command=lambda: (self.reset_keys(), refresh())).pack(side="left")
        ttk.Button(foot, text="关闭", command=dlg.destroy).pack(side="right")

        refresh()
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        dlg.grab_set()
        dlg.wait_window(dlg)
        self.canvas.focus_set()

    # ---------------- 提示 ----------------
    def _update_info(self):
        if self._error:
            self.lbl.configure(text=self._error, foreground="#b00020")
            return
        nes = self.nes
        if nes is None:
            self.lbl.configure(text="没有加载 ROM", foreground="#b00020")
            return
        mapper = NES_MAPPER_NAMES.get(nes.cart.mapper, "mapper %d" % nes.cart.mapper)
        self.lbl.configure(
            text="%s · %s · %s\n%s"
                 % (self.rom_name, mapper, self._fps, self.mapping_text()),
            foreground="gray")

class SerialTool(tk.Tk):
    def __init__(self):
        super().__init__()
        # 标题栏由窗口管理器绘制，不共享本进程的 fontconfig 配置；
        # 窗口管理器缺中文字体时中文标题会显示成方块，所以标题固定用纯 ASCII
        self.title(APP_TITLE)

        # ---- 运行状态 ----
        self.port_fd = None
        self.ssh_proc = None
        self.rx_count = 0
        self.tx_count = 0
        self.closing = False
        self.decoder = None
        self.log_file = None
        self.q = queue.Queue()
        self._t0 = time.perf_counter()

        # ---- 终端状态 ----
        self.term = TermScreen()
        self._esc = False
        self._osc = False
        self._osc_st = False
        self._seq = None
        self._app_mode = False
        self._ts_pending = True
        self._dirty = False
        self._last_render = 0.0
        self._tags = set()

        # ---- 程序员计算器 ----
        self.calc = None
        self.calc_visible = False
        self.nes = None
        self.nes_visible = False

        # ---- SSH ----
        self._ssh_hosts = []
        self._ssh_alias = None
        self._askpass_dir = None

        # ---- 字体：优先挑一个带中文字形的（否则中文会显示成方块） ----
        try:
            fams = set(tkfont.families(self))
        except tk.TclError:
            fams = set()
        self.ui_family = next((f for f in UI_FAMILIES if f in fams), None)
        self.mono_family = next((f for f in MONO_FAMILIES if f in fams), None)
        # 只有在候选里真的命中了中文字体才算 OK（"Sans"/"Monospace" 是兜底，不算）
        self.cjk_ok = any(f in fams for f in UI_FAMILIES if f != "Sans")
        if self.mono_family is None:
            self.mono_family = "Monospace"
        if self.ui_family is None:
            self.ui_family = "Sans"

        self.font_mono = tkfont.Font(family=self.mono_family, size=10)
        self.font_mono_bold = tkfont.Font(family=self.mono_family, size=10, weight="bold")
        self.font_ui = tkfont.Font(family=self.ui_family, size=10)

        # ---- emoji：单独一个字体，字号让它的步进正好等于 2 个终端单元格 ----
        self.emoji_family = next((f for f in EMOJI_FAMILIES if f in fams), None)
        self.font_emoji = self._make_emoji_font()

        # Tk 自带的命名字体（messagebox 正文用 TkCaptionFont、菜单/下拉列表用 TkDefaultFont 等）
        # 默认指向系统字体，系统没有中文字体时弹窗正文又会变方块，这里统一改成本进程选中的字体
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
                     "TkCaptionFont", "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(name, self).configure(family=self.ui_family)
            except (tk.TclError, KeyError):
                pass
        try:
            tkfont.nametofont("TkFixedFont", self).configure(family=self.mono_family)
        except (tk.TclError, KeyError):
            pass
        # Tk 自带对话框（文件选择等）的按钮/标签文案走 msgcat，强制英文，
        # 不依赖系统有没有中文字体
        try:
            self.tk.eval("package require msgcat")
            self.tk.eval("::msgcat::mclocale en")
        except tk.TclError:
            pass

        if not self.cjk_ok:
            sys.stderr.write("警告：没有找到带中文字形的字体，界面中文可能显示成方块；"
                             "请使用打包版（内置 Noto Sans Mono CJK SC）\n")

        if os.environ.get("SERIALTOOL_DEBUG"):
            sys.stderr.write("font: ui=%s mono=%s cjk_ok=%s emoji=%s\n" %
                             (self.ui_family, self.mono_family, self.cjk_ok,
                              self.emoji_family))

        try:
            style = ttk.Style(self)
            style.configure(".", font=self.font_ui)
            style.configure("TLabel", font=self.font_ui)
            style.configure("TCheckbutton", font=self.font_ui)
            style.configure("TButton", font=self.font_ui)
            style.configure("TCombobox", font=self.font_ui)
            style.configure("TEntry", font=self.font_ui)
            style.configure("TLabelframe.Label", font=self.font_ui)
        except tk.TclError:
            pass

        self._build_ui()
        self._load_ports()
        self._load_ssh_hosts()
        if not self.cjk_ok:
            sys.stderr.write(
                "提示：系统里没有找到中文字体，界面和终端里的中文会显示成方块。\n"
                "      安装任一中文字体即可，例如：\n"
                "      sudo apt install fonts-wqy-microhei   # 或 fonts-noto-cjk\n")
            self.lbl_status.configure(text="未找到中文字体，中文将显示为方块", foreground="red")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(30, self._tick)

    # ------------------------------------------------------------------ UI
    def _make_icon(self, scale=8):
        size = 16 * scale
        rows = []
        for y in range(16):
            line = bytearray()
            row = MARIO[y]
            for x in range(16):
                ch = row[x] if x < len(row) else "."
                rgb = MARIO_COLORS.get(ch)
                px = bytes(rgb) + b"\xff" if rgb else b"\x00\x00\x00\x00"
                line += px * scale
            for _ in range(scale):
                rows.append(bytes(line))
        png = _png_bytes(size, size, rows)
        return tk.PhotoImage(data=base64.b64encode(png).decode("ascii"))

    def _build_ui(self):
        try:
            self._icon = self._make_icon()
            self.iconphoto(True, self._icon)
        except Exception:
            pass

        main = ttk.Frame(self, padding=8)
        main.pack(fill="both", expand=True)

        # ---------- 左侧控制面板 ----------
        # 高度固定（见 _freeze_columns）：只钉在上边缘，不随窗口拉伸
        left = tk.Frame(main, bd=1, relief="solid")
        left.pack(side="left", padx=(0, 8), anchor="n")
        self.left_frame = left

        # 串口设置
        gb1 = ttk.LabelFrame(left, text="串口设置", padding=6)
        gb1.pack(fill="x", padx=6, pady=(6, 0))
        gb1.columnconfigure(1, weight=1)

        ttk.Label(gb1, text="串口号").grid(row=0, column=0, sticky="w", pady=2)
        self.cmb_port = ttk.Combobox(gb1, width=10)
        self.cmb_port.grid(row=0, column=1, sticky="we", padx=(6, 4), pady=2)
        self.btn_refresh = ttk.Button(gb1, text="刷新", width=5, command=self._load_ports)
        self.btn_refresh.grid(row=0, column=2, pady=2)

        ttk.Label(gb1, text="波特率").grid(row=1, column=0, sticky="w", pady=2)
        self.cmb_baud = ttk.Combobox(gb1, values=BAUD_RATES, state="readonly")
        self.cmb_baud.set(115200)
        self.cmb_baud.grid(row=1, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        ttk.Label(gb1, text="数据位").grid(row=2, column=0, sticky="w", pady=2)
        self.cmb_databits = ttk.Combobox(gb1, values=DATA_BITS, state="readonly")
        self.cmb_databits.set(8)
        self.cmb_databits.grid(row=2, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        ttk.Label(gb1, text="停止位").grid(row=3, column=0, sticky="w", pady=2)
        self.cmb_stopbits = ttk.Combobox(gb1, values=STOP_BITS, state="readonly")
        self.cmb_stopbits.set("1")
        self.cmb_stopbits.grid(row=3, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        ttk.Label(gb1, text="校验位").grid(row=4, column=0, sticky="w", pady=2)
        self.cmb_parity = ttk.Combobox(gb1, values=PARITIES, state="readonly")
        self.cmb_parity.set(PARITIES[0])
        self.cmb_parity.grid(row=4, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        ttk.Label(gb1, text="流控").grid(row=5, column=0, sticky="w", pady=2)
        self.cmb_flow = ttk.Combobox(gb1, values=FLOW_CTRL, state="readonly")
        self.cmb_flow.set(FLOW_CTRL[0])
        self.cmb_flow.grid(row=5, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        self.chk_dtr = tk.BooleanVar(value=False)
        self.chk_rts = tk.BooleanVar(value=False)
        ttk.Checkbutton(gb1, text="DTR", variable=self.chk_dtr,
                        command=self._apply_modem).grid(row=6, column=0, sticky="w", pady=2)
        ttk.Checkbutton(gb1, text="RTS", variable=self.chk_rts,
                        command=self._apply_modem).grid(row=6, column=1, sticky="w", pady=2)

        self.btn_open = ttk.Button(gb1, text="打开串口", command=self._on_open_click)
        self.btn_open.grid(row=7, column=0, columnspan=3, sticky="we", pady=(6, 2))

        # SSH 连接
        gb2 = ttk.LabelFrame(left, text="SSH 连接", padding=6)
        gb2.pack(fill="x", padx=6, pady=(6, 0))
        gb2.columnconfigure(1, weight=1)

        ttk.Label(gb2, text="地址").grid(row=0, column=0, sticky="w", pady=2)
        self.cmb_host = ttk.Combobox(gb2, font=self.font_mono)
        self.cmb_host.grid(row=0, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)
        self.cmb_host.bind("<<ComboboxSelected>>", self._on_ssh_host_selected)
        self.cmb_host.bind("<KeyRelease>", self._on_host_typed)

        ttk.Label(gb2, text="用户").grid(row=1, column=0, sticky="w", pady=2)
        self.ent_user = ttk.Entry(gb2, font=self.font_mono)
        self.ent_user.grid(row=1, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        ttk.Label(gb2, text="端口").grid(row=2, column=0, sticky="w", pady=2)
        self.ent_port = ttk.Entry(gb2, font=self.font_mono)
        self.ent_port.insert(0, "22")
        self.ent_port.grid(row=2, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        ttk.Label(gb2, text="密钥").grid(row=3, column=0, sticky="w", pady=2)
        self.ent_key = ttk.Entry(gb2, font=self.font_mono)
        self.ent_key.grid(row=3, column=1, sticky="we", padx=(6, 4), pady=2)
        ttk.Button(gb2, text="...", width=3, command=self._on_key_browse).grid(row=3, column=2, pady=2)

        # 密码：只喂给 ssh 的 askpass，不写入 ~/.ssh/config、不写日志
        ttk.Label(gb2, text="密码").grid(row=4, column=0, sticky="w", pady=2)
        self.ent_pwd = ttk.Entry(gb2, font=self.font_mono, show="*")
        self.ent_pwd.grid(row=4, column=1, columnspan=2, sticky="we", padx=(6, 0), pady=2)

        self.btn_ssh = ttk.Button(gb2, text="连接 SSH", command=self._on_ssh_click)
        self.btn_ssh.grid(row=5, column=0, columnspan=3, sticky="we", pady=(6, 2))

        # 工具
        gb_tool = ttk.LabelFrame(left, text="工具", padding=6)
        gb_tool.pack(fill="x", padx=6, pady=(6, 0))
        self.btn_calc = ttk.Button(gb_tool, text="程序员计算器", command=self._toggle_calc)
        self.btn_calc.pack(fill="x", pady=2)
        self.btn_nes = ttk.Button(gb_tool, text="Try it !", command=self._toggle_nes)
        self.btn_nes.pack(fill="x", pady=2)

        # 弹性空白：把下面两组推到底部（与 Windows 版布局一致）
        tk.Frame(left).pack(fill="both", expand=True)

        # 显示选项
        gb3 = ttk.LabelFrame(left, text="显示选项", padding=6)
        gb3.pack(fill="x", padx=6, pady=(6, 0))
        gb3.columnconfigure(1, weight=1)

        self.chk_ts = tk.BooleanVar(value=False)
        ttk.Checkbutton(gb3, text="时间戳", variable=self.chk_ts,
                        command=self._on_ts_toggle).grid(row=0, column=0, sticky="w", pady=2)
        self.cmb_ts = ttk.Combobox(gb3, values=TS_FORMATS, state="disabled")
        self.cmb_ts.set(TS_FORMATS[0])
        self.cmb_ts.grid(row=0, column=1, sticky="we", padx=(6, 0), pady=2)

        self.chk_hex = tk.BooleanVar(value=False)
        ttk.Checkbutton(gb3, text="HEX显示", variable=self.chk_hex).grid(row=1, column=0, sticky="w", pady=2)

        # 数据管理
        gb4 = ttk.LabelFrame(left, text="数据管理", padding=6)
        gb4.pack(fill="x", padx=6, pady=(6, 6))
        gb4.columnconfigure(0, weight=1)
        gb4.columnconfigure(1, weight=1)

        ttk.Button(gb4, text="清空接收", command=self._on_clear).grid(row=0, column=0, sticky="we", padx=(0, 3), pady=2)
        ttk.Button(gb4, text="保存数据", command=self._on_save_rx).grid(row=0, column=1, sticky="we", padx=(3, 0), pady=2)

        self.chk_log = tk.BooleanVar(value=False)
        ttk.Checkbutton(gb4, text="记录日志", variable=self.chk_log,
                        command=self._on_log_changed).grid(row=1, column=0, sticky="w", pady=2)
        self.path_var = tk.StringVar(value="当前目录")
        self.ent_path = ttk.Entry(gb4, textvariable=self.path_var, state="readonly", width=8)
        self.ent_path.grid(row=1, column=1, sticky="we", padx=(6, 4), pady=2)
        ttk.Button(gb4, text="...", width=3, command=self._on_browse).grid(row=1, column=2, pady=2)

        # ---------- 程序员计算器：嵌在控制区和接收区之间，默认隐藏 ----------
        # 外框和左侧功能区一样（ttk.LabelFrame），里面再放无框的面板。
        # 外框高度和左侧功能区一样固定（见 _freeze_columns）：同一个上边缘、同一个下边缘，
        # 窗口怎么变都不会被拉长，里面的元素也就不会散开
        self.calc_box = ttk.LabelFrame(main, text="程序员计算器", padding=6)
        self.calc = CalcFrame(self.calc_box, self.mono_family, self.ui_family)
        self.calc.pack(fill="both", expand=True)

        # ---------- NES 模拟器：同样嵌在控制区和接收区之间，默认隐藏 ----------
        self.nes_box = ttk.LabelFrame(main, text="NES 模拟器", padding=6)
        self.nes = NesPanel(self.nes_box, scale=2)
        self.nes.pack(fill="both", expand=True)

        # ---------- 右侧接收区 ----------
        right = ttk.LabelFrame(main, text="接收区", padding=6)
        right.pack(side="left", fill="both", expand=True)
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        self.txt = tk.Text(right, width=80, height=50, wrap="word", font=self.font_mono,
                           undo=False, maxundo=0, padx=4, pady=2)
        vsb = ttk.Scrollbar(right, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=vsb.set)
        self.txt.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")

        self.right_frame = right

        self.txt.bind("<KeyPress>", self._on_key)
        self.txt.bind("<Button-3>", self._on_ctx_menu)

        self.ctx = tk.Menu(self, tearoff=0, font=self.font_ui)
        self.ctx.add_command(label="复制", command=self._copy_selection)
        self.ctx.add_command(label="粘贴到终端", command=self._ctx_paste)
        self.ctx.add_command(label="全选", command=self._select_all)

        # ---------- 状态栏 ----------
        bar = ttk.Frame(self)
        bar.pack(side="bottom", fill="x")
        self.lbl_status = ttk.Label(bar, text="串口未打开", foreground="gray")
        self.lbl_status.pack(side="left", padx=8, pady=2)
        self.lbl_rx = ttk.Label(bar, text="接收: 0")
        self.lbl_rx.pack(side="left", padx=8, pady=2)
        self.lbl_tx = ttk.Label(bar, text="发送: 0")
        self.lbl_tx.pack(side="left", padx=8, pady=2)

        # ---------- 尺寸：80x50 终端，超出屏幕则压缩行数 ----------
        self.update_idletasks()
        avail = self.winfo_screenheight() - 60
        if self.winfo_reqheight() > avail:
            line_h = max(1, self.font_mono.metrics("linespace"))
            over = self.winfo_reqheight() - avail
            new_rows = max(10, int(self.txt.cget("height")) - int(over // line_h) - 1)
            self.txt.configure(height=new_rows)
            self.update_idletasks()

        self._freeze_columns()

        self.minsize(600, self.winfo_reqheight())
        self.geometry("%dx%d" % (self.winfo_reqwidth(), self.winfo_reqheight()))

    # 左侧功能区、计算器外框、NES 外框：高度固定成「各自内容所需的高度」
    # （三者取同一个值，上下边缘对齐），只钉在上边缘 —— 窗口拉高拉矮都不会再跟着变，
    # 只有接收区跟着伸缩。不取接收区的高度：否则几块里面会留出大片空白
    def _freeze_columns(self):
        self.update_idletasks()
        h = max(self.left_frame.winfo_reqheight(),
                self.calc_box.winfo_reqheight(),
                self.nes_box.winfo_reqheight())
        # 关掉几何传播后必须把宽高一起写死，否则请求尺寸会退回默认的 1×1
        lw = self.left_frame.winfo_reqwidth()
        cw = self.calc_box.winfo_reqwidth()
        nw = self.nes_box.winfo_reqwidth()
        self.left_frame.pack_propagate(False)
        self.left_frame.configure(width=lw, height=h)
        self.calc_box.pack_propagate(False)
        self.calc_box.configure(width=cw, height=h)
        self.nes_box.pack_propagate(False)
        self.nes_box.configure(width=nw, height=h)
        self.update_idletasks()

    # 计算器嵌在控制区右边：显示时窗口加宽，接收区整体右移，终端列数不变
    def _toggle_calc(self):
        self.calc_visible = not self.calc_visible
        self.btn_calc.configure(text="隐藏计算器" if self.calc_visible else "程序员计算器")
        self._layout_side_panels()
        (self.calc if self.calc_visible else self.txt).focus_set()

    # NES 模拟器：同样嵌在控制区右边
    def _toggle_nes(self):
        self.nes_visible = not self.nes_visible
        self.btn_nes.configure(text="隐藏 NES" if self.nes_visible else "Try it !")
        self._layout_side_panels()
        if self.nes_visible:
            self.nes.start()
        else:
            self.nes.stop()
            self.txt.focus_set()

    # 按「功能区 / 计算器 / NES / 接收区」的顺序重新排位，再按内容调整窗口大小
    def _layout_side_panels(self):
        self.calc_box.pack_forget()
        self.nes_box.pack_forget()
        # 高度已固定、只钉在上边缘：外框上下边缘和左侧功能区对齐
        if self.calc_visible:
            self.calc_box.pack(side="left", padx=(0, 8), anchor="n",
                               before=self.right_frame)
        if self.nes_visible:
            self.nes_box.pack(side="left", padx=(0, 8), anchor="n",
                              before=self.right_frame)
        self.update_idletasks()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        if w > sw:                       # 屏幕放不下：贴左边，接收区会被挤一点
            self.geometry("%dx%d+%d+%d" % (sw, h, 0, max(0, self.winfo_y())))
        else:
            self.geometry("%dx%d" % (w, h))

    def _on_ts_toggle(self):
        self.cmb_ts.configure(state="readonly" if self.chk_ts.get() else "disabled")

    def _set_config_enabled(self, enabled):
        self.cmb_port.configure(state="normal" if enabled else "disabled")
        self.btn_refresh.configure(state="normal" if enabled else "disabled")
        for w in (self.cmb_baud, self.cmb_databits, self.cmb_stopbits,
                  self.cmb_parity, self.cmb_flow):
            w.configure(state="readonly" if enabled else "disabled")


    # ------------------------------------------------------------ 串口
    def _load_ports(self):
        current = self.cmb_port.get()
        ports = set()
        for pattern in PORT_PATTERNS:
            for p in glob.glob(pattern):
                try:
                    if os.path.exists(p):
                        ports.add(p)
                except OSError:
                    pass
        items = sorted(ports)
        self.cmb_port["values"] = items
        if current in items:
            self.cmb_port.set(current)
        elif items:
            self.cmb_port.set(items[0])

    def _configure_port(self, fd):
        baud = int(self.cmb_baud.get())
        baud_const = getattr(termios, "B%d" % baud, None)
        if baud_const is None:
            raise ValueError("不支持的波特率: %d" % baud)

        attrs = termios.tcgetattr(fd)
        iflag, oflag, cflag, lflag, _ispeed, _ospeed, cc = attrs

        # 原始模式
        iflag &= ~(termios.IGNBRK | termios.BRKINT | termios.PARMRK | termios.ISTRIP |
                   termios.INLCR | termios.IGNCR | termios.ICRNL |
                   termios.IXON | termios.IXOFF)
        oflag &= ~termios.OPOST
        lflag &= ~(termios.ECHO | termios.ECHONL | termios.ICANON |
                   termios.ISIG | termios.IEXTEN)
        cflag &= ~(termios.CSIZE | termios.PARENB | termios.PARODD | termios.CSTOPB)
        cflag &= ~getattr(termios, "CRTSCTS", 0)

        cflag |= {5: termios.CS5, 6: termios.CS6,
                  7: termios.CS7, 8: termios.CS8}[int(self.cmb_databits.get())]

        # 1.5 停止位在 termios 下不支持，按 2 位处理
        if self.cmb_stopbits.get() in ("1.5", "2"):
            cflag |= termios.CSTOPB

        p = PARITIES.index(self.cmb_parity.get())
        cmspar = getattr(termios, "CMSPAR", 0)
        if p == 1:
            cflag |= termios.PARENB | termios.PARODD
        elif p == 2:
            cflag |= termios.PARENB
        elif p == 3:
            cflag |= termios.PARENB | termios.PARODD | cmspar
        elif p == 4:
            cflag |= termios.PARENB | cmspar

        f = FLOW_CTRL.index(self.cmb_flow.get())
        if f in (1, 3):
            cflag |= getattr(termios, "CRTSCTS", 0)
        if f in (2, 3):
            iflag |= termios.IXON | termios.IXOFF

        cc[termios.VMIN] = 0
        cc[termios.VTIME] = 0

        termios.tcsetattr(fd, termios.TCSANOW,
                          [iflag, oflag, cflag, lflag, baud_const, baud_const, cc])

    def _apply_modem(self):
        if self.port_fd is None:
            return
        try:
            bits = struct.unpack("I", fcntl.ioctl(self.port_fd, TIOCMGET, struct.pack("I", 0)))[0]
            bits = bits | TIOCM_DTR if self.chk_dtr.get() else bits & ~TIOCM_DTR
            bits = bits | TIOCM_RTS if self.chk_rts.get() else bits & ~TIOCM_RTS
            fcntl.ioctl(self.port_fd, TIOCMSET, struct.pack("I", bits))
        except OSError:
            pass

    def _on_open_click(self):
        if self.port_fd is not None:
            self._close_port()
            return
        dev = self.cmb_port.get().strip()
        if not dev:
            messagebox.showwarning(DLG_NOTICE, "请选择串口")
            return
        if self.ssh_proc is not None:
            self._disconnect_ssh("已断开 SSH")

        try:
            fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as e:
            messagebox.showerror(DLG_ERROR, "打开串口失败: %s" % e)
            return
        try:
            self._configure_port(fd)
        except Exception as e:
            os.close(fd)
            messagebox.showerror(DLG_ERROR, "配置串口失败: %s" % e)
            return

        self.port_fd = fd
        self.decoder = codecs.getincrementaldecoder("gbk")(errors="replace")
        self._t0 = time.perf_counter()
        self._reset_terminal_state()
        self._apply_modem()

        self.btn_open.configure(text="关闭串口")
        self.lbl_status.configure(
            text="已打开 %s %s,%s,%s,%s" % (dev, self.cmb_baud.get(), self.cmb_databits.get(),
                                            self.cmb_parity.get(), self.cmb_stopbits.get()),
            foreground="green")
        self._set_config_enabled(False)
        threading.Thread(target=self._serial_reader, args=(fd,), daemon=True).start()
        self.txt.focus_set()

    def _close_port(self):
        fd, self.port_fd = self.port_fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        self._stop_logging()
        self.btn_open.configure(text="打开串口")
        self.lbl_status.configure(text="串口未打开", foreground="gray")
        self._set_config_enabled(True)

    def _serial_reader(self, fd):
        while not self.closing and self.port_fd == fd:
            try:
                r, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                continue
            self.rx_count += len(data)
            self.q.put(data)

    # ------------------------------------------------------------- SSH
    def _on_key_browse(self):
        path = filedialog.askopenfilename(title=DLG_PICK_KEY)
        if path:
            self.ent_key.delete(0, "end")
            self.ent_key.insert(0, path)

    def _make_askpass(self):
        """生成一个极小的 askpass 脚本，把密码交给 ssh。

        密码只在环境变量里传给这个脚本：既不写进脚本文件，也不进 argv，
        所以不会出现在 ~/.ssh/config、日志或 ps 输出里。
        """
        try:
            d = tempfile.mkdtemp(prefix="serialtool-askpass-")
            os.chmod(d, 0o700)
            path = os.path.join(d, "askpass.sh")
            with open(path, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\n"
                        "printf '%s\\n' \"$SERIALTOOL_SSH_PASSWORD\"\n")
            os.chmod(path, 0o700)
            self._askpass_dir = d
            return path
        except Exception:
            self._askpass_dir = None
            return None

    def _cleanup_askpass(self):
        d, self._askpass_dir = self._askpass_dir, None
        if d:
            shutil.rmtree(d, ignore_errors=True)

    def _on_ssh_click(self):
        if self.ssh_proc is not None:
            self._disconnect_ssh("SSH 已断开")
            return
        if self.port_fd is not None:
            self._close_port()

        host = self.cmb_host.get().strip()
        user = self.ent_user.get().strip()
        port = self.ent_port.get().strip() or "22"
        key = self.ent_key.get().strip()
        password = self.ent_pwd.get()
        alias = self._ssh_alias

        if not alias and not host:
            messagebox.showwarning(DLG_NOTICE, "请输入地址")
            return
        if not alias and not user:
            messagebox.showwarning(DLG_NOTICE, "请输入用户")
            return
        try:
            port_num = int(port)
        except ValueError:
            port_num = 22
        if port_num <= 0:
            port_num = 22
        dest = "%s@%s:%d" % (user, host, port_num) if user else (alias or host)

        args = ["ssh", "-tt", "-o", "StrictHostKeyChecking=accept-new"]
        if alias:
            args.append(alias)          # 别名：完全交给 ~/.ssh/config
        else:
            if port_num != 22:
                args += ["-p", str(port_num)]
            if key:
                args += ["-i", key]
            args.append("%s@%s" % (user, host))

        # 填了密码：给 ssh 配一个 askpass 程序（零依赖，不需要 sshpass）
        env = None
        if password:
            script = self._make_askpass()
            if script:
                env = os.environ.copy()
                env["SSH_ASKPASS"] = script
                env["SSH_ASKPASS_REQUIRE"] = "force"
                env["SERIALTOOL_SSH_PASSWORD"] = password
                env.pop("DISPLAY", None)      # askpass 走 force，不需要 X11

        try:
            self.ssh_proc = subprocess.Popen(args, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE,
                                             stderr=subprocess.PIPE,
                                             bufsize=0, env=env)
        except FileNotFoundError:
            self.ssh_proc = None
            self._cleanup_askpass()
            messagebox.showerror(DLG_ERROR, "未找到 ssh 命令，请安装 openssh-client")
            return
        except Exception as e:
            self.ssh_proc = None
            self._cleanup_askpass()
            messagebox.showerror(DLG_ERROR, "SSH 连接失败: %s" % e)
            return

        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._reset_terminal_state()
        self.btn_ssh.configure(text="断开 SSH")
        self.lbl_status.configure(text="SSH: " + dest, foreground="green")

        for f in (self.ssh_proc.stdout, self.ssh_proc.stderr):
            threading.Thread(target=self._ssh_reader, args=(f,), daemon=True).start()

        if not alias:
            self._append_host_to_config(host, user, port, key)
        self.txt.focus_set()

    def _disconnect_ssh(self, msg):
        p, self.ssh_proc = self.ssh_proc, None
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass
            for f in (p.stdin, p.stdout, p.stderr):
                try:
                    if f:
                        f.close()
                except Exception:
                    pass
        self._cleanup_askpass()
        self.btn_ssh.configure(text="连接 SSH")
        self.lbl_status.configure(text=msg, foreground="gray")

    def _ssh_reader(self, f):
        try:
            fileno = f.fileno()
        except Exception:
            return
        while not self.closing and self.ssh_proc is not None:
            try:
                r, _, _ = select.select([fileno], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not r:
                continue
            try:
                data = os.read(fileno, 4096)
            except OSError:
                break
            if not data:
                break
            self.rx_count += len(data)
            self.q.put(data)
        self.q.put(EOF)

    # ---------------------------------------------------------- 收发
    def _comms_open(self):
        return self.port_fd is not None or self.ssh_proc is not None

    def _send_text(self, s):
        if self.port_fd is not None:
            try:
                os.write(self.port_fd, s.encode("gbk", "replace"))
            except OSError:
                pass
            return
        if self.ssh_proc is not None:
            try:
                self.ssh_proc.stdin.write(s.encode("utf-8", "replace"))
                self.ssh_proc.stdin.flush()
            except Exception:
                pass

    def _send_bytes(self, data):
        if self.port_fd is not None:
            try:
                os.write(self.port_fd, data)
            except OSError:
                pass
            return
        if self.ssh_proc is not None:
            try:
                self.ssh_proc.stdin.write(data)
                self.ssh_proc.stdin.flush()
            except Exception:
                pass

    def _bump_tx(self, n):
        self.tx_count += n
        self.lbl_tx.configure(text="发送: %d" % self.tx_count)

    def _tick(self):
        try:
            while True:
                item = self.q.get_nowait()
                if item is EOF:
                    self._disconnect_ssh("SSH 已断开")
                else:
                    self._append_receive(item)
        except queue.Empty:
            pass

        now = time.perf_counter()
        if self._dirty and now - self._last_render >= 0.04:
            self._dirty = False
            self._last_render = now
            self._render_terminal()
        self.after(30, self._tick)


    # ------------------------------------------------------ 接收与终端
    def _reset_terminal_state(self):
        self._esc = False
        self._osc = False
        self._osc_st = False
        self._seq = None
        self._app_mode = False
        self._ts_pending = True
        self.term.Clear()
        self._dirty = True

    def _decode(self, data):
        if self.decoder is None:
            self.decoder = codecs.getincrementaldecoder("gbk")(errors="replace")
        return self.decoder.decode(data)

    def _append_receive(self, data):
        if self.chk_hex.get():
            ts = self._timestamp_now()
            line = ts + " ".join("%02X" % b for b in data) + "\n"
            self.txt.insert("end", line)
            self.txt.see("end")
            self._write_log(line)
        else:
            s = self._decode(data)
            self._write_log(s)
            self._process_terminal(s)
        self.lbl_rx.configure(text="接收: %d" % self.rx_count)

    def _timestamp_now(self):
        if not self.chk_ts.get():
            return ""
        if self.cmb_ts.current() == 1:
            el = time.perf_counter() - self._t0
            total_micros = int(el * 1000000)
            micros = total_micros % 1000000
            total_seconds = total_micros // 1000000
            return "[%02d:%02d.%06d] " % (total_seconds // 60, total_seconds % 60, micros)
        now = datetime.now()
        return now.strftime("[%H:%M:%S.") + "%03d] " % (now.microsecond // 1000)

    def _insert_timestamp(self):
        if not self._ts_pending:
            return
        self._ts_pending = False
        if not self.chk_ts.get():
            return
        ts = self._timestamp_now()
        for ch in ts:
            self.term.Put(ch)

    def _reset_esc(self):
        self._esc = False
        self._osc = False
        self._seq = None

    def _process_terminal(self, s):
        for c in s:
            if self._osc_st:
                self._osc_st = False
                if c == "\\":
                    continue                      # ESC \ (ST)

            if self._esc:
                self._seq.append(c)
                if self._osc:
                    if c == "\a":                 # BEL 结束 OSC
                        self._reset_esc()
                    elif c == "\x1b":
                        self._reset_esc()
                        self._osc_st = True
                    elif len(self._seq) > 512:
                        self._reset_esc()
                    continue
                if len(self._seq) == 1:
                    if c == "]":
                        self._osc = True
                    continue                       # 首字符：[ ? P 等
                if self._seq[0] == "[":
                    if ("A" <= c <= "Z") or ("a" <= c <= "z") or c == "~":
                        self._handle_ansi("".join(self._seq))
                        self._reset_esc()
                    elif len(self._seq) > 64:
                        self._reset_esc()
                else:
                    self._reset_esc()              # 两字符转义（ESC 7 / ESC M ...）
                continue

            if c == "\x1b":
                self._esc = True
                self._osc = False
                self._seq = []
            elif c == "\r":
                self.term.Col = 0
            elif c == "\n":
                self.term.LineFeed()
                self._ts_pending = True
            elif c in ("\b", "\x7f"):
                self.term.Backspace()
            elif c == "\t":
                self._insert_timestamp()
                for _ in range(4):
                    self.term.Put(" ")
            elif c >= " ":
                self._insert_timestamp()
                self.term.Put(c)
        self._dirty = True

    def _handle_ansi(self, seq):
        if seq.startswith("[?1h"):
            self._app_mode = True
            return
        if seq.startswith("[?1l"):
            self._app_mode = False
            return
        self.term.HandleAnsi(seq)

    def _make_emoji_font(self):
        """挑一个像素字号，让 emoji 的步进尽量接近 2 个终端单元格。"""
        if not self.emoji_family:
            return None
        try:
            target = 2 * self.font_mono.measure("M")
            best = None
            for px in range(6, 49):
                f = tkfont.Font(family=self.emoji_family, size=-px)
                try:
                    w = f.measure("\U0001F600")
                except tk.TclError:
                    continue
                err = abs(w - target)
                if best is None or err < best[0]:
                    best = (err, f)
            return best[1] if best else None
        except tk.TclError:
            return None

    @staticmethod
    def _is_emoji_cell(text):
        if not text:
            return False
        cp = ord(text[0])
        if 0xD800 <= cp <= 0xDBFF and len(text) > 1:
            lo = ord(text[1])
            if 0xDC00 <= lo <= 0xDFFF:
                cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00)
        return 0x1F000 <= cp <= 0x1FAFF

    def _tag_for(self, a, emoji=False):
        fg = a & 0x0F
        bg = (a >> 4) & 0x0F
        bold = bool(a & TermScreen.BOLD)
        if bold and fg > 0:
            fg += 8
        if a & TermScreen.REV:
            fg, bg = bg, fg
            if bg == 0:
                bg = 8
        name = "t%d_%d_%d%s" % (fg, bg, 1 if bold else 0, "_e" if emoji else "")
        if name not in self._tags:
            kw = {}
            if fg > 0:
                kw["foreground"] = PAL[min(fg, 16)]
            if bg > 0:
                kw["background"] = PAL[min(bg, 16)]
            if emoji and self.font_emoji is not None:
                kw["font"] = self.font_emoji
            elif bold:
                kw["font"] = self.font_mono_bold
            self.txt.tag_configure(name, **kw)
            self._tags.add(name)
        return name

    def _render_terminal(self):
        txt = self.txt
        sel = None
        try:
            if txt.tag_ranges("sel"):
                sel = (txt.index("sel.first"), txt.index("sel.last"))
        except tk.TclError:
            sel = None

        txt.delete("1.0", "end")
        first = True
        for row in self.term.rows:
            if not first:
                txt.insert("end", "\n")
            first = False
            i = 0
            n = len(row)
            while i < n:
                a = row[i][1]
                e = self._is_emoji_cell(row[i][0])
                j = i
                while j < n and row[j][1] == a and self._is_emoji_cell(row[j][0]) == e:
                    j += 1
                txt.insert("end", "".join(c for c, _ in row[i:j] if c),
                           (self._tag_for(a, e),))
                i = j
        txt.see("end")

        if sel:
            try:
                txt.tag_add("sel", sel[0], sel[1])
            except tk.TclError:
                pass


    # ---------------------------------------------------- 键盘与菜单
    def _has_selection(self):
        return bool(self.txt.tag_ranges("sel"))

    def _copy_selection(self):
        try:
            s = self.txt.get("sel.first", "sel.last")
        except tk.TclError:
            return False
        if not s:
            return False
        try:
            self.clipboard_clear()
            self.clipboard_append(s)
        except tk.TclError:
            return False
        return True

    def _clipboard_get(self):
        try:
            return self.clipboard_get()
        except tk.TclError:
            return ""

    def _select_all(self):
        self.txt.tag_add("sel", "1.0", "end")

    def _ctx_paste(self):
        clip = self._clipboard_get()
        if clip:
            self._send_text(clip)
            self._bump_tx(len(clip))

    def _on_ctx_menu(self, event):
        try:
            self.ctx.entryconfigure("复制", state="normal" if self._has_selection() else "disabled")
            self.ctx.tk_popup(event.x_root, event.y_root)
        finally:
            self.ctx.grab_release()

    def _on_key(self, event):
        keysym = event.keysym
        ctrl = bool(event.state & 0x0004)
        alt = bool(event.state & (0x0008 | 0x0080))
        shift = bool(event.state & 0x0001)
        active = self._comms_open()

        if keysym == "BackSpace":
            if active:
                self._send_bytes(b"\x08")
                self._bump_tx(1)
            return "break"

        letter = keysym.lower()
        if ctrl and not alt and not shift and len(letter) == 1 and "a" <= letter <= "z":
            if letter == "c" and self._copy_selection():
                return "break"                       # 有选中：复制
            if letter == "v":                        # 粘贴到终端
                clip = self._clipboard_get()
                if clip and active:
                    self._send_text(clip)
                    self._bump_tx(len(clip))
                return "break"
            if letter == "a" and not active:
                self._select_all()
                return "break"
            if active:                               # 其余 Ctrl+字母 -> 控制字符
                self._send_bytes(bytes([ord(letter) - 96]))
                self._bump_tx(1)
            return "break"

        if ctrl and not alt and not shift and keysym == "space":
            if active:
                self._send_bytes(b"\x00")
                self._bump_tx(1)
            return "break"

        seq = None
        if keysym == "Up":
            seq = "\x1bOA" if self._app_mode else "\x1b[A"
        elif keysym == "Down":
            seq = "\x1bOB" if self._app_mode else "\x1b[B"
        elif keysym == "Right":
            seq = "\x1bOC" if self._app_mode else "\x1b[C"
        elif keysym == "Left":
            seq = "\x1bOD" if self._app_mode else "\x1b[D"
        elif keysym == "ISO_Left_Tab":         # Shift+Tab：反向补全（CBT）
            seq = "\x1b[Z"
        elif keysym in KEY_SEQ:
            seq = KEY_SEQ[keysym]
        elif keysym in FKEY_SEQ:
            seq = FKEY_SEQ[keysym]
        if seq is not None:
            if active:
                self._send_text(seq)
                self._bump_tx(len(seq))
            return "break"

        ch = event.char
        if ch in ("\r", "\n"):
            if active:
                self._send_text("\r")
                self._bump_tx(1)
            return "break"
        if ch and len(ch) == 1 and ord(ch) >= 32:
            if active:
                self._send_text(ch)
                self._bump_tx(1)
            return "break"
        return "break"

    # ---------------------------------------------------- 数据管理
    def _on_clear(self):
        self.term.Clear()
        self._esc = False
        self._osc = False
        self._osc_st = False
        self._seq = None
        self._ts_pending = True
        self._dirty = True
        self.txt.delete("1.0", "end")

    def _save_dir(self):
        d = self.path_var.get().strip()
        if not d or d == "当前目录":
            # 打包成单文件后 __file__ 在临时解压目录，必须改用可执行文件所在目录
            if getattr(sys, "frozen", False):
                return os.path.dirname(os.path.abspath(sys.executable))
            return os.path.dirname(os.path.abspath(__file__))
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        return d

    def _port_name_for_file(self):
        dev = self.cmb_port.get().strip()
        return os.path.basename(dev) if dev else "COM"

    def _on_browse(self):
        d = filedialog.askdirectory(title=DLG_PICK_DIR)
        if d:
            self.path_var.set(d)

    def _on_save_rx(self):
        path = os.path.join(self._save_dir(),
                            "receive_%s_%s.txt" % (self._port_name_for_file(),
                                                   datetime.now().strftime("%Y%m%d_%H%M%S")))
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.txt.get("1.0", "end-1c"))
            self.lbl_status.configure(text="已保存: " + path, foreground="green")
        except Exception as e:
            messagebox.showerror(DLG_ERROR, "保存失败: %s" % e)

    def _write_log(self, text):
        if self.log_file is not None:
            try:
                self.log_file.write(text)
                self.log_file.flush()
            except Exception:
                pass

    def _on_log_changed(self):
        if not self.chk_log.get():
            self._stop_logging()
            return
        path = os.path.join(self._save_dir(),
                            "log_%s_%s.log" % (self._port_name_for_file(),
                                               datetime.now().strftime("%Y%m%d_%H%M%S")))
        try:
            self.log_file = open(path, "a", encoding="utf-8")
            self.log_file.write("=== 串口日志 %s ===\n" %
                                datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3])
            if self.port_fd is not None:
                self.log_file.write("端口: %s  波特率: %s  数据位: %s  停止位: %s  校验: %s\n" % (
                    self.cmb_port.get(), self.cmb_baud.get(), self.cmb_databits.get(),
                    self.cmb_stopbits.get(), self.cmb_parity.get()))
            self.log_file.flush()
            self.lbl_status.configure(text="日志记录中: " + path, foreground="blue")
        except Exception as e:
            messagebox.showerror(DLG_ERROR, "创建日志文件失败: %s" % e)
            self.log_file = None
            self.chk_log.set(False)

    def _stop_logging(self):
        f, self.log_file = self.log_file, None
        if f is not None:
            try:
                f.write("\n")
                f.write("=== 日志结束 %s ===\n" %
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3])
                f.close()
            except Exception:
                pass
        if self.chk_log.get():
            self.chk_log.set(False)
        if self.port_fd is not None:
            self.lbl_status.configure(
                text="已打开 %s %s,%s,%s,%s" % (self.cmb_port.get(), self.cmb_baud.get(),
                                                self.cmb_databits.get(), self.cmb_parity.get(),
                                                self.cmb_stopbits.get()),
                foreground="green")

    # ------------------------------------------------ ~/.ssh/config
    def _load_ssh_hosts(self):
        entries = []
        path = os.path.expanduser("~/.ssh/config")
        cur = []
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    for raw in f:
                        line = raw.strip()
                        if not line or line.startswith("#"):
                            continue
                        parts = re.split(r"[ \t=]+", line, 1)
                        keyword = parts[0].lower()
                        value = parts[1].strip() if len(parts) > 1 else ""
                        if keyword == "host":
                            cur = []
                            for alias in value.split():
                                if any(ch in alias for ch in "*?!"):
                                    continue
                                e = {"alias": alias, "hostname": "", "user": "",
                                     "port": "", "key": "", "proxyjump": ""}
                                cur.append(e)
                                entries.append(e)
                        elif cur:
                            for e in cur:
                                if keyword == "hostname":
                                    e["hostname"] = value
                                elif keyword == "user":
                                    e["user"] = value
                                elif keyword == "port":
                                    e["port"] = value
                                elif keyword == "proxyjump":
                                    e["proxyjump"] = value
                                elif keyword == "identityfile" and not e["key"]:
                                    v = value
                                    if v.startswith("~"):
                                        v = os.path.join(os.path.expanduser("~"), v[1:].lstrip("/\\"))
                                    e["key"] = v
            except OSError:
                pass
        self._ssh_hosts = entries
        self.cmb_host["values"] = [e["alias"] for e in entries]

    def _on_ssh_host_selected(self, event=None):
        alias = self.cmb_host.get()
        for e in self._ssh_hosts:
            if e["alias"] == alias:
                self.cmb_host.set(e["hostname"] or e["alias"])
                self.ent_user.delete(0, "end")
                self.ent_user.insert(0, e["user"])
                self.ent_port.delete(0, "end")
                self.ent_port.insert(0, e["port"] or "22")
                self.ent_key.delete(0, "end")
                self.ent_key.insert(0, e["key"])
                self._ssh_alias = e["alias"]   # 记住别名：连接时交给 ssh 解析
                return
        self._ssh_alias = None

    def _on_host_typed(self, event=None):
        self._ssh_alias = None               # 手动输入地址：按显式主机连接

    def _append_host_to_config(self, host, user, port, key):
        try:
            for e in self._ssh_hosts:
                if e["alias"] == host or e["hostname"] == host:
                    return
            path = os.path.expanduser("~/.ssh/config")
            lines = ["", "Host " + host, "  HostName " + host, "  User " + user]
            if port and port != "22":
                lines.append("  Port " + port)
            if key:
                lines.append("  IdentityFile " + key)
            with open(path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            self._load_ssh_hosts()
        except Exception:
            pass

    # ------------------------------------------------------------ 退出
    def _on_close(self):
        self.closing = True
        self._stop_logging()
        if self.ssh_proc is not None:
            self._disconnect_ssh("SSH 已断开")
        self._cleanup_askpass()
        if self.port_fd is not None:
            fd, self.port_fd = self.port_fd, None
            try:
                os.close(fd)
            except OSError:
                pass
        if self.nes is not None:
            try:
                self.nes.stop()
            except Exception:
                pass
        self.destroy()


def main():
    bundled = _setup_bundled_fonts()
    try:
        app = SerialTool()
    except tk.TclError as e:
        if "display" in str(e).lower():
            sys.stderr.write(
                "无法连接图形显示环境（$DISPLAY / $WAYLAND_DISPLAY 未设置）。\n"
                "请在图形桌面下运行，或通过 ssh -X / VNC 转发后再启动。\n")
            raise SystemExit(1)
        raise
    app.mainloop()


if __name__ == "__main__":
    main()
