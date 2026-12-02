"""Transmit chain after the DSP: exciter level, power amplifier, ALC and the
directional coupler whose detector voltages MAIN reads.

None of this hardware is emulated at circuit level (the SDR module, the PA unit
and the analog ALC are absent), so this is a behavioural model.  What is taken
from evidence and what is assumed:

FROM THE FIRMWARE (MAIN V01.15, addresses are ROM/RAM/settings-memory):

  * MAIN has no ALC loop of its own.  For the RF POWER setting it interpolates
    two control values out of a per-band alignment table (ROM 0x3BA3C; table in
    settings memory 0x4F + 15 * band: five points for 100/50/20/10/5 W, three
    bytes each) and sends them out:
      - byte 0 -> channel 2 of the 8-bit serial D/A on control-bus strobe 3
        (ROM 0x3C29E; frame = 6-bit channel then 8-bit value, LSB first);
      - byte 2, times 16 -> register 0x25 of the SDR module over MAIN's SCI5
        (ROM 0x3E064; see SdrLink).
    Byte 1 is the meter deflection (D/A 0) for that power.  Checked in the
    simulator by filling the table with distinct numbers: RF POWER 25 W gives
    values a sixth of the way from the 20 W to the 50 W entries.
  * MAIN reads forward and reflected detector voltages on AN1/AN0 (mux 0;
    FWDM/REVM on the schematic), drain current and supply on AN2 (IDD, Vdd),
    the ALC meter voltage on AN1 mux 3 (ALCM).
  * PO meter: the forward reading is placed among five per-band alignment
    readings (settings 0x13B + 5 * band: the forward reading at 100/50/20/10/5 W,
    stored by the alignment routine at ROM 0x1658) and interpolated to the meter.
  * SWR: MAIN computes (Vf + Vr) / (Vf - Vr) from the two readings, i.e. it
    treats them as voltages, after scaling the reflected one by a per-band-group
    gain (settings 0x102/0x106/0x10A, 0x80 = 1.0).  At a computed SWR of 5.0 or
    more for five readings in a row it raises HI-SWR (ROM 0x3B854).  It does not
    change its power-control outputs when it does.

ASSUMED (typical practice; nothing in the firmware pins these down):

  * Register 0x25 is a linear exciter level and D/A channel 2 the reference of
    a hardware ALC comparing it with the forward detector voltage.  The two
    could be the other way round; in this model either one limits the power.
  * Detector law (voltage proportional to the square root of power, full scale
    at 1.5 x the power class), PA gain and compression curve, ALC time
    constants, detector hold time, drain-current law.
  * In FM, AM and CW the SDR module makes the carrier itself and the exciter is
    driven fully whenever MAIN's transmit enable is up (keying is not modelled).
    In SSB the drive is the envelope of the baseband the DSP sends on McBSP1.
    The level of that baseband taken as full drive is a choice (TX_IF_FULL).

Because the control values are per-unit alignment data and a blank memory
holds 0xFF everywhere, `align()` stands in for the factory: it fills the tables
with the values this model needs for 5/10/20/50/100 W (scaled to the power
class), the way the service manual's procedure would against a wattmeter.
"""
import math

import numpy as np

CLASS_WATTS = {3: 100.0, 0: 50.0, 1: 20.0, 2: 10.0}     # MAIN configuration bits 3-4
ALIGN_WATTS = (100.0, 50.0, 20.0, 10.0, 5.0)            # table order in the settings memory
ALIGN_METER = (0xAA, 0x82, 0x50, 0x30, 0x18)            # PO meter D/A values: read off the display's scale (assumed)
EE_POWER, EE_FWD, EE_SWR = 0x4F, 0x13B, 0xFF            # settings-memory addresses (see above)
HF_BANDS = 10                                           # band indices 0-9; 50/70 MHz use other tables (left blank)


