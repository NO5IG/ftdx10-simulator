#!/usr/bin/env python3
"""Checks of sdrmodule.py (the behavioural model of the SDR module).

    python3 system/t_sdrmodule.py DIR            the model alone, no firmware (seconds)
    python3 system/t_sdrmodule.py DIR --radio    + MAIN and DISPLAY firmware, DSP stubbed: registers, scope, retune (minutes)
    python3 system/t_sdrmodule.py DIR --dsp      + the DSP firmware: receive by the registers, transmit in LSB, USB, CW, AM, FM

DIR receives screenshots and the transmitted IQ recording.
"""
import os
import sys
import time
import types

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sdrmodule                                                # noqa: E402
import txchain                                                  # noqa: E402

fails = 0
FULL = txchain.TxChain.TX_IF_FULL


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + (f"   {detail}" if detail else ""), flush=True)
    fails += not ok


def spectrum(z, rate=72000):
    """(frequencies, amplitudes) of complex samples, Blackman-Harris window."""
    n = len(z)
    k = np.arange(n) / n
    w = 0.35875 - 0.48829 * np.cos(2 * np.pi * k) + 0.14128 * np.cos(4 * np.pi * k) - 0.01168 * np.cos(6 * np.pi * k)
    return np.fft.fftshift(np.fft.fftfreq(n, 1 / rate)), np.abs(np.fft.fftshift(np.fft.fft(z * w))) / w.sum()


def level_at(f, a, hz, width=60.0):
    return float(a[np.abs(f - hz) <= width].max())


def db(x):
    return 20 * np.log10(max(x, 1e-12))


# ---- the model alone ------------------------------------------------------------
def fake():
    port = types.SimpleNamespace(on_tx=None, out=bytearray())
    port.feed = port.out.extend
    r = types.SimpleNamespace(transmitting=False, keyed=False, dsp=True, tx_if=bytearray(), tx_drive=0.5, stations=[],
                              iq=None, passband_hz=1500, IF_REF=2.0 ** 13, vfo_hz=0)
    r.front_end_gain_db = lambda: 0.0
    r.set_signal_dbu = lambda dbu: setattr(r, "meter_dbu", dbu)
    r.if_source = types.SimpleNamespace(signals=[])
    r.rf = types.SimpleNamespace(BINS=850, signals=[], overlay=None, ticks=0)
    r.rf.tick = lambda now: setattr(r.rf, "ticks", r.rf.ticks + 1)
    r.main_slow = types.SimpleNamespace(regs={0x31: 1})
    m = sdrmodule.SdrModule(r, port)
    m.on_note = lambda t, text: None
    return r, m, port


def write(m, reg, value):
    text = b"w%04X%04X" % (reg, value)
    for b in text + m._sum(text) + b"\r":
        m.port.on_tx(b)


def write_hz(m, reg, hz):
    write(m, reg, hz >> 16)
    write(m, reg + 1, hz & 0xFFFF)


def transmit(r, m, mode, audio, level=0x0FF0, key=None):
    """Run the modulator over `audio` (DSP sample values) in 24-sample blocks; returns what it recorded."""
    write(m, 0x0A, mode)
    write(m, 0x25, level)
    m.tx_record, m._tx_chunks, m._tx_count = True, [], 0
    r.transmitting = True
    for k in range(0, len(audio), 24):
        if key is not None:
            r.keyed = bool(key[k])
        m.tx_baseband(audio[k:k + 24].astype("<i4").tobytes())
    z = m.tx_iq()
    r.transmitting = False
    m.tx_baseband(bytes(96))
    return z


