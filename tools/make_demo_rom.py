# -*- coding: utf-8 -*-
"""生成内置演示 ROM（NROM，16K PRG + 8K CHR）。

演示 ROM 是自己写的：色带背景 + 8 个精灵 + 一段方波旋律，CHR 图案由像素函数生成，
不包含任何第三方 / 商业 ROM 的内容。

自带一个极简 6502 汇编器（两遍），指令表直接复用 Linux 版 NES 内核的 OPTAB，
所以需要 python3 + tkinter（serial_tool.py 顶部会 import tkinter，但不需要图形环境）。

用法：
    python3 tools/make_demo_rom.py demo.nes
    python3 tools/pack_demo_rom.py          # 生成要嵌进 NesPanel.cs / serial_tool.py 的 base64
"""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "linux"))
import serial_tool as nc

_LABEL_RE = re.compile(r"^[.A-Za-z_][\w.]*$")
BRANCHES = set("BPL BMI BVC BVS BCC BCS BNE BEQ".split())


class Asm(object):
    def __init__(self):
        self.pc = 0
        self.labels = {}
        self.out = {}
        self.size = 0
        self.items = []

    # ---- 源码行 ----
    def feed(self, text):
        for raw in text.splitlines():
            line = raw.split(";")[0].strip()
            if not line:
                continue
            while True:
                if ":" in line:
                    name, rest = line.split(":", 1)
                    name = name.strip()
                    if _LABEL_RE.match(name):
                        self.items.append(("label", name))
                        line = rest.strip()
                        if not line:
                            break
                        continue
                break
            if not line:
                continue
            parts = line.split(None, 1)
            mnem = parts[0].upper()
            operand = parts[1].strip() if len(parts) > 1 else None
            if mnem == ".ORG":
                self.items.append(("org", self._val(operand)))
            elif mnem == ".BYTE":
                self.items.append(("byte", [self._val(x) for x in operand.split(",")]))
            elif mnem == ".WORD":
                self.items.append(("word", [self._val(x) for x in operand.split(",")]))
            else:
                self.items.append(("op", mnem, operand))

    @staticmethod
    def _val(tok):
        tok = tok.strip()
        if tok.startswith("$"):
            return int(tok[1:], 16)
        if tok.startswith("%"):
            return int(tok[1:], 2)
        try:
            return int(tok, 10)
        except ValueError:
            return ("sym", tok)

    # ---- 汇编 ----
    def _mode(self, mnem, operand):
        if mnem in BRANCHES:
            return nc.REL, operand
        if operand is None or operand == "":
            return nc.IMP, None
        if operand.upper() == "A":
            return nc.ACC, None
        if operand.startswith("#"):
            return nc.IMM, operand[1:].strip()
        if operand.startswith("("):
            up = operand.upper()
            if up.endswith(",X)"):
                return nc.IZX, operand[1:operand.index(",")].strip()
            if up.endswith("),Y"):
                return nc.IZY, operand[1:operand.index(")")].strip()
            return nc.IND, operand[1:operand.rindex(")")].strip()
        if operand.upper().endswith(",X"):
            return nc.ABX, operand[:-2].strip()
        if operand.upper().endswith(",Y"):
            return nc.ABY, operand[:-2].strip()
        return nc.ABS, operand

    @staticmethod
    def _opcode(mnem, mode):
        for op in range(256):
            ent = nc.OPTAB[op]
            if ent and ent[0] == mnem and ent[1] == mode:
                return op
        raise ValueError("no opcode for %s mode %d" % (mnem, mode))

    @staticmethod
    def _size(mode):
        return {nc.IMP: 1, nc.ACC: 1, nc.IMM: 2, nc.REL: 2,
                nc.ZP: 2, nc.ZPX: 2, nc.ZPY: 2, nc.IZX: 2, nc.IZY: 2,
                nc.ABS: 3, nc.ABX: 3, nc.ABY: 3, nc.IND: 3}[mode]

    def _resolve(self, v):
        if isinstance(v, tuple):
            name = v[1]
            if name not in self.labels:
                raise KeyError("undefined symbol " + name)
            return self.labels[name]
        return v

    def assemble(self):
        # 第一遍：定地址
        pc = 0
        for it in self.items:
            if it[0] == "org":
                pc = it[1]
            elif it[0] == "label":
                self.labels[it[1]] = pc
            elif it[0] == "byte":
                pc += len(it[1])
            elif it[0] == "word":
                pc += 2 * len(it[1])
            else:
                mode, _ = self._mode(it[1], it[2])
                pc += self._size(mode)
        # 第二遍：出机器码
        pc = 0
        for it in self.items:
            if it[0] == "org":
                pc = it[1]
            elif it[0] == "label":
                continue
            elif it[0] == "byte":
                for v in it[1]:
                    self.out[pc] = self._resolve(v) & 0xFF
                    pc += 1
            elif it[0] == "word":
                for v in it[1]:
                    val = self._resolve(v)
                    self.out[pc] = val & 0xFF
                    self.out[pc + 1] = (val >> 8) & 0xFF
                    pc += 2
            else:
                mnem, operand = it[1], it[2]
                mode, expr = self._mode(mnem, operand)
                op = self._opcode(mnem, mode)
                self.out[pc] = op
                if mode == nc.IMP or mode == nc.ACC:
                    pc += 1
                elif mode == nc.IMM:
                    self.out[pc + 1] = self._resolve(self._val(expr)) & 0xFF
                    pc += 2
                elif mode == nc.REL:
                    target = self._resolve(self._val(expr))
                    off = target - (pc + 2)
                    if off < -128 or off > 127:
                        raise ValueError("branch out of range at %04X" % pc)
                    self.out[pc + 1] = off & 0xFF
                    pc += 2
                elif mode in (nc.IZX, nc.IZY):
                    self.out[pc + 1] = self._resolve(self._val(expr)) & 0xFF
                    pc += 2
                else:
                    val = self._resolve(self._val(expr))
                    self.out[pc + 1] = val & 0xFF
                    self.out[pc + 2] = (val >> 8) & 0xFF
                    pc += 3
        return self.out


