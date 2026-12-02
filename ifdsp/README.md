# IF DSP (TMS320C6746, `FTDX10_IFDSP_V0120.bin`)

The DSP firmware runs unmodified on a C674x core written for this project.

    nix develop -c sh -c 'make -C ifdsp/c6x && python3 ifdsp/c6x/t_insn.py'    # build core, pre-decode firmware, run tests
    nix develop -c python3 ifdsp/run_dsp.py --cycles 400000000

## Pieces

* `ais.py` parses the image: a TI AIS boot script that loads about 130 KB into internal RAM at
  0x11800000 and jumps to 0x11818C20.
* The flake's `c6x-binutils` package is binutils for `tic6x-elf` (disassembler, and the assembler the
  tests use); `nix develop` puts it on `PATH`.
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
  the `SPLOOP`, `SPLOOPD` and `SPLOOPW` examples from TI's reference guide (SPRUFE8B).
* `t_fw.py` checks the core against the firmware itself: its math routines (TI's hand-scheduled
  log10, 10^x, sin, cos, sqrt, divide) are called directly and compared with Python, and the receiver
  must demodulate a test tone, report its level and hold its output with the AGC. There is no other
  simulator to compare against; these two test files are the evidence that the core is right.
* `ftdx10dsp/machine.py` is the C6746 around it: power controller, interrupt controller, EDMA3,
  McASP0, UART0, with plain read-back storage for PLLs, pin multiplexing, GPIO, McBSPs and EMIFA.

## Things the core had to get right

Each of these broke the firmware until fixed, and each now has a test:

* Double-precision instructions read operand halves over up to four cycles and deliver the two result
  halves on different cycles. TI's library code is scheduled around that.
* Interrupts are held off during the delay slots of a branch even if the branch is not taken, and
  results in flight complete before an interrupt handler's first instruction.
* binutils mis-decodes two 16-bit forms, which `predecode.py` corrects from the raw opcode: the
  `SPKERNEL` delay operand (opcode bit 0 is the top bit of the field, not the bottom), and `MV` in
  packets that use the high register set (it adds the offset to the full-width register too).
* Zero words are `NOP`s and are executed, so the listing is made with `objdump -z`.

## What the firmware does on it

1. C start-up, PLL and pin set-up.
2. Sends 55 register writes to a codec over a bit-banged serial port on GPIO (table at 0x118322B8,
   with delays), taking 25 M cycles.
3. Programs EDMA: McASP0 receive and transmit in ping-pong blocks of 24 stereo 32-bit frames
   (channels 0 and 1), McBSP0 receive (channel 2) and McBSP1 transmit (channel 5) in blocks of 24 words.
4. Runs its sample loop from the DMA completion interrupts.
5. Answers MAIN on UART0 at 38400 baud: `F0` gives `14 01` (version 1.20), register writes are
   acknowledged with `06`, `A1` gives the receive level.

## The receive path, as measured against the firmware

* Sample rate is 72 kHz on both the codec port and the IF ports. The firmware's oscillators step in
  units of rate / 7200 and MAIN programs them in units of 10 Hz (carrier offset 150 = 1500 Hz, CW
  pitch 70 = 700 Hz); 72 kHz is also the 18.432 MHz codec clock divided by 256.
* IF input (McBSP0): real 32-bit samples, not inverted, passband centred on 24 kHz. In SSB the
  suppressed carrier is 1.5 kHz to one side (25.5 kHz for LSB, 22.5 kHz for USB); in CW, AM and FM
  the dial frequency is at 24 kHz.
* All six modes checked with test signals: LSB and USB give the right audio frequency with the
  other sideband more than 40 dB down, CW-U and CW-L give a 700 Hz note for a signal on the dial
  frequency, AM and FM recover a 1 kHz modulating tone.
* The firmware blanks its input while GPIO GP6[10] is low (it samples the pin every block), so the
  machine holds GP6[10] and GP6[11] high.
* Audio output (McASP0 transmit, left channel) goes to `McASP.sink`.
* Level byte (`A1`): falls by 2 per dB of input. Register 0x3D (RF gain, 255 = full) raises the
  floor and cuts gain by 0.5 dB per step; register 0x3E (MAIN's IF-gain alignment value) shifts the
  level byte one for one. With 0x3E blank (0xFF) the AGC never acts.
* AGC: output level is held constant over at least 96 dB of input, with slow recovery after a
  strong signal.

## The transmit path, as measured against the firmware

* GPIO GP6[11] low selects transmit; the DSP then mutes its transmit audio until GP6[10] falls.
  (GP6[10] high is also what enables the receive input.) Which board signals drive the two pins has
  not been traced.
* Microphone audio comes in on McASP0 receive, both channels. The DSP processes it and sends it
  to the SDR module on McBSP1 as baseband audio at 72 kHz, not as a modulated IF: a 1 kHz tone
  comes out at 1 kHz with spurs 86 dB down, and a 700 + 1900 Hz two-tone test passes intact. The
  modulator is therefore in the SDR module. The same audio appears on the codec output at half
  level (monitor).
* MAIN's `A5` poll returned zero throughout; the compressor and the DSP's transmit metering have
  not been exercised. Only SSB has been tried.

## Open

* The 368.64 MHz core clock is inferred from the UART divisor, not read off the board. The absolute
  scale of the IF samples is unknown.
* Filter widths other than the power-on ones, notch, noise reduction and the other DSP functions
  have not been exercised.
