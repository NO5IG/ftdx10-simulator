"""The IF DSP: a TMS320C6746 running FTDX10_IFDSP_V0120.

Peripherals are modelled only as far as the firmware uses them.  Anything not
handled reads back what was last written (zero if nothing) and is counted in
`unknown`, so missing devices show up instead of failing silently."""
import collections
import heapq
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "c6x"))
import ais
from c6x import C6x, STOP_TRAP, STOP_BUDGET, STOP_REQUEST

ROOT = os.path.dirname(os.path.dirname(HERE))
FIRMWARE = os.path.join(ROOT, "decoded/FTDX10_IFDSP_V0120.bin")
PRE = os.path.join(os.path.dirname(HERE), "c6x", "ifdsp.pre")


# Sample rate of both the codec port (McASP0) and the IF ports (McBSP0/1).
# Worked out from the firmware: its oscillators step in units of rate / 7200,
# and MAIN programs them in units of 10 Hz (carrier offset 150 = 1500 Hz, CW
# pitch 70 = 700 Hz), which makes the rate 72 kHz.  That is also the 18.432 MHz
# codec clock on the block diagram divided by 256.
SAMPLE_RATE = 72000


class Device:
    """A block of registers at [base, base+size)."""
    name = "dev"

    def __init__(self, machine, base, size):
        self.m, self.base, self.size = machine, base, size
        self.r = {}

    def read(self, off, size):
        return self.r.get(off, 0)

    def write(self, off, size, val):
        self.r[off] = val


class PSC(Device):
    """Power and sleep controller: module state follows what MDCTL asks for as
    soon as the transition is started through PTCMD."""
    name = "psc"

    def read(self, off, size):
        if off == 0x128:                                   # PTSTAT: no transition in progress
            return 0
        if 0x800 <= off < 0xA00:                           # MDSTATn
            return (self.r.get(off + 0x200, 0) & 0x1F) | 0x1E00 if self.r.get(off + 0x200) is not None else 0
        return self.r.get(off, 0)


class Store(Device):
    """Registers that only need to read back what was written."""
    name = "store"


class INTC(Device):
    """DSP interrupt controller (0x01800000): system events 4-127 are routed
    to CPU interrupts 4-15 through INTMUX1-3.  The event combiner is not used
    by this firmware and not modelled."""
    name = "intc"

    def __init__(self, machine, base=0x01800000):
        super().__init__(machine, base, 0x200)
        self.flags = [0, 0, 0, 0]
        self.mux = [0] * 16                                 # CPU interrupt -> event number
        self.counts = collections.Counter()

    def read(self, off, size):
        if off < 0x10:
            return self.flags[off >> 2]
        return self.r.get(off, 0)

    def write(self, off, size, val):
        self.r[off] = val
        if 0x40 <= off < 0x50:                              # EVTCLR
            self.flags[(off - 0x40) >> 2] &= ~val
        elif 0x20 <= off < 0x30:                            # EVTSET
            for b in range(32):
                if val >> b & 1:
                    self.event((off - 0x20) * 8 + b)
        elif off in (0x104, 0x108, 0x10C):
            first = 4 + (off - 0x104)
            for k in range(4):
                self.mux[first + k] = val >> (8 * k) & 0x7F

    def event(self, n):
        self.flags[n >> 5] |= 1 << (n & 31)
        self.counts[n] += 1
        for cpu_int in range(4, 16):
            if self.mux[cpu_int] == n:
                self.m.cpu.irq(cpu_int)


