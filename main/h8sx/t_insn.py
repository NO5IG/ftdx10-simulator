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

# --- arithmetic the firmware uses for binary -> BCD conversion
c = run("08980f08", regs={0: 0x09, 1: 0x09}, n=2)
check("add.b 9+9 ; daa -> 0x18", c.reg(0) & 0xFF == 0x18)
c = run("08980f08", regs={0: 0x05, 1: 0x05}, n=2)
check("add.b 5+5 ; daa -> 0x10", c.reg(0) & 0xFF == 0x10)
c = run("08980f08", regs={0: 0x99, 1: 0x01}, n=2)
check("add.b 0x99+1 ; daa -> 0x00 carry", c.reg(0) & 0xFF == 0x00 and c.reg(CCR) & 1)
c = run("08980f08", regs={0: 0x58, 1: 0x46}, n=2)
check("add.b 0x58+0x46 ; daa -> 0x04 carry", c.reg(0) & 0xFF == 0x04 and c.reg(CCR) & 1)
c = run("18981f08", regs={0: 0x10, 1: 0x01}, n=2)
check("sub.b 0x10-1 ; das -> 0x09", c.reg(0) & 0xFF == 0x09)
c = run("5110", regs={0: 0x03E9, 1: 0x0A00})
check("divxu.b r1h,r0  1001/10", c.reg(0) & 0xFFFF == 0x0164)
c = run("5310", regs={0: 7000600, 1: 10000})
check("divxu.w r1,er0  7000600/10000", c.reg(0) == (600 << 16) | 700)
c = run("5010", regs={0: 0x0007, 1: 0x0A00})
check("mulxu.b r1h,r0", c.reg(0) & 0xFFFF == 70)
c = run("5210", regs={0: 1234, 1: 1000})
check("mulxu.w r1,er0", c.reg(0) == 1234000)
c = run("0e98", regs={0: 0xFF, 1: 0x00, CCR: 0x81})
check("addx r1l,r0l with carry", c.reg(0) & 0xFF == 0x00 and c.reg(CCR) & 1)
c = run("1e98", regs={0: 0x00, 1: 0x00, CCR: 0x81})
check("subx r1l,r0l with borrow", c.reg(0) & 0xFF == 0xFF and c.reg(CCR) & 1)
c = run("08980f08", regs={0: 0x91, 1: 0x81}, n=2)          # 91 + 81 = 0x112 -> BCD 72 carry 1
check("add.b 0x91+0x81 ; daa -> 0x72 keeps carry", c.reg(0) & 0xFF == 0x72 and c.reg(CCR) & 1)
c = run("18981f08", regs={0: 0x25, 1: 0x07}, n=2)          # 25 - 07 = 0x1e -> BCD 18, no borrow
check("sub.b 0x25-0x07 ; das -> 0x18 no borrow", c.reg(0) & 0xFF == 0x18 and not c.reg(CCR) & 1)
c = run("18981f08", regs={0: 0x12, 1: 0x34}, n=2)          # 12 - 34 = 0xde borrow -> BCD 78 borrow
check("sub.b 0x12-0x34 ; das -> 0x78 keeps borrow", c.reg(0) & 0xFF == 0x78 and c.reg(CCR) & 1)

# --- exhaustive BCD: every valid pair with and without carry-in
def _bcd(n):
    return ((n // 10) << 4) | (n % 10)

bad = 0
for a in range(100):
    for b in range(100):
        for cin in (0, 1):
            c = run(f"98{_bcd(b):02x}0f08", regs={0: _bcd(a), CCR: 0x80 | cin}, n=2)
            e = a + b + cin
            bad += (c.reg(0) & 0xFF) != _bcd(e % 100) or (c.reg(CCR) & 1) != (e >= 100)
            c = run(f"b8{_bcd(b):02x}1f08", regs={0: _bcd(a), CCR: 0x80 | cin}, n=2)
            e = a - b - cin
            bad += (c.reg(0) & 0xFF) != _bcd(e % 100) or (c.reg(CCR) & 1) != (e < 0)
check(f"addx/daa and subx/das over all BCD inputs ({bad} wrong)", bad == 0)
