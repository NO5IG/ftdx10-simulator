"""Front panel and control bus of the MAIN unit, as wired in the service manual.

Serial control bus (bit-banged by MAIN):
    SDT = PJDR bit 7 (0xFFFBA6), SCK = PJDR bit 6, data valid on SCK rising edge
    strobe select = P9DR low nibble (0xFFFF59): 1..10 pick which latch takes the
    bits just shifted; strobe 10 (/ST10) is the 24-bit BU2152 LED driver on the
    SW unit.

Key matrix (SW unit + TUNE, VOX/MOX on the DISPLAY unit, FAST on the mic):
    scan row = PBDR low bits (0xFFFF5B), returns read from port K (0xFFFBA3)
"""
import sys

PJDR, P9DR, PBDR, PORTK = 0xFFFBA6, 0xFFFF59, 0xFFFF5B, 0xFFFBA3

# name -> (KS row, KR bit), from the SW unit / DISPLAY unit schematics
KEYS = {
    "M": (0, 0), "V/M": (0, 1), "A/B": (0, 2), "CLAR_TX": (0, 3), "CLAR_RX": (0, 4),
    "QMB": (0, 5), "SPLIT": (0, 6),
    "TUNE": (1, 0), "VOX/MOX": (1, 1), "FAST/LOCK": (1, 2), "NOTCH": (1, 5), "CONT/APF": (1, 6),
    "MODE": (2, 0), "NB": (2, 1), "DNR": (2, 2), "CLAR/VFO": (2, 4), "FINE/STEP": (2, 5), "C.S": (2, 6),
    "FUNC": (3, 0), "TXW": (3, 2), "ZIN/SPOT": (3, 3), "BAND": (3, 4), "MIC_FAST": (3, 6),
}

# BU2152 output number -> LED, from the SW unit schematic
LEDS = {
    0: "BUSY", 1: "TX", 2: "M-RX", 3: "M-TX", 4: "A-RX", 5: "A-TX", 6: "B-RX", 7: "B-TX",
    8: "FINE", 9: "STEP", 10: "VOX", 11: "SHIFT", 12: "WIDTH", 13: "NOTCH", 14: "CONT",
    15: "NB", 16: "DNR", 17: "FINE/STEP", 20: "CLAR/VFO", 21: "C.S", 22: "FAST/LOCK",
}
LED_STROBE = 10


class Panel:
    def __init__(self, machine, verbose=False):
        self.m = machine
        self.verbose = verbose
        self.bits = []                 # bits shifted since the last strobe edge
        self.latches = {}              # strobe -> list of bits (in arrival order)
        self.history = []              # (time, strobe, bits)
        self.pressed = set()
        self.key_active_low = False        # firmware treats a 1 on KRn as pressed
        self.on_leds = None            # callback(set_of_led_names)
        cpu = machine.cpu
        cpu.hook(PJDR)
        cpu.hook(P9DR)
        cpu.hook(PORTK)
        machine.write_hooks[PJDR] = self._pj_write
        machine.write_hooks[P9DR] = self._p9_write
        machine.read_hooks[PORTK] = self._kr_read

    # ---- serial bus ----------------------------------------------------
    def _pj_write(self, old, new):
        if new & 0x40 and not old & 0x40:
            self.bits.append(new >> 7 & 1)

    def _p9_write(self, old, new):
        o, n = old & 0x0F, new & 0x0F
        if o == n:
            return
        strobe = n or o
        if self.bits:
            bits, self.bits = self.bits, []
            self.latches[strobe] = bits
            self.history.append((self.m.now, strobe, bits))
            if self.verbose:
                print(f"[bus {self.m.now:8.3f}] strobe {strobe:2d} <- {''.join(map(str, bits))}", file=sys.stderr)
            if strobe == LED_STROBE and self.on_leds:
                self.on_leds(self.leds())

    # ---- LEDs ----------------------------------------------------------
    def led_bits(self):
        """BU2152 outputs Q0..Q23: the first bit shifted in ends up on the last output."""
        bits = self.latches.get(LED_STROBE)
        if not bits:
            return None
        return list(reversed(bits[-24:]))

    def leds(self):
        q = self.led_bits()
        if q is None:
            return set()
        return {name for i, name in LEDS.items() if i < len(q) and not q[i]}   # outputs sink current: 0 = lit

    # ---- keys ----------------------------------------------------------
    def press(self, name):
        self.pressed.add(name)

    def release(self, name):
        self.pressed.discard(name)

    def _kr_read(self):
        row = self.m.io[PBDR] & 0x03
        v = 0
        for name in self.pressed:
            r, bit = KEYS[name]
            if r == row:
                v |= 1 << bit
        return (~v & 0xFF) if self.key_active_low else v
