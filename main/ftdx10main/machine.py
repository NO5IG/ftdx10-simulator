"""FTDX10 MAIN CPU (Renesas H8SX/16xx) machine: CPU core + on-chip peripherals."""
import collections
import ctypes
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "h8sx"))
from h8sx import H8SX, PC, CCR, EXR, SP          # noqa: E402
from .panel import Panel                         # noqa: E402

PCLK = 22_118_400          # peripheral clock (BRR values give exact 38400/115200 baud)
IPS = 10_000_000           # virtual instructions per second
SLEEP_OP = b"\x01\x80"
INF = float("inf")
# quadrature inputs counted by TPU phase-counting channels (TCNT addresses)
ENCODER_TCNT = {"dial": 0xFFFFD6, "mpvd": 0xFFFFE6}

# vector -> (IPR register offset from FFFD40, shift)
def _ipr_map():
    m = {}
    for i in range(16):                               # IRQ0..15 -> IPRA..IPRD
        m[64 + i] = ((i // 4) * 2, 12 - 4 * (i % 4))
    m[81] = (0x08, 8)                                 # WDT
    for v in range(88, 93): m[v] = (0x0A, 4)          # TPU0
    for v in range(93, 97): m[v] = (0x0A, 0)          # TPU1
    for v in range(97, 101): m[v] = (0x0C, 12)        # TPU2
    for v in range(101, 106): m[v] = (0x0C, 8)        # TPU3
    for v in range(144, 148): m[v] = (0x14, 4)        # SCI0
    for v in range(148, 152): m[v] = (0x14, 0)        # SCI1
    for v in range(152, 156): m[v] = (0x16, 12)       # SCI2
    for v in range(156, 160): m[v] = (0x16, 8)        # SCI3
    for v in range(160, 164): m[v] = (0x16, 4)        # SCI4
    for v in range(220, 224): m[v] = (0x20, 0)        # SCI5/6
    return m
IPR_MAP = _ipr_map()


class SCI:
    """H8SX SCI channel.  Registers: SMR BRR SCR TDR SSR RDR SCMR (+0..+6)."""
    TDRE, RDRF, TEND = 0x80, 0x40, 0x04

    def __init__(self, m, name, base, vec_eri, stride=1):
        self.m, self.name, self.base, self.vec = m, name, base, vec_eri
        self.stride = stride
        self.r = bytearray(8)
        self.ssr = self.TDRE | self.TEND
        self.rx = collections.deque()
        self.on_tx = None
        self.tx_log = bytearray()
        self.tx_ready_at = 0.0
        self.rx_ready_at = 0.0
        self.tx_wire = collections.deque()      # (time the byte is complete on the wire, byte)

    def baud(self):
        n = self.r[0] & 3
        return PCLK / (32 * (4 ** n) * (self.r[1] + 1))

    def byte_time(self):
        return 10.0 / max(self.baud(), 300.0)

    def feed(self, data):
        self.rx.extend(data)
        self.m._dirty = True

    def deadline(self):
        """Earliest time tick() can do anything unless the firmware touches a
        register or feed() is called first."""
        t = self.tx_wire[0][0] if self.tx_wire else INF
        if not self.ssr & self.TDRE and self.tx_ready_at < t:
            t = self.tx_ready_at
        if self.rx and not self.ssr & self.RDRF and self.r[2] & 0x10 and self.rx_ready_at < t:
            t = self.rx_ready_at
        return t

    def read(self, reg):
        if reg == 4:
            return self.ssr
        if reg == 5:
            return self.r[5]
        return self.r[reg]

    def write(self, reg, v):
        if reg == 3:                                   # TDR
            self.r[3] = v
            self.ssr &= ~(self.TDRE | self.TEND)
            # Bytes follow one another at exactly the baud rate.  The firmware
            # only notices the transmitter is free at the next device tick, so
            # time each byte from when the previous one ideally finished (never
            # banking more than two byte times) rather than from now; otherwise
            # every byte is late by up to a tick and a long frame takes 30 %
            # too long, which the display's receive timeout does not forgive.
            now, bt = self.m.now, self.byte_time()
            self.tx_ready_at = max(self.tx_ready_at, now - 2 * bt) + bt
            if self.tx_ready_at <= now:
                self.ssr |= self.TDRE | self.TEND
                self.m.irq.level(self.vec + 2, bool(self.r[2] & 0x80 and self.r[2] & 0x20))
            if self.r[2] & 0x20:
                self.tx_log.append(v)
                # the far end has the byte when its stop bit is over, not now
                self.tx_wire.append((self.tx_ready_at, v))
        elif reg == 4:                                 # flags clear by writing 0
            self.ssr &= v | self.TEND | (self.TDRE if self.m.now >= self.tx_ready_at and False else 0)
        else:
            self.r[reg] = v

    def tick(self, now):
        scr = self.r[2]
        while self.tx_wire and now >= self.tx_wire[0][0]:
            v = self.tx_wire.popleft()[1]
            if self.on_tx:
                self.on_tx(v)
        if not self.ssr & self.TDRE and now >= self.tx_ready_at:
            self.ssr |= self.TDRE | self.TEND
        if self.rx and not self.ssr & self.RDRF and scr & 0x10 and now >= self.rx_ready_at:
            self.r[5] = self.rx.popleft()
            self.ssr |= self.RDRF
            self.rx_ready_at = now + self.byte_time()
        irq = self.m.irq
        irq.level(self.vec + 1, bool(self.ssr & self.RDRF and scr & 0x40))
        irq.level(self.vec + 2, bool(self.ssr & self.TDRE and scr & 0x80 and scr & 0x20))
        irq.level(self.vec + 3, bool(self.ssr & self.TEND and scr & 0x04 and scr & 0x20))


class IRQC:
    def __init__(self, m):
        self.m = m
        self.pending = set()

    def level(self, vec, on):
        if on:
            self.pending.add(vec)
        else:
            self.pending.discard(vec)

    def pulse(self, vec):
        self.pending.add(vec)

    def prio(self, vec):
        off, sh = IPR_MAP.get(vec, (None, 0))
        if off is None:
            return 1
        w = (self.m.io.get(0xFFFD40 + off, 0) << 8) | self.m.io.get(0xFFFD41 + off, 0)
        return (w >> sh) & 7

    def best(self):
        best, bp = None, 0
        for v in self.pending:
            p = self.prio(v)
            if p > bp or (p == bp and best is not None and v < best):
                best, bp = v, p
        return best, bp


class _MemView:
    """dict-like byte access to the on-chip register area backed by CPU memory."""
    def __init__(self, mem):
        self.mem = mem

    def get(self, a, default=0):
        return self.mem[a]

    def __getitem__(self, a):
        return self.mem[a]

    def __setitem__(self, a, v):
        self.mem[a] = v & 0xFF


class _Analog(dict):
    """The analog inputs, keyed by (mux state, channel).  Also kept in the CPU
    core's table, where the A/D converter is modelled (the firmware polls it
    about 80 000 times a second)."""

    def __init__(self, table, values):
        super().__init__()
        self._table = table
        for i in range(16):
            table[i] = 0x8000
        self.update(values)

    def _put(self, key, v):
        mux, ch = key
        if 0 <= mux < 4 and 0 <= ch < 4:
            self._table[mux * 4 + ch] = v & 0xFFFF

    def __setitem__(self, key, v):
        super().__setitem__(key, v)
        self._put(key, v)

    def __delitem__(self, key):
        super().__delitem__(key)
        self._put(key, 0x8000)

    def update(self, *a, **kw):
        for key, v in dict(*a, **kw).items():
            self[key] = v

    def pop(self, key, *default):
        v = super().pop(key, *default)
        self._put(key, 0x8000)
        return v


class MainMachine:
    def __init__(self, image, trace=False, nvram=None, bus_trace=False):
        self.io = {}                       # byte-wide register store
        self.read_hooks = {}               # addr -> callable() -> byte
        self.write_hooks = {}              # addr -> callable(old, new)
        self.trace = trace
        self._seen = set()
        self.read_counts = collections.Counter()
        self.write_counts = collections.Counter()
        self.insns = 0
        self.sleeping = False
        self.held = False                  # reset pin asserted (or boot mode): the firmware does not run
        self.stopped = None
        self.cpu = H8SX(self._io_read, self._io_write)
        self.cpu.load(0, image)
        if trace:
            self.cpu.hook(0xFFEA00, 0x1000000)
        self.cpu.reset()
        self.irq = IRQC(self)
        self.sci = {
            0: SCI(self, "sci0", 0xFFFF80, 144), 1: SCI(self, "sci1", 0xFFFF88, 148),
            2: SCI(self, "sci2", 0xFFFF60, 152), 3: SCI(self, "sci3", 0xFFFE88, 156),
            4: SCI(self, "sci4", 0xFFFE90, 160), 5: SCI(self, "sci5", 0xFFF600, 219),      # vectors: 220 RXI5, 221 TXI5, 222 ERI5
            6: SCI(self, "sci6", 0xFFF610, 224, 2),
        }
        self._sci_at = {}
        for s in self.sci.values():
            for reg in range(7):
                self._sci_at[s.base + reg * s.stride] = (s, reg)
        for a in self._sci_at:
            self.cpu.hook(a)
        self.cpu.hook(0xFFFF36, 0xFFFF38)          # ISR
        self.cpu.hook(0xFFFFA4, 0xFFFFA6)          # WDT
        self.cpu.hook(0xFFFF40, 0xFFFF50)          # PORTn pin reads
        self.cpu.hook(0xFFFFA0, on=2)              # ADCSR: byte accesses handled in C, like _rb does below
        self.cpu.hook(0xFFFBA1)                    # PORTI pin reads
        # Analog inputs, keyed by (external 4052 mux state, ANn); 10-bit left aligned.
        # mux state = PJ4*2 + PJ5.  Unlisted inputs read mid-scale.
        # (3, 2) and (3, 3) are the mic-key resistor ladders: full scale = no key.
        # (3,2), (3,3): mic-key ladders, idle at full scale.  (1,1): RF GAIN pot, fully clockwise.
        self.analog = _Analog(self.cpu.analog(), {(3, 2): 0xFFC0, (3, 3): 0xFFC0, (1, 1): 0xFFC0})
        self.cpu.hook(0xFFFF5E, on=2)              # PEDR / PORTE: SPI memory, handled in C
        self.cpu.hook(0xFFFF4E, on=2)
        self.nvram = self.cpu.spimem()
        ctypes.memset(self.nvram, 0xFF, 65536)
        # `nvram` is a file to load (and save to), or the contents themselves as
        # bytes; empty bytes give blank memory, which is what a factory reset is.
        if isinstance(nvram, (bytes, bytearray)):
            self.nvram_path = None
            ctypes.memmove(self.nvram, bytes(nvram[:65536]), min(len(nvram), 65536))
        else:
            self.nvram_path = nvram
            if nvram and os.path.exists(nvram):
                data = open(nvram, 'rb').read()[:65536]
                ctypes.memmove(self.nvram, data, len(data))
        self.io = _MemView(self.cpu.mem)
        self.panel = Panel(self, verbose=bus_trace)
        self.pins = {}                     # PORT address -> externally driven byte
        self.timers = {}                   # name -> next fire time
        self.wdt_kick = False
        self.irq_pins = 0xFFFF             # IRQn pin levels (idle high)
        # Registers _tick_devices reads that the firmware writes without a
        # callback: step() skips the tick while they, and everything else it
        # depends on, are unchanged and no deadline has passed.
        for a in (0xFFFFBC, 0xFFFFC0, 0xFFFFC4, 0xFFFFC8, 0xFFFFC9, 0xFFFFF0, 0xFFFFF4, 0xFFFFF8, 0xFFFFF9,
                  0xFFFFA4, 0xFFFFA5, 0xFFFF34, 0xFFFF35, 0xFFFF36, 0xFFFF37):
            self.cpu.watch(a)
        self._dirty = True                 # something outside the CPU changed a device's state
        self._due = 0.0                    # earliest time a device has something to do by itself

    @property
    def now(self):
        return self.insns / IPS

    # ---- I/O ----------------------------------------------------------
    def _rb(self, a):
        hit = self._sci_at.get(a)
        if hit:
            return hit[0].read(hit[1])
        h = self.read_hooks.get(a)
        if h:
            return h()
        if a == 0xFFFFA0:                              # ADCSR: conversions finish instantly
            v = self.io.get(a, 0)
            if v & 0x20:
                ch = v & 0x03
                mux = ((self.io[0xFFFBA6] >> 4 & 1) << 1) | (self.io[0xFFFBA6] >> 5 & 1)
                val = self.analog.get((mux, ch), 0x8000)
                self.io[0xFFFF90 + 2 * ch] = val >> 8
                self.io[0xFFFF91 + 2 * ch] = val & 0xFF
                v |= 0x80
                self.io[a] = v
            return v
        if a == 0xFFFBA1:
            # PORTI: all inputs the firmware reads here are keying/PTT style lines
            # that it treats as idle when high (pulled up, switched to ground).
            return self.pins.get(a, 0xFF)
        if 0xFFFF40 <= a < 0xFFFF50:
            # PORTn: output latch on output pins, external level on inputs
            n = a - 0xFFFF40
            ddr = self.io.get(0xFFFB80 + n, 0)
            return (self.io.get(0xFFFF50 + n, 0) & ddr) | (self.pins.get(a, 0xFF) & ~ddr & 0xFF)
        return self.io.get(a, 0)

    def _io_read(self, addr, size):
        v = 0
        for i in range(size):
            v = (v << 8) | self._rb(addr + i)
        self.read_counts[addr] += 1
        if self.trace and ('R', addr) not in self._seen:
            self._seen.add(('R', addr))
            print(f"[main-io] R{size} {addr:06x} -> {v:x} pc={self.cpu.pc:06x}", file=sys.stderr)
        return v

    def _io_write(self, addr, size, val):
        if self.trace and ('W', addr) not in self._seen:
            self._seen.add(('W', addr))
            print(f"[main-io] W{size} {addr:06x} <- {val:x} pc={self.cpu.pc:06x}", file=sys.stderr)
        self.write_counts[addr] += 1
        for i in range(size):
            a = addr + i
            b = (val >> (8 * (size - 1 - i))) & 0xFF
            hit = self._sci_at.get(a)
            wh = self.write_hooks.get(a)
            if wh:
                old = self.io[a]
                self.io[a] = b
                wh(old, b)
            elif hit:
                hit[0].write(hit[1], b)
                self._dirty = True                     # (reading an SCI register changes nothing)
            elif a in (0xFFFF36, 0xFFFF37):            # ISR: write 0 clears
                self.io[a] = self.io.get(a, 0) & b
            elif addr == 0xFFFFA4 and size == 2:       # WDT: password in high byte
                self._dirty = True
                if i == 1:
                    if (val >> 8) == 0xA5:
                        self.io[0xFFFFA4] = b
                    else:                              # 0x5A: load TCNT -> restarts the count
                        self.io[0xFFFFA5] = b
                        self.wdt_kick = True
            else:
                self.io[a] = b

    # ---- timers -------------------------------------------------------
    def _tpu_period(self, base, bit):
        """Compare-match-A period of a TPU channel, or None."""
        if not self.io.get(0xFFFFBC, 0) >> bit & 1:
            return None
        tgra = (self.io.get(base + 8, 0) << 8) | self.io.get(base + 9, 0)
        div = (1, 4, 16, 64)[self.io.get(base, 0) & 3] if (self.io.get(base, 0) & 7) < 4 else 64
        return max((tgra + 1) * div / PCLK, 20e-6)

    def _tick_devices(self):
        now = self.now
        for s in self.sci.values():
            s.tick(now)
        for name, base, bit, vec in (("tpu0", 0xFFFFC0, 0, 88), ("tpu3", 0xFFFFF0, 3, 101)):
            p = self._tpu_period(base, bit)
            if p is None:
                self.timers.pop(name, None)
                continue
            t = self.timers.get(name)
            if t is None:
                self.timers[name] = now + p
            elif now >= t:
                self.timers[name] = max(t + p, now)
                self.io[base + 5] = self.io.get(base + 5, 0) | 1      # TSR.TGFA
                if self.io.get(base + 4, 0) & 1:                       # TIER.TGIEA
                    self.irq.pulse(vec)
        tcsr = self.io.get(0xFFFFA4, 0)                # WDT (interval-timer mode)
        if tcsr & 0x20 and not tcsr & 0x40:
            p = 256 * (2, 64, 128, 512, 2048, 8192, 32768, 131072)[tcsr & 7] / PCLK
            t = self.timers.get("wdt")
            if t is None or self.wdt_kick:
                self.wdt_kick = False
                self.timers["wdt"] = now + p * (256 - self.io.get(0xFFFFA5, 0)) / 256
            elif now >= t:
                self.timers["wdt"] = max(t + p, now)
                self.io[0xFFFFA4] = tcsr | 0x80
                self.irq.pulse(81)
        else:
            self.timers.pop("wdt", None)
        # external IRQ pins: falling-edge/low level request when enabled
        ier = (self.io.get(0xFFFF34, 0) << 8) | self.io.get(0xFFFF35, 0)
        isr = (self.io.get(0xFFFF36, 0) << 8) | self.io.get(0xFFFF37, 0)
        for n in range(16):
            self.irq.level(64 + n, bool(isr >> n & 1 and ier >> n & 1))

    def power_key(self, down):
        """Front-panel POWER switch: PSW on P0.3 / IRQ3, low while held."""
        v = self.pins.get(0xFFFF40, 0xFF)
        self.pins[0xFFFF40] = (v & ~0x08) if down else (v | 0x08)
        self.irq_pin(3, not down)

    # KEY jack: tip is the DOT contact (the straight key when the keyer is off),
    # ring is DASH.  Schematic nets FDOT / FDASH reach the CPU on port I bits
    # 3 and 2 (pins 78 and 77), pulled up to 3.3 V; a closed contact pulls low.
    KEY_DOT_BIT, KEY_DASH_BIT = 3, 2

    def paddle(self, dot=None, dash=None):
        """Close (True) or open (False) the paddle contacts; None leaves one as is."""
        v = self.pins.get(0xFFFBA1, 0xFF)
        for bit, down in ((self.KEY_DOT_BIT, dot), (self.KEY_DASH_BIT, dash)):
            if down is not None:
                v = (v & ~(1 << bit)) if down else (v | (1 << bit))
        self.pins[0xFFFBA1] = v

    def key(self, down):
        """Straight key: it closes the jack's tip (DOT) contact."""
        self.paddle(dot=down)

    def set_pot(self, name, percent):
        """AF / RF gain pots.  RF GAIN is mux 1 channel 1: MAIN turns it into the
        value of DSP register 0x3D (255 at full gain; 190 at mid-scale, which the
        DSP applies as 32.5 dB of gain reduction and a raised S-meter floor).
        AF gain is taken to be mux 2 channel 2, which changes an 8-bit value in
        the word MAIN sends to control-bus strobe 3; that one is inferred."""
        key = {"af": (2, 2), "rf": (1, 1)}[name]
        self.analog[key] = int(max(0.0, min(100.0, percent)) / 100.0 * 0x3FF) << 6

    def turn_encoder(self, name, steps, run=None):
        """Turn the main dial ("dial") or the outer MPVD ring ("mpvd") by `steps`
        quadrature counts, or the FUNC knob ("func") by `steps` detents;
        positive is clockwise (frequency up)."""
        if name == "func":
            # FUNC knob: a two-phase mechanical encoder.  Phase A is on P0.7,
            # which is also the IRQ7 pin; phase B is on P0.6.  The firmware sets
            # IRQ7 to interrupt on BOTH edges of A (ISCR = 11) and its handler
            # (0x014642) reads the two pins: A != B counts up, A == B counts
            # down, one count per edge of A.  The count is used unscaled, so a
            # detent is one edge of A -- half a quadrature cycle -- and the knob
            # rests with A == B.  Clockwise A moves first and B follows;
            # anticlockwise B moves first.
            run = run or self.run
            for _ in range(abs(steps)):
                v = self.pins.get(0xFFFF40, 0xFF)
                a, b = v >> 7 & 1, v >> 6 & 1
                if a != b:                      # not at a detent: settle there
                    b = a
                if steps > 0:
                    a ^= 1
                    self._func_phases(a, b)
                    run(0.002)
                    b = a
                    self._func_phases(a, b)
                else:
                    b ^= 1
                    self._func_phases(a, b)
                    run(0.002)
                    a = b
                    self._func_phases(a, b)
                run(0.002)
            return
        addr = ENCODER_TCNT[name]
        v = (((self.io[addr] << 8) | self.io[addr + 1]) + steps) & 0xFFFF
        self.io[addr] = v >> 8
        self.io[addr + 1] = v & 0xFF
        # TSR.TCFD (bit 7) is the count-direction flag; the firmware takes the
        # direction from it and only the magnitude from TCNT.
        tsr = addr - 1
        self.io[tsr] = (self.io[tsr] | 0x80) if steps > 0 else (self.io[tsr] & 0x7F)

    def _func_phases(self, a, b):
        v = self.pins.get(0xFFFF40, 0xFF) & 0x3F
        self.pins[0xFFFF40] = v | (a << 7) | (b << 6)
        self.irq_pin(7, a)

    def _irq_sense(self, n):
        """ISCR sense field of IRQn: 0 low level, 1 falling, 2 rising, 3 both edges."""
        base = 0xFFFD6A if n < 8 else 0xFFFD68
        w = (self.io.get(base, 0) << 8) | self.io.get(base + 1, 0)
        return w >> (2 * (n & 7)) & 3

    def irq_pin(self, n, level):
        """Drive external IRQn pin; an edge of the kind selected in ISCR latches
        the request flag in ISR.  (Low-level sense is treated as falling edge.)"""
        level = int(bool(level))
        old = self.irq_pins >> n & 1
        self.irq_pins = (self.irq_pins & ~(1 << n)) | (level << n)
        sense = self._irq_sense(n)
        fall, rise = old and not level, level and not old
        if (fall and sense != 2) or (rise and sense >= 2):
            a = 0xFFFF37 if n < 8 else 0xFFFF36
            self.io[a] = self.io.get(a, 0) | (1 << (n & 7))

    # ---- run loop -----------------------------------------------------
    def step(self, n=2000):
        cpu = self.cpu
        if self.held:                      # time passes, nothing else does
            self.insns += n
            return
        if not self.sleeping:
            flags = cpu.step(n)
            if flags & 1:
                reason, sig, _ = cpu.halt_info()
                if bytes(cpu.mem[cpu.pc:cpu.pc + 2]) == SLEEP_OP:
                    self.sleeping = True
                else:
                    self.stopped = f"halt sig={sig} pc={cpu.pc:06x} op={bytes(cpu.mem[cpu.pc:cpu.pc+4]).hex()}"
        else:
            flags = cpu.step(0)
        self.insns += n
        # The tick and the interrupt offer below do nothing unless a request is
        # pending, a deadline has passed, the firmware wrote to a serial port
        # or the watchdog (_dirty) or changed another register the tick reads
        # (flags), or something was fed in from outside (_dirty).  Skipping
        # them otherwise leaves every state the same.
        if not (flags or self._dirty or self.irq.pending) and self.insns / IPS < self._due:
            return
        self._dirty = False
        self._tick_devices()
        cpu.watch_sync()
        due = min(self.timers.values(), default=INF)
        for s in self.sci.values():
            t = s.deadline()
            if t < due:
                due = t
        self._due = due
        vec, prio = self.irq.best()
        if vec is not None:
            if prio > (cpu.reg(EXR) & 7):
                if self.sleeping:
                    cpu.set_reg(PC, cpu.pc + 2)
                    self.sleeping = False
                cpu.interrupt(vec, prio=prio)
                if 64 <= vec < 80 and self._irq_sense(vec - 64):
                    # edge-sensed IRQn: the flag clears itself when the
                    # interrupt is accepted
                    n = vec - 64
                    a = 0xFFFF37 if n < 8 else 0xFFFF36
                    self.io[a] = self.io.get(a, 0) & ~(1 << (n & 7))
                    self.irq.pending.discard(vec)
                if not 64 <= vec < 80 and vec not in (v for s in self.sci.values() for v in range(s.vec, s.vec + 4)):
                    self.irq.pending.discard(vec)

    def save_nvram(self):
        if self.nvram_path:
            open(self.nvram_path, "wb").write(bytes(self.nvram))

    def run(self, seconds):
        end = self.now + seconds
        while self.now < end and not self.stopped:
            self.step()
        return self.stopped
