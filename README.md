# FTDX10 firmware simulators

    decoded/   firmware images (DISPLAY = ARM, MAIN = H8SX S-records, AFCPU = RX, IFDSP = TI DSP, SDR = FPGA)
    sim/       DISPLAY CPU simulator (RZ/A1H Cortex-A9 on Unicorn) -- see sim/README.md
    main/      MAIN CPU simulator (Renesas H8SX)                   -- see main/README.md
    afcpu/     AFCPU simulator (Renesas RX651)                     -- see afcpu/README.md
    system/    all three together: system/cosim.py
    work/dis/  disassemblies (display.s, main.s, afcpu.s)

Run the whole thing from the repository root (Nix with flakes; the first line builds the three
CPU cores in the tree):

    nix develop -c make
    nix develop -c python3 system/cosim.py --seconds 14 --screenshot lcd.png

`system/screenshot.png` is what that produces: the normal VFO/scope screen, drawn by the
real DISPLAY firmware from status frames sent by the real MAIN firmware.

### Using the flake

`flake.nix` is the only Nix interface. `nix develop` is the shell for working in the tree: gcc,
make, python with the modules the simulator needs, dosfstools, mtools, and the three cross
binutils (`tic6x-elf-objdump`, `h8300-elf-objdump`, `rx-elf-objdump`) on `PATH`. Enter it once,
or prefix single commands with `nix develop -c`; every `python3 ...` and `make` line in this
repository's documentation assumes it. `make` at the root builds the three CPU cores and the
pre-decoded DSP image in place.

Without a shell, the flake builds the same things into the Nix store and installs the tree with
wrappers:

    nix run . -- --dsp-stub                 # the web front panel (ftdx10-web); then open http://127.0.0.1:8010/
    nix run .#cosim -- --seconds 14 --screenshot lcd.png
    nix build && ./result/bin/ftdx10-cosim --help      # also ftdx10-web, ftdx10-backup
    nix flake check                         # includes a one-second boot of the simulator

`nix build .#c6x-binutils` (also `h8-binutils`, `rx-binutils`) builds one of the cross binutils
(`nix/cross-binutils.nix`). The installed tree is read-only, so `ftdx10-cosim --save-nvram`
(which writes `main/nvram.bin` in the tree) only works from a checkout. Nix only sees files that
are tracked by the version control system; outside one use `nix build path:.`.

Front panel (all against the real firmware):

    python3 system/web/server.py            # then open http://127.0.0.1:8010/

The web front end (`system/web/`, screenshot in `system/web/screenshot.png`) shows a drawn front
panel with the live LCD, LEDs, keys, knobs (scroll to turn) and touch, plus a small test bench for
stations, PTT, microphone tone and CAT. It runs the same co-simulation in a background thread, so
everything happens in slow motion: about two minutes to boot and a few seconds per key press.
`--dsp-stub` makes it somewhat faster at the cost of real reception and audio.

Settings survive a restart of the server. MAIN's settings EEPROM is kept in a state directory
(`~/.local/state/ftdx10-sim/`; `--state DIR` to choose another, `--no-state` to keep nothing):
`eeprom.bin` is loaded at start, rewritten a few seconds after the firmware changes it and once
more on Ctrl-C or SIGTERM; `config.json` beside it holds the version settings (region, power
class, JP1006), the SD card directory and which processors run, and the command-line options
override it. What is kept is what the firmware has stored in its EEPROM, which it does by itself
a moment after a change. `--factory-reset` and the page's Factory reset still start from blank
memory, and the tracked `main/nvram.bin` is only what a first run starts from; the server never
writes it. The page's Snapshots card saves the EEPROM under a name (`snapshots/NAME.bin` in the
state directory) and restores one by rebooting the radio with it.

`--cat-port 4532` offers the radio's CAT port (MAIN SCI1, the RS-232 jack, 4800 baud) as a raw
TCP stream on 127.0.0.1 only, for logging or rig-control software on the same machine
(`system/web/catport.py`; `socat pty,link=/tmp/ftdx10-cat,raw,echo=0 tcp:127.0.0.1:4532` turns it
into a serial device). The radio runs slower than real time and so does its serial port: a reply
takes from most of a second (both stubs) to several seconds, and none comes while the radio
boots, so give clients timeouts of several seconds and no fast retries.

The command-line tool below does the same things from a script:

    python3 system/cosim.py --seconds 15 --dial 8:40 --tap 9.5:632,450 --press 12:MODE --screenshot lcd.png

