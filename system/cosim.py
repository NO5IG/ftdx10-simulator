#!/usr/bin/env python3
"""Run the FTDX10 DISPLAY (ARM, Unicorn) and MAIN (H8SX) firmware together.

    MAIN SCI4   <-> DISPLAY SCIF5   framed link, 115200 baud
    AFCPU SCI1  <-> DISPLAY SCIF4   command / 2-byte-reply link, 38400 baud

MAIN has a link of the same style on SCI0 (per the schematic, to the DSP).  That
peer is not emulated; SlowPeer answers its version query.
"""
import argparse
import ctypes
import math
import os
import random
import struct
import wave

import numpy as np
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "sim"))
sys.path.insert(0, os.path.join(ROOT, "main"))
sys.path.insert(0, os.path.join(ROOT, "afcpu"))
sys.path.insert(0, os.path.join(ROOT, "ifdsp"))
from ftdx10sim.__main__ import build as build_display      # noqa: E402
from ftdx10sim.sdcard import DirectoryCard                 # noqa: E402
from ftdx10main.machine import MainMachine                 # noqa: E402
from ftdx10main.panel import KEYS                          # noqa: E402
from ftdx10afcpu.machine import AfCpuMachine               # noqa: E402
from ftdx10dsp.machine import DspMachine, STOP_BUDGET as DSP_OK   # noqa: E402


# Virtual speed of the display CPU.  The real part is a 400 MHz Cortex-A9; if this
# is set much lower, the UI task never finishes a frame and starves the link tasks.
DISPLAY_IPS = 300_000_000
KNOBS = ("dial", "mpvd", "func", "shift", "width", "notch", "cont")
POTS = ("af", "rf")


class SlowPeer:
    """Stub for the unidentified device on a 38400-baud link.

    Protocol seen from both CPUs: a single command byte (F0 = version query,
    A1/A2/A4/A5 on MAIN) is answered with two bytes; the display later sends
    3-byte register writes that get no answer."""

    def __init__(self, name, port, now, version=b"\x01\x00", max_replies=None):
        self.name, self.port, self.now = name, port, now
        self.version = version
        self.left = max_replies
        self.rx = []                # (time, byte)
        # First byte of the reply to A1.  MAIN averages it into RAM 0xFF2574 and
        # treats it as inverted: large = weak signal (see METER_CAL).
        self.meter = 0xFF
        self.tx_meter = 0           # first byte of the reply to A5 (polled while transmitting)
        # Register writes are [register][low][high].  MAIN repeats each one three
        # times unless it is answered with ACK (0x06), which its receive handler
        # accepts as the acknowledgement.
        self.ack = True
        self.regs = {}              # register -> last 16-bit value
        self.writes = []            # (time, register, value)
        self._cmd = []
        self.reply = True           # False: only record what MAIN sends (the real DSP answers)
        self.forward = None         # callback(byte) for every byte MAIN sends
        port.on_tx = self._byte

    def _reply(self, data):
        if self.reply:
            self.port.feed(data)
        if self.forward:
            pass

    def _byte(self, b):
        if self.forward:
            self.forward(b)
        self.rx.append((self.now(), b))
        if self.left is not None:
            if self.left <= 0 or b != 0xF0:
                return
            self.left -= 1
        if self._cmd:                       # inside a three-byte register write
            self._cmd.append(b)
            if len(self._cmd) == 3:
                reg, value = self._cmd[0], self._cmd[1] | self._cmd[2] << 8
                self._cmd = []
                self.regs[reg] = value
                self.writes.append((self.now(), reg, value))
                if self.ack:
                    self._reply(b"\x06")
        elif b == 0xF0:
            self._reply(self.version)
        elif b == 0xA1:
            self._reply(bytes([self.meter & 0xFF, 0]))
        elif b == 0xA5:
            self._reply(bytes([self.tx_meter & 0xFF, 0]))
        elif b in (0xA2, 0xA4):
            self._reply(b"\x00\x00")
        elif b < 0xA0:
            self._cmd = [b]


# MAIN turns the DSP's level byte into its meter voltage by interpolating between
# ten alignment points kept in the settings memory (0x131.., descending level) and
# ten output values (0x22..).  A factory-fresh memory has both blank, which pins
# the meter, so the co-simulation fills them in.  The DSP's level byte falls by 2
# per dB of signal (measured against the firmware), so the points are placed at
# 224 - 2 * dBu for the generator levels the service manual gives for each point
# (S2 S5 S7 S9 then +10..+60; 0 dBu = 0.5 uV).  The output values are the ones the
# firmware itself falls back to (ROM 0x3B674).
METER_DBU = (16, 24, 30, 36, 46, 56, 66, 76, 86, 96)
METER_CAL = bytes(224 - 2 * d for d in METER_DBU)
# IF gain alignment ("IF-AGC" in the service manual): MAIN sends it to the DSP as
# register 0x3E, which shifts the level byte one for one.  Blank (0xFF) it pins
# the level at "no signal" and keeps the AGC from ever acting.  This value, with
# Radio.IF_REF, makes the DSP report 224 - 2 * dBu.
IF_GAIN_ALIGN = 0x11
IF_GAIN_ADDRS = (0x1C, 0x1D, 0x1E, 0x1F, 0x20, 0x21, 0x34, 0x35)
METER_OUT = bytes.fromhex("0a415f8296aabed2ebff")


