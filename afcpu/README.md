# AFCPU simulator (Renesas RX651)

`FTDX10_AFCPU_V0100` runs on the R5F56519 (Q2003 on the MAIN unit, "FFT CPU" in the block diagram).
From its firmware: it samples audio with the on-chip A/D at about 10-12 kHz, transforms it, and sends
600-word frames to the DISPLAY CPU over SPI for the OSCILLOSCOPE / AF-FFT panes. It is also the peer
on the display's 38400-baud command link.

    rx/                CPU core as a shared library
      upstream/        unmodified sources from GDB 17.2 (sim/rx, opcodes/rx-decode.c; GPLv3)
      gen_core.py      generates gen/reg.c (unnamed control registers such as EXTB are stored, not
                       fatal) and gen/rx.c (adds UTOF, FSQRT, FTOU: decoded upstream but not executed)
      rxmem.c          memory layer: sparse pages, decode cache, hooks for the I/O area 80000-FFFFF
      rxapi.c rx.py    C API (rx_run, rx_interrupt, hooks) and ctypes binding, S-record loader
    ftdx10afcpu/machine.py   on-chip peripherals (below)
    run_afcpu.py       boot standalone; `run_afcpu.py 2 f0` sends a byte and prints the reply (`0001`)
    rx-elf-objdump     binutils for rx-elf, on PATH in `nix develop` -> ../work/dis/afcpu.s

    nix develop -c sh -c 'make -C rx && python3 run_afcpu.py 2 f0'     # from afcpu/

Modelled, all found by tracing this firmware:

| part | detail |
|---|---|
| clocks | oscillator-stable flags; PCLKA 110.592 MHz, PCLKB 55.296 MHz (gives exactly 38400 baud) |
| ICU | IR / IER / IPR, software-configurable interrupt tables (SLIBR/SLIAR) |
| timers | TPU0-3, MTU0-2 compare-match A: MTU0 1 kHz, MTU1 667 Hz, TPU3 40 Hz; TPU0 and MTU2 (10.24 kHz) clock the two A/D units |
| DMAC | channels triggered by interrupt vector, normal and repeat modes, repeat-end stop (RPTIE), DMIST |
| SCI1 | 38400 baud; receive goes through DMAC2 into a ring buffer, transmit by interrupt |
| S12AD | each sample tick loads the unit's data registers from `machine.adc_source` (default: 1 kHz + 2.4 kHz tones) |
| RSPI0 | master, 16-bit frames paced at the programmed bit rate, fed by DMAC3 |

State in `system/cosim.py`: the display queries the version, gets `00 01`, and sends its settings.
Samples flow in at 10 240 per second, the firmware transforms them and sends about 20 frames per second,
and the display draws them: with the default two-tone input the AF-FFT pane shows peaks at 1.0 and
2.4 kHz and the OSCILLOSCOPE pane shows the waveform (`system/screenshot-multi.png`).

Replace `machine.adc_source` (callable `(unit, channel, n) -> 12-bit sample`) to feed other audio.

Known soft spots:

* Frame alignment: AFCPU starts each block with a zero word, but the display only accepts a buffer whose
  first byte is 0x01. `cosim.py` drops that leading word; why it is absent on real hardware is assumed
  (slave missing the first frame), not established.
* GDB's RX core needed three fixes found by running this firmware: unnamed control registers, the RXv2
  UTOF/FSQRT/FTOU instructions, and RXv2 three-operand float arithmetic (it ignored the third operand,
  which turned the FFT into NaNs). There are no instruction-level tests, so more such gaps may exist.
* `rx.watch(lo, hi)` / `rx.watch_hits()` record writes to a RAM range; that is how the gating flags
  were traced.
