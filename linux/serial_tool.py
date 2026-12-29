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
APP_VERSION = "1.1.10"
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
# 设备信息（USB / PCIe）：直接读 sysfs，不依赖 lsusb / lspci，也不需要 root
# ==================================================================
# 类别 / 速度 / PCI 类名一律用规范里的原始英文名，不翻译（和 Windows 版保持一致）
USB_CLASS_NAMES = {
    0x00: "USB_DEVICE_CLASS_RESERVED", 0x01: "Audio",
    0x02: "Communications and CDC Control", 0x03: "Human Interface Device",
    0x05: "Physical Interface", 0x06: "Image", 0x07: "Printer", 0x08: "Mass Storage",
    0x09: "Hub", 0x0A: "CDC Data", 0x0B: "Smart Card", 0x0D: "Content Security",
    0x0E: "Video", 0x0F: "Personal Healthcare", 0x10: "Audio/Video", 0x11: "Billboard",
    0x12: "USB Type-C Bridge", 0xDC: "Diagnostic Device", 0xE0: "Wireless Controller",
    0xEF: "Miscellaneous", 0xFE: "Application Specific", 0xFF: "Vendor Specific",
}

USB_SPEED_NAMES = {
    "1.5": "Low-Speed", "12": "Full-Speed", "480": "High-Speed",
    "5000": "SuperSpeed", "10000": "SuperSpeedPlus 10G", "20000": "SuperSpeedPlus 20G",
}

# PCI 基础类（class >> 16）
PCI_CLASS_NAMES = {
    0x00: "Unclassified", 0x01: "Mass Storage Controller", 0x02: "Network Controller",
    0x03: "Display Controller", 0x04: "Multimedia Controller", 0x05: "Memory Controller",
    0x06: "Bridge", 0x07: "Simple Communication Controller",
    0x08: "Base System Peripheral", 0x09: "Input Device Controller",
    0x0A: "Docking Station", 0x0B: "Processor", 0x0C: "Serial Bus Controller",
    0x0D: "Wireless Controller", 0x0E: "Intelligent I/O Controller",
    0x0F: "Satellite Communication Controller", 0x10: "Encryption Controller",
    0x11: "Signal Processing Controller", 0x12: "Processing Accelerator",
    0x13: "Non-Essential Instrumentation", 0x40: "Coprocessor", 0xFF: "Unassigned",
}

# 常见的 (基础类, 子类)
PCI_SUBCLASS_NAMES = {
    (0x01, 0x00): "SCSI Storage Controller", (0x01, 0x01): "IDE", (0x01, 0x04): "RAID",
    (0x01, 0x06): "SATA", (0x01, 0x08): "NVM", (0x01, 0x80): "Other Storage Controller",
    (0x02, 0x00): "Ethernet Controller", (0x02, 0x80): "Other Network Controller",
    (0x03, 0x00): "VGA Controller", (0x03, 0x01): "XGA Controller",
    (0x03, 0x02): "3D Controller", (0x03, 0x80): "Other Display Controller",
    (0x04, 0x00): "Video Controller", (0x04, 0x01): "Audio Controller",
    (0x04, 0x03): "Audio Device",
    (0x06, 0x00): "Host Bridge", (0x06, 0x01): "ISA Bridge", (0x06, 0x04): "PCI-to-PCI Bridge",
    (0x06, 0x80): "Other Bridge",
    (0x08, 0x00): "Interrupt Controller", (0x08, 0x01): "DMA Controller",
    (0x08, 0x02): "Timer", (0x08, 0x03): "RTC Controller",
    (0x08, 0x05): "SD Host Controller", (0x08, 0x80): "Other Base System Peripheral",
    (0x0C, 0x00): "FireWire (IEEE 1394)", (0x0C, 0x03): "USB Controller",
    (0x0C, 0x05): "SMBus Controller", (0x0C, 0x07): "InfiniBand Controller",
    (0x0C, 0x09): "CAN Controller", (0x0C, 0x80): "Other Serial Bus Controller",
}

