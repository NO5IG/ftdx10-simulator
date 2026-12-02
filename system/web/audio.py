"""Audio in and out of the simulated radio for the web page.

Receive: the DSP firmware hands its codec 32-bit stereo frames at 72 kHz.
`AudioBridge.attach()` taps that stream on the simulation thread, low-pass
filters and decimates the left channel to 24 kHz 16-bit mono and keeps the
result in a ring buffer addressed by an ever-increasing sample index, so a
client that polls with the index it has reached loses nothing between polls.

    GET  /audio/stream?since=N[&max=M]   raw 16-bit little-endian mono PCM from
                                         sample N (or from "now" without since);
                                         headers X-Audio-Start, X-Audio-Next,
                                         X-Audio-Rate, X-Audio-Epoch, X-Audio-Speed
    GET  /audio/status                   JSON: ring extent, radio speed, mic queue
    GET  /audio/tx.wav                   the last seconds of what the DSP sent the
                                         SDR module on transmit (72 kHz, 16 bit)

Microphone: `QueuedMic` replaces cosim.MicSource as the DSP's codec input.  It
still makes the test tones, and adds samples queued by

    POST /mic[?gain=G]    raw 16-bit little-endian mono PCM at 72 kHz, appended
    POST /mic?clear=1     drop what is queued

The radio only runs at a fraction of real time with the DSP firmware, so the
queue is played at the radio's own pace, and only while it is transmitting
(otherwise a clip would drain into a receiver that is not listening to it).

Nothing here exists with the DSP stub: there is no audio without the firmware.
"""
import io
import json
import os
import threading
import wave
from urllib.parse import parse_qs, urlsplit

import numpy as np

from cosim import IfSource, MicSource

IN_RATE = IfSource.RATE         # 72 kHz, the DSP's codec rate
DECIMATE = 3
OUT_RATE = IN_RATE // DECIMATE  # 24 kHz to the browser
RING_SECONDS = 180              # of radio time (about an hour of wall time at 0.05x)
MIC_MAX_SECONDS = 120
MIC_GAIN = 0.25                 # share of the codec's full scale a full-scale 16-bit sample gets
MIC_HOLDOFF = 0.15              # radio seconds after the transmitter keys before the clip starts


def _lowpass(taps=127, cutoff=10800.0, beta=8.0):
    """Kaiser-windowed sinc: flat to about 9.4 kHz, 80 dB down from 12.2 kHz,
    so nothing folds into the audio when every third sample is kept."""
    n = np.arange(taps) - (taps - 1) / 2
    h = np.sinc(2 * cutoff / IN_RATE * n) * np.kaiser(taps, beta)
    return h / h.sum()


class Downsampler:
    """Streaming 72 kHz -> 24 kHz: FIR low-pass, then keep every third sample.
    Filter state carries over between calls, so the output does not depend on
    how the input was cut into blocks."""

    def __init__(self):
        self.h = _lowpass()
        self.hist = np.zeros(len(self.h) - 1)
        self.rest = np.zeros(0)                 # input not yet making up a whole output sample

    def __call__(self, x):
        x = np.concatenate((self.rest, x))
        n = len(x) // DECIMATE * DECIMATE
        x, self.rest = x[:n], x[n:]
        if not n:
            return np.zeros(0)
        full = np.concatenate((self.hist, x))
        self.hist = full[-(len(self.h) - 1):]
        return np.convolve(full, self.h, "valid")[::DECIMATE]


class Ring:
    """The last `seconds` of 16-bit samples, addressed by absolute sample index."""

    def __init__(self, seconds=RING_SECONDS):
        self.buf = np.zeros(int(seconds * OUT_RATE), dtype="<i2")
        self.head = 0                           # index of the next sample to be written

    @property
    def oldest(self):
        return max(0, self.head - len(self.buf))

    def write(self, v):
        v = v[-len(self.buf):]
        size, pos = len(self.buf), self.head % len(self.buf)
        first = min(len(v), size - pos)
        self.buf[pos:pos + first] = v[:first]
        self.buf[:len(v) - first] = v[first:]
        self.head += len(v)

    def read(self, start, count):
        """(actual start, samples): from `start`, or from the oldest sample kept."""
        start = min(max(start, self.oldest), self.head)
        count = max(0, min(count, self.head - start))
        size, pos = len(self.buf), start % len(self.buf)
        first = min(count, size - pos)
        return start, np.concatenate((self.buf[pos:pos + first], self.buf[:count - first]))


