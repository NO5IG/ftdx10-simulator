"""RZ/A1 OS timers (OSTM0 @FCFEC000 irq 134, OSTM1 @FCFEC400 irq 135)."""
from .machine import Device

P0_HZ = 33_333_333
INF = float("inf")


class OSTM(Device):
    size = 0x100
    name = "OSTM"

    def __init__(self, base, irq, gic):
        self.base = base
        self.irq = irq
        self.gic = gic
        self.cmp = 0
        self.ctl = 0
        self.running = False
        self.t0 = 0.0          # virtual time at (re)start
        self.next_fire = None
        self.tick_at = INF     # nothing to do until started

    def _period(self):
        return (self.cmp + 1) / P0_HZ

    def _start(self):
        self.running = True
        self.t0 = self.m.now
        self.next_fire = self.tick_at = self.t0 + self._period()

    def read(self, addr, size):
        off = addr - self.base
        if off == 0x00:
            return self.cmp
        if off == 0x04:        # CNT
            if not self.running:
                return 0
            ticks = int((self.m.now - self.t0) * P0_HZ)
            if self.ctl & 2:   # free-running up-counter
                return ticks & 0xFFFFFFFF
            return self.cmp - (ticks % (self.cmp + 1))
        if off == 0x10:
            return 1 if self.running else 0
        if off == 0x20:
            return self.ctl
        return 0

    def write(self, addr, size, value):
        off = addr - self.base
        if off == 0x00:
            self.cmp = value
        elif off == 0x14 and value & 1:
            self._start()
        elif off == 0x18 and value & 1:
            self.running = False
            self.next_fire = None
            self.tick_at = INF
        elif off == 0x20:
            self.ctl = value

    def tick(self, now):
        if self.running and self.next_fire is not None and now >= self.next_fire:
            self.gic.raise_irq(self.irq)
            if self.ctl & 2:
                # free-running compare: fires when CNT == CMP, then wraps at 2^32
                self.next_fire += (1 << 32) / P0_HZ
            else:
                p = self._period()
                self.next_fire += p
                if self.next_fire < now:      # don't accumulate a backlog
                    self.next_fire = now + p
        self.tick_at = self.next_fire if self.running and self.next_fire is not None else INF
