"""Tiny instruction-level checks for the H8SX core: python3 t_insn.py"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h8sx import *

cpu = H8SX(lambda a, s: 0, lambda a, s, v: None)

def run(code, regs=None, mem=None, n=1):
    cpu.load(0x1000, bytes.fromhex(code) + b"\0" * 8)
    cpu.lib.h8_flush_cache()
    for i in range(8): cpu.set_reg(i, 0)
    cpu.set_reg(SP, 0xFF3000); cpu.set_reg(CCR, 0x80); cpu.set_reg(EXR, 7)
    for k, v in (regs or {}).items(): cpu.set_reg(k, v)
    for a, b in (mem or {}).items(): cpu.load(a, b)
    cpu.set_reg(PC, 0x1000)
    cpu.run(n)
    return cpu

def check(name, cond):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "   " + cpu.dump()))

c = run("01006d74", mem={0xFF3000: bytes.fromhex("12345678")})
check("mov.l @er7+,er4", c.reg(4) == 0x12345678 and c.reg(SP) == 0xFF3004)
c = run("01006df4", regs={4: 0xCAFEBABE})
check("mov.l er4,@-er7", bytes(c.mem[0xFF2FFC:0xFF3000]) == bytes.fromhex("cafebabe") and c.reg(SP) == 0xFF2FFC)
c = run("fc0d", regs={4: 0x11223344})
check("mov.b #0xd,r4l", c.reg(4) == 0x1122330D)
c = run("1a0c", regs={4: 0x1122330D})
check("dec.b r4l", c.reg(4) == 0x1122330C)
c = run("7a04000087ee", regs={4: 0x1122330D})
check("mov.l #imm,er4", c.reg(4) == 0x87EE)
c = run("6c48", regs={4: 0x2000}, mem={0x2000: b"\x5a"})
check("mov.b @er4+,r0l", c.reg(0) == 0x5A and c.reg(4) == 0x2001)
c = run("0b74", regs={4: 0x2000})
check("inc.l #1,er4", c.reg(4) == 0x2001)
c = run("0b51", regs={1: 0x1234FFFF})
check("inc.w #1,r1", c.reg(1) == 0x12340000)
c = run("1b52", regs={2: 0x00010001})
check("dec.w #1,r2", c.reg(2) == 0x00010000 and c.reg(CCR) & 4)
c = run("6df0", regs={0: 0xAABBCCDD})
check("mov.w r0,@-er7", bytes(c.mem[0xFF2FFE:0xFF3000]) == bytes.fromhex("ccdd") and c.reg(SP) == 0xFF2FFE)
c = run("01736c98", regs={0: 0x77, 1: 0xFF2100})
check("mov.b r0l,@er1+ (sx)", c.mem[0xFF2100] == 0x77 and c.reg(1) == 0xFF2101)
c = run("5e001010" + "00" * 12 + "5470", n=2)
check("jsr/rts", c.pc == 0x1004 and c.reg(SP) == 0xFF3000)