class IfSource:
    """Stand-in for the SDR module's IF output to the DSP (McBSP0).

    Format found by experiment against the DSP firmware: real 32-bit samples at
    72 kHz, spectrum not inverted, receive passband centred on 24 kHz.  The
    module evidently tunes the centre of the passband rather than the dial
    frequency: in SSB the DSP expects the suppressed carrier 1.5 kHz to one side
    (MAIN keeps a "dial -/+ 1500 Hz" value and sends the DSP the matching
    offset in register 0x41), and in CW, AM and FM the dial frequency itself is
    at 24 kHz.  DIAL_IF holds where the dial frequency lands, keyed by the mode
    MAIN writes to DSP register 0x31.

    `signals` is a list of [frequency in Hz, amplitude, modulation] with
    modulation None (plain carrier), "am" (1 kHz, 50 %) or "fm" (1 kHz, 2.5 kHz
    deviation).  A little noise keeps the input from being exactly zero, as a
    real converter's would."""

    RATE = 72000
    DIAL_IF = {0: 22500.0, 1: 25500.0}                              # USB, LSB
    DIAL_IF_DEFAULT = 24000.0                                       # CW, AM, FM and the rest
    TONE = 1000.0

    def __init__(self, noise=64.0, seed=1):
        self.noise = noise
        self.signals = []
        self.extra = None           # callable(first sample number, count) -> samples to add (an IQ recording)
        self.n = 0
        self._rng = np.random.default_rng(seed)

    @classmethod
    def dial_if(cls, mode):
        return cls.DIAL_IF.get(mode, cls.DIAL_IF_DEFAULT)

    def __call__(self, count):
        t = (self.n + np.arange(count)) / self.RATE
        self.n += count
        v = self._rng.normal(0.0, self.noise, count)
        for f, a, mod in self.signals:
            if mod == "am":
                v += a * (1 + 0.5 * np.cos(2 * np.pi * self.TONE * t)) * np.cos(2 * np.pi * f * t)
            elif mod == "fm":
                v += a * np.cos(2 * np.pi * f * t + 2.5 * np.sin(2 * np.pi * self.TONE * t))
            else:
                v += a * np.cos(2 * np.pi * f * t)
        if self.extra:
            v += self.extra(self.n - count, count)
        return np.clip(v, -2**31 + 1, 2**31 - 1).astype("<i4").tobytes()


class MicSource:
    """Stand-in for the microphone path into the DSP's codec (McASP0 receive):
    a sine tone, or two tones, on both channels as 32-bit samples at 72 kHz."""

    def __init__(self):
        self.tones = []                 # [frequency in Hz, amplitude]
        self.n = 0
        self._rng = np.random.default_rng(2)

    def __call__(self, words):
        frames = words // 2
        t = (self.n + np.arange(frames)) / IfSource.RATE
        self.n += frames
        v = self._rng.normal(0.0, 64.0, frames)
        for f, a in self.tones:
            v += a * np.cos(2 * np.pi * f * t)
        return np.repeat(np.clip(v, -2**31 + 1, 2**31 - 1), 2).astype("<i4").tobytes()


class RfScopeSource:
    """Stand-in for whatever feeds the display's RF scope (per the schematic the
    FFT_C/F/D lines; the SDR FPGA is the likely source).

    Frame format, from the display firmware: 1700 bytes arrive on RSPI3 by DMA
    and the first 850 are one spectrum line, one byte per bin, bin 425 = the
    centre frequency, 255 = no signal and smaller = stronger.  What the second
    850 bytes mean is not known; this source repeats the first half there."""

    BINS = 850

    def __init__(self, disp, fps=20.0, noise=8, seed=1):
        self.disp, self.period, self.noise = disp, 1.0 / fps, noise
        self.signals = []            # [bin, level 0-255, width in bins, drift in bins/second]
        self.overlay = None          # callable(now) -> 850 levels to add (an IQ recording's spectrum)
        self.next = 0.0
        self.sent = 0
        self._rng = random.Random(seed)

    def add(self, bin_, level, width=3.0, drift=0.0):
        self.signals.append([float(bin_), level, width, drift])

    def line(self, now=0.0):
        out = bytearray(self.BINS)
        rnd = self._rng.randint
        extra = self.overlay(now) if self.overlay else None
        for i in range(self.BINS):
            v = 12 + rnd(0, self.noise)
            if extra is not None:
                v += int(extra[i])
            for c, a, w, _ in self.signals:
                dx = (i - c) / w
                if -4 < dx < 4:
                    v += int(a * math.exp(-dx * dx))
            out[i] = 255 - min(v, 254)
        return bytes(out)

    def tick(self, now):
        if now < self.next:
            return
        self.next = now + self.period
        for sig in self.signals:
            sig[0] = (sig[0] + sig[3] * self.period) % self.BINS
        line = self.line(now)
        if self.disp.dmac.feed(0xE800E004, line + line):
            self.sent += 1


