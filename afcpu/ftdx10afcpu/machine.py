"""FTDX10 "FFT CPU" (Renesas RX651, firmware AFCPU): CPU core + on-chip peripherals.

Modelled: clock-stable flags, interrupt controller (IR/IER/IPR), the three
timers the firmware starts (TPU3, MTU0, MTU1 through the software-configurable
interrupt tables), and SCI1.  Everything else is a register store."""
import collections
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "rx"))
from rx import RX, load_srec, PC, PSW           # noqa: E402

IPS = 100_000_000          # the RX651 runs at 120 MHz; its 12 kHz sample interrupt needs the headroom
PCLKA = 110_592_000        # MTU clock
PCLKB = 55_296_000         # TPU / SCI clock (BRR 0x2C -> 38400 baud)
OSCOVFSR = 0x8003C
IR, IER, IPR, DMRSR = 0x87000, 0x87200, 0x87300, 0x87400
DMAC, DMAST = 0x82000, 0x82200
SLIBR, SLIAR = 0x87700, 0x87900       # software-configurable interrupt source tables
CORE_STEPPED, CORE_WAIT = 1, 4

# (name, start-register addr, start bit, base, TIER offset, TGRA offset, clock, table, source number)
TIMERS = (
    ("tpu0", 0x88100, 0, 0x88110, 4, 8, PCLKB, SLIBR, 15),
    ("tpu1", 0x88100, 1, 0x88120, 4, 8, PCLKB, SLIBR, 20),
    ("tpu2", 0x88100, 2, 0x88130, 4, 8, PCLKB, SLIBR, 24),
    ("tpu3", 0x88100, 3, 0x88140, 4, 8, PCLKB, SLIBR, 28),
    ("mtu0", 0xC1280, 0, 0xC1300, 4, 8, PCLKA, SLIAR, 1),
    ("mtu1", 0xC1280, 1, 0xC1380, 4, 8, PCLKA, SLIAR, 8),
    ("mtu2", 0xC1280, 2, 0xC1400, 4, 8, PCLKA, SLIAR, 12),
)
PRESCALE = (1, 4, 16, 64)


def default_adc_source(unit, ch, n, rate=10240.0):
    """Synthetic input: two tones around mid-scale (stands in for receiver audio)."""
    t = n / rate
    return int(2048 + 600 * math.sin(2 * math.pi * 1000 * t) + 300 * math.sin(2 * math.pi * 2400 * t))


class SCI:
    """RX SCI channel: SMR BRR SCR TDR SSR RDR SCMR SEMR at base+0..7."""

    def __init__(self, m, base, vec_rxi):
        self.m, self.base, self.vec = m, base, vec_rxi
        self.rx = collections.deque()
        self.rdr = 0
        self.rdrf = False
        self.on_tx = None
        self.tx_log = bytearray()
        self.tx_ready_at = 0.0
        self.rx_ready_at = 0.0
        self.tdre = True

    def baud(self):
        io = self.m.io
        n = io.get(self.base, 0) & 3
        return PCLKB / (32 * (4 ** n) * (io.get(self.base + 1, 0xFF) + 1))

    def feed(self, data):
        self.rx.extend(data)

    def read(self, reg):
        if reg == 4:
            return (0x80 if self.tdre else 0) | (0x40 if self.rdrf else 0) | (0x04 if self.tdre else 0)
        if reg == 5:
            self.rdrf = False
            return self.rdr
        return self.m.io.get(self.base + reg, 0)

    def write(self, reg, v):
        io = self.m.io
        if reg == 3:
            self.tx_log.append(v)
            if self.on_tx:
                self.on_tx(v)
            self.tdre = False
            self.tx_ready_at = self.m.now + 10.0 / self.baud()
            return
        old = io.get(self.base + reg, 0)
        io[self.base + reg] = v
        if reg == 2 and v & 0x80 and not old & 0x80 and self.tdre:
            self.m.raise_irq(self.vec + 1)          # TXI on TIE 0->1 with empty TDR

    def tick(self, now):
        scr = self.m.io.get(self.base + 2, 0)
        if not self.tdre and now >= self.tx_ready_at:
            self.tdre = True
            if scr & 0x80:
                self.m.raise_irq(self.vec + 1)
        if self.rx and not self.rdrf and scr & 0x10 and now >= self.rx_ready_at:
            self.rdr = self.rx.popleft()
            self.rdrf = True
            self.rx_ready_at = now + 10.0 / self.baud()
            if scr & 0x40:
                self.m.raise_irq(self.vec)


