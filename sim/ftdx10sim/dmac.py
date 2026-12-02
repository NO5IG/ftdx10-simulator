"""RZ/A1 DMAC (E8200000), reduced to what the firmware uses: peripheral-to-memory
receive channels that fill a buffer and interrupt when the byte count is done,
and memory-to-memory block copies between framebuffers."""
from .machine import Device

SETEN, CLREN, SWRST = 0x1, 0x2, 0x8
ST_EN, ST_END, ST_TC = 0x01, 0x20, 0x40


class DMAC(Device):
    base = 0xE8200000
    size = 0x1000
    name = "DMAC"

    def __init__(self, gic):
        self.gic = gic
        self.r = {}
        self.ch = [dict(en=False, stat=0, dst=0, left=0, blocks=0) for _ in range(16)]

    def _chan(self, off):
        if off < 0x200:
            return off // 0x40, off % 0x40
        if 0x400 <= off < 0x600:
            return 8 + (off - 0x400) // 0x40, off % 0x40
        return None, off

    def read(self, addr, size):
        off = addr - self.base
        n, reg = self._chan(off)
        if n is not None and reg == 0x24:                 # CHSTAT
            c = self.ch[n]
            return c["stat"] | (ST_EN if c["en"] else 0)
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        n, reg = self._chan(off)
        if n is not None and reg == 0x28:                 # CHCTRL
            c = self.ch[n]
            if value & SWRST:
                c["stat"] = 0
            if value & CLREN:
                c["en"] = False
            if value & SETEN:
                c["en"] = True
                c.pop("src", None)
                src = self.r.get(off - 0x28, 0)
                c["dst"] = self.r.get(off - 0x28 + 0x04, 0)
                c["left"] = self.r.get(off - 0x28 + 0x08, 0)
                if self._is_ram(src, c["left"]) and self._is_ram(c["dst"], c["left"]):
                    # memory-to-memory block copy (the firmware uses this to copy
                    # whole framebuffers); done at once
                    self.m.uc.mem_write(c["dst"], bytes(self.m.uc.mem_read(src, c["left"])))
                    c["left"] = 0
                    c["en"] = False
                    c["stat"] |= ST_END | ST_TC
                    c["blocks"] += 1
                    self.gic.raise_irq(41 + n)
            if value & 0x20:
                c["stat"] &= ~ST_END
            if value & 0x40:
                c["stat"] &= ~ST_TC
            return
        self.r[off] = value

    def _is_ram(self, addr, length):
        return length > 0 and self.m.ram_view(addr, length) is not None

    def _base(self, n):
        return 0x40 * n if n < 8 else 0x400 + 0x40 * (n - 8)

    def channel_for_source(self, src_addr):
        for n, c in enumerate(self.ch):
            if c["en"] and self.r.get(self._base(n), 0) == src_addr:
                return n
        return None

    def take(self, dst_addr, n):
        """A peripheral asking for `n` bytes from the channel whose destination is
        its data register (memory-to-peripheral transfer).  Returns the bytes, or
        None if no such channel is enabled with that much left."""
        for ch, c in enumerate(self.ch):
            base = self._base(ch)
            if c["en"] and self.r.get(base + 4, 0) == dst_addr and c["left"] >= n:
                src = c.setdefault("src", self.r.get(base, 0))
                data = bytes(self.m.uc.mem_read(src, n))
                c["src"] = src + n
                c["left"] -= n
                if c["left"] == 0:
                    c["en"] = False
                    c.pop("src", None)
                    c["stat"] |= ST_END | ST_TC
                    c["blocks"] += 1
                    self.gic.raise_irq(41 + ch)
                return data
        return None

    def feed(self, src_addr, data):
        """Bytes arriving at a peripheral data register; returns how many were taken."""
        n = self.channel_for_source(src_addr)
        if n is None:
            return 0
        c = self.ch[n]
        take = min(len(data), c["left"])
        self.m.uc.mem_write(c["dst"], bytes(data[:take]))
        c["dst"] += take
        c["left"] -= take
        if c["left"] == 0:
            c["en"] = False
            c["stat"] |= ST_END | ST_TC
            c["blocks"] += 1
            self.gic.raise_irq(41 + n)
        return take
