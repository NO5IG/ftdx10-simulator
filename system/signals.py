"""Play a complex-baseband (IQ) recording to the radio as if it were on the antenna.

The SDR front end is not emulated (see IfSource and RfScopeSource in cosim.py);
this module is another stand-in for it, fed from a file instead of synthetic
carriers.  Given a recording, the frequency its centre was tuned to and a
reference level, it produces

  * for the DSP: the 72 kHz real IF stream, with the part of the recording
    around the radio's tuned frequency placed on the 24 kHz IF centre
    (`IqRecording.if_block`);
  * for the display: band-scope lines of the recording around the tuned
    frequency at the scope's span (`IqRecording.scope_dbu`);
  * for the behavioural DSP stub: the power inside the passband
    (`IqRecording.band_dbu`).

`IqPlayer` ties a recording to a `Radio`: it re-reads the tuned frequency, mode,
front-end gain and scope span as the simulation runs.  The file loops.

Level convention: a carrier of full-scale amplitude in the file (|I + jQ| = 1.0
for float files, the largest integer for integer files) is `level_dbu` at the
antenna jack (0 dBu = 0.5 uV, 36 dBu = S9, as elsewhere in the co-simulation).

Files: WAV with two channels (I left, Q right; 8/16/24/32-bit integer or 32/64-bit
float, any rate), or raw interleaved I/Q by extension: .cf32/.fc32/.cfile
(float32), .cs16/.sc16 (int16), .cs8 (int8), .cu8 (unsigned 8-bit, as rtl_sdr
writes); raw files need the sample rate given.
"""
import os
import struct

import numpy as np

IF_RATE = 72000             # the DSP's IF sample rate
IF_CENTRE = 24000.0         # centre of the DSP's receive passband in that stream
DEFAULT_LEVEL_DBU = 76.0    # full scale in the file = S9 + 40 dB


# ---- files ------------------------------------------------------------------
RAW_TYPES = {".cf32": ("<f4", 1.0, 0.0), ".fc32": ("<f4", 1.0, 0.0), ".cfile": ("<f4", 1.0, 0.0),
             ".cs16": ("<i2", 1 / 32768.0, 0.0), ".sc16": ("<i2", 1 / 32768.0, 0.0),
             ".cs8": ("i1", 1 / 128.0, 0.0), ".cu8": ("u1", 1 / 128.0, -127.5 / 128.0)}


def _wav_layout(path):
    """Find the format and the sample data of a RIFF/WAVE file (the standard
    library's wave module does not read float or WAVE_FORMAT_EXTENSIBLE files)."""
    with open(path, "rb") as f:
        head = f.read(12)
        if head[:4] not in (b"RIFF", b"RF64") or head[8:12] != b"WAVE":
            raise ValueError(f"{path}: not a WAV file")
        fmt = data = None
        size = os.path.getsize(path)
        while f.tell() + 8 <= size:
            tag, n = struct.unpack("<4sI", f.read(8))
            if tag == b"fmt ":
                fmt = f.read(n)
            elif tag == b"data":
                data = (f.tell(), min(n, size - f.tell()))      # a streamed file may claim more than it has
                break
            else:
                f.seek(n, 1)
            if n & 1 and tag != b"data":
                f.seek(1, 1)
    if fmt is None or data is None:
        raise ValueError(f"{path}: no fmt or data chunk")
    code, channels, rate, _, align, bits = struct.unpack("<HHIIHH", fmt[:16])
    if code == 0xFFFE and len(fmt) >= 26:                        # extensible: the real code starts the GUID
        code = struct.unpack("<H", fmt[24:26])[0]
    if channels != 2:
        raise ValueError(f"{path}: an IQ recording needs 2 channels (I, Q), this file has {channels}")
    return code, rate, align, bits, data


