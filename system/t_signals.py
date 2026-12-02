#!/usr/bin/env python3
"""Checks of signals.py (playing an IQ recording to the radio).

    python3 system/t_signals.py DIR            numpy-only checks; writes the test recording DIR/test_iq.wav
    python3 system/t_signals.py DIR --radio    also boot the radio (real DSP firmware) and tune across it

There is no real recording in the repository, so the test synthesizes one: 4 s
at 192 kHz centred on 7.100 MHz, full scale = 76 dBu, holding

    7.110000  steady carrier, 56 dBu                       (CW: 700 Hz note)
    7.080000  AM carrier, 36 dBu, 800 Hz tone at 50 %
    7.130000  LSB "voice": 1200 Hz tone at 46 dBu plus bursts of 300-2700 Hz noise
    7.060000  USB "voice": 1700 Hz tone at 26 dBu plus bursts of noise
    noise floor of -5 dBu per 3 kHz
"""
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import signals                                                  # noqa: E402

RATE, SECONDS, CENTER, LEVEL = 192000, 4, 7_100_000, 76.0
FLOOR_DBU = -5.0            # in 3 kHz
fails = 0


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + (f"   {detail}" if detail else ""), flush=True)
    fails += not ok


def amp(dbu):
    return 10 ** ((dbu - LEVEL) / 20)


def make_test_iq(path, bits=16):
    rng = np.random.default_rng(7)
    n = RATE * SECONDS
    t = np.arange(n) / RATE
    tone = lambda f: np.exp(2j * np.pi * f * t)

    def voice_noise(sign, dbu):
        """Bursts (0.6 s on, 0.4 s off) of noise 300-2700 Hz on one side of 0 Hz."""
        spec = np.fft.fft(rng.normal(size=n) + 1j * rng.normal(size=n))
        f = np.fft.fftfreq(n, 1 / RATE) * sign
        spec[(f < 300) | (f > 2700)] = 0
        v = np.fft.ifft(spec)
        v *= amp(dbu) / np.sqrt(np.mean(np.abs(v) ** 2))
        return v * ((t % 1.0) < 0.6)

    iq = amp(56) * tone(10_000)
    iq += amp(36) * (1 + 0.5 * np.cos(2 * np.pi * 800 * t)) * tone(-20_000)
    iq += (amp(46) * tone(-1200) + voice_noise(-1, 36)) * tone(30_000)
    iq += (amp(26) * tone(1700) + voice_noise(+1, 16)) * tone(-40_000)
    sigma = amp(FLOOR_DBU + 10 * np.log10(RATE / 3000))
    iq += sigma / np.sqrt(2) * (rng.normal(size=n) + 1j * rng.normal(size=n))
    signals.write_iq_wav(path, iq, RATE, bits)
    return iq


def peak(v, rate, lo=0.0, hi=None):
    """(frequency, amplitude) of the strongest component of a real signal."""
    w = np.hanning(len(v))
    sp = np.abs(np.fft.rfft(v * w)) / w.sum() * 2
    f = np.fft.rfftfreq(len(v), 1 / rate)
    sp[(f < lo) | (f > (hi or rate))] = 0
    k = int(np.argmax(sp))
    return f[k], sp[k]


