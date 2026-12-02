# tools

## ftdx10_backup.py — the radio's SD-card backup files

Standalone (Python 3 standard library only; the simulator is not needed).

    python3 tools/ftdx10_backup.py info FILE            # kind, CRC check, stamp in words
    python3 tools/ftdx10_backup.py verify FILE...       # exit 0 only if all would be accepted
    python3 tools/ftdx10_backup.py restamp FILE -o OUT [--jp1006 on|off] [--region N] [--power N]
    python3 tools/ftdx10_backup.py decode FILE -o RAW.bin
    python3 tools/ftdx10_backup.py encode RAW.bin --kind MemList|Menu -o FILE
    python3 tools/ftdx10_backup.py channels FILE [--all] [--bandstack]
    python3 tools/ftdx10_backup.py selftest [FILE...]   # built-in tests; round-trips any files given

`restamp` changes the configuration stamp (below) and the CRC and nothing
else.  `decode`/`encode` round-trip byte-exactly.  `selftest` builds its own
images, so it needs no real file; given real files it also checks that each
verifies, re-encodes identically, and restamps touching only the stamp byte
and the CRC text.

### File format

The radio writes `FTDX10/MemList/<name>.dat` (32592 bytes) and
`FTDX10/Menu/<name>.dat` (792 bytes).

| File offset | Content |
|---|---|
| 0..575 | Nine 64-byte text lines (62 characters + CR LF).  Eight are blank; the ninth is `<Kind>  <n>  <CRC>` padded with spaces: Kind is `MemList` or `Menu`, n a decimal number (0 in every file seen, meaning unknown), CRC eight upper-case hex digits. |
| 576..591 | 16-byte prefix, scrambled: all zero for MemList, `01` then zeros for Menu. |
| 592..end | A block of MAIN's settings EEPROM, scrambled: MemList = 0x0300..0x7FFF (32000 bytes), Menu = 0x03C8..0x048F (200 bytes). |

*Scrambling*: a 43-byte key is added to each byte modulo 256.  The key starts
from its first byte at file offset 592 (so offset 576 uses key index 27):

    03 01 02 05 07 0c 0e 0f 18 1d 20 22 2a 2b 08 09 0a 10 13 14 15 1a
    1f 21 28 23 26 1e 27 1b 12 11 16 19 17 24 25 29 1c 0d 0b 06 04

*CRC*: standard CRC-32 (`zlib.crc32`) over file[576:] followed by the four
bytes `A6 EC 9E 13`.  The DISPLAY unit refuses a file whose CRC does not
match (writer near 0x2010F95C in the DISPLAY firmware, format string
`"%s  %d  %08X"` at 0x2010FBC4).

### The configuration stamp (EEPROM 0x0414)

Both kinds of file include EEPROM address 0x0414, a copy of MAIN's
configuration byte (RAM 0xFF2007) that MAIN writes there (0x195E2, 0x19636).  On load MAIN compares it with its own byte (0x21880) — the whole
byte — and answers FILE ERROR unless they are equal.  So a file moved between
two radios, or saved before and loaded after bridging JP1006, is refused
until restamped.

| Bits | Meaning |
|---|---|
| 0-2 | Region (table below) |
| 3-4 | Power class: 3 = 100 W, 0 = 50 W, 1 = 10 W with 20 W in one slot, 2 = 10 W |
| 5 | JP1006 bridged (the "MARS mod"): wide transmit |
| 6-7 | Not used by any code found |

### MemList block layout

EEPROM addresses.  A *record* is 90 bytes, the image of MAIN's working VFO
record at RAM 0xFF206C.

| Address | Size | Content | Source |
|---|---|---|---|
| 0x0300 | | Settings (the Menu file is the slice 0x03C8..0x048F of this), CW message text at about 0x078A..0x0A7F, a 402-byte area at 0x0A80 cleared by 0x8CC4 — not decoded here | |
| 0x0C12 | 6 x 13 x 90 | Band-stack records: six groups (0x0C12, 0x10A4, 0x1536, 0x19C8, 0x1E5A, 0x22EC) of 13 bands | 0x8436, 0x9CDE |
| 0x277E | 2 + 1 + 10 | Three small fields (RAM 0xFFAC4C, 0xFFAC4E, 0xFFAC4F) — not decoded | 0x9DF6 |
| 0x278B | 10 x 90 | Ten more records, indexed 0..9 by 0x9DE8; probably the quick memory bank, not confirmed | 0x84C2 |
| 0x2BC3, 0x2C1D | 2 x 90 | The two working records saved across power-off | 0x9D54 |
| 0x2C77, 0x2C78 | 1 + 1 | Selected memory channel index, one per side | 0x9FCA |
| 0x2C79 | 16 | Bitmap, bit n of byte n/8 = channel index n is *shown* (CAT `MR` answers `?;` when clear) | 0x9F28 |
| 0x2C89 | 16 | Bitmap: channel index n *holds data*.  Erasing a channel clears only the first bit; the data stays and the channel can be brought back | 0x9F18, 0x9E2E |
| 0x2C99 | 131 x 90 | Memory channel records, index 0..130 | 0x9D9C |
| 0x5AA7 | 13 x 4 | One frequency per band (RAM 0xFF98A8), purpose not traced | 0x8CD8 |
| 0x5ADB | 13 x 6 | Thirteen entries of a frequency and two bytes — not decoded | |
| 0x5B29..0x7FFF | | Zero in the file seen | |

