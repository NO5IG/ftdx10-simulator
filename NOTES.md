# Notes

What this project is, how it is put together, what has been learned about the radio, and what
is still a stand-in. For how to build and run it see [QUICKSTART.md](QUICKSTART.md). Each
directory has its own README with the details of that processor.

Addresses are in the firmware versions in `decoded/`: MAIN V01-15, DISPLAY V01-06, IFDSP V01-20,
AFCPU V01-00. Statements marked *inferred* were deduced from the firmware or schematic and not
confirmed on a real radio.

## 1. The radio, as the simulator sees it

Four processors run their real, unmodified firmware. A fifth part, the SDR module, does not.

| unit | chip | emulated by | speed | directory |
|---|---|---|---|---|
| DISPLAY | Renesas RZ/A1H, Cortex-A9 | Unicorn | 300 M instructions/s | `sim/` |
| MAIN | Renesas H8SX | core derived from GDB's simulator | 10 M instructions/s | `main/` |
| AFCPU (audio scope) | Renesas RX651 | core derived from GDB's simulator | | `afcpu/` |
| IF DSP | TI TMS320C6746 | cycle-stepped C674x core written here | 368.64 MHz | `ifdsp/` |
| SDR module | FPGA (Xilinx Artix-7) and RF front end | **not emulated**; behavioural model in `system/sdrmodule.py` | | |

`system/cosim.py` (`Radio`) connects them and steps them against one virtual clock. Time is
counted in executed instructions, so behaviour is deterministic and does not depend on how fast
the host is. `system/web/` puts a browser front panel on top.

The display runs at 300 M instructions per virtual second because at lower speeds its UI task starved its own link tasks and it stopped acknowledging MAIN.
(That was observed before the FIQ fix in section 3 and has not been re-examined since.)

How they talk:

    front panel keys, LEDs, knobs ── MAIN ──115200 baud, framed, ACK/NAK── DISPLAY ── LCD, touch, SD card
                                      │  │                                    │
                         38400 baud   │  └─ CAT (SCI1, 4800 baud)             └─38400 baud + SPI── AFCPU
                                      │
                                    IF DSP ══ 72 kHz samples ══ SDR module (model) ── scope frames ── DISPLAY
                                      (MAIN also programs the SDR module: SCI5, 115200 baud)
                                      ║
                                   audio codec

* **MAIN and DISPLAY** (MAIN SCI4, display SCIF5): frames of `[type][payload][checksum]`, answered
  with ACK `06` or NAK `15`. MAIN sends status frames (frequency, mode, meters, menu contents); the
  display sends touch and UI events. `Radio.log` records every byte.
* **MAIN and DSP** (MAIN SCI0): three-byte register writes `[register][low][high]`, acknowledged with `06`, and one-byte polls (`F0` version, `A1` receive level, `A5` transmit meter).
  The DSP ignores register writes until it has been asked its version.
  MAIN repeats each write three times unless it is acknowledged.
  `Radio.main_slow` records what MAIN sends whether or not the real DSP is answering (`.regs`, `.writes`).
* **DISPLAY and AFCPU**: a 38400-baud command link and a one-way SPI stream of 600-word frames for the oscilloscope and AF-FFT panes.
* **CAT**: MAIN answers the standard Yaesu command set on SCI1, the RS-232 jack, at 4800 baud (`ID;` gives `ID0761;`).
  It is the quickest way to drive the radio.
  SCI2 (38400 baud, the USB CAT port) receives commands but does not reply; SCI5 goes to the SDR module (section 4).
* **Meter**: MAIN's D/A output 0 is the meter voltage and goes to the display CPU's analog input AN0, which moves the needle.
  The 8-bit D/A to 12-bit A/D scaling assumes a shared reference.

## 2. What is real and what is a stand-in

