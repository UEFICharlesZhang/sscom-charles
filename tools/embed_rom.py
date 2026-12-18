# -*- coding: utf-8 -*-
"""把任意 .nes ROM 压成 raw deflate + base64，生成可以直接替换进源码的常量。

    python3 tools/embed_rom.py 你的ROM.nes [输出目录]

不传输出目录时只打印统计信息。传了输出目录会写四个文件：

    rom_deflate.b64      纯 base64（单行，无换行）
    rom_cs.txt           Windows：替换 NesPanel.cs 里 DemoRomBase64 的内容
    rom_py.txt           Linux：替换 linux/serial_tool.py 里 NES_DEMO_ROM_B64 的内容
    rom_info.txt         ROM 大小 / 压缩后大小 / mapper

替换方法：

  Windows（NesPanel.cs）
      把 DemoRomBase64 = 后面的整段字符串替换成 rom_cs.txt 的内容，然后跑 build.bat

  Linux（linux/serial_tool.py）
      把 NES_DEMO_ROM_B64 = ( ... ) 括号里的内容替换成 rom_py.txt 的内容，
      然后直接 python3 serial_tool.py，或用 PyInstaller 重新打单文件

注意：内嵌的 ROM 会跟着 exe / 仓库一起走。自己编译、自己用没问题；
要公开发布的话，请先确认这个 ROM 的授权允许再分发。
"""
import base64
import os
import struct
import sys
import zlib


def rom_info(rom):
    if len(rom) < 16 or rom[:4] != b"NES\x1a":
        return "不是 iNES 格式（文件头不是 NES\\x1a）"
    mapper = (rom[6] >> 4) | (rom[7] & 0xF0)
    return ("mapper=%d  PRG=%dK  CHR=%dK  mirroring=%s"
            % (mapper, rom[4] * 16, rom[5] * 8,
               "vertical" if rom[6] & 1 else "horizontal"))


def main(argv):
    if len(argv) < 2:
        sys.stderr.write(__doc__)
        return 2

    with open(argv[1], "rb") as f:
        rom = f.read()

    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    raw = comp.compress(rom) + comp.flush()
    b64 = base64.b64encode(raw).decode("ascii")

    # 自检：能还原成原文件
    if zlib.decompressobj(-15).decompress(raw) != rom:
        sys.stderr.write("压缩自检失败\n")
        return 1

    lines = [b64[i:i + 76] for i in range(0, len(b64), 76)]
    print("文件      : %s" % argv[1])
    print("ROM       : %d 字节  %s" % (len(rom), rom_info(rom)))
    print("raw deflate: %d 字节" % len(raw))
    print("base64    : %d 字符（%d 行，每行 76）" % (len(b64), len(lines)))

    if len(argv) < 3:
        return 0

    outdir = argv[2]
    if not os.path.isdir(outdir):
        os.makedirs(outdir)

    with open(os.path.join(outdir, "rom_deflate.b64"), "w", encoding="ascii") as f:
        f.write(b64)

    # NesPanel.cs 里的写法：一行一个字符串，末尾用 + 续行，最后一行不带 +
    with open(os.path.join(outdir, "rom_cs.txt"), "w", encoding="ascii") as f:
        for i, ln in enumerate(lines):
            tail = " +" if i != len(lines) - 1 else ""
            f.write('        "%s"%s\n' % (ln, tail))

    # serial_tool.py 里的写法：括号里若干行字符串，隐式拼接
    with open(os.path.join(outdir, "rom_py.txt"), "w", encoding="ascii") as f:
        for ln in lines:
            f.write('    "%s"\n' % ln)

    with open(os.path.join(outdir, "rom_info.txt"), "w", encoding="utf-8") as f:
        f.write("文件: %s\n" % argv[1])
        f.write("ROM: %d 字节  %s\n" % (len(rom), rom_info(rom)))
        f.write("raw deflate: %d 字节\n" % len(raw))
        f.write("base64: %d 字符 / %d 行\n" % (len(b64), len(lines)))

    print("已写出 rom_deflate.b64 / rom_cs.txt / rom_py.txt / rom_info.txt -> %s" % outdir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
