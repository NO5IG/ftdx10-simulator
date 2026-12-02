"""TSC2003 resistive touch controller (I2C 0x48 on RIIC2, /PENIRQ on IRQ3 = GIC 35).

On pen-down the firmware reads Y (0xD4), X (0xC4), Z1 (0xE4), Z2 (0xF4) and maps
    x = (X - 80) * 800 / 3820          y = 480 - (Y - 280) * 480 / 3480
"""
PEN_IRQ = 35
IRQRR = 0xFCFEF804


class TSC2003:
    name = "tsc2003"

    def __init__(self, machine=None, gic=None):
        self.m, self.gic = machine, gic
        self.cmd = 0
        self.x = self.y = 0          # raw 12-bit readings
        self.pressed = False
        self._out = b"\x00\x00"
        self._i = 0
        self._next_irq = 0.0
        self.log = []                # command bytes seen

    # -- host side
    def touch(self, px, py):
        """Pen down at LCD pixel (px, py)."""
        px, py = int(px), int(py)
        self.x = max(0, min(0xFFF, 80 + px * 3820 // 800))
        self.y = max(0, min(0xFFF, 280 + (480 - py) * 3480 // 480))
        was_down, self.pressed = self.pressed, True
        self._pin(0)
        if not was_down and self.gic is not None:
            # /PENIRQ falling edge.  The firmware has IRQ3 set to falling-edge
            # sense: it takes one interrupt per touch, masks it, follows the pen
            # by polling, and unmasks it again when the pen has lifted.
            self.m.regs[IRQRR] = self.m.regs.get(IRQRR, 0) | 0x08
            self.gic.raise_irq(PEN_IRQ)

    def release(self):
        self.pressed = False
        self._pin(1)

    def _pin(self, level):
        """The pen line also reaches port pin P1.3, which the firmware samples
        (with a debounce count) to tell when the touch ends: low = pen down."""
        ports = getattr(self.m, "ports", None)
        if ports is not None:
            ports.inputs[1] = (ports.inputs[1] & ~0x08) | (0x08 if level else 0)

    def tick(self, now):
        pass

    # -- I2C slave side
    def start(self, read):
        if read:
            fn = self.cmd >> 4
            if not self.pressed:
                v = 0xFFF if fn == 0xF else 0
            elif fn == 0xC:
                v = self.x
            elif fn == 0xD:
                v = self.y
            elif fn == 0xE:
                v = 0x300                 # Z1: firm pressure
            elif fn == 0xF:
                v = 0xC00                 # Z2
            else:
                v = 0
            self._out = bytes([v >> 4, (v & 0xF) << 4])
            self._i = 0

    def write(self, byte):
        self.cmd = byte
        if len(self.log) < 4096:
            self.log.append(byte)
        return True

    def read(self):
        v = self._out[self._i & 1]
        self._i += 1
        return v

    def stop(self):
        pass
