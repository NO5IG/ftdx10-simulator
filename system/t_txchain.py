#!/usr/bin/env python3
"""Checks of txchain.py on its own (no firmware): the alignment it writes and
the model agree, the ALC holds the reference, and the SDR link parser answers.

    python3 system/t_txchain.py"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import txchain                                                  # noqa: E402

fails = 0


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + (f"   {detail}" if detail else ""))
    fails += not ok


def fake_radio():
    r = types.SimpleNamespace(transmitting=True, swr=1.0, tx_drive=0.5, dsp=None, tx_if=bytearray())
    r.main = types.SimpleNamespace(analog={}, panel=types.SimpleNamespace(history=[]))
    r.main_slow = types.SimpleNamespace(regs={0x31: 2})         # CW: full drive
    r.sdr = types.SimpleNamespace(regs={})
    return r


def dac(r, channel, value):
    bits = [channel >> i & 1 for i in range(6)] + [value >> i & 1 for i in range(8)]
    r.main.panel.history.append((0.0, 3, bits))


def settle(tx, seconds=1.0, t0=[0.0]):
    for _ in range(int(seconds / tx.STEP)):
        t0[0] += tx.STEP
        tx.step(t0[0])


nv = bytearray(b"\xff" * 65536)
check("align fills a blank memory", txchain.align(nv) and not txchain.align(nv))
got = {}
for j, watts in enumerate(txchain.ALIGN_WATTS):
    r = fake_radio()
    tx = txchain.TxChain(r)
    dac(r, 2, nv[txchain.EE_POWER + 3 * j])
    r.sdr.regs[0x25] = nv[txchain.EE_POWER + 3 * j + 2] * 16
    settle(tx)
    adc = r.main.analog[(0, 1)] >> 8
    got[watts] = (round(tx.watts, 1), adc, nv[txchain.EE_FWD + j], round(tx.gain, 2))
check("aligned control values give 100/50/20/10/5 W and the stored forward readings",
      all(abs(g[0] - w) < 0.03 * w + 0.3 and abs(g[1] - g[2]) <= 1 and 0.8 < g[3] < 1 for w, g in got.items()), str(got))

r = fake_radio()
tx = txchain.TxChain(r)
dac(r, 2, nv[txchain.EE_POWER + 3])                              # 50 W reference, exciter left at full level
settle(tx)
check("ALC alone holds the reference with the exciter at full level", abs(tx.watts - 50) < 1.5, f"{tx.watts:.1f} W")
r.swr = 3.0
settle(tx, 0.3)
vf, vr = r.main.analog[(0, 1)], r.main.analog[(0, 0)]
check("SWR 3: reflected voltage is half the forward voltage", abs(vr / vf - 0.5) < 0.01, f"{vr / vf:.3f}")
r.transmitting = False
settle(tx, 0.5)
check("detectors fall to zero on receive", r.main.analog[(0, 1)] == 0 and tx.gain == 1.0)

# SSB: a two-tone test from the DSP, at twice full drive, against a 50 W reference
import numpy as np                                              # noqa: E402
r = fake_radio()
r.dsp, r.main_slow.regs[0x31] = True, 1
tx = txchain.TxChain(r)
dac(r, 2, nv[txchain.EE_POWER + 3])
t = np.arange(72000) / 72000.0
tone = txchain.TxChain.TX_IF_FULL * (np.cos(2 * np.pi * 700 * t) + np.cos(2 * np.pi * 1900 * t))
tx.tracing = True
now = 0.0
for k in range(0, 72000, 9):
    r.tx_if.extend(tone[k:k + 9].astype("<i4").tobytes())
    now += 9 / 72000.0
    tx.step(now)
w = np.array([x[1] for x in tx.trace])
late = w[len(w) // 2:]
check("two-tone: ALC holds the peak at the reference, mean about half of it, envelope dips to near zero",
      abs(late.max() - 50) < 2.5 and 0.4 < late.mean() / late.max() < 0.6 and late.min() < 0.1 * late.max() and abs(tx.peak_watts - 50) < 2.5,
      f"peak {late.max():.1f} W mean {late.mean():.1f} W min {late.min():.2f} W, first-cycle overshoot {w.max():.0f} W")

port = types.SimpleNamespace(on_tx=None, out=bytearray())
port.feed = port.out.extend
link = txchain.SdrLink(port)
for b in b"w00250FF0" + link._sum(b"w00250FF0") + b"\r":
    port.on_tx(b)
link.read_values[2] = 0x0123
for b in b"r0002" + link._sum(b"r0002") + b"\r":
    port.on_tx(b)
link.tick(1.0)
check("SDR link: write stored and acknowledged, read answered",
      link.regs == {0x25: 0x0FF0} and bytes(port.out) == b"\x06r0123" + link._sum(b"r0123") + b"\r", repr(bytes(port.out)))

print("failures:", fails)
sys.exit(1 if fails else 0)
