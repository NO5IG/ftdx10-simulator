# IF DSP (TMS320C6746, `FTDX10_IFDSP_V0120.bin`)

The DSP firmware runs unmodified on a C674x core written for this project.

    cd ifdsp/c6x && nix-shell --run 'make && python3 t_insn.py'    # build core, pre-decode firmware, run tests
    nix-shell ifdsp/c6x/shell.nix --run 'python3 ifdsp/run_dsp.py --cycles 400000000'

## Pieces

* `ais.py` parses the image: a TI AIS boot script that loads about 130 KB into internal RAM at
  0x11800000 and jumps to 0x11818C20.
* `c6x-binutils.nix` builds binutils for `tic6x-elf` (disassembler, and the assembler the tests use).
* `c6x/predecode.py` turns the objdump listing into a table of pre-decoded instructions. binutils does
  the bit-level decoding, including 16-bit compact instructions and fetch-packet headers; the script
  only parses its text. Consequence: code must be present when the table is built. The firmware does
  not generate code at run time.
* `c6x/c6x.c` is the core. It steps one CPU cycle at a time because compiled C6000 code depends on
  pipeline timing: results appear a fixed number of cycles after an instruction issues and code in
  between still sees the old value, a taken branch redirects fetch five cycles later, and
  software-pipelined loops (`SPLOOP`) overlap iterations of a recorded loop body. Not implemented:
  loop-buffer reload (`SPKERNELR`/`SPMASKR`), circular addressing (the firmware never sets AMR),
  exceptions, and a number of rarely used packed-data instructions, which trap if reached.
* `c6x/t_insn.py` assembles small programs with the binutils assembler and checks results, including
  the `SPLOOP`, `SPLOOPD` and `SPLOOPW` examples from TI's reference guide (SPRUFE8B). There is no
  other simulator to compare against, so these tests and the firmware behaving sensibly are the
  evidence that the core is right.
* `ftdx10dsp/machine.py` is the C6746 around it: power controller, interrupt controller, EDMA3,
  McASP0, UART0, with plain read-back storage for PLLs, pin multiplexing, GPIO, McBSPs and EMIFA.

## What the firmware does on it

1. C start-up, PLL and pin set-up.
2. Sends 55 register writes to a codec over a bit-banged serial port on GPIO (table at 0x118322B8,
   with delays), taking 25 M cycles.
3. Programs EDMA: McASP0 receive and transmit in ping-pong blocks of 24 stereo 32-bit frames
   (channels 0 and 1), McBSP0 receive (channel 2) and McBSP1 transmit (channel 5) in blocks of 24 words.
4. Starts McASP0 and runs its sample loop from the DMA completion interrupt. The model delivers
   blocks at 48 kHz (assumed from the 18.432 MHz codec clock on the block diagram); input is silence.
5. Answers MAIN on UART0 at 38400 baud: `F0` gives `14 01` (version 1.20), register writes are
   acknowledged with `06`, `A1` gives the receive level (`FF` = nothing).

## Open

* McBSP0/McBSP1 carry the IF samples to and from the SDR module. They are not driven: the firmware
  enables their DMA channels and then disables them again, so the conditions for starting them, the
  sample rate and the format are still to be worked out. Until then the DSP hears nothing.
* Transmitted McASP words (the audio going to the codec) are available through `McASP.sink` but
  nothing consumes them yet.
* The core clock (368.64 MHz) is inferred from the UART divisor, not read off the board.