def offline():
    r, m, port = fake()
    check("nothing programmed: no receive centre, no scope window", m.rx_centre_hz is None and m.scope_centre_hz is None
          and m.span_hz is None)
    r.stations = [[7_099_000.0, 46.0]]
    m.service(0.0)
    check("nothing programmed: the receiver hears nothing and no scope frame is sent",
          r.if_source.signals == [] and r.rf.ticks == 0 and r.meter_dbu == -100)
    # what MAIN writes for 7.100 MHz LSB (captured)
    write(m, 0x04, 0xEC39)
    write_hz(m, 0x08, 7_100_000)
    write_hz(m, 0x18, 7_100_000)
    write_hz(m, 0x20, 9_005_000)
    write(m, 0x1E, 0x00F5)
    check("a frequency takes effect when its low word is written", m.rx_centre_hz is None)
    write(m, 0x1F, 0xB84C)
    write(m, 0x22, 200)
    check("7.100 MHz LSB as MAIN programs it: passband centre 7 098 500, scope 7 100 000 / 200 kHz, transmit 7 100 000",
          (m.rx_centre_hz, m.scope_centre_hz, m.span_hz, m.tx_hz) == (7_098_500, 7_100_000, 200_000, 7_100_000),
          str((m.rx_centre_hz, m.scope_centre_hz, m.span_hz, m.tx_hz)))
    check("writes acknowledged; register 0 reads as the version",
          bytes(port.out) == b"" and len(m._due) == len(m.writes) == 10 and m.read_values[0] == 0x0100)
    m.service(1.0)
    check("station 1 kHz below the LSB carrier: IF tone at 24 500 Hz, amplitude IF_REF * 10^(46/20), in the passband",
          len(r.if_source.signals) == 1 and r.if_source.signals[0][0] == 24_500.0
          and abs(r.if_source.signals[0][1] / (2.0 ** 13 * 10 ** 2.3) - 1) < 1e-9 and r.meter_dbu == 46 and r.rf.ticks == 1,
          str(r.if_source.signals))
    lv = m.scope_levels(1.0)
    want = 425 + (7_099_000 - 7_100_000) / 200_000 * 850
    check("scope: the station is at its offset from the scope centre", abs(int(np.argmax(lv)) - want) <= 1 and 115 <= lv.max() <= 123,
          f"bin {int(np.argmax(lv))} want {want:.1f} level {lv.max():.0f}")
    write(m, 0x22, 20)
    lv = m.scope_levels(1.0)
    want = 425 + (7_099_000 - 7_100_000) / 20_000 * 850
    check("scope: span 20 kHz moves it ten times as far", abs(int(np.argmax(lv)) - want) <= 1, f"bin {int(np.argmax(lv))} want {want:.1f}")
    write_hz(m, 0x18, 7_099_000)
    check("scope: centre register moves it to the middle", abs(int(np.argmax(m.scope_levels(1.0))) - 425) <= 1)
    write_hz(m, 0x18, 7_100_000)
    # 50 MHz: LO below the signal
    write(m, 0x04, 0xEC19)
    write_hz(m, 0x1E, 50_100_000 - 1500 - 9_005_000)
    check("above 30 MHz the LO is below: centre = LO + second conversion", m.rx_centre_hz == 50_098_500)
    write(m, 0x04, 0xEC39)
    write_hz(m, 0x1E, 7_100_000 - 1500 + 9_005_000)
    r.vfo_hz = 7_100_000
    notes = []
    m.on_note = lambda t, text: notes.append(text)
    for k in range(30):
        m.service(2.0 + 0.05 * k)
    check("RAM and registers agree: nothing logged", notes == [], str(notes))
    write_hz(m, 0x1E, 7_100_500 - 1500 + 9_005_000)             # what RIT +500 does: the RAM VFO stays
    for k in range(30):
        m.service(4.0 + 0.05 * k)
    check("RAM and registers disagree (RIT): logged once, registers followed",
          len(notes) == 1 and "+500 Hz" in notes[0] and r.if_source.signals[0][0] == 24_000.0, str(notes))
    write_hz(m, 0x1E, 7_100_000 - 1500 + 9_005_000)

    # transmit: the modulators
    t = np.arange(36000) / 72000.0
    tone = FULL * np.cos(2 * np.pi * 1000 * t)
    z = transmit(r, m, 0x8003, tone)[7200:]
    f, a = spectrum(z)
    usb, lsb = level_at(f, a, 1000), level_at(f, a, -1000)
    check("LSB: 1 kHz audio at full level -> carrier - 1 kHz at the level register's amplitude, other sideband below -70 dB",
          abs(lsb - 0x0FF0 / 4096) < 0.005 and db(usb / lsb) < -70, f"{lsb:.4f}, upper {db(usb / lsb):.0f} dB")
    z = transmit(r, m, 0x8004, tone, level=0x0800)[7200:]
    f, a = spectrum(z)
    usb, lsb = level_at(f, a, 1000), level_at(f, a, -1000)
    check("USB: carrier + 1 kHz, half level, other sideband below -70 dB", abs(usb - 0.5) < 0.005 and db(lsb / usb) < -70,
          f"{usb:.4f}, lower {db(lsb / usb):.0f} dB")
    low = FULL * np.cos(2 * np.pi * 300 * t)
    f, a = spectrum(transmit(r, m, 0x8004, low)[7200:])
    check("USB: 300 Hz audio, other sideband below -60 dB", db(level_at(f, a, -300, 30) / level_at(f, a, 300, 30)) < -60,
          f"{db(level_at(f, a, -300, 30) / level_at(f, a, 300, 30)):.0f} dB")
    two = 0.5 * FULL * (np.cos(2 * np.pi * 700 * t) + np.cos(2 * np.pi * 1900 * t))
    r.transmitting = True
    write(m, 0x0A, 0x8004)
    env = []
    for k in range(0, len(two), 72):
        for j in range(k, k + 72, 24):
            m.tx_baseband(two[j:j + 24].astype("<i4").tobytes())
        env += [m.exciter_envelope() for _ in range(4)]
    r.transmitting = False
    m.tx_baseband(bytes(96))
    env = np.array(env[400:])
    check("two-tone: the drive given to the transmit chain peaks at 1.0 and dips between (quarter-millisecond means)",
          abs(env.max() - 1.0) < 0.05 and env.min() < 0.3 and m.exciter_envelope() == 0.0, f"{env.min():.2f}..{env.max():.2f}")
    z = transmit(r, m, 1, 0.5 * tone)[3600:]
    f, a = spectrum(z)
    c, s1, s2 = level_at(f, a, 0), level_at(f, a, 1000), level_at(f, a, -1000)
    check("AM: carrier with both sidebands, 50 % modulation for half-level audio",
          abs(c - 0x0FF0 / 4096) < 0.005 and abs(s1 / c - 0.25) < 0.005 and abs(s2 / c - 0.25) < 0.005, f"{c:.3f} {s1 / c:.3f} {s2 / c:.3f}")
    z = transmit(r, m, 2, m.FM_FULL * 0.5 * np.cos(2 * np.pi * 1000 * t))
    inst = np.diff(np.unwrap(np.angle(z))) * 72000 / (2 * np.pi)
    check("FM: constant envelope, deviation = FM_DEVIATION at FM_FULL (2500 Hz for half)",
          abs(np.abs(z).max() / np.abs(z).min() - 1) < 1e-4 and abs(inst.max() - 2500) < 5 and abs(inst.min() + 2500) < 5,
          f"{inst.min():.0f}..{inst.max():.0f} Hz")
    key = (t > 0.05) & (t < 0.25)
    z = transmit(r, m, 0, np.zeros(len(t)), key=key)
    mag = np.abs(z) / (0x0FF0 / 4096)
    rise = np.argmax(mag > 0.9) - np.argmax(mag > 0.1)
    check("CW: carrier follows the keyed line with a shaped edge, nothing while the key is up",
          mag[:3600].max() == 0 and abs(mag[10000] - 1) < 1e-6 and mag[-3600:].max() < 1e-6 and 72 < rise < 216
          and np.abs(z.imag).max() == 0, f"10-90 % rise {rise / 72:.2f} ms")
    # the transmitted signal on the scope, and a transmit frequency away from the recording's centre
    write(m, 0x22, 20)
    write(m, 0x0A, 0x8003)
    m.tx_record = False
    r.transmitting = True
    for k in range(0, 14400, 24):
        m.tx_baseband(tone[k:k + 24].astype("<i4").tobytes())
    lv = m.scope_levels(9.0)
    want = 425 + (-1000) / 20_000 * 850
    check("scope while transmitting LSB: the tone 1 kHz below the transmit frequency, nothing above it",
          abs(int(np.argmax(lv)) - want) <= 1 and lv.max() > 200 and lv[425 + 30:].max() < 0.3 * lv.max(),
          f"bin {int(np.argmax(lv))} want {want:.1f} level {lv.max():.0f}, upper side {lv[455:].max():.0f}")
    r.transmitting = False
    m.tx_baseband(bytes(96))
    write_hz(m, 0x08, 7_099_300)
    z = transmit(r, m, 0, np.zeros(14400), key=np.ones(14400, bool))[3600:]
    f, a = spectrum(z)
    check("recording stays centred on the first transmit frequency: a CW carrier 700 Hz lower is at -700 Hz",
          m.tx_iq_centre == 7_100_000 and abs(f[int(np.argmax(a))] + 700) < 10, f"{f[int(np.argmax(a))]:.0f} Hz")


