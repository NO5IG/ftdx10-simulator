#!/usr/bin/env python3
"""Boot AFCPU standalone: run_afcpu.py [SECONDS] [-t] [--feed HEX]"""
import sys
from ftdx10afcpu.machine import AfCpuMachine
args = [a for a in sys.argv[1:] if not a.startswith('-')]
m = AfCpuMachine('../decoded/FTDX10_AFCPU_V0100.bin', trace='-t' in sys.argv)
secs = float(args[0]) if args else 1.0
m.run(secs)
if len(args) > 1:
    n0 = len(m.sci1.tx_log)
    m.sci1.feed(bytes.fromhex(args[1]))
    m.run(0.5)
    print("sent", args[1], "-> reply", bytes(m.sci1.tx_log[n0:]).hex())
print("stopped:", m.stopped, "waiting:", m.waiting, m.cpu.dump())
print("dmrsr:", [m.io.get(0x87400 + 4 * i, 0) for i in range(8)], "dma transfers:", dict(m.dma_counts), "dte:", [m.io.get(0x8201c + 0x40 * i, 0) for i in range(5)])
print("irqs taken:", dict(m.irq_counts), "timers:", {k: round(v, 4) for k, v in m.timers.items()})
print("sci1 baud %.0f tx %s" % (m.sci1.baud(), bytes(m.sci1.tx_log[:64]).hex()))
print("hot reads:", [(hex(a), c) for a, c in m.read_counts.most_common(8)])