Real, running the radio's own code: the LCD and every menu, the key matrix and LEDs, the knobs,
touch, CAT, the settings memory, the whole receive chain from IF samples to audio (filters, AGC,
S-meter, all six modes), transmit audio processing, the audio scope, the SD card file system and
the backup files.

Stand-ins, all in `system/cosim.py` unless noted:

| stand-in | replaces | what it does |
|---|---|---|
| `sdrmodule.SdrModule` | the SDR module | one behavioural model driven by the registers MAIN writes on SCI5 (it extends `txchain.SdrLink`, the protocol): receiver, band scope and modulator on one antenna. `docs/sdr-module.md` |
| `IfSource` | the module's IF output format | each signal the model hands it becomes a tone at that offset in the 72 kHz IF. With `--sdr legacy` it is driven from MAIN's RAM by `Radio._scene` instead |
| `RfScopeSource` | the module's scope output format | sends the display 850-bin spectrum frames (3DSS and waterfall) on its RSPI3, by DMA |
| `signals.py` | the antenna, from an IQ recording (`--iq`) | mixes the file to the IF around the programmed frequency and computes the scope from it |
| `txchain.py` | exciter level, power amplifier, ALC, antenna and detectors | follows the modulator's envelope and MAIN's power-control outputs through a PA model into a load with the chosen SWR, and puts forward, reflected, drain-current, supply and ALC levels on MAIN's analog inputs; `--pa simple` gives the older fixed-level stand-in (`_pa_feedback`) |
| `SlowPeer` | the DSP, with `--dsp-stub`; the AFCPU, with `--no-afcpu` | answers the command link only |
| `MicSource` | microphone and codec input | tones into the DSP's codec input |
| seeded settings | factory alignment | see section 6 |

Not present at all: the SDR module's FPGA design (the update file is a Xilinx 7-series bitstream, not a
program; nothing interprets it), the audio path after the DSP (codec, amplifier, speaker), the USB
ports, the antenna tuner.

More on the stand-ins:

* The SDR module model scales each carrier by the attenuator and preamp MAIN has latched, and can put a 1 kHz AM or FM tone on it.
  A carrier 1 kHz below the dial in LSB comes out as a 1 kHz tone.
* The band-scope frame format (850 one-byte bins, bin 425 = centre, smaller = stronger) comes from the display firmware.
  The scope picture and the received signal come from the same antenna and the same model, but by separate arithmetic (tones for the DSP, drawn peaks for the display); the scope's resolution and reference-level registers are not acted on.
* Scope frames are sent only while there is something to show (a station, a recording, `--rf`, or transmit), to save simulation time; a real module streams all the time.
* There is no PA.
  With the stand-in detector levels PO, SWR (and the HI-SWR warning), IDD and VDD read sensibly but are not calibrated.
  In SSB the forward and reflected levels follow the audio the DSP is sending out, so PO stays at zero with no microphone input and rises with a tone.
* With `--dsp-stub` the S-meter level comes from the stations within 1.5 kHz of the programmed passband centre, or directly from `--signal T:PERCENT`; no audio is produced.
  Transmit then has no audio either: CW, AM and FM carriers exist, and SSB power comes from `--drive`.
* The AFCPU runs its real firmware on a synthetic two-tone input (1.0 and 2.4 kHz) at its A/D; it is not fed the DSP's audio.
* MAIN's analog inputs that are not listed read mid-scale.

How the SDR module is tuned: MAIN programs it over SCI5 (section 4), and the model follows those registers, not MAIN's RAM. The DSP is never told the frequency (it gets the small carrier offset, register `0x41`, and talks to the SDR module only through its sample ports). The display is not told by the module either and sends it nothing: scope centre, span and level go from MAIN to the module, and MAIN tells the display what to label.

## 3. Things the emulation had to get right

Each of these made the real firmware misbehave until fixed. They are the places to look first if
something new breaks.

* **H8SX decimal adjust.** `daa`/`das` were wrong in the borrowed core; MAIN builds the BCD
  frequency digits with them, so the display showed wrong frequencies. (`main/h8sx/gen_core.py`,
  exhaustive test in `t_insn.py`.)
