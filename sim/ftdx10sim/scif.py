"""RZ/A1 SCIF (UART with FIFO)."""
import collections
import sys

from .machine import Device

TIE, RIE, TE, RE = 0x80, 0x40, 0x20, 0x10
TEND, TDFE, RDF, DR = 0x40, 0x20, 0x02, 0x01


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
        self.fsr_clear = 0

    def feed(self, data):
        self.rx.extend(data)
        self._irqs()

    def _irqs(self):
        if self.scr & TIE and self.scr & TE:
            self.gic.raise_irq(self.irq_tx)
        else:
            self.gic.clear_irq(self.irq_tx)
        if self.rx and self.scr & RIE and self.scr & RE:
            self.gic.raise_irq(self.irq_rx)
        else:
            self.gic.clear_irq(self.irq_rx)

    def tick(self, now):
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
            if self.on_tx:
                self.on_tx(b)
        elif off == 0x10:
            pass
        else:
            self.r[off] = value
