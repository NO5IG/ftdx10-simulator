# AUX0 (JP1007) and AUX1 (JP1008)

**Answer: nothing.** In this MAIN firmware (the image in `decoded/MAIN.seg.flat`) the two
jumpers are spare. The firmware never stores their state when it is running normally, and no
code tests the two bits of the configuration byte they would occupy. Bridging either has no
effect, with or without a factory reset.

Addresses below are in `work/dis/main.s`. "Observed" means seen in the simulator; everything
else is read from the disassembly.

## Wiring

MAIN unit control schematic (service manual page 29). The scan decoder Q1028 (74HC238) drives
KS0–KS3 while KSC is low. KSC high disables it and feeds, through diode arrays D1018–D1020, one
side of JP1001–JP1008; the other sides are the key return lines KR0–KR7 (47 kΩ pull-downs
R1189–R1196). So a bridged jumper reads 1 on its KR line when "row 4" is selected.

| Jumper | Label | KR line / bit |
|---|---|---|
| JP1001–JP1003 | TS0–TS2 | 0–2 |
| JP1004, JP1005 | PWR0, PWR1 | 3, 4 |
| JP1006 | EXP | 5 |
| JP1007 | AUX0 | 6 |
| JP1008 | AUX1 | 7 |

KR7 does not leave the board with the other return lines (the DISPLAY connector J1014 carries
KR0–KR6 only). Its other use is described under "KR7 on the key rows" below.

## How the jumper row is read

* Row 4 is selected in exactly one place, `0xa76` (`mov.b #4,@0xff23d7`, then `0x173f6` puts it
  on port B and port K `0xFFFBA3` is read). The running key scan (`0x17358`) cycles rows 0–3 only.
