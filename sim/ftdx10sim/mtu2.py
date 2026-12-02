"""Minimal RZ/A1 MTU2: channel 1 as a periodic compare-match tick, rest is a register store."""
from .machine import Device
from .ostm import P0_HZ

PRESCALE_CH1 = {0: 1, 1: 4, 2: 16, 3: 64, 6: 256}


class MTU2(Device):
    base = 0xFCFF0000
    size = 0x500
    name = "MTU2"

    def __init__(self, gic):
        self.gic = gic
        self.r = {}
        self.next = None

    def read(self, addr, size):
        return self.r.get(addr - self.base, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        self.r[off] = value
        self.tick_at = 0.0                         # the period may have changed: look again
        if off in (0x280, 0x380, 0x388):
            self.next = None

    def _ch1_period(self):
        if not self.r.get(0x280, 0) & 0x02:        # TSTR.CST1
            return None
        tcr = self.r.get(0x380, 0)
        if (tcr >> 5) not in (1, 2):               # cleared on TGRA/TGRB match
            return None
        div = PRESCALE_CH1.get(tcr & 7)
        if div is None:
            return None
        tgr = self.r.get(0x388 if (tcr >> 5) == 1 else 0x38A, 0)
        return (tgr + 1) * div / P0_HZ

    def tick(self, now):
        p = self._ch1_period()
        if p is None:
            self.tick_at = float("inf")            # until a register is written
            return
        if self.next is None:
            self.next = now + p
        elif now >= self.next:
            self.next = max(self.next + p, now)
            if self.r.get(0x384, 0) & 1:           # TIER.TGIEA
                self.gic.raise_irq(146)
        self.tick_at = self.next