* **C674x pipeline timing.** Results appear a fixed number of cycles after an instruction issues,
  branches take effect five cycles later, double-precision operations read and write over several
  cycles, and `SPLOOP` overlaps loop iterations. TI's hand-scheduled library code depends on all of
  it. See `ifdsp/README.md`.
* **Non-maskable FIQ on the RZ/A1.** The chip cannot mask FIQ, so the F bit of CPSR reads 0 in
  tasks. Unicorn lets the firmware set it. The display's kernel only switches tasks on return from
  an interrupt if the interrupted code had neither I nor F set (`0x201552dc`), so with F stuck at 1
  a task woken by an interrupt did not run until the next 10 ms tick. Symptoms: the display NAKed
  long frames from MAIN (FUNC presses ignored at random) and answered block requests late.
  `Machine._nmfi` in `sim/ftdx10sim/machine.py` clears the bit.
* **Serial bytes arrive when sent, not when written.** Both UART models deliver a byte when its
  stop bit ends and pace bytes at the baud rate. Delivering them at the moment of the register
  write let the display's ACK reach MAIN before MAIN had finished its request.
* **MAIN's transmit timing.** MAIN paces its link frames exactly at the baud rate; the display's
  receiver has a timeout that does not forgive a frame that takes 30 % too long.
* **Touch.** The pen interrupt is one falling edge per touch; the firmware then follows the pen by
  polling. The pen line is on display port P1.3; SD card detect is P11.4.
* **Real-time clock.** A Seiko S-35190A bit-banged on display port 1 (P1.2 select, P1.1 clock,
  P1.0 data), modelled in `sim/ftdx10sim/rtc.py`. Without it the date fields and the default
  names of saved files were garbage. It starts at host time and advances with emulated time;
  `radio.disp.rtc.set(datetime)` makes a run reproducible.
* **The display's cycle counter.** The firmware sets the PMU cycle counter to count the CPU
  clock divided by 64 and uses it as a 6 MHz clock for busy-wait delays and for UART read
  timeouts. It ran about 400 times too fast, so a one-second timeout lasted 2.5 ms; nothing
  showed until the firmware update, where the display resent every block to MAIN's boot program.
  It now follows virtual time (`PMU_HZ` in `sim/ftdx10sim/machine.py`).
* **LCD compositing.** Layer 0 is the static background, layer 1 the UI (double buffered), layer 2
  pop-ups. Rectangle alpha uses the settled value of the fade register, or pop-ups draw as black
  boxes.

## 4. The DSP and the signal path

* Sample rate 72 kHz on the codec port (McASP0) and on the IF ports (McBSP0 in, McBSP1 out), 24
  samples per block, moved by EDMA.
* The IF is real, 32-bit samples, passband centred on 24 kHz. LSB carrier at 25.5 kHz, USB at
  22.5 kHz; CW, AM and FM dial at 24 kHz.
* Level byte returned for `A1` = 224 − 2 × (level in dBµ).
  36 dBµ is S9.
  MAIN interpolates the byte through ten alignment points in settings memory (section 6) to get the meter voltage.
  MAIN reads the DSP's version as 1.20.
* Registers seen from MAIN: `0x31` mode (0 USB, 1 LSB, 2 CW-U, 5 AM, 6 FM, 7 CW-L), `0x32`–`0x34`
  filter width, `0x3D` RF gain, `0x3E` IF gain alignment, `0x40` AGC time constant, `0x41` carrier
  offset in 10 Hz units (+150 LSB, −150 USB, −70 CW), `0x6A` noise blanker, `0x51`–`0x5F` and `0x71`–`0x77` on transmit.
* Two GPIO lines sequence transmit: GP6[10] high enables the receive input, GP6[11] low selects
  transmit, and the falling edge of GP6[10] unmutes transmit audio. The co-simulation drives them
  from MAIN's transmit enable (port H bit 1).
