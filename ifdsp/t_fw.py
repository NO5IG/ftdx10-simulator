"""Checks of the C674x core against the DSP firmware itself.

1. The firmware's own math routines (TI's hand-scheduled library code, which
   leans on exact double-precision pipeline timing) are called directly and
   compared with Python's math module.
3. Transmit: with the two transmit/receive inputs sequenced, microphone audio
   must come out of the port to the SDR module.
2. The receiver is driven with a tone in the IF and must demodulate it: in LSB a
   IF tone 1 kHz below the 25.5 kHz carrier comes out as 1 kHz audio, the level byte
   follows the input at 2 per dB, and the AGC holds the output level.

Run: python3 ifdsp/t_fw.py   (after building ifdsp/c6x)"""
import math
import os
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ftdx10dsp.machine import DspMachine, STOP_BUDGET

STOP_BREAK = 4

fails = 0
f2i = lambda x: struct.unpack("<I", struct.pack("<f", x))[0]
i2f = lambda v: struct.unpack("<f", struct.pack("<I", v))[0]
m = DspMachine()
H = m.CPU_HZ


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + (f"   {detail}" if detail and not ok else ""))
    fails += not ok


# ---- 2. receiver (run first: the machine is in its normal state) ----------
class Tone:
    def __init__(self):
        self.n, self.f, self.a = 0, 24500.0, 0.0
        self.rng = np.random.default_rng(1)

    def __call__(self, count):
        t = (self.n + np.arange(count)) / 72000.0
        self.n += count
        return (self.rng.normal(0, 64, count) + self.a * np.cos(2 * np.pi * self.f * t)).astype("<i4").tobytes()


tone = Tone()
m.mcbsp0.source = tone
audio = bytearray()
m.mcasp.sink = audio.extend


def run(seconds):
    assert m.run(int(seconds * H)) == STOP_BUDGET, m.cpu.trap()


def send(data):
    m.uart.feed(bytes(data))
    run(0.01)


def poll(byte):
    n = len(m.uart.tx_log)
    send([byte])
    return bytes(m.uart.tx_log[n:])


run(0.2)
check("version reply to F0 is 1.20", poll(0xF0) == b"\x14\x01")
for reg, val in ((0x33, 0x13), (0x31, 1), (0x40, 0x0BB8), (0x3F, 1), (0x3C, 1), (0x41, 0x96), (0x3D, 0xFF), (0x3E, 0x11)):
    n = len(m.uart.tx_log)
    send([reg, val & 0xFF, val >> 8])
    if bytes(m.uart.tx_log[n:]) != b"\x06":
        check(f"register {reg:02x} acknowledged", False)


