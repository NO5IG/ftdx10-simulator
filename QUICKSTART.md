# Quick start

A simulator of the Yaesu FTDX10 that runs the radio's real firmware on emulated processors.
You get the radio's own LCD, menus, keys, knobs, CAT, receive audio and SD card, in slow motion.

Everything below was run from a clean checkout on x86-64 Linux with [Nix](https://zero-to-nix.com/)
installed. If you do not have Nix, get it with the
[Determinate Nix Installer](https://github.com/DeterminateSystems/nix-installer):

    curl -fsSL https://install.determinate.systems/nix | sh -s -- install

It sets Nix up with flakes enabled, so the `nix develop` and `nix run` commands below need no
further configuration.

## 1. Build (once, about a minute)

From the repository root:

    nix develop -c make

`nix develop` is the flake's development shell: compiler, make, Python with the modules the
simulator needs, the SD-card tools, and disassemblers for the radio's processors (built once,
then cached). `make` builds the three C processor cores (`libh8sx.so`, `librx.so`, `libc6x.so`)
and pre-decodes the DSP firmware. Nothing is installed; you run from the checkout. The firmware
images are already in `decoded/`.

Every command after this runs inside the same shell. Either prefix each with `nix develop -c`,
or enter it once:

    nix develop

### Or: without a checkout build

This builds the same things into the Nix store and gives you three commands, with no `make` and
no shell to enter:

    nix build                      # result/bin/ftdx10-web, ftdx10-cosim, ftdx10-backup
    nix run                        # the web front end
    nix run .#cosim -- --seconds 14 --dsp-stub --no-afcpu --screenshot lcd.png

Wherever this guide says `python3 system/web/server.py` or `python3 system/cosim.py`, the flake's
`ftdx10-web` and `ftdx10-cosim` take the same options. One difference: the installed copy is
read-only, so `--save-nvram` does not work from it.

## 2. The web front end

    python3 system/web/server.py
    # then open http://127.0.0.1:8010/

You get a drawing of the front panel with the live LCD in it. The radio takes a couple of minutes
to boot.

* Click a key to press it; hold the mouse button for a long press.
* Scroll over a knob to turn it. Click the FUNC knob to open the function menu.
* Click the LCD to touch it.
* The panels under the radio are a test bench: stations on the air, PTT and microphone tone, a CAT
  command box, the SD card, which processors run, the radio's version, and a log.

It is slow. With all four processors it runs at roughly 1/20 of real time. Two switches trade
features for speed, on the command line or in the page's **Processors** panel:

    python3 system/web/server.py --dsp-stub --no-afcpu     # about 4x faster

| option | effect |
|---|---|
| `--dsp-stub` | do not run the IF DSP: no receive audio, S-meter from a stand-in |
| `--no-afcpu` | do not run the audio-scope CPU: AF-FFT and oscilloscope panes stay empty |
| `--port N`, `--host H` | where to listen (default 127.0.0.1:8010) |
| `--station HZ:DBU[:am\|fm]` | a carrier on the air at start, e.g. `6999000:46`; 36 dBu is S9 |
| `--sd DIR` | present a directory (or a `.zip`, unpacked beside itself) as the SD card |
| `--state DIR`, `--no-state` | where settings are kept between runs (default `~/.local/state/ftdx10-sim`), or keep nothing |
| `--cat-port N` | the radio's CAT port as a TCP stream on 127.0.0.1, e.g. 4532 |
| `--factory-reset` | start with blank settings memory |
| `--region 0-7`, `--power-class 0-3`, `--jp1006` | the radio's version; applied on a factory reset |

Things to try:

* **Hear a signal.** Start with `--station 6999000:46`. The radio powers up on 7.000 MHz LSB, so
  that carrier is a 1 kHz tone. Click "Play last 3 s of receive audio".
* **Menus.** Click the FUNC knob, then a tile on the bottom row of the LCD.
* **SD card.** Start with `--sd some/dir`. FUNC, EXTENSION SETTING, SD CARD. Files the radio saves
  appear under `some/dir/FTDX10/`. Re-insert from the page to pick up files you add.
* **Transmit.** Click PTT; choose a microphone tone; watch the PO meter and the TX LED.
* **CW.** Put the radio in CW with break-in on (CAT `MD03;` then `BI1;`), then hold the key
  button in the Transmit panel. With the keyer on (`KR1;`) the dot and dash buttons are a paddle.
* **Clock.** The radio's clock starts at your computer's time; DATE&TIME under EXTENSION SETTING
  shows and sets it, and files saved to the SD card are named by date.
* **Keep your settings.** The settings memory is saved to the state directory as it changes and
  loaded again on the next start. The **Snapshots** panel saves it under a name and restores it.
* **Listen continuously.** The **Live audio** panel streams receive audio as the radio produces
  it. The radio runs slower than real time, so choose a buffered mode for unbroken playback.
* **CAT from other software.** With `--cat-port 4532`, connect a TCP client to 127.0.0.1:4532 and
  send CAT commands such as `FA;`. Replies take around a second; set long timeouts.

## 3. The command line

`system/cosim.py` runs the same simulation from a script: a list of timed actions, then a
screenshot or a WAV file. Times are in virtual seconds from power-on; leave about 12 s for boot.

    # boot and take a picture of the LCD
    python3 system/cosim.py --seconds 14 --dsp-stub --no-afcpu --screenshot lcd.png

    # tune by CAT, press MODE, touch the screen
    python3 system/cosim.py --seconds 16 --dsp-stub --no-afcpu \
        --cat 12:FA014200000 --press 13:MODE --tap 14.5:632,450 --screenshot lcd.png

    # receive a station with the real DSP and save the audio
    python3 system/cosim.py --seconds 16 --no-afcpu --station 6999000:46 --wav rx.wav

    # key the transmitter for 2 s with a two-tone microphone signal
    python3 system/cosim.py --seconds 18 --no-afcpu --mic 700 --mic 1900 --ptt 13:2 --tx-wav tx.wav

    # the same, saving the modulated signal as an IQ recording (centred on 7.000 MHz, the power-up frequency)
    python3 system/cosim.py --seconds 18 --no-afcpu --mic 700 --mic 1900 --ptt 13:2 --tx-iq tx_iq.wav

    # a factory-reset USA 100 W radio with an SD card
    python3 system/cosim.py --seconds 14 --dsp-stub --no-afcpu \
        --factory-reset --region 0 --power-class 3 --sd ./card --screenshot lcd.png

| option | what it does |
|---|---|
| `--seconds N` | how long to run |
| `--screenshot FILE` | save the LCD at the end |
| `--press T:KEY` | front-panel key; `--help` lists the names |
| `--tap T:X,Y` | touch the LCD (800x480) |
| `--dial T:N`, `--mpvd T:N`, `--turn T:KNOB:N` | turn the main dial, the outer ring, or any knob |
| `--pot T:af\|rf:PCT` | AF or RF gain |
| `--cat T:COMMAND` | CAT command; the reply is printed |
| `--ptt T:HOLD`, `--mic HZ[:PCT]`, `--swr N`, `--drive PCT` | transmit |
| `--station HZ:DBU[:am\|fm]`, `--wav FILE`, `--tx-wav FILE` | signals in, audio out |
| `--tx-iq FILE` | the transmitted signal as an IQ WAV (72 kHz), which `--iq FILE --iq-center HZ` plays back |
| `--sdr legacy` | the older SDR stand-ins, tuned from MAIN's memory, instead of the model that follows MAIN's registers |
| `--power T:HOLD` | hold the POWER key |
| `--sd DIR`, `--factory-reset`, `--region`, `--power-class`, `--jp1006` | as for the web server |
| `--save-nvram` | write settings changes back to `main/nvram.bin` (off by default) |
| `--dsp-stub`, `--no-afcpu` | leave processors out |

`python3 system/cosim.py --help` has the full list.

## 4. From Python

    import sys; sys.path.insert(0, "system")
    from cosim import Radio

    r = Radio(dsp="stub", afcpu="stub")        # or Radio() for all four processors
    r.run(12)                                  # virtual seconds
    print(r.cat("FA;"), r.vfo_hz)
    r.main.panel.press("FUNC"); r.run(0.3); r.main.panel.release("FUNC"); r.run(1.5)
    r.disp.touch.touch(515, 455); r.run(0.25); r.disp.touch.release(); r.run(2)
    r.disp.lcd[0].screenshot("lcd.png")

## 5. A firmware update

The radio's own update procedure runs for MAIN and DISPLAY:

    python3 system/fw_update.py --target main --shots shots/       # about ten minutes
    python3 system/fw_update.py --target display

The script puts the `.SFL` files of `firmware/` on a card (in `FTDX10/`), opens FUNC, EXTENSION
SETTING, SD CARD, FIRMWARE UPDATE, ticks the target, confirms, waits for the display to restart
the radio, compares what was programmed with the images in `decoded/`, and boots again from the
result. By hand on the page: the FUNC knob moves the cursor, the FUNC key ticks a box, UPDATE
and OK are touched. The DSP, SDR and AF targets end in `UPDATE ERROR`; why, and how the
procedure works, is in [docs/firmware-update.md](docs/firmware-update.md).

## 6. Backup files without the simulator

`tools/ftdx10_backup.py` reads and writes the radio's MEM LIST and MENU files from the SD card.
It needs only Python:

    python3 tools/ftdx10_backup.py info FTDX10/MemList/FILE.dat       # kind, checksum, radio version stamp
    python3 tools/ftdx10_backup.py channels FTDX10/MemList/FILE.dat   # memory channels
    python3 tools/ftdx10_backup.py restamp FILE.dat -o NEW.dat --jp1006 on
    python3 tools/ftdx10_backup.py decode FILE.dat -o raw.bin         # and `encode` back

A backup only loads into a radio whose version (region, power class, JP1006) matches the stamp in
the file; `restamp` changes the stamp and fixes the checksum. See `tools/README.md`.

## Troubleshooting

* `python3: command not found`: you are outside the shell; use `nix develop`.
* `mkfs.fat not found` when using `--sd`: you are outside `nix develop` (it has dosfstools and mtools).
* `cannot open shared object file`: step 1 was not run, or was run in another checkout.
* A key press seems ignored: wait. One key press is a few seconds of real time.
* The page says "server not reachable": the server prints its address when it starts; check the port.

More detail, including what is real and what is a stand-in, is in [NOTES.md](NOTES.md).
