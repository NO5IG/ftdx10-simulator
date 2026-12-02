#!/usr/bin/env python3
"""Read, check and rewrite the FTDX10's SD-card backup files.

The radio's "SD CARD" page saves two kinds of file, FTDX10/MemList/*.dat
(memory channels and everything else that lives beside them) and
FTDX10/Menu/*.dat (the menu settings).  Both are a slice of the MAIN CPU's
settings EEPROM, lightly scrambled, behind a text header carrying a CRC.
tools/README.md describes the format and how each part of it was found.

Standard library only; does not need the simulator.

    ftdx10_backup.py info FILE
    ftdx10_backup.py verify FILE
    ftdx10_backup.py restamp FILE -o OUT [--jp1006 on|off] [--region N] [--power N]
    ftdx10_backup.py decode FILE -o RAW.bin
    ftdx10_backup.py encode RAW.bin --kind MemList|Menu -o FILE
    ftdx10_backup.py channels FILE [--all]
    ftdx10_backup.py selftest [FILE ...]
"""
import argparse
import re
import sys
import zlib

# ---------------------------------------------------------------- container

HEADER_LEN = 576            # nine 64-byte text lines
LINE_LEN = 64               # 62 characters + CR LF
PREFIX_LEN = 16             # first scrambled bytes, not part of the EEPROM block
KEY = bytes.fromhex(
    "03010205070c0e0f181d20222a2b08090a1013141" "51a1f212823261e271b12111619172425291c0d0b0604")
KEY_PHASE0 = 592            # file offset at which the key starts from index 0
CRC_TAIL = bytes.fromhex("a6ec9e13")   # appended to the data before the CRC-32

# kind -> (first EEPROM address, length of the block, prefix bytes)
KINDS = {
    "MemList": (0x0300, 32000, bytes(16)),
    "Menu": (0x03C8, 200, b"\x01" + bytes(15)),
}
STAMP_ADDR = 0x0414         # copy of MAIN's configuration byte (RAM 0xFF2007)

REGIONS = {
    0: "USA",
    1: "Japan",
    2: "UK",
    3: "Europe (inferred)",
    4: "unidentified",
    5: "unidentified",
    6: "unidentified",
    7: "unidentified",
}
POWER = {3: "100 W", 0: "50 W", 1: "10 W (20 W in one slot)", 2: "10 W"}


class FormatError(ValueError):
    pass


def _key_at(offset):
    return KEY[(offset - KEY_PHASE0) % len(KEY)]


def scramble(data, offset=HEADER_LEN):
    """EEPROM bytes -> file bytes, for data that starts at file `offset`."""
    return bytes((b + _key_at(offset + i)) & 0xFF for i, b in enumerate(data))


def unscramble(data, offset=HEADER_LEN):
    return bytes((b - _key_at(offset + i)) & 0xFF for i, b in enumerate(data))


def body_crc(body):
    """The CRC printed in the header, for the scrambled bytes from 576 on."""
    return zlib.crc32(body + CRC_TAIL) & 0xFFFFFFFF


