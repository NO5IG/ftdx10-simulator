"""Behavioural model of the FTDX10's SDR module (RF front end + FPGA).

The module's own "firmware" is an FPGA bitstream (docs/sdr-module.md) and is not
executed.  This model stands where the module stands and is driven the way the
module is driven:

  * by the registers MAIN writes over SCI5 (it is the SCI5 peer, a subclass of
    txchain.SdrLink, and keeps that class's record of writes and reads);
  * by MAIN's transmit-enable and keyed-carrier pins (port H bits 1 and 2);
  * by the transmit audio the DSP sends on McBSP1;
  * by an "antenna": the station list `Radio.stations` and/or an IQ recording
    (`Radio.play_iq`, signals.py).

and it produces what the module produces: the 72 kHz IF stream for the DSP
(through cosim.IfSource and signals.IqRecording, whose sample maths it reuses),
the band-scope frames for the display (through cosim.RfScopeSource), and a
transmitted signal, as a complex baseband centred on an RF frequency, whose
envelope drives the transmit chain (txchain.TxChain) and which can be recorded.

It never reads MAIN's RAM to tune.  `Radio.vfo_hz` (RAM) is read in one place
only, `_check`, which logs when the registers and the RAM disagree.

What is PROVED by the firmware, what is INFERRED and what is CHOSEN:

PROVED (MAIN V01-15; see docs/sdr-module.md for addresses)
  0x1E/0x1F  first local oscillator, Hz = (receive frequency + mode offset)
             +- 9 005 000
  0x20/0x21  9 005 000 (+ a term that was always 0)
  0x04 bit 5 set below 30 MHz, where the LO is above the signal
  0x18/0x19  band-scope centre, Hz;  0x22 scope span, kHz
  0x08/0x09  transmit frequency, Hz
  0x0A       0 CW, 1 AM, 2 FM, 3 LSB, 4 USB, 5 RTTY
  0x25       transmit level, 16 x an alignment byte
  the DSP's transmit output is audio-frequency baseband in SSB, AM and FM and
  silence in CW (measured by running it)
INFERRED
  the frequency at the centre of the DSP's 24 kHz passband is LO - 0x20/21
  below 30 MHz and LO + 0x20/21 above; the modulator is in the module and
  0x0A selects it; MAIN's transmit-enable and keyed-carrier pins reach it
CHOSEN (nothing pins these down; none is a measurement)
  32-bit frequency registers take effect when the low word is written;
  with no frequency programmed the receiver hears nothing and no scope frames
  are sent; every filter shape (HILBERT_TAPS), the keying ramp (KEY_RAMP), the
  FM deviation scale (FM_FULL, FM_DEVIATION), AM depth, TX_SCOPE_DBU, the
  version answered for register 0, scope frames only while there is something
  to show (a real module streams all the time; this saves simulation time),
  the scope drawing law (RfScopeSource's), and that the attenuator and preamp
  act on the receiver but not on the scope picture (as before this model).
NOT MODELLED
  roofing filters and the narrow flag (0x03/0x04 bit 8), the receive-enable
  bit (0x04 bit 10: decoded as `rx_enabled`, not acted on), scope resolution
  (0x23) and reference level (0x27), registers 0x0B-0x0F, 0x12-0x15, 0x2B,
  0x36, 0x3C, RTTY shift keying (a plain carrier is sent), images and spurs.
"""
import sys

import numpy as np

import txchain

IF_RATE = 72000
IF_CENTRE = 24000.0
MODE_CW, MODE_AM, MODE_FM, MODE_LSB, MODE_USB, MODE_RTTY = 0, 1, 2, 3, 4, 5
MODE_NAMES = {0: "CW", 1: "AM", 2: "FM", 3: "LSB", 4: "USB", 5: "RTTY"}


def _hilbert_taps(n):
    """Complex FIR that turns real samples into their analytic signal: a
    low-pass of half the Nyquist band (Blackman window) moved up by a quarter of
    the sample rate, so it passes 0..fs/2 and stops -fs/2..0.  Gain 2 (a tone
    A cos(wt) comes out as A exp(jwt)).  With n = 1023 at 72 kHz the response is
    -6 dB at 0 Hz and the stop band (below about -75 dB) starts 200 Hz down."""
    k = np.arange(n) - (n - 1) / 2
    return (np.sinc(0.5 * k) * 0.5 * np.blackman(n) * 2.0) * np.exp(0.5j * np.pi * k)