_IDS_CACHE = {}

# sysfs 根目录（单独提成常量，自检时可以指到一棵假树上）
USB_SYSFS = "/sys/bus/usb/devices"
PCI_SYSFS = "/sys/bus/pci/devices"

# PCI 地址形如 0000:00:1c.0
_PCI_ADDR_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")

# C0 控制字符 + DEL：解码时要按它们切段，不能喂给多字节解码器
_CTRL_BYTES_RE = re.compile(rb"[\x00-\x1f\x7f]")

# 可选的 usb.ids / pci.ids（hwdata）：有就显示厂商和设备名字，没有就只显示十六进制 ID
USB_IDS_PATHS = ("/usr/share/hwdata/usb.ids", "/usr/share/misc/usb.ids",
                 "/var/lib/usbutils/usb.ids", "/usr/share/usb.ids")
PCI_IDS_PATHS = ("/usr/share/hwdata/pci.ids", "/usr/share/misc/pci.ids",
                 "/usr/share/pci.ids")


def _sysfs_read(path, default=""):
    try:
        with open(path, "r", errors="replace") as fh:
            return fh.read().strip()
    except (IOError, OSError):
        return default


def _sysfs_link(path):
    try:
        return os.path.basename(os.readlink(path))
    except (IOError, OSError):
        return ""


def _hex_or_none(text):
    try:
        return int(text, 16)
    except (TypeError, ValueError):
        return None


def _is_hex4(text):
    """像 8086 / 1d6b 这样的 4 位十六进制 ID（用来识别 ids 文件里的子系统行）"""
    return len(text) == 4 and _hex_or_none(text) is not None


def _load_id_table(kind):
    """可选：读系统的 usb.ids / pci.ids（hwdata），没有就返回空表。

    返回 (厂商表, 设备表)：厂商表 {vid: 名称}，设备表 {(vid, did): 名称}。
    ids 文件是可选的增强信息，读不到就只显示十六进制 ID。
    """
    if kind in _IDS_CACHE:
        return _IDS_CACHE[kind]
    paths = USB_IDS_PATHS if kind == "usb" else PCI_IDS_PATHS
    vendors, devices = {}, {}
    for path in paths:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", errors="replace") as fh:
                cur = None
                for line in fh:
                    if not line.strip() or line.lstrip().startswith("#"):
                        continue
                    lead = line[:len(line) - len(line.lstrip(" \t"))]
                    if "\t" in lead:
                        level = lead.count("\t")
                    else:
                        level = len(lead) // 4
                    parts = line.split(None, 1)
                    if len(parts) != 2:
                        continue
                    num = _hex_or_none(parts[0])
                    if num is None:
                        continue            # "C 01  ..." 这类类别行
                    if level == 0:
                        cur = num
                        vendors[num] = parts[1].strip()
                    elif level == 1 and cur is not None:
                        # 子系统行是「厂商ID 设备ID 名称」，第二个字段也是 4 位十六进制，跳过
                        fields = parts[1].split(None, 1)
                        if len(fields) == 2 and _is_hex4(fields[0]):
                            continue
                        devices[(cur, num)] = parts[1].strip()
        except (IOError, OSError):
            pass
        break
    _IDS_CACHE[kind] = (vendors, devices)
    return _IDS_CACHE[kind]


