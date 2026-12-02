# The firmware update from the SD card

How the radio reprograms itself, read out of DISPLAY V01-06 (`work/dis/display.s`; all
addresses below are in that image unless marked) and IFDSP V01-20. Statements marked
*inferred* were deduced from the code and not confirmed on a radio or against the schematic.
What the simulator does with each part is in the last section.

## Summary

The DISPLAY CPU is the programmer for everything. MAIN takes no part: it is held in reset (or in
its mask-ROM boot program) from the moment the first target starts until the restart at the end.
There is no update code in the MAIN firmware.

| # | target | file stem | who writes the memory | link from the display | storage |
|---|---|---|---|---|---|
| 0 | MAIN | `FTDX10_MAIN_V` | the H8SX's built-in boot program (boot mode) | SCIF5, 19200 then 57600 baud | H8SX on-chip flash, user MAT |
| 1 | DISPLAY | `FTDX10_DISPLAY_V` | the display itself | SPI multi-I/O controller (SPIBSC0) | serial NOR flash, the application slot not in use |
| 2 | DSP | `FTDX10_IFDSP_V` | something on the DSP that answers after reset; not the application in the file (see below) | SCIF5 switched to the DSP, 38400 baud | the DSP's boot memory; which device is not known |
| 3 | SDR | `FTDX10_SDR_V` | the SDR module | SCIF5 switched to the SDR module (ASCII register commands) plus RSPI channel 2 for the data | flash in the SDR module, 4 KiB sectors |
| 4 | AF | `FTDX10_AFCPU_V` | the RX651's built-in boot program (boot mode) | SCIF4, 9600 then 115200 baud | RX651 on-chip flash |

Targets are done in that order (the loop at `0x2010d764` walks a five-entry object table at
`0x2087c8ec`), each only if its box is ticked. At the end the display restarts the whole radio.

## Entering it

* FUNC, EXTENSION SETTING, SD CARD, scroll down, DONE beside FIRMWARE UPDATE. This is the only
  entry Yaesu's manual describes; it gives no power-on key combination.
* The page lists the five targets with the version found on the card, a state (`Ready`,
  `(Broken file)`, `(No such file)`) and a tick box. UPDATE asks `UPDATE?` (OK / CANCEL), then
  the list shows a progress bar per target, `Waiting`, `(Skipped)`, `Finished` or `failed`, with
  `DO NOT TURN OFF POWER`.
* The work is done by an RTOS task named `fwupdate` (entry `0x2010d71c`, definition at
  `0x20164144`). Other tasks with related names exist (`dspup` `0x2010cde4`, `uptest`
  `0x2010f048`, `sdrup` `0x201111cc`, `sdmenu` `0x201106e4`); `uptest` and `sdrup` contain
  factory variants of the same programmers driven by script files (`I:\rom_writer.dat`,
  `I:\AH076H_IFDSP.dat`) and have not been followed.
* The image also contains a second user interface with the strings `YAESU FTDX10 BOOT LOADER
  V01-00`, `MAIN FIRMWARE FILE [ OK ]`, `STEP 1 of 2.`, `INSERT FIRMWARE SD CARD.` (code around
  `0x20158800`-`0x2015a000`, programmers at `0x2015e09c`...). This is what draws "FIRMWARE
  UPDATE" when MAIN does not answer at power-on. It has not been followed in detail.

## Finding and checking files

* The directory searched is `I:\FTDX10` (`0x2010d6dc`, scan at `0x2010d4f4`), not the card's top
  directory. Yaesu's text says the same ("directly under the FTDX10 folder") although its
  picture suggests otherwise.
* A name matches a target if it is `<stem>NNNN.sfl` (`0x2015eefc`; compared without regard to
  case since the card holds `.SFL`). With several candidates the highest name wins. `NNNN`
  becomes the version shown, `NN-NN`.