class QueuedMic(MicSource):
    """cosim.MicSource plus a queue of recorded samples (16-bit, 72 kHz).

    `gate()` says whether the queue may be played now; while it may not, or
    when the queue is empty, the input is the tones (if any) and the same
    faint noise as before."""

    def __init__(self, gate=lambda: True):
        super().__init__()
        self.gate = gate
        self.lock = threading.Lock()
        self.clips = []                 # int16 arrays; the first is partly played
        self.pos = 0                    # samples of clips[0] already played
        self.queued = 0                 # samples left to play
        self.played = 0                 # samples played since start
        self.gain = MIC_GAIN

    def push(self, pcm, gain=None):
        """Append 16-bit little-endian samples; returns the samples now queued."""
        v = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2")
        with self.lock:
            if gain is not None:
                self.gain = max(0.0, min(1.0, gain))
            v = v[:max(0, MIC_MAX_SECONDS * IN_RATE - self.queued)]
            if len(v):
                self.clips.append(v)
                self.queued += len(v)
            return self.queued

    def clear(self):
        with self.lock:
            self.clips, self.pos, self.queued = [], 0, 0

    def _take(self, frames):
        out = np.zeros(frames)
        with self.lock:
            done = 0
            while done < frames and self.clips:
                clip = self.clips[0]
                n = min(frames - done, len(clip) - self.pos)
                out[done:done + n] = clip[self.pos:self.pos + n]
                done += n
                self.pos += n
                if self.pos >= len(clip):
                    self.clips.pop(0)
                    self.pos = 0
            self.queued -= done
            self.played += done
            return out * (65536.0 * self.gain)

    def __call__(self, words):
        frames = words // 2
        t = (self.n + np.arange(frames)) / IN_RATE
        self.n += frames
        v = self._rng.normal(0.0, 64.0, frames)
        for f, a in self.tones:
            v += a * np.cos(2 * np.pi * f * t)
        if self.queued and self.gate():
            v += self._take(frames)
        return np.repeat(np.clip(v, -2**31 + 1, 2**31 - 1), 2).astype("<i4").tobytes()