def measure(dbu, f_if=24500.0):
    tone.f, tone.a = f_if, 2.0 ** 13 * 10 ** (dbu / 20)
    run(0.3)
    audio.clear()
    run(0.1)
    left = np.frombuffer(bytes(audio[:len(audio) // 8 * 8]), dtype="<i4")[0::2].astype(float)
    crossings = np.sum((left[:-1] < 0) != (left[1:] < 0))
    return poll(0xA1)[0], float(np.sqrt(np.mean(left * left))), crossings * 72000 / 2 / len(left)


levels = {}
for dbu in (16, 36, 56, 76, 96):
    levels[dbu] = measure(dbu)
check("level byte = 224 - 2 * dBu", all(abs(levels[d][0] - (224 - 2 * d)) <= 1 for d in levels),
      str({d: levels[d][0] for d in levels}))
check("AGC holds the audio level over 80 dB", max(v[1] for v in levels.values()) < 1.05 * min(v[1] for v in levels.values()),
      str({d: f"{levels[d][1]:.3g}" for d in levels}))
check("LSB: IF tone 1 kHz below the 25.5 kHz carrier gives 1 kHz audio", abs(levels[56][2] - 1000) < 15, f"{levels[56][2]:.0f} Hz")
run(1.0)                                   # let the AGC recover from the strong signal
tone.a = 0
run(3.5)
_, quiet, _ = measure(-40)
_, out_band, _ = measure(56, 26500.0)      # the other sideband
_, in_band, _ = measure(56, 24500.0)
check("opposite sideband rejected by more than 40 dB", out_band < in_band / 100, f"{out_band:.3g} vs {in_band:.3g}")

# ---- 3. transmit audio ------------------------------------------------------
class Mic:
    def __init__(self):
        self.n, self.tones = 0, []

    def __call__(self, words):
        t = (self.n + np.arange(words // 2)) / 72000.0
        self.n += words // 2
        v = sum((a * np.cos(2 * np.pi * f * t) for f, a in self.tones), np.zeros(words // 2))
        return np.repeat(v, 2).astype("<i4").tobytes()


mic = Mic()
m.mcasp.source = mic
tx_if = bytearray()
m.mcbsp1.sink = tx_if.extend


def tx_out():
    run(0.25)
    tx_if.clear()
    run(0.2)
    v = np.frombuffer(bytes(tx_if[:len(tx_if) // 4 * 4]), dtype="<i4").astype(float)
    if not v.any():
        return 0.0, []
    sp = np.abs(np.fft.rfft(v * np.hanning(len(v))))
    order = [k for k in np.argsort(sp)[::-1][:40]]
    peaks = []
    for k in order:
        f = k * 72000 / len(v)
        if all(abs(f - p) > 100 for p in peaks):
            peaks.append(f)
    return float(np.sqrt(np.mean(v * v))), peaks


tone.a = 0
mic.tones = [(1000.0, 2.0 ** 26)]
check("nothing is sent to the SDR module while receiving", tx_out()[0] == 0.0)
for reg, val in ((0x51, 1), (0x55, 1), (0x58, 0xFF), (0x57, 0), (0x5B, 0x32), (0x77, 1), (0x56, 0)):
    send([reg, val & 0xFF, val >> 8])
m.gpio.inputs[3] = 0x400                    # GP6[11] low: transmit selected, audio still muted
check("transmit audio stays muted until GP6[10] falls", tx_out()[0] == 0.0)
m.gpio.inputs[3] = 0x000
level_1k, peaks = tx_out()
check("1 kHz microphone tone reaches the transmit output", level_1k > 1e7 and abs(peaks[0] - 1000) < 10, f"{level_1k:.3g} {peaks[:3]}")
mic.tones = [(700.0, 2.0 ** 25), (1900.0, 2.0 ** 25)]
_, peaks = tx_out()
check("two-tone test passes both tones", sorted(round(p / 10) * 10 for p in peaks[:2]) == [700, 1900], str(peaks[:4]))
m.gpio.inputs[3] = 0x400
run(0.05)
m.gpio.inputs[3] = 0xC00
send([0x57, 0, 0]); send([0x44, 0, 0])
check("silent again after returning to receive", tx_out()[0] == 0.0)

# ---- 1. math library, called out of context --------------------------------
RET = 0x11818C80                            # a branch-to-self the C start-up ends in


def call(addr, x, y=2.0):
    c = m.cpu
    c.lib.c6x_clear_pipeline()
    c.set_reg("csr", 0)
    c.set_reg("a4", f2i(x)); c.set_reg("b4", f2i(y)); c.set_reg("b3", RET); c.set_reg("b15", 0x1182F000)
    c.pc = addr
    c.lib.c6x_set_breakpoint(RET)
    why = c.run(100000)
    c.lib.c6x_set_breakpoint(0xFFFFFFFF)
    return i2f(c.reg("a4")) if why == STOP_BREAK else float("nan")


ROUTINES = (
    (0x11817100, "log10", math.log10, (1.0, 10.0, 2.0, 0.5, 1e-3, 1e-10, 1e-30, 3.7e5)),
    (0x11816E0C, "10^x", lambda x: 10 ** x, (0.0, 0.3, 0.75, 2.5, -0.6, -6.0)),
    (0x11817C94, "sin", math.sin, (0.0, 0.3, 0.75, 2.5, -0.6, 3.0)),
    (0x11817A40, "cos", math.cos, (0.0, 0.3, 0.75, 2.5, -0.6, 3.0)),
    (0x11818A80, "sqrt", math.sqrt, (0.3, 0.75, 2.5, 1e6, 1e-6)),
    (0x11818D00, "x / 2.0", lambda x: x / 2.0, (0.3, 0.75, 2.5, -0.6, 1e20)),
    (0x11817B60, "x * x", lambda x: x * x, (0.3, 0.75, 2.5, -0.6)),
)
for addr, name, ref, xs in ROUTINES:
    got = [call(addr, x) for x in xs]
    ok = all(abs(g - ref(x)) <= 2e-5 * max(1.0, abs(ref(x))) for g, x in zip(got, xs))
    check(f"firmware {name} at {addr:08x}", ok, str([f"{g:.6g}" for g in got]))

print("failures:", fails)
sys.exit(1 if fails else 0)