| option | what it does | where it lands |
|---|---|---|
| `--press T:KEY` | front-panel key (matrix scanned by MAIN) | `main/ftdx10main/panel.py` |
| `--dial T:N`, `--mpvd T:N` | main dial / outer ring, N quadrature counts, + = clockwise | MAIN TPU1 / TPU2 phase counters |
| `--turn T:KNOB:N` | any knob: `dial mpvd func shift width notch cont` | SHIFT/WIDTH/NOTCH/CONT go to the DISPLAY CPU (`sim/ftdx10sim/encoders.py`); `func` is MAIN's IRQ7 encoder |
| `--pot T:POT:PCT` | AF / RF gain pot, 0-100 | MAIN analog inputs |
| `--ptt T:HOLD` | key the transmitter for HOLD seconds; `--drive PCT` and `--swr N` set what the PA detectors report | MAIN port I bit 7; analog inputs |
| `--mic HZ[:PERCENT]` | tone into the microphone input (repeat for two-tone); `--tx-wav FILE` saves what the DSP sends on transmit | DSP McASP0 receive / McBSP1 |
| `--cat T:COMMAND` | CAT command, e.g. `FA014200000;`; the reply is printed | MAIN SCI1 (RS-232 CAT, 4800 baud) |
| `--signal T:PERCENT` | received signal strength as a share of S-meter travel | DSP stub -> MAIN D/A 0 -> DISPLAY AN0 |
| `--station HZ:DBU[:am\|fm]` | a carrier on the air (36 dBu = S9), optionally with a 1 kHz tone; seen on the scope and received by the DSP | IF stand-in -> DSP McBSP0 |
| `--iq FILE --iq-center HZ [--iq-rate HZ] [--iq-level DBU]` | play an IQ recording off the air, looped (2-channel WAV, or raw `.cf32`/`.cs16`/`.cs8`/`.cu8` with `--iq-rate`); full scale in the file = DBU at the antenna (default 76); composes with `--station` | `system/signals.py` -> IF stand-in and RF scope |
| `--wav FILE` | write the DSP's audio output (72 kHz mono) at exit | DSP McASP0 transmit |
| `--rf BIN:LEVEL[:DRIFT]` | synthetic signal on the RF scope | DISPLAY RSPI3 via DMA |
| `--power T:HOLD` | POWER key held HOLD seconds (about 2 = off, 1 = on) | MAIN P0.3 / IRQ3 |
| `--tap T:X,Y` | touch the LCD at a pixel | DISPLAY TSC2003 + /PENIRQ (IRQ3) |
| `--bus` | log every shift-register transfer on MAIN's control bus | |
| `--save-nvram` | keep settings changes in `main/nvram.bin` (off by default) | |

LED changes are printed as they happen. Expect roughly 3-5 s of real time per virtual second with the DSP
and AFCPU stubbed and about 16 s with all four processors (see Speed below): the display
CPU is run at 300 M instructions per virtual second, because at lower speeds its UI task starves its own
link tasks and it stops acknowledging MAIN.

## Speed

`python3 system/bench.py --config stub --config all` prints host CPU seconds per virtual second, split by
processor (`--skip 12` to measure after boot, `--profile 20` for a Python profile). Measured on a shared
4-core laptop CPU (i7-1065G7), before and after the optimisation pass of December 2026:

| configuration | before | after | where the time goes now |
|---|---|---|---|
| display + MAIN (`dsp="stub", afcpu="stub"`), boot, t = 0..1.5 s | 6.6 | 2.6 | display 1.5, MAIN 0.9 |
| the same once the scope is drawing, t = 12..14 s | 7.4 | 4.7 | display 3.5, MAIN 1.0 |
| + AFCPU, t = 0..1.5 s | 16.5 | 4.5 | AFCPU 1.6 |
| + DSP, t = 0..1.5 s | 22.9 | 13.4 | DSP 10.3 |
| all four, t = 0..1.5 s | 32.6 | 15.7 | DSP 10.7, display 1.8, AFCPU 1.8, MAIN 1.1 |

None of it changes what the firmware sees: a reference run (boot, FUNC, touches, a station, the dial, CAT)
gives the same link bytes at the same virtual times, the same LCD contents, and the all-processor run the
same audio, as before. What was done:

* DISPLAY: its kernel idles in a six-instruction loop that counts down a register until the tick interrupt
  (60-90 % of the time). Slices that start there subtract whole laps arithmetically and execute only the
  remainder, so the idle count the firmware reads is exact. Devices publish `tick_at`, the time before
  which their `tick()` cannot do anything, and are not called until then.
* MAIN: the A/D converter (polled 80 000 times a second) is modelled in the C core, and the device models
  are only run after a step in which something they depend on changed or a deadline passed.