class AfCpuMachine:
    def __init__(self, srec_path, trace=False):
        self.io = {}
        self.trace = trace
        self._seen = set()
        self.read_counts = collections.Counter()
        self.insns = 0
        self.stopped = None
        self.waiting = False
        self.timers = {}
        self.irq_counts = collections.Counter()
        self._pending = set()
        self._vectors = {}                       # (table, source) -> vector, see _vector_for
        self.dma_counts = collections.Counter()
        self.cpu = RX(self._io_read, self._io_write)
        for addr, data in load_srec(srec_path):
            self.cpu.load(addr, data)
        self.cpu.hook(0x80000, 0x100000)
        self.cpu.reset()
        self.sci1 = SCI(self, 0x8A020, 60)
        self.sample_no = [0, 0]
        self.adc_source = default_adc_source     # callable(unit, channel, n) -> 12-bit sample
        self.on_spi = None                       # callable(value, size) for each RSPI0 frame sent
        self.spi_words = 0
        self._spi_credit = 0.0
        self.on_spi_block = None                 # callable() when a DMA block of frames has gone out

    @property
    def now(self):
        return self.insns / IPS

    # ---- I/O ----------------------------------------------------------
    def _rb(self, a):
        if 0x8A020 <= a < 0x8A028:
            return self.sci1.read(a - 0x8A020)
        if a == 0x82204:
            # DMIST: which of DMAC4-7 have an end/escape flag pending in DMSTS
            return sum(1 << ch for ch in range(4, 8) if self.io.get(DMAC + 0x40 * ch + 0x1E, 0) & 0x11)
        if a == OSCOVFSR:
            # each oscillator reports stable as soon as its stop bit is clear
            g = self.io.get
            return ((~g(0x80032, 1) & 1) | ((~g(0x80033, 1) & 1) << 1) | ((~g(0x8002A, 1) & 1) << 2)
                    | ((~g(0x80036, 0) & 1) << 3) | ((~g(0x80035, 1) & 1) << 4))
        return self.io.get(a, 0)

    def _io_read(self, addr, size):
        v = 0
        for i in range(size):
            v |= self._rb(addr + i) << (8 * i)
        self.read_counts[addr] += 1
        if self.trace and ("R", addr) not in self._seen:
            self._seen.add(("R", addr))
            print(f"[af-io] R{size} {addr:06x} -> {v:x} pc={self.cpu.pc:08x}", file=sys.stderr)
        return v

    def _io_write(self, addr, size, val):
        if self.trace and ("W", addr) not in self._seen:
            self._seen.add(("W", addr))
            print(f"[af-io] W{size} {addr:06x} <- {val:x} pc={self.cpu.pc:08x}", file=sys.stderr)
        if addr + size > SLIBR and addr < SLIAR + 0x100:
            self._vectors.clear()                    # the source tables: forget cached lookups
        for i in range(size):
            a = addr + i
            b = (val >> (8 * i)) & 0xFF
            if 0x8A020 <= a < 0x8A028:
                self.sci1.write(a - 0x8A020, b)
            elif a == 0xD0100:                       # RSPI0 SPCR
                self.io[a] = b
            elif addr == 0xD0104:                    # RSPI0 SPDR: a frame goes out
                if i == 0:
                    self.spi_words += 1
                    if self.on_spi:
                        self.on_spi(val, size)
            elif IR <= a < IR + 256:
                self.io[a] = self.io.get(a, 0) & b       # IR flags: only 0 can be written
            else:
                self.io[a] = b

    # ---- A/D and RSPI ------------------------------------------------
    def _adc_sample(self, unit):
        """One scan of an S12AD unit: load its data registers from the sample
        source and request its scan-end interrupt (S12ADI / S12ADI1)."""
        self.sample_no[unit] += 1
        base = 0x89020 + 0x100 * unit
        for ch in range(8):
            v = self.adc_source(unit, ch, self.sample_no[unit]) & 0xFFF
            self.io[base + 2 * ch] = v & 0xFF
            self.io[base + 2 * ch + 1] = v >> 8
        vec = self._vector_for(SLIBR, 64 if unit == 0 else 68)
        if vec is not None:
            self.raise_irq(vec)

    def _rspi_tick(self):
        """RSPI0 as master: while enabled with the transmit interrupt on, keep
        asking for data (SPTI0, vector 39 -- normally served by DMAC3)."""
        spcr = self.io.get(0xD0100, 0)
        if not (spcr & 0x40 and spcr & 0x20):
            self._spi_credit = 0.0
            return
        # pace by the SPI bit rate: PCLKA / (2 * (SPBR + 1) * 2^BRDV), 16-bit frames
        spcmd = self.io.get(0xD0110, 0)
        rate = PCLKA / (2 * (self.io.get(0xD010A, 0) + 1) * (1 << ((spcmd >> 2) & 3))) / 16
        self._spi_credit = min(self._spi_credit + rate * 5000 / IPS, 64.0)
        # After a block completes, hold off until the CPU has serviced the DMAC
        # end interrupt (it re-points the channel at the next buffer).
        while self._spi_credit >= 1.0 and not self.io.get(IR + 123, 0):
            self._spi_credit -= 1.0
            self.raise_irq(39)

    # ---- interrupts ---------------------------------------------------
    def raise_irq(self, vec):
        """Peripheral interrupt request: feeds a DMAC channel if one is set up
        for this vector, otherwise latches the IR flag for the CPU."""
        if not self._dma_request(vec):
            self.io[IR + vec] = 1
            self._pending.add(vec)

    # ---- DMAC ---------------------------------------------------------
    def _r(self, a, n):
        g = self.io.get
        if n == 2:
            return g(a, 0) | g(a + 1, 0) << 8
        if n == 4:
            return g(a, 0) | g(a + 1, 0) << 8 | g(a + 2, 0) << 16 | g(a + 3, 0) << 24
        return sum(g(a + i, 0) << (8 * i) for i in range(n))

    def _w(self, a, n, v):
        for i in range(n):
            self.io[a + i] = (v >> (8 * i)) & 0xFF

    def _dma_request(self, vec):
        if not self.io.get(DMAST, 0) & 1:
            return False
        hit = False
        for ch in range(8):
            base = DMAC + 0x40 * ch
            if not self.io.get(base + 0x1C, 0) & 1 or self.io.get(DMRSR + 4 * ch, 0) != vec:
                continue
            hit = True
            self.dma_counts[ch] += 1
            tmd, amd = self._r(base + 0x10, 2), self._r(base + 0x14, 2)
            size = 1 << ((tmd >> 8) & 3)
            src, dst = self._r(base, 4), self._r(base + 4, 4)
            self._mem_write(dst, size, self._mem_read(src, size))
            sm, dm = (amd >> 14) & 3, (amd >> 6) & 3
            src += size if sm == 2 else -size if sm == 3 else 0
            dst += size if dm == 2 else -size if dm == 3 else 0
            cra = self._r(base + 8, 4)
            count = ((cra & 0xFFFF) - 1) & 0xFFFF
            if count == 0:
                mode, total = tmd >> 14, cra >> 16
                if mode == 1:                       # repeat: rewind the repeat-side address
                    count = total
                    if (tmd >> 12) & 3 == 0:
                        dst -= size * total if dm == 2 else -size * total if dm == 3 else 0
                    elif (tmd >> 12) & 3 == 1:
                        src -= size * total if sm == 2 else -size * total if sm == 3 else 0
                    dmint = self.io.get(base + 0x13, 0)
                    if dmint & 0x04:                # RPTIE: stop at the end of the repeat size
                        self.io[base + 0x1C] = 0
                        self.io[base + 0x1E] = self.io.get(base + 0x1E, 0) | 0x01      # DMSTS.ESIF
                elif mode == 0:
                    self.io[base + 0x1C] = 0        # normal: transfer ends
                    self.io[base + 0x1E] = self.io.get(base + 0x1E, 0) | 0x10          # DMSTS.DTIF
                if self.io.get(base + 0x13, 0) & 0x1C:
                    self.io[IR + 120 + min(ch, 4)] = 1
                    self._pending.add(120 + min(ch, 4))
                if vec == 39 and self.on_spi_block:
                    self.on_spi_block()
            self._w(base, 4, src)
            self._w(base + 4, 4, dst)
            self._w(base + 8, 4, (cra & 0xFFFF0000) | count)
        return hit

    def _mem_read(self, a, n):
        if 0x80000 <= a < 0x100000:
            return self._io_read(a, n)
        return int.from_bytes(self.cpu.peek(a, n), "little")

    def _mem_write(self, a, n, v):
        if 0x80000 <= a < 0x100000:
            self._io_write(a, n, v)
        else:
            self.cpu.load(a, v.to_bytes(n, "little"))

    def _vector_for(self, table, source):
        key = (table, source)
        if key in self._vectors:
            return self._vectors[key]
        found = None
        for vec in range(128, 256):
            if self.io.get(table + vec, 0) == source:
                found = vec
                break
        self._vectors[key] = found
        return found

    def _deliver(self):
        """Hand the highest-priority enabled request to the CPU, if it will take it."""
        io = self.io
        best, bp = None, 0
        for vec in list(self._pending):
            if not io.get(IR + vec):
                self._pending.discard(vec)
            elif io.get(IER + (vec >> 3), 0) >> (vec & 7) & 1:
                p = io.get(IPR + vec, 0) & 15
                if p > bp:
                    best, bp = vec, p
        if best is None:
            return False
        self.waiting = False
        if self.cpu.interrupt(best, bp):
            io[IR + best] = 0
            self._pending.discard(best)
            self.irq_counts[best] += 1
            return True
        return False

    def _offerable(self):
        """Whether _deliver would have a request to offer (the CPU may still mask it)."""
        io = self.io
        for vec in self._pending:
            if io.get(IR + vec) and io.get(IER + (vec >> 3), 0) >> (vec & 7) & 1 and io.get(IPR + vec, 0) & 15:
                return True
        return False

    # ---- devices ------------------------------------------------------
    def _tick(self):
        now = self.now
        io = self.io
        for name, start, bit, base, tier, tgra, clk, table, source in TIMERS:
            if not io.get(start, 0) >> bit & 1:
                self.timers.pop(name, None)
                continue
            period = ((io.get(base + tgra, 0) | (io.get(base + tgra + 1, 0) << 8)) + 1) \
                * PRESCALE[io.get(base, 0) & 3] / clk
            period = max(period, 50e-6)
            t = self.timers.get(name)
            if t is None:
                self.timers[name] = t = now + period
            fired = 0
            while now >= t and fired < 64:
                t += period
                fired += 1
                if name == "tpu0":
                    self._adc_sample(0)             # TPU0 compare match starts an A/D unit 0 scan
                elif name == "mtu2":
                    self._adc_sample(1)             # MTU2 compare match starts unit 1 (ADSTRGR.TRSA = 3)
                if io.get(base + tier, 0) & 1 or name in ("tpu0", "tpu1"):
                    vec = self._vector_for(table, source)
                    if vec is not None:
                        self.raise_irq(vec)
            self.timers[name] = t if fired < 64 else now + period
        self._rspi_tick()
        self.sci1.tick(now)

    def step(self, n=5000, chunk=250):
        """Run n instructions, offering pending interrupts every `chunk` so a
        12 kHz sample interrupt does not starve the slower timers."""
        done = 0
        cpu = self.cpu
        while done < n and not self.stopped:
            if not self.waiting:
                if self._pending and self._offerable():
                    cpu.run(chunk)
                else:
                    # Nothing to offer the CPU, and only an I/O access can change
                    # that before the next tick: let the core run chunk after
                    # chunk and come back after the first one that made one.
                    done += cpu.run_chunks(n - done, chunk) - chunk
                res = cpu.last_result
                if res == CORE_WAIT:
                    self.waiting = True
                elif res != CORE_STEPPED:
                    self.stopped = f"core stop code {res:#x} at pc={self.cpu.pc:08x}"
            done += chunk
            if self._pending:
                self._deliver()
            elif self.waiting:
                break
        self.insns += n
        self._tick()
        if self._pending:
            self._deliver()

    def run(self, seconds):
        end = self.now + seconds
        while self.now < end and not self.stopped:
            self.step()
        return self.stopped