* Checking a file (`0x20114e64`) is the same check as for MEM LIST and MENU backups:

  | bytes | content |
  |---|---|
  | 0-575 | nine 64-byte text lines. Line 4 (`[PRODUCT NAME]`) is kept; the ninth is `<kind> <length> <CRC>` padded to 64 characters |
  | 576- | the image, each byte with a repeating 43-byte key added |

  The CRC is CRC-32 over the *encoded* bytes from 576 to the end, followed by `A6 EC 9E 13`
  (`0x20114c28`), printed as eight hex digits. `<kind>` (`MC`, `PC`, `ID`, `SR`, `AD`) and
  `<length>` (the file's size in decimal) must be present but are not compared with anything.
  The key is the one in `work/sfl.py`; `decoded/*.bin` are the images as the programmers see
  them. All five files in `firmware/` pass (computed with `zlib`).
* Further per-target checks: MAIN's S-records must parse with good checksums and fit below
  0x80000 (`0x2010dbc8`); the SDR file must be exactly 4 392 794 bytes long (`0x2015edc4`).
* A box starts ticked when the file's version differs from the version the unit reports.
* A DISPLAY file whose product-name field is `#UP0` is treated as a replacement for the first
  stage loader instead (written at flash offset 0, header at 0x3C0000). No such file is in the
  set.

## Control pins and the UART switch

Display port pins, by the functions that drive them (pin *functions* are inferred from use):

| pin | function | helper |
|---|---|---|
| P7.10 | MAIN reset, 1 = in reset | `0x20101c00` |
| P10.4 | MAIN mode pin: 1 at release = boot mode | `0x20101c18` |
| P7.11 | set to 1 before every target and at the restart; power hold while MAIN is down, *assumed* | `0x201004d0` |
| P2.6 | reset of the DSP, AFCPU and SDR side, 1 = in reset (setting it also clears P10.6) | `0x20101ce8` |
| P10.6 | AFCPU boot-mode pin | `0x20101c48` |
| P11.0 | SDR module reset | `0x20101cd0` |
| P2.4, P2.5, P10.1 | where SCIF5 goes (`0x20101c78`): none = MAIN, P10.1 = SDR module, P2.5 = IF DSP, P2.4 = a second DSP that is not fitted | |

SCIF5 is the ordinary 115200-baud link to MAIN's SCI4; SCIF4 is the ordinary link to the AFCPU.

## MAIN: H8SX boot mode

`0x2015f03c`. The S-records are parsed into a 512 KiB buffer preset to 0xFF. Then P7.11 = 1,
P10.4 = 1, P7.10 = 1, P2.6 = 1, 10 ms, P7.10 = 0: MAIN comes out of reset in boot mode, and
`0x2010df34` speaks Renesas' boot-mode protocol to its ROM on SCIF5:

1. 19200 baud. `00` up to 30 times until `00` comes back, then `55` expecting `E6`.
2. `20` (supported devices; the 4-byte device code in the answer is kept), `10` (select that
   code), `27` (programming unit: the answer must be 0x0080), `11 01 00` (clock mode 0),
   `3F 07 0240 0456 02 04 02` (57600 baud, 11.10 MHz input, multipliers 4 and 2), then at 57600
   `06` expecting `06`.
3. `40` (enter the programming state, which erases the flash; 10 s allowed), `4F` (status,
   error byte must be 0), `4C` and `4D` (blank checks), `4F`, `43` (program the user MAT).
4. `50 <address:4> <128 bytes> <sum>` for every 128-byte block that is not all 0xFF, each
   answered `06`; finally `50 FF FF FF FF <sum>`.

Every multi-byte command ends with a byte making the sum zero. Errors return
`(source line << 16) | detail`. MAIN is left sitting in its boot program.

## DISPLAY: its own serial flash

`0x2015f3f4`. The flash is reached through a small driver (`0x20104e5c`-`0x20105554`) that uses
SPIBSC0 at `0x3FEFA000` in manual mode with data-only transfers, and is also readable at
`0x18000000`. Commands issued: `06` write enable, `D8` 64 KiB erase, `02` page program
(256 bytes), `05` status (waits for bits 7 and 0 clear), `35`, `0B` read, `98` global unprotect;
three address bytes.

Layout (defaults at `0x20115c10`, used when the loader passed nothing):

| offset | content |
|---|---|
| 0x000000 | first-stage loader (`#UP0` target); its header at 0x3C0000 |
| 0x3D0000 | read once at start-up (`0x20102df0`), purpose not followed |
| 0x3E0000 | header of application slot 1 |
| 0x3F0000 | header of application slot 2 |
| 0x400000 | application slot 1 |
| 0xA00000 | application slot 2 |

A header is 20 bytes: `11111111`, image length, two zero words, CRC-32 of the image (words
little-endian). At start-up the application copies a 96-byte block whose address the loader
left in SPIBSC1's register `0x3FEFB018` to `0x20946b04`; its first word is the running slot
(1, 2, or 0xBBBB for the loader itself). If the register is zero it assumes slot "0" and the
table above.

The update erases the header and the image area of the slot *not* running (slot 1 unless slot 1
is running), programs the decoded image 256 bytes at a time, each page checked by reading it
back through the memory window (`0x201042c4`), writes the header, and finally erases the other
slot's header so that only the new one is valid. The loader that chooses a slot at power-on is
not in the update files; that it takes the slot with a valid header is *inferred*.

## DSP

`0x2015f2c0` -> `0x2010ab8c`. SCIF5 is switched to the DSP, P2.6 pulses for 50 ms, and after
1.5 s the display sends `07` at 38400 baud until it is answered `06` (five tries). It then
sends the decoded file (the AIS image, unchanged) in 1024-byte pieces, waiting up to 10 s for
`06` after each.

The DSP's UART is the one MAIN normally uses. What answers `07` is not known. It is not the
IFDSP application in the update file: run on the simulator's DSP core, V01-20 answers `F0` with
its version but sends nothing back for `07` or `09`, whether or not it has been asked its
version first. *Inferred*: a first-stage program in the DSP's boot memory, which is not in any
update file, listens for `07` after reset, stores the image it is sent, and otherwise starts the
stored image. (The application does contain what looks like an AMD-style flash unlock sequence,
writes of `AA` to `0x60000AAA` and `55` to `0x60000555` on EMIFA CS2 at IFDSP `0x11808208`, but
it is reached from signal-processing code and has not been explained.)

## SDR module

`0x2015ed70` -> `0x20110fd8`. P11.0 pulses for 50 ms, 1.7 s wait, SCIF5 switched to the SDR
module. The display then uses the module's ASCII register protocol (the same `w`/`r` frames
MAIN uses on its own port to the module) to drive a flash behind it: sector erase commands
built from `0x240000 + (sector << 12)`, status polls, and the data itself (the file is ASCII
hex; 8192 characters become one 4096-byte sector) clocked out on RSPI channel 2
(`0x20110d44`). The registers involved (`0x30`-`0x32` and `0x3000`... with a unit number) are
not otherwise known. Nothing in the update files runs on the SDR module, so the far side of
this is unknown.