# ---------------------------------------------------------------- 数据
def note_timer(freq):
    return int(round(1789773.0 / (16.0 * freq))) - 1


MELODY = [261.63, 329.63, 392.00, 523.25, 392.00, 329.63, 261.63, 196.00]
NOTELO = [note_timer(f) & 0xFF for f in MELODY]
NOTEHI = [((note_timer(f) >> 8) & 0x07) | 0xF8 for f in MELODY]

# 背景调色板 4 组 + 精灵调色板 2 组（每组 4 色）
PALETTE = [
    0x0F, 0x11, 0x21, 0x31,   # 背景 0：蓝
    0x0F, 0x16, 0x26, 0x36,   # 背景 1：红
    0x0F, 0x19, 0x29, 0x39,   # 背景 2：绿
    0x0F, 0x13, 0x23, 0x33,   # 背景 3：紫
    0x0F, 0x15, 0x25, 0x35,   # 精灵 0：红
    0x0F, 0x1A, 0x2A, 0x3A,   # 精灵 1：绿
    0x0F, 0x1C, 0x2C, 0x3C,   # 精灵 2：青
    0x0F, 0x17, 0x27, 0x37,   # 精灵 3：黄
]


def attr_table():
    """64 字节属性表：每行 8 个字节，按 4 行一组换调色板。"""
    out = []
    for row in range(8):
        for col in range(8):
            band = (row + col) % 4
            out.append(band | (band << 2) | (band << 4) | (band << 6))
    return out


def chr_tile(fn):
    """按像素函数生成 16 字节的图案（低 8 字节平面 0，高 8 字节平面 1）。"""
    plane0 = []
    plane1 = []
    for y in range(8):
        b0 = 0
        b1 = 0
        for x in range(8):
            v = fn(x, y) & 3
            bit = 7 - x
            if v & 1:
                b0 |= 1 << bit
            if v & 2:
                b1 |= 1 << bit
        plane0.append(b0)
        plane1.append(b1)
    return bytes(plane0 + plane1)