* On transmit the DSP sends processed baseband audio to the SDR module; the modulator is there.
  The same audio comes out in LSB and USB, plain audio in AM and FM, and nothing in CW.
* The DSP's clock (368.64 MHz) is inferred from its UART divisor; the scale of the IF samples
  (`IF_REF`) is chosen, not known.

### MAIN to the SDR module (SCI5)

* 115200 baud, ASCII frames: `w RRRR VVVV CC \r` writes, answered with ACK, and `r RRRR CC \r` reads, answered `r VVVV CC \r` (CC = low byte of the character sum). `txchain.SdrLink` answers and records them (`Radio.sdr.regs`, `.writes`).
* MAIN reads register 2 then 0 (the version) at start-up and then keeps about 30 registers up to date from one routine (`0x3da42`) that compares what each should hold with a shadow copy. The map, with the evidence for each register, is in `docs/sdr-module.md`. The ones that matter:

  | register | meaning |
  |---|---|
  | `0x1E`/`0x1F` | first local oscillator, Hz: receive frequency (with RIT) + mode offset (LSB −1500, USB +1500, RTTY −85) + 9 005 000 below 30 MHz, − 9 005 000 above |
  | `0x20`/`0x21` | second conversion, 9 005 000 Hz: the first IF is 9.005 MHz and its centre becomes the DSP's 24 kHz |
  | `0x04` | flags: bit 5 below 30 MHz, bit 8 narrow filter, bit 10 cleared around band and mode changes and during transmit |
  | `0x18`/`0x19`, `0x22`, `0x27` | band scope centre (Hz), span (kHz) and LEVEL; CENTER, CURSOR and FIX are all done by MAIN choosing the centre |
  | `0x08`/`0x09` | transmit frequency, Hz (follows split, ignores RIT) |
  | `0x0A` | modulator: 0 CW, 1 AM, 2 FM, 3 LSB, 4 USB, 5 RTTY |
  | `0x25` | transmit level, 16 times the aligned value for the RF POWER setting |
  | `0x0E` | `0x0800` while transmitting |

* So MAIN, not the display CPU, tunes the SDR module and sets up its scope, and `system/sdrmodule.py` takes all of it from these registers. The scope SPEED, 3DSS and EXPAND settings cause no write: they are the display's.
* The attenuator, preamp and band-pass filters are not on this link; they are MAIN's control-bus latches (section 5).
* The update file `FTDX10_SDR_V0100` is a Xilinx Artix-7 (XC7A50T) configuration bitstream behind a 4 KiB header: there is no program to run.
* This link was silent until the model of SCI5 was given the right register spacing and interrupt vectors.

### Transmit power

