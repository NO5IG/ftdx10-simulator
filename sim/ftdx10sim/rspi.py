"""RZ/A1 RSPI (SPI master/slave) with an attachable peer."""
import collections

from .machine import Device

SPRIE, SPE, SPTIE, MSTR = 0x80, 0x40, 0x20, 0x08


class RSPI(Device):
    size = 0x100
    name = "RSPI"

    def __init__(self, channel, gic):
        self.ch = channel
        self.base = 0xE800C800 + 0x800 * channel
        self.irq_rx = 271 + 3 * channel
        self.irq_tx = 272 + 3 * channel
        self.gic = gic
        self.r = bytearray(0x40)
        self.rx = collections.deque()
        self.tx_log = bytearray()
        self.peer = None            # callable(tx_value, bits) -> rx_value   (we are master)
        self.tx_count = 0

    def slave_feed(self, data):
        """Peer (as master) clocks bytes into us."""
        self.rx.extend(data)
        self._irqs()

    def _irqs(self):
        cr = self.r[0]
        level = False
        if cr & SPE and cr & SPTIE:
            self.gic.raise_irq(self.irq_tx)
            level = True
        else:
            self.gic.clear_irq(self.irq_tx)
        if cr & SPE and cr & SPRIE and self.rx:
            self.gic.raise_irq(self.irq_rx)
            level = True
        else:
            self.gic.clear_irq(self.irq_rx)
        # the tick only has to repeat this while a request is asserted (the
        # GIC drops it when the CPU acknowledges it)
        self.tick_at = 0.0 if level else float("inf")

    def tick(self, now):
        if self.r[0] & SPE:
            self._irqs()
        else:
            self.tick_at = float("inf")     # until the control register is written

    def read(self, addr, size):
        off = addr - self.base
        if off == 0x03:                 # SPSR
            return 0x60 | (0x80 if self.rx else 0)
        if off == 0x04:                 # SPDR
            v = self.rx.popleft() if self.rx else 0
            self._irqs()
            return v
        if off == 0x22:                 # SPBFDR: T[11:8] R[5:0]
            return min(len(self.rx), 32)
        return int.from_bytes(self.r[off:off + size], 'little')

    def write(self, addr, size, value):
        off = addr - self.base
        if off == 0x04:
            self.tx_count += 1
            if len(self.tx_log) < 65536:
                self.tx_log += value.to_bytes(size, 'little')
            if self.r[0] & MSTR:
                resp = self.peer(value, size * 8) if self.peer else 0
                self.rx.append(resp & ((1 << size * 8) - 1))
            self._irqs()
            return
        if off == 0x03:
            return
        self.r[off:off + size] = value.to_bytes(size, 'little')
        self.tick_at = 0.0
        if off == 0x20 and value & 0x40:    # SPBFCR.RXRST
            self.rx.clear()
        if off == 0x00:
            self._irqs()