class Backup:
    """One backup file, unscrambled.

    kind    "MemList" or "Menu"
    n       the decimal number printed between kind and CRC (0 in every file
            seen; its meaning is not known)
    crc     the CRC printed in the header
    prefix  the 16 bytes ahead of the EEPROM block
    raw     the EEPROM block (bytearray)
    """

    def __init__(self, kind, raw, n=0, prefix=None, crc=None):
        if kind not in KINDS:
            raise FormatError("unknown kind %r" % kind)
        self.kind = kind
        self.n = n
        self.prefix = KINDS[kind][2] if prefix is None else bytes(prefix)
        self.raw = bytearray(raw)
        self.crc = crc

    # -- reading

    @classmethod
    def parse(cls, data):
        if len(data) < HEADER_LEN + PREFIX_LEN:
            raise FormatError("too short to be a backup file (%d bytes)" % len(data))
        lines = [data[i:i + LINE_LEN] for i in range(0, HEADER_LEN, LINE_LEN)]
        for i, line in enumerate(lines):
            if line[-2:] != b"\r\n":
                raise FormatError("header line %d does not end in CR LF" % (i + 1))
        m = re.fullmatch(rb"(\w+)  (-?\d+)  ([0-9A-Fa-f]{8}) *", lines[8][:-2])
        if not m:
            raise FormatError("ninth header line is not '<Kind>  <n>  <CRC>'")
        kind = m.group(1).decode("ascii")
        if kind not in KINDS:
            raise FormatError("unknown kind %r" % kind)
        plain = unscramble(data[HEADER_LEN:])
        self = cls(kind, plain[PREFIX_LEN:], int(m.group(2)), plain[:PREFIX_LEN],
                   int(m.group(3), 16))
        self.header_blank = all(l[:-2].strip() == b"" for l in lines[:8])
        self.actual_crc = body_crc(data[HEADER_LEN:])
        return self

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.parse(f.read())

    # -- checks

    @property
    def base(self):
        return KINDS[self.kind][0]

    def problems(self):
        """Everything that would make the radio (or us) distrust the file."""
        out = []
        want = KINDS[self.kind][1]
        if len(self.raw) != want:
            out.append("%s block is %d bytes, expected %d" % (self.kind, len(self.raw), want))
        if self.prefix != KINDS[self.kind][2]:
            out.append("unexpected prefix %s" % self.prefix.hex())
        actual = getattr(self, "actual_crc", None)
        if actual is not None and actual != self.crc:
            out.append("CRC in header %08X, computed %08X" % (self.crc, actual))
        return out

    # -- EEPROM access by address

    def _off(self, addr, n=1):
        off = addr - self.base
        if off < 0 or off + n > len(self.raw):
            raise FormatError("EEPROM address 0x%04X is outside this %s block" % (addr, self.kind))
        return off

    def peek(self, addr, n=1):
        off = self._off(addr, n)
        return bytes(self.raw[off:off + n])

    def poke(self, addr, data):
        off = self._off(addr, len(data))
        self.raw[off:off + len(data)] = data

    @property
    def stamp(self):
        return self.peek(STAMP_ADDR)[0]

    @stamp.setter
    def stamp(self, value):
        self.poke(STAMP_ADDR, bytes([value & 0xFF]))

    # -- writing

    def to_bytes(self):
        body = scramble(self.prefix + bytes(self.raw))
        text = "%s  %d  %08X" % (self.kind, self.n, body_crc(body))
        blank = b" " * (LINE_LEN - 2) + b"\r\n"
        last = text.encode("ascii").ljust(LINE_LEN - 2) + b"\r\n"
        if len(last) != LINE_LEN:
            raise FormatError("header text too long")
        return blank * 8 + last + body

    def save(self, path):
        with open(path, "wb") as f:
            f.write(self.to_bytes())


def describe_stamp(stamp):
    region, power, jp = stamp & 7, stamp >> 3 & 3, bool(stamp & 0x20)
    s = "0x%02X: region %d (%s), power class %d (%s), JP1006 %s" % (
        stamp, region, REGIONS[region], power, POWER[power],
        "bridged (wide transmit)" if jp else "open")
    if stamp & 0xC0:
        s += ", unknown bits 0x%02X" % (stamp & 0xC0)
    return s


def restamp(stamp, jp1006=None, region=None, power=None):
    if region is not None:
        stamp = stamp & ~0x07 | region & 7
    if power is not None:
        stamp = stamp & ~0x18 | (power & 3) << 3
    if jp1006 is not None:
        stamp = stamp & ~0x20 | (0x20 if jp1006 else 0)
    return stamp & 0xFF


# ----------------------------------------------------- MemList block layout
#
# All addresses are EEPROM addresses.  Every "record" is 90 bytes and is the
# image of MAIN's working VFO record at RAM 0xFF206C.

REC_LEN = 90
BANDSTACK_ADDR = 0x0C12     # 6 groups of 13 records
BANDSTACK_GROUPS = 6
BANDSTACK_BANDS = 13
QMB_ADDR = 0x278B           # 10 records (use not confirmed; see README)
WORK_ADDR = (0x2BC3, 0x2C1D)        # two working records
CUR_CH_ADDR = (0x2C77, 0x2C78)      # selected channel index, main / other side
SHOWN_MAP_ADDR = 0x2C79     # 16 bytes, bit per channel index: channel is listed
STORED_MAP_ADDR = 0x2C89    # 16 bytes, bit per channel index: record holds data
CHANNEL_ADDR = 0x2C99       # 131 records
CHANNEL_COUNT = 131
FIVE_MHZ_FIRST = 117        # indices 117..129 are "501".."513", 130 is "EMG"
BAND_FREQ_ADDR = 0x5AA7     # 13 four-byte frequencies, one per band