Channel index to name (table at MAIN 0x2A794): 0..98 = `001`..`099`,
99..116 = `P1L`,`P1U`..`P9L`,`P9U`, 117..129 = `501`..`513` (5 MHz presets),
130 = `EMG`.  Which of 501..513 exist comes from a ROM bitmap, not from the
file: seven for region 2, ten for the others (0x9F56), and they are offered
only in regions 0 and 2; `EMG` only in regions 0 and 1.

#### Record

Decoded from the code that formats the CAT `MR`/`MT` answers (0x29CF0) and
the mode lookup (0x2A8BC):

| Offset | Field |
|---|---|
| +0 bits 0-3 | Mode: 0 LSB, 1 USB, 2 CW-U, 3 CW-L, 4 AM, 5 FM, 6 RTTY-L, 7 RTTY-U, 8 PSK, 9 DATA-L, 10 DATA-U, 11 DATA-FM |
| +1 bit 4, bit 3 | RX clarifier on, TX clarifier on |
| +2 bits 2-3 | Repeater shift: 01 simplex, 1x plus, 00 minus |
| +3 bits 3-5 | CTCSS: 0 off, 1 encode, 2 encode + decode |
| +4 bit 4, bit 1 | Narrow for FM / DATA-FM, narrow for AM |
| +5 bit 7 | Show the tag in place of the frequency |
| +70 | CTCSS tone number — inferred only: the factory default is 8 (88.5 Hz) for region 1 and 0 for the rest (0x87BA) |
| +72 | Clarifier offset, signed 16-bit big-endian, Hz |
| +74 | Frequency, unsigned 32-bit big-endian, Hz |
| +78 | Tag, 12 characters, space padded |

Checked in the simulator by writing synthetic channels into the EEPROM image
and reading them back with `MR`/`MT`: frequency, mode (including FM-N),
CTCSS encode, plus shift, tag and tag flag, and that a channel whose "shown"
bit is clear answers `?;`.  Not checked there: the clarifier fields (the
firmware zeroes them on recall unless RAM 0xFF200E bit 0 is set, 0xA2B6), the
tone number, AM/DATA-FM narrow, minus shift.  Two fields of the `MR` answer do
not come from the record at all: the channel name echoed is the radio's
selected channel and P7 is its VFO/memory state.

Unknown: +0 bits 4-7; +1 bits 0-2 and 5-7 (bit 7 is tested at 0x9FE2);
the other bits of +2..+5; +6..+9; +10..+69, six 10-byte groups shaped like
per-mode-group filter settings (two words of 0x0096 and two small numbers
each); +71.

## Region values

MAIN's configuration byte (RAM 0xFF2007, EEPROM 0x0007) carries the region
in bits 0-2.  What each value changes, all from static analysis of
`decoded/MAIN.seg.flat`:

* **Transmit ranges** — 0x32A76 allows transmit when the transmit frequency
  (RAM 0xFF2358) lies inside one of the ranges of a table chosen at 0x32AEE:
  by region through the pointer table at 0x32B2A, unless JP1006 or a
  service flag overrides it (below).  A 5 MHz memory channel takes a
  separate path (0xA902 / 0x110C8) and does not need a range.
* **Keyboard language default** — table at 0x1BE70 indexed by region.
* **Preset channels** written at reset (0x8522): 501..513 from 0x884E
  (region 0) or 0x8904 (region 2), `EMG` from 0x89BA (region 0) or 0x89C8
  (region 1).
* **Time-out timer default** 10 min instead of OFF for regions 2, 3, 7
  (0x80AC, 0x80E4).
* **Default CTCSS tone** 88.5 Hz for region 1 (0x87BA, 0x1AA52).

Transmit ranges in MHz (upper edges exclusive; the table stores edge − 1 Hz):