class SdrLink:
    """MAIN's control link to the SDR module on SCI5 (115200 baud), as far as
    MAIN's side of it shows (ROM 0x3E1A6-0x3E8B6): ASCII frames

        write  'w' RRRR VVVV CC '\\r'     answered with ACK (0x06)
        read   'r' RRRR CC '\\r'          answered with 'r' VVVV CC '\\r'

    RRRR/VVVV are 16-bit hex, CC the low byte of the sum of the characters
    before it.  This peer only stores what is written and answers reads from
    `read_values` (default 0); what the module does with the registers is not
    modelled.  Seen: 0x08/0x09 and 0x18/0x19 carry frequencies, 0x25 the
    transmit level."""

    def __init__(self, port, now=lambda: 0.0):
        self.port, self.now = port, now
        self.regs = {}                  # register -> last value written
        self.writes = []                # (time, register, value)
        self.read_values = {}
        self.reads = []
        self.bad = 0
        self._line = bytearray()
        self._due = []                  # (time, reply) not yet sent
        port.on_tx = self._byte

    @staticmethod
    def _sum(text):
        return b"%02X" % (sum(text) & 0xFF)

    REPLY_DELAY = 0.0005        # MAIN only listens once its transmit interrupt has seen the frame out

    def _reply(self, data):
        self._due.append((self.now() + self.REPLY_DELAY, data))

    def tick(self, now):
        while self._due and self._due[0][0] <= now:
            self.port.feed(self._due.pop(0)[1])

    def _byte(self, b):
        if b != 0x0D:
            self._line.append(b)
            if len(self._line) > 16:
                del self._line[:]
            return
        line, self._line = bytes(self._line), bytearray()
        try:
            if len(line) == 11 and line[:1] == b"w" and self._sum(line[:9]) == line[9:11]:
                reg, value = int(line[1:5], 16), int(line[5:9], 16)
                self.regs[reg] = value
                self.writes.append((self.now(), reg, value))
                self._reply(b"\x06")
                return
            if len(line) == 7 and line[:1] == b"r" and self._sum(line[:5]) == line[5:7]:
                reg = int(line[1:5], 16)
                self.reads.append((self.now(), reg))
                reply = b"r%04X" % (self.read_values.get(reg, 0) & 0xFFFF)
                self._reply(reply + self._sum(reply) + b"\r")
                return
        except ValueError:
            pass
        self.bad += 1


def detector(watts, class_watts):
    """Coupler detector output as a fraction of the A/D's full scale (assumed law)."""
    return math.sqrt(max(0.0, watts) / (1.5 * class_watts))


def align(nvram, class_watts=100.0, force=False):
    """Stand in for the factory's transmit alignment: fill blank per-band power
    tables in MAIN's settings memory for this model.  Returns True if anything
    was written."""
    wrote = False
    scale = class_watts / 100.0
    for band in range(HF_BANDS):
        base, fwd = EE_POWER + 15 * band, EE_FWD + 5 * band
        if not force and any(nvram[a] != 0xFF for a in list(range(base, base + 15)) + list(range(fwd, fwd + 5))):
            continue
        for j, watts in enumerate(ALIGN_WATTS):
            d = detector(watts * scale, class_watts)
            nvram[base + 3 * j] = round(255 * d)                                 # ALC reference D/A
            nvram[base + 3 * j + 1] = ALIGN_METER[j]
            nvram[base + 3 * j + 2] = min(255, round(256 * TxChain.level_for(watts * scale, class_watts)))
            nvram[fwd + j] = round(255 * d)                                      # forward reading at that power
        wrote = True
    for group in range(3):                                                        # SWR meter points 1.5/2/3, reflected gain
        a = EE_SWR + 4 * group
        if force or all(nvram[a + i] == 0xFF for i in range(4)):
            nvram[a:a + 4] = bytes((0x41, 0x5F, 0x82, 0x80))
            wrote = True
    return wrote


