# MAIN CPU simulator (H8SX)

`FTDX10_MAIN_V0115` is a Renesas H8SX/16xx image (reset vector 0x754, RAM FF2000-FFBFFF,
on-chip I/O FFEA00-FFFFFF, interrupt control mode 2).

    h8sx/            CPU core as a shared library
      upstream/      unmodified sources from GDB 17.2 (sim/h8300/compile.c, opcode table; GPLv3)
      gen_core.py    generates core_gen.c: keeps upstream's decoder/executor, swaps in MMIO-aware
                     memory access, the real EXR/CCR:PC exception frame, and a decode cache
      shim.h api.inc glue + C API (h8_run, h8_interrupt, I/O hooks, bit-banged SPI memory)
      h8sx.py        ctypes binding;  t_insn.py  instruction checks
    ftdx10main/machine.py   on-chip peripherals: SCI0-6, TPU0/3 compare ticks, WDT interval
                            timer, IRQ pins/ISR/IER/IPR priorities, ADC, port pins
    ftdx10main/panel.py     serial control bus (SDT=PJ7, SCK=PJ6, strobe select=P9 low nibble; strobe 10 is
                            the 24-bit LED driver, lit = 0), 4x7 key matrix (row select = PB low bits,
                            returns on port K at FFFBA3, pressed = 1), key and LED name tables from
                            the SW-unit schematic
    run_main.py      boot MAIN standalone (`-t` traces first touch of every I/O register)
    nvram.bin        the radio's settings memory (64 KiB SPI EEPROM/FRAM bit-banged on port E:
                     PE1=/CS PE2=MOSI PE4=SCK PE7=MISO). Delete it to watch MAIN do a factory
                     initialise (~4 virtual seconds).
    h8300-elf-objdump  binutils for h8300-elf, on PATH in `nix develop`, used for
                     `h8300-elf-objdump -m h8300sx` -> ../work/dis/main.s

Findings: SCI4 @115200 is the framed link to the DISPLAY CPU; SCI0 @38400 is a
command/2-byte-reply link to another board (F0 = version, A1/A2/A4/A5); SCI1 @4800,
SCI2 @38400 and SCI5 are enabled but unconnected here. TPU3 compare-match A (vector 101) is
the system tick; TPU1/2 are in phase-counting mode (encoders). PCLK = 22.1184 MHz.

Analog inputs go through an external 4-way mux (PJ4/PJ5) into AN0-3; `machine.analog` is keyed by
(mux, channel). (3,2) and (3,3) are mic-key resistor ladders and must read full scale when idle,
otherwise the firmware sees a second key held and rejects every matrix key. Bus strobes 1-8 (band
relays, DACs and so on) are captured in `panel.latches` but not decoded yet.

Encoders: TPU1 (TCNT FFFFD6) counts the main dial and TPU2 (FFFFE6) the MPVD ring; the firmware takes
the magnitude from TCNT and the direction from TSR.TCFD. The FUNC knob interrupts on IRQ7 and is
decoded from P0.7/P0.6 (`turn_encoder("func", n)`). POWER is P0.3/IRQ3 (low while held); P0.2/IRQ2
low means supply lost and sends MAIN to its save-and-sleep path.

Limits: timing is instruction-count based (10 M instructions = 1 s); only compare-match A
of TPU0/3 is modelled; the watchdog never resets; sleep is only left by an interrupt.