* AFCPU: its idle loop is detected in the core (same PC, same registers, no memory byte changed, no I/O)
  and whole laps are counted without being executed.
* DSP: cheaper loop-buffer bookkeeping and a profile-guided build. It is cycle-stepped and busy all the
  time, so it is what limits the full simulation now.

What remains is mostly inside the emulators: Unicorn takes about 70 ns for every store and 5 ns per
instruction for counting them (the display executes 120 M instructions a virtual second when the scope
is running), and the DSP core about 30 ns per cycle at 368 M cycles a second.

What is still faked in the co-simulation:

* `SlowPeer` in `system/cosim.py`: MAIN's 38400-baud command link on SCI0 (per the schematic, to the DSP)
  is answered by a stub. The display's link of the same kind now goes to the real AFCPU firmware.
* AFCPU runs its real firmware but on a synthetic two-tone audio input; the OSCILLOSCOPE and AF-FFT
  panes of the MULTI view show that signal (`system/screenshot-multi.png`, tap MULTI: `--tap 10:333,450`).
* Everything MAIN controls on the RF side (TMS320C6746 DSP, SDR FPGA module, PLLs) is absent; its other
  UARTs are unconnected and unlisted analog inputs read mid-scale.
* Transmit: works as far as MAIN and the display are concerned (`system/screenshot-tx.png`). MAIN's
  port I (0xFFFBA1) carries its PTT/keying inputs, active low; they must idle high or MAIN stays in
  its power-up transmit lockout (state byte 0xFF23C4 = 0x0E) and blinks the TX LED. Pulling PI7, PI4
  or PI6 low keys it (state 0x05): MAIN raises its transmit enable (port H bit 1), sends the DSP its
  transmit registers, switches the DSP poll from `A1` to `A5` and the meter to PO. Which line is mic
  PTT, rear PTT or key is not identified. MAIN will not key while the alignment byte at settings
  address 0x0D is blank, so the co-simulation seeds it. There is no PA: `Radio._pa_feedback` puts
  chosen levels on the forward, reflected, drain-current, supply and ALC inputs, so PO, SWR (and the
  HI-SWR warning), IDD and VDD read sensibly but are not calibrated.
  Transmit audio runs through the real DSP: `--mic HZ[:PERCENT]` feeds a tone to its codec input, the
  co-simulation sequences the DSP's two transmit/receive inputs from MAIN's transmit enable, and
  the DSP sends the processed audio to the SDR module (`--tx-wav FILE` saves it). In SSB the
  stand-in power detectors follow that audio, so PO stays at zero with no microphone input and
  rises with a tone. No RF is generated; the modulator is in the SDR module.
* Transmit power: `system/txchain.py` models what follows the DSP (exciter level, PA with compression, ALC,
  load SWR, coupler detectors) and is driven by MAIN's own power control, traced in the firmware: for the
  RF POWER setting MAIN interpolates per-band alignment tables (settings memory 0x4F + 15 * band) and writes
  the results to channel 2 of the serial D/A on control-bus strobe 3 and to register 0x25 of the SDR module.
  MAIN has no ALC loop itself; it only meters forward power against five per-band alignment readings
  (0x13B + 5 * band), computes SWR from the two detector voltages and shows HI-SWR at a computed 5.0 or
  more, without reducing power. The alignment is blank in a fresh memory, so the co-simulation fills it in
  for the model (`txchain.align`). The PA, ALC and detector laws are assumptions; see the module's header.
  `--pa simple` restores the older stand-in (`--drive` sets the forward detector level directly).
* MAIN programs the SDR module over SCI5 (115200 baud; the emulated SCI5 had the wrong register spacing and
  interrupt vectors, so this link was silent before): ASCII `w RRRR VVVV CC \r` writes answered with ACK and
  `r RRRR CC \r` reads answered `r VVVV CC \r` (CC = low byte of the character sum). `txchain.SdrLink`
  answers and records them (`Radio.sdr.regs`, `.writes`); the module itself is still not emulated. MAIN
  reads register 2 then 0 at start-up and then writes about 30 registers. Observed: 0x08/0x09 and 0x18/0x19
  = the receive frequency in Hz (high/low word; 7.000 MHz gives 0x006A/0xCFC0), 0x20/0x21 = 9 005 000,
  0x25 = transmit level (16 x the aligned value for the RF POWER setting), 0x04 and 0x0E change at every
  transmit/receive changeover. So MAIN, not the display CPU, tunes the SDR module.