| Region | 160 m | 80 m | 60 m | 40 m | 30 m | 20 m | 17 m | 15 m | 12 m | 10 m | 6 m | 4 m |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 1.8–2.0 | 3.5–4.0 | channels | 7.0–7.3 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–54 | – |
| 1 | 1.8–2.0 | 3.5–4.0 | – | 7.0–7.3 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–54 | – |
| 2 | 1.81–2.0 | 3.5–3.8 | 5.25–5.4065 | 7.0–7.2 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–52 | 70–70.5 |
| 3 | 1.8–2.0 | 3.5–3.8 | 5.3515–5.3665 | 7.0–7.2 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–52 | – |
| 4 | 1.83–1.85 | 3.5–3.8 | – | 7.0–7.1 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–52 | – |
| 5 | 1.8–2.0 | 3.5–4.0 | – | 7.0–7.3 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–54 | – |
| 6 | 1.8–2.0 | 3.5–4.0 | – | 7.0–7.3 | 10.1–10.15 | 14.0–14.35 | 18.068–18.168 | 21.0–21.45 | 24.89–24.99 | 28.0–29.7 | 50–54 | – |
| 7 | 1.8–2.0 | 3.5–4.0 | 5.3515–5.3665 | 7.0–7.5 | 10.0–10.5 | 14.0–14.5 | 18.0–18.5 | 21.0–21.5 | 24.5–25.0 | 28.0–30.0 | 50–54 | – |

Tables: region 0 at 0x32B6E, 1 at 0x32BC0, 2 at 0x32C12, 3 at 0x32C74,
4 at 0x32D28, 5 at 0x32D7A, 6 at 0x32DCC, 7 at 0x32CCE (a 16-bit count, then
pairs of 32-bit low/high edges in Hz).

Identification:

| Region | Name | Evidence | Confidence |
|---|---|---|---|
| 0 | USA | US band edges; 60 m only as the five US channels in USB and CW (501..510); emergency channel 5167.5 kHz (Alaska); keyboard ENGLISH(US) | High |
| 1 | Japan | Keyboard JAPANESE; emergency channel 4630 kHz CW; default tone 88.5 Hz; the 50 W and 10 W power classes get special handling only here (0x153A).  Its transmit table is the same as region 0 — it is not narrowed to the Japanese allocations | High |
| 2 | UK | 4 m band; UK 60 m span 5.25–5.4065 MHz and the UK 5 MHz preset channels (5258.5 … 5403.5 kHz); 160 m from 1.81; keyboard ENGLISH(UK) | High |
| 3 | Europe | WRC-15 60 m band 5351.5–5366.5 kHz; 80 m to 3.8, 40 m to 7.2, 6 m to 52; keyboard GERMAN; time-out timer default as region 2 | Medium-high for "the general European version" |
| 4 | A restricted European-style version | 160 m only 1.83–1.85, 40 m only 7.0–7.1, no 60 m, 6 m to 52; keyboard ENGLISH(US).  Those edges match older national allocations (Italy's 160 m is 1.83–1.85), but nothing in the firmware names the market | Low |
| 5 | Unidentified, behaves as USA without the 60 m and emergency channels | Same ranges and keyboard default as region 0; none of the region-specific presets | Low |
| 6 | Unidentified, as 5 | Same as 5, except that it shares with regions 0, 2, 3 a power-on option flag (0x1502 sets RAM 0xFF204A bit 7) | Low |
| 7 | A wide-band European-style version | Every band widened to round edges (7.0–7.5, 14.0–14.5, 28–30 …) plus the WRC-15 60 m band; keyboard GERMAN; time-out timer default as regions 2 and 3 | Low |

### What JP1006 (bit 5) changes

Only one thing reads it: 0x32B06.  With the bit set the region table is
replaced by the one at 0x32B54 for every region:

    1.8–30.0 MHz, 50–54 MHz, 70–70.5 MHz

So the jumper opens general-coverage transmit across HF, the whole 6 m band
and 4 m, and nothing else (receive coverage, presets and menu defaults do
not look at it).  It is also part of the stamp, so backups made before and
after the modification do not load into each other.

One further override sits ahead of both: if RAM 0xFF2020 bit 7 is set
(0x1562, apparently a power-on key combination; not traced) the table at
0x32B4A is used, a single range 1.8–75.0 MHz.

### Checked in the simulator

`Radio(nvram=b"", region=N, power=3, jp1006=…)`, set the VFO over CAT, key
the PTT line and read MAIN's transmit-enable output.  All sixteen trials
agree with the tables above:

| Setup | Transmits | Refused |
|---|---|---|
| Region 2 | 7.15, 5.3, 70.2, 50.5 MHz | 7.25, 3.9, 52.5 MHz |
| Region 0 | 7.25, 52.5 MHz | 5.3, 70.2, 10.2 MHz |
| Region 0 + JP1006 | 5.3, 10.2, 70.2 MHz | 45.0 MHz |

Regions 1 and 3..7 were decoded from the tables only.
