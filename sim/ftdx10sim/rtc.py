"""Seiko S-35190A 3-wire real-time clock (Q6035 on the display unit).

The firmware bit-bangs it on port 1 (routines at 0x2011432c / 0x201143a8):

    P1.2  CS   (active high)
    P1.1  /SCK (idles high; the chip samples SIO on the rising edge and
                changes its output on the falling edge)
    P1.0  SIO  (bidirectional; the firmware turns the pin round for reads)

A transfer is one command byte 0110 C2 C1 C0 R/W (first bit on the wire
first) followed by data bytes, until CS falls.  Data bytes travel least
significant BCD bit first, and the firmware shifts every byte, command
included, LSB first -- so its command byte for "read real-time data 1" is
0xA6 and the data bytes it assembles are plain BCD.  This model uses the
firmware's bit numbering throughout (bit 0 = first bit on the wire), which is
the mirror image of the B7..B0 numbering in the data sheet.

    C  register                 bytes
    0  status 1                 1   bit0 RESET, bit1 12/24 (1 = 24 h), bit2/3 SC0/1,
                                    bit4 INT1, bit5 INT2, bit6 BLD, bit7 POC
    1  status 2                 1   interrupt/output mode
    2  real-time data 1         7   year, month, day, day-of-week, hour, minute, second
    3  real-time data 2         3   hour, minute, second
    4  INT1, 5 INT2             1 or 3 (frequency duty / alarm)
    6  clock correction         1
    7  free register            1

The hour byte carries an AM/PM flag in bit 6 (set for 12..23 in 24 h mode).

Time is kept as a start value plus EMULATED time elapsed since it was set.
Not modelled: the INT1/INT2 output pins, alarms, clock correction, and the
power-on / low-voltage flags (the chip is treated as battery backed: it comes
up running, in 24 h mode, with POC and BLD clear).
"""
import datetime

PORT, CS, SCK, SIO = 1, 1 << 2, 1 << 1, 1 << 0
H24 = 0x02


def _bcd(n):
    return (n // 10) << 4 | n % 10


def _dec(b):
    return (b >> 4) * 10 + (b & 15)


class S35190A:
    def __init__(self, machine, ports, start=None):
        self.m = machine
        self.ports = ports
        self.status1 = H24
        self.status2 = 0
        self.int_reg = [bytearray(3), bytearray(3)]
        self.correction = 0
        self.free = 0
        self.dow = 0
        self.writes = 0                 # times the firmware set the clock
        self.set(start if start is not None else datetime.datetime.now())
        self._sel = False
        self._bits = self._n = 0
        self._cmd = None
        self._out = b''
        self._in = bytearray()
        prev = ports.on_output

        def on_output(port, value, changed):
            if prev:
                prev(port, value, changed)
            if port == PORT and changed & (CS | SCK):
                self._pins(value, changed)
        ports.on_output = on_output

    # -- external API
    def set(self, when):
        """Set the clock; it advances from here with emulated time."""
        self._base = when.replace(microsecond=0)
        self._t0 = self.m.now
        self.dow = (when.weekday() + 1) % 7     # Sunday = 0 (the firmware ignores the field)

    def now(self):
        return self._base + datetime.timedelta(seconds=int(self.m.now - self._t0))

    # -- registers
    def _hour(self, h):
        if self.status1 & H24:
            return _bcd(h) | (0x40 if h >= 12 else 0)
        return _bcd(h % 12) | (0x40 if h >= 12 else 0)

    def _time_bytes(self):
        t = self.now()
        dow = (self.dow + (t.date() - self._base.date()).days) % 7
        return bytes([_bcd(t.year % 100), _bcd(t.month), _bcd(t.day), dow,
                      self._hour(t.hour), _bcd(t.minute), _bcd(t.second)])

    def _read_reg(self, c):
        if c == 0:
            return bytes([self.status1])
        if c == 1:
            return bytes([self.status2])
        if c == 2:
            return self._time_bytes()
        if c == 3:
            return self._time_bytes()[4:]
        if c in (4, 5):
            return bytes(self.int_reg[c - 4])
        return bytes([self.correction if c == 6 else self.free])

    def _write_reg(self, c, data):
        if not data:
            return
        if c == 0:
            if data[0] & 0x01:              # RESET: back to power-on defaults, 2000-01-01
                self.status1 = self.status2 = 0
                self.set(datetime.datetime(2000, 1, 1))
            else:
                self.status1 = data[0] & 0x0E
        elif c == 1:
            self.status2 = data[0]
        elif c in (2, 3):
            f = bytearray(self._time_bytes())
            lo = 0 if c == 2 else 4
            f[lo:lo + len(data)] = data[:7 - lo]
            h = _dec(f[4] & 0x3F)
            if not self.status1 & H24:
                h = h % 12 + (12 if f[4] & 0x40 else 0)
            try:
                when = datetime.datetime(2000 + _dec(f[0]), _dec(f[1]), _dec(f[2]), h, _dec(f[5]), _dec(f[6]))
            except ValueError:
                return                      # nonsense written: keep the old time
            self._base, self._t0, self.dow = when, self.m.now, f[3] % 7
            self.writes += 1
        elif c in (4, 5):
            self.int_reg[c - 4][:len(data)] = data[:3]
        elif c == 6:
            self.correction = data[0]
        else:
            self.free = data[0]

    # -- wire protocol
    def _drive(self, level):
        # Written straight into the pin state: SIO is not used as an interrupt input.
        if level:
            self.ports.inputs[PORT] |= SIO
        else:
            self.ports.inputs[PORT] &= ~SIO

    def _pins(self, value, changed):
        if changed & CS:
            if value & CS:
                self._sel, self._cmd, self._bits, self._n = True, None, 0, 0
                self._in = bytearray()
            else:
                if self._sel and self._cmd is not None and not self._cmd & 0x80:
                    self._write_reg(self._cmd >> 4 & 7, self._in)
                self._sel = False
                self._drive(1)              # output released; the line is pulled up
            return
        if not self._sel:
            return
        reading = self._cmd is not None and self._cmd & 0x80
        if value & SCK:                     # rising edge: the chip samples SIO
            if reading:
                return
            self._bits |= (self.ports.latch[PORT] & SIO) << self._n
            self._n += 1
            if self._n == 8:
                byte, self._bits, self._n = self._bits, 0, 0
                if self._cmd is None:
                    if byte & 0x0F != 0x06:     # fixed code 0110 does not match: ignore until CS falls
                        self._sel = False
                        return
                    self._cmd = byte
                    if byte & 0x80:
                        # bit 4 is C2, bit 6 is C0 (wire order)
                        self._out = self._read_reg(self._c(byte))
                        if self._c(byte) == 0:
                            self.status1 &= 0x0F    # reading clears POC / BLD / INT flags
                else:
                    self._in.append(byte)
        elif reading:                       # falling edge: next data bit out
            i, bit = divmod(self._n, 8)
            self._drive(self._out[i] >> bit & 1 if i < len(self._out) else 1)
            self._n += 1

    @staticmethod
    def _c(cmd):
        return (cmd >> 4 & 1) << 2 | (cmd >> 5 & 1) << 1 | (cmd >> 6 & 1)