* MAIN has no ALC loop. For the RF POWER setting it interpolates per-band alignment tables (settings memory `0x4F` + 15 × band) and writes the results to channel 2 of the serial D/A on control-bus strobe 3 and to SDR register `0x25`.
* It meters forward power against five per-band alignment readings (`0x13B` + 5 × band), computes SWR from the two detector voltages, and shows HI-SWR at a computed 5.0 or more, without reducing power.
* `system/txchain.py` models what follows the SDR module's modulator (exciter level, PA with compression, ALC, load SWR, coupler detectors); its drive is the envelope of the module model's output (in CW the carrier follows MAIN's keyed-carrier pin, so PTT alone gives no power). Which of MAIN's two outputs is the ALC reference and which the exciter gain, the PA curve, the detector law and the ALC timing are assumptions. The alignment tables are blank in a fresh memory, so `txchain.align` fills them to suit the model (HF bands only): power following the setting is therefore partly by construction.
* Observed with the model: CW at 100/50/20/10/5 W gives 99.8/49.8/20.0/10.0/5.1 W; an SSB two-tone holds its peak at the set power after a first-cycle overshoot.

## 5. MAIN: inputs, outputs and memory

* Key matrix: four rows selected on port B, returns on port K. A fifth row (schematic net KSC,
  matrix row 4) is the solder jumpers JP1001–JP1008 (section 7).
* Port I (`0xFFFBA1`) carries PTT and keying, active low.
  They must idle high or MAIN stays in a power-up transmit lockout and blinks the TX LED.
  From the schematic: bit 7 PTT, 6 DAKY, 5 RTSFT, 4 TRQ, 3 FDOT (dot paddle, and the straight key when the keyer is off), 2 FDASH, 1 ANTS, 0 RDASH.
  `Radio.key()` and `Radio.paddle()` drive bits 3 and 2.
  Pulling bit 7, 6 or 4 low keys the transmitter.
* MAIN's transmit state byte is at `0xFF23C4`: `0x0E` in the power-up lockout, `0x05` keyed.
  When keyed MAIN raises its transmit enable (port H bit 1), sends the DSP its transmit registers, switches its DSP poll from `A1` to `A5` and the meter to PO.
* The MPVD ring tunes 100 Hz per count in both directions.
* SHIFT, WIDTH, NOTCH and CONT are not MAIN's: those encoders go to the display CPU (`sim/ftdx10sim/encoders.py`).
  Turning the FUNC knob pops up its assigned function ("LEVEL +30.0dB").
* Main dial and MPVD ring are phase-counted by timers. The FUNC knob is on IRQ7, both-edge
  sensed: one count per edge of phase A, direction from A xor B, one edge per detent.
* Edge-sensed interrupt requests clear when the interrupt is accepted; leaving one set made the
  FUNC handler run dozens of times per click.
* AF and RF gain are analog inputs; RF gain at mid-scale takes 32.5 dB off the DSP's gain and raises the S-meter floor.
  RF gain is input (1,1) of the external analog mux and defaults to full.
  Each pot only changes a word MAIN sends to one control-bus device; which input is AF and which is RF is *inferred* from the width of that value.
* `Panel.rf_state()` decodes the control-bus shift registers that pick the receive band-pass filter, transmit low-pass filter, attenuator, preamp and AF volume D/A; `system/cosim.py` prints changes as `RF: ...` lines (and LED changes as they happen).
  Strobes 2, 3, 4, 5 and 8 are captured but not decoded.
* Settings memory is a 64 KiB SPI device bit-banged on port E; `Radio.main.nvram` is its contents.
* MAIN moves the displayed frequency when the mode changes (LSB 7.000.000, CW 6.999.300, USB
  6.998.600), its pitch-offset convention.
* Useful RAM: VFO `0xFF20B6`, configuration word `0xFF2006/7`, S-meter level `0xFF2574`.

## 6. Settings a real radio gets at the factory

A blank settings memory lacks per-unit alignment, so the co-simulation seeds a few values when it
finds them blank:

| address | what | seeded with |
|---|---|---|
| `0x131`… (10 bytes) | S-meter calibration points | the service manual's alignment table (`METER_CAL`) |
| `0x22`… | S-meter output points | matching values |
| `0x1C`–`0x21`, `0x34`, `0x35` | IF gain alignment | `0x11` (`IF_GAIN_ALIGN`); blank, the DSP's AGC never acts |
| `0x0D` | transmit enable | `0x80`; blank, MAIN refuses to key |
| `0x07` | configuration byte | only when a region or power class is asked for (section 7) |

## 7. The radio's version, JP1006 and the "MARS mod"

MAIN keeps a configuration word in settings memory at `0x06`/`0x07` and in RAM at `0xFF2006/7`.
The byte at `0x07`:

| bits | schematic label | meaning |
|---|---|---|
| 0–2 | TS0–TS2 | region: 0 USA, 1 Japan, 2 UK, 3 Europe (*inferred* from band edges, presets and keyboard defaults); 4–7 uncertain. Full table in `tools/README.md` |
| 3–4 | PWR0, PWR1 | power class: 3 = 100 W, 0 = 50 W, 1 = 10 W with 20 W in one slot, 2 = 10 W (limits set at `0x810c`) |
| 5 | EXP | JP1006 bridged: wide transmit range |
| 6–7 | AUX0, AUX1 | unused: no code tests them and no reachable code stores the jumpers (`docs/aux-jumpers.md`) |

* JP1001–JP1008 sit between the KSC scan line and the key return lines. The firmware reads that
  row only when it initialises blank settings memory, so **a jumper change takes effect only after
  a factory reset**.
* Two reset paths exist: one stores all eight jumpers (`0x7e8e`), one re-reads only JP1006 and
  keeps the rest (`0x8e50`). The first is dead code (its only call, `0x7d2e`, is unreachable), so
  the jumpers for region and power class are not read either: those bits come from the service
  menu path (`0xdc4c`) or the CAT command `JP`, accepted on SCI2 only (`0x27e7a`).
* KR7 on key rows 0 and 1 is the roofing filter detect (300 Hz, 500 Hz), sampled at power-up into
  `0xFF2001`; `Panel.set_roofing_filter()`. Details in `docs/aux-jumpers.md`.
* Verified in the simulator: with JP1006 open the radio transmits at 7.1 MHz and refuses at 7.5
  and 5.0 MHz; bridged, after a factory reset, it transmits at all three.

* The transmit range check is at `0x32A76` with one table per region (pointers at `0x32B2A`).
  JP1006 is read in exactly one place (`0x32B06`): in every region it swaps the table for
  1.8–30, 50–54 and 70–70.5 MHz.

In the simulator: `--region`, `--power-class`, `--jp1006` with `--factory-reset`, or the page's
**Radio version** panel.

## 8. SD card and backup files

`--sd DIR` builds a FAT32 image from a directory (`sim/ftdx10sim/sdcard.py`) behind a model of
the SD host controller (`sdhi.py`). Files the radio writes are copied back to the directory a
moment after it stops writing; nothing is ever deleted on the host. The radio's folders are
`FTDX10/MemList`, `Menu`, `Capture` and `PlayList`.

MEM LIST and MENU files:

* Bytes 0–575: nine 64-byte text lines, blank except the ninth: `<Kind>  <n>  <CRC>`.
* From byte 576: data with a repeating 43-byte key added to each byte. First a 16-byte prefix
  (zero for MemList, `01` then zeros for Menu), then a raw block of MAIN's settings memory:
  MemList is `0x300`–`0x7FFF` (32000 bytes), Menu is `0x3C8`–`0x48F` (200 bytes).
* CRC is CRC-32 of everything from byte 576, followed by the bytes `A6 EC 9E 13`. The display
  refuses a file whose CRC is wrong, before sending MAIN anything.
* Settings address `0x414` inside the block is a copy of MAIN's configuration byte, written at
  save time.

Loading: the display reads and checks the file, then MAIN fetches it in 256-byte blocks and
writes them to settings memory. After the last block MAIN compares the byte at `0x414` with its
own configuration byte (`0x21880`). Equal: "FILE LOADED". Different: "FILE ERROR". So **a backup
loads only into a radio of the same region and power class with JP1006 in the same state.** The
data is written before the check.

Verified in the simulator: a real radio's files (stamp `0x18`) load into a simulated USA / 100 W /
JP1006-open radio and are refused with JP1006 bridged; the same files re-stamped to `0x38` with
the CRC corrected load into the bridged radio and are refused by the open one. Forcing the check
to pass on a bridged radio showed nothing else in the block depends on JP1006.

`tools/ftdx10_backup.py` implements the format without the simulator (inspect, verify, re-stamp,
decode, encode, list memory channels); `tools/README.md` has the memory-channel record layout
(131 records of 90 bytes from settings address `0x2C99`, with frequency, mode, shift, tone and
tag decoded).

### Firmware update

`docs/firmware-update.md` has the procedure as read from the firmware. In short: the DISPLAY CPU
programs everything itself, with MAIN held in reset, and restarts the radio at the end. The
files go in `FTDX10/` on the card (not its top directory). On the FIRMWARE UPDATE page the FUNC
knob moves the cursor and the FUNC key ticks a box; touch does not.

What runs in the simulator, started from the radio's own page (`system/fw_update.py`):

| target | state |
|---|---|
| MAIN | Works. The display puts MAIN in boot mode and programs it over the ordinary link at 57600 baud; `system/fwupdate.py` answers as the H8SX's boot program (a model of Renesas' documented protocol, since that ROM is not in the files). 2029 blocks, about 55 virtual seconds; the flash then equals `decoded/MAIN.seg.flat`. |
| DISPLAY | Works. The firmware's own flash driver erases and programs application slot 1 of the serial flash through `sim/ftdx10sim/spibsc.py`; the slot equals the decoded image and its header carries the image's CRC-32. About 3 virtual seconds because the modelled flash takes no time. |
| DSP | Stops: `UPDATE ERROR`. The display resets the DSP and waits for it to answer `07` at 38400 baud. The IFDSP application does not answer that, so something else in the DSP's boot memory does, and it is not in the update files. |
| SDR, AF | Not attempted. The SDR module's side is unknown; the AFCPU is programmed through the RX651's boot program, which is documented and could be modelled like MAIN's. |