class AudioBridge:
    """Owned by the server's Sim; outlives radio restarts (indices keep counting)."""

    BATCH = 8 * 720                 # bytes of codec output gathered before filtering (10 ms)

    def __init__(self):
        self.lock = threading.Lock()
        self.ring = Ring()
        self.epoch = int.from_bytes(os.urandom(4), "little")    # tells a client the server restarted
        self.radio = None
        self.mic = QueuedMic(self._mic_gate)
        self._down = Downsampler()
        self._raw = bytearray()
        self._tx_since = None

    # ---- simulation thread ------------------------------------------------
    def attach(self, radio):
        """Tap a newly built radio: its codec output and its microphone input."""
        self.radio = radio
        self._raw = bytearray()
        self._down = Downsampler()
        self._tx_since = None
        if not radio.dsp:
            return
        keep = radio.audio.extend           # cosim's own record, which /audio.wav uses

        def sink(data):
            keep(data)
            self._raw += data
            if len(self._raw) >= self.BATCH:
                self._flush()
        radio.dsp.mcasp.sink = sink
        self.mic.tones = radio.mic.tones
        radio.mic = self.mic
        radio.dsp.mcasp.source = self.mic

    def _flush(self):
        n = len(self._raw) // 8
        left = np.frombuffer(bytes(self._raw[:8 * n]), dtype="<i4")[0::2]
        del self._raw[:8 * n]
        out = np.rint(self._down(left / 65536.0)).clip(-32768, 32767).astype("<i2")
        with self.lock:
            self.ring.write(out)

    def _mic_gate(self):
        """Play the queue only once the transmitter has been keyed for a moment
        (the DSP mutes its transmit audio during the changeover)."""
        r = self.radio
        if not r or not r.transmitting:
            self._tx_since = None
            return False
        now = r.dsp.now
        if self._tx_since is None:
            self._tx_since = now
        return now - self._tx_since >= MIC_HOLDOFF

    # ---- HTTP threads -----------------------------------------------------
    def read(self, since=None, limit=OUT_RATE * 30):
        with self.lock:
            if since is None:
                since = self.ring.head
            start, v = self.ring.read(since, limit)
            return start, v.tobytes()

    def status(self, sim=None):
        r = self.radio
        with self.lock:
            head, oldest = self.ring.head, self.ring.oldest
        return {
            "dsp": bool(r and r.dsp), "rate": OUT_RATE, "epoch": self.epoch,
            "head": head, "oldest": oldest,
            "speed": round(sim.speed, 4) if sim else 0.0,
            "mic_rate": IN_RATE, "mic_queued": round(self.mic.queued / IN_RATE, 2),
            "mic_played": round(self.mic.played / IN_RATE, 2), "mic_gain": self.mic.gain,
            "tx": bool(r and r.transmitting),
        }

    def tx_wav(self, seconds=10):
        r = self.radio
        raw = bytes(r.tx_if[-4 * IN_RATE * seconds:]) if r and r.dsp else b""
        v = np.frombuffer(raw[:len(raw) // 4 * 4], dtype="<i4")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(IN_RATE)
            w.writeframes((v >> 16).astype("<i2").tobytes())
        return buf.getvalue()


def _send(h, code, ctype, body, headers=()):
    h.send_response(code)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    for k, v in headers:
        h.send_header(k, str(v))
    h.end_headers()
    h.wfile.write(body)


def handle_get(h, sim):
    """Serve GET /audio/...; returns False if the path is not one of ours."""
    url = urlsplit(h.path)
    q = parse_qs(url.query)
    bridge = sim.audio
    if url.path == "/audio/stream":
        try:
            since = int(q["since"][0]) if "since" in q else None
            limit = max(0, min(OUT_RATE * 60, int(q.get("max", [OUT_RATE * 30])[0])))
        except ValueError:
            _send(h, 400, "text/plain", b"since and max must be integers")
            return True
        start, pcm = bridge.read(since, limit)
        _send(h, 200, "application/octet-stream", pcm, (
            ("X-Audio-Start", start), ("X-Audio-Next", start + len(pcm) // 2), ("X-Audio-Rate", OUT_RATE),
            ("X-Audio-Epoch", bridge.epoch), ("X-Audio-Speed", round(sim.speed, 4))))
    elif url.path == "/audio/status":
        _send(h, 200, "application/json", json.dumps(bridge.status(sim)).encode())
    elif url.path == "/audio/tx.wav":
        _send(h, 200, "audio/wav", bridge.tx_wav())
    else:
        return False
    return True


def handle_post(h, sim):
    """Serve POST /mic; returns False if the path is not ours."""
    url = urlsplit(h.path)
    if url.path != "/mic":
        return False
    q = parse_qs(url.query)
    bridge = sim.audio
    try:
        length = int(h.headers.get("Content-Length", 0))
        gain = float(q["gain"][0]) if "gain" in q else None
    except ValueError:
        _send(h, 400, "text/plain", b"bad Content-Length or gain")
        return True
    if length > 2 * IN_RATE * MIC_MAX_SECONDS:
        _send(h, 413, "text/plain", b"clip too long")
        return True
    body = h.rfile.read(length)
    if "clear" in q:
        bridge.mic.clear()
    if not (bridge.radio and bridge.radio.dsp):
        _send(h, 409, "text/plain", b"the DSP firmware is not running, so there is no microphone input")
        return True
    bridge.mic.push(body, gain)
    _send(h, 200, "application/json", json.dumps(bridge.status(sim)).encode())
    return True