class Radio:
    def __init__(self, verbose=False, nvram=None, disp_ips=DISPLAY_IPS, dsp="real", afcpu="real", sd=None, jp1006=False,
                 region=None, power=None, sdr="module", main_flash=None, display_image=None, display_flash=None):
        self.verbose = verbose
        self.sdr_model = sdr        # "module": sdrmodule.SdrModule; "legacy": the separate stand-ins it replaced
        # main_flash, display_image, display_flash: what a firmware update left behind (fwupdate.reboot)
        self.ctor_args = dict(verbose=verbose, disp_ips=disp_ips, dsp=dsp, afcpu=afcpu, sd=sd, jp1006=jp1006,
                              region=region, power=power, sdr=sdr)
        self.main_flash = main_flash or open(os.path.join(ROOT, "decoded/MAIN.seg.flat"), "rb").read()
        self.disp = build_display(display_image or open(os.path.join(ROOT, "decoded/FTDX10_DISPLAY_V0106.bin"), "rb").read(),
                                  main_cpu=False, ips=disp_ips, slice_insns=max(5000, disp_ips // 30000))   # 33 us: the display takes one serial byte per slice, and 115200 baud delivers one every 87 us
        if display_flash:
            ctypes.memmove(self.disp.flash_mem, display_flash, min(len(display_flash), len(self.disp.flash_mem)))
        self.main = MainMachine(self.main_flash,
                                nvram=os.path.join(ROOT, "main/nvram.bin") if nvram is None else nvram)
        self.main.panel.set_jumper(1006, jp1006)
        # The radio's version: MAIN's configuration byte (EEPROM 0x07, RAM
        # 0xFF2007) holds the region in bits 0-2 (0 USA, 1 Japan, 2 UK by the
        # preset channels each loads), the power class in bits 3-4 (3: 100 W,
        # 0: 50 W, 1: 10/20 W, 2: 10 W) and JP1006 in bit 5.  The factory sets
        # the first two; a reset only re-reads JP1006.  Memory that was never
        # aligned reads 0xFF there, which no real radio's backup matches (MAIN
        # refuses a MEM LIST or MENU file whose stamped byte differs from its
        # own), so stand in for the factory when asked to.
        if region is not None or power is not None:
            region = 0 if region is None else region & 7
            power = 3 if power is None else power & 3
            for i in range(3):
                self.main.panel.set_jumper(1001 + i, region >> i & 1)
            for i in range(2):
                self.main.panel.set_jumper(1004 + i, power >> i & 1)
            if self.main.nvram[0x07] == 0xFF:
                self.main.nvram[0x07] = region | power << 3 | (0x20 if jp1006 else 0)
        if all(self.main.nvram[0x131 + i] == 0xFF for i in range(10)):
            for i in range(10):
                self.main.nvram[0x131 + i] = METER_CAL[i]
                self.main.nvram[0x22 + i] = METER_OUT[i]
        for a in IF_GAIN_ADDRS:
            if self.main.nvram[a] == 0xFF:
                self.main.nvram[a] = IF_GAIN_ALIGN
        # MAIN refuses to key the transmitter (and blinks the TX LED) while the
        # alignment byte at settings address 0x0D is blank.  Its meaning is not
        # known; any other value enables transmit.
        if self.main.nvram[0x0D] == 0xFF:
            self.main.nvram[0x0D] = 0x80
        self.tx_drive = 0.5         # "simple" PA stand-in: forward detector level while keyed, 0..1 of full
                                    # scale; "chain" model: SSB drive when the DSP firmware is not running
        self.swr = 1.0              # antenna match seen by the reflected-power detector
        # Transmit chain after the DSP (txchain.py): "chain" follows MAIN's power-control
        # outputs and the DSP's transmit level; "simple" is the older two-number stand-in.
        # The chain needs MAIN's per-band transmit alignment, blank in a fresh memory.
        import txchain
        self.pa_model = "chain"
        if sdr == "module":         # the SDR module model: MAIN's SCI5 peer, receiver, scope and modulator
            import sdrmodule
            self.sdr = sdrmodule.SdrModule(self, self.main.sci[5], lambda: self.main.now)
        else:                       # only acknowledge and record MAIN's register writes
            self.sdr = txchain.SdrLink(self.main.sci[5], lambda: self.main.now)
        self.tx = txchain.TxChain(self)
        self.tx.class_watts = txchain.CLASS_WATTS[self.main.nvram[0x07] >> 3 & 3]
        txchain.align(self.main.nvram, self.tx.class_watts)
        self.rf = RfScopeSource(self.disp)       # inactive until signals are added
        # Behavioural stand-in for the receiver: carriers on the air as
        # [frequency in Hz, level in dBu at the antenna jack].  They appear on the
        # scope at their offset from the tuned frequency and, inside the passband,
        # set the level the DSP stub reports.  No audio is produced.
        self.stations = []
        self.iq = None              # signals.IqPlayer: a recording played off the air (see play_iq)
        self.span_hz = 200_000      # scope span assumed (the power-on default)
        self.passband_hz = 1500     # half-width used for the S-meter
        self._scene_next = 0.0
        self.log = []           # (time, link, direction, byte)
        self.main_slow = SlowPeer("main-sci0", self.main.sci[0], lambda: self.main.now)
        # The IF DSP: its real firmware on the C674x core, or (dsp="stub") the
        # behavioural stand-in above, which is what --signal and --station drive.
        self.dsp = None
        self.dsp_stopped = None
        if dsp == "real":
            self.dsp = DspMachine()
            self.if_source = IfSource()
            self.dsp.mcbsp0.source = self.if_source
            self.audio = bytearray()                # what the DSP sends its codec: 32-bit stereo frames
            self.dsp.mcasp.sink = self.audio.extend
            self.mic = MicSource()
            self.dsp.mcasp.source = self.mic
            self.tx_if = bytearray()                # what the DSP sends the SDR module on transmit
            self.dsp.mcbsp1.sink = self.sdr.tx_baseband if sdr == "module" else self.tx_if.extend
            self._tr_since = None                   # when MAIN last changed its transmit enable
            self._tr_state = False
            self.main_slow.reply = False
            self.main_slow.forward = lambda b: self.dsp.uart.feed(bytes([b]))
            self.dsp.uart.on_tx = lambda b: self.main.sci[0].feed(bytes([b]))
        # The audio-scope CPU: its real firmware, or (afcpu="stub") just the version
        # reply the display waits for, which leaves the AF-FFT and oscilloscope
        # panes empty but saves about a third of the run time.
        self.af = None
        self._af_block = bytearray()
        self.af_blocks = [0, 0]             # sent by AFCPU, accepted by the display
        if afcpu == "real":
            self.af = AfCpuMachine(os.path.join(ROOT, "decoded/FTDX10_AFCPU_V0100.bin"))
            self._wire("af", self.af.sci1, self.disp.uart[4])
            # AFCPU RSPI0 (master, 16-bit frames, DMA blocks) -> DISPLAY RSPI4 (slave, bytes, DMA)
            self.af.on_spi = lambda value, size: self._af_block.extend((value & 0xFFFF).to_bytes(2, "big"))
            self.af.on_spi_block = self._af_block_done
        else:
            self.af_stub = SlowPeer("af-stub", self.disp.uart[4], lambda: self.disp.now, version=b"\x00\x01")
        self._wire("fast", self.main.sci[4], self.disp.uart[5])
        import fwupdate
        self.fw = fwupdate.UpdateHardware(self)     # reset/boot pins, UART switch and loaders used by a firmware update
        self.sd = None                      # DirectoryCard in the SD slot, if any
        if sd:
            self.insert_sd(sd)

    # ---- SD card: a host directory in the display unit's card slot ----------
    SD_DETECT = (11, 0x10)                  # port P11.4, low = card present

    def insert_sd(self, path):
        """Put a card holding the files of directory `path` in the slot.  The
        radio's own files live under FTDX10/ (MemList, Menu, Capture, PlayList);
        firmware update files go in the top directory.  What the radio writes is
        copied back into the directory a moment after it stops writing."""
        self.eject_sd()
        self.sd = DirectoryCard(path)
        self.disp.sdhi.insert(self.sd.card)
        port, bit = self.SD_DETECT
        self.disp.ports.inputs[port] &= ~bit

    def eject_sd(self):
        if self.sd:
            self.sd.close()                 # copies back anything still pending
            self.sd = None
            self.disp.sdhi.eject()
        port, bit = self.SD_DETECT
        self.disp.ports.inputs[port] |= bit

    def _af_block_done(self):
        data, self._af_block = bytes(self._af_block), bytearray()
        self.af_blocks[0] += 1
        self.last_af_block = data
        # AFCPU starts every block with a zero word and the display only accepts a
        # buffer whose first byte is 0x01 (the first data byte), so the leading
        # word evidently does not reach the display's buffer.  Assumed: the slave
        # misses the first frame after the master enables its port.
        if self.disp.dmac.feed(0xE800E804, data[2:] + b"\0\0"):
            self.af_blocks[1] += 1

    def _wire(self, name, msci, dscif):
        def m2d(b):
            self.log.append((self.disp.now, name, "M>D", b))
            dscif.feed(bytes([b]))
        def d2m(b):
            self.log.append((self.disp.now, name, "D>M", b))
            msci.feed(bytes([b]))
        msci.on_tx = m2d
        dscif.on_tx = d2m

    def cat(self, command, wait=0.4):
        """Send a CAT command on MAIN's RS-232 port (SCI1, 4800 baud) and return the reply."""
        port = self.main.sci[1]
        if isinstance(command, str):
            command = command.encode()
        if not command.endswith(b";"):
            command += b";"
        start = len(port.tx_log)
        port.feed(command)
        self.run(wait)
        return bytes(port.tx_log[start:]).decode("ascii", "replace")

    PTT_BIT = 7                     # port I line that keys the transmitter (PI4 and PI6 also do)

    def ptt(self, down):
        v = self.main.pins.get(0xFFFBA1, 0xFF)
        self.main.pins[0xFFFBA1] = v & ~(1 << self.PTT_BIT) if down else v | (1 << self.PTT_BIT)

    def key(self, down):
        """CW straight key (KEY jack tip)."""
        self.main.key(down)

    def paddle(self, dot=None, dash=None):
        """CW paddle contacts (KEY jack tip = dot, ring = dash)."""
        self.main.paddle(dot=dot, dash=dash)

    @property
    def transmitting(self):
        """MAIN's transmit-enable output (port H bit 1)."""
        return bool(self.main.cpu.mem[0xFFFBA4] & 0x02)

    @property
    def keyed(self):
        """MAIN's keyed-carrier output (port H bit 2): follows the CW key or the
        keyer's elements about 15 ms late; also high during voice transmit."""
        return bool(self.main.cpu.mem[0xFFFBA4] & 0x04)

    def _pa_feedback(self):
        """Stand-in for the final amplifier's detectors on MAIN's analog inputs
        (found by pulling each input low while reading the CAT meters):
        (0,1) forward power, (0,0) reflected power, (0,2) drain current,
        (1,2) supply voltage, (3,1) ALC.  Levels are fractions of full scale;
        the real detector laws are not modelled.  This is the "simple" stand-in;
        by default txchain.TxChain drives the same inputs from a model of the chain."""
        self.sdr.tick(self.main.now)
        if self.pa_model == "chain":
            return self.tx.step(self.disp.now)
        a = self.main.analog
        fwd = self.tx_drive if self.transmitting else 0.0
        if self.dsp and fwd and self.main_slow.regs.get(0x31, 1) in (0, 1):
            # SSB: power follows the audio the DSP is sending out.  TX_IF_REF is
            # the output level taken as full drive (what a strong mic tone gives).
            n = len(self.tx_if) // 4
            tail = np.frombuffer(bytes(self.tx_if[4 * max(0, n - 1440):4 * n]), dtype="<i4").astype(float)
            level = float(np.sqrt(np.mean(tail * tail))) if len(tail) else 0.0
            fwd *= min(1.0, level / self.TX_IF_REF)
        rho = (self.swr - 1.0) / (self.swr + 1.0)
        for key, level in (((0, 1), fwd), ((0, 0), fwd * rho), ((0, 2), 0.05 + 0.6 * fwd),
                           ((1, 2), 0.72), ((3, 1), 0.5 * fwd)):
            a[key] = int(max(0.0, min(1.0, level)) * 0x3FF) << 6

    TX_IF_REF = 4.0e7
    TR_DELAY = 0.02

    def _tr_lines(self, now):
        """Drive the DSP's two transmit/receive inputs from MAIN's transmit enable.
        Found against the DSP firmware: GP6[11] low selects transmit, and the
        falling edge of GP6[10] afterwards unmutes the transmit audio (while
        high it enables the receive input).  Which board signals feed them is
        not traced; here GP6[11] follows MAIN's transmit enable at once and
        GP6[10] follows TR_DELAY later, like a sequenced changeover."""
        tx = self.transmitting
        if tx != self._tr_state:
            self._tr_state, self._tr_since = tx, now
        settled = self._tr_since is None or now - self._tr_since >= self.TR_DELAY
        if tx:
            self.dsp.gpio.inputs[3] = 0x000 if settled else 0x400
        else:
            self.dsp.gpio.inputs[3] = 0xC00 if settled else 0x400

    def save_tx(self, path):
        """Write the DSP's transmit output to the SDR module as a 16-bit 72 kHz WAV."""
        n = len(self.tx_if) // 4
        v = np.frombuffer(bytes(self.tx_if[:4 * n]), dtype="<i4")
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(IfSource.RATE)
            w.writeframes((v >> 16).astype("<i2").tobytes())
        return n

    @property
    def vfo_hz(self):
        """Operating frequency as MAIN holds it (RAM 0xFF20B6, 32-bit)."""
        return int.from_bytes(bytes(self.main.cpu.mem[0xFF20B6:0xFF20BA]), "big")

    def front_end_gain_db(self):
        """Attenuator and preamp setting MAIN has latched on the RF board
        (preamp gains are nominal figures, not measured)."""
        st = self.main.panel.rf_state()
        return -st.get("att_dB", 0) + {"IPO": -10, "AMP1": 0, "AMP2": 10}.get(st.get("preamp"), 0)

    IF_REF = 2.0 ** 13              # IF sample amplitude of a 0 dBu carrier (chosen: S9+60 stays below full scale)

    def save_audio(self, path):
        """Write the DSP's codec output (left channel) as a 16-bit 72 kHz WAV."""
        n = len(self.audio) // 8
        left = np.frombuffer(bytes(self.audio[:8 * n]), dtype="<i4")[0::2]
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(IfSource.RATE)
            w.writeframes((left >> 16).astype("<i2").tobytes())
        return n

    def play_iq(self, path, center_hz, rate=None, level_dbu=None):
        """Put an IQ recording on the air (looped): `center_hz` is the frequency
        its centre was recorded at, `level_dbu` the antenna level of a full-scale
        carrier in it, `rate` the sample rate of a raw file.  It is received by
        the DSP and drawn on the scope along with any `stations`; see signals.py."""
        import signals
        rec = signals.IqRecording.open(path, center_hz, rate, signals.DEFAULT_LEVEL_DBU if level_dbu is None else level_dbu)
        self.iq = signals.IqPlayer(self, rec)
        self.rf.overlay = self.iq.scope_levels
        if self.dsp:
            self.if_source.extra = self.iq.if_samples
        return rec

    def set_signal_dbu(self, dbu):
        """Report a received level; below the lowest alignment point the meter falls to zero."""
        cal = [self.main.nvram[0x131 + i] for i in range(10)]
        if dbu >= METER_DBU[-1]:
            raw = cal[-1]
        elif dbu <= METER_DBU[0]:
            # 0xFF (no signal) at 8 dB below the S2 point, the S2 value at S2
            frac = max(0.0, (dbu - (METER_DBU[0] - 8)) / 8)
            raw = round(0xFF + (cal[0] - 0xFF) * frac)
        else:
            i = max(k for k in range(9) if METER_DBU[k] <= dbu)
            frac = (dbu - METER_DBU[i]) / (METER_DBU[i + 1] - METER_DBU[i])
            raw = round(cal[i] + (cal[i + 1] - cal[i]) * frac)
        self.main_slow.meter = raw

    def _scene(self, now):
        if now < self._scene_next:
            return
        self._scene_next = now + 0.05
        vfo, gain = self.vfo_hz, self.front_end_gain_db()
        best = None
        sigs = []
        for f, dbu, *_ in self.stations:
            off = f - vfo
            if abs(off) <= self.passband_hz and (best is None or dbu > best):
                best = dbu
            b = 425 + off / self.span_hz * 850
            if 0 <= b < 850:
                sigs.append([b, max(0, min(230, int((dbu + 10) * 2.2))), 2.0, 0.0])
        self.rf.signals = sigs
        if self.iq and not self.dsp:
            best = max(self.iq.band_dbu(now), -100 if best is None else best)
        self.set_signal_dbu(-100 if best is None or self.transmitting else best + gain)
        if self.dsp:
            # Every carrier within the IF bandwidth goes to the DSP at its offset
            # from the tuned frequency.  IF_REF is the sample amplitude of a 0 dBu
            # carrier; the true figure depends on the SDR module's gain.
            sigs = []
            if not self.transmitting:
                dial_if = IfSource.dial_if(self.main_slow.regs.get(0x31, 1))
                for f, dbu, *mod in self.stations:
                    f_if = dial_if + (f - vfo)
                    if 0 < f_if < IfSource.RATE / 2:
                        sigs.append([f_if, self.IF_REF * 10 ** ((dbu + gain) / 20), mod[0] if mod else None])
            self.if_source.signals = sigs

    def set_signal(self, percent):
        """Received signal strength as a share of the meter's travel (0 = none)."""
        cal = [self.main.nvram[0x131 + i] for i in range(10)]
        pos = max(0.0, min(100.0, percent)) / 100 * 9
        i = min(8, int(pos))
        self.main_slow.meter = round(cal[i] + (cal[i + 1] - cal[i]) * (pos - i))

    def run(self, seconds):
        d, m = self.disp, self.main
        end = d.now + seconds
        n = 0
        while d.now < end and not d.stopped and not m.stopped:
            d.step_slice()
            # MAIN keeps pace with the display every slice (their 115200-baud link
            # needs it); everything else is serviced every fourth slice, about
            # every 130 us, which is as fine as it needs.
            while m.now < d.now and not m.stopped:
                m.step(250)      # short steps: MAIN takes one interrupt per step
            n += 1
            if n & 3 and d.now < end:
                continue
            # MAIN's D/A output 0 is the meter voltage; it goes to the display
            # CPU's AN0 (8-bit D/A, 12-bit A/D, same 3.3 V reference assumed).
            d.adc.ch[0] = m.cpu.mem[0xFFFF68] << 4
            self._pa_feedback()
            if self.dsp:
                self._tr_lines(d.now)
            if self.sdr_model == "module":
                self.sdr.service(d.now)
            else:
                if self.stations or self.iq:
                    self._scene(d.now)
                if self.rf.signals or self.stations or self.iq:
                    self.rf.tick(d.now)
            if self.sd:
                self.sd.poll()
            a = self.af
            while a and a.now < d.now and not a.stopped:
                a.step(5000)
            p = self.dsp
            if p and not self.dsp_stopped and p.now < d.now:
                why = p.run(int((d.now - p.now) * p.CPU_HZ) + 1)
                if why != DSP_OK:
                    self.dsp_stopped = p.cpu.trap() or f"stop {why}"
        return d.stopped or m.stopped or (self.af and self.af.stopped) or self.dsp_stopped

    def dump_log(self, file=sys.stderr, limit=None):
        """Print link traffic grouped into bursts."""
        cur = None
        n = 0
        for t, link, direction, b in self.log:
            key = (link, direction)
            if cur and cur[0] == key and t - cur[2] < 0.01 and len(cur[3]) < 64:
                cur[3].append(b); cur[2] = t
                continue
            if cur:
                print(f"{cur[1]:8.3f} {cur[0][0]} {cur[0][1]} {bytes(cur[3]).hex()}", file=file)
                n += 1
                if limit and n >= limit:
                    return
            cur = [key, t, t, [b]]
        if cur:
            print(f"{cur[1]:8.3f} {cur[0][0]} {cur[0][1]} {bytes(cur[3]).hex()}", file=file)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--screenshot")
    ap.add_argument("--log", type=int, default=0, help="max link bursts to print")
    ap.add_argument("--press", action="append", default=[], metavar="T:KEY",
                    help="press a front-panel key at virtual time T seconds (e.g. 9:MODE); repeatable. "
                         "Keys: " + " ".join(sorted(KEYS)))
    ap.add_argument("--tap", action="append", default=[], metavar="T:X,Y", help="touch the LCD at pixel X,Y")
    ap.add_argument("--dial", action="append", default=[], metavar="T:COUNTS", help="turn the main dial (+ = clockwise)")
    ap.add_argument("--mpvd", action="append", default=[], metavar="T:COUNTS", help="turn the outer MPVD ring")
    ap.add_argument("--turn", action="append", default=[], metavar="T:KNOB:COUNTS",
                    help="turn a knob: " + " ".join(KNOBS))
    ap.add_argument("--pot", action="append", default=[], metavar="T:POT:PERCENT",
                    help="set a front-panel pot (af or rf) to 0-100")
    ap.add_argument("--ptt", action="append", default=[], metavar="T:HOLD", help="key the transmitter for HOLD seconds")
    ap.add_argument("--swr", type=float, default=1.0, help="antenna SWR seen while transmitting")
    ap.add_argument("--drive", type=float, default=50, help="with --pa simple: forward-power detector level while keyed, "
                    "percent of full scale; otherwise the SSB drive level when the DSP firmware is not run")
    ap.add_argument("--pa", choices=("chain", "simple"), default="chain",
                    help="transmit model: chain = PA/ALC model following MAIN's power control (system/txchain.py), "
                         "simple = fixed detector levels from --drive")
    ap.add_argument("--cat", action="append", default=[], metavar="T:COMMAND",
                    help="send a CAT command (e.g. 'FA014200000;') and print the reply")
    ap.add_argument("--signal", action="append", default=[], metavar="T:PERCENT",
                    help="received signal strength, as a share of S-meter travel")
    ap.add_argument("--station", action="append", default=[], metavar="HZ:DBU[:am|fm]",
                    help="a carrier on the air, e.g. 7010000:36 (36 dBu = S9), optionally modulated with a 1 kHz tone")
    ap.add_argument("--iq", metavar="FILE", help="IQ recording to play off the air, looped: 2-channel WAV, or raw "
                    ".cf32/.cs16/.cs8/.cu8 with --iq-rate")
    ap.add_argument("--iq-center", type=float, metavar="HZ", help="frequency the recording's centre was tuned to")
    ap.add_argument("--iq-rate", type=float, metavar="HZ", help="sample rate of a raw recording (overrides a WAV's)")
    ap.add_argument("--iq-level", type=float, metavar="DBU",
                    help="antenna level of a full-scale carrier in the recording (default 76 = S9+40)")
    ap.add_argument("--rf", action="append", default=[], metavar="BIN:LEVEL[:DRIFT]",
                    help="put a synthetic signal on the RF scope: bin 0-849 (425 = centre), level 0-255, "
                         "optional drift in bins/second; repeatable")
    ap.add_argument("--power", action="append", default=[], metavar="T:HOLD",
                    help="hold the POWER key for HOLD seconds (about 2 to switch off, 1 to switch on)")
    ap.add_argument("--save-nvram", action="store_true",
                    help="write the radio's settings memory back to main/nvram.bin at exit")
    ap.add_argument("--mic", action="append", default=[], metavar="HZ[:PERCENT]",
                    help="tone into the microphone input (repeat for two-tone); PERCENT of full scale, default 3")
    ap.add_argument("--tx-wav", metavar="FILE", help="write what the DSP sends the SDR module while transmitting")
    ap.add_argument("--tx-iq", metavar="FILE", help="write the SDR module model's transmitted signal as an IQ WAV "
                    "(72 kHz, float; centred on the first transmit frequency, which is printed)")
    ap.add_argument("--sdr", choices=("module", "legacy"), default="module",
                    help="SDR module: the model driven by the registers MAIN programs (system/sdrmodule.py), or "
                         "the older separate stand-ins that tune from MAIN's memory")
    ap.add_argument("--wav", metavar="FILE", help="write the DSP's audio output to a WAV file at exit")
    ap.add_argument("--dsp-stub", action="store_true",
                    help="answer MAIN's DSP link with the behavioural stub instead of running the DSP firmware "
                         "(needed for --signal and --station to move the S-meter)")
    ap.add_argument("--no-afcpu", action="store_true",
                    help="do not run the audio-scope CPU (AF-FFT and oscilloscope panes stay empty; faster)")
    ap.add_argument("--sd", metavar="DIR", help="directory to present as the SD card")
    ap.add_argument("--jp1006", action="store_true",
                    help="bridge JP1006 (the MARS mod); takes effect with --factory-reset")
    ap.add_argument("--factory-reset", action="store_true", help="start with blank settings memory")
    ap.add_argument("--region", type=int, metavar="0-7", help="version bits set at the factory (0 USA, 1 Japan, 2 UK); "
                    "applied to blank settings memory, so use with --factory-reset")
    ap.add_argument("--power-class", type=int, metavar="0-3", help="3: 100 W, 0: 50 W, 1: 10/20 W, 2: 10 W; as --region")
    ap.add_argument("--bus", action="store_true", help="log every control-bus (shift register) transfer")
    args = ap.parse_args()
    r = Radio(dsp="stub" if args.dsp_stub else "real", afcpu="stub" if args.no_afcpu else "real", sd=args.sd,
              jp1006=args.jp1006, nvram=b"" if args.factory_reset else None,
              region=args.region, power=args.power_class, sdr=args.sdr)
    if args.tx_iq:
        if args.sdr != "module":
            ap.error("--tx-iq needs --sdr module")
        r.sdr.tx_record = True
    r.swr, r.tx_drive, r.pa_model = args.swr, args.drive / 100, args.pa
    if r.dsp:
        for a in args.mic:
            f, *pct = a.split(":")
            r.mic.tones.append([float(f), 2.0 ** 31 * float(pct[0] if pct else 3) / 100])
    r.main.panel.verbose = args.bus
    for a in args.station:
        f, dbu, *mod = a.split(":")
        r.stations.append([float(f), float(dbu)] + [x.lower() for x in mod])
    if args.iq:
        if args.iq_center is None:
            ap.error("--iq needs --iq-center")
        r.play_iq(args.iq, args.iq_center, args.iq_rate, args.iq_level)
    for a in args.rf:
        parts = [float(x) for x in a.split(":")]
        r.rf.add(parts[0], int(parts[1]), drift=parts[2] if len(parts) > 2 else 0.0)
    shown = [None]
    def on_leds(leds):
        if leds != shown[0]:
            shown[0] = leds
            print(f"[{r.main.now:7.2f}] LEDs: {' '.join(sorted(leds)) or '(none)'}", file=sys.stderr)
    r.main.panel.on_leds = on_leds
    last_rf = [None]
    def on_rf(state):
        if state != last_rf[0] and r.main.now > 3:      # the boot sequence walks through several values
            last_rf[0] = state
            print(f"[{r.main.now:7.2f}] RF: " + " ".join(f"{k}={v}" for k, v in state.items()), file=sys.stderr)
    r.main.panel.on_rf = on_rf
    why = None
    events = []
    for a in args.press:
        t, key = a.split(":", 1)
        if key not in KEYS:
            ap.error(f"unknown key {key!r}")
        events.append((float(t), "press", key))
    for a in args.tap:
        t, xy = a.split(":", 1)
        events.append((float(t), "tap", tuple(int(v) for v in xy.split(","))))
    for name, lst in (("dial", args.dial), ("mpvd", args.mpvd)):
        for a in lst:
            t, n = a.split(":", 1)
            events.append((float(t), name, int(n)))
    for a in args.turn:
        t, name, n = a.split(":")
        if name not in KNOBS:
            ap.error(f"unknown knob {name!r}")
        events.append((float(t), name, int(n)))
    for a in args.pot:
        t, name, pct = a.split(":")
        if name not in POTS:
            ap.error(f"unknown pot {name!r}")
        events.append((float(t), "pot", (name, float(pct))))
    for a in args.ptt:
        t, hold = a.split(":", 1)
        events.append((float(t), "ptt", True))
        events.append((float(t) + float(hold), "ptt", False))
    for a in args.cat:
        t, cmd = a.split(":", 1)
        events.append((float(t), "cat", cmd))
    for a in args.signal:
        t, pct = a.split(":")
        events.append((float(t), "signal", float(pct)))
    for a in args.power:
        t, hold = a.split(":", 1)
        events.append((float(t), "power", float(hold)))
    for t, kind, arg in sorted(events, key=lambda e: e[0]):
        if t > r.disp.now:
            why = why or r.run(t - r.disp.now)
        print(f"[{r.main.now:7.2f}] {kind} {arg}", file=sys.stderr)
        if kind == "press":
            r.main.panel.press(arg)
            why = why or r.run(0.2)
            r.main.panel.release(arg)
        elif kind == "tap":
            r.disp.touch.touch(*arg)
            why = why or r.run(0.25)
            r.disp.touch.release()
        elif kind == "power":
            r.main.power_key(True)
            why = why or r.run(arg)
            r.main.power_key(False)
        elif kind == "pot":
            r.main.set_pot(*arg)
        elif kind == "ptt":
            r.ptt(arg)
        elif kind == "cat":
            print(f"          reply: {r.cat(arg)!r}", file=sys.stderr)
        elif kind == "signal":
            r.set_signal(arg)
        elif kind in ("shift", "width", "notch", "cont"):
            r.disp.encoders.turn(kind, arg, run=r.run)
        elif kind == "func":
            r.main.turn_encoder("func", arg, run=r.run)
        else:
            step = 1 if arg > 0 else -1
            for _ in range(abs(arg)):
                r.main.turn_encoder(kind, step)
                why = why or r.run(0.005)
    if args.seconds > r.disp.now:
        why = why or r.run(args.seconds - r.disp.now)
    r.dump_log(limit=args.log)
    print("stopped:", why, file=sys.stderr)
    print("MAIN:", r.main.cpu.dump(), "sleeping" if r.main.sleeping else "", file=sys.stderr)
    if r.dsp:
        print(f"DSP: pc={r.dsp.cpu.pc:08x} {r.dsp.now:.2f}s, {r.dsp.mcasp.blocks} sample blocks, "
              f"uart rx {len(r.dsp.uart.rx_log)} tx {len(r.dsp.uart.tx_log)} bytes: {bytes(r.dsp.uart.tx_log[:24]).hex()}",
              file=sys.stderr)
    for peer in (r.main_slow,):
        data = bytes(b for _, b in peer.rx)
        print(f"{peer.name} sent {len(data)} bytes: {data[:48].hex()}", file=sys.stderr)
    for n, sc in r.main.sci.items():
        if sc.tx_log and n not in (0, 4):
            print(f"MAIN sci{n} baud={sc.baud():.0f} tx[{len(sc.tx_log)}]: {bytes(sc.tx_log[:48]).hex()}", file=sys.stderr)
    if r.af:
        io = r.af.io
        print("AFCPU:", r.af.cpu.dump()[-34:], "irqs", dict(r.af.irq_counts), "dma", dict(r.af.dma_counts),
              f"tpu_tstr={io.get(0x88100, 0):02x} spi blocks sent/accepted={r.af_blocks}", file=sys.stderr)
    if r.sd:
        r.eject_sd()
    r.disp.dump_state()
    if args.screenshot:
        r.disp.lcd[0].screenshot(args.screenshot)
    if args.tx_wav and r.dsp:
        print(f"wrote {r.save_tx(args.tx_wav)} transmit samples to {args.tx_wav}", file=sys.stderr)
    if args.tx_iq:
        n, centre = r.sdr.save_tx_iq(args.tx_iq)
        print(f"wrote {n} transmitted IQ samples to {args.tx_iq}, centred on {centre} Hz", file=sys.stderr)
    if args.wav and r.dsp:
        print(f"wrote {r.save_audio(args.wav)} audio frames to {args.wav}", file=sys.stderr)
    if args.save_nvram:
        r.main.save_nvram()


if __name__ == "__main__":
    main()