After an update the display resets itself with its watchdog; the simulation stops there
(`radio.disp.stopped == "watchdog reset"`) and `fwupdate.reboot(radio)` gives the radio as it
is after the restart: MAIN running what is in its flash, the display running the application
found in a valid slot of its flash. That last step stands in for the display's first-stage
loader, which is not in the update files either.

Stand-ins and assumptions here: the H8SX device code, name and reply times; the flash part
(16 MiB, three address bytes, instant erase and program); the functions of the control pins
(read off the firmware, not the schematic); MAIN restarting when the radio is rebuilt rather
than 0.15 s earlier when its reset is released. The update page is drawn over the normal screen,
which shows through in the simulator's screenshots; whether it does on the radio is not known.

## 9. The web front end

`system/web/server.py` is a plain HTTP server; one thread owns the `Radio`, HTTP threads read
snapshots and queue inputs.

| endpoint | |
|---|---|
| `GET /` | the page |
| `GET /state` | JSON: time, speed, LEDs, frequency, meters, version, SD card, log |
| `GET /lcd.png` | the LCD |
| `GET /audio.wav` | the last 3 s of receive audio |
| `POST /input` | one JSON action: `key`, `knob`, `touch`, `power`, `ptt`, `mic`, `stations`, `antenna`, `cat`, `sd`, `config`, `factory_reset`, `restart`, and more as features are added |