# ---- with the firmware ------------------------------------------------------------
def scope_peak(r, lo=0, hi=850):
    """(bin, drawing level) of the strongest bin in the next frame the display will be sent."""
    line = np.frombuffer(r.rf.line(r.disp.now), dtype=np.uint8)
    v = 255 - line.astype(int)
    k = lo + int(np.argmax(v[lo:hi]))
    return k, int(v[k])


def with_radio(folder, real_dsp):
    from cosim import Radio
    t0 = time.time()
    r = Radio(dsp="real" if real_dsp else "stub", afcpu="stub", nvram=b"")
    m = r.sdr
    notes = []
    m.on_note = lambda t, text: (notes.append(text), print(f"  [{t:.2f}] SDR: {text}", flush=True))
    r.stations = [[7_099_000.0, 46.0]]
    r.run(1.5)
    check("before MAIN programs the module: no receive centre, no scope frames", m.rx_centre_hz is None and r.rf.sent == 0)
    r.run(10.5)
    print(f"booted [{time.time() - t0:.0f} s host], MAIN wrote {len(m.writes)} registers, read {[hex(x[1]) for x in m.reads]}", flush=True)
    r.cat("FA007100000;")
    check("7.100 MHz LSB: registers give centre 7 098 500, scope 7 100 000 / 200 kHz, transmit 7 100 000",
          (m.rx_centre_hz, m.scope_centre_hz, m.span_hz, m.tx_hz) == (7_098_500, 7_100_000, 200_000, 7_100_000),
          str((m.rx_centre_hz, m.scope_centre_hz, m.span_hz, m.tx_hz)))
    b, lv = scope_peak(r)
    check("scope, span 200 kHz: station 1 kHz below centre at bin 421", abs(b - 420.75) <= 1 and lv > 100 and r.rf.sent > 50,
          f"bin {b} level {lv}, {r.rf.sent} frames accepted by the display")
    r.disp.lcd[0].screenshot(os.path.join(folder, "sdr_span200.png"))

    def tap(x, y, wait=1.0):
        r.disp.touch.touch(x, y); r.run(0.25); r.disp.touch.release(); r.run(wait)
    tap(600, 455); tap(461, 232)                                # SPAN -> 5 kHz
    b, lv = scope_peak(r)
    check("scope, span 5 kHz set on the LCD: register 0x22 = 5, station at bin 255",
          m.span_hz == 5_000 and abs(b - 255) <= 1, f"span {m.span_hz}, bin {b}")
    r.run(0.5)
    r.disp.lcd[0].screenshot(os.path.join(folder, "sdr_span5.png"))
    tap(600, 455); tap(341, 302)                                # SPAN -> 50 kHz
    b, lv = scope_peak(r)
    check("scope, span 50 kHz: station at bin 408", m.span_hz == 50_000 and abs(b - 408) <= 1, f"span {m.span_hz}, bin {b}")

    # Retune by CAT with the RAM path broken: Radio.vfo_hz, which the old
    # stand-ins tuned from, answers a wrong frequency (MAIN rewrites the RAM
    # word itself all the time, so the accessor is what gets broken).
    honest = Radio.vfo_hz
    Radio.vfo_hz = property(lambda self: 14_000_000)
    r.cat("FA007099000;")
    r.run(0.4)
    b, _ = scope_peak(r)
    if_ok = (not real_dsp) or (len(r.if_source.signals) == 1 and r.if_source.signals[0][0] == 25_500.0)
    check("CAT retune onto the station with Radio.vfo_hz broken (reads 14 MHz): the model follows the registers",
          r.vfo_hz == 14_000_000 and m.rx_centre_hz == 7_097_500 and abs(b - 425) <= 1 and if_ok
          and any("VFO 14000000" in n for n in notes), f"centre {m.rx_centre_hz}, bin {b}, IF {r.if_source.signals if real_dsp else '-'}")
    if real_dsp:
        receive(r, t0)                                          # still with the RAM path broken
    Radio.vfo_hz = honest
    r.cat("MD01;"); r.cat("FA007099000;")
    del notes[:]
    r.run(0.8)
    r.cat("RT1;"); r.cat("RU0500;"); r.run(0.6)
    check("RIT +500 Hz: the registers move the receiver, the RAM VFO does not, and the difference is logged",
          m.rx_centre_hz == 7_098_000 and r.vfo_hz == 7_099_000 and any("+500 Hz" in n for n in notes), str(notes))
    r.cat("RC;"); r.cat("RT0;")
    if real_dsp:
        transmit_dsp(r, folder, t0)
    else:
        # transmit without the DSP firmware: the carrier modes still exist
        r.cat("FA007100000;"); r.cat("MD03;")
        m.tx_record = True
        r.ptt(True); r.run(0.3)
        w0 = r.tx.watts
        r.key(True); r.run(0.4)
        w1 = r.tx.watts
        b, lv = scope_peak(r)
        r.disp.lcd[0].screenshot(os.path.join(folder, "sdr_tx_cw.png"))
        r.key(False); r.run(0.2)
        w2 = r.tx.watts
        r.ptt(False); r.run(0.4)
        check("CW (DSP stubbed): no power with the key up, full power with it down", w0 < 0.1 and abs(w1 - 100) < 3 and w2 < 0.1,
              f"{w0:.1f} / {w1:.1f} / {w2:.1f} W")
        want = 425 + (m.tx_hz - m.scope_centre_hz) / m.span_hz * 850
        check("CW: the carrier is drawn on the scope at the transmit frequency", abs(b - want) <= 1 and lv > 200,
              f"bin {b} want {want:.0f} level {lv}")
    print(f"total {time.time() - t0:.0f} s host")


