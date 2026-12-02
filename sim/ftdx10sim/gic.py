"""ARM GIC (PL390) as found in the RZ/A1: distributor @E8201000, CPU interface @E8202000."""
from .machine import Device

NIRQ = 587


class GIC(Device):
    base = 0xE8201000
    size = 0x2000
    name = "GIC"

    def __init__(self):
        self.enabled = bytearray(NIRQ + 64)
        self.pend = bytearray(NIRQ + 64)
        self.active = []
        self.prio = bytearray(NIRQ + 64)
        self.pmr = 0
        self.ctrl_d = 0
        self.ctrl_c = 0
        self.raw = {}
        self._npend = 0

    def attach(self, machine):
        super().attach(machine)
        machine.irq_lines = self

    # -- API for other devices
    def raise_irq(self, n):
        if not self.pend[n]:
            self.pend[n] = 1

    def clear_irq(self, n):
        self.pend[n] = 0

    def _best(self):
        best = -1
        bp = 0x100
        pend, en, prio = self.pend, self.enabled, self.prio
        i = pend.find(1)
        while i >= 0:
            if en[i] and prio[i] < bp:
                best, bp = i, prio[i]
            i = pend.find(1, i + 1)
        return best, bp

    def pending(self):
        if not (self.ctrl_c & 1 and self.ctrl_d & 1):
            return False
        n, p = self._best()
        if n < 0 or p >= self.pmr:
            return False
        if self.active and self.prio[self.active[-1]] <= p:
            return False
        return True

    # -- registers
    def read(self, addr, size):
        off = addr - self.base
        if off < 0x1000:
            if off == 0x000:
                return self.ctrl_d
            if off == 0x004:
                return (NIRQ // 32)  # ICDICTR
            if 0x100 <= off < 0x200:    # ISER / ICER read back enables
                i = ((off & 0x7F) // 4) * 32
                return sum(self.enabled[i + b] << b for b in range(32))
            if 0x200 <= off < 0x300:
                i = ((off & 0x7F) // 4) * 32
                return sum(self.pend[i + b] << b for b in range(32))
            if 0x400 <= off < 0x800:
                i = off - 0x400
                return int.from_bytes(self.prio[i:i + size], 'little')
            return self.raw.get(off, 0)
        off -= 0x1000
        if off == 0x00:
            return self.ctrl_c
        if off == 0x04:
            return self.pmr
        if off == 0x0C:                 # ICCIAR: acknowledge
            if not self.pending():
                return 1023
            n, _ = self._best()
            self.pend[n] = 0
            self.active.append(n)
            return n
        if off == 0x14:                 # ICCRPR: running priority
            return self.prio[self.active[-1]] if self.active else 0xFF
        if off == 0x18:
            n, _ = self._best()
            return n if n >= 0 else 1023
        return self.raw.get(0x1000 + off, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        if off < 0x1000:
            if off == 0x000:
                self.ctrl_d = value
            elif 0x100 <= off < 0x180:
                i = ((off - 0x100) // 4) * 32
                for b in range(32):
                    if value >> b & 1:
                        self.enabled[i + b] = 1
            elif 0x180 <= off < 0x200:
                i = ((off - 0x180) // 4) * 32
                for b in range(32):
                    if value >> b & 1:
                        self.enabled[i + b] = 0
            elif 0x200 <= off < 0x280:
                i = ((off - 0x200) // 4) * 32
                for b in range(32):
                    if value >> b & 1:
                        self.pend[i + b] = 1
                for d in self.m.devices:    # a device whose line is low takes the request back at its next tick
                    d.tick_at = 0.0
            elif 0x280 <= off < 0x300:
                i = ((off - 0x280) // 4) * 32
                for b in range(32):
                    if value >> b & 1:
                        self.pend[i + b] = 0
            elif 0x400 <= off < 0x800:
                i = off - 0x400
                self.prio[i:i + size] = value.to_bytes(size, 'little')
            elif off == 0xF00:          # SGI
                self.pend[value & 0xF] = 1
            else:
                self.raw[off] = value
            return
        off -= 0x1000
        if off == 0x00:
            self.ctrl_c = value
        elif off == 0x04:
            self.pmr = value & 0xFF
        elif off == 0x10:               # ICCEOIR
            n = value & 0x3FF
            if n in self.active:
                self.active.remove(n)
            if self.pending():
                self.m.kick()
        else:
            self.raw[0x1000 + off] = value