Settings memory is kept in a state directory between runs (`--state DIR`, `--no-state`), named
snapshots of it can be saved and restored from the page, `--cat-port N` exposes the CAT port as
a TCP stream on localhost, and receive audio can be streamed in chunks with a microphone queue
for transmit. Because the radio runs slower than real time, audio is not live and CAT clients
need generous timeouts.

## 10. Working on it

* The flake is the only Nix interface. Two ways to build: `nix develop -c make` in the tree
  (QUICKSTART), or `nix build` into the store; `nix flake check` is a one-second boot test.
  `nix develop` also puts `tic6x-elf-objdump`, `h8300-elf-objdump` and `rx-elf-objdump` on `PATH`.

* Disassemblies go in `work/dis/` (`main.s`, `display.s`, `afcpu.s`, `ifdsp.s`); the scripts in
  `work/` unpack the `.SFL` update files into `decoded/`.
* The fastest way to investigate the firmware is a long-lived Python session holding one booted
  `Radio`, driven with small snippets: press, touch, run a fraction of a second, screenshot, look
  at RAM.
* To find *why* the firmware did something, record program counters around the event and compare
  with a run where it did not happen. MAIN can be single-stepped from Python; Unicorn code hooks
  work on the display (flush the translation cache after adding one).
* `Radio.log` and the per-device traces (`--bus`, `trace_mmio`) show what crossed each boundary.
* Boot takes about 12 virtual seconds. With the DSP and AFCPU stubbed a virtual second costs a
  few real seconds; with everything, about twenty.
