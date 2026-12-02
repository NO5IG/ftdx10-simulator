"""Instruction and pipeline tests for the C674x core.

Each case is assembled with the binutils tic6x assembler, disassembled and
pre-decoded exactly as the firmware is, run, and checked against values worked
out by hand or taken from the examples in TI SPRUFE8B.  Run: python3 t_insn.py
(inside `nix develop`, which puts the tic6x-elf- tools on PATH)."""
import os
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import predecode
from c6x import C6x, STOP_BUDGET, STOP_TRAP

BIN = "tic6x-elf-"
BASE, DATA = 0x11800000, 0x11810000
cpu = C6x()
cpu.add_ram(BASE, 0x40000)
tmp = tempfile.mkdtemp()
fails = 0


def run(src, regs=None, mem=None, cycles=400, arch="c674x"):
    """Assemble and run `src`; execution ends in a `b` to itself at label `done`."""
    s = os.path.join(tmp, "t.s")
    open(s, "w").write("\t.text\n\t.nocmp\n" + src + "\ndone:\n\tb .S1 done\n\tnop 5\n\t.align 5\n")
    subprocess.run([BIN + "as", f"-march={arch}", "-mlittle-endian", "-o", s + ".o", s], check=True)
    subprocess.run([BIN + "objcopy", "-O", "binary", "-j", ".text", s + ".o", s + ".bin"], check=True)
    lst = subprocess.run([BIN + "objdump", "-D", "-z", "-b", "binary", "-m", "tic6x", "-EL", f"--adjust-vma={BASE:#x}",
                          s + ".bin"], check=True, capture_output=True, text=True).stdout
    open(s + ".lst", "w").write(lst)
    predecode.build(s + ".lst", s + ".pre", os.path.join(HERE, "ops_gen.h"), generate=False)
    cpu.lib.c6x_reset()
    cpu.load_program(s + ".pre")
    cpu.write(BASE, open(s + ".bin", "rb").read())
    cpu.write(DATA, bytes(0x1000))
    for a, words in (mem or {}).items():
        cpu.write(a, struct.pack(f"<{len(words)}I", *[w & 0xFFFFFFFF for w in words]))
    for r, v in (regs or {}).items():
        cpu.set_reg(r, v)
    cpu.pc = BASE
    why = cpu.run(cycles)
    return why


def words(addr, n):
    return list(struct.unpack(f"<{n}I", cpu.read(addr, 4 * n)))


def check(name, ok, why=STOP_BUDGET):
    global fails
    if why == STOP_TRAP:
        ok = False
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"   [{cpu.trap()}]\n{cpu.dump()}"))
    fails += not ok


def f32(x):
    return struct.unpack("<I", struct.pack("<f", x))[0]


# ---- basics
w = run("\tmvk .S1 5,a1\n\tmvk .S1 7,a2\n\tadd .L1 a1,a2,a3\n\tsub .L1 a1,a2,a4\n\tmpy .M1 a1,a2,a5\n\tnop 2\n")
check("mvk/add/sub/mpy", cpu.reg("a3") == 12 and cpu.reg("a4") == 0xFFFFFFFE and cpu.reg("a5") == 35, w)

w = run("\tmvkl .S1 0x12345678,a1\n\tmvkh .S1 0x12345678,a1\n\textu .S1 a1,8,24,a2\n\tshl .S1 a1,4,a3\n\tshru .S1 a1,28,a4\n")
check("mvkl/mvkh/extu/shl/shru", cpu.reg("a1") == 0x12345678 and cpu.reg("a2") == 0x34
      and cpu.reg("a3") == 0x23456780 and cpu.reg("a4") == 1, w)

# parallel instructions read before any of them writes: swap two registers
w = run("\tmvk .S1 1,a1\n\tmvk .S1 2,a2\n\tmv .L1 a1,a2\n||\tmv .S1 a2,a1\n")
check("parallel swap", cpu.reg("a1") == 2 and cpu.reg("a2") == 1, w)

# multiply has one delay slot: the instruction right after still sees the old value
w = run("\tmvk .S1 3,a1\n\tmvk .S1 9,a5\n\tmpy .M1 a1,a1,a5\n\tmv .L1 a5,a6\n\tmv .L1 a5,a7\n")
check("mpy delay slot", cpu.reg("a6") == 9 and cpu.reg("a7") == 9 and cpu.reg("a5") == 9, w)
w = run("\tmvk .S1 3,a1\n\tmvk .S1 9,a5\n\tmpy .M1 a1,a1,a5\n\tnop\n\tmv .L1 a5,a7\n")
check("mpy result after one slot", cpu.reg("a7") == 9, w)

