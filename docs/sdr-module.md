# The SDR module

The SDR module is the one part of the radio whose "firmware" the simulator does not run.
This page says what its update file is, what MAIN's firmware shows about its control registers, and
how `system/sdrmodule.py` models it.

Three kinds of statement are kept apart:

* **proved**: follows from the MAIN, DSP or DISPLAY firmware, or from the file itself;
* **inferred**: the most likely reading of that evidence, not confirmed on a radio;
* **chosen**: a number or behaviour picked for the model because nothing pins it down.

Addresses are in MAIN V01-15 (`work/dis/main.s`).

## 1. What `FTDX10_SDR_V0100` is

`decoded/FTDX10_SDR_V0100.bin` is 4 392 216 hexadecimal characters and a CR LF: 2 196 108 bytes of
binary. It is a **Xilinx 7-series FPGA configuration bitstream, for an Artix-7 XC7A50T (or the
XC7A35T, the same die), not encrypted, not compressed, preceded by a 4 KiB header block.** It is not a
program for any CPU.

Evidence (all proved from the file, `0x` offsets in the binary):

| offset | content | meaning |
|---|---|---|
| `0x0000` | `7c fe 28 58` | four bytes of unknown meaning (not a plain sum, 16/32-bit word sum or CRC-32 of the rest; probably a check value for the updater) |
| `0x0004`–`0x101f` | `ff` | padding |
| `0x1020` | `00 00 00 bb 11 22 00 44` | Xilinx bus-width auto-detect pattern |
| `0x1030` | `aa 99 55 66` | Xilinx sync word |
| `0x1038` | type-1 write to register `0x1f` (BSPI) = `0x26b`, then command `0x12` | SPI flash read set-up, as Vivado writes for a quad-SPI configuration image |
| `0x1090` | type-1 write IDCODE = `0x0362c093` | XC7A50T (the XC7A35T is loaded with the same code) |
| `0x1080` | COR0 = `0x02423fe5` | |
| `0x10ac` | CTL0 = `0x00000501` | decryption bit clear |
| `0x10f8` | FDRI, type-2 length 547 420 words | 5 420 frames of 101 words written in one piece: no multiple-frame writes, so not compressed |
| `0x217a70` | CRC, GRESTORE, DGHIGH, START, DESYNC | the normal 7-series start-up sequence |
| to `0x21828c` | `20 00 00 00` | NOPs |

From `0x1000` to the end is 2 192 012 bytes = 17 536 096 bits, exactly the documented configuration
length of the XC7A35T/XC7A50T. The whole-file entropy is 3.4 bits per byte and it deflates to 35 %,
which is what an uncompressed, unencrypted bitstream looks like.

There are no text strings in it (the only printable runs are look-up-table patterns such as
`33ZZZZ3333ZZ`). Block-RAM initial contents are scattered bit by bit across configuration frames, so
their absence proves nothing about a soft CPU; the last fifth of the frame data (from about `0x1b0000`)
has different statistics and is probably the block-RAM contents, and it is not empty. **Whether the
design contains a soft processor was not determined.** The control protocol (ASCII hex with a checksum,
below) is the kind of thing a small soft core or a hand-written state machine would do. Nothing here
executes or interprets the bitstream.

Since the image starts at a 4 KiB boundary after a short header, the file is probably the contents of the
FPGA's configuration flash from address 0 (*inferred*).

## 2. Who talks to the module

| from | how | what | status |
|---|---|---|---|
| MAIN | SCI5, 115200 baud, ASCII | register writes and reads (section 3) | proved |
| MAIN | pins | transmit enable (port H bit 1) and keyed-carrier (port H bit 2) outputs exist; that they reach the module is *inferred* | |
| DSP | McBSP0 in | 72 kHz real IF samples, passband centred on 24 kHz | proved (by experiment against the DSP firmware) |
| DSP | McBSP1 out | on transmit, 72 kHz real **audio-frequency baseband**, not an IF (section 5) | proved by running the DSP |
| DSP | GP6[10], GP6[11] in | transmit/receive sequencing inputs; which board signal drives them is not traced | |
| DISPLAY | RSPI3 in, by DMA | 1700-byte scope frames; the first 850 bytes are the spectrum line (bin 425 = centre, smaller = stronger) | proved |
| DISPLAY | RSPI3 out | **nothing**: in a boot and a session of span, speed, centre-mode, 3DSS and EXPAND changes the display's RSPI3 transmitted 0 bytes | proved for those actions |