class SdrModule(txchain.SdrLink):
    HILBERT_TAPS = 1023         # chosen; delays SSB by 511 samples (7.1 ms)
    KEY_RAMP = 0.003            # CW rise and fall time, raised cosine (chosen)
    FM_FULL = 2.0 ** 28         # DSP sample value taken as full deviation (chosen)
    FM_DEVIATION = 5000.0       # Hz at FM_FULL (chosen)
    AM_DEPTH = 1.0              # modulation depth at txchain.TxChain.TX_IF_FULL (chosen)
    TX_SCOPE_DBU = 90.0         # how strong a full-level transmission is drawn on the scope (chosen)
    VERSION = 0x0100            # answer to a read of register 0: the update file's version (chosen)
    SCENE_PERIOD = 0.05         # how often the antenna scene is re-evaluated, seconds
    RING = 4096                 # transmitted samples kept for the scope
    DRIVE_QUEUE = 144           # drive samples kept for the transmit chain (2 ms)
    CHECK_SETTLE = 0.5          # a RAM/register disagreement is reported after it has lasted this long

    def __init__(self, radio, port, now=lambda: 0.0):
        super().__init__(port, now)
        self.radio = radio
        self.read_values[0] = self.VERSION
        self.freq = {}                      # high-word register -> 32-bit value, latched on the low word
        self._seen = 0
        self._next = 0.0
        self.scope_always = False           # True: send scope frames even with nothing on the antenna
        # transmit
        self._taps = _hilbert_taps(self.HILBERT_TAPS)
        self._hist = np.zeros(self.HILBERT_TAPS - 1)
        self._phase = 0.0                   # FM modulator phase, turns
        self._key = 0.0                     # CW envelope position 0..1
        self._envelope = 0.0                # |exciter drive| last handed to the transmit chain
        self._drive = np.zeros(0)           # drive samples the transmit chain has not looked at yet
        self._ring = np.zeros(self.RING, dtype=np.complex64)
        self._ring_n = 0                    # transmitted samples so far
        self._was_tx = False
        self._stub_t = None
        self.tx_record = False              # keep the transmitted signal for save_tx_iq
        self.tx_iq_centre = None            # RF frequency at 0 Hz of the recording (default: first transmit frequency)
        self._tx_chunks = []
        self._tx_count = 0                  # samples recorded
        self.tx_marks = []                  # (recorded sample index, time, transmit Hz, mode) at each key-down
        # consistency log
        self.notes = []                     # (time, text)
        self.on_note = lambda t, text: print(f"[{t:7.2f}] SDR: {text}", file=sys.stderr)
        self._diff = [None, 0.0, None]      # current disagreement, since when, last one reported

    # ---- registers ----------------------------------------------------------
    def _byte(self, b):
        super()._byte(b)
        for _, reg, value in self.writes[self._seen:]:
            if reg in (0x09, 0x19, 0x1F, 0x21) and reg - 1 in self.regs:
                self.freq[reg - 1] = self.regs[reg - 1] << 16 | value
        self._seen = len(self.writes)

    @property
    def hf(self):
        """Register 0x04 bit 5: below 30 MHz, first LO above the signal."""
        return bool(self.regs.get(0x04, 0x20) & 0x20)

    @property
    def rx_enabled(self):
        """Register 0x04 bit 10 (inferred meaning; the model does not act on it)."""
        return bool(self.regs.get(0x04, 0) & 0x400)

    @property
    def rx_centre_hz(self):
        """RF frequency that lands on the centre of the DSP's IF passband, or
        None until MAIN has programmed both oscillators."""
        lo, second = self.freq.get(0x1E), self.freq.get(0x20)
        if lo is None or second is None:
            return None
        return lo - second if self.hf else lo + second

    @property
    def scope_centre_hz(self):
        return self.freq.get(0x18)

    @property
    def span_hz(self):
        khz = self.regs.get(0x22)
        return khz * 1000 if khz else None

    @property
    def tx_hz(self):
        return self.freq.get(0x08)

    @property
    def tx_mode(self):
        return self.regs.get(0x0A, 0) & 0xFF

    @property
    def tx_level(self):
        """Exciter level 0..1 from register 0x25 (the scale is txchain's)."""
        reg = self.regs.get(0x25)
        return 1.0 if reg is None else min(1.0, reg / 4096.0)

    # ---- receive and scope ----------------------------------------------------
    def service(self, now):
        """Called from the co-simulation loop: re-evaluate what the antenna
        puts into the receiver and onto the scope, and send scope frames."""
        r = self.radio
        tx = r.transmitting
        if not r.dsp:
            if tx:
                self._stub_transmit(now)
            else:
                self._idle()
        if now >= self._next:
            self._next = now + self.SCENE_PERIOD
            centre = self.rx_centre_hz
            gain = r.front_end_gain_db()
            listening = centre is not None and not tx
            best = None
            sigs = []
            if listening:
                for f, dbu, *mod in r.stations:
                    off = f - centre
                    if abs(off) <= r.passband_hz and (best is None or dbu > best):
                        best = dbu
                    f_if = IF_CENTRE + off
                    if 0 < f_if < IF_RATE / 2:
                        sigs.append([f_if, r.IF_REF * 10 ** ((dbu + gain) / 20), mod[0] if mod else None])
                if r.iq and not r.dsp:
                    best = max(r.iq.band_dbu(now), -100 if best is None else best)
            if r.dsp:
                r.if_source.signals = sigs
            r.set_signal_dbu(-100 if best is None else best + gain)     # only the DSP stub uses it
            r.rf.overlay = self.scope_levels
            self._check(now)
        if self.scope_centre_hz is not None and self.span_hz and (
                self.scope_always or tx or r.stations or r.iq or r.rf.signals):
            r.rf.tick(now)

    def scope_levels(self, now):
        """Drawing levels (the units RfScopeSource adds up) for the 850 bins
        around the programmed scope centre at the programmed span."""
        r = self.radio
        bins = r.rf.BINS
        centre, span = self.scope_centre_hz, self.span_hz
        out = np.zeros(bins)
        if centre is None or not span:
            return out
        if r.transmitting:
            return self._tx_scope(centre, span, bins)
        i = np.arange(bins)
        for f, dbu, *_ in r.stations:
            b = bins // 2 + (f - centre) / span * bins
            if 0 <= b < bins:
                level = max(0, min(230, int((dbu + 10) * 2.2)))         # the law of Radio._scene
                dx = (i - b) / 2.0
                out += np.where(np.abs(dx) < 4, (level * np.exp(-dx * dx)).astype(int), 0)
        if r.iq:
            out += r.iq.scope_levels(now)
        return out

    def _tx_scope(self, centre, span, bins):
        n = min(self._ring_n, self.RING)
        if n < 256 or self.tx_hz is None:
            return np.zeros(bins)
        x = np.roll(self._ring, -(self._ring_n % self.RING))[-n:] if self._ring_n >= self.RING else self._ring[:n]
        w = np.hanning(n)
        amp = np.abs(np.fft.fftshift(np.fft.fft(x * w))) / w.sum()
        edges = self.tx_hz - centre + (np.arange(bins + 1) - bins / 2) * (span / bins)
        e = np.round(edges / IF_RATE * n).astype(np.int64) + n // 2
        inside = (e[1:] > 0) & (e[:-1] < n)
        e = np.clip(e, 0, n - 1)
        peak = np.maximum.reduceat(amp, e[:-1])
        peak[-1] = amp[e[-2]:max(e[-2] + 1, e[-1])].max()
        with np.errstate(divide="ignore"):
            dbu = 20 * np.log10(peak) + self.TX_SCOPE_DBU
        return np.where(inside, np.clip((dbu + 10) * 2.2, 0, 230), 0)

    def _check(self, now):
        """Log when tuning from MAIN's RAM, as the stand-ins this model replaces
        did, would have differed from what MAIN programmed."""
        r = self.radio
        centre = self.rx_centre_hz
        if centre is None or r.transmitting:
            self._diff[0] = None
            return
        from cosim import IfSource                              # deferred: cosim imports this module
        ram = r.vfo_hz + IF_CENTRE - IfSource.dial_if(r.main_slow.regs.get(0x31, 1))
        diff = int(round(centre - ram))
        if diff != self._diff[0]:
            self._diff[0], self._diff[1] = diff, now
        elif now - self._diff[1] >= self.CHECK_SETTLE and diff != self._diff[2]:
            self._diff[2] = diff
            text = ("registers and MAIN's RAM agree again" if diff == 0 else
                    f"programmed receive centre {centre} Hz is {diff:+d} Hz from the one MAIN's RAM implies "
                    f"(VFO {r.vfo_hz}); following the registers")
            if diff or self.notes:
                self.notes.append((now, text))
                self.on_note(now, text)

    # ---- transmit ---------------------------------------------------------------
    def tx_baseband(self, data):
        """Sink for the DSP's McBSP1 output: 32-bit samples at 72 kHz."""
        r = self.radio
        r.tx_if.extend(data)
        if not r.transmitting:
            self._idle()
            return
        self._modulate(np.frombuffer(bytes(data), dtype="<i4").astype(float))

    def _idle(self):
        if self._was_tx:
            self._was_tx = False
            self._hist[:] = 0.0
            self._key = self._envelope = 0.0
            self._drive = np.zeros(0)
            self._stub_t = None

    def _stub_transmit(self, now):
        """Without the DSP firmware there is no audio: run the modulator on
        silence so that carriers (CW, AM, FM) still exist."""
        if self._stub_t is None:
            self._stub_t = now
        n = int((now - self._stub_t) * IF_RATE)
        if n >= 72:
            self._stub_t += n / IF_RATE
            self._modulate(np.zeros(min(n, IF_RATE // 10)))

    def _modulate(self, x):
        r = self.radio
        n = len(x)
        mode = self.tx_mode
        if not self._was_tx:
            self._was_tx = True
            self._ring_n = 0
            self._ring[:] = 0
            if self.tx_iq_centre is None:
                self.tx_iq_centre = self.tx_hz
            self.tx_marks.append((self._tx_count, self.now(), self.tx_hz, MODE_NAMES.get(mode, mode)))
        if mode in (MODE_LSB, MODE_USB):
            buf = np.concatenate([self._hist, x])
            self._hist = buf[-(self.HILBERT_TAPS - 1):]
            z = np.convolve(buf, self._taps, "valid") / txchain.TxChain.TX_IF_FULL
            if mode == MODE_LSB:
                z = np.conj(z)
            drive = np.abs(z)
        elif mode == MODE_AM:
            z = (1.0 + self.AM_DEPTH * np.clip(x / txchain.TxChain.TX_IF_FULL, -1.0, 1.0)).astype(complex)
            drive = np.ones(n)                                  # the chain is given the carrier, not the peaks
        elif mode == MODE_FM:
            turns = self._phase + np.cumsum(x) * (self.FM_DEVIATION / self.FM_FULL / IF_RATE)
            self._phase = float(turns[-1] % 1.0)
            z = np.exp(2j * np.pi * turns)
            drive = np.ones(n)
        elif mode == MODE_CW:
            step = 1.0 / (self.KEY_RAMP * IF_RATE)
            pos = self._key + np.arange(1, n + 1) * (step if r.keyed else -step)
            pos = np.clip(pos, 0.0, 1.0)
            self._key = float(pos[-1])
            drive = 0.5 - 0.5 * np.cos(np.pi * pos)
            z = drive.astype(complex)
        else:                                                   # RTTY: carrier (the shift keying is not modelled)
            z = np.ones(n, dtype=complex)
            drive = np.ones(n)
        self._drive = np.concatenate([self._drive, drive])[-self.DRIVE_QUEUE:]
        z = (z * self.tx_level).astype(np.complex64)
        k = self._ring_n % self.RING
        if n >= self.RING:
            self._ring[:] = z[-self.RING:]
        elif k + n <= self.RING:
            self._ring[k:k + n] = z
        else:
            self._ring[k:] = z[:self.RING - k]
            self._ring[:n - (self.RING - k)] = z[self.RING - k:]
        if self.tx_record and self.tx_hz is not None:
            turns = (self.tx_hz - self.tx_iq_centre) / IF_RATE * (self._tx_count + np.arange(n))
            self._tx_chunks.append((z * np.exp(2j * np.pi * (turns - np.floor(turns)))).astype(np.complex64))
            self._tx_count += n
        self._ring_n += n
        if self._ring_n > 2 * self.RING:                       # keep the write position, bound the counter
            self._ring_n = self.RING + self._ring_n % self.RING

    def exciter_envelope(self):
        """Drive (0..1 = full, more = overdriven) for txchain.TxChain: the
        magnitude of what the modulator is producing, before the level register."""
        r = self.radio
        if not r.transmitting:
            return 0.0
        mode = self.tx_mode
        if not r.dsp and mode in (MODE_LSB, MODE_USB):
            return r.tx_drive                   # no DSP firmware, so no audio: the test-bench drive setting stands in for speech
        # The chain steps every quarter millisecond: give it the mean of the next
        # 18 samples (as it took of the DSP's output before this model existed).
        if len(self._drive) >= 18:
            self._envelope = float(min(txchain.TxChain.MAX_DRIVE, self._drive[:18].mean()))
            self._drive = self._drive[18:]
        return self._envelope

    def tx_iq(self):
        """Everything transmitted while `tx_record` was set: complex samples at
        72 kHz centred on `tx_iq_centre`, amplitude 1.0 = full exciter level."""
        return np.concatenate(self._tx_chunks) if self._tx_chunks else np.zeros(0, dtype=np.complex64)

    def save_tx_iq(self, path):
        """Write tx_iq() as a two-channel 32-bit float WAV (I left, Q right),
        which `--iq FILE --iq-center HZ` plays back.  Returns (samples, centre Hz)."""
        import signals
        z = self.tx_iq()
        signals.write_iq_wav(path, z, IF_RATE, bits=32)
        return len(z), self.tx_iq_centre
