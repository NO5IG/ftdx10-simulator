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
        # Row 4 is the KSC line: solder jumpers JP1001..JP1008 tie it to KR0..KR7
        # (TS0-2, PWR0-1, EXP, AUX0-1 on the MAIN unit schematic).  A set bit is a
        # bridged jumper.  The firmware reads this row only when it initialises
        # blank settings memory, i.e. on a factory reset, and then keeps only
        # JP1006: AUX0/AUX1 are never used (docs/aux-jumpers.md).
        # Rows 0 and 1 hold KR7 as the roofing filter detect lines put it.
        self.jumpers = {}
        self.set_roofing_filter(500, True)     # every radio has the 500 Hz filter; 300 Hz is the option
        self.on_leds = None            # callback(set_of_led_names)
        self.on_rf = None              # callback(rf_state dict) when strobes 1/6/7 are written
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
            if strobe in (1, 6, 7) and self.on_rf:
                self.on_rf(self.rf_state())

    # ---- RF board latches ---------------------------------------------
    # Worked out by changing one setting at a time over CAT and watching which
    # shift-register bits move (bit 0 = first bit shifted out).
    BPF = {9: "70M", 10: "50M", 12: "24-30M", 13: "21M", 14: "18M", 15: "14M", 16: "10M",
           17: "7M", 18: "5M", 19: "3.5M", 21: "1.8M", 22: "MW", 23: "LF"}
    LPF = {17: "50-70M", 18: "24-30M", 19: "18-21M", 20: "10-14M", 21: "5-7M", 22: "3.5M", 23: "1.8M"}

    def rf_state(self):
        """Decoded receive front-end and filter selection, from strobes 7, 1 and 6."""
        out = {}
        b = self.latches.get(7)
        if b and len(b) == 24:
            out["roofing"] = f"{b[0]}{b[1]}"                      # 01 = 3 kHz default, 10 = wide
            out["preamp"] = "AMP2" if b[5] else "IPO" if b[6] else "AMP1"
            out["att_dB"] = (0 if b[7] else 6) + (0 if b[8] else 12)   # two stages, active low
            out["bpf"] = "+".join(self.BPF.get(i, f"bit{i}") for i in range(9, 24) if b[i]) or "none"
        b = self.latches.get(1)
        if b and len(b) == 24:
            out["band_code"] = int("".join(map(str, b[8:12])), 2)
            out["lpf"] = "+".join(self.LPF.get(i, f"bit{i}") for i in range(16, 24) if b[i]) or "none"
        for t, strobe, b in reversed(self.history):
            if strobe == 6 and len(b) == 14:
                # 10-bit multi-channel D/A, sent LSB first: 4-bit channel, 10-bit value
                ch = int("".join(map(str, reversed(b[:4]))), 2)
                if ch == 1:                                       # CAT AG nnn gives nnn * 4
                    out["af_volume"] = int("".join(map(str, reversed(b[4:]))), 2)
                    break
        return out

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

    # ---- jumpers -------------------------------------------------------
    JUMPER_ROW = 4

    def set_jumper(self, number, bridged):
        """JP1001..JP1008.  JP1006 (EXP) widens the transmit range: the "MARS mod"."""
        bit = 1 << (number - 1001)
        v = self.jumpers.get(self.JUMPER_ROW, 0)
        self.jumpers[self.JUMPER_ROW] = (v | bit) if bridged else (v & ~bit)

    def jumper(self, number):
        return bool(self.jumpers.get(self.JUMPER_ROW, 0) >> (number - 1001) & 1)

    # ---- roofing filter detect ----------------------------------------
    # KR7 carries no key.  On scan rows KS0 and KS1 it is driven by Q1019 and
    # Q1020 on the MAIN unit from the CWN and CWW lines; MAIN samples it once
    # at power-up (0xa92) into RAM 0xFF2001 bit 0 (300 Hz filter fitted) and
    # bit 1 (500 Hz filter fitted).  See docs/aux-jumpers.md.
    ROOFING_ROW = {300: 0, 500: 1}

    def set_roofing_filter(self, hz, fitted):
        """Report the 300 Hz or 500 Hz roofing filter as fitted; set before power-up."""
        row = self.ROOFING_ROW[hz]
        v = self.jumpers.get(row, 0)
        self.jumpers[row] = (v | 0x80) if fitted else (v & ~0x80)

    # ---- keys ----------------------------------------------------------
    def press(self, name):
        self.pressed.add(name)

    def release(self, name):
        self.pressed.discard(name)

    def _kr_read(self):
        row = self.m.io[PBDR] & 0x0F
        v = self.jumpers.get(row, 0)
        for name in self.pressed:
            r, bit = KEYS[name]
            if r == row:
                v |= 1 << bit
        return (~v & 0xFF) if self.key_active_low else v