So the scope's centre, span and reference level reach the module from MAIN, in registers `0x18`/`0x19`,
`0x22` and `0x27`. The display learns them from MAIN over their own link and only draws. The scope
SPEED setting, 3DSS and EXPAND cause no register write: they are the display's business (*proved for
V01-15/V01-06 by capture*). The DSP is never told a frequency.

## 3. The control link

Proved from MAIN (`0x3e1a6`–`0x3ea44`):

    write   'w' RRRR VVVV CC '\r'      answered with ACK (0x06)
    read    'r' RRRR CC '\r'           answered with 'r' VVVV CC '\r'

`RRRR`, `VVVV` are 16-bit upper-case hex; `CC` is the low byte of the sum of the characters before it.
MAIN queues up to 80 frames (`0xffa542`, 12 bytes each), sends one, waits for the reply and retries up
to three times (`0xffa92c`), with a five-tick timeout.

`0x3e8b6` queues a write (register in `r1`, value in `r0`). All but two of its callers are in one
routine, `0x3da42`, which MAIN runs continuously: it computes what each register should hold, compares
with a shadow copy in RAM (`0xffa4e4`–`0xffa534`) and writes on a difference. `0x3e362` is the
power-up sequence. `0x3e2e8` reads register 2 and `0x3e330` reads register 0 at start-up.

## 4. Register map

"Capture" means the register was seen to change that way in the simulator (MAIN's real firmware
driven by CAT, touch and PTT). Confidence: **high** = computation read in the disassembly and
confirmed by capture; **medium** = computation read, meaning inferred; **low** = guess.