def offline(folder):
    path = os.path.join(folder, "test_iq.wav")
    iq = make_test_iq(path)
    rec = signals.IqRecording.open(path, CENTER, level_dbu=LEVEL)
    check("16-bit WAV read back", rec.rate == RATE and rec.n == len(iq)
          and np.max(np.abs(rec.take(1000, 4096) - iq[1000:5096])) < 1e-4)
    check("take() loops", np.allclose(rec.take(rec.n - 10, 30)[10:], rec.take(0, 20))
          and np.allclose(rec.take(5 * rec.n + 3, 8), rec.take(3, 8)))

    # other file formats hold the same samples
    part = iq[:RATE // 2]
    for name, kw in (("f32.wav", {}), ("raw.cf32", {"rate": RATE}), ("raw.cs16", {"rate": RATE})):
        p = os.path.join(folder, "test_" + name)
        if name == "f32.wav":
            signals.write_iq_wav(p, part, RATE, bits=32)
        elif name.endswith("cf32"):
            np.column_stack([part.real, part.imag]).astype("<f4").tofile(p)
        else:
            np.round(np.column_stack([part.real, part.imag]) * 32767).astype("<i2").tofile(p)
        other = signals.IqRecording.open(p, CENTER, **kw)
        check(f"{name} read", other.rate == RATE and np.max(np.abs(other.take(77, 2000) - part[77:2077])) < 1e-4)
        os.remove(p)

    # IF stream: a carrier tuned to the IF centre comes out at 24 kHz with the calibrated amplitude
    ref = 2.0 ** 13
    v = rec.if_block(0, 36000, 7_110_000, ref * 10 ** (LEVEL / 20))
    f, a = peak(v, 72000)
    check("carrier on the tuned frequency lands on 24 kHz at IF_REF * 10^(dBu/20)",
          abs(f - 24000) < 3 and abs(20 * np.log10(a / ref) - 56) < 0.1, f"{f:.0f} Hz {20 * np.log10(a / ref):.2f} dBu")
    v = rec.if_block(0, 36000, 7_110_000 - 5000, ref * 10 ** (LEVEL / 20))
    f, a = peak(v, 72000)
    check("5 kHz above the tuned frequency lands on 29 kHz (not inverted)", abs(f - 29000) < 3, f"{f:.0f} Hz")
    # blocks join without a seam, whatever their size
    a1 = np.concatenate([rec.if_block(n0, 24, 7_110_000, 1.0) for n0 in range(7200, 7200 + 480, 24)])
    a2 = rec.if_block(7200, 480, 7_110_000, 1.0)
    check("block by block equals one long block", np.max(np.abs(a1 - a2)) < 1e-5 * np.max(np.abs(a2)))
    # nothing folds into the passband: tuned 30 kHz from the strong carrier, the IF holds only the floor
    v = rec.if_block(0, 36000, 7_110_000 - 30000 - 45000, ref * 10 ** (LEVEL / 20))    # 7.035: empty band
    _, a = peak(v, 72000, 16000, 32000)
    check("empty band stays empty (no images of the 56 dBu carrier)", 20 * np.log10(a / ref) < 0,
          f"strongest {20 * np.log10(a / ref):.1f} dBu")

    # other sample rates, including one with no simple ratio to 72 kHz and a fast one
    rng = np.random.default_rng(3)
    for rate in (12000, 48000, 250000, 2400000):
        n = int(rate * 0.5)
        t = np.arange(n) / rate
        f_sig = 0.2 * rate if rate < 100000 else 60000.0
        x = 0.1 * np.exp(2j * np.pi * f_sig * t) + 0.5 * np.exp(2j * np.pi * (f_sig - min(0.3 * rate, 40000.0)) * t)
        p = os.path.join(folder, "test_rate.cf32")
        np.column_stack([x.real, x.imag]).astype("<f4").tofile(p)
        other = signals.IqRecording.open(p, 14_000_000, rate=rate, level_dbu=LEVEL)
        t0 = time.time()
        v = other.if_block(7200, 14400, 14_000_000 + f_sig - 1000, 1.0)
        dt = time.time() - t0
        near = rate < 100000 and 0.3 * rate < 9000        # a slow recording: the neighbour is inside the band kept
        f, a = peak(v, 72000, 24000 if near else 0)
        sp = np.abs(np.fft.rfft(v * np.hanning(len(v)))) / np.hanning(len(v)).sum() * 2
        fr = np.fft.rfftfreq(len(v), 1 / 72000)
        sp[np.abs(fr - 25000) < 300] = 0
        if near:
            sp[np.abs(fr - (25000 - 0.3 * rate)) < 300] = 0
        spur = sp[(fr > 18000) & (fr < 30000)].max()
        check(f"{rate} Hz recording: tone at 25 kHz, amplitude 0.1, no images or leakage",
              abs(f - 25000) < 5 and abs(a - 0.1) < 0.002 and spur < 1e-4,
              f"{f:.0f} Hz {a:.4f}, worst spur {20 * np.log10(spur / 0.1):.0f} dBc, {dt / 0.2:.2f} s per second of IF")
        os.remove(p)

    # scope: carriers at the right bins and levels
    dbu = rec.scope_dbu(0.5, 7_100_000, 200_000)
    want = {7_110_000: 56, 7_080_000: 36, 7_130_000 - 1200: 46, 7_060_000 + 1700: 26}
    got = {}
    for f_sig in want:
        b = int(round(425 + (f_sig - 7_100_000) / 200_000 * 850))
        k = b - 2 + int(np.argmax(dbu[b - 2:b + 3]))
        got[f_sig] = (k - b, round(float(dbu[k]), 1))
    check("scope line: each signal within a bin of its place and 2 dB of its level",
          all(abs(got[f][0]) <= 1 and abs(got[f][1] - want[f]) < 2 for f in want), str(got))
    check("scope line: nothing where the recording has no data (span wider than the file)",
          np.all(np.isinf(rec.scope_dbu(0.5, 7_100_000, 500_000)[:90])) and
          np.isfinite(rec.scope_dbu(0.5, 7_100_000, 500_000)[425]))
    narrow = rec.scope_dbu(0.5, 7_110_000, 5_000)
    check("scope line: narrow span", abs(int(np.argmax(narrow)) - 425) <= 1 and abs(narrow.max() - 56) < 2,
          f"bin {int(np.argmax(narrow))} {narrow.max():.1f}")
    check("passband power: carrier", abs(rec.band_dbu(0.5, 7_110_000, 1500) - 56) < 0.5,
          f"{rec.band_dbu(0.5, 7_110_000, 1500):.1f}")
    check("passband power: floor", abs(rec.band_dbu(0.5, 7_095_000, 1500) - FLOOR_DBU) < 2,
          f"{rec.band_dbu(0.5, 7_095_000, 1500):.1f}")
    return path


def radio(path, folder):
    """Tune the real firmware across the recording."""
    from cosim import Radio
    r = Radio(afcpu="stub")
    r.play_iq(path, CENTER, level_dbu=LEVEL)
    t0 = time.time()
    r.run(12.0)
    print(f"booted: {time.time() - t0:.0f} s host, vfo {r.vfo_hz}", flush=True)

    def listen(mode, hz, settle=1.5, hold=1.0):
        r.cat(f"MD0{mode};", wait=0.3)
        r.cat(f"FA{hz:09d};", wait=0.3)
        r.run(settle)
        r.audio.clear()
        levels = []
        for _ in range(int(hold / 0.1)):
            r.run(0.1)
            levels.append(r.main.cpu.mem[0xFF2574])
        left = np.frombuffer(bytes(r.audio[:len(r.audio) // 8 * 8]), dtype="<i4")[0::2].astype(float)
        w = np.hanning(len(left))
        sp = np.abs(np.fft.rfft(left * w))
        f = np.fft.rfftfreq(len(left), 1 / 72000)
        sp[f < 100] = 0
        k = int(np.argmax(sp))
        # share of the audio power within 30 Hz of the strongest component
        share = float(np.sum(sp[np.abs(f - f[k]) < 30] ** 2) / np.sum(sp ** 2))
        res = dict(vfo=r.vfo_hz, mode=r.main_slow.regs.get(0x31), level=int(np.median(levels)), levels=(min(levels), max(levels)),
                   tone=float(f[k]), share=share, rms=float(np.sqrt(np.mean(left ** 2))))
        print(f"  mode {mode} {hz}: {res}  [{time.time() - t0:.0f} s]", flush=True)
        return res

    byte = lambda dbu: 224 - 2 * dbu
    x = listen(3, 7_110_000)                                # CW-U
    check("CW: carrier on the dial frequency gives a 700 Hz note at 56 dBu",
          abs(x["tone"] - 700) < 15 and x["share"] > 0.9 and abs(x["level"] - byte(56)) <= 2, str(x))
    x = listen(5, 7_080_000)                                # AM
    check("AM: 800 Hz modulation recovered, 36 dBu (S9)",
          abs(x["tone"] - 800) < 15 and x["share"] > 0.8 and abs(x["level"] - byte(36)) <= 3, str(x))
    x = listen(1, 7_130_000)                                # LSB
    # The DSP's level reading follows peaks: between the noise bursts it shows the
    # tone alone, during them a few dB more (measured: 5-6 steps = 3 dB).
    between = lambda x, dbu: abs(x["levels"][1] - byte(dbu)) <= 2 and 0 <= x["levels"][1] - x["levels"][0] <= 16
    check("LSB: 1200 Hz tone among the noise bursts, 46 dBu between bursts",
          abs(x["tone"] - 1200) < 15 and x["share"] > 0.5 and between(x, 46), str(x))
    x = listen(2, 7_060_000)                                # USB
    check("USB: 1700 Hz tone, 26 dBu between bursts",
          abs(x["tone"] - 1700) < 15 and x["share"] > 0.5 and between(x, 26), str(x))
    r.save_audio(os.path.join(folder, "usb.wav"))
    x = listen(1, 7_095_000, settle=2.5)                    # nothing there
    check("off the signals: noise only (no component holds much of the power), level near the floor",
          x["share"] < 0.1 and x["level"] > byte(26) + 30, str(x))
    r.disp.lcd[0].screenshot(os.path.join(folder, "iq_lcd.png"))
    print(f"total {time.time() - t0:.0f} s host")


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "."
    os.makedirs(folder, exist_ok=True)
    path = offline(folder)
    if "--radio" in sys.argv:
        radio(path, folder)
    print("failures:", fails)
    sys.exit(1 if fails else 0)