* SHIFT, WIDTH, NOTCH and CONT work (LEDs and the filter display follow them). `func` is the FUNC knob:
  turning it pops up the assigned function ("LEVEL +30.0dB").
* `--pot T:af:PCT` / `--pot T:rf:PCT` set the two gain pots. Both only change a word MAIN sends to one
  control-bus device; which input is AF and which is RF is inferred from the width of that value.
* RF scope: `--rf BIN:LEVEL[:DRIFT]` puts synthetic signals on the 3DSS / waterfall display
  (`system/screenshot-3dss.png`). The frame format (850 one-byte bins, 425 = centre, smaller = stronger)
  comes from the display firmware; the real source of this stream is not emulated.
* S-meter: works end to end. The chain is DSP level byte (reply to MAIN's `A1`, 2 per dB, large =
  weak) -> MAIN interpolates through ten alignment points in the settings memory -> MAIN's D/A
  output 0 -> the display CPU's analog input AN0 -> needle. The alignment points are blank in a
  factory-fresh memory, so `system/cosim.py` fills them in from the service manual's alignment table
  (`METER_CAL`); real radios hold per-unit values there. The 8-bit D/A to 12-bit A/D scaling assumes a
  shared reference. `--signal T:PERCENT` sets the level directly, with `--dsp-stub` only.
* MPVD ring: works, 100 Hz per count in both directions. (It used to show wrong frequencies because
  the H8SX core mis-executed `daa`/`das`, which MAIN uses to build the BCD digits it sends the display.)
* CAT: MAIN answers the standard Yaesu command set on SCI1 (`ID;` gives `ID0761;`). This is the
  quickest way to drive the radio: `--cat 8:FA014200000`. SCI2 (the USB CAT port) receives commands
  but does not reply; not traced.
* RF board latches: `Panel.rf_state()` decodes the control-bus shift registers that pick the receive
  band-pass filter, transmit low-pass filter, attenuator, preamp and AF volume D/A, and the
  co-simulation prints changes as `RF: ...` lines. Strobes 2, 3, 4, 5 and 8 are captured but not decoded.
* MAIN to DSP (SCI0): three-byte register writes `[register][low][high]`. MAIN repeats each three
  times unless it is answered with ACK (0x06); the stub now acknowledges and records them
  (`Radio.main_slow.regs`). Seen so far: 0x31 mode, 0x32-0x34 filter width, 0x3D RF gain, 0x40 AGC time
  constant, 0x41 a signed offset in Hz (+150 LSB, -150 USB, -70 CW), 0x6A noise blanker, 0x51-0x5F and
  0x71-0x77 on transmit. Single bytes poll it: `F0` version, `A1` receive level, `A5` a transmit meter.
* Receiver: the DSP's real firmware does the receiving (`ifdsp/`, see `ifdsp/README.md`); MAIN
  reads its version as 1.20. `--station HZ:DBU` puts carriers on the air. The SDR module that turns RF
  into the DSP's IF stream is a stand-in (`IfSource`): each carrier becomes a tone in the 72 kHz IF at
  its offset from the tuned frequency (24 kHz centre), scaled by the attenuator and preamp MAIN has
  latched. The DSP demodulates it, runs its AGC and reports the level, so a 36 dBu carrier reads S9
  and `--wav FILE` captures the audio (a carrier 1 kHz below the dial in LSB gives a 1 kHz tone).
  Three settings-memory values are seeded for this because they are blank: the S-meter points, the
  IF-gain alignment (`IF_GAIN_ALIGN`; blank, the DSP's AGC never acts) and the transmit-enable byte.
  The scale of the IF samples (`Radio.IF_REF`) is chosen, not known. The scope drawing still comes
  from `RfScopeSource`, separately. `--dsp-stub` swaps in the behavioural DSP stub instead.
  All six modes are received correctly (USB, LSB, CW-U, CW-L, AM, FM). MAIN moves the dial when
  the mode changes (LSB 7.000.000 -> CW 6.999.300 -> USB 6.998.600), which looks like its pitch-offset
  display convention. With the DSP included a virtual second takes about 15 s.
* RF GAIN is MAIN's analog input (1,1) and now defaults to full; at mid-scale the DSP takes 32.5 dB
  off its gain and raises the S-meter floor, as a real radio does.
* Local oscillator: MAIN sends the tuned frequency to the SDR module on SCI5 (see above). `IfSource` and
  the IQ player still take it from MAIN's RAM (`Radio.vfo_hz`) rather than from those registers.
* Not emulated: the SDR/FPGA module (stood in for by `IfSource` and `RfScopeSource`) and the audio
  path after the DSP (codec, AF amplifier, speaker). 