| reg | value MAIN writes | meaning | confidence |
|---|---|---|---|
| read `0x00` | | version, two bytes; MAIN shows them as `HH-LL` on the version screen and in a CAT reply (`0x2d754`, `0x1c93c`) | high that it is the version; what a real module answers is unknown |
| read `0x02` | | read once at start-up, and about ten times a second while transmitting in SSB and AM; the answer is stored at `0xffa92d` and nothing reads it | meaning unknown |
| `0x03` | `0xE819`; bit 8 set when the selected filter width (`0xa762` → `0x6a1a`) is below 2600 Hz | flag word. Bit 8 = narrow (seen set in CW, RTTY, DATA and with NAR) | bit 8 medium, other bits unknown |
| `0x04` | `0xE819` + bit 5 when the frequency is below 30 MHz + bit 8 as in `0x03` + bit 10 | flag word. Bit 5: HF (first LO above the signal) rather than 50 MHz (LO below), high. Bit 10: set in normal reception, cleared for about 80 ms around every band or mode change and all through transmit (`0xff2057` bits 0, 2): a receive-enable or un-mute, medium | |
| `0x08`/`0x09` | `0xff22e6` = `0xff2358` + mode offset, in Hz, high word then low | **transmit frequency** (the suppressed carrier in SSB). Follows the dial; with split on it jumps to VFO B; RIT does not move it | high |
| `0x0A` | table `0x3e15e` by mode; bit 15 in SSB/DATA when a menu value (`0xffaba6`/`0xffaba8`) is below 2 | **modulator mode**: 0 CW, 1 AM, 2 FM, 3 LSB, 4 USB, 5 RTTY; DATA-L 3, DATA-U 4, DATA-FM 2 | high for the mode numbers (the DSP sends plain audio, so the sideband has to be chosen here); bit 15 unknown |
| `0x0B`, `0x0F` | per-mode byte pair from tables `0x3de9c`/`0x3deb8` (`0x60`/`0xA0` for most, `0x5B`, `0x62`, `0x65` for some); `0x0F` is the second byte × 16; overridden by `0xffa94d`/`0xffa94e` when non-zero; zero while `0xff2058` bit 1 | two levels, per mode | unknown (gains?) |
| `0x0C` | high byte from `{0x22, 0x28, 0x55, 0xAA}` by a 2-bit menu value (`0xffabc0`), low byte 9 | unknown | low: looks like a time constant or shape selection |
| `0x0D` | `{9, 14, 19, 0}` by another 2-bit menu value (`0xffab8c` bits 2–3) | unknown | low |
| `0x0E` | `0xffa94f` × 32 on receive (`0x1FE0` with blank alignment), `0x0800` while MAIN's transmit enable (port H bit 1) is high | changes at every transmit/receive changeover | medium that it is a level that differs between receive and transmit; which level is unknown |
| `0x12`, `0x13` | (`0x1000` + byte) × 8 and byte × 256, bytes from alignment tables `0xffa96e`/`0xffa96a` indexed by `0xff202b` & 7 | per-unit alignment values | unknown |
| `0x14` | by mode: `0xAB00` SSB and DATA, `0x9000` AM, `0xD000` FM, not written in CW/RTTY | per-mode constant | medium: modulation gain or depth |
| `0x15` | `0x2000` | constant | unknown |
| `0x18`/`0x19` | `0xff22ee`, Hz | **band scope centre frequency.** In CENTER mode the receive frequency (so RIT moves it); in CURSOR and FIX modes the start frequency (`0xff98a8`/`0xff98ac`) plus half the span (table `0x34644`: 500 Hz … 500 kHz) | high |
| `0x1E`/`0x1F` | `0x3e4cc`: `0xff22e2` + 9 005 000 below 30 MHz, − 9 005 000 above; `0xff22e2` = receive frequency + mode offset (LSB −1500, USB +1500, CW/AM/FM 0, RTTY −85) | **first local oscillator**, Hz. The centre of the receive passband is converted to a 9.005 MHz first IF. Includes RIT. Not changed on transmit | high |
| `0x20`/`0x21` | `0xff22f6` + 9 005 000; `0xff22f6` was 0 in every capture | **second conversion frequency** (first IF to the DSP's 24 kHz IF), Hz | high for the number; medium for the role |
| `0x22` | table `0x3ddae` `{1, 2, 5, 10, 20, 50, 100, 200, 500, 1000}` by the span index | **scope span in kHz** | high |
| `0x23` | `0x8000`, `0x7002` or `0x5004` by a three-way menu setting whose choices are HIGH / MID / LOW (`0xffab9e` bits 0–1, menu text at `0x1f22b`) | a scope setting, probably resolution bandwidth | medium |
| `0x24` | `0x0317` | constant | unknown |
| `0x25` | 16 × the interpolated alignment byte for the RF POWER setting (`0x3e064`) | **transmit level** (`0x0FF0` at 100 W with the seeded alignment, `0x0A30` at 50 W, `0x06F0` in AM) | high |
| `0x27` | `0x8000` + a signed byte built from the per-band scope LEVEL setting (`0x158e2`) and an alignment byte (`0xffa977`) | **scope reference level**; one step of the LEVEL knob changes it by one | high that it is the LEVEL setting; the unit (dB?) is not known |
| `0x2B`, `0x36` | per-band alignment bytes (`0xffaa58`, `0xffaa63` indexed by band `0xff2367`) × 256 and × 64 | per-band alignment | unknown |
| `0x3C` | `0xffa94c` | | unknown |

At power-up (`0x3e362`) MAIN first writes `0x03`, `0x04`, `0x08`, `0x09`, `0x18`, `0x19`, `0x24` = 0,
`0x25` = `0x0150`, `0x12`, `0x13`, `0x22` = `0x0202`, `0x27` = 0, and then the continuous routine brings
all 30 registers to their working values within 70 ms.

What the frequency registers show about the hardware (*inferred*): the receiver is a superheterodyne
with a 9.005 MHz first IF (where the roofing filters are), the module supplies the first local
oscillator and digitizes that IF, and a second, fixed conversion brings it to the 24 kHz the DSP
expects. The frequency at the centre of the DSP's passband is therefore

    below 30 MHz:   F(0x1E/0x1F) − F(0x20/0x21)
    above:          F(0x1E/0x1F) + F(0x20/0x21)

The scope has its own centre and span, independent of where the receiver is tuned, so it is fed from a
wide-band path. The transmitter has its own frequency register and takes audio, so the modulator and
the up-conversion are in the module.

Not on this link (*proved by capture*: no write follows them): attenuator, IPO/AMP, band-pass filter
selection (those are MAIN's control-bus latches, `Panel.rf_state()`), AGC, RF gain, noise blanker,
scope SPEED, 3DSS, EXPAND.

## 5. What the DSP sends on transmit

Measured by running the DSP firmware with a 1 kHz tone at 3 % of full scale on its microphone input and
looking at its McBSP1 output (32-bit samples, 72 kHz) while MAIN had it in transmit:

| mode | McBSP1 output | so the module must |
|---|---|---|
| LSB, USB | the audio itself: 1 kHz, amplitude 6.4 × 10⁷, next strongest components 86 dB down. Identical in LSB and USB | make the single sideband, choosing the side from register `0x0A` |
| AM | the same audio | add the carrier |
| FM | 1 kHz, amplitude 2.0 × 10⁸ | frequency-modulate |
| CW | all zero, key down or up | make the carrier and key it |

The DSP's output is therefore not an IF and carries no sideband or carrier: **the modulator is in the
module** (*proved* for "not in the DSP"; that register `0x0A` selects it is *inferred* from its
per-mode values). In CW nothing but a keying signal can tell the module when to transmit; MAIN's
keyed-carrier pin (port H bit 2) is the candidate (*inferred*).

## 6. The model: `system/sdrmodule.py`

`SdrModule` is MAIN's SCI5 peer (it extends `txchain.SdrLink`, so `Radio.sdr.regs`, `.writes` and
`.reads` are as before). One antenna, `Radio.stations` and/or an IQ recording, feeds everything.

**Receive.** The frequency on the centre of the DSP's 24 kHz passband is computed from registers
`0x1E`/`0x1F`, `0x20`/`0x21` and bit 5 of `0x04` as in section 4. Stations become tones at
`24 000 + (f − centre)` through `cosim.IfSource`; a recording is mixed by `signals.IqRecording`
around the same centre. The level is scaled by the attenuator and preamp that MAIN has latched on its
control bus (`Panel.rf_state()`, hardware outputs, not RAM). Because the registers are followed, RIT
and the RTTY offset now act on the received signal; the stand-ins this replaces ignored both.

**Scope.** Frames of 850 bins are built around the centre in `0x18`/`0x19` at the span in `0x22` and
sent through `cosim.RfScopeSource` (which keeps the frame format and the drawing law). CENTER, CURSOR
and FIX modes and every span therefore work as MAIN programs them.

**Transmit.** While MAIN's transmit enable is high the DSP's McBSP1 samples are modulated according
to register `0x0A` into a complex baseband centred on the transmit frequency in `0x08`/`0x09`, scaled
by the level in `0x25`:

| `0x0A` | modulator |
|---|---|
| 3, 4 | analytic signal by a 1023-tap FIR; conjugated for LSB, so audio `f` appears at carrier − `f` |
| 1 | carrier × (1 + audio) |
| 2 | frequency modulation |
| 0 | carrier keyed by MAIN's keyed-carrier pin with a 3 ms raised-cosine edge |
| 5 | plain carrier (the RTTY shift is not modelled) |

Its envelope is the exciter input of `txchain.TxChain` (in AM and FM the chain is given the carrier
level, as before, so the modulation peaks do not work the ALC). The last 4096 samples are drawn on the
scope at their offset from the scope centre while transmitting; the display firmware draws scope
frames during transmit just as on receive (*observed in the simulator*; whether a real radio's module
sends the transmitted spectrum then is *not known*). With `tx_record` set (`--tx-iq FILE`) the signal
is kept and written as a 72 kHz float IQ WAV centred on the first transmit frequency, which
`--iq FILE --iq-center HZ` can play back.

**Checks.** Every 50 ms the centre from the registers is compared with the one MAIN's RAM would imply
(`Radio.vfo_hz` and the mode offset, the old stand-ins' method). A difference that lasts half a second
is logged once (`SDR: ...`, `Radio.sdr.notes`), and the registers are followed. RIT and RTTY cause such
a line, legitimately. This check is the only reader of `Radio.vfo_hz` in the model.

Chosen, not known (none of these is a measurement):

* a 32-bit frequency takes effect when its low word is written (MAIN always writes high then low);
* before MAIN has programmed the oscillators the receiver hears only its noise floor and no scope
  frames are sent (a real FPGA would come up with some reset value);
* scope frames are sent only while there is something to show (stations, a recording, `--rf`, or
  transmit): a real module streams continuously, but frames roughly double the display's simulation
  cost; `Radio.sdr.scope_always = True` makes it continuous;
* register 0 reads `0x0100` (the update file's version), every other register reads 0;
* the SSB filter (1023 taps, Blackman: −6 dB at the carrier, stop band from 200 Hz into the other
  sideband, 7.1 ms delay), the CW edge (3 ms), FM deviation (5 kHz at a sample value of 2²⁸), AM depth
  (100 % at the audio level `txchain` takes as full SSB drive), the level a transmission is drawn at;
* the attenuator and preamp act on the receiver but not on the scope picture, and the scope shows
  nothing off the air while transmitting.

Not modelled: roofing filters and the narrow flag, bit 10 of `0x04` (decoded as `rx_enabled`, not
acted on), the scope's resolution (`0x23`) and reference level (`0x27`), the alignment and unknown
registers, images, spurs and phase noise, the second 850 bytes of a scope frame (the first half is
repeated).

`--sdr legacy` (`Radio(sdr="legacy")`) restores the separate stand-ins: `IfSource` and the IQ player
tuned from MAIN's RAM, a scope fixed at 200 kHz around the dial frequency, the transmit chain reading
the DSP's output itself, and `SdrLink` only recording.