byte = lambda dbu: 224 - 2 * dbu


def listen_fn(r, t0):
    m = r.sdr

    def listen(mode, hz, settle=1.5, hold=0.6):
        r.cat(f"MD0{mode};", wait=0.3)
        r.cat(f"FA{hz:09d};", wait=0.3)
        r.run(settle)
        r.audio.clear()
        levels = []
        for _ in range(int(hold / 0.1)):
            r.run(0.1)
            levels.append(r.main.cpu.mem[0xFF2574])
        left = np.frombuffer(bytes(r.audio[:len(r.audio) // 8 * 8]), dtype="<i4")[0::2].astype(float)
        sp = np.abs(np.fft.rfft(left * np.hanning(len(left))))
        f = np.fft.rfftfreq(len(left), 1 / 72000)
        sp[f < 100] = 0
        k = int(np.argmax(sp))
        res = dict(centre=m.rx_centre_hz, level=int(np.median(levels)), tone=round(float(f[k])),
                   share=round(float(np.sum(sp[np.abs(f - f[k]) < 30] ** 2) / np.sum(sp ** 2)), 3))
        print(f"  mode {mode} dial {hz}: {res}  [{time.time() - t0:.0f} s]", flush=True)
        return res
    return listen


def receive(r, t0):
    """The station is a carrier on 7 099 000 at 46 dBu."""
    listen = listen_fn(r, t0)
    x = listen(1, 7_100_000)
    check("LSB, dial 1 kHz above the carrier: 1000 Hz tone, 46 dBu", abs(x["tone"] - 1000) < 15 and x["share"] > 0.9
          and abs(x["level"] - byte(46)) <= 2, str(x))
    x = listen(1, 7_100_500, settle=1.0)
    check("LSB, dial moved up 500 Hz: 1500 Hz tone", abs(x["tone"] - 1500) < 15 and x["share"] > 0.9, str(x))
    x = listen(2, 7_098_000, settle=1.0)
    check("USB, dial 1 kHz below the carrier: 1000 Hz tone", abs(x["tone"] - 1000) < 15 and x["share"] > 0.9
          and abs(x["level"] - byte(46)) <= 2, str(x))
    x = listen(3, 7_099_000, settle=1.0)
    check("CW, dial on the carrier: 700 Hz note", abs(x["tone"] - 700) < 15 and x["share"] > 0.9, str(x))
    r.cat("RT1;"); r.cat("RU0300;"); r.run(1.0)
    r.audio.clear(); r.run(0.5)
    left = np.frombuffer(bytes(r.audio[:len(r.audio) // 8 * 8]), dtype="<i4")[0::2].astype(float)
    sp = np.abs(np.fft.rfft(left * np.hanning(len(left)))); f = np.fft.rfftfreq(len(left), 1 / 72000); sp[f < 100] = 0
    rit = float(f[int(np.argmax(sp))])
    check("CW with RIT +300 Hz: the note falls to 400 Hz (the old stand-ins ignored RIT)", abs(rit - 400) < 15, f"{rit:.0f} Hz")
    r.cat("RC;"); r.cat("RT0;")


def transmit_dsp(r, folder, t0):
    """1 kHz at the microphone."""
    m = r.sdr
    listen = listen_fn(r, t0)
    r.stations = []
    r.mic.tones.append([1000.0, 2.0 ** 31 * 0.03])
    m.tx_record = True
    marks = {}

    def send(name, mode, hz, key=False, hold=0.9):
        r.cat(f"MD0{mode};", wait=0.3)
        r.cat(f"FA{hz:09d};", wait=0.3)
        n0 = m._tx_count
        r.ptt(True)
        if key:
            r.run(0.1)
            r.key(True)
        r.run(hold)
        watts = r.tx.watts
        po = r.cat("RM5;", wait=0.2)
        if key:
            r.key(False); r.run(0.05)
        r.ptt(False)
        r.run(0.5)
        z = m.tx_iq()[n0:]
        marks[name] = (n0, len(z), watts)
        print(f"  {name}: tx {m.tx_hz} Hz, register 0x0A={m.regs[0x0A]:04x} 0x25={m.regs[0x25]:04x}, {len(z)} samples, "
              f"{watts:.1f} W, PO meter {po!r}  [{time.time() - t0:.0f} s]", flush=True)
        return z, watts

    z, w_lsb = send("LSB", 1, 7_100_000)
    f, a = spectrum(z[-36000:])
    lo, up, car = level_at(f, a, -1000), level_at(f, a, 1000), level_at(f, a, 0, 30)
    check("LSB, 1 kHz mic tone: RF at carrier - 1 kHz; carrier + 1 kHz and the carrier suppressed",
          lo > 0.5 and db(up / lo) < -60 and db(car / lo) < -60 and m.tx_iq_centre == 7_100_000,
          f"lower {lo:.3f}, upper {db(up / lo):.0f} dB, carrier {db(car / lo):.0f} dB")
    check("LSB: the transmit chain makes power from the module's envelope", 50 < w_lsb < 110, f"{w_lsb:.1f} W")
    z, _ = send("USB", 2, 7_098_600)
    f, a = spectrum(z[-36000:])
    k = f[int(np.argmax(a))]
    check("USB with the dial where MAIN puts it for the same carrier offset: RF at 7 098 600 + 1000 = -400 Hz in the recording",
          abs(k + 400) < 5 and db(level_at(f, a, -2400) / a.max()) < -60, f"{k:.0f} Hz, image {db(level_at(f, a, -2400) / a.max()):.0f} dB")
    z, w_cw = send("CW", 3, 7_099_300, key=True, hold=0.5)
    f, a = spectrum(z[-21600:])
    k = f[int(np.argmax(a))]
    check("CW key down at 7 099 300: a carrier 700 Hz below the recording's centre, 100 W", abs(k + 700) < 5 and abs(w_cw - 100) < 3
          and a.max() > 0.9, f"{k:.0f} Hz, {w_cw:.1f} W, amplitude {a.max():.3f}")
    r.cat("PC025;")
    z, w25 = send("CW 25 W", 3, 7_099_300, key=True, hold=0.5)
    r.cat("PC100;")
    check("RF POWER 25 W: register 0x25 falls and the power follows", abs(w25 - 25) < 2, f"{w25:.1f} W")
    z, w_am = send("AM", 5, 7_100_000)
    f, a = spectrum(z[-36000:])
    c, s1, s2 = level_at(f, a, 0, 30), level_at(f, a, 1000), level_at(f, a, -1000)
    check("AM: carrier at the dial frequency with a sideband 1 kHz each side", c > 0.2 and 0.05 < s1 / c < 0.55 and abs(s1 / s2 - 1) < 0.05
          and 15 < w_am < 35, f"carrier {c:.3f}, sidebands {s1 / c:.2f} {s2 / c:.2f}, {w_am:.1f} W")
    z, w_fm = send("FM", 4, 7_100_000)
    zz = z[-36000:]
    inst = np.diff(np.unwrap(np.angle(zz))) * 72000 / (2 * np.pi)
    sp = np.abs(np.fft.rfft((inst - inst.mean()) * np.hanning(len(inst))))
    fm_tone = np.fft.rfftfreq(len(inst), 1 / 72000)[int(np.argmax(sp))]
    check("FM: constant envelope, frequency swinging at 1 kHz", np.abs(zz).std() / np.abs(zz).mean() < 1e-3 and abs(fm_tone - 1000) < 5
          and 500 < inst.max() < 6000, f"deviation {inst.min():.0f}..{inst.max():.0f} Hz at {fm_tone:.0f} Hz, {w_fm:.1f} W")
    n, centre = m.save_tx_iq(os.path.join(folder, "tx_iq.wav"))
    print(f"  wrote {n} samples centred on {centre} Hz to {os.path.join(folder, 'tx_iq.wav')}; key-downs: {m.tx_marks}")

    # the recording played back on the antenna is received
    r.mic.tones.clear()
    n0, count, _ = marks["LSB"]
    import signals
    path = os.path.join(folder, "tx_lsb.wav")
    signals.write_iq_wav(path, m.tx_iq()[n0 + 14400:n0 + count], 72000, bits=32)
    r.play_iq(path, 7_100_000, level_dbu=46.0 - db(0x0FF0 / 4096))
    x = listen(1, 7_100_000, settle=2.0)
    check("its own LSB transmission played back on the antenna: 1000 Hz tone at 46 dBu",
          abs(x["tone"] - 1000) < 15 and x["share"] > 0.9 and abs(x["level"] - byte(46)) <= 3, str(x))


if __name__ == "__main__":
    folder = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else "."
    os.makedirs(folder, exist_ok=True)
    offline()
    if "--radio" in sys.argv or "--dsp" in sys.argv:
        with_radio(folder, "--dsp" in sys.argv)
    print("failures:", fails)
    sys.exit(1 if fails else 0)