class DevFrame(tk.Frame):
    """USB / PCIe 设备信息面板。

    全部信息来自 sysfs（/sys/bus/usb、/sys/bus/pci），不需要 lsusb / lspci，也不需要 root；
    系统里装了 hwdata（usb.ids / pci.ids）就顺带显示厂商和设备名字。
    """

    def __init__(self, master, mono_family, ui_family):
        super().__init__(master)
        self.font_mono = tkfont.Font(family=mono_family, size=9)
        self.font_ui = tkfont.Font(family=ui_family, size=9)
        self._info = {}          # tree item -> [(键, 值), ...]
        self._mode = "usb"       # "usb" / "pci"
        self._usb_root = None
        self._pci_root = None
        self._detail_lines = 1     # 详情当前有多少行
        self._detail_h = 0         # 上一次设给详情框的行数（避免 Configure 里来回改）
        self._n_usb = 0
        self._n_pci = 0

        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Button(bar, text="刷新", command=self.refresh).pack(side="left")
        ttk.Button(bar, text="复制", command=self._copy_detail).pack(side="left", padx=4)
        self.lbl_sum = ttk.Label(bar, text="", font=self.font_ui)
        self.lbl_sum.pack(side="left", padx=4)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        # 详情高度贴合内容（weight=0），其余高度全部给树；
        # 两行都 weight=1 的话详情会被拉成 20 多行，底部留一大片空白。
        body.rowconfigure(0, weight=1)
        body.rowconfigure(1, weight=0)
        body.rowconfigure(2, weight=0)
        body.columnconfigure(0, weight=1)
        self.body = body

        self.tree = ttk.Treeview(body, show="tree", height=12)
        self.tree.column("#0", width=330)
        vsb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")

        # wrap="none" + 横向滚动条：长行不折行（折行会让贴合内容算出来的高度不准）
        self.detail = tk.Text(body, height=1, width=44, wrap="none", font=self.font_mono,
                              state="disabled", padx=4, pady=2)
        dvsb = ttk.Scrollbar(body, orient="vertical", command=self.detail.yview)
        dhsb = ttk.Scrollbar(body, orient="horizontal", command=self.detail.xview)
        self.detail.configure(yscrollcommand=dvsb.set, xscrollcommand=dhsb.set)
        self.detail.grid(row=1, column=0, sticky="nsew", pady=(4, 0))
        dvsb.grid(row=1, column=1, sticky="ns", pady=(4, 0))
        dhsb.grid(row=2, column=0, sticky="ew")

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        # 面板高度定了之后（第一次 Configure）再按实际高度收一次详情高度
        self.body.bind("<Configure>", lambda _e: self._fit_detail(self._detail_lines))
        self.refresh()

    # ---------------------------------------------------------- 模式切换
    def set_mode(self, mode):
        """只显示 USB 或 PCIe 其中一棵子树（另一棵 detach 掉，随时能挂回来）。

        mode: "usb" 或 "pci"，由主窗口的「USB 设备信息」/「PCIe 设备信息」两个按钮传进来。
        """
        self._mode = mode
        self._apply_mode()

    def _apply_mode(self):
        usb = self._mode == "usb"
        # 汇总只显示当前模式那一类的数量
        self.lbl_sum.configure(text=("USB %d 个节点" % self._n_usb) if usb
                               else ("PCIe %d 个设备" % self._n_pci))
        mine, other = (self._usb_root, self._pci_root) if usb else (self._pci_root, self._usb_root)
        tops = self.tree.get_children("")
        if other and self.tree.exists(other) and other in tops:
            self.tree.detach(other)
        if mine and self.tree.exists(mine) and mine not in self.tree.get_children(""):
            self.tree.move(mine, "", "end")

        tops = self.tree.get_children("")
        if not tops:
            self._show_detail(None)
            return
        # 根节点只是个分类标题，没有详情；直接选中下面第一个设备
        pick = tops[0]
        if not self._info.get(pick) and self.tree.get_children(pick):
            pick = self.tree.get_children(pick)[0]
        self.tree.selection_set(pick)
        self.tree.see(pick)
        self._on_select()

    # ---------------------------------------------------------- 刷新
    def refresh(self):
        for item in self.tree.get_children(""):
            self.tree.delete(item)
        self._info = {}

        self._usb_root = self.tree.insert("", "end", text="USB", open=True)
        self._n_usb = self._fill_usb(self._usb_root)
        self._pci_root = self.tree.insert("", "end", text="PCI / PCIe", open=True)
        self._n_pci = self._fill_pci(self._pci_root)

        self._apply_mode()

    # ---------------------------------------------------------- USB
    def _fill_usb(self, root):
        base = USB_SYSFS
        try:
            names = os.listdir(base)
        except OSError:
            self.tree.insert(root, "end", text="（读不到 %s）" % base)
            return 0

        nodes = {}
        for name in sorted(names):
            if ":" in name:                 # 接口节点（1-2:1.0）并进设备详情里，不单独成行
                continue
            d = os.path.join(base, name)
            if not os.path.isdir(d):
                continue
            nodes[name] = self._usb_info(name, d)
        if not nodes:
            self.tree.insert(root, "end", text="（没有 USB 设备）")
            return 0

        def parent_of(name):
            try:
                real = os.path.realpath(os.path.join(base, name))
                return os.path.basename(os.path.dirname(real))
            except OSError:
                return ""

        children = {}
        roots = []
        for name in sorted(nodes):
            par = parent_of(name)
            if par in nodes:
                children.setdefault(par, []).append(name)
            else:
                roots.append((par, name))

        # 根集线器按主机控制器分组：父目录名就是控制器（0000:00:14.0）
        ctl = {}
        work = []
        for par, name in roots:
            key = par or "?"
            if key not in ctl:
                ctl[key] = self.tree.insert(root, "end", text="主机控制器 " + key, open=True)
                self._info[ctl[key]] = [("主机控制器", key)]
            item = self.tree.insert(ctl[key], "end", text=self._usb_label(nodes[name]))
            self._info[item] = nodes[name]
            work.append((name, item))

        while work:
            name, item = work.pop(0)
            for ch in children.get(name, []):
                ci = self.tree.insert(item, "end", text=self._usb_label(nodes[ch]))
                self._info[ci] = nodes[ch]
                work.append((ch, ci))
        return len(nodes)

    def _usb_label(self, info):
        d = dict(info)
        head = d.get("VID:PID", "")
        title = d.get("名称", "")
        if not title or title == "(无)":
            title = d.get("设备名(ids)", "") or d.get("设备类", "")
        return ("%s  %s" % (head, title)).strip()

    def _usb_info(self, name, d):
        vid = _sysfs_read(d + "/idVendor")
        pid = _sysfs_read(d + "/idProduct")
        v, p = _hex_or_none(vid), _hex_or_none(pid)
        vendors, devices = _load_id_table("usb")

        cls = _sysfs_read(d + "/bDeviceClass")
        cls_num = _hex_or_none(cls)
        cls_name = USB_CLASS_NAMES.get(cls_num, "") if cls_num is not None else ""
        speed = _sysfs_read(d + "/speed")
        product = _sysfs_read(d + "/product")
        manu = _sysfs_read(d + "/manufacturer")

        info = [
            ("节点", name),
            ("名称", product or "(无)"),
            ("厂商", manu or (vendors.get(v, "") if v is not None else "")),
            ("VID:PID", ("%s:%s" % (vid, pid)) if vid and pid else ""),
            ("设备名(ids)", devices.get((v, p), "") if v is not None and p is not None else ""),
            ("bcdDevice", _sysfs_read(d + "/bcdDevice")),
            ("USB 版本", _sysfs_read(d + "/version")),
            ("速度", ("%s Mbps  %s" % (speed, USB_SPEED_NAMES.get(speed, ""))).strip()
                     if speed else ""),
            ("总线/设备号", "bus %s / dev %s" % (_sysfs_read(d + "/busnum"),
                                                 _sysfs_read(d + "/devnum"))),
            ("端口", "devpath %s / port %s" % (_sysfs_read(d + "/devpath"),
                                               _sysfs_read(d + "/portnum"))),
            ("设备类", ("0x%s %s" % (cls, cls_name)).strip() if cls else ""),
            ("接口数", _sysfs_read(d + "/bNumInterfaces")),
            ("下级端口", _sysfs_read(d + "/maxchild")),
            ("序列号", _sysfs_read(d + "/serial")),
            ("可移动", _sysfs_read(d + "/removable")),
            ("供电", _sysfs_read(d + "/bMaxPower")),
            ("驱动", _sysfs_link(d + "/driver")),
            ("sysfs", os.path.realpath(d)),
        ]

        ifaces = []
        try:
            for sub in sorted(os.listdir(d)):
                if ":" not in sub:
                    continue
                sd = os.path.join(d, sub)
                icls = _hex_or_none(_sysfs_read(sd + "/bInterfaceClass"))
                iname = USB_CLASS_NAMES.get(icls, "") if icls is not None else ""
                desc = _sysfs_read(sd + "/interface")
                drv = _sysfs_link(sd + "/driver")
                ifaces.append("%s  %s%s" % (sub, desc or iname,
                                            ("  [%s]" % drv) if drv else ""))
        except OSError:
            pass
        for i, text in enumerate(ifaces):
            info.append(("接口" if i == 0 else "", text))
        return info

    # ---------------------------------------------------------- PCI / PCIe
    def _fill_pci(self, root):
        base = PCI_SYSFS
        try:
            names = os.listdir(base)
        except OSError:
            self.tree.insert(root, "end", text="（读不到 %s）" % base)
            return 0

        def sort_key(n):
            try:
                dom, rest = n.split(":", 1)
                bus, rest = rest.split(":", 1)
                dev, fn = rest.split(".", 1)
                return (int(dom, 16), int(bus, 16), int(dev, 16), int(fn, 16))
            except ValueError:
                return (0, 0, 0, 0)

        ordered = sorted(names, key=sort_key)

        # 先全部挂在根下面（保持 bus/device/function 排序），再按 sysfs 的父目录挪到桥下面：
        # /sys/devices/pci0000:00/0000:00:1c.0/0000:01:00.0 —— 父目录名是 PCI 地址就是桥
        items = {}
        count = 0
        for name in ordered:
            d = os.path.join(base, name)
            info = self._pci_info(name, d)
            item = self.tree.insert(root, "end", text=self._pci_label(name, info))
            self._info[item] = info
            items[name] = item
            count += 1

        for name in ordered:
            parent = self._pci_parent(name, os.path.join(base, name))
            if parent and parent != name and parent in items:
                self.tree.move(items[name], items[parent], "end")

        # 有下级的节点标出下级数量，一眼能看出哪些是桥
        for name in ordered:
            item = items[name]
            kids = self.tree.get_children(item)
            if kids:
                self.tree.item(item, text="%s  [+%d]" % (self.tree.item(item, "text"), len(kids)))

        if not count:
            self.tree.insert(root, "end", text="（没有 PCI 设备）")
        return count

    # 上级 PCI 设备的名字（父目录名是 PCI 地址就是桥；根设备的父目录是 pci0000:00）
    def _pci_parent(self, name, d):
        try:
            real = os.path.realpath(d)
        except OSError:
            return ""
        parent = os.path.basename(os.path.dirname(real))
        return parent if _PCI_ADDR_RE.match(parent) else ""

    def _pci_label(self, name, info):
        d = dict(info)
        title = d.get("设备名(ids)", "") or d.get("类别", "")
        return ("%s  %s" % (name, title)).strip()

    def _pci_info(self, name, d):
        ven = _sysfs_read(d + "/vendor")
        dev = _sysfs_read(d + "/device")
        v, p = _hex_or_none(ven), _hex_or_none(dev)
        vendors, devices = _load_id_table("pci")

        cls = _sysfs_read(d + "/class")
        cls_num = _hex_or_none(cls)
        if cls_num is not None:
            base_cls = (cls_num >> 16) & 0xFF
            sub_cls = (cls_num >> 8) & 0xFF
            cls_text = "0x%06X  %s / %s" % (
                cls_num,
                PCI_CLASS_NAMES.get(base_cls, "Unknown"),
                PCI_SUBCLASS_NAMES.get((base_cls, sub_cls), "subclass 0x%02X" % sub_cls))
        else:
            cls_text = ""

        cur_s = _sysfs_read(d + "/current_link_speed")
        cur_w = _sysfs_read(d + "/current_link_width")
        max_s = _sysfs_read(d + "/max_link_speed")
        max_w = _sysfs_read(d + "/max_link_width")
        link = ""
        if cur_s or max_s:
            cur = ("%s x%s" % (cur_s, cur_w)).strip() if cur_s else "-"
            mx = ("%s x%s" % (max_s, max_w)).strip() if max_s else "-"
            link = "current %s / max %s" % (cur, mx)

        bars = []
        for i, line in enumerate(_sysfs_read(d + "/resource").splitlines()):
            parts = line.split()
            if len(parts) >= 3 and parts[0].strip("0x") != "":
                bars.append("BAR%d %s - %s  %s" % (i, parts[0], parts[1], parts[2]))

        sven = _sysfs_read(d + "/subsystem_vendor")
        sdev = _sysfs_read(d + "/subsystem_device")
        sv, sd = _hex_or_none(sven), _hex_or_none(sdev)

        # ---- sysfs 里其余的属性：值一律原样给，不翻译 ----
        msi_irqs = []
        try:
            msi_irqs = sorted(os.listdir(d + "/msi_irqs"))
        except OSError:
            pass
        msi_text = _sysfs_read(d + "/msi_bus")
        if msi_irqs:
            msi_text = ("%s  msi_irqs %d: %s" %
                        (msi_text, len(msi_irqs), " ".join(msi_irqs))).strip()

        aer_parts = []
        try:
            for fn in sorted(os.listdir(d + "/aer")):
                v = _sysfs_read(d + "/aer/" + fn)
                if v:
                    aer_parts.append("%s %s" % (fn, v))
        except OSError:
            pass
        for fn in ("aer_dev_correctable", "aer_dev_fatal",
                   "aer_dev_nonfatal", "aer_dev_unsupported"):
            v = _sysfs_read(d + "/" + fn)
            if v:
                aer_parts.append("%s %s" % (fn, v))

        sriov = ""
        tv = _sysfs_read(d + "/sriov_totalvfs")
        nv = _sysfs_read(d + "/sriov_numvfs")
        if tv or nv:
            sriov = "totalvfs %s, numvfs %s" % (tv or "-", nv or "-")

        dma = _sysfs_read(d + "/dma_mask_bits")
        cdma = _sysfs_read(d + "/consistent_dma_mask_bits")
        dma_text = ("dma_mask_bits %s / consistent_dma_mask_bits %s" % (dma, cdma)) if (dma or cdma) else ""

        info = [
            ("设备", name),
            ("厂商", vendors.get(v, "") if v is not None else ""),
            ("设备名(ids)", devices.get((v, p), "") if v is not None and p is not None else ""),
            ("VEN:DEV", ("%s:%s" % (ven, dev)).replace("0x", "") if ven and dev else ""),
            ("类别", cls_text),
            ("修订", _sysfs_read(d + "/revision")),
            ("子系统", ("%s:%s  %s" % (sven.replace("0x", ""), sdev.replace("0x", ""),
                                       vendors.get(sv, ""))).strip() if sven else ""),
            ("驱动", _sysfs_link(d + "/driver")),
            ("PCIe 链路", link),
            ("中断", _sysfs_read(d + "/irq")),
            ("MSI/MSI-X", msi_text),
            ("电源状态", _sysfs_read(d + "/power_state")),
            ("启用", _sysfs_read(d + "/enable")),
            ("ARI", _sysfs_read(d + "/ari_enabled")),
            ("奇偶校验", _sysfs_read(d + "/broken_parity_status")),
            ("D3Cold", _sysfs_read(d + "/d3cold_allowed")),
            ("DMA 掩码", dma_text),
            ("本地 CPU", _sysfs_read(d + "/local_cpulist")),
            ("NUMA", _sysfs_read(d + "/numa_node")),
            ("AER", ", ".join(aer_parts)),
            ("SR-IOV", sriov),
            ("IOMMU 组", _sysfs_link(d + "/iommu_group")),
            ("重置方法", _sysfs_read(d + "/reset_method")),
            ("物理插槽", _sysfs_read(d + "/label")),
            ("modalias", _sysfs_read(d + "/modalias")),
            ("sysfs", os.path.realpath(d)),
        ]
        for i, text in enumerate(bars):
            info.append(("BAR" if i == 0 else "", text))
        return info

    # ---------------------------------------------------------- 详情
    def _on_select(self, _event=None):
        sel = self.tree.selection()
        self._show_detail(sel[0] if sel else None)

    def _show_detail(self, item):
        lines = self._info.get(item, [])
        texts = ["%-12s %s" % (k, v) for k, v in lines if v]
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        # 末尾不加换行，否则会多出一行空白
        if texts:
            self.detail.insert("end", "\n".join(texts))
        self.detail.configure(state="disabled")
        self._detail_lines = len(texts)
        self._fit_detail(len(texts))

    def _fit_detail(self, n):
        """详情框高度贴合内容：正好放下 n 行，不折行也不留空白行。

        内容太多时给树留够最小高度（120px），详情自己出滚动条。
        """
        n = max(1, n)
        try:
            lh = self.font_mono.metrics("linespace") or 18
            total = self.body.winfo_height()
        except tk.TclError:
            lh, total = 18, 0
        if total > 1:
            reserve = 120 + 4 + 18          # 树的最小高度 + 间距 + 横向滚动条
            n = min(n, max(1, (total - reserve) // lh))
        else:
            n = min(n, 40)
        if n == self._detail_h:
            return
        self._detail_h = n
        self.detail.configure(height=n)

    def _copy_detail(self):
        text = self.detail.get("1.0", "end-1c")
        if not text.strip():
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            pass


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
        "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"
    "deNC7P8D"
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
        self.dev = None
        self.dev_visible = False
        self.dev_mode = "usb"      # "usb" / "pci"
        self._dev_scanned = False  # 第一次打开时才扫一次，之后切换模式不再重扫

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
        # 「USB 设备信息」/「PCIe 设备信息」两个入口并排一行
        dev_row = ttk.Frame(gb_tool)
        dev_row.pack(fill="x", pady=2)
        self.btn_dev_usb = ttk.Button(dev_row, text="USB 设备信息",
                                      command=lambda: self._toggle_dev("usb"))
        self.btn_dev_usb.pack(side="left", fill="x", expand=True, padx=(0, 3))
        self.btn_dev_pci = ttk.Button(dev_row, text="PCIe 设备信息",
                                      command=lambda: self._toggle_dev("pci"))
        self.btn_dev_pci.pack(side="left", fill="x", expand=True, padx=(3, 0))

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

        # ---------- 设备信息（USB / PCIe）：同样嵌在控制区和接收区之间，默认隐藏 ----------
        self.dev_box = ttk.LabelFrame(main, text="USB 设备信息", padding=6)
        self.dev = DevFrame(self.dev_box, self.mono_family, self.ui_family)
        self.dev.pack(fill="both", expand=True)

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

        # 记录日志默认打开
        self.chk_log.set(True)
        self._on_log_changed()

    # 左侧功能区、计算器外框、NES 外框：高度固定成「各自内容所需的高度」
    # （三者取同一个值，上下边缘对齐），只钉在上边缘 —— 窗口拉高拉矮都不会再跟着变，
    # 只有接收区跟着伸缩。不取接收区的高度：否则几块里面会留出大片空白
    def _freeze_columns(self):
        self.update_idletasks()
        # 设备面板内容是变长的（树 + 详情），不参与「按内容收口」的高度计算，
        # 否则它会把左侧功能区和计算器一起撑高；它只跟着别人的高度走
        h = max(self.left_frame.winfo_reqheight(),
                self.calc_box.winfo_reqheight(),
                self.nes_box.winfo_reqheight())
        # 关掉几何传播后必须把宽高一起写死，否则请求尺寸会退回默认的 1×1
        lw = self.left_frame.winfo_reqwidth()
        cw = self.calc_box.winfo_reqwidth()
        nw = self.nes_box.winfo_reqwidth()
        dw = self.dev_box.winfo_reqwidth()
        self.left_frame.pack_propagate(False)
        self.left_frame.configure(width=lw, height=h)
        self.calc_box.pack_propagate(False)
        self.calc_box.configure(width=cw, height=h)
        self.nes_box.pack_propagate(False)
        self.nes_box.configure(width=nw, height=h)
        self.dev_box.pack_propagate(False)
        self.dev_box.configure(width=dw, height=h)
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

    # 设备信息：「USB 设备信息」/「PCIe 设备信息」两个入口，嵌在控制区右边。
    # 点哪个就以哪个模式打开面板；再点一次当前那个就收起，切到另一个只换模式（不重新扫）。
    def _toggle_dev(self, mode):
        show = not (self.dev_visible and self.dev_mode == mode)
        self.dev_visible = show
        if show:
            self.dev_mode = mode
            self.dev_box.configure(text="PCIe 设备信息" if mode == "pci" else "USB 设备信息")
            # 先把模式定下来再扫：refresh() 里是按当前模式决定显示哪一类设备的。
            # （原先首次打开只调 refresh()，第一次点「PCIe 设备信息」会显示成 USB）
            self.dev.set_mode(mode)
            if not self._dev_scanned:
                self.dev.refresh()
                self._dev_scanned = True
        self._update_dev_buttons()
        self._layout_side_panels()
        (self.dev.tree if self.dev_visible else self.txt).focus_set()

    def _update_dev_buttons(self):
        # 当前打开的那个按钮标成「按下」状态（用 ttk 的 state，主题相关的样式都能跟着走）
        for btn, mode in ((self.btn_dev_usb, "usb"), (self.btn_dev_pci, "pci")):
            if self.dev_visible and self.dev_mode == mode:
                btn.state(["pressed"])
            else:
                btn.state(["!pressed"])

    # 按「功能区 / 计算器 / NES / 设备 / 接收区」的顺序重新排位，再按内容调整窗口大小
    def _layout_side_panels(self):
        self.calc_box.pack_forget()
        self.nes_box.pack_forget()
        self.dev_box.pack_forget()
        # 高度已固定、只钉在上边缘：外框上下边缘和左侧功能区对齐
        if self.calc_visible:
            self.calc_box.pack(side="left", padx=(0, 8), anchor="n",
                               before=self.right_frame)
        if self.nes_visible:
            self.nes_box.pack(side="left", padx=(0, 8), anchor="n",
                              before=self.right_frame)
        if self.dev_visible:
            self.dev_box.pack(side="left", padx=(0, 8), anchor="n",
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
        # 收发都按 UTF-8：现在的 Linux 控制台 / 多数模块都是 UTF-8。
        # （以前是 gbk，会把 UTF-8 的「…」解成「鈥?」）
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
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
                os.write(self.port_fd, s.encode("utf-8", "replace"))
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
            self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        # C0 控制字符（含 ESC）绝不能喂给多字节解码器：孤立的首字节会把紧跟的 ESC
        # 当尾字节吞掉，ANSI 的 ESC[0m 就只剩 "[0m" 露在屏幕上。所以按控制字符切段，
        # 段内才解码；碰到控制字符前先把解码器里悬着的半个序列冲掉。
        out = []
        pos = 0
        for m in _CTRL_BYTES_RE.finditer(data):
            if m.start() > pos:
                out.append(self.decoder.decode(data[pos:m.start()]))
            out.append(self.decoder.decode(b"", final=True))
            out.append(chr(data[m.start()]))
            pos = m.end()
        if pos < len(data):
            out.append(self.decoder.decode(data[pos:]))
        return "".join(out)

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
            if letter == "a":                       # Ctrl+A：全选（连接时也是；不再发 ^A）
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