# load: four delay slots, address register updates at once
w = run("\tmvk .S1 77,a2\n\tldw .D1T1 *a4++,a2\n\tmv .L1 a2,a5\n\tnop 2\n\tmv .L1 a2,a6\n\tmv .L1 a2,a7\n",
        regs={"a4": DATA}, mem={DATA: [0xCAFE0001]})
check("ldw delay slots", cpu.reg("a5") == 77 and cpu.reg("a6") == 77 and cpu.reg("a7") == 0xCAFE0001
      and cpu.reg("a4") == DATA + 4, w)

w = run("\tstw .D1T1 a1,*+a4[2]\n\tsth .D1T1 a1,*-a4[1]\n\tstb .D1T1 a1,*++a4(1)\n\tldbu .D1T1 *a4,a6\n\tldh .D1T1 *-a5[1],a7\n\tnop 4\n",
        regs={"a4": DATA + 16, "a5": DATA + 16, "a1": 0x8765F3A1})
check("store/load sizes and addressing", words(DATA + 24, 1) == [0x8765F3A1] and cpu.read(DATA + 14, 2) == b"\xa1\xf3"
      and cpu.read(DATA + 17, 1) == b"\xa1" and cpu.reg("a6") == 0xA1 and cpu.reg("a7") == 0xFFFFF3A1
      and cpu.reg("a4") == DATA + 17, w)

# branch: five delay slots execute, then the target
w = run("\tb .S1 t\n\tadd .L1 1,a1,a1\n\tadd .L1 1,a1,a1\n\tadd .L1 1,a1,a1\n\tadd .L1 1,a1,a1\n\tadd .L1 1,a1,a1\n\tadd .L1 15,a1,a1\n\tnop\nt:\n\tadd .L1 -8,a1,a2\n")
check("branch delay slots", cpu.reg("a1") == 5 and cpu.reg("a2") == 0xFFFFFFFD, w)

w = run("\tmvk .S1 1,a1\n\t[a1] bnop .S1 t,5\n\tmvk .S1 9,a2\nt:\n\t[!a1] bnop .S1 u,5\n\tmvk .S1 4,a3\nu:\n\tnop\n")
check("conditional bnop", cpu.reg("a2") == 0 and cpu.reg("a3") == 4, w)

w = run("\tcallp .S2 f,b3\n\tmvk .S1 1,a1\n\tb .S1 done\n\tnop 5\nf:\n\tmvk .S1 2,a2\n\tb .S2 b3\n\tnop 5\n")
check("callp and return", cpu.reg("a1") == 1 and cpu.reg("a2") == 2, w)

w = run("\tmvk .S1 3,a1\nl:\n\tadd .L1 1,a2,a2\n\tbdec .S1 l,a1\n\tnop 5\n")
check("bdec loop runs count+2 times", cpu.reg("a2") == 5 and cpu.reg("a1") == 0xFFFFFFFF, w)

# ---- floating point
w = run("\taddsp .L1 a1,a2,a3\n\tmpysp .M1 a1,a2,a4\n\tsubsp .L1 a1,a2,a5\n\tsptrunc .L1 a1,a6\n\tintsp .L1 a7,a8\n\tnop 4\n",
        regs={"a1": f32(2.5), "a2": f32(-4.0), "a7": 0xFFFFFFFD})
check("single-precision arithmetic", cpu.reg("a3") == f32(-1.5) and cpu.reg("a4") == f32(-10.0)
      and cpu.reg("a5") == f32(6.5) and cpu.reg("a6") == 2 and cpu.reg("a8") == f32(-3.0), w)

w = run("\tspdp .S1 a1,a3:a2\n\tnop 2\n\tmpydp .M1 a3:a2,a3:a2,a5:a4\n\tnop 9\n\tdpsp .L1 a5:a4,a6\n\tnop 4\n", regs={"a1": f32(1.5)})
check("double precision", cpu.reg("a6") == f32(2.25), w)

# ---- loop buffer, TI SPRUFE8B chapter 7
SRC = list(range(100, 132))
copy4 = """
	mvk .S2 8,b1
	mvc .S2 b1,ilc
	nop 3
	sploop 1
	ldw .D1T1 *a1++,a2
	nop 4
	mv .L2X a2,b2
	spkernel 6,0
||	stw .D2T2 b2,*b0++
	mvk .S1 55,a9
"""
w = run(copy4, regs={"a1": DATA, "b0": DATA + 0x400}, mem={DATA: SRC})
check("example 7-4: SPLOOP copy of 8 words", words(DATA + 0x400, 9) == SRC[:8] + [0]
      and cpu.reg("a1") == DATA + 32 and cpu.reg("b0") == DATA + 0x420 and cpu.reg("a9") == 55, w)

