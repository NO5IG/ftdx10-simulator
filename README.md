# FTDX10 firmware simulators

    decoded/   firmware images (DISPLAY = ARM, MAIN = H8SX S-records, AFCPU = RX, IFDSP = TI DSP, SDR = FPGA)
    sim/       DISPLAY CPU simulator (RZ/A1H Cortex-A9 on Unicorn) -- see sim/README.md
    main/      MAIN CPU simulator (Renesas H8SX)                   -- see main/README.md
    afcpu/     AFCPU simulator (Renesas RX651)                     -- see afcpu/README.md
    system/    all three together: system/cosim.py
    work/dis/  disassemblies (display.s, main.s, afcpu.s)

Run the whole thing (first run builds the two CPU cores):

    cd main/h8sx && nix-shell --run 'make && make -C ../../afcpu/rx && cd ../.. && python3 system/cosim.py --seconds 14 --screenshot lcd.png'

`system/screenshot.png` is what that produces: the normal VFO/scope screen, drawn by the
real DISPLAY firmware from status frames sent by the real MAIN firmware.

Front panel (all against the real firmware):

    python3 system/cosim.py --seconds 15 --dial 8:40 --tap 9.5:632,450 --press 12:MODE --screenshot lcd.png

| option | what it does | where it lands |
|---|---|---|
| `--press T:KEY` | front-panel key (matrix scanned by MAIN) | `main/ftdx10main/panel.py` |
| `--dial T:N`, `--mpvd T:N` | main dial / outer ring, N quadrature counts, + = clockwise | MAIN TPU1 / TPU2 phase counters |
| `--turn T:KNOB:N` | any knob: `dial mpvd func shift width notch cont` | SHIFT/WIDTH/NOTCH/CONT go to the DISPLAY CPU (`sim/ftdx10sim/encoders.py`); `func` is MAIN's IRQ7 encoder |
| `--power T:HOLD` | POWER key held HOLD seconds (about 2 = off, 1 = on) | MAIN P0.3 / IRQ3 |
| `--tap T:X,Y` | touch the LCD at a pixel | DISPLAY TSC2003 + /PENIRQ (IRQ3) |
| `--bus` | log every shift-register transfer on MAIN's control bus | |
| `--save-nvram` | keep settings changes in `main/nvram.bin` (off by default) | |

LED changes are printed as they happen. Expect roughly 8-9 s of real time per virtual second: the display
CPU is run at 300 M instructions per virtual second, because at lower speeds its UI task starves its own
link tasks and it stops acknowledging MAIN.

What is still faked in the co-simulation:

* `SlowPeer` in `system/cosim.py`: MAIN's 38400-baud command link on SCI0 (per the schematic, to the DSP)
  is answered by a stub. The display's link of the same kind now goes to the real AFCPU firmware.
* AFCPU runs its real firmware but on a synthetic two-tone audio input; the OSCILLOSCOPE and AF-FFT
  panes of the MULTI view show that signal (`system/screenshot-multi.png`, tap MULTI: `--tap 10:333,450`).
* Everything MAIN controls on the RF side (TMS320C6746 DSP, SDR FPGA module, PLLs) is absent; its other
  UARTs are unconnected and unlisted analog inputs read mid-scale. The TX LED blinks about once every
  0.7 s from 3 s after boot; I have not traced why (a fault indication from missing hardware is likely).
* SHIFT, WIDTH, NOTCH and CONT work (LEDs and the filter display follow them). `func` drives MAIN's third
  encoder input and MAIN reacts, but I saw no change on screen, so its identity as the FUNC knob is unconfirmed.
* The two gain pots are analog inputs (mux 0 / AN2 and mux 2 / AN2 in `MainMachine.analog`); both change the
  word MAIN sends to control-bus strobe 3, but which is AF and which is RF is not established.
* The DSP stand-in can report a signal level (`Radio.main_slow.meter`); MAIN stores it but the S-meter needle
  on the display did not move in testing.
* Not emulated: audio output, RF scope data. The MPVD ring ignored a first small clockwise turn in testing. 