def build_chr():
    tiles = [bytes(16)] * 512

    tiles[0] = chr_tile(lambda x, y: 1)                       # 纯色 1
    tiles[1] = chr_tile(lambda x, y: 2)                       # 纯色 2
    tiles[2] = chr_tile(lambda x, y: 1 if (x + y) % 2 else 2)  # 棋盘
    tiles[3] = chr_tile(lambda x, y: 3 if (y // 2) % 2 else 1)  # 横条

    def box(x, y):
        if x == 0 or x == 7 or y == 0 or y == 7:
            return 2
        if x == 3 or x == 4 or y == 3 or y == 4:
            return 3
        return 1

    def ball(x, y):
        dx = x - 3.5
        dy = y - 3.5
        if dx * dx + dy * dy <= 9.0:
            return 3
        return 0

    tiles[4] = chr_tile(box)
    tiles[5] = chr_tile(ball)

    out = bytearray()
    for t in tiles:
        out.extend(t)
    return bytes(out[:8192])


SOURCE = """
        .org $C000
reset:
        SEI
        CLD
        LDX #$FF
        TXS
        BIT $2002
.wait1:
        BIT $2002
        BPL .wait1
.wait2:
        BIT $2002
        BPL .wait2

        LDA #$00
        STA $2000
        STA $2001

        LDA #$3F
        STA $2006
        LDA #$00
        STA $2006
        LDX #$00
.pal:
        LDA paldata,X
        STA $2007
        INX
        CPX #$20
        BNE .pal

        LDA #$20
        STA $2006
        LDA #$00
        STA $2006
        LDY #$00
.row:
        TYA
        LSR A
        LSR A
        AND #$03
        STA $00
        LDX #$20
.col:
        LDA $00
        STA $2007
        DEX
        BNE .col
        INY
        CPY #$1E
        BNE .row

        LDA #$23
        STA $2006
        LDA #$C0
        STA $2006
        LDX #$00
.attr:
        LDA attrdata,X
        STA $2007
        INX
        CPX #$40
        BNE .attr

        LDX #$00
        LDA #$FF
.clearoam:
        STA $0200,X
        INX
        BNE .clearoam

        LDA #$60
        STA $0200
        LDA #$04
        STA $0201
        LDA #$00
        STA $0202
        LDA #$80
        STA $0203

        LDA #$8F
        STA $4000
        LDA #$08
        STA $4001
        LDA #$01
        STA $4015
        LDA #$40
        STA $4017

        LDA #$80
        STA $2000
        LDA #$1E
        STA $2001

.loop:
        JMP .loop

nmi:
        PHA
        TXA
        PHA
        TYA
        PHA

        LDA #$01
        STA $4016
        LDA #$00
        STA $4016
        LDX #$08
        LDA #$00
        STA $10
.readpad:
        LDA $4016
        LSR A
        ROL $10
        DEX
        BNE .readpad

        LDA $10
        AND #$01
        BEQ .nor
        INC $0203
.nor:
        LDA $10
        AND #$02
        BEQ .nol
        DEC $0203
.nol:
        LDA $10
        AND #$04
        BEQ .nod
        INC $0200
.nod:
        LDA $10
        AND #$08
        BEQ .nou
        DEC $0200
.nou:

        LDY #$01
        LDX #$04
.fol:
        LDA $0200
        STA $0200,X
        LDA $0203
        CLC
        ADC offs,Y
        STA $0203,X
        LDA #$05
        STA $0201,X
        LDA #$00
        STA $0202,X
        INX
        INX
        INX
        INX
        INY
        CPY #$08
        BNE .fol

        LDA #$02
        STA $4014

        LDA $12
        STA $2005
        LDA #$00
        STA $2005
        INC $12

        INC $20
        LDA $20
        CMP #$14
        BNE .nonote
        LDA #$00
        STA $20
        INC $21
        LDA $21
        AND #$07
        TAY
        LDA notelo,Y
        STA $4002
        LDA notehi,Y
        STA $4003
.nonote:

        PLA
        TAY
        PLA
        TAX
        PLA
        RTI

irq:
        RTI

paldata:
        .byte %s
attrdata:
        .byte %s
offs:
        .byte 0,12,24,36,48,60,72,84
notelo:
        .byte %s
notehi:
        .byte %s

        .org $FFFA
        .word nmi
        .word reset
        .word irq
""" % (
    ",".join("$%02X" % v for v in PALETTE),
    ",".join("$%02X" % v for v in attr_table()),
    ",".join("$%02X" % v for v in NOTELO),
    ",".join("$%02X" % v for v in NOTEHI),
)


def build_rom():
    asm = Asm()
    asm.feed(SOURCE)
    code = asm.assemble()
    prg = bytearray(0x4000)
    for addr, val in code.items():
        prg[addr - 0xC000] = val
    chr_data = build_chr()
    header = bytearray(16)
    header[0:4] = b"NES\x1a"
    header[4] = 1          # 1 x 16K PRG
    header[5] = 1          # 1 x 8K CHR
    header[6] = 0x00       # mapper 0，水平镜像
    header[7] = 0x00
    return bytes(header) + bytes(prg) + chr_data


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "demo.nes"
    rom = build_rom()
    with open(out, "wb") as f:
        f.write(rom)
    print("wrote %s (%d bytes)" % (out, len(rom)))