copy5 = """
	mvk .S2 4,b1
	sploopd 1
||	mvc .S2 b1,ilc
	ldw .D1T1 *a1++,a2
	nop 4
	mv .L2X a2,b2
	spkernel 6,0
||	stw .D2T2 b2,*b0++
	mvk .S1 55,a9
"""
w = run(copy5, regs={"a1": DATA, "b0": DATA + 0x400}, mem={DATA: SRC})
check("example 7-5: SPLOOPD with ILC = 8-4", words(DATA + 0x400, 9) == SRC[:8] + [0] and cpu.reg("a9") == 55, w)

for n in (0, 1, 2, 5):
    src = copy4.replace("mvk .S2 8,b1", f"mvk .S2 {n},b1")
    w = run(src, regs={"a1": DATA, "b0": DATA + 0x400}, mem={DATA: SRC})
    check(f"SPLOOP with ILC = {n}", words(DATA + 0x400, n + 1) == SRC[:n] + [0] and cpu.reg("a9") == 55, w)

copyw = """
	mvk .S1 8,a0
	[a0] sploopw 1
	ldw .D1T1 *a1++,a2
	nop 1
	add .S1 -1,a0,a0
	nop 2
	mv .L2X a2,b2
	spkernel 0,0
||	stw .D2T2 b2,*b0++
	mvk .S1 55,a9
"""
w = run(copyw, regs={"a1": DATA, "b0": DATA + 0x400}, mem={DATA: SRC})
check("example 7-7: SPLOOPW copy of 8 words", words(DATA + 0x400, 9) == SRC[:8] + [0] and cpu.reg("a9") == 55, w)

# iteration interval 2, body of 4 cycles: sum of products
mac = """
	mvk .S2 6,b1
	mvc .S2 b1,ilc
	nop 3
	sploop 2
	ldh .D1T1 *a4++,a2
||	ldh .D2T2 *b4++,b2
	nop 4
	mpy .M1X a2,b2,a3
	nop 1
	spkernel 0,0
||	add .L1 a3,a7,a7
	nop 9
"""
xs, hs = [3, -2, 7, 1, 5, -4, 100, 100], [2, 9, -1, 6, 4, 8, 100, 100]
pack = lambda v: [((v[i + 1] & 0xFFFF) << 16) | (v[i] & 0xFFFF) for i in range(0, len(v), 2)]
w = run(mac, regs={"a4": DATA, "b4": DATA + 0x100}, mem={DATA: pack(xs), DATA + 0x100: pack(hs)})
check("SPLOOP ii=2 multiply-accumulate", cpu.reg("a7") == sum(x * h for x, h in zip(xs[:6], hs[:6])) & 0xFFFFFFFF, w)

# an interrupt must not land in the delay slots of an untaken branch
irq = """
	mvk .S2 1,b0
	mvc .S2 b0,csr
	mvk .S2 0x12,b0
	mvc .S2 b0,ier
	mvc .S2 b5,istp
	mvk .S2 0x10,b0
	nop
	[a0] b .S1 done
||	mvc .S2 b0,isr
	add .L1 1,a1,a1
	add .L1 1,a1,a1
	add .L1 1,a1,a1
	add .L1 1,a1,a1
	add .L1 1,a1,a1
	add .L1 1,a1,a1
	add .L1 1,a1,a1
	b .S1 done
	nop 5
	.align 10
vec:
	.space 128
	mv .L1 a1,a9
	b .S2 irp
	nop 5
"""
w = run(irq, regs={"b5": BASE + 0x400}, cycles=200)
check("interrupt waits for the delay slots of an untaken branch", cpu.reg("a9") == 5 and cpu.reg("a1") == 7, w)

# a load in flight when an interrupt is taken must land before the handler runs
irq2 = irq.replace("\t[a0] b .S1 done\n||\tmvc .S2 b0,isr", "\tmvc .S2 b0,isr\n||\tldw .D1T1 *a4,a9") \
          .replace("\tmv .L1 a1,a9\n", "\tmv .L1 a9,a8\n\tmvk .S1 7,a9\n")
w = run(irq2, regs={"b5": BASE + 0x400, "a4": DATA}, mem={DATA: [0x1234]}, cycles=200)
check("load in flight completes before the interrupt handler", cpu.reg("a8") == 0x1234 and cpu.reg("a9") == 7, w)

print("failures:", fails)
sys.exit(1 if fails else 0)