def load_iq(path, rate=None):
    """Open an IQ file.  Returns (frames, scale, offset, rate): `frames` is an
    (N, 2) array in the file's own sample type (memory-mapped where possible)
    and I + jQ = frames * scale + offset."""
    ext = os.path.splitext(path)[1].lower()
    if ext in RAW_TYPES:
        if not rate:
            raise ValueError(f"{path}: a raw IQ file needs its sample rate (--iq-rate)")
        dtype, scale, offset = RAW_TYPES[ext]
        n = os.path.getsize(path) // (2 * np.dtype(dtype).itemsize)
        return np.memmap(path, dtype=dtype, mode="r", shape=(n, 2)), scale, offset, float(rate)
    code, wav_rate, align, bits, (start, length) = _wav_layout(path)
    n = length // align
    if code == 3 and bits in (32, 64):
        dtype, scale, offset = f"<f{bits // 8}", 1.0, 0.0
    elif code == 1 and bits in (16, 32):
        dtype, scale, offset = f"<i{bits // 8}", 2.0 ** (1 - bits), 0.0
    elif code == 1 and bits == 8:
        dtype, scale, offset = "u1", 1 / 128.0, -1.0
    elif code == 1 and bits == 24:
        raw = np.fromfile(path, dtype="u1", count=n * 6, offset=start).reshape(n, 2, 3).astype(np.int32)
        frames = (raw[..., 0] | raw[..., 1] << 8 | raw[..., 2] << 16) << 8 >> 8      # sign-extend
        return frames, 2.0 ** -23, 0.0, float(rate or wav_rate)
    else:
        raise ValueError(f"{path}: unsupported WAV sample format (code {code}, {bits} bits)")
    frames = np.memmap(path, dtype=dtype, mode="r", offset=start, shape=(n, 2))
    return frames, scale, offset, float(rate or wav_rate)