class EDMA(Device):
    """EDMA3 channel controller 0 (0x01C00000), as used here: A-synchronised
    transfers started by peripheral events, linking, and completion interrupts
    to shadow region 1 (system event 8)."""
    name = "edma"
    EVT_REGION1 = 8

    def __init__(self, machine, base=0x01C00000):
        super().__init__(machine, base, 0x8000)
        self.param = bytearray(0x1000)                      # 128 sets of 32 bytes at 0x4000
        self.eer = 0                                        # event enable
        self.ier = 0
        self.ipr = 0
        self.er = 0
        self.completed = collections.Counter()

    # global registers at 0x1000 and the same layout per shadow region at 0x2000 + 0x200 * n
    def _reg(self, off):
        if 0x1000 <= off < 0x1100:
            return off - 0x1000
        if 0x2000 <= off < 0x3000:
            return (off - 0x2000) & 0x1FF
        return None

    def read(self, off, size):
        if 0x4000 <= off < 0x5000:
            return int.from_bytes(self.param[off - 0x4000:off - 0x4000 + size], "little")
        g = self._reg(off)
        if g == 0x00: return self.er
        if g == 0x20: return self.eer
        if g == 0x50: return self.ier
        if g == 0x68: return self.ipr
        return self.r.get(off, 0)

    def write(self, off, size, val):
        if 0x4000 <= off < 0x5000:
            self.param[off - 0x4000:off - 0x4000 + size] = val.to_bytes(size, "little")
            return
        self.r[off] = val
        g = self._reg(off)
        if g == 0x28: self.eer &= ~val                      # EECR
        elif g == 0x30: self.eer |= val                     # EESR
        elif g == 0x58: self.ier &= ~val                    # IECR
        elif g == 0x60: self.ier |= val                     # IESR
        elif g == 0x70: self.ipr &= ~val                    # ICR
        elif g == 0x08: self.er &= ~val                     # ECR
        elif g == 0x78:                                     # IEVAL: re-raise if still pending
            if self.ipr & self.ier:
                self.m.intc.event(self.EVT_REGION1)

    def _set(self, n):
        return [int.from_bytes(self.param[32 * n + 4 * k:32 * n + 4 * k + 4], "little") for k in range(8)]

    def _put(self, n, words):
        for k, w in enumerate(words):
            self.param[32 * n + 4 * k:32 * n + 4 * k + 4] = (w & 0xFFFFFFFF).to_bytes(4, "little")

    def enabled(self, ch):
        return bool(self.eer >> ch & 1)

    def event(self, ch, data=None, count=1):
        """`count` events on channel `ch`.  If `data` is given it replaces what
        would be read from the source address (a peripheral data register);
        returns the bytes written to a peripheral destination."""
        if not self.enabled(ch):
            return b""
        out = bytearray()
        cpu = self.m.cpu
        pos = 0
        while count > 0:
            opt, src, abcnt, dst, bidx, link, cidx, ccnt = self._set(ch)
            acnt, bcnt = abcnt & 0xFFFF, abcnt >> 16
            if not acnt or not bcnt or not ccnt:
                break
            sb, db = bidx & 0xFFFF, bidx >> 16
            sb = sb - 0x10000 if sb & 0x8000 else sb
            db = db - 0x10000 if db & 0x8000 else db
            to_ram = self.m.is_ram(dst)
            # Move as many arrays at once as the block has left, when source and
            # destination are either fixed (a peripheral register) or contiguous.
            n = min(count, bcnt) if (data is not None or sb == acnt) and (db == acnt or not to_ram) else 1
            size = n * acnt
            if data is not None:
                chunk = bytes(data[pos:pos + size]).ljust(size, b"\0")
                pos += size
            else:
                chunk = cpu.read(src, size)
            if to_ram:
                cpu.write(dst, chunk)
            else:
                out += chunk
            count -= n
            src = (src + n * sb) & 0xFFFFFFFF
            dst = (dst + n * db) & 0xFFFFFFFF
            bcnt -= n
            if bcnt == 0:
                ccnt -= 1
                bcnt = link >> 16                           # BCNTRLD
            if ccnt == 0:
                self.completed[ch] += 1
                if opt >> 20 & 1:                           # TCINTEN
                    self.ipr |= 1 << (opt >> 12 & 0x3F)
                    if self.ipr & self.ier:
                        self.m.intc.event(self.EVT_REGION1)
                nxt = link & 0xFFFF
                if nxt == 0xFFFF:
                    self._put(ch, [0] * 8)
                else:
                    self._put(ch, self._set((nxt - 0x4000) // 32 if nxt >= 0x4000 else nxt // 32))
            else:
                self._put(ch, [opt, src, bcnt << 16 | acnt, dst, bidx & 0xFFFFFFFF, link, cidx, ccnt])
        return bytes(out)


class McASP(Device):
    """McASP0 (0x01D00000) with its FIFO (0x01D01000).  Once the firmware has
    released the transmit and receive state machines, sample words move in
    blocks through EDMA channels 0 (receive) and 1 (transmit): `source(n)`
    supplies n received 32-bit words, `sink(words)` takes the transmitted ones."""
    name = "mcasp"
    GBLCTL, RSTAT, XSTAT = 0x44, 0x80, 0xC0
    RUNNING = 0x0808                                        # RSMRST | XSMRST

    def __init__(self, machine, base=0x01D00000, rate=SAMPLE_RATE, slots=2, block_frames=24):
        super().__init__(machine, base, 0x3000)
        self.rate, self.slots, self.block_frames = rate, slots, block_frames
        self.source = lambda n: bytes(4 * n)
        self.sink = None
        self.blocks = 0
        self._armed = False

    def read(self, off, size):
        if off in (0x60, 0xA0):
            return self.r.get(self.GBLCTL, 0)
        return self.r.get(off, 0)

    def write(self, off, size, val):
        if off in (self.RSTAT, self.XSTAT):                 # write 1 to clear
            self.r[off] = self.r.get(off, 0) & ~val
            return
        if off in (0x60, 0xA0):                             # RGBLCTL / XGBLCTL: one half of GBLCTL
            mask = 0x1F if off == 0x60 else 0x1F00
            self.r[self.GBLCTL] = (self.r.get(self.GBLCTL, 0) & ~mask) | (val & mask)
        else:
            self.r[off] = val
        if not self._armed and self.r.get(self.GBLCTL, 0) & self.RUNNING == self.RUNNING:
            self._armed = True
            self.m.after(self.period, self._block)

    @property
    def period(self):
        return self.block_frames / self.rate

    def _block(self):
        if self.r.get(self.GBLCTL, 0) & self.RUNNING != self.RUNNING:
            self._armed = False
            return
        n = self.block_frames * self.slots
        edma = self.m.edma
        out = edma.event(1, count=n)                        # transmit: memory -> XBUF
        if out and self.sink:
            self.sink(out)
        edma.event(0, data=self.source(n), count=n)         # receive: RBUF -> memory
        self.blocks += 1
        self.m.after(self.period, self._block)


class McBSP(Device):
    """A McBSP used in one direction through its FIFO and a DMA channel, clocked
    from outside (by the SDR module).  The firmware sets 32-bit words, one per
    frame.  McBSP0 receives on DMA channel 2, McBSP1 transmits on channel 5;
    both move 24 words per DMA block."""
    name = "mcbsp"
    SPCR = 0x08

    def __init__(self, machine, base, channel, transmit, rate=SAMPLE_RATE, block_words=24):
        super().__init__(machine, base, 0x800)
        self.channel, self.transmit = channel, transmit
        self.rate, self.block_words = rate, block_words
        self.enable_bit = 0x10000 if transmit else 0x1      # XRST / RRST
        self.source = lambda n: bytes(4 * n)                # received words, little endian
        self.sink = None
        self.blocks = 0
        self._armed = False

    def write(self, off, size, val):
        self.r[off] = val
        if off == self.SPCR and val & self.enable_bit and not self._armed:
            self._armed = True
            self.m.after(self.period, self._block)

    @property
    def period(self):
        return self.block_words / self.rate

    def _block(self):
        if not self.r.get(self.SPCR, 0) & self.enable_bit:
            self._armed = False
            return
        if self.transmit:
            out = self.m.edma.event(self.channel, count=self.block_words)
            if out and self.sink:
                self.sink(out)
        else:
            self.m.edma.event(self.channel, data=self.source(self.block_words), count=self.block_words)
        self.blocks += 1
        self.m.after(self.period, self._block)


class GPIO(Device):
    """GPIO (0x01E26000).  Outputs read back; `inputs[bank pair]` gives the pin
    levels seen on IN_DATA.  The firmware samples GP6[10] every sample block and
    blanks its IF input while it is low, and also reads GP6[11]; both come from
    the SDR module and are held high here (taken to mean "data valid")."""
    name = "gpio"
    IN_DATA = {0x20: 0, 0x48: 1, 0x70: 2, 0x98: 3, 0xC0: 4}

    def __init__(self, machine, base=0x01E26000):
        super().__init__(machine, base, 0x1000)
        self.inputs = {3: 0x0C00}

    def read(self, off, size):
        if off in self.IN_DATA:
            pair = self.IN_DATA[off]
            direction = self.r.get(off - 0x10, 0)           # DIR: 1 = input
            return (self.inputs.get(pair, 0) & direction) | (self.r.get(off - 0x0C, 0) & ~direction)
        return self.r.get(off, 0)

    def write(self, off, size, val):
        if off in (0x18, 0x40, 0x68, 0x90, 0xB8):           # SET_DATA
            self.r[off - 4] = self.r.get(off - 4, 0) | val
        elif off in (0x1C, 0x44, 0x6C, 0x94, 0xBC):         # CLR_DATA
            self.r[off - 8] = self.r.get(off - 8, 0) & ~val
        else:
            self.r[off] = val


class UART(Device):
    """16550-style UART (UART0 at 0x01C42000, system event 38): the DSP's link to MAIN."""
    name = "uart"
    RBR, IER, IIR, LCR, LSR = 0x00, 0x04, 0x08, 0x0C, 0x14

    def __init__(self, machine, base=0x01C42000, event=38, baud=38400):
        super().__init__(machine, base, 0x1000)
        self.event, self.baud = event, baud
        self.rx = collections.deque()
        self.rbr = None                                     # byte waiting in the receive register
        self.on_tx = None
        self.tx_log = bytearray()
        self.rx_log = bytearray()
        self._rx_due = False
        self._thre_pending = False

    def feed(self, data):
        self.rx.extend(data)
        self.rx_log += bytes(data)
        self._pump()

    def _pump(self):
        if self.rbr is None and self.rx and not self._rx_due:
            self._rx_due = True
            self.m.after(10.0 / self.baud, self._deliver)

    def _deliver(self):
        self._rx_due = False
        if self.rbr is None and self.rx:
            self.rbr = self.rx.popleft()
            self._irq()

    def _irq(self):
        ier = self.r.get(self.IER, 0)
        if (ier & 1 and self.rbr is not None) or (ier & 2 and self._thre_pending):
            self.m.intc.event(self.event)

    def read(self, off, size):
        if off == self.RBR:
            if self.r.get(self.LCR, 0) & 0x80:
                return self.r.get(0x20, 0)
            v, self.rbr = self.rbr, None
            self._pump()
            return v or 0
        if off == self.IIR:
            ier = self.r.get(self.IER, 0)
            if ier & 1 and self.rbr is not None:
                return 0x04                                 # received data available
            if ier & 2 and self._thre_pending:
                self._thre_pending = False
                return 0x02                                 # transmitter holding register empty
            return 0x01                                     # nothing pending
        if off == self.LSR:
            return 0x60 | (1 if self.rbr is not None else 0)
        return self.r.get(off, 0)

    def write(self, off, size, val):
        if off == self.RBR and not self.r.get(self.LCR, 0) & 0x80:
            self.tx_log.append(val & 0xFF)
            if self.on_tx:
                self.on_tx(val & 0xFF)
            self._thre_pending = True
            self.m.after(10.0 / self.baud, self._irq)
            return
        self.r[off] = val
        if off == self.IER:
            if val & 2:
                self._thre_pending = True
            self._irq()


class DspMachine:
    # Core clock.  Inferred, not read off the board: the firmware programs UART0
    # with divisor 300 at 16x oversampling, which gives the 38400 baud of MAIN's
    # link if the UART clock (half the core clock) is 184.32 MHz.
    CPU_HZ = 368_640_000

    def __init__(self, trace=False):
        self.trace = trace
        self.io = {}
        self.unknown = collections.OrderedDict()            # (kind, addr) -> [count, last value, pc]
        self.devices = []
        self.cpu = C6x(self._read, self._write)
        c = self.cpu
        c.add_ram(0x11800000, 0x40000)                      # L2
        c.alias(0x00800000, 0x11800000)
        c.add_ram(0x11F00000, 0x8000)                       # L1D
        c.alias(0x00F00000, 0x11F00000)
        c.add_ram(0x80000000, 0x20000)                      # shared RAM
        c.add_ram(0xC0000000, 0x4000000)                    # DDR
        raw = open(FIRMWARE, "rb").read()
        for a, d in ais.sections(raw):
            c.write(a, d)
        c.load_program(PRE)
        c.pc = ais.entry(raw)
        self._ram = [(0x11800000, 0x40000), (0x00800000, 0x40000), (0x11F00000, 0x8000), (0x00F00000, 0x8000),
                     (0x80000000, 0x20000), (0xC0000000, 0x4000000)]
        self._events = []                                   # (due cycle, sequence, callback)
        self._seq = 0
        self.psc0 = self.add(PSC(self, 0x01C10000, 0x1000))
        self.psc1 = self.add(PSC(self, 0x01E27000, 0x1000))
        self.intc = self.add(INTC(self))
        self.edma = self.add(EDMA(self))
        self.mcasp = self.add(McASP(self))
        self.uart = self.add(UART(self))
        self.gpio = self.add(GPIO(self))
        self.mcbsp0 = self.add(McBSP(self, 0x01D10000, channel=2, transmit=False))
        self.mcbsp1 = self.add(McBSP(self, 0x01D11000, channel=5, transmit=True))
        self.add(Store(self, 0x01C11000, 0x1000))           # PLL0
        self.add(Store(self, 0x01E1A000, 0x1000))           # PLL1
        self.add(Store(self, 0x01C14000, 0x1000))           # SYSCFG0 (pin multiplexing)
        self.add(Store(self, 0x01840000, 0x10000))          # cache control
        self.add(Store(self, 0x01F02000, 0x1000))           # eHRPWM1
        self.add(Store(self, 0x68000000, 0x100))            # EMIFA control

    def add(self, dev):
        self.devices.append(dev)
        return dev

    def _find(self, addr):
        for d in self.devices:
            if d.base <= addr < d.base + d.size:
                return d
        return None

    def _note(self, kind, addr, val):
        k = (kind, addr)
        e = self.unknown.get(k)
        if e is None:
            e = self.unknown[k] = [0, val, self.cpu.pc]
            if self.trace:
                print(f"[dsp-io] {kind} {addr:08x} {val:08x} pc={self.cpu.pc:08x}", file=sys.stderr)
        e[0] += 1
        e[1] = val

    def _read(self, addr, size):
        d = self._find(addr)
        if d:
            return d.read(addr - d.base, size) & 0xFFFFFFFF
        v = self.io.get(addr, 0)
        self._note("R", addr, v)
        return v

    def _write(self, addr, size, val):
        d = self._find(addr)
        if d:
            d.write(addr - d.base, size, val)
            return
        self.io[addr] = val
        self._note("W", addr, val)

    def is_ram(self, addr):
        return any(b <= addr < b + n for b, n in self._ram)

    @property
    def now(self):
        return self.cpu.cycles / self.CPU_HZ

    def after(self, seconds, fn):
        self._seq += 1
        heapq.heappush(self._events, (self.cpu.cycles + max(1, int(seconds * self.CPU_HZ)), self._seq, fn))
        self.cpu.lib.c6x_request_stop()                     # a device callback may shorten the current run

    def run(self, cycles):
        """Run for `cycles`, firing device events when they fall due."""
        end = self.cpu.cycles + cycles
        while self.cpu.cycles < end:
            while self._events and self._events[0][0] <= self.cpu.cycles:
                heapq.heappop(self._events)[2]()
            stop_at = min(end, self._events[0][0]) if self._events else end
            why = self.cpu.run(max(1, stop_at - self.cpu.cycles))
            if why not in (STOP_BUDGET, STOP_REQUEST):
                return why
        return STOP_BUDGET

    def report(self, limit=40, file=sys.stdout):
        for n, ((kind, addr), (count, val, pc)) in enumerate(self.unknown.items()):
            if n >= limit:
                print(f"... {len(self.unknown) - n} more", file=file)
                break
            print(f"{kind} {addr:08x} last={val:08x} x{count} first pc={pc:08x}", file=file)