class TxChain:
    """Exciter -> PA -> ALC -> load -> detectors.  `step(now)` is called often
    (every simulation service tick) and writes MAIN's analog inputs."""

    LINEAR_HEADROOM = 1.6       # uncompressed output at full exciter level, x class power
    SATURATION = 1.3            # PA saturated output, x class power
    KNEE = 3.0                  # sharpness of the compression curve (Rapp)
    OVERDRIVE = 1.25            # the alignment sets the exciter this far (power) above each target, so the ALC just acts
    ALC_ATTACK, ALC_RELEASE = 0.0005, 0.5       # seconds
    DETECTOR_HOLD = 0.05        # decay of the forward/reflected meter voltages, seconds
    # DSP baseband amplitude taken as full exciter drive.  Chosen, not known: the
    # DSP firmware is linear up to 32-bit clipping with the settings MAIN sends, so
    # the level only depends on the microphone; this is what the default 3 % test
    # tone (--mic) produces.
    TX_IF_FULL = 6.4e7
    STEP = 0.00025              # model time step, seconds
    SUPPLY, IDLE_AMPS, FULL_SCALE_AMPS, EFFICIENCY = 13.8, 2.0, 30.0, 0.5

    def __init__(self, radio):
        self.radio = radio
        self.class_watts = 100.0
        self.sdr_level = None       # None: take register 0x25 from radio.sdr when it has one
        self._strobe_seen = 0
        self.alc_dac = 255          # D/A channel 2 as last written by MAIN
        self.gain = 1.0             # ALC gain (1 = no reduction)
        self.t = None
        self.watts = self.reflected = self.peak_watts = 0.0
        self._vf = self._vr = 0.0
        self._tx_seen = 0
        self.trace = []             # (time, forward W, ALC gain) while `tracing`
        self.tracing = False

    @classmethod
    def pa(cls, level, class_watts):
        """Forward power for an exciter level 0..1 (amplitude): linear gain into a soft limit."""
        lin = cls.LINEAR_HEADROOM * class_watts * level * level
        sat = cls.SATURATION * class_watts
        return lin / (1.0 + (lin / sat) ** cls.KNEE) ** (1.0 / cls.KNEE)

    @classmethod
    def level_for(cls, watts, class_watts):
        """Exciter level the alignment stores for a target power (OVERDRIVE above it, by bisection)."""
        want, lo, hi = min(watts * cls.OVERDRIVE, 0.99 * cls.SATURATION * class_watts), 0.0, 1.0
        for _ in range(30):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if cls.pa(mid, class_watts) < want else (lo, mid)
        return hi

    # ---- what MAIN and the DSP are doing ----------------------------------
    def _controls(self):
        hist = self.radio.main.panel.history
        for _, strobe, bits in hist[self._strobe_seen:]:
            if strobe == 3 and len(bits) == 14:
                if sum(b << i for i, b in enumerate(bits[:6])) == 2:
                    self.alc_dac = sum(b << i for i, b in enumerate(bits[6:]))
        self._strobe_seen = len(hist)
        level = self.sdr_level
        if level is None:
            sdr = getattr(self.radio, "sdr", None)
            reg = sdr.regs.get(0x25) if sdr else None
            level = 1.0 if reg is None else min(1.0, reg / 4096.0)
        return level, self.alc_dac / 255.0

    def _drive(self):
        """Envelope (0..1) the exciter is driven with."""
        r = self.radio
        module = getattr(getattr(r, "sdr", None), "exciter_envelope", None)
        if module:                                  # the SDR module model has the modulator (sdrmodule.py)
            return module()
        ssb = r.main_slow.regs.get(0x31, 1) in (0, 1)
        if not r.dsp:
            return r.tx_drive if ssb else 1.0       # no DSP firmware: the test-bench drive setting stands in for speech
        n = len(r.tx_if) // 4
        if not ssb:
            self._tx_seen = n
            return 1.0
        if n - self._tx_seen < self.BLOCK or n < self.WINDOW:
            return self._last_drive
        self._tx_seen = n
        # Envelope of the single-sideband signal this audio becomes: magnitude of
        # its analytic signal (Hilbert transform by FFT over the last 4 ms), read
        # one block back from the end, where the transform's edge error is gone.
        v = np.frombuffer(bytes(r.tx_if[4 * (n - self.WINDOW):4 * n]), dtype="<i4").astype(float)
        spec = np.fft.fft(v * self._taper)
        spec[1:self.WINDOW // 2] *= 2.0
        spec[self.WINDOW // 2 + 1:] = 0.0
        env = np.abs(np.fft.ifft(spec))[-2 * self.BLOCK:-self.BLOCK]
        self._last_drive = min(self.MAX_DRIVE, float(env.mean()) / self.TX_IF_FULL)
        return self._last_drive

    WINDOW, BLOCK = 288, 18             # samples at 72 kHz: 4 ms and 0.25 ms
    MAX_DRIVE = 4.0                     # the exciter clips 12 dB above full drive (assumed)
    _taper = np.concatenate([np.hanning(72)[:36], np.ones(288 - 72), np.hanning(72)[36:]])
    _last_drive = 0.0

    # ---- the model ----------------------------------------------------------
    def step(self, now):
        r = self.radio
        if self.t is None or now - self.t > 0.1:
            self.t = now - self.STEP
        if now - self.t < self.STEP:
            return
        dt, self.t = now - self.t, now
        cw = self.class_watts
        if r.transmitting:
            level, ref = self._controls()
            a = level * self._drive()
            watts = self.pa(a * self.gain, cw)
            vf = detector(watts, cw)
            # ALC: pull the gain down quickly while the forward voltage is above the
            # reference, let it recover slowly otherwise.
            if vf > ref:
                target = self.gain * max(ref, 1e-3) / vf
                self.gain += (target - self.gain) * (1 - math.exp(-dt / self.ALC_ATTACK))
            else:
                self.gain += (1.0 - self.gain) * (1 - math.exp(-dt / self.ALC_RELEASE))
            if self.tracing:
                self.trace.append((now, watts, self.gain))
        else:
            watts, vf = 0.0, 0.0
            self.gain = 1.0
            self._tx_seen = len(r.tx_if) // 4 if r.dsp else 0
        rho = (r.swr - 1.0) / (r.swr + 1.0)
        self.watts, self.reflected = watts, watts * rho * rho
        decay = math.exp(-dt / self.DETECTOR_HOLD)
        self._vf = max(vf, self._vf * decay)
        self._vr = max(vf * rho, self._vr * decay)
        self.peak_watts = self._vf ** 2 * 1.5 * cw
        amps = (self.IDLE_AMPS + watts / self.EFFICIENCY / self.SUPPLY) if r.transmitting else 0.0
        alc = min(1.0, -20 * math.log10(max(self.gain, 1e-3)) / 20.0)      # 20 dB of reduction = full scale (assumed)
        a = r.main.analog
        for key, v in (((0, 1), self._vf), ((0, 0), self._vr), ((0, 2), amps / self.FULL_SCALE_AMPS),
                       ((1, 2), 0.72), ((3, 1), alc)):
            a[key] = int(max(0.0, min(1.0, v)) * 0x3FF) << 6