def write_iq_wav(path, iq, rate, bits=16):
    """Write complex samples (full scale 1.0) as a two-channel WAV: 16-bit PCM or 32-bit float."""
    iq = np.asarray(iq)
    pairs = np.empty((len(iq), 2), dtype=np.float32)
    pairs[:, 0], pairs[:, 1] = iq.real, iq.imag
    if bits == 16:
        body, code = np.clip(np.round(pairs * 32767.0), -32768, 32767).astype("<i2").tobytes(), 1
    else:
        body, code, bits = pairs.astype("<f4").tobytes(), 3, 32
    fmt = struct.pack("<HHIIHH", code, 2, int(rate), int(rate) * bits // 4, bits // 4, bits)
    with open(path, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVEfmt " + struct.pack("<I", 16) + fmt
                + b"data" + struct.pack("<I", len(body)) + body)


# ---- filters ----------------------------------------------------------------
def _lowpass(t, cutoff, half_length):
    """Windowed-sinc low-pass impulse response sampled at times t (seconds):
    cutoff in Hz (the -6 dB point), Blackman window of +-half_length seconds."""
    x = np.clip(t / half_length, -1.0, 1.0)
    window = 0.42 + 0.5 * np.cos(np.pi * x) + 0.08 * np.cos(2 * np.pi * x)
    return np.sinc(2.0 * cutoff * t) * window


class IqRecording:
    """An IQ recording placed on the air: its centre at `center_hz`, full scale
    at `level_dbu`.  All access is by absolute sample position, wrapped around
    the end of the file, so the recording loops and nothing here keeps state."""

    PHASES = 4096               # fractional-delay steps of the resampling filter (nearest is used: images below -80 dB)

    def __init__(self, frames, rate, center_hz, level_dbu=DEFAULT_LEVEL_DBU, scale=1.0, offset=0.0):
        if len(frames) < 16:
            raise ValueError("IQ recording is empty")
        self.frames, self.rate = frames, float(rate)
        self.center_hz, self.level_dbu = float(center_hz), float(level_dbu)
        self.scale, self.offset = scale, offset
        self.n = len(frames)
        # Two stages take the recording to the IF rate.  Stage A (only for fast
        # recordings) is a FIR decimator by a whole number to 96-192 kHz; stage
        # B is a polyphase windowed-sinc interpolator to exactly 72 kHz for any
        # rate ratio.  The band kept is +-9 kHz around the tuned centre, gone by
        # +-15 kHz: the real IF stream holds 0-36 kHz, so anything further than
        # 12 kHz from its 24 kHz centre would fold back towards the passband.
        self.decim = max(1, int(self.rate // 96000))
        self.mid_rate = fi = self.rate / self.decim
        if self.decim > 1:
            stop = fi - 15000.0                                  # what would alias into +-15 kHz
            half = int(np.ceil(2.75 * self.rate / (stop - 15000.0)))
            h = _lowpass(np.arange(-half, half + 1) / self.rate, 0.5 * fi, (half + 1) / self.rate)
            self.fir_a = (h / h.sum()).astype(np.complex64)
        else:
            self.fir_a = None
        cutoff = 0.5 * min(fi, 24000.0)
        self.half_b = k = int(np.ceil(2.75 * fi / (cutoff / 2)))
        j = np.arange(-k + 1, k + 1)[None, :] - (np.arange(self.PHASES) / self.PHASES)[:, None]
        table = _lowpass(j / fi, cutoff, k / fi)
        self.fir_b = (table / table.sum(axis=1, keepdims=True)).astype(np.float32)

    @classmethod
    def open(cls, path, center_hz, rate=None, level_dbu=DEFAULT_LEVEL_DBU):
        frames, scale, offset, rate = load_iq(path, rate)
        rec = cls(frames, rate, center_hz, level_dbu, scale, offset)
        rec.path = path
        return rec

    @property
    def seconds(self):
        return self.n / self.rate

    def take(self, start, count):
        """`count` complex samples from absolute position `start`, looping."""
        s = int(start) % self.n
        if s + count <= self.n:
            f = np.asarray(self.frames[s:s + count])
        else:
            f = self.frames[np.arange(s, s + count) % self.n]
        out = np.empty(count, dtype=np.complex64)
        out.real = f[:, 0]
        out.imag = f[:, 1]
        out *= self.scale
        if self.offset:
            out += self.offset * (1 + 1j)
        return out

    def baseband(self, n0, count, f_hz, out_rate=IF_RATE):
        """`count` complex samples at `out_rate`, starting at output sample n0,
        of the recording shifted so that absolute frequency f_hz is at 0 Hz and
        low-passed (see __init__).  Unity gain."""
        fi, d, k = self.mid_rate, self.decim, self.half_b
        pos = (n0 + np.arange(count)) * (fi / out_rate)          # position in stage-A output samples
        i0 = np.floor(pos).astype(np.int64)
        phase = ((pos - i0) * self.PHASES).astype(np.int64)
        lo, hi = int(i0[0]) - k + 1, int(i0[-1]) + k             # stage-A samples needed: lo..hi
        half_a = (len(self.fir_a) - 1) // 2 if d > 1 else 0
        m0 = lo * d - half_a
        m = m0 + np.arange((hi - lo) * d + 2 * half_a + 1)
        x = self.take(m0, len(m))
        turns = (f_hz - self.center_hz) / self.rate * m
        x *= np.exp(-2j * np.pi * (turns - np.floor(turns))).astype(np.complex64)
        if d > 1:
            x = np.lib.stride_tricks.sliding_window_view(x, len(self.fir_a))[::d] @ self.fir_a
        idx = (i0 - lo - k + 1)[:, None] + np.arange(2 * k)[None, :]
        return np.einsum("ij,ij->i", x[idx], self.fir_b[phase])

    def if_block(self, n0, count, f_centre_hz, amplitude):
        """The DSP's IF stream for output samples n0..n0+count: real, 72 kHz,
        with absolute frequency f_centre_hz on the 24 kHz IF centre and a
        full-scale carrier at `amplitude`."""
        c = self.baseband(n0, count, f_centre_hz)
        turns = (n0 + np.arange(count)) * (IF_CENTRE / IF_RATE)
        return amplitude * (c * np.exp(2j * np.pi * (turns - np.floor(turns)))).real

    def _spectrum(self, t, nfft):
        """Amplitude spectrum (full-scale carrier = 1.0, Hann window) of nfft
        samples at playback time t, lowest frequency first."""
        w = np.hanning(nfft).astype(np.float32)
        x = self.take(int(t * self.rate), nfft) * w
        return np.abs(np.fft.fftshift(np.fft.fft(x))) / w.sum()

    def scope_dbu(self, t, f_centre_hz, span_hz, bins=850):
        """One band-scope line: the level in dBu of the strongest component in
        each of `bins` equal slices of span_hz around f_centre_hz; -inf where
        the recording has no data."""
        want = self.rate * bins / span_hz                        # FFT size with one bin per scope bin
        nfft = int(min(max(1024, 2 ** int(np.ceil(np.log2(want)))), 1 << 16, 2 ** int(np.log2(self.n))))
        amp = self._spectrum(t, nfft)
        f_edges = f_centre_hz - self.center_hz + (np.arange(bins + 1) - bins / 2) * (span_hz / bins)
        e = np.round(f_edges / self.rate * nfft).astype(np.int64) + nfft // 2
        inside = (e[:-1] >= 0) & (e[:-1] < nfft)
        peak = np.maximum.reduceat(amp, np.clip(e[:-1], 0, nfft - 1))
        # reduceat runs each slice to the next index; the last one must stop at its own edge
        last = int(np.clip(e[-2], 0, nfft - 1))
        peak[-1] = amp[last:max(last + 1, min(int(e[-1]), nfft))].max()
        with np.errstate(divide="ignore"):
            dbu = 20 * np.log10(peak) + self.level_dbu
        return np.where(inside, dbu, -np.inf)

    def band_dbu(self, t, f_hz, half_width_hz):
        """Power within +-half_width_hz of absolute frequency f_hz, as the dBu
        level of a carrier of the same power."""
        nfft = int(min(max(1024, 2 ** int(np.ceil(np.log2(self.rate / 50.0)))), 2 ** int(np.log2(self.n))))
        amp = self._spectrum(t, nfft)
        lo = int(np.floor((f_hz - half_width_hz - self.center_hz) / self.rate * nfft)) + nfft // 2
        hi = int(np.ceil((f_hz + half_width_hz - self.center_hz) / self.rate * nfft)) + nfft // 2
        part = amp[max(lo, 0):max(min(hi + 1, nfft), 0)]
        power = float(np.sum(part * part)) / 1.5                 # 1.5: noise bandwidth of the Hann window, in bins
        return 10 * np.log10(power) + self.level_dbu if power > 0 else -200.0


class IqPlayer:
    """Feeds a Radio from an IqRecording.  `Radio.play_iq()` installs one as
    the IF source's `extra` input and the scope source's `overlay`."""

    CHUNK = 3600                # IF samples prepared at a time: 50 ms, the delay before a retune is heard

    def __init__(self, radio, recording):
        self.radio, self.rec = radio, recording
        self.module = radio.sdr if getattr(radio, "sdr_model", None) == "module" else None
        self._buf, self._buf_n0 = np.zeros(0), 0
        self._silent = np.zeros(self.CHUNK)
        self._t = 0.0

    def tuned(self):
        """(mode register, frequency at the centre of the IF passband).  With
        the SDR module model the frequency is the one MAIN programmed into it
        (None before it has); with the older stand-ins it is worked out from
        MAIN's RAM."""
        from cosim import IfSource                               # deferred: cosim imports this module
        r = self.radio
        mode = r.main_slow.regs.get(0x31, 1)
        if self.module:
            return mode, self.module.rx_centre_hz
        return mode, r.vfo_hz + IF_CENTRE - IfSource.dial_if(mode)

    def scope_window(self):
        """(centre frequency, span) of the band scope."""
        if self.module:
            return self.module.scope_centre_hz, self.module.span_hz
        return self.radio.vfo_hz, self.radio.span_hz

    def if_samples(self, n0, count):
        """IF samples n0..n0+count for IfSource (called block by block, in order)."""
        self._t = n0 / IF_RATE
        off = n0 - self._buf_n0
        if off < 0 or off + count > len(self._buf):
            r = self.radio
            n = max(self.CHUNK, count)
            centre = self.tuned()[1]
            if r.transmitting or centre is None:
                self._buf = self._silent if n == self.CHUNK else np.zeros(n)
            else:
                amp = r.IF_REF * 10 ** ((self.rec.level_dbu + r.front_end_gain_db()) / 20)
                self._buf = self.rec.if_block(n0, n, centre, amp)
            self._buf_n0, off = n0, 0
        return self._buf[off:off + count]

    def playback_time(self, now):
        """The scope shows the moment the DSP is hearing, when there is a DSP."""
        return self._t if self.radio.dsp else now

    def scope_levels(self, now):
        """Scope drawing levels (the units RfScopeSource adds up) per bin."""
        r = self.radio
        centre, span = self.scope_window()
        if centre is None or not span:
            return np.zeros(r.rf.BINS)
        dbu = self.rec.scope_dbu(self.playback_time(now), centre, span, r.rf.BINS)
        return np.clip((dbu + 10) * 2.2, 0, 230)                 # the same law Radio._scene uses for carriers

    def band_dbu(self, now):
        """Level in the receiver's passband, for the behavioural DSP stub."""
        r = self.radio
        centre = self.tuned()[1]
        return -200.0 if centre is None else self.rec.band_dbu(self.playback_time(now), centre, r.passband_hz)