# Which of 501..513 exist, by region (MAIN 0x9F56: bitmap at 0x884C for
# region 2, at 0x884A for every other region; the CAT handler additionally
# requires RAM 0xFF2008 bit 5, which is not stored in the file).
FIVE_MHZ_MASK = {2: 0x007F}
FIVE_MHZ_MASK_DEFAULT = 0x03FF

# Record byte 0, low nibble -> (CAT mode character, name).  Table at MAIN
# 0x2A8F6; the narrow variants come from byte 4 (see Record.mode).
MODES = [
    ("1", "LSB"), ("2", "USB"), ("3", "CW-U"), ("7", "CW-L"), ("5", "AM"), ("4", "FM"),
    ("6", "RTTY-L"), ("9", "RTTY-U"), ("E", "PSK"), ("8", "DATA-L"), ("C", "DATA-U"),
    ("A", "DATA-FM"),
]
NARROW = {"4": ("B", "FM-N"), "5": ("D", "AM-N"), "A": ("F", "DATA-FM-N")}


def channel_name(index):
    """Channel index (0-based, as the firmware counts) -> the name CAT uses."""
    if index < 99:
        return "%03d" % (index + 1)
    if index < 117:
        return "P%d%s" % ((index - 99) // 2 + 1, "LU"[(index - 99) % 2])
    if index < 130:
        return "%03d" % (501 + index - FIVE_MHZ_FIRST)
    if index == 130:
        return "EMG"
    raise IndexError(index)


class Record:
    """One 90-byte frequency record.

    Decoded (each checked against MAIN's CAT "MR"/"MT" answer code at
    0x29CF0, which formats these fields straight out of the record):

      +0  bits 0-3  mode index (MODES)
      +1  bit 4     RX clarifier on;  bit 3  TX clarifier on
      +2  bits 2-3  repeater shift: 01 simplex, 1x plus, 00 minus
      +3  bits 3-5  CTCSS: 0 off, 1 encode only, 2 encode+decode
      +4  bit 4     narrow (FM, DATA-FM);  bit 1  narrow (AM)
      +5  bit 7     show the tag instead of the frequency
      +70           CTCSS tone number (inferred: the factory default is 8,
                    88.5 Hz, for region 1 and 0 otherwise)
      +72 s16 BE    clarifier offset, Hz
      +74 u32 BE    frequency, Hz
      +78 12 chars  tag, space padded

    Not decoded: +0 bits 4-7, the rest of +1..+9, +10..+69 (six 10-byte
    groups that look like per-mode-group filter settings: width/shift words
    of 0x0096 and a pair of small indices), +71.
    """

    def __init__(self, data):
        if len(data) != REC_LEN:
            raise FormatError("record must be %d bytes" % REC_LEN)
        self.data = bytes(data)

    @property
    def frequency(self):
        return int.from_bytes(self.data[74:78], "big")

    @property
    def mode(self):
        """(CAT mode character, name)."""
        i = self.data[0] & 0x0F
        if i >= len(MODES):
            return ("?", "mode index %d" % i)
        m = MODES[i]
        b4 = self.data[4]
        if m[0] in ("4", "A") and b4 & 0x10 or m[0] == "5" and b4 & 0x02:
            return NARROW[m[0]]
        return m

    @property
    def tag(self):
        return "".join(chr(c) if 0x20 <= c < 0x7F else "?" for c in self.data[78:90])

    @property
    def tag_shown(self):
        return bool(self.data[5] & 0x80)

    @property
    def clar_offset(self):
        return int.from_bytes(self.data[72:74], "big", signed=True)

    @property
    def rx_clar(self):
        return bool(self.data[1] & 0x10)

    @property
    def tx_clar(self):
        return bool(self.data[1] & 0x08)

    @property
    def ctcss(self):
        return {0x00: "off", 0x08: "enc", 0x10: "enc/dec"}.get(self.data[3] & 0x38, "?")

    @property
    def tone_number(self):
        return self.data[70]

    @property
    def shift(self):
        b = self.data[2]
        return "+" if b & 0x08 else "simplex" if b & 0x04 else "-"

    def cat_mr(self, name, p7="1"):
        """The answer MAIN gives to CAT "MR<name>;" for this record.

        Two fields of the real answer are not taken from the record: the
        channel name echoed is the radio's *selected* channel, and P7 (here
        `p7`) is its VFO/memory state.  The clarifier fields are answered as
        zero unless RAM 0xFF200E bit 0 is set (0xA2B6).
        """
        off = self.clar_offset
        return "MR%s%09d%s%04d%d%d%s%s%s00%s;" % (
            name, self.frequency, "-" if off < 0 else "+", abs(off), self.rx_clar, self.tx_clar,
            self.mode[0], p7,
            {"off": "0", "enc": "2", "enc/dec": "1"}.get(self.ctcss, "0"),
            {"simplex": "0", "+": "1", "-": "2"}[self.shift])

    def describe(self):
        s = "%11.6f MHz  %-9s" % (self.frequency / 1e6, self.mode[1])
        extra = []
        if self.tag.strip():
            extra.append("tag %r%s" % (self.tag.rstrip(), "" if self.tag_shown else " (hidden)"))
        if self.rx_clar or self.tx_clar or self.clar_offset:
            extra.append("clar %+d Hz%s%s" % (self.clar_offset, " RX" if self.rx_clar else "",
                                              " TX" if self.tx_clar else ""))
        if self.ctcss != "off":
            extra.append("CTCSS %s tone #%d" % (self.ctcss, self.tone_number))
        if self.shift != "simplex":
            extra.append("shift %s" % self.shift)
        return s + ("  " + ", ".join(extra) if extra else "")


def _bit(backup, map_addr, index):
    return bool(backup.peek(map_addr + (index >> 3))[0] >> (index & 7) & 1)


def channel_record(backup, index):
    return Record(backup.peek(CHANNEL_ADDR + REC_LEN * index, REC_LEN))


def channels(backup, everything=False):
    """Yield (index, name, state, Record) for the memory channels.

    state is "shown" (MR answers for it), "hidden" (data kept, channel
    switched off), "preset" (5 MHz / emergency channel; whether the radio
    offers it depends on the region) or "empty".  Empty ones are yielded only
    with everything=True.
    """
    if backup.kind != "MemList":
        raise FormatError("memory channels are only in MemList files")
    region = backup.stamp & 7
    mask = FIVE_MHZ_MASK.get(region, FIVE_MHZ_MASK_DEFAULT)
    for i in range(CHANNEL_COUNT):
        rec = channel_record(backup, i)
        if i < FIVE_MHZ_FIRST:
            if _bit(backup, SHOWN_MAP_ADDR, i):
                state = "shown"
            elif _bit(backup, STORED_MAP_ADDR, i):
                state = "hidden"
            else:
                state = "empty"
        elif i < 130:
            state = "preset" if mask >> (i - FIVE_MHZ_FIRST) & 1 and rec.frequency else "empty"
        else:
            state = "preset" if rec.frequency else "empty"
        if state != "empty" or everything:
            yield i, channel_name(i), state, rec


# ------------------------------------------------------------------ commands

def cmd_info(args):
    b = Backup.load(args.file)
    print("kind     %s (EEPROM 0x%04X..0x%04X, %d bytes)" % (
        b.kind, b.base, b.base + len(b.raw) - 1, len(b.raw)))
    print("n        %d" % b.n)
    print("CRC      %08X %s" % (b.crc, "ok" if b.crc == b.actual_crc
                                 else "WRONG (computed %08X)" % b.actual_crc))
    print("stamp    %s" % describe_stamp(b.stamp))
    for p in b.problems():
        print("problem  %s" % p)
    return 0


def cmd_verify(args):
    status = 0
    for path in args.file:
        try:
            probs = Backup.load(path).problems()
        except (FormatError, OSError) as e:
            probs = [str(e)]
        print("%s: %s" % (path, "ok" if not probs else "; ".join(probs)))
        status |= bool(probs)
    return status


def cmd_restamp(args):
    b = Backup.load(args.file)
    old = b.stamp
    jp = None if args.jp1006 is None else args.jp1006 == "on"
    b.stamp = restamp(old, jp, args.region, args.power)
    b.save(args.output)
    print("was  %s" % describe_stamp(old))
    print("now  %s" % describe_stamp(b.stamp))
    if b.crc != b.actual_crc:
        print("note: the input's CRC was wrong; the output's is correct", file=sys.stderr)
    return 0


def cmd_decode(args):
    b = Backup.load(args.file)
    for p in b.problems():
        print("warning: %s" % p, file=sys.stderr)
    with open(args.output, "wb") as f:
        f.write(b.raw)
    print("%s: %d bytes, EEPROM 0x%04X..0x%04X" % (args.output, len(b.raw), b.base,
                                                  b.base + len(b.raw) - 1))
    return 0


def cmd_encode(args):
    with open(args.raw, "rb") as f:
        raw = f.read()
    b = Backup(args.kind, raw, args.n)
    if len(raw) != KINDS[args.kind][1]:
        raise FormatError("%s needs exactly %d bytes, got %d" % (args.kind, KINDS[args.kind][1],
                                                                 len(raw)))
    b.save(args.output)
    print("%s: %s, stamp %s" % (args.output, args.kind, describe_stamp(b.stamp)))
    return 0


def cmd_channels(args):
    b = Backup.load(args.file)
    for p in b.problems():
        print("warning: %s" % p, file=sys.stderr)
    cur = b.peek(CUR_CH_ADDR[0])[0]
    for i, name, state, rec in channels(b, args.all):
        mark = "*" if i == cur else " "
        if state == "empty":
            print("%s%-3s  %-6s" % (mark, name, state))
        else:
            print("%s%-3s  %-6s %s" % (mark, name, state, rec.describe()))
    if args.bandstack:
        for g in range(BANDSTACK_GROUPS):
            for n in range(BANDSTACK_BANDS):
                rec = Record(b.peek(BANDSTACK_ADDR + REC_LEN * (g * BANDSTACK_BANDS + n), REC_LEN))
                print(" stack %d band %2d  %s" % (g, n, rec.describe()))
    return 0


# ----------------------------------------------------------------- self-test

def synth_memlist(stamp=0x18):
    """A MemList block made up from nothing private: three stored channels."""
    raw = bytearray(32000)
    b = Backup("MemList", raw)
    b.stamp = stamp

    def rec(freq, mode, tag="", b1=0, b2=0x04, b3=0x80, b4=0, b5=0x02, clar=0, tone=0):
        r = bytearray(REC_LEN)
        r[0] = 0x40 | mode
        r[1], r[2], r[3], r[4], r[5] = b1, b2, b3, b4, b5
        r[70] = tone
        r[72:74] = clar.to_bytes(2, "big", signed=True)
        r[74:78] = freq.to_bytes(4, "big")
        r[78:90] = tag.ljust(12).encode("ascii")
        return bytes(r)

    b.poke(CHANNEL_ADDR, rec(7030000, 2, "QRP CW", b5=0x82))
    b.poke(CHANNEL_ADDR + REC_LEN * 4, rec(145500000 // 5, 5, "", b3=0x88, b2=0x08, b4=0x10, tone=12))
    b.poke(CHANNEL_ADDR + REC_LEN * 99, rec(14000000, 1, "", b1=0x18, clar=-120))
    b.poke(CHANNEL_ADDR + REC_LEN * 7, rec(3700000, 0, "HIDDEN"))
    b.poke(SHOWN_MAP_ADDR, bytes([0x11]))
    b.poke(SHOWN_MAP_ADDR + 12, bytes([0x08]))
    b.poke(STORED_MAP_ADDR, bytes([0x91]))
    b.poke(STORED_MAP_ADDR + 12, bytes([0x08]))
    b.poke(CHANNEL_ADDR + REC_LEN * 117, rec(5332000, 1))
    return b


def selftest(paths=()):
    def check(cond, what):
        if not cond:
            raise AssertionError(what)
        print("ok   %s" % what)

    check(len(KEY) == 43 and len(set(KEY)) == 43, "key is 43 distinct bytes")
    check(_key_at(576) == KEY[27], "offset 576 uses key index 27")
    data = bytes(range(256)) * 3
    check(unscramble(scramble(data)) == data, "scramble/unscramble are inverses")

    b = synth_memlist()
    blob = b.to_bytes()
    check(len(blob) == 32592, "MemList file is 32592 bytes")
    check(blob[:512] == (b" " * 62 + b"\r\n") * 8, "eight blank header lines")
    check(re.fullmatch(rb"MemList  0  [0-9A-F]{8} +\r\n", blob[512:576]) is not None,
          "ninth line is 'MemList  0  <CRC>'")
    p = Backup.parse(blob)
    check(p.problems() == [] and p.raw == b.raw and p.kind == "MemList" and p.n == 0,
          "synthetic MemList parses back clean")
    check(p.to_bytes() == blob, "re-encoding is byte-exact")
    bad = bytearray(blob)
    bad[1000] ^= 1
    check(any("CRC" in s for s in Backup.parse(bytes(bad)).problems()), "a flipped bit fails the CRC")

    menu = Backup("Menu", bytes(200))
    menu.stamp = 0x38
    mblob = menu.to_bytes()
    check(len(mblob) == 792, "Menu file is 792 bytes")
    check(unscramble(mblob[576:592]) == b"\x01" + bytes(15), "Menu prefix is 01 then zeros")
    check(Backup.parse(mblob).stamp == 0x38, "Menu block carries the stamp")

    check(restamp(0x18, jp1006=True) == 0x38 and restamp(0x38, jp1006=False) == 0x18
          and restamp(0x18, region=2) == 0x1A and restamp(0x18, power=0) == 0x00,
          "restamp changes only the field asked for")
    p.stamp = restamp(p.stamp, jp1006=True)
    q = Backup.parse(p.to_bytes())
    diff = [i for i, (x, y) in enumerate(zip(q.raw, b.raw)) if x != y]
    check(q.problems() == [] and diff == [STAMP_ADDR - 0x300],
          "restamped file verifies and differs in one EEPROM byte")

    got = {name: (state, rec) for _, name, state, rec in channels(b)}
    check(sorted(got) == ["001", "005", "008", "501", "P1L"], "channel states from the two bitmaps")
    check(got["001"][1].cat_mr("001") == "MR001007030000+000000310000;"
          and got["001"][1].tag == "QRP CW      " and got["001"][1].tag_shown, "channel 001 decodes")
    check(got["005"][1].mode == ("B", "FM-N") and got["005"][1].ctcss == "enc"
          and got["005"][1].shift == "+" and got["005"][1].tone_number == 12, "channel 005 decodes")
    check(got["P1L"][1].cat_mr("P1L") == "MRP1L014000000-012011210000;", "channel P1L decodes")
    check(got["008"][0] == "hidden" and got["501"][0] == "preset", "hidden and preset channels")
    check([channel_name(i) for i in (0, 98, 99, 116, 117, 129, 130)]
          == ["001", "099", "P1L", "P9U", "501", "513", "EMG"], "channel names")

    for path in paths:
        with open(path, "rb") as f:
            orig = f.read()
        r = Backup.parse(orig)
        check(r.problems() == [], "%s verifies" % path)
        check(Backup(r.kind, r.raw, r.n).to_bytes() == orig,
              "%s: decode then encode is byte-exact" % path)
        r.stamp = restamp(r.stamp, jp1006=not r.stamp & 0x20)
        again = r.to_bytes()
        changed = [i for i, (x, y) in enumerate(zip(again, orig)) if x != y]
        check(Backup.parse(again).problems() == [] and len(again) == len(orig)
              and all(520 <= i < 576 or i == 576 + 16 + STAMP_ADDR - r.base for i in changed),
              "%s: restamp touches only the stamp byte and the CRC text" % path)
    print("all self-tests passed")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("info", help="kind, CRC check and the configuration stamp")
    p.add_argument("file")
    p.set_defaults(fn=cmd_info)

    p = sub.add_parser("verify", help="exit 0 only if every file would pass the radio's checks")
    p.add_argument("file", nargs="+")
    p.set_defaults(fn=cmd_verify)

    p = sub.add_parser("restamp", help="change the configuration stamp and fix the CRC")
    p.add_argument("file")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--jp1006", choices=("on", "off"))
    p.add_argument("--region", type=int, choices=range(8), metavar="0-7")
    p.add_argument("--power", type=int, choices=range(4), metavar="0-3")
    p.set_defaults(fn=cmd_restamp)

    p = sub.add_parser("decode", help="write the EEPROM block as a raw binary")
    p.add_argument("file")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(fn=cmd_decode)

    p = sub.add_parser("encode", help="wrap a raw EEPROM block as a backup file")
    p.add_argument("raw")
    p.add_argument("--kind", required=True, choices=sorted(KINDS))
    p.add_argument("-n", type=int, default=0, help="the number in the header (default 0)")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(fn=cmd_encode)

    p = sub.add_parser("channels", help="list the memory channels in a MemList file")
    p.add_argument("file")
    p.add_argument("--all", action="store_true", help="include empty channels")
    p.add_argument("--bandstack", action="store_true", help="also list the 6x13 band-stack records")
    p.set_defaults(fn=cmd_channels)

    p = sub.add_parser("selftest", help="run the built-in tests (plus round-trips of any files given)")
    p.add_argument("file", nargs="*")
    p.set_defaults(fn=lambda a: selftest(a.file))

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (FormatError, OSError) as e:
        print("error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