## AF (AFCPU)

`0x2015f198` -> `0x2010cb14`. P10.6 = 1 and a P2.6 pulse put the RX651 in boot mode; SCIF4 at
9600 baud, then 115200. The framing (`01 <len:2> <cmd> ... <sum> 03`, answers starting `81`)
is the RX65N-family boot firmware protocol: inquiries, erase, write of the S-record contents by
area, and a read-back/CRC pass (`0x2010c0bc`-`0x2010c9ec`, `0x2010b2ac`-`0x2010bf20`).

## The restart

`0x20114fb8`, after the last target or after the `UPDATE ERROR` / `SYSTEM WILL REBOOT` screen:
SCIF5 back to MAIN, SDR and DSP-side resets pulsed, P10.4 = 0, P7.10 pulsed so that MAIN
starts its (new) firmware, and then the display resets itself with the watchdog
(`0x20100268`: `WRCSR` reset enable, counter 0xFF, start).

## In the simulator

`python3 system/fw_update.py --target main` (or `display`) runs the procedure from the radio's
own page and checks the result. State per target is in NOTES.md section 8.

* `sim/ftdx10sim/spibsc.py`: SPIBSC0 manual mode and a 25-series NOR flash whose contents are
  also the memory at `0x18000000`. Erase and program take no time.
* `system/fwupdate.py`: the control pins, the SCIF5 switch, a model of the H8SX boot program
  following Renesas' published protocol (the ROM itself is not available; the device code,
  device name and reply times are assumptions), the watchdog reset, and `reboot()`, which
  builds the radio as it is after the restart and stands in for the display's missing
  first-stage loader: it loads the application of a slot whose header and CRC are good, and
  passes no slot information, so the application again assumes the default layout.
* Bytes the display sends with SCIF5 switched to the DSP or the SDR module go nowhere
  (`radio.fw.unrouted` counts them).

Observed: MAIN, 2029 blocks of 128 bytes in about 55 virtual seconds, flash equal to the
S-record contents with everything else blank; DISPLAY, 54 block erases and 13179 page programs,
slot 1 equal to the decoded image, header `11111111`, `003379DC`, 0, 0, `40C8A92D`, slot 2's
header erased. In both cases the restart sequence and the watchdog reset followed. With only the
DSP ticked the display resets it, switches SCIF5 over, gets no answer, and puts up the
`UPDATE ERROR` / `SYSTEM WILL REBOOT` box, which waits for OK to be touched.

| | |
|---|---|
| ![the list](images/fwupdate-list.png) | ![MAIN being programmed](images/fwupdate-progress.png) |
| ![the DSP target failing](images/fwupdate-error.png) | |

The normal screen shows through behind the page in these pictures; that may be the simulator's
compositing rather than the radio.