* `0xa76` is called only by `0xa60` (repeat until two reads agree), which has two callers:
  * `0xa26` stores the whole row: `0xFF2006` ← 0, `0xFF2007` ← all eight jumpers. Its only
    caller is `0x7e9e`, inside the full first-time initialisation `0x7e8e`, whose only caller is
    `0x7d2e` — and `0x7d2e` is **unreachable**: it follows an `rts` at `0x7d2c` and nothing
    branches or points to it (no branch target, no 24- or 32-bit constant in the image). The
    start-up code at `0x7d04` now goes to `0x7d18` (memory valid: load the stored word) or
    `0x7d34` (marker at EEPROM 4/5 not `A55A`: load the stored word, then write defaults from
    `0x7ea6`, which is *after* the jumper read). The all-jumpers path is dead code left from an
    earlier design.
  * `0xa38` keeps the stored word and takes one bit from the row:
    `new = (stored & 0xFF9F) | (row & 0x0020)`. It replaces bit 5 with JP1006, **clears bit 6
    (AUX0's position)** and leaves bit 7 and bits 0–4 as stored. Its caller `0x8e50` is reached
    from `0x1570`, which runs when EEPROM byte 9 differs from ROM byte `0x3F650` (`0x13c2`; true
    for blank memory) and from a power-on key combination (entry 3 of the table at `0x14e2`,
    dispatch at `0x14bc`).

So AUX0 and AUX1 are sampled together with JP1006 but both samples are thrown away.

## Where bits 6 and 7 of the configuration byte could come from

| Writer | Effect on bits 6, 7 of `0xFF2007` | High byte `0xFF2006` |
|---|---|---|
| `0xa38` (reset) | 6 cleared, 7 kept | kept |
| `0xdc4c` (service menu, region / power class) | both kept (`and #0xf8`, `and #0xe7`) | kept |
| `0x27f4a` (CAT `JP` write, below) | both cleared (`old & 0x20 | new & 0x1f`) | set to 0 |
| `0x7d1c`, `0x7d38` (boot) | loaded from EEPROM `0x07` | loaded from EEPROM `0x06` |

None of them takes bit 6 or 7 from a jumper. Blank memory reads `0xFF`, so a never-configured
board has bit 7 set and `0xFF2006` = `0xFF` until the `JP` command is used; the backup files of a
real radio carry the stamp `0x18` (NOTES.md section 8), so on a production radio both bits are 0.

## Who reads bits 6 and 7

Every access to `0xFF2007` and `0xFF2006` in the image is by absolute address (found by searching
the image for the address bytes; no pointer to either exists). All readers of `0xFF2007`:

| Mask | Addresses |
|---|---|
| `& 0x07` (region) | `0xb16 0x1502 0x153a 0x8094 0x80a0 0x80ac 0x8522 0x8730 0x87bc 0x9f58 0xaf04 0xedcc 0x156f8 0x15746 0x16fa4 0x1aa52 0x1be56 0x32b10` |
| `& 0x18` (power class) | `0x1502 0x153a 0x810c 0x15956 0x159ce 0x3bb84 0x3bca0` |
| `& 0x1f` | `0x8ae`, `0x2d87a`, `0x2d994` (the last two check the header of an `E0`/`E8` data block received over CAT) |
| bit 5 | `0x32b06` (transmit range) |
| whole byte, copied or compared | `0x8f2c` (save to EEPROM `0x07`), `0x195e2`/`0x19636` (stamp at EEPROM `0x414`), `0x21888` (backup load: stamp must equal the byte), `0x2d820`/`0x2d930` (header of an `E0`/`E8` block sent), `0x27fac`… (`JP` read) |

`0xFF2006` is only saved (`0x8f22`), sent in the `E0`/`E8` header (`0x2d814`, `0x2d924`) and
reported by `JP` (`0x27f86`). Nothing interprets bit 6, bit 7 or the high byte. The only way
they can matter is the whole-byte comparison at `0x21888`: a backup file loads only if its stamp
equals the byte, bits 6 and 7 included.

## The `JP` command

The CAT command table (names at `0x27cf2`, 126 entries) ends with six commands missing from the
manual: `SP VE JP ZZ E0 E8`. `JP` (handler `0x27e7a`) is the factory's way to set the version:

* `JP0010;` answers `JP0010` + the word in hex + its complement in hex + five bytes from EEPROM
  `0x2F0` in hex.
* `JP0010` + word + complement + `;` (eight hex digits; rejected unless the two halves are
  complements) writes bits 0–4, keeps bit 5, clears bits 6–7 and the high byte, saves the word,
  and stores five bytes from RAM `0xFF9886` at EEPROM `0x2F0` (in the run below they read
  `26 12 02 03 12`: the date and time of the write).

MAIN has two CAT ports with separate dispatch tables. The table for SCI1 (`0x2e0c4`; the port
`Radio.cat()` uses, 4800 baud) answers `?;` to `AI SP JP ZZ E0 E8`. The table for SCI2
(`0x27afa`; 38400 baud, presumably the USB port) has them. SCI2 commands are processed only while
bit 7 of port register `0xFFFF43` is low (`0x279a2`; presumably the CTS line) unless a flag
tested at `0x27982`–`0x27998` is clear (presumably the menu's RTS setting). Observed: with the
bit high SCI2 answers nothing, with it low it answers.

## KR7 on the key rows: roofing filter detect (not the AUX jumpers)

`0xa92` (called once at power-up from `0x830`) samples KR7 with row 0 and then row 1 selected and
stores the results as bits 0 and 1 of `0xFF2001`. On the schematic KR7 is driven on those rows by
PNP transistors: Q1019 from KS-0 gated by the line CWN, Q1020 from KS-1 gated by CWW (and Q1041,
Q1051 from KS-2, KS-3 gated by FIL3, FIL4, which the firmware never samples). The key scan masks
bit 7 out of the rows it compares for power-on key combinations (`0x1466`).

| `0xFF2001` | Source | Meaning | Readers |
|---|---|---|---|
| bit 0 | KR7 on row 0 (CWN) | 300 Hz roofing filter fitted | `0x2bde8` (`RF05;` allowed), `0x33dae`, `0x1295a`, `0x128a8` |
| bit 1 | KR7 on row 1 (CWW) | 500 Hz roofing filter fitted | `0x2bdd4` (`RF04;` allowed), `0x33df2`, `0x1296a`, `0x128b4` |

The service command `SP` returns the byte for address `0xFFFF` (`0x2d186`). This has nothing to
do with JP1008: the jumper only connects KR7 to the KSC line, which is low whenever a key row is
selected, and the diode blocks it.

## Observed in the simulator

Every run: `Radio(dsp='stub', afcpu='stub', …)`, 13 s boot, then the RAM and EEPROM word, a
screenshot, `ID;`, `RF0;`, `IF;`, and PTT at 7.25 and 7.35 MHz (USA, 100 W).

| Setup | Word in RAM and EEPROM after boot | Anything different |
|---|---|---|
| Blank memory, AUX0/AUX1 = open/open, bridged/open, open/bridged, bridged/bridged | `FF18` in all four | Nothing: identical screenshots, `ID0761;`, `RF07;`, transmit at 7.25 MHz, refused at 7.35 MHz |
| Blank memory, EEPROM `0x07` pre-set to `0xD8` | `FF98` | bit 6 cleared by the reset, bit 7 kept, as `0xa38` says |
| Initialised memory, EEPROM `0x07` = `0x18`, `0x58`, `0x98`, `0xD8` | as stored | Nothing: identical screenshots and the same answers and transmit limits |
| `JP0010;` on SCI2 with word `FFD8` | — | answers `JP0010FFD80027FFFFFFFFFF;` |
| `JP001000D8FF27;` on SCI2 | `0018` | bits 6, 7 and the high byte cleared; `JP0010;` then answers `JP00100018FFE72612020312;` |
| `JP0010;` on SCI1 | — | `?;` |
| KR7 high on row 0 at power-up | `0xFF2001` = `01` | `RF05;` accepted (`RF0;` → `RF0A;`), `RF04;` → `?;` |
| KR7 high on rows 0 and 1 | `0xFF2001` = `03` | `RF04;` and `RF05;` accepted; in CW `RF0;` answers `RF09;` instead of `RF07;` |
| KR7 high on row 1 only (the simulator's default) | `0xFF2001` = `02` | `RF04;` accepted, `RF05;` → `?;`; in CW `RF0;` answers `RF09;` |
| KR7 low on both | `0xFF2001` = `00` | `RF04;` and `RF05;` → `?;` |

The high byte is `0xFF` in these runs only because the simulator starts from blank memory and
seeds just EEPROM `0x07`.

Simulator: `Panel.set_roofing_filter(300 | 500, fitted)` sets the detect levels; the 500 Hz
filter is fitted by default, as in every radio, and the 300 Hz one is not.

## Not established

* What AUX0 and AUX1 were meant for. The dead path at `0x7e8e` shows the designers once read
  all eight jumpers at first power-up; nothing says what the last two would have selected.
* Other firmware versions, and the DISPLAY firmware, were not searched. The DISPLAY unit cannot
  see the jumpers itself (they are on MAIN's key matrix); whether MAIN ever sends it the
  configuration byte outside backup data was not traced.
* Whether the 0x21888 stamp comparison really refuses a file when only bit 6 or 7 differs was
  not run; it follows from the whole-byte `cmp.b`.
* The polarity of CWN / CWW at the RF unit, and which SCI is which connector, are inferred from
  net names. That `0xFFFF43` bit 7 is CTS is inferred from how the code uses it.
* `SP`, `ZZ`, `E0`, `E8` and the power-on key table at `0x14e2` were not decoded further.