* Tests: `main/h8sx/t_insn.py`, `ifdsp/c6x/t_insn.py`, `ifdsp/t_fw.py`.

## 11. Open questions

* The SDR module: registers `0x0B`–`0x0F`, `0x12`–`0x15`, `0x23`, `0x24`, `0x2B`, `0x36`, `0x3C` and most bits of `0x03`/`0x04` are not understood; what it answers to reads of registers 0 and 2 (MAIN polls 2 while transmitting SSB and AM and ignores the answer); the four bytes at the head of its update file; whether the FPGA holds a soft processor; whether a real module puts the transmitted signal on the scope; what the second 850 bytes of a scope frame are.
* Region values 4–7, and what the AUX jumpers were intended for (they do nothing in this firmware).
* MAIN's second CAT port (SCI2, USB) receives commands but does not answer.
* Control-bus strobes 2, 3, 4, 5 and 8 are captured but not decoded.
* Firmware update: what on the DSP answers the display's `07` after reset and where the DSP
  image is stored; the SDR module's flash registers; the display's first-stage loader; the
  boot-loader user interface inside the DISPLAY image (the "FIRMWARE UPDATE" screen shown when
  MAIN does not answer).

## 12. Speed

`system/bench.py` reports host CPU seconds per virtual second by processor (`--skip 12` to measure after boot, `--profile 20` for a Python profile); the figures are in the README.
An optimisation pass roughly halved the cost with all four processors while keeping a reference run identical: the same link bytes at the same virtual times, the same LCD contents and the same audio.

* DISPLAY: its kernel idles in a six-instruction loop that counts down a register until the tick interrupt (60–90 % of the time). Slices that start there subtract whole laps arithmetically and execute only the remainder, so the idle count the firmware reads is exact. This is tied to DISPLAY V01-06 and disabled for any other image. Devices publish `tick_at`, the time before which their `tick()` cannot do anything, and are not called until then; a new device is ticked every slice unless it sets `tick_at`.
* DISPLAY, kernel calls: Unicorn does not deliver SVC to the guest, so each one ends the slice
  early and the slice is started again with its full instruction count, up to 32 times. A task
  that spins on kernel calls (the UI task does while a firmware update runs) then makes virtual
  time run many times slow, at about 100 host seconds per virtual second. After 16 such slices
  in a row the machine switches to entering SVCs inside Unicorn's interrupt hook
  (`Machine.inline_svc`), which keeps slices exact. A boot and a walk through the menus do not
  trigger the switch, so ordinary runs are unchanged.
* MAIN: the A/D converter (polled 80 000 times a second) is modelled in the C core, and the device models run only after a step in which something they depend on changed or a deadline passed. State must therefore change through device methods: `feed()` for serial input, `irq_pin()`, `analog[key] = v`; do not replace `main.analog` wholesale or append to a port's receive queue directly.
* AFCPU: its idle loop is detected in the core (same PC, same registers, no memory byte changed, no I/O) and whole laps are counted without being executed.
* DSP: cheaper loop-buffer bookkeeping and a profile-guided build (`make` runs the firmware for 60 M cycles to collect the profile, and falls back to plain `-O3` if that fails).

What remains is mostly inside the emulators: Unicorn takes about 70 ns for every store and 5 ns per instruction for counting them, and the DSP core about 30 ns per cycle at 368 M cycles a second.
Tried and dropped: block-granular instruction counting in Unicorn (inexact timing) and running the DSP on its own thread (not exact).
