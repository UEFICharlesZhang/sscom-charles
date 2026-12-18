# -*- coding: utf-8 -*-
"""把演示 ROM 压成 raw deflate + base64，供 C# / Python 两边嵌入。

    python3 tools/pack_demo_rom.py [输出目录]

不传输出目录时只做自检（压缩 + 还原），不写文件。
"""
import base64
import os
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import make_demo_rom

rom = make_demo_rom.build_rom()
comp = zlib.compressobj(9, zlib.DEFLATED, -15)
raw = comp.compress(rom) + comp.flush()
b64 = base64.b64encode(raw).decode("ascii")
print("rom=%d raw=%d b64=%d" % (len(rom), len(raw), len(b64)))

# 自检：能还原
back = zlib.decompressobj(-15).decompress(raw)
assert back == rom, "roundtrip failed"

lines = [b64[i:i + 76] for i in range(0, len(b64), 76)]
print("lines=%d" % len(lines))

if len(sys.argv) > 1:
    outdir = sys.argv[1]
    if not os.path.isdir(outdir):
        os.makedirs(outdir)
    with open(os.path.join(outdir, "demo_rom.b64"), "w", encoding="ascii") as f:
        f.write(b64)
    with open(os.path.join(outdir, "demo_rom_cs.txt"), "w", encoding="ascii") as f:
        for ln in lines:
            f.write('        "%s" +\n' % ln)
    with open(os.path.join(outdir, "demo_rom_py.txt"), "w", encoding="ascii") as f:
        for ln in lines:
            f.write('    "%s"\n' % ln)
    print("wrote demo_rom.b64 / demo_rom_cs.txt / demo_rom_py.txt -> %s" % outdir)
