#!/usr/bin/env python3
"""Boot MAIN standalone; optionally pulse IRQ pins: run_main.py SECONDS [irq ...] [-t]"""
import sys, ctypes
from ftdx10main.machine import MainMachine
args = [a for a in sys.argv[1:] if not a.startswith('-')]
m = MainMachine(open('../decoded/MAIN.seg.flat', 'rb').read(), trace='-t' in sys.argv, nvram='nvram.bin')
secs = float(args[0]) if args else 2
def state(tag):
    ier = (m.io[0xFFFF34] << 8) | m.io[0xFFFF35]
    print(f"[{tag} t={m.now:.2f}] sleeping={m.sleeping} stopped={m.stopped} IER={ier:04x} {m.cpu.dump()}")
m.run(1.0); state("boot")
m.run(secs); state("later")
for irq in args[1:]:
    n = int(irq)
    m.irq_pin(n, 0); m.run(0.3); m.irq_pin(n, 1)
    m.run(secs); state(f"after irq{n}")
print("hot reads:", [(hex(a), c) for a, c in m.read_counts.most_common(10)])
for n, s in m.sci.items():
    if s.r[2] or s.tx_log:
        print(f"sci{n} smr={s.r[0]:02x} brr={s.r[1]:02x} scr={s.r[2]:02x} baud~{s.baud():.0f} tx[{len(s.tx_log)}]={bytes(s.tx_log[:60]).hex()}")
print("timers", {k: round(v, 3) for k, v in m.timers.items()}, "pending", m.irq.pending)
print("nvram writes", ctypes.c_ulong.in_dll(m.cpu.lib, "h8_spimem_writes").value)
