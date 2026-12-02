"""RZ/A1 SCIF (UART with FIFO)."""
import collections
import sys

from .machine import Device

TIE, RIE, TE, RE = 0x80, 0x40, 0x20, 0x10
TEND, TDFE, RDF, DR = 0x40, 0x20, 0x02, 0x01
INF = float("inf")


class SCIF(Device):
    size = 0x100
    name = "SCIF"

    def __init__(self, channel, gic):
        self.ch = channel
        self.base = 0xE8007000 + 0x800 * channel
        self.irq_rx = 223 + 4 * channel
        self.irq_tx = 224 + 4 * channel
        self.gic = gic
        self.r = {}
        self.scr = 0
        self.rx = collections.deque()
        self.tx_log = bytearray()
        self.on_tx = None           # callback(byte)
        self.tx_q = collections.deque()     # written to the FIFO, not yet on the wire
        self.tx_done_at = 0.0               # when the byte being shifted out is complete
        self.fsr_clear = 0
        self._level = False                 # an interrupt request is asserted (see _irqs)

    def feed(self, data):
        self.rx.extend(data)
        self._irqs()

    def _irqs(self):
        level = False
        if self.scr & TIE and self.scr & TE:
            self.gic.raise_irq(self.irq_tx)
            level = True
        else:
            self.gic.clear_irq(self.irq_tx)
        if self.rx and self.scr & RIE and self.scr & RE:
            self.gic.raise_irq(self.irq_rx)
            level = True
        else:
            self.gic.clear_irq(self.irq_rx)
        # While a request is asserted the tick has to raise it again every
        # slice (the GIC drops it when the CPU acknowledges it).  Otherwise
        # there is nothing to do until the byte in the shifter is complete.
        self._level = level
        self.tick_at = 0.0 if level else self.tx_done_at if self.tx_q else INF

    P1_HZ = 64_000_000          # 384 MHz / 6: BRR 16 gives 117.6 kbaud for the 115.2 k link

    def byte_time(self):
        smr = self.r.get(0x00, 0)
        bits = 1 + (7 if smr & 0x40 else 8) + (1 if smr & 0x20 else 0) + (2 if smr & 0x08 else 1)
        baud = self.P1_HZ / (32 * 4 ** (smr & 3) * (self.r.get(0x04, 0) + 1))
        return bits / baud

    def tick(self, now):
        # A byte reaches the far end when its last bit has been sent, one byte
        # time after the shifter took it, and bytes follow one another at the
        # baud rate however fast the firmware filled the FIFO.
        while self.tx_q and now >= self.tx_done_at:
            b = self.tx_q.popleft()
            if self.tx_q:                   # the next byte starts straight away
                bt = self.byte_time()
                self.tx_done_at = max(self.tx_done_at, now - bt) + bt
            if self.on_tx:
                self.on_tx(b)
        self._irqs()

    def read(self, addr, size):
        off = addr - self.base
        if off == 0x08:
            return self.scr
        if off == 0x10:
            return TEND | TDFE | (RDF if self.rx else 0)
        if off == 0x14:
            v = self.rx.popleft() if self.rx else 0
            self._irqs()
            return v
        if off == 0x1C:
            return min(len(self.rx), 16)
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        if off == 0x08:
            self.scr = value
            self._irqs()
        elif off == 0x0C:
            b = value & 0xFF
            self.tx_log.append(b)
            if not self.tx_q:
                # the shifter is free (or will be at tx_done_at): this byte is
                # complete one byte time after it starts
                self.tx_done_at = max(self.tx_done_at, self.m.now) + self.byte_time()
            self.tx_q.append(b)
            if not self._level:
                self.tick_at = self.tx_done_at
        elif off == 0x10:
            pass
        else:
            self.r[off] = value
