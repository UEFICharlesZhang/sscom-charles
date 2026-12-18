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
APP_VERSION = "1.1.6"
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
        grp.columnconfigure(0, weight=1)
        grp.rowconfigure(0, weight=1)
        grp.rowconfigure(2, weight=1)
        inner = tk.Frame(grp)
        inner.grid(row=1, column=0, sticky="we")     # 上下留白相等 → 整体垂直居中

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
                b.grid(row=r, column=c, columnspan=span, sticky="nsew",
                       padx=(0 if c == 0 else 1, 0 if c + span == 5 else 1), pady=1)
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

    # 左侧功能区和计算器外框：高度固定成初始列高（两者取同一个值，上下边缘对齐），
    # 只钉在上边缘 —— 窗口拉高拉矮都不会再跟着变，只有接收区跟着伸缩
    def _freeze_columns(self):
        self.update_idletasks()
        h = max(self.left_frame.winfo_reqheight(),
                self.calc_box.winfo_reqheight(),
                self.right_frame.winfo_reqheight())
        # 关掉几何传播后必须把宽高一起写死，否则请求尺寸会退回默认的 1×1
        lw = self.left_frame.winfo_reqwidth()
        cw = self.calc_box.winfo_reqwidth()
        self.left_frame.pack_propagate(False)
        self.left_frame.configure(width=lw, height=h)
        self.calc_box.pack_propagate(False)
        self.calc_box.configure(width=cw, height=h)
        self.update_idletasks()

    # 计算器嵌在控制区右边：显示时窗口加宽，接收区整体右移，终端列数不变
    def _toggle_calc(self):
        if self.calc_visible:
            self.calc_box.pack_forget()
            self.btn_calc.configure(text="程序员计算器")
            self.calc_visible = False
            focus = self.txt
        else:
            # 高度已固定、只钉在上边缘：外框上下边缘和左侧功能区对齐
            self.calc_box.pack(side="left", padx=(0, 8), anchor="n",
                               before=self.right_frame)
            self.btn_calc.configure(text="隐藏计算器")
            self.calc_visible = True
            focus = self.calc
        self.update_idletasks()
        w = self.winfo_reqwidth()
        h = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        if w > sw:                       # 屏幕放不下：贴左边，接收区会被挤一点
            self.geometry("%dx%d+%d+%d" % (sw, h, 0, max(0, self.winfo_y())))
        else:
            self.geometry("%dx%d" % (w, h))
        focus.focus_set()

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
