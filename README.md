<h1 align="center">FauxTdx10</h1>

<p align="center">
  <b>A Yaesu FTDX10 that runs in software: the radio's real firmware on four emulated processors,
  with a front panel in your browser.</b>
</p>

<p align="center">
  <a href="docs/images/web-front-panel.png"><img src="docs/images/web-front-panel.png" alt="The web front panel: a drawing of the FTDX10 with the live LCD, keys, LEDs and knobs" width="900"></a>
</p>

FauxTdx10 is a simulator of the Yaesu FTDX10 transceiver.
It does not imitate the radio's behaviour: it emulates the radio's processors (MAIN, DISPLAY, the audio-scope CPU and the IF DSP) and runs Yaesu's unmodified firmware images on them, wired together the way the schematic wires them.
The LCD, the menus, the meters, CAT, the receiver's filters and AGC, the SD-card files are all the firmware's own doing.
The parts that are not processors (the SDR module, the power amplifier, the audio hardware) are small stand-ins, and this page says which.

It is a tool for learning how the radio works, not a way to operate one: it runs far slower than real time.

## Contents

* [What you can do with it](#what-you-can-do-with-it)
* [Quick start](#quick-start)
* [How the radio is put together](#how-the-radio-is-put-together)
* [Gallery](#gallery)
* [What is real and what is a stand-in](#what-is-real-and-what-is-a-stand-in)
* [The web front panel](#the-web-front-panel)
* [The command line](#the-command-line)
* [Building with the flake](#building-with-the-flake)
* [Repository layout](#repository-layout)
* [Where to read more](#where-to-read-more)
* [Status and limits](#status-and-limits)
* [Performance](#performance)
* [Signals and transmit](#signals-and-transmit)
* [The radio's version and its jumpers](#the-radios-version-and-its-jumpers)
* [Firmware, service manual and borrowed code](#firmware-service-manual-and-borrowed-code)

## What you can do with it

* **Use the front panel.** Press the keys, turn the knobs, touch the LCD, walk through every menu, watch the LEDs.
* **Receive.** Put carriers "on the air" (plain, AM or FM), see them on the 3DSS scope and the S-meter, and listen to what the DSP firmware makes of them, in USB, LSB, CW-U, CW-L, AM and FM.
* **Transmit.** Key the PTT or a CW key or paddle, feed the microphone input a tone, watch PO, SWR, IDD and VDD, and save the audio the DSP hands to the modulator.
* **Talk CAT.** Send commands from the page, from a script, or from rig-control software over a TCP port.
* **Use an SD card.** Present a host directory as the card, save and load the radio's MEM LIST and MENU backups, and take them apart with a standalone tool.
* **Change the radio's version.** Region, power class and the JP1006 jumper (the "MARS mod"), then factory-reset and see what the firmware does with them.
* **Take the firmware apart.** Every byte on every link is logged, time is exact and repeatable, and a booted radio can be poked from a Python prompt.

## Quick start

You need Linux and [Nix](https://zero-to-nix.com/).
If you do not have Nix, the [Determinate Nix Installer](https://github.com/DeterminateSystems/nix-installer) gets it with one command:

```shell
curl -fsSL https://install.determinate.systems/nix | sh -s -- install
```

It sets Nix up with flakes enabled, so the commands below need no further configuration.
It has been run on x86-64; the flake also declares aarch64, which is untested.
From a checkout:

    nix run . -- --dsp-stub --no-afcpu

then open <http://127.0.0.1:8010/>.
Give the radio a minute or two to boot.
Leave the two options off to run all four processors (slower; needed for receive audio and the audio scope).

To work in the tree instead (build once, then run from the checkout):

    nix develop -c make
    nix develop -c python3 system/web/server.py --dsp-stub --no-afcpu
    nix develop -c python3 system/cosim.py --seconds 14 --dsp-stub --no-afcpu --screenshot lcd.png

The last line is the scripted form: boot, run 14 virtual seconds, save a picture of the LCD.
[QUICKSTART.md](QUICKSTART.md) is the full guide: things to try, the Python interface, the backup tool and troubleshooting.

## How the radio is put together

Four processors run their real firmware.
The dashed boxes are not emulated: small stand-ins written for the simulator take their place.
All of it is stepped against one virtual clock that counts executed instructions, so a run is deterministic and does not depend on the speed of the host.

```mermaid
flowchart LR
    PANEL["Front panel<br/>keys, LEDs, dial, MPVD,<br/>FUNC knob, AF and RF gain"]
    CAT["CAT client<br/>RS-232"]
    PA["Power amplifier<br/>and its detectors"]:::standin

    subgraph REAL["Real firmware on emulated processors"]
        MAIN["MAIN<br/>Renesas H8SX<br/>firmware V01-15"]
        DISP["DISPLAY<br/>Renesas RZ/A1H, Cortex-A9<br/>firmware V01-06"]
        DSP["IF DSP<br/>TI TMS320C6746<br/>firmware V01-20"]
        AF["AFCPU, audio scope<br/>Renesas RX651<br/>firmware V01-00"]
    end

    SCREEN["LCD 800 x 480, touch,<br/>SHIFT, WIDTH, NOTCH, CONT,<br/>SD card, clock"]
    SDR["SDR module<br/>FPGA and RF front end<br/>behavioural model"]:::standin
    AUDIO["Audio codec,<br/>microphone, speaker"]:::standin

    PANEL --- MAIN
    CAT ---|"SCI1, 4800 baud"| MAIN
    PA -->|"forward, reflected,<br/>IDD, VDD, ALC"| MAIN
    MAIN <-->|"115200 baud, framed, ACK/NAK<br/>and the meter voltage"| DISP
    MAIN <-->|"SCI0, 38400 baud<br/>register writes and polls"| DSP
    DISP <-->|"38400 baud commands<br/>SPI scope frames, 600 words"| AF
    DISP --- SCREEN
    DISP ---|"band scope frames, 850 bins"| SDR
    MAIN -->|"SCI5, 115200 baud<br/>register writes"| SDR
    DSP <==>|"IF samples in, transmit audio out<br/>72 kHz"| SDR
    DSP <==>|"audio, 72 kHz"| AUDIO

    classDef standin stroke-dasharray: 6 4
```

| unit | chip | emulated by | virtual speed | directory |
|---|---|---|---|---|
| DISPLAY | Renesas RZ/A1H (Cortex-A9) | [Unicorn](https://www.unicorn-engine.org/) | 300 M instructions/s | [`sim/`](sim/README.md) |
| MAIN | Renesas H8SX | core derived from GDB's simulator | 10 M instructions/s | [`main/`](main/README.md) |
| AFCPU (audio scope) | Renesas RX651 | core derived from GDB's simulator | | [`afcpu/`](afcpu/README.md) |
| IF DSP | TI TMS320C6746 | cycle-stepped C674x core written for this project | 368.64 MHz | [`ifdsp/`](ifdsp/README.md) |
| SDR module | FPGA (Xilinx Artix-7) and RF front end | **not emulated**: a behavioural model, [`system/sdrmodule.py`](system/sdrmodule.py), driven by the registers MAIN programs ([docs/sdr-module.md](docs/sdr-module.md)) | | |

The links, briefly (the protocols are in [NOTES.md, section 1](NOTES.md#1-the-radio-as-the-simulator-sees-it)):

* **MAIN and DISPLAY**: MAIN SCI4 to display SCIF5 at 115200 baud, frames of `[type][payload][checksum]` answered with ACK `06` or NAK `15`.
  MAIN sends status (frequency, mode, meters, menu contents); the display sends touch and UI events.
* **MAIN and IF DSP**: MAIN SCI0 at 38400 baud, three-byte register writes and one-byte polls (`F0` version, `A1` receive level, `A5` transmit meter).
* **DISPLAY and AFCPU**: a 38400-baud command link and a one-way SPI stream of 600-word frames for the OSCILLOSCOPE and AF-FFT panes.
* **CAT**: MAIN SCI1, the RS-232 jack, 4800 baud; `ID;` gives `ID0761;`.
* **Front panel**: keys, LEDs, the main dial, the MPVD ring, the FUNC knob and the AF/RF gain pots belong to MAIN; SHIFT, WIDTH, NOTCH and CONT, the touch panel, the SD card and the clock chip belong to the display.

## Gallery

Every picture here was produced by the simulator: the LCD images are the frame buffer the DISPLAY firmware drew, and the page images are the web front end in a browser.

| | |
|---|---|
| <img src="docs/images/lcd-vfo.png" alt="LCD: VFO screen with 3DSS scope" width="420"> | <img src="docs/images/lcd-transmit.png" alt="LCD: transmitting, PO meter deflected" width="420"> |
| **Receive.** The normal screen at power-on, 7.000 MHz LSB, with a carrier 10 kHz up the band standing out of the 3DSS scope. | **Transmit.** PTT held: the needle reads about 50 W on the PO scale, the forward power the stand-in detectors report at their default drive. |
| <img src="docs/images/lcd-func-menu.png" alt="LCD: the FUNC menu" width="420"> | <img src="docs/images/lcd-extension-setting.png" alt="LCD: EXTENSION SETTING page" width="420"> |
| **FUNC menu.** One press of FUNC; the bottom row of tiles leads to the settings pages. | **EXTENSION SETTING.** DATE&TIME comes from the emulated clock chip, which starts at the host's time. |
| <img src="docs/images/lcd-sd-card.png" alt="LCD: SD CARD page" width="420"> | <img src="docs/images/lcd-multi.png" alt="LCD: MULTI view with oscilloscope and AF-FFT" width="420"> |
| **SD CARD.** Save and load MEM LIST and MENU files on a card that is a directory on the host. | **MULTI view.** The OSCILLOSCOPE and AF-FFT panes, drawn from frames computed by the AFCPU firmware (here from its synthetic two-tone input). |

The test bench under the radio drives everything the front panel cannot: stations on the air, PTT and microphone, CAT, the SD card, which processors run, the radio's version, live audio and settings snapshots.

<p align="center">
  <a href="docs/images/web-test-bench.png"><img src="docs/images/web-test-bench.png" alt="The test-bench panels of the web page" width="900"></a>
</p>

The [whole page](docs/images/web-page.png) in one picture.

## What is real and what is a stand-in

**Real**, running the radio's own code: the LCD and every menu, the key matrix and LEDs, the knobs, touch, CAT, the settings memory, the whole receive chain from IF samples to audio (filters, AGC, S-meter, all six modes), transmit audio processing, the audio scope, the real-time clock, the SD card file system and the backup files.

**Stand-ins**, in [`system/`](system/):

| stand-in | replaces | what it does |
|---|---|---|
| `sdrmodule.SdrModule` | the SDR module: control port, receiver, band scope, modulator | one behavioural model. It answers and records MAIN's register writes on SCI5 and acts on them: it receives whatever is on the antenna around the frequency MAIN programmed, draws the scope around the programmed centre at the programmed span, and on transmit modulates the DSP's audio (LSB, USB, AM, FM, keyed CW) onto the programmed transmit frequency. It never reads MAIN's memory to tune. Filter shapes and levels are chosen, not measured ([docs/sdr-module.md](docs/sdr-module.md)) |
| `cosim.IfSource`, `cosim.RfScopeSource` | the module's two outputs | the sample and frame formats: IF tones for the DSP (72 kHz, real, scaled by the attenuator and preamp MAIN has selected) and 850-bin scope frames for the display. The model above tells them what to send; with `--sdr legacy` they work alone, from MAIN's memory |
| `signals.py` (`--iq`) | the antenna, from a recording | mixes an IQ file so the part around the programmed frequency lands in the IF passband, and computes the scope from it |
| `txchain.py` | exciter level, power amplifier, ALC, antenna and detectors | follows MAIN's own power-control outputs through a PA model into a load with the chosen SWR; the PA, ALC and detector laws are assumptions (`--pa simple` gives the older fixed-level stand-in) |
| `MicSource` | microphone and codec input | tones into the DSP's codec input |
| `SlowPeer` | the IF DSP with `--dsp-stub`; the AFCPU with `--no-afcpu` | answers the command link only |
| AFCPU audio input | the audio fed to the scope CPU's A/D | a fixed 1.0 + 2.4 kHz two-tone, not the DSP's audio |
| seeded settings | factory alignment | fills in S-meter points, IF-gain alignment and the transmit-enable byte when blank ([NOTES.md, section 6](NOTES.md#6-settings-a-real-radio-gets-at-the-factory)) |

**Not present at all**: the SDR module's FPGA design (its update file is a Xilinx bitstream; it is in `decoded/` but nothing interprets it), the audio path after the DSP (codec, amplifier, speaker), the USB ports, the antenna tuner.

**How the SDR module is tuned**: MAIN programs it directly over a fifth serial port (SCI5, 115200 baud, ASCII register writes): first local oscillator and second conversion frequency, scope centre, span and level, transmit frequency, modulator mode and transmit level.
The model follows those registers and logs a line (`SDR: ...`) whenever MAIN's memory would have said otherwise, as it does with RIT on.
The register map is in [docs/sdr-module.md](docs/sdr-module.md).

[NOTES.md](NOTES.md) has the detail behind each row and the list of open questions.

## The web front panel

    nix develop -c python3 system/web/server.py            # then open http://127.0.0.1:8010/

A drawn front panel with the live LCD, LEDs and keys.
Click a key to press it (hold for a long press), scroll over a knob to turn it, click the LCD to touch it.
It runs the same co-simulation in a background thread, so everything happens in slow motion.

| option | effect |
|---|---|
| `--dsp-stub` | do not run the IF DSP: faster, but no receive audio, and the S-meter comes from a stand-in |
| `--no-afcpu` | do not run the audio-scope CPU: faster, but the AF-FFT and oscilloscope panes stay empty |
| `--port N`, `--host H` | where to listen (default 127.0.0.1:8010) |
| `--station HZ:DBU[:am\|fm]` | a carrier on the air at start, e.g. `6999000:46`; 36 dBu is S9; more can be added from the page |
| `--sd DIR` | present a directory (or a `.zip`, unpacked beside itself) as the SD card |
| `--state DIR`, `--no-state` | where settings are kept between runs (default `~/.local/state/ftdx10-sim`), or keep nothing |
| `--cat-port N` | the radio's CAT port as a raw TCP stream on 127.0.0.1, e.g. 4532; off by default |
| `--factory-reset` | start with blank settings memory |
| `--region 0-7`, `--power-class 0-3`, `--jp1006` | the radio's version; applied on a factory reset |

<details>
<summary><b>Settings that survive a restart, and snapshots</b></summary>

MAIN's settings EEPROM is kept in a state directory (`~/.local/state/ftdx10-sim/`; `--state DIR` to choose another, `--no-state` to keep nothing):

* `eeprom.bin` is loaded at start, rewritten a few seconds after the firmware changes it and once more on Ctrl-C or SIGTERM.
  What is kept is what the firmware has stored in its EEPROM, which it does by itself a moment after a change.
* `config.json` beside it holds the version settings (region, power class, JP1006), the SD card directory and which processors run.
  Command-line options override it.
* `--factory-reset` and the page's Factory reset still start from blank memory.
  The tracked `main/nvram.bin` is only what a first run starts from; the server never writes it.
* The page's **Snapshots** card saves the EEPROM under a name (`snapshots/NAME.bin` in the state directory) and restores one by rebooting the radio with it.

</details>

<details>
<summary><b>CAT for other software</b></summary>

`--cat-port 4532` offers the radio's CAT port (MAIN SCI1, the RS-232 jack, 4800 baud) as a raw TCP stream on 127.0.0.1 only, for logging or rig-control software on the same machine ([`system/web/catport.py`](system/web/catport.py)).
To turn it into a serial device:

    socat pty,link=/tmp/ftdx10-cat,raw,echo=0 tcp:127.0.0.1:4532

The radio runs slower than real time and so does its serial port: a reply takes from most of a second (both stubs) to several seconds, and none comes while the radio boots.
Give clients timeouts of several seconds and no fast retries.

</details>

The server's HTTP interface (`/state`, `/lcd.png`, `/audio.wav`, `POST /input`) is described in [NOTES.md, section 9](NOTES.md#9-the-web-front-end).

## The command line

[`system/cosim.py`](system/cosim.py) runs the same simulation from a script: a list of timed actions, then a screenshot or a WAV file.
Times `T` are virtual seconds from power-on; leave about 12 s for the boot.

    nix develop -c python3 system/cosim.py --seconds 15 --dsp-stub --no-afcpu \
        --dial 12:40 --press 13:MODE --tap 14:632,450 --screenshot lcd.png

LED changes and changes of the RF board's latches (`RF: ...`) are printed as they happen, CAT replies are printed, and the traffic on the MAIN-DISPLAY link is dumped at exit.
More worked examples are in [QUICKSTART.md](QUICKSTART.md#3-the-command-line).

<details open>
<summary><b>All options</b></summary>

| option | what it does | where it lands |
|---|---|---|
| `--seconds N` | how long to run, in virtual seconds | |
| `--screenshot FILE` | save the LCD at the end | DISPLAY VDC5 frame buffers |
| `--press T:KEY` | front-panel key (matrix scanned by MAIN); `--help` lists the names | `main/ftdx10main/panel.py` |
| `--dial T:N`, `--mpvd T:N` | main dial / outer ring, N quadrature counts, + = clockwise | MAIN TPU1 / TPU2 phase counters |
| `--turn T:KNOB:N` | any knob: `dial mpvd func shift width notch cont` | SHIFT/WIDTH/NOTCH/CONT go to the DISPLAY CPU (`sim/ftdx10sim/encoders.py`); `func` is MAIN's IRQ7 encoder |
| `--pot T:POT:PCT` | AF / RF gain pot (`af` or `rf`), 0-100 | MAIN analog inputs |
| `--tap T:X,Y` | touch the LCD at a pixel (800 x 480) | DISPLAY TSC2003 + /PENIRQ (IRQ3) |
| `--power T:HOLD` | POWER key held HOLD seconds (about 2 = off, 1 = on) | MAIN P0.3 / IRQ3 |
| `--cat T:COMMAND` | CAT command, e.g. `FA014200000;`; the reply is printed | MAIN SCI1 (RS-232 CAT, 4800 baud) |
| `--ptt T:HOLD` | key the transmitter for HOLD seconds | MAIN port I bit 7 |
| `--swr N` | the antenna's SWR | `system/txchain.py` -> MAIN analog inputs |
| `--pa chain\|simple`, `--drive PCT` | transmit chain: the model driven by MAIN's power control (default), or the older stand-in where `--drive` sets the forward detector level directly; with the model, `--drive` only sets the SSB level when the DSP is stubbed | `system/txchain.py` |
| `--mic HZ[:PERCENT]` | tone into the microphone input (repeat for two-tone); PERCENT of full scale, default 3 | DSP McASP0 receive |
| `--tx-wav FILE` | save what the DSP sends the SDR module on transmit (audio) | DSP McBSP1 |
| `--tx-iq FILE` | save what the SDR module model transmits: IQ WAV, 72 kHz float, centred on the first transmit frequency (printed at exit); `--iq FILE --iq-center HZ` plays it back | `system/sdrmodule.py` |
| `--sdr module\|legacy` | the SDR module model (default), or the older separate stand-ins that tune from MAIN's memory | `system/sdrmodule.py` |
| `--station HZ:DBU[:am\|fm]` | a carrier on the air (36 dBu = S9), optionally with a 1 kHz tone; seen on the scope and received by the DSP | SDR module model -> DSP McBSP0, DISPLAY RSPI3 |
| `--iq FILE --iq-center HZ [--iq-rate HZ] [--iq-level DBU]` | play an IQ recording off the air, looped (2-channel WAV, or raw `.cf32`/`.cs16`/`.cs8`/`.cu8` with `--iq-rate`); full scale in the file = DBU at the antenna (default 76); composes with `--station` | `system/signals.py` -> SDR module model |
| `--wav FILE` | write the DSP's audio output (72 kHz mono) at exit | DSP McASP0 transmit |
| `--signal T:PERCENT` | received signal strength as a share of S-meter travel; with `--dsp-stub` only | DSP stub -> MAIN D/A 0 -> DISPLAY AN0 |
| `--rf BIN:LEVEL[:DRIFT]` | synthetic signal on the RF scope: bin 0-849 (425 = centre), level 0-255, optional drift in bins per second; repeatable | DISPLAY RSPI3 via DMA |
| `--dsp-stub` | answer MAIN's DSP link with the behavioural stub instead of running the DSP firmware | `SlowPeer` |
| `--no-afcpu` | do not run the audio-scope CPU | `SlowPeer` |
| `--sd DIR` | directory to present as the SD card | DISPLAY SDHI |
| `--factory-reset` | start with blank settings memory | MAIN settings EEPROM |
| `--region 0-7`, `--power-class 0-3`, `--jp1006` | the radio's version; they act on blank settings memory, so use with `--factory-reset` | jumpers JP1001-JP1006 |
| `--save-nvram` | keep settings changes in `main/nvram.bin` (off by default) | |
| `--bus` | log every shift-register transfer on MAIN's control bus | |
| `--log N` | limit the link traffic printed at exit to N bursts (default: all of it) | |

</details>

A few recipes:

* **Tune by CAT**, the quickest way to drive the radio: `--cat 12:FA014200000`.
* **MULTI view** with the audio scope: tap MULTI on the bottom row, `--tap 13:333,450` (without `--no-afcpu`).
* **Receive audio**: `--station 6999000:46 --wav rx.wav` without `--dsp-stub`.
  The radio powers up on 7.000 MHz LSB, so a carrier 1 kHz below the dial is a 1 kHz tone.
* **Two-tone transmit test**: `--mic 700 --mic 1900 --ptt 13:2 --tx-wav tx.wav`.

The same things from Python, with a booted `Radio` object to poke at, are in [QUICKSTART.md, section 4](QUICKSTART.md#4-from-python).

## Building with the flake

`flake.nix` is the only Nix interface.

**In the tree.** `nix develop` is the shell for working in the checkout: gcc, make, Python with the modules the simulator needs, dosfstools, mtools, and the three cross binutils (`tic6x-elf-objdump`, `h8300-elf-objdump`, `rx-elf-objdump`) on `PATH`.
Enter it once, or prefix single commands with `nix develop -c`; every `python3 ...` and `make` line in this repository's documentation assumes it.
`make` at the root builds the three C processor cores and the pre-decoded DSP image in place.

**In the store.** Without a shell, the flake builds the same things into the Nix store and installs the tree with wrappers:

    nix run . -- --dsp-stub                 # the web front panel (ftdx10-web); then open http://127.0.0.1:8010/
    nix run .#cosim -- --seconds 14 --screenshot lcd.png
    nix build && ./result/bin/ftdx10-cosim --help      # also ftdx10-web, ftdx10-backup
    nix flake check                         # includes a one-second boot of the simulator

* `nix build .#c6x-binutils` (also `h8-binutils`, `rx-binutils`) builds one of the cross binutils ([`nix/cross-binutils.nix`](nix/cross-binutils.nix)).
* The installed tree is read-only, so `ftdx10-cosim --save-nvram` (which writes `main/nvram.bin` in the tree) only works from a checkout.
* Nix only sees files that are tracked by the version control system; outside one use `nix build path:.`.

## Repository layout

| path | what is there |
|---|---|
| [`system/cosim.py`](system/cosim.py) | `Radio`: all four processors and the stand-ins on one clock; the command-line tool |
| [`system/sdrmodule.py`](system/sdrmodule.py), `signals.py`, `txchain.py` | the SDR module model, the IQ-recording antenna, and the transmit chain after it |
| [`system/web/`](system/web/) | the web front panel: `server.py`, `index.html`, live audio, CAT over TCP, saved state |
| [`sim/`](sim/README.md) | DISPLAY CPU simulator (RZ/A1H Cortex-A9 on Unicorn) and its peripherals: LCD, touch, SD card, clock |
| [`main/`](main/README.md) | MAIN CPU simulator (Renesas H8SX), front panel, settings memory (`nvram.bin`) |
| [`afcpu/`](afcpu/README.md) | AFCPU simulator (Renesas RX651) |
| [`ifdsp/`](ifdsp/README.md) | IF DSP simulator (TI TMS320C6746) and its tests |
| [`tools/`](tools/README.md) | `ftdx10_backup.py`: the radio's SD-card backup files, without the simulator |
| `decoded/` | firmware images as the processors load them: DISPLAY (ARM), MAIN (H8SX S-records), AFCPU (RX), IFDSP (TI DSP), SDR (FPGA) |
| `firmware/` | Yaesu's `.SFL` update files and the firmware update manual |
| `schematics/` | the service manual |
| `work/` | scripts that unpack the `.SFL` files into `decoded/`; `work/dis/` is where disassemblies go (`main.s`, `display.s`, `afcpu.s`, `ifdsp.s`; not tracked) |
| [`nix/`](nix/cross-binutils.nix), `flake.nix`, `Makefile` | the build |
| `docs/images/` | the pictures on this page |

Each processor directory can also boot its processor alone; its README says how.

## Where to read more

| document | read it for |
|---|---|
| [QUICKSTART.md](QUICKSTART.md) | building, the web page, the command line, Python, the backup tool, troubleshooting |
| [NOTES.md](NOTES.md) | how it is put together, what the emulation had to get right, what has been learned about the firmware (links, DSP registers, MAIN's ports and memory, the version byte, backup files), open questions |
| [tools/README.md](tools/README.md) | the backup file format, the memory-channel records, what each region value changes, the transmit-range tables |
| [sim/README.md](sim/README.md) | the DISPLAY unit: modelled peripherals, the MAIN link as reverse engineered |
| [main/README.md](main/README.md) | the MAIN unit: the H8SX core, peripherals, panel, encoders, analog inputs |
| [afcpu/README.md](afcpu/README.md) | the audio-scope CPU: the RX core, peripherals, known soft spots |
| [ifdsp/README.md](ifdsp/README.md) | the IF DSP: the C674x core and its tests, the receive and transmit paths as measured |

## Status and limits

What works, end to end against the real firmware:

* Boot to the normal VFO and scope screen; every menu reached so far; keys, LEDs, touch; the main dial, the MPVD ring (100 Hz per count), FUNC, SHIFT, WIDTH, NOTCH and CONT; the AF and RF gain pots; POWER off and on.
* CAT on the RS-232 port.
* Reception in all six modes (USB, LSB, CW-U, CW-L, AM, FM) with the DSP's own filters and AGC; the S-meter from DSP to needle (a 36 dBu carrier reads S9).
* Transmit as far as the DSP's output: keying, the transmit sequencing, microphone audio through the DSP, PO, SWR with the HI-SWR warning, IDD and VDD; CW with a straight key or a paddle.
* The audio scope (OSCILLOSCOPE and AF-FFT panes).
* The SD card: MEM LIST and MENU save and load, with the files appearing on the host.
* The clock, the settings memory and factory reset, and the version byte with JP1006.
* The radio's firmware update from the SD card, for MAIN (through a model of the H8SX boot program) and DISPLAY (its own serial flash); the DSP, SDR and AF targets do not complete ([docs/firmware-update.md](docs/firmware-update.md)).

What to keep in mind:

* **It is slow.** See [Performance](#performance).
* **The RF is a model.** The SDR module's FPGA is not emulated. A behavioural model stands in for it: it tunes, draws the scope and modulates according to the registers MAIN programs, from one list of signals on the antenna, but its filters, gains and levels are chosen, not measured, and it has no images, spurs or noise of its own beyond a noise floor.
* **No sound hardware.** The audio path after the DSP is absent; audio is captured as samples and played back by the page or saved as WAV.
* **Not calibrated.** The S-meter alignment is taken from the service manual's table, the scale of the IF samples is chosen, the transmit chain's PA, ALC and detector laws are assumptions and its alignment tables are seeded to suit them, and the DSP's clock is inferred from its UART divisor.
* **Checked only in the simulator**, never on a real radio: the JP1006 transmit ranges, the rule that a backup loads only into a radio with the same version byte, the region tables, and the memory-channel layout.
  Region names are inferred from band edges and presets.
* **Not exercised**: the firmware update flow from the card; filter widths other than the power-on ones, notch, noise reduction and the other DSP functions; the speech compressor and the DSP's transmit metering; transmit in modes other than SSB and CW keying.
* **Known gaps**: the USB CAT port (MAIN SCI2) receives commands but does not answer; control-bus strobes 2, 3, 4, 5 and 8 are captured but not decoded; the RX core has no instruction-level tests.

The open questions are listed in [NOTES.md, section 11](NOTES.md#11-open-questions).

## Performance

Emulated time is exact; only the wait is long.
Boot takes about 12 virtual seconds.
`python3 system/bench.py --config stub --config all` measures host CPU seconds per virtual second, split by processor.
Measured on a shared 4-core laptop CPU (i7-1065G7), before and after an optimisation pass that left the emulated behaviour bit-identical:

| configuration | before | after | where the time goes now |
|---|---|---|---|
| display + MAIN (`--dsp-stub --no-afcpu`), during boot | 6.6 | 2.6 | display 1.5, MAIN 0.9 |
| the same once the scope is drawing | 7.4 | 4.7 | display 3.5, MAIN 1.0 |
| + AFCPU | 16.5 | 4.5 | AFCPU 1.6 |
| + DSP | 22.9 | 13.4 | DSP 10.3 |
| all four | 32.6 | 15.7 | DSP 10.7, display 1.8, AFCPU 1.8, MAIN 1.1 |

So a virtual second costs about 3-5 real seconds with the IF DSP and the AFCPU left out, and about 16 with all four processors: roughly 1/16 of real time.
One key press is a few seconds of real time, and audio cannot be heard live without buffering.
The DSP is the limit now: its core is stepped one cycle at a time and it is busy all the time.
What was done, and what is left, is in [NOTES.md, section 12](NOTES.md#12-speed).

## Signals and transmit

Receive signals are a list of carriers: frequency, level in dBu at the antenna jack (36 dBu = S9), and optionally a 1 kHz AM or FM tone (`--station`, or the page's **On the air** card).
A recording can be played instead or as well: `--iq FILE --iq-center HZ` presents an IQ file as if it were on the antenna, so tuning the radio moves through it.
Transmit audio is one or more tones at the microphone input (`--mic`), or a recorded clip from the page.
Both go to one model of the SDR module (`system/sdrmodule.py`), which receives them around the frequency MAIN programmed into it and draws them on the band scope around the programmed centre at the programmed span.
On transmit the DSP hands processed baseband audio to the SDR module, where the modulator is; `--tx-wav` saves that audio.
The model modulates it (single sideband, AM, FM, or a keyed carrier in CW) onto the programmed transmit frequency, draws it on the scope, and `--tx-iq FILE` saves it as an IQ recording that `--iq` can play back.
What follows is another model (`system/txchain.py`): forward power follows the modulator's envelope and MAIN's own power-control outputs through a power amplifier into a load with the chosen SWR (`--swr`).
MAIN has no ALC loop of its own: it looks up per-band alignment tables for the RF POWER setting, meters forward and reflected power, and shows HI-SWR at a computed SWR of 5.0 or more without reducing power.
The signal path as measured against the firmware is in [NOTES.md, section 4](NOTES.md#4-the-dsp-and-the-signal-path) and [ifdsp/README.md](ifdsp/README.md).

## The radio's version and its jumpers

MAIN keeps a configuration byte: region, power class, and JP1006, the "MARS mod" that widens the transmit range.
Of the eight solder jumpers on the schematic (JP1001-JP1008) the firmware reads only JP1006, and only when it initialises blank settings memory; region and power class are set by a service menu or a hidden CAT command, and the last two jumpers (AUX0, AUX1) do nothing in this firmware ([docs/aux-jumpers.md](docs/aux-jumpers.md)).
A JP1006 change therefore takes effect only after a factory reset, and an SD-card backup loads only into a radio whose byte matches the one stamped in the file.
In the simulator: `--region`, `--power-class` and `--jp1006` with `--factory-reset`, or the page's **Radio version** card.
Details in [NOTES.md, section 7](NOTES.md#7-the-radios-version-jp1006-and-the-mars-mod) and [tools/README.md](tools/README.md#region-values).

## Firmware, service manual and borrowed code

The firmware images in `firmware/` and `decoded/` and the service manual in `schematics/` are Yaesu's.
They are included because the simulator is of no use without them, for the purpose of interoperability research.
This project is not affiliated with or endorsed by Yaesu.

The H8SX and RX processor cores are derived from the simulators in GDB 17.2, which are GPLv3; the unmodified upstream sources are in `main/h8sx/upstream/` and `afcpu/rx/upstream/`.
The ARM core is Unicorn.
The C674x core was written for this project and uses binutils to decode instructions.
